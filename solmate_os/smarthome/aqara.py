"""Aqara über die offizielle Aqara Open API (Cloud), für alle Geräte am Hub M3/M2/E1.

Voraussetzung: kostenloses Entwicklerkonto auf developer.aqara.com → Projekt anlegen →
App-ID, Key-ID und App-Key in die config.toml. Anmeldung einmalig mit
``solmate-os aqara-login`` (Bestätigungscode kommt per E-Mail/SMS vom Aqara-Konto).

Geräte werden über ihre „Ressourcen“ gelesen und geschaltet (z. B. 4.1.85 = Kanal 1 ein/aus).
Mit ``solmate-os aqara-resources <did>`` lassen sich alle Ressourcen eines Geräts anzeigen,
etwa um das Türschloss passend einzurichten.
"""

from __future__ import annotations

import hashlib
import secrets
import time
from collections.abc import Callable
from typing import Any

import aiohttp

from .model import (
    BLIND, BRIGHTNESS, COLOR_TEMP, LIGHT, LOCK, LOCKING, ON_OFF, OTHER, PLUG, POSITION, REMOTE, SENSOR, SWITCH,
    Device, IntegrationError, Scene,
)

REGIONS = {
    "ger": "open-ger.aqara.com",   # Europa
    "usa": "open-usa.aqara.com",
    "cn": "open-cn.aqara.com",
    "kr": "open-kr.aqara.com",
    "ru": "open-ru.aqara.com",
    "sg": "open-sg.aqara.com",
}
CHANNELS = ("4.1.85", "4.2.85", "4.3.85")
BATTERY = "8.0.2001"
EXPIRED = {108, 109}  # Token abgelaufen / ungültig


def sign(headers: dict[str, str], app_key: str) -> str:
    parts = []
    if headers.get("Accesstoken"):
        parts.append(f"Accesstoken={headers['Accesstoken']}")
    parts += [f"Appid={headers['Appid']}", f"Keyid={headers['Keyid']}", f"Nonce={headers['Nonce']}", f"Time={headers['Time']}"]
    return hashlib.md5(("&".join(parts) + app_key).lower().encode()).hexdigest()


def classify(model: str) -> str:
    m = model.lower()
    if ".lock" in m:
        return LOCK
    if ".plug" in m or "outlet" in m:
        return PLUG
    if ".switch" in m or ".ctrl_" in m or "relay" in m:
        return SWITCH
    if ".light" in m or ".bulb" in m or "ledstrip" in m:
        return LIGHT
    if "curtain" in m or "blind" in m or "roller" in m:
        return BLIND
    if "remote" in m or "button" in m or "86sw" in m or "cube" in m:
        return REMOTE
    if any(k in m for k in ("sensor", "weather", "magnet", "motion", "airm", "flood", "smoke", ".ht", "presence")):
        return SENSOR
    return OTHER


def _num(v: Any, scale: float = 1.0) -> float | None:
    try:
        return round(float(v) / scale, 1)
    except (TypeError, ValueError):
        return None


class AqaraCloud:
    key = "aqara"
    title = "Aqara"

    def __init__(
        self,
        cfg: dict[str, Any],
        load_tokens: Callable[[], dict[str, Any] | None],
        save_tokens: Callable[[dict[str, Any]], None],
        *,
        session: aiohttp.ClientSession | None = None,
        base_url: str | None = None,
    ):
        missing = [k for k in ("app_id", "key_id", "app_key") if not cfg.get(k)]
        if missing:
            raise IntegrationError(f"Aqara: {', '.join(missing)} fehlt in der config.toml")
        self.app_id, self.key_id, self.app_key = cfg["app_id"], cfg["key_id"], cfg["app_key"]
        region = cfg.get("region", "ger")
        if region not in REGIONS:
            raise IntegrationError(f"Aqara: unbekannte Region {region!r}")
        self.url = base_url or f"https://{REGIONS[region]}/v3.0/open/api"
        self.poll_s = float(cfg.get("poll_s", 30))
        self.locks: dict[str, dict[str, Any]] = {str(lk["did"]): lk for lk in cfg.get("locks", []) if lk.get("did")}
        self._load, self._save = load_tokens, save_tokens
        self._session = session
        self._own_session = session is None
        self._models: dict[str, str] = {}

    async def start(self) -> None:
        if self._session is None:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15))

    async def stop(self) -> None:
        if self._own_session and self._session:
            await self._session.close()

    # --- Protokoll --------------------------------------------------------------------------------

    async def _post(self, intent: str, data: Any, token: str | None) -> dict[str, Any]:
        if self._session is None:
            await self.start()
        assert self._session is not None
        headers = {"Appid": self.app_id, "Keyid": self.key_id, "Nonce": secrets.token_hex(8),
                   "Time": str(int(time.time() * 1000)), "Lang": "de"}
        if token:
            headers["Accesstoken"] = token
        headers["Sign"] = sign(headers, self.app_key)
        try:
            async with self._session.post(self.url, json={"intent": intent, "data": data}, headers=headers) as r:
                if r.status >= 400:
                    raise IntegrationError(f"Aqara-Server: Fehler {r.status}")
                return await r.json(content_type=None)
        except aiohttp.ClientError as err:
            raise IntegrationError(f"Aqara-Server nicht erreichbar ({err.__class__.__name__})") from err

    async def call(self, intent: str, data: Any) -> Any:
        tokens = self._load()
        if not tokens or not tokens.get("access_token"):
            raise IntegrationError("Aqara: nicht angemeldet – bitte `solmate-os aqara-login` ausführen")
        if tokens.get("expires_at", 0) - time.time() < 24 * 3600:
            tokens = await self.refresh(tokens)
        body = await self._post(intent, data, tokens["access_token"])
        if body.get("code") in EXPIRED:
            tokens = await self.refresh(tokens)
            body = await self._post(intent, data, tokens["access_token"])
        if body.get("code") != 0:
            raise IntegrationError(f"Aqara ({intent}): {body.get('message') or body.get('code')}")
        return body.get("result")

    async def refresh(self, tokens: dict[str, Any]) -> dict[str, Any]:
        body = await self._post("config.auth.refreshToken", {"refreshToken": tokens.get("refresh_token")}, None)
        if body.get("code") != 0:
            raise IntegrationError("Aqara: Anmeldung abgelaufen – bitte `solmate-os aqara-login` erneut ausführen")
        return self._store(body["result"])

    def _store(self, res: dict[str, Any]) -> dict[str, Any]:
        tokens = {"access_token": res["accessToken"], "refresh_token": res["refreshToken"],
                  "expires_at": time.time() + float(res.get("expiresIn", 7 * 86400))}
        self._save(tokens)
        return tokens

    async def request_code(self, account: str) -> None:
        body = await self._post("config.auth.getAuthCode",
                                {"account": account, "accountType": 0, "accessTokenValidity": "1y"}, None)
        if body.get("code") != 0:
            raise IntegrationError(f"Aqara: {body.get('message')}")

    async def login(self, account: str, code: str) -> None:
        body = await self._post("config.auth.getToken", {"authCode": code, "account": account, "accountType": 0}, None)
        if body.get("code") != 0:
            raise IntegrationError(f"Aqara: {body.get('message')}")
        self._store(body["result"])

    # --- Abfragen ---------------------------------------------------------------------------------

    async def _paged(self, intent: str, data: dict[str, Any]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        page = 1
        while True:
            res = await self.call(intent, {**data, "pageNum": page, "pageSize": 100}) or {}
            items = res.get("data", []) if isinstance(res, dict) else res
            out += items
            total = res.get("totalCount", len(out)) if isinstance(res, dict) else len(out)
            if not items or len(out) >= total:
                return out
            page += 1

    async def positions(self) -> dict[str, str]:
        names: dict[str, str] = {}
        homes = await self._paged("query.position.info", {"parentPositionId": ""})
        for h in homes:
            names[h["positionId"]] = h.get("positionName", "")
            for room in await self._paged("query.position.info", {"parentPositionId": h["positionId"]}):
                names[room["positionId"]] = room.get("positionName", "")
        return names

    async def resource_values(self, dids: list[str]) -> dict[str, dict[str, str]]:
        out: dict[str, dict[str, str]] = {}
        for i in range(0, len(dids), 50):
            res = await self.call("query.resource.value", {"resources": [{"subjectId": d} for d in dids[i:i + 50]]}) or []
            for item in res:
                out.setdefault(item["subjectId"], {})[item["resourceId"]] = item.get("value")
        return out

    async def devices(self) -> list[Device]:
        raw = await self._paged("query.device.info", {"dids": [], "positionId": ""})
        rooms = await self.positions()
        values = await self.resource_values([d["did"] for d in raw])
        out: list[Device] = []
        for d in raw:
            did, model = d["did"], d.get("model", "")
            self._models[did] = model
            out += self._parse(d, values.get(did, {}), rooms.get(d.get("positionId", "")))
        return out

    def _parse(self, d: dict[str, Any], v: dict[str, str], room: str | None) -> list[Device]:
        did, model, name = d["did"], d.get("model", ""), d.get("deviceName") or d.get("model", "Aqara")
        online = d.get("state", 1) == 1
        kind = LOCK if did in self.locks else classify(model)
        base: dict[str, Any] = {}
        if BATTERY in v:
            base["battery"] = _num(v[BATTERY])

        def dev(nid: str, nm: str, k: str, caps: set[str], state: dict[str, Any]) -> Device:
            return Device(f"aqara:{nid}", self.key, nid, nm, k, room, online, caps, {**base, **state}, model=model)

        if kind == LOCK:
            return [self._lock(d, v, dev)]
        if kind in (PLUG, SWITCH, OTHER):
            channels = [c for c in CHANNELS if c in v]
            if not channels:
                return [dev(did, name, SENSOR if kind == OTHER else kind, set(), {})]
            devs = []
            for n, ch in enumerate(channels, 1):
                state: dict[str, Any] = {"on": v[ch] == "1"}
                if kind == PLUG and "0.12.85" in v:
                    state["power_w"] = _num(v["0.12.85"])
                nm = name if len(channels) == 1 else f"{name} {n}"
                devs.append(dev(did if len(channels) == 1 else f"{did}#{ch}", nm, PLUG if kind == PLUG else SWITCH, {ON_OFF}, state))
            return devs
        if kind == LIGHT:
            caps, state = {ON_OFF}, {"on": v.get("4.1.85") == "1"}
            if "14.1.85" in v:
                caps.add(BRIGHTNESS)
                state["brightness"] = _num(v["14.1.85"])
            if "14.2.85" in v and _num(v["14.2.85"]):
                caps.add(COLOR_TEMP)
                state.update(color_temp=round(1_000_000 / float(v["14.2.85"])), color_temp_min=2700, color_temp_max=6500)
            return [dev(did, name, LIGHT, caps, state)]
        if kind == BLIND:
            return [dev(did, name, BLIND, {POSITION}, {"position": _num(v.get("1.1.85"))})]
        state = {}
        if "0.1.85" in v:
            state["temperature_c"] = _num(v["0.1.85"], 100)
        if "0.2.85" in v:
            state["humidity"] = _num(v["0.2.85"], 100)
        if "3.1.85" in v:
            state["contact_open" if "magnet" in model else "motion"] = v["3.1.85"] == "1"
        return [dev(did, name, kind if kind in (SENSOR, REMOTE) else SENSOR, set(), state)]

    def _lock(self, d: dict[str, Any], v: dict[str, str], dev) -> Device:
        cfg = self.locks.get(d["did"], {})
        state: dict[str, Any] = {}
        res = cfg.get("state_resource")
        if res and res in v:
            locked_vals = [str(x) for x in cfg.get("locked_values", ["1"])]
            state["locked"] = str(v[res]) in locked_vals
        else:
            state["locked"] = None  # unbekannt, bis state_resource eingerichtet ist
        if cfg.get("battery_resource") in v:
            state["battery"] = _num(v[cfg["battery_resource"]])
        if cfg.get("door_resource") in v:
            state["door_open"] = str(v[cfg["door_resource"]]) in [str(x) for x in cfg.get("door_open_values", ["1"])]
        can_control = bool(cfg.get("lock_scene") or cfg.get("unlock_scene") or cfg.get("control_resource"))
        name = cfg.get("name") or d.get("deviceName") or "Türschloss"
        return dev(d["did"], name, LOCK, {LOCKING} if can_control else set(), state)

    async def scenes(self) -> list[Scene]:
        out: dict[str, Scene] = {}
        homes = await self._paged("query.position.info", {"parentPositionId": ""})
        for h in homes or [{"positionId": ""}]:
            for s in await self._paged("query.scene.listByPositionId", {"positionId": h["positionId"]}):
                sid = s.get("sceneId")
                if sid:
                    out[sid] = Scene(f"aqara:{sid}", self.key, sid, s.get("name", "Szene"), "✨")
        return list(out.values())

    # --- Steuern ----------------------------------------------------------------------------------

    async def write(self, did: str, resources: dict[str, Any]) -> None:
        await self.call("write.resource.device", [
            {"subjectId": did, "resources": [{"resourceId": k, "value": str(val)} for k, val in resources.items()]}
        ])

    async def set(self, device: Device, changes: dict[str, Any]) -> None:
        did, _, channel = device.native_id.partition("#")
        if "locked" in changes:
            await self._set_lock(did, bool(changes["locked"]))
            return
        res: dict[str, Any] = {}
        if "on" in changes:
            res[channel or "4.1.85"] = 1 if changes["on"] else 0
        if "brightness" in changes:
            res["14.1.85"] = int(changes["brightness"])
        if "color_temp" in changes:
            res["14.2.85"] = round(1_000_000 / float(changes["color_temp"]))
        if "position" in changes:
            res["1.2.85"] = int(changes["position"])
        if res:
            await self.write(did, res)

    async def _set_lock(self, did: str, locked: bool) -> None:
        cfg = self.locks.get(did, {})
        scene = cfg.get("lock_scene" if locked else "unlock_scene")
        if scene:
            await self.run_scene(str(scene))
            return
        if cfg.get("control_resource"):
            value = cfg.get("lock_value" if locked else "unlock_value")
            if value is None:
                raise IntegrationError(f"Türschloss: {'lock_value' if locked else 'unlock_value'} fehlt in der config.toml")
            await self.write(did, {cfg["control_resource"]: value})
            return
        raise IntegrationError("Türschloss: Steuerung nicht eingerichtet (lock_scene/unlock_scene in der config.toml)")

    async def action(self, device: Device, action: str, params: dict[str, Any]) -> None:
        raise IntegrationError("Aktion wird von Aqara nicht unterstützt")

    async def run_scene(self, native_id: str) -> None:
        await self.call("config.scene.run", {"sceneId": native_id})
