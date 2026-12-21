"""HomeKit-Geräte direkt steuern (HomeKit Accessory Protocol über WLAN/LAN und Thread).

Nutzt die Bibliothek ``aiohomekit`` (Extra: ``pip install ".[homekit]"``).

Wichtig: Ein HomeKit-Gerät lässt sich nur mit *einer* Steuerzentrale koppeln. Geräte, die schon
in der Apple-Home-App sind, müssen dort erst entfernt (oder zurückgesetzt) werden, bevor
``solmate-os homekit-pair`` sie übernehmen kann. Matter-Geräte (z. B. viele neue Aqara-Geräte)
sind keine HomeKit-Geräte in diesem Sinn und werden hier nicht gefunden.
"""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from .model import (
    BLIND, BRIGHTNESS, COLOR_TEMP, LIGHT, LOCK, LOCKING, ON_OFF, PLUG, POSITION, SENSOR, SWITCH, Device,
    IntegrationError, Scene,
)

# Kurzformen der Apple-UUIDs (0000XXXX-0000-1000-8000-0026BB765291)
S_INFO, S_LIGHT, S_OUTLET, S_SWITCH, S_LOCK, S_COVER = "3E", "43", "47", "49", "45", "8C"
S_TEMP, S_HUM, S_CONTACT, S_MOTION, S_BATTERY = "8A", "82", "80", "85", "96"
C_NAME, C_ON, C_BRIGHT, C_CT = "23", "25", "8", "CE"
C_LOCK_CUR, C_LOCK_TGT, C_POS_CUR, C_POS_TGT = "1D", "1E", "6D", "7C"
C_TEMP, C_HUM, C_CONTACT, C_MOTION, C_BATTERY = "11", "10", "6A", "22", "68"

SERVICES = {S_LIGHT: LIGHT, S_OUTLET: PLUG, S_SWITCH: SWITCH, S_LOCK: LOCK, S_COVER: BLIND,
            S_TEMP: SENSOR, S_HUM: SENSOR, S_CONTACT: SENSOR, S_MOTION: SENSOR}


def short(uuid: str) -> str:
    u = uuid.upper()
    if u.endswith("-0000-1000-8000-0026BB765291"):
        u = u.split("-", 1)[0]
    return u.lstrip("0") or "0"


def parse_accessories(alias: str, accessories: list[dict[str, Any]]) -> tuple[list[Device], dict[str, dict[str, tuple[int, int]]]]:
    """Wandelt die Accessory-Liste in Geräte um und merkt sich, welche Kennung (aid, iid) was ist."""
    devices: list[Device] = []
    chars: dict[str, dict[str, tuple[int, int]]] = {}
    for acc in accessories:
        aid = acc["aid"]
        acc_name, battery = None, None
        for svc in acc.get("services", []):
            st = short(svc["type"])
            for c in svc.get("characteristics", []):
                if st == S_INFO and short(c["type"]) == C_NAME:
                    acc_name = c.get("value")
                if st == S_BATTERY and short(c["type"]) == C_BATTERY:
                    battery = c.get("value")
        sensors: dict[str, Any] = {}
        sensor_map: dict[str, tuple[int, int]] = {}
        for svc in acc.get("services", []):
            st = short(svc["type"])
            kind = SERVICES.get(st)
            if kind is None:
                continue
            by_type = {short(c["type"]): c for c in svc.get("characteristics", [])}
            ref = {k: (aid, c["iid"]) for k, c in by_type.items()}
            if kind == SENSOR:
                for ctype, key in ((C_TEMP, "temperature_c"), (C_HUM, "humidity"), (C_CONTACT, "contact_open"), (C_MOTION, "motion")):
                    if ctype in by_type:
                        sensors[key] = by_type[ctype].get("value")
                        sensor_map[key] = ref[ctype]
                continue
            name = (by_type.get(C_NAME) or {}).get("value") or acc_name or f"HomeKit {aid}"
            nid = f"{alias}/{aid}/{svc['iid']}"
            caps: set[str] = set()
            state: dict[str, Any] = {}
            m: dict[str, tuple[int, int]] = {}
            if C_ON in by_type:
                caps.add(ON_OFF)
                m["on"] = ref[C_ON]
            if C_BRIGHT in by_type:
                caps.add(BRIGHTNESS)
                m["brightness"] = ref[C_BRIGHT]
            if C_CT in by_type:
                caps.add(COLOR_TEMP)
                m["color_temp"] = ref[C_CT]
                c = by_type[C_CT]
                lo, hi = c.get("minValue", 140), c.get("maxValue", 500)
                state.update(color_temp_min=round(1_000_000 / hi), color_temp_max=round(1_000_000 / lo))
            if C_LOCK_TGT in by_type:
                caps.add(LOCKING)
                m["locked_target"] = ref[C_LOCK_TGT]
            if C_LOCK_CUR in by_type:
                m["locked"] = ref[C_LOCK_CUR]
            if C_POS_TGT in by_type:
                caps.add(POSITION)
                m["position_target"] = ref[C_POS_TGT]
            if C_POS_CUR in by_type:
                m["position"] = ref[C_POS_CUR]
            if battery is not None:
                state["battery"] = battery
            chars[nid] = m
            devices.append(Device(f"homekit:{nid}", "homekit", nid, name, kind, None, True, caps, state))
        if sensors:
            nid = f"{alias}/{aid}/sensor"
            chars[nid] = sensor_map
            if battery is not None:
                sensors["battery"] = battery
            devices.append(Device(f"homekit:{nid}", "homekit", nid, acc_name or f"Sensor {aid}", SENSOR, None, True, set(), sensors))
    return devices, chars


def to_state(key: str, value: Any) -> tuple[str, Any]:
    if key == "on":
        return "on", bool(value)
    if key == "color_temp":
        return "color_temp", round(1_000_000 / value) if value else None
    if key == "locked":
        return "locked", {0: False, 1: True}.get(value)  # 2 = blockiert, 3 = unbekannt
    if key == "contact_open":
        return key, bool(value)  # 0 = geschlossen
    return key, value


@contextlib.asynccontextmanager
async def controller(pairing_file: Path) -> AsyncIterator[Any]:
    try:
        from aiohomekit import Controller
        from aiohomekit.characteristic_cache import CharacteristicCacheFile
        from aiohomekit.zeroconf import ZeroconfServiceListener
        from zeroconf.asyncio import AsyncServiceBrowser, AsyncZeroconf
    except ImportError as err:
        raise IntegrationError('HomeKit: Paket fehlt – bitte `pip install ".[homekit]"` ausführen') from err
    zc = AsyncZeroconf()
    ctl = Controller(async_zeroconf_instance=zc, char_cache=CharacteristicCacheFile(pairing_file.with_name("homekit-cache.json")))
    async with zc:
        browser = AsyncServiceBrowser(zc.zeroconf, ["_hap._tcp.local.", "_hap._udp.local."], listener=ZeroconfServiceListener())
        try:
            async with ctl:
                ctl.load_data(str(pairing_file))
                yield ctl
        finally:
            await browser.async_cancel()


class HomeKit:
    key = "homekit"
    title = "HomeKit"

    def __init__(self, cfg: dict[str, Any], default_file: Path):
        self.pairing_file = Path(cfg.get("pairing_file") or default_file).expanduser()
        self.rooms: dict[str, str] = dict(cfg.get("rooms", {}))  # Alias → Raum
        self.poll_s = float(cfg.get("poll_s", 15))
        self._cm: contextlib.AbstractAsyncContextManager | None = None
        self._ctl: Any = None
        self._devices: list[Device] = []
        self._chars: dict[str, dict[str, tuple[int, int]]] = {}
        self._structure_age = 0

    async def start(self) -> None:
        self._cm = controller(self.pairing_file)
        self._ctl = await self._cm.__aenter__()
        if not self._ctl.aliases:
            raise IntegrationError("HomeKit: noch kein Gerät gekoppelt – `solmate-os homekit-discover` / `homekit-pair`")

    async def stop(self) -> None:
        if self._cm is not None:
            await self._cm.__aexit__(None, None, None)

    async def _structure(self) -> None:
        devices, chars = [], {}
        for alias, pairing in self._ctl.aliases.items():
            try:
                accs = await pairing.list_accessories_and_characteristics()
            except Exception as err:  # noqa: BLE001
                raise IntegrationError(f"HomeKit „{alias}“ nicht erreichbar ({err.__class__.__name__})") from err
            d, c = parse_accessories(alias, accs)
            for dev in d:
                dev.room = self.rooms.get(alias)
            devices += d
            chars.update(c)
        self._devices, self._chars = devices, chars

    async def devices(self) -> list[Device]:
        if not self._devices or self._structure_age % 40 == 0:
            await self._structure()
        self._structure_age += 1
        by_alias: dict[str, list[tuple[int, int]]] = {}
        for nid, m in self._chars.items():
            by_alias.setdefault(nid.split("/", 1)[0], []).extend(m.values())
        values: dict[tuple[int, int], Any] = {}
        offline: set[str] = set()
        for alias, refs in by_alias.items():
            try:
                res = await self._ctl.aliases[alias].get_characteristics(list(set(refs)))
                values.update({k: v.get("value") for k, v in res.items()})
            except Exception:  # noqa: BLE001
                offline.add(alias)
        out = []
        for dev in self._devices:
            d = Device(dev.id, dev.integration, dev.native_id, dev.name, dev.kind, dev.room,
                       dev.native_id.split("/", 1)[0] not in offline, set(dev.caps), dict(dev.state))
            for key, ref in self._chars.get(dev.native_id, {}).items():
                if key.endswith("_target") or ref not in values:
                    continue
                k, v = to_state(key, values[ref])
                d.state[k] = v
            out.append(d)
        return out

    async def scenes(self) -> list[Scene]:
        return []

    async def set(self, device: Device, changes: dict[str, Any]) -> None:
        m = self._chars.get(device.native_id, {})
        writes = []
        if "on" in changes and "on" in m:
            writes.append((*m["on"], bool(changes["on"])))
        if "brightness" in changes and "brightness" in m:
            writes.append((*m["brightness"], int(changes["brightness"])))
        if "color_temp" in changes and "color_temp" in m:
            writes.append((*m["color_temp"], round(1_000_000 / float(changes["color_temp"]))))
        if "locked" in changes and "locked_target" in m:
            writes.append((*m["locked_target"], 1 if changes["locked"] else 0))
        if "position" in changes and "position_target" in m:
            writes.append((*m["position_target"], int(changes["position"])))
        if not writes:
            return
        alias = device.native_id.split("/", 1)[0]
        res = await self._ctl.aliases[alias].put_characteristics(writes)
        failed = [v for v in (res or {}).values() if v.get("status", 0) != 0]
        if failed:
            raise IntegrationError(f"HomeKit: {failed[0].get('description', 'Schreiben fehlgeschlagen')}")

    async def action(self, device: Device, action: str, params: dict[str, Any]) -> None:
        raise IntegrationError("Aktion wird von HomeKit nicht unterstützt")

    async def run_scene(self, native_id: str) -> None:
        raise IntegrationError("HomeKit-Szenen gibt es nur in der Apple-Home-App")


async def discover(pairing_file: Path, seconds: float = 10) -> list[dict[str, Any]]:
    import asyncio

    async with controller(pairing_file) as ctl:
        await asyncio.sleep(seconds)
        out = []
        async for disc in ctl.async_discover(seconds):
            d = disc.description
            out.append({"id": d.id, "name": d.name, "model": getattr(d, "model", ""), "paired": disc.paired,
                        "category": str(d.category)})
        return out


async def pair(pairing_file: Path, device_id: str, code: str, alias: str) -> None:
    async with controller(pairing_file) as ctl:
        if alias in ctl.aliases:
            raise IntegrationError(f"Name „{alias}“ ist schon vergeben")
        disc = await ctl.async_find(device_id)
        finish = await disc.async_start_pairing(alias)
        await finish(code)
        ctl.save_data(str(pairing_file))
