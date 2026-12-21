"""Einheitliches Gerätemodell für alle Smart-Home-Systeme."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

# Gerätearten, wie sie die App gruppiert
LIGHT = "light"          # Lampe
PLUG = "plug"            # Steckdose
SWITCH = "switch"        # Wandschalter / Relais (schaltbar)
BLIND = "blind"          # Rollo / Jalousie
LOCK = "lock"            # Türschloss
DOOR = "door"            # Türöffner der Gegensprechanlage
APPLIANCE = "appliance"  # Hausgerät (Waschmaschine, Geschirrspüler …)
SENSOR = "sensor"        # Temperatur, Tür/Fenster, Bewegung …
REMOTE = "remote"        # Fernbedienung / Taster (batteriebetrieben, nur Anzeige)
SPEAKER = "speaker"      # Lautsprecher (Sonos)
VACUUM = "vacuum"        # Saugroboter
CAMERA = "camera"        # Kamera (Standbild/Livebild)
OTHER = "other"

KINDS = (LIGHT, PLUG, SWITCH, BLIND, LOCK, DOOR, CAMERA, APPLIANCE, SPEAKER, VACUUM, SENSOR, REMOTE, OTHER)
SWITCHABLE = (LIGHT, PLUG, SWITCH)

# Fähigkeiten
ON_OFF = "on_off"
BRIGHTNESS = "brightness"
COLOR_TEMP = "color_temp"
POSITION = "position"
LOCKING = "lock"
OPEN = "open"            # Türöffner: einmal auslösen
POWER = "power"          # Hausgerät ein/aus (Standby)
PROGRAM = "program"      # laufendes Programm stoppen
VOLUME = "volume"        # Lautstärke 0–100
PLAYBACK = "playback"    # Wiedergabe/Pause, weiter/zurück, Favoriten
CLEAN = "clean"          # Saugroboter: clean, pause, resume, dock, locate
VIDEO = "video"          # Kamera: /api/smarthome/camera.jpg und /api/smarthome/camera.mjpg


@dataclass
class Device:
    id: str                       # global eindeutig: "<integration>:<native_id>"
    integration: str
    native_id: str
    name: str
    kind: str
    room: str | None = None
    online: bool = True
    caps: set[str] = field(default_factory=set)
    state: dict[str, Any] = field(default_factory=dict)
    model: str | None = None
    favorite: bool = False
    hidden: bool = False

    @property
    def is_on(self) -> bool:
        return bool(self.state.get("on"))

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "integration": self.integration,
            "name": self.name,
            "kind": self.kind,
            "room": self.room,
            "online": self.online,
            "caps": sorted(self.caps),
            "state": self.state,
            "model": self.model,
            "favorite": self.favorite,
        }


@dataclass
class Scene:
    id: str                       # "<integration>:<native_id>" oder "local:<n>"
    integration: str
    native_id: str
    name: str
    icon: str = "✨"
    room: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "integration": self.integration, "name": self.name, "icon": self.icon, "room": self.room}


class IntegrationError(Exception):
    """Fehler, der so in der App angezeigt werden kann."""


class Integration(Protocol):
    key: str                      # "ikea", "aqara", …
    title: str                    # Anzeigename
    poll_s: float                 # Abfrageintervall

    async def start(self) -> None: ...

    async def stop(self) -> None: ...

    async def devices(self) -> list[Device]: ...

    async def scenes(self) -> list[Scene]: ...

    async def set(self, device: Device, changes: dict[str, Any]) -> None:
        """Zustand ändern: on, brightness (1–100), color_temp (K), position (0–100), locked, power,
        volume (0–100), playing, muted."""

    async def action(self, device: Device, action: str, params: dict[str, Any]) -> None:
        """Einmalige Aktion: "open" (Türöffner), "stop" (Programm abbrechen), "next", "previous",
        "favorite" (params["favorite"] = ID aus state["favorites"])."""

    async def run_scene(self, native_id: str) -> None: ...


def clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))
