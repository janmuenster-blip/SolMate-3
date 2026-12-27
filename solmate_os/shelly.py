"""Shelly-Strommessung über die lokale HTTP-Schnittstelle – und, wenn der Rechner nicht im Heimnetz ist,
über die Shelly Cloud (``SHELLY_CLOUD_SERVER`` + ``SHELLY_CLOUD_KEY`` aus der Shelly-App).

Unterstützt werden alle Generationen:

- Gen2/Gen3/Gen4 (Pro 3EM, EM Gen3, Pro EM, Plus Plug S, Plus PM, 1PM Mini …): ``GET /rpc/Shelly.GetStatus``
  - ``em:0.total_act_power``      Dreiphasen-Zähler (Pro 3EM, 3EM-63)
  - ``em1:N.act_power``           Einphasen-Zähler (Pro EM, EM Gen3)
  - ``switch:N.apower`` / ``pm1:N.apower``  Steckdosen und Schaltaktoren
- Gen1 (3EM, EM, Plug S, 1PM …): ``GET /status``
  - ``emeters[].power`` bzw. ``meters[].power``

Am Hauptzähler gilt: positiv = Netzbezug, negativ = Einspeisung (mit ``invert = true`` umkehrbar).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import aiohttp


@dataclass
class ShellyDevice:
    name: str
    host: str  # IP oder Hostname im Heimnetz, z. B. "192.168.1.40"
    role: str = "load"  # grid = Hauptzähler am Zählerkasten | load = einzelner Verbraucher
    password: str | None = None
    invert: bool = False
    switchable: bool = False  # in der HOME-App schaltbar (bewusst freischalten, z. B. nicht beim Kühlschrank)
    cloud_id: str | None = None  # Geräte-ID in der Shelly Cloud; leer = über die IP automatisch zuordnen


def _num(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def switch_state(status: dict[str, Any]) -> bool | None:
    """Ein/aus einer Steckdose: Gen2+ ``switch:0.output``, Gen1 ``relays[0].ison``."""
    sw = status.get("switch:0")
    if isinstance(sw, dict) and isinstance(sw.get("output"), bool):
        return sw["output"]
    relays = status.get("relays")
    if isinstance(relays, list) and relays and isinstance(relays[0], dict) and isinstance(relays[0].get("ison"), bool):
        return relays[0]["ison"]
    return None


def parse_gen2(status: dict[str, Any]) -> dict[str, Any]:
    em = status.get("em:0")
    if isinstance(em, dict) and _num(em.get("total_act_power")) is not None:
        phases = [_num(em.get(f"{p}_act_power")) for p in "abc"]
        return {"power_w": _num(em["total_act_power"]), "phases_w": [p for p in phases if p is not None]}
    for prefix, key in (("em1:", "act_power"), ("pm1:", "apower"), ("switch:", "apower")):
        values = [
            _num(v.get(key)) for k, v in status.items()
            if k.startswith(prefix) and isinstance(v, dict) and _num(v.get(key)) is not None
        ]
        if values:
            return {"power_w": sum(values), "phases_w": values if len(values) > 1 else []}
    raise ValueError("keine Leistungsmessung gefunden")


def parse_gen1(status: dict[str, Any]) -> dict[str, Any]:
    for key in ("emeters", "meters"):
        meters = [m for m in status.get(key) or [] if isinstance(m, dict) and _num(m.get("power")) is not None]
        if meters:
            values = [float(m["power"]) for m in meters]
            return {"power_w": sum(values), "phases_w": values if len(values) > 1 else []}
    if _num(status.get("total_power")) is not None:
        return {"power_w": float(status["total_power"]), "phases_w": []}
    raise ValueError("keine Leistungsmessung gefunden")


def finish(device: ShellyDevice, status: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    """Schaltzustand ergänzen, Vorzeichen (invert, Verbraucher immer positiv) und Rundung."""
    result["switch_on"] = switch_state(status)
    if device.invert:
        result["power_w"] = -result["power_w"]
        result["phases_w"] = [-p for p in result["phases_w"]]
    if device.role == "load":
        result["power_w"] = abs(result["power_w"])
    result["power_w"] = round(result["power_w"], 1)
    result["phases_w"] = [round(p, 1) for p in result["phases_w"]]
    return result


def parse_any(device: ShellyDevice, status: dict[str, Any]) -> dict[str, Any]:
    """Status gleich welcher Generation (so liefert ihn auch die Cloud)."""
    try:
        result = parse_gen2(status)
    except ValueError:
        result = parse_gen1(status)
    return finish(device, status, result)


class ShellyCloudError(RuntimeError):
    pass


class ShellyCloud:
    """Shelly Cloud Control API: alle Geräte mit einer Abfrage, Schalten über die Cloud.

    Die Cloud erlaubt etwa eine Anfrage pro Sekunde; deshalb ein Abruf für alle Geräte und die Geräteliste
    (ID ↔ Name/IP) nur stündlich.
    """

    LIST_MAX_AGE_S = 3600

    def __init__(self, server: str, key: str):
        server = server.strip().rstrip("/")
        # nur zum Testen gegen einen lokalen Nachbau: http://… bleibt so; sonst immer HTTPS
        self.base = server if server.startswith("http://127.0.0.1") else f"https://{server.removeprefix('https://')}"
        self.key = key.strip()
        self._list: dict[str, dict[str, Any]] = {}
        self._list_at = 0.0

    async def _post(self, session: aiohttp.ClientSession, path: str, **data: Any) -> Any:
        async with session.post(f"{self.base}/{path}", data={"auth_key": self.key, **data}) as resp:
            resp.raise_for_status()
            body = await resp.json(content_type=None)
        if not body.get("isok"):
            raise ShellyCloudError(f"Shelly Cloud: {body.get('errors') or 'Fehler'}")
        return body.get("data") or {}

    async def devices(self, session: aiohttp.ClientSession, now: float) -> dict[str, dict[str, Any]]:
        """Geräteliste (ID → name, ip, type), stündlich neu."""
        if not self._list or now - self._list_at > self.LIST_MAX_AGE_S:
            data = await self._post(session, "interface/device/list")
            devs = data.get("devices") or {}
            self._list = {k: v for k, v in devs.items() if isinstance(v, dict)} if isinstance(devs, dict) else {}
            self._list_at = now
        return self._list

    async def all_status(self, session: aiohttp.ClientSession) -> dict[str, dict[str, Any]]:
        data = await self._post(session, "device/all_status")
        return {k: v for k, v in (data.get("devices_status") or {}).items() if isinstance(v, dict)}

    async def set_switch(self, session: aiohttp.ClientSession, cloud_id: str, on: bool) -> None:
        await self._post(session, "device/relay/control", id=cloud_id, channel=0, turn="on" if on else "off")

    def find_id(self, device: ShellyDevice) -> str | None:
        """Cloud-ID eines Geräts: aus der Config, sonst über die IP (oder den Namen) in der Geräteliste."""
        if device.cloud_id:
            return device.cloud_id
        host = device.host.removeprefix("http://").removeprefix("https://").split("/")[0].split(":")[0]
        for cid, info in self._list.items():
            if info.get("ip") == host:
                return cid
        norm = lambda t: "".join(ch for ch in str(t).lower() if ch.isalnum())  # noqa: E731
        for cid, info in self._list.items():
            if norm(info.get("name", "")) == norm(device.name):
                return cid
        return None


class ShellyClient:
    def __init__(self, device: ShellyDevice):
        self.device = device
        self.gen: int | None = None
        host = device.host if device.host.startswith("http") else f"http://{device.host}"
        self.base = host.rstrip("/")

    def _auth(self) -> dict[str, Any]:
        if not self.device.password:
            return {}
        if self.gen == 1:
            return {"auth": aiohttp.BasicAuth("admin", self.device.password)}
        digest = getattr(aiohttp, "DigestAuthMiddleware", None)  # Gen2+ verlangt Digest-Anmeldung
        if digest is None:
            raise RuntimeError("Passwortschutz bei Gen2-Shelly braucht aiohttp ≥ 3.12")
        return {"middlewares": (digest("admin", self.device.password),)}

    async def read(self, session: aiohttp.ClientSession) -> dict[str, Any]:
        if self.gen is None:
            async with session.get(f"{self.base}/shelly") as resp:
                resp.raise_for_status()
                info = await resp.json(content_type=None)
            self.gen = int(info.get("gen", 1) or 1)
        if self.gen >= 2:
            async with session.get(f"{self.base}/rpc/Shelly.GetStatus", **self._auth()) as resp:
                resp.raise_for_status()
                status = await resp.json(content_type=None)
                result = parse_gen2(status)
        else:
            async with session.get(f"{self.base}/status", **self._auth()) as resp:
                resp.raise_for_status()
                status = await resp.json(content_type=None)
                result = parse_gen1(status)
        return finish(self.device, status, result)

    async def set_switch(self, session: aiohttp.ClientSession, on: bool) -> None:
        """Steckdose schalten: Gen2+ ``/rpc/Switch.Set``, Gen1 ``/relay/0``."""
        if self.gen is None:
            await self.read(session)
        if self.gen >= 2:
            url = f"{self.base}/rpc/Switch.Set?id=0&on={'true' if on else 'false'}"
        else:
            url = f"{self.base}/relay/0?turn={'on' if on else 'off'}"
        async with session.get(url, **self._auth()) as resp:
            resp.raise_for_status()
