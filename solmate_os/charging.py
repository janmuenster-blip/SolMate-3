"""Günstig-Laden: den SolMate im günstigen Tarif-Zeitfenster aus dem Netz voll laden.

Bei zeitvariablen Tarifen (z. B. EnBW: 00–06 und 10–16 Uhr günstig) lädt SolMate OS den Akku, wenn kaum
Solarstrom kommt, so spät wie möglich auf das Ziel (Standard 100 %), damit er genau zum Preiswechsel voll
ist. Dafür wird der Boost-Lade-Befehl des SolMate (set_boost_charging) verwendet.

Sicherheitsnetz: ``dry_run = true`` (Standard) schreibt nur ins Protokoll, was passieren würde.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from .tariff import Tariff


@dataclass
class ChargeConfig:
    enabled: bool = False
    dry_run: bool = True  # nur protokollieren, nichts an den SolMate senden
    target_percent: float = 100.0
    capacity_wh: float = 1600.0  # nutzbare Akkukapazität des SolMate (bitte prüfen)
    max_charge_w: float = 1150.0  # tatsächlich erreichte Ladeleistung → für die Planung (echter SolMate 3: ~1160 W)
    request_w: float | None = None  # angeforderte Leistung (z. B. 2500 W); Standard = max_charge_w
    pv_threshold_w: float = 50.0  # darüber gilt: es kommt Solarstrom → nicht aus dem Netz laden
    margin_min: float = 30.0  # Puffer vor dem Preiswechsel
    efficiency: float = 0.9  # Ladeverluste

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "ChargeConfig":
        c = cls()
        for key in ("target_percent", "capacity_wh", "max_charge_w", "pv_threshold_w", "margin_min", "efficiency",
                    "request_w"):
            if key in d:
                setattr(c, key, float(d[key]))
        c.enabled = bool(d.get("enabled", c.enabled))
        c.dry_run = bool(d.get("dry_run", c.dry_run))
        c.target_percent = max(10.0, min(100.0, c.target_percent))
        return c


@dataclass
class ChargePlan:
    active: bool
    reason: str
    window_end: datetime | None = None
    start_at: datetime | None = None
    needed_wh: float = 0.0
    watts: float = 0.0
    seconds: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "active": self.active,
            "reason": self.reason,
            "window_end": self.window_end.isoformat() if self.window_end else None,
            "start_at": self.start_at.isoformat() if self.start_at else None,
            "needed_wh": round(self.needed_wh),
            "watts": round(self.watts),
        }


def _window_end(tariff: Tariff, now: datetime) -> datetime | None:
    """Ende des aktuellen günstigen Zeitfensters (nächster Preiswechsel nach oben)."""
    sch = tariff.schedule(now)
    if not sch or not tariff.time_of_use or sch["now_level"] != "low" or not sch["until"]:
        return None
    hh, mm = (int(x) for x in sch["until"].split(":"))
    end = now.replace(hour=hh % 24, minute=mm, second=0, microsecond=0)
    if end <= now:
        end += timedelta(days=1)
    return end


def plan(cfg: ChargeConfig, tariff: Tariff, now: datetime, soc_percent: float, pv_w: float) -> ChargePlan:
    end = _window_end(tariff, now)
    if end is None:
        return ChargePlan(False, "kein günstiges Zeitfenster")
    if soc_percent >= cfg.target_percent - 0.5:
        return ChargePlan(False, f"Akku voll ({soc_percent:.0f} %)", end)
    if pv_w > cfg.pv_threshold_w:
        return ChargePlan(False, f"Solarstrom vorhanden ({pv_w:.0f} W)", end)
    needed_wh = (cfg.target_percent - soc_percent) / 100 * cfg.capacity_wh / cfg.efficiency
    minutes = needed_wh / max(1.0, cfg.max_charge_w) * 60
    start_at = end - timedelta(minutes=minutes + cfg.margin_min)
    if now < start_at:
        return ChargePlan(False, f"Start um {start_at:%H:%M}", end, start_at, needed_wh)
    seconds = int((end - now).total_seconds())
    return ChargePlan(True, f"lädt auf {cfg.target_percent:.0f} % bis {end:%H:%M}", end, start_at, needed_wh,
                      cfg.request_w or cfg.max_charge_w, seconds)
