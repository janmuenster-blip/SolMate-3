"""Smart Home: Geräte aller Hersteller in einer Oberfläche."""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from ..client import TokenStore
from .config import SmartHomeConfig
from .hub import HomeHub
from .model import Integration, IntegrationError

log = logging.getLogger(__name__)


class Secrets:
    """Token der Cloud-Dienste, gespeichert in derselben Datei wie die SolMate-Token (Rechte 600)."""

    def __init__(self, path: Path):
        self.store = TokenStore(path)

    def load(self, key: str) -> dict[str, Any] | None:
        raw = self.store.get(f"home:{key}")
        return json.loads(raw) if raw else None

    def save(self, key: str, value: dict[str, Any]) -> None:
        self.store.put(f"home:{key}", json.dumps(value))

    def loader(self, key: str) -> tuple[Callable[[], dict[str, Any] | None], Callable[[dict[str, Any]], None]]:
        return (lambda: self.load(key)), (lambda v: self.save(key, v))


def make_integrations(cfg: SmartHomeConfig, secrets: Secrets, homekit_file: Path) -> tuple[list[Integration], list[str]]:
    """Baut alle eingeschalteten Anbindungen. Fehler in der Konfiguration werden gesammelt, nicht geworfen."""
    out: list[Integration] = []
    problems: list[str] = []

    def add(factory: Callable[[], Integration]) -> None:
        try:
            out.append(factory())
        except IntegrationError as err:
            problems.append(str(err))

    if cfg.demo:
        from .demo import DemoHome
        add(DemoHome)
    if cfg.ikea is not None:
        from .dirigera import DirigeraHub
        ikea = cfg.ikea
        if not ikea.get("host"):
            problems.append("IKEA: host (IP des DIRIGERA) fehlt in der config.toml")
        else:
            token = ikea.get("token") or (secrets.load(f"ikea:{ikea['host']}") or {}).get("token")
            add(lambda: DirigeraHub(ikea["host"], token, poll_s=float(ikea.get("poll_s", 10))))
    if cfg.aqara is not None:
        from .aqara import AqaraCloud
        add(lambda: AqaraCloud(cfg.aqara, *secrets.loader("aqara")))
    if cfg.homeconnect is not None:
        from .homeconnect import HomeConnect
        add(lambda: HomeConnect(cfg.homeconnect, *secrets.loader("homeconnect")))
    if cfg.comelit is not None:
        from .comelit import ComelitIntercom
        add(lambda: ComelitIntercom(cfg.comelit))
    if cfg.homekit is not None:
        from .homekit import HomeKit
        add(lambda: HomeKit(cfg.homekit, homekit_file))
    if cfg.sonos is not None:
        from .sonos import Sonos
        add(lambda: Sonos(cfg.sonos))
    if cfg.ecovacs is not None:
        from .ecovacs import Ecovacs
        add(lambda: Ecovacs(cfg.ecovacs))
    return out, problems


def build_hub(
    cfg: SmartHomeConfig,
    token_path: Path,
    *,
    unlock_pin: str | None = None,
    on_event: Callable[[str, str], None] | None = None,
    boost: Callable[[float, float], Awaitable[None]] | None = None,
    extra: list[Integration] | None = None,
) -> HomeHub | None:
    if not cfg.enabled:
        return None
    integrations, problems = make_integrations(cfg, Secrets(token_path), token_path.with_name("homekit.json"))
    integrations += extra or []
    hub = HomeHub(cfg, integrations, unlock_pin=unlock_pin, on_event=on_event, boost=boost,
                  layout_path=token_path.with_name("smarthome-layout.json"))
    for p in problems:
        hub.event("error", p)
    hub.problems = problems
    return hub


__all__ = ["SmartHomeConfig", "HomeHub", "Secrets", "build_hub", "make_integrations"]
