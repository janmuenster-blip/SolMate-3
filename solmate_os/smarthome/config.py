"""Konfiguration der Home-App (Abschnitt ``[smarthome]`` in der config.toml)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any


@dataclass
class DeviceOverride:
    name: str | None = None
    room: str | None = None
    kind: str | None = None
    hidden: bool = False
    favorite: bool = False


@dataclass
class LocalScene:
    name: str
    icon: str = "✨"
    actions: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class SmartHomeConfig:
    enabled: bool = True
    demo: bool = False
    unlock_pin: str | None = None          # PIN für Entriegeln / Türöffner
    haus_plugs: bool = True                # Steckdosen der Hausansicht (Shelly/EcoFlow) mit anzeigen
    room_order: list[str] = field(default_factory=list)
    devices: dict[str, DeviceOverride] = field(default_factory=dict)
    scenes: list[LocalScene] = field(default_factory=list)

    ikea: dict[str, Any] | None = None
    aqara: dict[str, Any] | None = None
    homeconnect: dict[str, Any] | None = None
    comelit: dict[str, Any] | None = None
    homekit: dict[str, Any] | None = None
    sonos: dict[str, Any] | None = None
    ecovacs: dict[str, Any] | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None, *, default_demo: bool = False) -> "SmartHomeConfig":
        if data is None:
            return cls(demo=default_demo)
        cfg = cls()
        cfg.enabled = bool(data.get("enabled", True))
        cfg.demo = bool(data.get("demo", False))
        cfg.haus_plugs = bool(data.get("haus_plugs", True))
        pin = os.environ.get("HOME_UNLOCK_PIN") or data.get("unlock_pin")
        cfg.unlock_pin = str(pin) if pin else None
        cfg.room_order = [str(r) for r in data.get("room_order", [])]
        for dev_id, o in (data.get("devices") or {}).items():
            cfg.devices[dev_id] = DeviceOverride(
                name=o.get("name"),
                room=o.get("room"),
                kind=o.get("kind"),
                hidden=bool(o.get("hidden", False)),
                favorite=bool(o.get("favorite", False)),
            )
        for i, s in enumerate(data.get("scenes", [])):
            if not s.get("actions"):
                raise ValueError(f"Szene {s.get('name', i + 1)!r} hat keine Aktionen")
            cfg.scenes.append(LocalScene(name=s.get("name", f"Szene {i + 1}"), icon=s.get("icon", "✨"), actions=list(s["actions"])))

        def section(name: str) -> dict[str, Any] | None:
            sec = data.get(name)
            if not isinstance(sec, dict) or not sec.get("enabled", True):
                return None
            return dict(sec)

        cfg.ikea = section("ikea")
        cfg.aqara = section("aqara")
        cfg.homeconnect = section("homeconnect")
        cfg.comelit = section("comelit")
        cfg.homekit = section("homekit")
        cfg.sonos = section("sonos")
        cfg.ecovacs = section("ecovacs")

        # Geheimnisse lieber aus Umgebungsvariablen
        if cfg.aqara is not None:
            cfg.aqara["app_key"] = os.environ.get("AQARA_APP_KEY") or cfg.aqara.get("app_key")
        if cfg.homeconnect is not None:
            cfg.homeconnect["client_secret"] = os.environ.get("HOMECONNECT_CLIENT_SECRET") or cfg.homeconnect.get("client_secret")
        if cfg.comelit is not None:
            cfg.comelit["token"] = os.environ.get("COMELIT_TOKEN") or cfg.comelit.get("token")
        if cfg.ecovacs is not None:
            cfg.ecovacs["password"] = os.environ.get("ECOVACS_PASSWORD") or cfg.ecovacs.get("password")
        return cfg
