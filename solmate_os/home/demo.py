"""Demo-Zuhause: alle Gerätearten zum Ausprobieren, ganz ohne echte Geräte."""

from __future__ import annotations

import copy
import time
from typing import Any

from .model import (
    APPLIANCE, BLIND, BRIGHTNESS, COLOR_TEMP, DOOR, LIGHT, LOCK, LOCKING, ON_OFF, OPEN, PLAYBACK, PLUG, POSITION,
    POWER, PROGRAM, REMOTE, SENSOR, SPEAKER, SWITCH, VOLUME, Device, IntegrationError, Scene,
)

L = {ON_OFF, BRIGHTNESS, COLOR_TEMP}
FAVS = [{"id": "fav1", "title": "Discover Weekly (Spotify)"}, {"id": "fav2", "title": "Chill Lounge (Spotify)"},
        {"id": "fav3", "title": "SWR3"}]

# (native_id, name, kind, room, integration, caps, state)
DEVICES: list[tuple[str, str, str, str, str, set[str], dict[str, Any]]] = [
    ("wz-decke", "Deckenlampe", LIGHT, "Wohnzimmer", "IKEA", L, {"on": True, "brightness": 70, "color_temp": 2700}),
    ("wz-steh", "Stehlampe", LIGHT, "Wohnzimmer", "IKEA", L, {"on": False, "brightness": 40, "color_temp": 2200}),
    ("wz-tv", "Steckdose TV", PLUG, "Wohnzimmer", "IKEA", {ON_OFF}, {"on": True, "power_w": 64.0}),
    ("wz-rollo", "Rollo", BLIND, "Wohnzimmer", "IKEA", {POSITION}, {"position": 100}),
    ("wz-sonos", "Sonos Wohnzimmer", SPEAKER, "Wohnzimmer", "Sonos", {VOLUME, PLAYBACK},
     {"playing": True, "volume": 22, "muted": False, "title": "Midnight City", "artist": "M83", "favorites": FAVS}),
    ("wz-temp", "Klima", SENSOR, "Wohnzimmer", "Aqara", set(), {"temperature_c": 21.4, "humidity": 48}),
    ("ku-spots", "Spots", LIGHT, "Küche", "Aqara", {ON_OFF, BRIGHTNESS}, {"on": True, "brightness": 100}),
    ("ku-schalter", "Wandschalter Theke", SWITCH, "Küche", "Aqara", {ON_OFF}, {"on": False}),
    ("ku-kaffee", "Kaffeemaschine", PLUG, "Küche", "Aqara", {ON_OFF}, {"on": False, "power_w": 0.0}),
    ("ku-gsp", "Geschirrspüler", APPLIANCE, "Küche", "Home Connect", {POWER, PROGRAM},
     {"power": True, "operation": "Läuft", "program": "Eco 50°", "remaining_s": 4980, "progress": 35}),
    ("ku-sonos", "Sonos Küche", SPEAKER, "Küche", "Sonos", {VOLUME, PLAYBACK},
     {"playing": False, "volume": 15, "muted": False, "title": None, "artist": None, "favorites": FAVS}),
    ("sz-nacht", "Nachttisch", LIGHT, "Schlafzimmer", "IKEA", L, {"on": False, "brightness": 20, "color_temp": 2200}),
    ("sz-decke", "Deckenlampe", LIGHT, "Schlafzimmer", "HomeKit", {ON_OFF, BRIGHTNESS}, {"on": False, "brightness": 60}),
    ("sz-fenster", "Fenster", SENSOR, "Schlafzimmer", "Aqara", set(), {"contact_open": False, "battery": 87}),
    ("bad-licht", "Spiegel", LIGHT, "Bad", "IKEA", {ON_OFF, BRIGHTNESS}, {"on": False, "brightness": 80}),
    ("bad-wm", "Waschmaschine", APPLIANCE, "Bad", "Home Connect", {POWER, PROGRAM},
     {"power": False, "operation": "Bereit", "program": None, "remaining_s": None, "progress": None}),
    ("fl-licht", "Flurlicht", LIGHT, "Flur", "Aqara", {ON_OFF}, {"on": False}),
    ("fl-schloss", "Haustür (U200 Lite)", LOCK, "Flur", "Aqara", {LOCKING}, {"locked": True, "battery": 76, "door_open": False}),
    ("fl-tuer", "Haustür unten", DOOR, "Flur", "Comelit", {OPEN}, {}),
    ("fl-taster", "Taster Ausgang", REMOTE, "Flur", "IKEA", set(), {"battery": 64}),
    ("bu-lampe", "Schreibtisch", LIGHT, "Büro", "IKEA", L, {"on": True, "brightness": 90, "color_temp": 4000}),
    ("bu-pc", "Steckdose PC", PLUG, "Büro", "HomeKit", {ON_OFF}, {"on": True, "power_w": 112.0}),
    ("ga-steckdose", "Steckdose Garten", PLUG, "Garten", "Aqara", {ON_OFF}, {"on": False, "power_w": 0.0}),
]


class DemoHome:
    key = "demo"
    title = "Demo-Zuhause"
    poll_s = 5.0

    def __init__(self) -> None:
        self._state = {d[0]: copy.deepcopy(d[6]) for d in DEVICES}
        self._started = time.monotonic()
        self.calls: list[tuple[str, Any]] = []

    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass

    async def devices(self) -> list[Device]:
        gsp = self._state["ku-gsp"]
        if gsp.get("remaining_s"):
            gsp["remaining_s"] = max(0, gsp["remaining_s"] - int(self.poll_s))
        out = []
        for nid, name, kind, room, source, caps, _ in DEVICES:
            st = self._state[nid]
            if kind in (LIGHT,) and "color_temp" in st:
                st.setdefault("color_temp_min", 2200)
                st.setdefault("color_temp_max", 4000)
            out.append(Device(f"demo:{nid}", self.key, nid, name, kind, room, True, set(caps), dict(st), model=source))
        return out

    async def scenes(self) -> list[Scene]:
        return [
            Scene("demo:kino", self.key, "kino", "Kino", "🎬", "Wohnzimmer"),
            Scene("demo:kochen", self.key, "kochen", "Kochen", "🍳", "Küche"),
        ]

    async def set(self, device: Device, changes: dict[str, Any]) -> None:
        self.calls.append((device.native_id, changes))
        st = self._state[device.native_id]
        st.update(changes)
        if device.kind == PLUG and "on" in changes:
            st["power_w"] = (40.0 if changes["on"] else 0.0)
        if device.kind == APPLIANCE and changes.get("power") is False:
            st.update(operation="Aus", program=None, remaining_s=None, progress=None)

    async def action(self, device: Device, action: str, params: dict[str, Any]) -> None:
        self.calls.append((device.native_id, action))
        st = self._state[device.native_id]
        if action == "stop":
            st.update(operation="Abgebrochen", program=None, remaining_s=None, progress=None)
        elif action == "favorite":
            fav = next((f for f in st.get("favorites", []) if f["id"] == params.get("favorite")), None)
            if fav is None:
                raise IntegrationError("Favorit nicht gefunden")
            st.update(playing=True, title=fav["title"], artist=None)
        elif action in ("next", "previous"):
            st.update(playing=True, title="Nächster Titel" if action == "next" else "Voriger Titel")

    async def run_scene(self, native_id: str) -> None:
        self.calls.append(("scene", native_id))
        if native_id == "kino":
            self._state["wz-decke"].update(on=False)
            self._state["wz-steh"].update(on=True, brightness=15)
            self._state["wz-rollo"].update(position=0)
        elif native_id == "kochen":
            self._state["ku-spots"].update(on=True, brightness=100)
