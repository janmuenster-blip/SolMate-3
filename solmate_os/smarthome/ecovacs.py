"""Ecovacs Deebot (z. B. T90 Pro Omni) über die Ecovacs-Cloud.

Ecovacs bietet keine offizielle lokale Schnittstelle. Genutzt wird die Bibliothek
``deebot-client`` (dieselbe wie in Home Assistant, Extra: ``pip install ".[ecovacs]"``,
braucht Python 3.13). Anmeldung mit dem Ecovacs-Konto der App.
"""

from __future__ import annotations

import hashlib
import logging
from typing import Any

import aiohttp

from .model import CLEAN, VACUUM, Device, IntegrationError, Scene

log = logging.getLogger(__name__)
STATES = {1: "Bereit", 2: "Saugt", 3: "Fährt zur Station", 4: "In der Station", 5: "Fehler", 6: "Pausiert"}


class Ecovacs:
    key = "ecovacs"
    title = "Ecovacs"
    poll_s = 30.0  # Werte kommen live per MQTT; die Abfrage liest nur den Zwischenstand

    def __init__(self, cfg: dict[str, Any]):
        if not cfg.get("account") or not cfg.get("password"):
            raise IntegrationError("Ecovacs: account und password (bzw. ECOVACS_PASSWORD) fehlen in der config.toml")
        self.account = cfg["account"]
        self.password = cfg["password"]
        self.country = str(cfg.get("country", "DE")).upper()
        self.room = cfg.get("room")
        self._session: aiohttp.ClientSession | None = None
        self._mqtt: Any = None
        self._bots: dict[str, Any] = {}
        self._state: dict[str, dict[str, Any]] = {}
        self._names: dict[str, str] = {}

    async def start(self) -> None:
        try:
            from deebot_client.api_client import ApiClient
            from deebot_client.authentication import Authenticator, create_rest_config
            from deebot_client.device import Device as Bot
            from deebot_client.events import BatteryEvent, ErrorEvent, RoomsEvent, StateEvent
            from deebot_client.mqtt_client import MqttClient, create_mqtt_config
        except ImportError as err:
            raise IntegrationError('Ecovacs: Paket fehlt – `pip install ".[ecovacs]"` (Python 3.13 nötig)') from err
        self._session = aiohttp.ClientSession()
        device_id = hashlib.md5(f"solmate-os:{self.account}".encode()).hexdigest()
        rest = create_rest_config(self._session, device_id=device_id, alpha_2_country=self.country)
        auth = Authenticator(rest, self.account, hashlib.md5(self.password.encode()).hexdigest())
        try:
            devices = await ApiClient(auth).get_devices()
        except Exception as err:  # noqa: BLE001
            raise IntegrationError(f"Ecovacs: Anmeldung fehlgeschlagen ({err.__class__.__name__})") from err
        if not devices.mqtt:
            raise IntegrationError("Ecovacs: kein unterstützter Saugroboter im Konto gefunden")
        self._mqtt = MqttClient(create_mqtt_config(device_id=device_id, country=self.country), auth)
        for info in devices.mqtt:
            bot = Bot(info, auth)
            await bot.initialize(self._mqtt)
            did = str(bot.device_info.get("did"))
            self._bots[did] = bot
            self._names[did] = bot.device_info.get("nick") or bot.device_info.get("deviceName") or "Saugroboter"
            st = self._state.setdefault(did, {"status": None, "battery": None, "rooms": [], "error": None})

            async def on_battery(ev: BatteryEvent, st=st) -> None:
                st["battery"] = ev.value

            async def on_state(ev: StateEvent, st=st) -> None:
                st["status"] = STATES.get(int(ev.state), str(ev.state))

            async def on_error(ev: ErrorEvent, st=st) -> None:
                st["error"] = None if not ev.code else (ev.description or f"Fehler {ev.code}")

            async def on_rooms(ev: RoomsEvent, st=st) -> None:
                st["rooms"] = [{"id": r.id, "name": r.name} for r in ev.rooms]

            bot.events.subscribe(BatteryEvent, on_battery)
            bot.events.subscribe(StateEvent, on_state)
            bot.events.subscribe(ErrorEvent, on_error)
            if getattr(bot.capabilities, "map", None):
                bot.events.subscribe(RoomsEvent, on_rooms)

    async def stop(self) -> None:
        for bot in self._bots.values():
            try:
                await bot.teardown()
            except Exception:  # noqa: BLE001
                pass
        if self._mqtt is not None:
            try:
                await self._mqtt.disconnect()
            except Exception:  # noqa: BLE001
                pass
        if self._session:
            await self._session.close()

    async def devices(self) -> list[Device]:
        out = []
        for did, bot in self._bots.items():
            st = dict(self._state.get(did, {}))
            online = getattr(bot, "available", True)
            out.append(Device(f"ecovacs:{did}", self.key, did, self._names[did], VACUUM, self.room, bool(online),
                              {CLEAN}, st, model=bot.device_info.get("deviceName")))
        return out

    async def scenes(self) -> list[Scene]:
        return []

    async def set(self, device: Device, changes: dict[str, Any]) -> None:
        raise IntegrationError("Saugroboter: bitte die Aktionen (Saugen, Pause, Station) nutzen")

    async def action(self, device: Device, action: str, params: dict[str, Any]) -> None:
        from deebot_client.models import CleanAction, CleanMode

        bot = self._bots.get(device.native_id)
        if bot is None:
            raise IntegrationError("Saugroboter nicht gefunden")
        caps = bot.capabilities
        if action == "clean":
            rooms = [int(r) for r in params.get("rooms") or []]
            if rooms:
                if not caps.clean.action.area:
                    raise IntegrationError("Dieser Roboter kann keine einzelnen Räume reinigen")
                cmd = caps.clean.action.area(CleanMode.SPOT_AREA, ",".join(map(str, rooms)), int(params.get("passes", 1)))
            else:
                cmd = caps.clean.action.command(CleanAction.START)
        elif action == "pause":
            cmd = caps.clean.action.command(CleanAction.PAUSE)
        elif action == "resume":
            cmd = caps.clean.action.command(CleanAction.RESUME)
        elif action == "dock":
            cmd = caps.charge.execute()
        elif action == "locate":
            cmd = caps.play_sound.execute()
        else:
            raise IntegrationError(f"Saugroboter: unbekannte Aktion {action!r}")
        await bot.execute_command(cmd)

    async def run_scene(self, native_id: str) -> None:
        raise IntegrationError("Ecovacs hat keine Szenen")
