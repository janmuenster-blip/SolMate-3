"""IKEA DIRIGERA: lokale REST-API des Hubs (https://<ip>:8443/v1).

Kopplung einmalig mit ``solmate-os ikea-pair --host <ip>`` (Aktionstaste am Hub drücken).
Der Hub nutzt ein selbst signiertes Zertifikat, deshalb wird es nicht geprüft – die Verbindung
bleibt trotzdem verschlüsselt und läuft nur im Heimnetz.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import socket
import string
from typing import Any

import aiohttp

from .model import (
    BLIND, BRIGHTNESS, COLOR_TEMP, LIGHT, ON_OFF, OTHER, PLUG, POSITION, REMOTE, SENSOR, Device, IntegrationError, Scene,
)

ALPHABET = f"_-~.{string.ascii_letters}{string.digits}"
SKIP_TYPES = {"gateway", "speaker", "repeater"}  # Sonos-Lautsprecher kommen direkt über die Sonos-Anbindung
ICONS = {"scenes_cutlery": "🍽️", "scenes_book": "📖", "scenes_clapper": "🎬", "scenes_sleep": "🌙",
         "scenes_sun": "☀️", "scenes_arrive_home": "🏠", "scenes_leave_home": "🚪", "scenes_party": "🎉",
         "scenes_heart": "❤️", "scenes_relax": "🛋️", "scenes_wake_up": "⏰", "scenes_tv": "📺"}


def _kelvin(v: int | None) -> int | None:
    if v is None:
        return None
    return round(1_000_000 / v) if 0 < v < 1000 else int(v)  # manche Lampen melden Mired


def code_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


async def pair(host: str, wait_for_button) -> str:
    """Koppelt mit dem Hub und gibt den Zugriffs-Token zurück. ``wait_for_button`` wird aufgerufen,
    sobald die Aktionstaste am Hub gedrückt werden soll."""
    verifier = "".join(secrets.choice(ALPHABET) for _ in range(128))
    base = f"https://{host}:8443/v1"
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as s:
        params = {"audience": "homesmart.local", "response_type": "code",
                  "code_challenge": code_challenge(verifier), "code_challenge_method": "S256"}
        async with s.get(f"{base}/oauth/authorize", params=params, ssl=False) as r:
            r.raise_for_status()
            code = (await r.json())["code"]
        await wait_for_button()
        data = {"code": code, "name": socket.gethostname(), "grant_type": "authorization_code", "code_verifier": verifier}
        async with s.post(f"{base}/oauth/token", data=data, ssl=False) as r:
            if r.status >= 400:
                raise IntegrationError(f"Kopplung fehlgeschlagen ({r.status}) – Taste rechtzeitig gedrückt?")
            return (await r.json())["access_token"]


def parse_device(d: dict[str, Any]) -> Device | None:
    typ, dtype = d.get("type", ""), d.get("deviceType", "")
    if typ in SKIP_TYPES or dtype in SKIP_TYPES or d.get("isHidden"):
        return None
    a = d.get("attributes", {})
    can = set(d.get("capabilities", {}).get("canReceive", []))
    caps: set[str] = set()
    state: dict[str, Any] = {}
    if "batteryPercentage" in a:
        state["battery"] = a["batteryPercentage"]
    if typ == "light":
        kind = LIGHT
        caps.add(ON_OFF)
        state["on"] = bool(a.get("isOn"))
        if "lightLevel" in can:
            caps.add(BRIGHTNESS)
            state["brightness"] = a.get("lightLevel")
        if "colorTemperature" in can:
            caps.add(COLOR_TEMP)
            bounds = [k for k in (_kelvin(a.get("colorTemperatureMin")), _kelvin(a.get("colorTemperatureMax"))) if k]
            state["color_temp"] = _kelvin(a.get("colorTemperature"))
            if bounds:
                state["color_temp_min"], state["color_temp_max"] = min(bounds), max(bounds)
    elif dtype == "outlet" or typ == "outlet":
        kind = PLUG
        caps.add(ON_OFF)
        state["on"] = bool(a.get("isOn"))
        if "currentActivePower" in a:
            state["power_w"] = a["currentActivePower"]
        if "totalEnergyConsumed" in a:
            state["energy_kwh"] = a["totalEnergyConsumed"]
    elif typ == "blinds" or dtype == "blinds":
        kind = BLIND
        caps.add(POSITION)
        level = a.get("blindsCurrentLevel")
        state["position"] = None if level is None else 100 - level  # IKEA: 0 = offen, App: 100 = offen
    elif typ == "controller" or dtype in ("lightController", "blindsController", "shortcutController", "soundController"):
        kind = REMOTE
    elif typ == "sensor" or dtype.endswith("Sensor"):
        kind = SENSOR
        for src, dst in (("currentTemperature", "temperature_c"), ("currentRH", "humidity"), ("currentPM25", "pm25"),
                         ("isOpen", "contact_open"), ("isDetected", "motion"), ("waterLeakDetected", "leak"),
                         ("illuminance", "lux")):
            if src in a:
                state[dst] = a[src]
    else:
        kind = OTHER
        if "isOn" in can:
            caps.add(ON_OFF)
            state["on"] = bool(a.get("isOn"))
    room = ((d.get("room") or {}).get("name") or "").strip() or None  # IKEA-App erlaubt Leerzeichen am Ende
    name = (a.get("customName") or "").strip() or a.get("model") or dtype
    return Device(f"ikea:{d['id']}", "ikea", d["id"], name, kind, room, bool(d.get("isReachable", True)),
                  caps, state, model=a.get("model"))


MERGE_KINDS = (SENSOR, REMOTE)  # nur Anzeige – Teile eines Geräts zu einer Kachel zusammenfassen
HIDDEN_SCENE_PREFIX = "Smart Notifications"  # interne Hinweis-Szenen des Hubs (z. B. vom Luftsensor)


def merge_related(raw: list[dict[str, Any]]) -> list[Device]:
    """Mehrteilige Geräte (gleiche ``relationId``) zusammenfassen: Ein Temperatur-/Feuchtesensor meldet
    Temperatur und Feuchte als zwei Teile, ein Schalter mit mehreren Tasten jede Taste einzeln – oft nur der
    erste Teil mit Raum. Sensoren und Fernbedienungen werden zu einer Kachel, Lampen/Steckdosen bleiben einzeln."""
    out: list[Device] = []
    first: dict[str, Device] = {}
    for x in raw:
        dev = parse_device(x)
        if dev is None:
            continue
        rel = x.get("relationId")
        if rel and dev.kind in MERGE_KINDS:
            main = first.get(rel)
            if main is not None and main.kind == dev.kind:
                for k, v in dev.state.items():
                    main.state.setdefault(k, v)
                main.room = main.room or dev.room
                if main.name == main.model and dev.name != dev.model:
                    main.name = dev.name
                continue
            first[rel] = dev
        out.append(dev)
    return out


class DirigeraHub:
    key = "ikea"
    title = "IKEA DIRIGERA"

    def __init__(self, host: str, token: str | None, *, poll_s: float = 10.0, session: aiohttp.ClientSession | None = None,
                 base_url: str | None = None):
        if not token:
            raise IntegrationError("IKEA: noch nicht gekoppelt – bitte `solmate-os ikea-pair --host …` ausführen")
        self.base = base_url or f"https://{host}:8443/v1"
        self.token = token
        self.poll_s = poll_s
        self._session = session
        self._own_session = session is None

    async def start(self) -> None:
        if self._session is None:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10))

    async def stop(self) -> None:
        if self._own_session and self._session:
            await self._session.close()

    async def _req(self, method: str, path: str, body: Any = None) -> Any:
        assert self._session is not None
        headers = {"Authorization": f"Bearer {self.token}"}
        try:
            async with self._session.request(method, self.base + path, json=body, headers=headers, ssl=False) as r:
                if r.status == 401:
                    raise IntegrationError("Token ungültig – bitte neu koppeln (solmate-os ikea-pair)")
                if r.status >= 400:
                    raise IntegrationError(f"Fehler {r.status}: {(await r.text())[:200]}")
                if r.content_type == "application/json":
                    return await r.json()
                return None
        except aiohttp.ClientError as err:
            raise IntegrationError(f"Hub nicht erreichbar ({err.__class__.__name__})") from err

    async def devices(self) -> list[Device]:
        return merge_related(await self._req("GET", "/devices"))

    async def scenes(self) -> list[Scene]:
        raw = await self._req("GET", "/scenes")
        out = []
        for s in raw:
            info = s.get("info", {})
            if not info.get("name") or info["name"].startswith(HIDDEN_SCENE_PREFIX):
                continue
            out.append(Scene(f"ikea:{s['id']}", "ikea", s["id"], info["name"], ICONS.get(info.get("icon"), "✨")))
        return out

    async def _patch(self, device: Device, attrs: dict[str, Any]) -> None:
        await self._req("PATCH", f"/devices/{device.native_id}", [{"attributes": attrs}])

    async def set(self, device: Device, changes: dict[str, Any]) -> None:
        # Der Hub verarbeitet ein Attribut pro Aufruf am zuverlässigsten.
        if "on" in changes:
            await self._patch(device, {"isOn": changes["on"]})
        if "brightness" in changes:
            await self._patch(device, {"lightLevel": int(changes["brightness"])})
        if "color_temp" in changes:
            await self._patch(device, {"colorTemperature": int(changes["color_temp"])})
        if "position" in changes:
            await self._patch(device, {"blindsTargetLevel": 100 - int(changes["position"])})

    async def action(self, device: Device, action: str, params: dict[str, Any]) -> None:
        raise IntegrationError("Aktion wird von IKEA nicht unterstützt")

    async def run_scene(self, native_id: str) -> None:
        await self._req("POST", f"/scenes/{native_id}/trigger")
