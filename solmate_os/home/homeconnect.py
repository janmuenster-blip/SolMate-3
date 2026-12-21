"""Home Connect (Bosch, Siemens, Neff, Gaggenau …) über die offizielle Cloud-API.

Voraussetzung: kostenloses Konto auf developer.home-connect.com → Anwendung registrieren
(OAuth-Flow „Device Flow“) → Client-ID und Client-Secret in die config.toml.
Anmeldung einmalig mit ``solmate-os homeconnect-login``.

Die API erlaubt nur 1000 Aufrufe pro Tag. Deshalb wird selten komplett abgefragt; Änderungen
kommen live über den Ereignis-Strom (Server-Sent Events).
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

import aiohttp

from .model import APPLIANCE, POWER, PROGRAM, Device, IntegrationError, Scene

log = logging.getLogger(__name__)
API = "https://api.home-connect.com"
MIME = "application/vnd.bsh.sdk.v1+json"
SCOPE = "IdentifyAppliance Monitor Control Settings"
OPERATION = {
    "Inactive": "Aus", "Ready": "Bereit", "DelayedStart": "Startzeit gesetzt", "Run": "Läuft", "Pause": "Pausiert",
    "ActionRequired": "Aktion nötig", "Finished": "Fertig", "Error": "Fehler", "Aborting": "Bricht ab",
}
TYPES = {"Washer": "Waschmaschine", "Dryer": "Trockner", "WasherDryer": "Waschtrockner", "Dishwasher": "Geschirrspüler",
         "Oven": "Backofen", "CoffeeMaker": "Kaffeevollautomat", "FridgeFreezer": "Kühlschrank", "Hood": "Dunstabzug",
         "Hob": "Kochfeld", "CleaningRobot": "Saugroboter", "CookProcessor": "Küchenmaschine"}


def last(key: str | None) -> str | None:
    return key.rsplit(".", 1)[-1] if key else None


async def device_login(client_id: str, client_secret: str | None, show: Callable[[str, str], Awaitable[None] | None],
                       *, base: str = API) -> dict[str, Any]:
    """Device Flow: zeigt Adresse und Code, wartet auf die Freigabe im Browser und liefert die Token."""
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as s:
        async with s.post(f"{base}/security/oauth/device_authorization", data={"client_id": client_id, "scope": SCOPE}) as r:
            if r.status >= 400:
                raise IntegrationError(f"Home Connect: Anmeldung nicht möglich ({r.status}: {(await r.text())[:200]})")
            auth = await r.json()
        res = show(auth.get("verification_uri_complete") or auth["verification_uri"], auth["user_code"])
        if asyncio.iscoroutine(res):
            await res
        interval = float(auth.get("interval", 5))
        deadline = time.time() + float(auth.get("expires_in", 300))
        data = {"grant_type": "device_code", "device_code": auth["device_code"], "client_id": client_id}
        if client_secret:
            data["client_secret"] = client_secret
        while time.time() < deadline:
            await asyncio.sleep(interval)
            async with s.post(f"{base}/security/oauth/token", data=data) as r:
                body = await r.json(content_type=None)
            if r.status < 400 and "access_token" in body:
                return {"access_token": body["access_token"], "refresh_token": body.get("refresh_token"),
                        "expires_at": time.time() + float(body.get("expires_in", 86400))}
            err = body.get("error")
            if err == "slow_down":
                interval += 5
            elif err != "authorization_pending":
                raise IntegrationError(f"Home Connect: {body.get('error_description') or err}")
    raise IntegrationError("Home Connect: Zeit für die Freigabe abgelaufen")


class HomeConnect:
    key = "homeconnect"
    title = "Home Connect"
    poll_s = 60.0          # liest nur den Zwischenspeicher; die API wird seltener gefragt
    full_refresh_s = 1800.0

    def __init__(self, cfg: dict[str, Any], load_tokens: Callable[[], dict[str, Any] | None],
                 save_tokens: Callable[[dict[str, Any]], None], *, session: aiohttp.ClientSession | None = None,
                 base_url: str = API, events: bool = True):
        if not cfg.get("client_id"):
            raise IntegrationError("Home Connect: client_id fehlt in der config.toml")
        self.client_id = cfg["client_id"]
        self.client_secret = cfg.get("client_secret")
        self.rooms: dict[str, str] = dict(cfg.get("rooms", {}))  # haId → Raum
        self.base = base_url
        self._load, self._save = load_tokens, save_tokens
        self._session = session
        self._own_session = session is None
        self._events = events
        self._event_task: asyncio.Task | None = None
        self._cache: dict[str, Device] = {}
        self._fetched = 0.0
        self._dirty: set[str] = set()

    async def start(self) -> None:
        if self._session is None:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20))
        if self._events and self._event_task is None:
            self._event_task = asyncio.create_task(self._event_loop(), name="homeconnect-events")

    async def stop(self) -> None:
        if self._event_task:
            self._event_task.cancel()
            try:
                await self._event_task
            except (asyncio.CancelledError, Exception):
                pass
        if self._own_session and self._session:
            await self._session.close()

    # --- Protokoll --------------------------------------------------------------------------------

    async def _token(self) -> str:
        tokens = self._load()
        if not tokens or not tokens.get("access_token"):
            raise IntegrationError("Home Connect: nicht angemeldet – bitte `solmate-os homeconnect-login` ausführen")
        if tokens.get("expires_at", 0) - time.time() < 300:
            assert self._session is not None
            data = {"grant_type": "refresh_token", "refresh_token": tokens.get("refresh_token")}
            if self.client_secret:
                data["client_secret"] = self.client_secret
            async with self._session.post(f"{self.base}/security/oauth/token", data=data) as r:
                body = await r.json(content_type=None)
            if r.status >= 400 or "access_token" not in body:
                raise IntegrationError("Home Connect: Anmeldung abgelaufen – bitte `solmate-os homeconnect-login`")
            tokens = {"access_token": body["access_token"],
                      "refresh_token": body.get("refresh_token", tokens.get("refresh_token")),
                      "expires_at": time.time() + float(body.get("expires_in", 86400))}
            self._save(tokens)
        return tokens["access_token"]

    async def _req(self, method: str, path: str, body: Any = None, *, ok404: bool = False) -> Any:
        assert self._session is not None
        headers = {"Authorization": f"Bearer {await self._token()}", "Accept": MIME, "Accept-Language": "de-DE"}
        if body is not None:
            headers["Content-Type"] = MIME
        try:
            async with self._session.request(method, f"{self.base}/api{path}", headers=headers,
                                             data=json.dumps(body) if body is not None else None) as r:
                if r.status == 404 and ok404:
                    return None
                if r.status == 429:
                    raise IntegrationError("Home Connect: Tageslimit der API erreicht – später wieder")
                if r.status >= 400:
                    try:
                        desc = (await r.json(content_type=None)).get("error", {}).get("description")
                    except Exception:  # noqa: BLE001
                        desc = None
                    raise IntegrationError(f"Home Connect: {desc or f'Fehler {r.status}'}")
                if r.status == 204:
                    return None
                return await r.json(content_type=None)
        except aiohttp.ClientError as err:
            raise IntegrationError(f"Home Connect nicht erreichbar ({err.__class__.__name__})") from err

    # --- Abfragen ---------------------------------------------------------------------------------

    async def _fetch(self, app: dict[str, Any]) -> Device:
        ha = app["haId"]
        typ = app.get("type", "")
        name = app.get("name") or TYPES.get(typ, typ)
        state: dict[str, Any] = {"appliance_type": TYPES.get(typ, typ), "brand": app.get("brand")}
        dev = Device(f"homeconnect:{ha}", self.key, ha, name, APPLIANCE, self.rooms.get(ha), bool(app.get("connected")),
                     {POWER, PROGRAM}, state, model=app.get("vib"))
        if not app.get("connected"):
            state["operation"] = "Nicht verbunden"
            return dev
        status = await self._req("GET", f"/homeappliances/{ha}/status", ok404=True) or {}
        for item in status.get("data", {}).get("status", []):
            self._apply(dev, item["key"], item.get("value"))
        settings = await self._req("GET", f"/homeappliances/{ha}/settings", ok404=True) or {}
        for item in settings.get("data", {}).get("settings", []):
            self._apply(dev, item["key"], item.get("value"))
        if state.get("operation") in ("Läuft", "Pausiert", "Startzeit gesetzt", "Aktion nötig"):
            prog = await self._req("GET", f"/homeappliances/{ha}/programs/active", ok404=True)
            if prog:
                data = prog.get("data", {})
                self._apply(dev, "program", data.get("key"))
                for opt in data.get("options", []):
                    self._apply(dev, opt["key"], opt.get("value"))
        else:
            state.update(program=None, remaining_s=None, progress=None)
        return dev

    @staticmethod
    def _apply(dev: Device, key: str, value: Any) -> None:
        st = dev.state
        if key == "BSH.Common.Status.OperationState":
            st["operation"] = OPERATION.get(last(value) or "", last(value))
            if last(value) in ("Ready", "Inactive", "Finished"):
                st.update(remaining_s=None, progress=None)
        elif key == "BSH.Common.Setting.PowerState":
            st["power"] = last(value) == "On"
        elif key == "BSH.Common.Status.DoorState":
            st["door_open"] = last(value) == "Open"
        elif key == "BSH.Common.Status.RemoteControlStartAllowed":
            st["remote_start"] = bool(value)
        elif key in ("program", "BSH.Common.Root.ActiveProgram"):
            st["program"] = last(value)
        elif key == "BSH.Common.Option.RemainingProgramTime":
            st["remaining_s"] = value
        elif key == "BSH.Common.Option.ProgramProgress":
            st["progress"] = value

    async def devices(self) -> list[Device]:
        if time.time() - self._fetched > self.full_refresh_s or not self._cache:
            body = await self._req("GET", "/homeappliances")
            apps = body.get("data", {}).get("homeappliances", [])
            self._cache = {a["haId"]: await self._fetch(a) for a in apps}
            self._fetched = time.time()
            self._dirty.clear()
        elif self._dirty:
            body = await self._req("GET", "/homeappliances")
            for a in body.get("data", {}).get("homeappliances", []):
                if a["haId"] in self._dirty:
                    self._cache[a["haId"]] = await self._fetch(a)
            self._dirty.clear()
        return [Device(d.id, d.integration, d.native_id, d.name, d.kind, d.room, d.online, set(d.caps), dict(d.state), d.model)
                for d in self._cache.values()]

    async def scenes(self) -> list[Scene]:
        return []

    # --- Live-Ereignisse --------------------------------------------------------------------------

    def handle_event(self, event: str, data: str) -> None:
        if event in ("KEEP-ALIVE", "") or not data:
            return
        try:
            payload = json.loads(data)
        except json.JSONDecodeError:
            return
        ha = payload.get("haId")
        dev = self._cache.get(ha) if ha else None
        if event in ("CONNECTED", "DISCONNECTED", "PAIRED", "DEPAIRED"):
            if dev:
                dev.online = event in ("CONNECTED", "PAIRED")
            if ha:
                self._dirty.add(ha)
            return
        if dev is None:
            return
        for item in payload.get("items", []):
            self._apply(dev, item.get("key", ""), item.get("value"))
        if event == "EVENT" and any(i.get("key", "").endswith("ProgramFinished") for i in payload.get("items", [])):
            dev.state["operation"] = "Fertig"

    async def _event_loop(self) -> None:
        backoff = 10.0
        while True:
            try:
                assert self._session is not None
                headers = {"Authorization": f"Bearer {await self._token()}", "Accept": "text/event-stream"}
                timeout = aiohttp.ClientTimeout(total=None, sock_read=120)
                async with self._session.get(f"{self.base}/api/homeappliances/events", headers=headers, timeout=timeout) as r:
                    if r.status >= 400:
                        raise IntegrationError(f"Ereignis-Strom: Fehler {r.status}")
                    backoff = 10.0
                    event, data = "", []
                    async for raw in r.content:
                        line = raw.decode("utf-8", "replace").rstrip("\r\n")
                        if not line:
                            self.handle_event(event, "\n".join(data))
                            event, data = "", []
                        elif line.startswith("event:"):
                            event = line[6:].strip()
                        elif line.startswith("data:"):
                            data.append(line[5:].strip())
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001
                log.info("Home Connect Ereignis-Strom unterbrochen: %s", err)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 600.0)

    # --- Steuern ----------------------------------------------------------------------------------

    async def set(self, device: Device, changes: dict[str, Any]) -> None:
        if "power" not in changes:
            return
        ha = device.native_id
        key = "BSH.Common.Setting.PowerState"
        wanted = ["On"] if changes["power"] else ["Off", "Standby"]
        last_err: Exception | None = None
        for value in wanted:  # Waschmaschinen kennen kein „Off“, sondern nur „Standby“ – oder gar nichts
            try:
                await self._req("PUT", f"/homeappliances/{ha}/settings/{key}",
                                {"data": {"key": key, "value": f"BSH.Common.EnumType.PowerState.{value}"}})
                self._dirty.add(ha)
                return
            except IntegrationError as err:
                last_err = err
        raise last_err or IntegrationError("Home Connect: Schalten nicht möglich")

    async def action(self, device: Device, action: str, params: dict[str, Any]) -> None:
        if action != "stop":
            raise IntegrationError("Aktion wird von Home Connect nicht unterstützt")
        await self._req("DELETE", f"/homeappliances/{device.native_id}/programs/active")
        self._dirty.add(device.native_id)

    async def run_scene(self, native_id: str) -> None:
        raise IntegrationError("Home Connect hat keine Szenen")
