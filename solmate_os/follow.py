"""Verbrauch ausgleichen: der SolMate füllt die Lücke, die Stream und PowerStream beim Steckdosen-Verbrauch lassen.

    Bedarf  = Summe der Steckdosen (Shelly + EcoFlow Smart Plugs) + Grundlast
    Andere  = Abgabe von Stream und PowerStream
    SolMate = Bedarf − Andere   (begrenzt auf max_w, z. B. 800 W)

Der SolMate wird dafür per Boost-Befehl (set_boost_injection) auf genau diese Leistung gestellt und regelmäßig
nachgeführt. Den Stream kann die EcoFlow-API nicht auf eine Leistung stellen – der Ausgleich geht deshalb nur in
diese Richtung. Fällt die Lücke unter min_w, gibt SolMate OS die Regelung an den SolMate zurück.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class FollowConfig:
    enabled: bool = False
    base_load_w: float = 0.0  # Verbrauch, den keine Steckdose misst (Router, Licht …)
    min_w: float = 50.0  # darunter regelt der SolMate wieder selbst
    max_w: float = 800.0  # höchstens so viel speist der SolMate dafür ein
    deadband_w: float = 25.0  # kleinere Änderungen nicht senden
    hold_s: int = 180  # Boost-Dauer je Befehl; wird vor Ablauf erneuert

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "FollowConfig":
        c = cls()
        c.enabled = bool(d.get("enabled", c.enabled))
        for key in ("base_load_w", "min_w", "max_w", "deadband_w"):
            if key in d:
                setattr(c, key, float(d[key]))
        if "hold_s" in d:
            c.hold_s = max(60, int(d["hold_s"]))
        return c


def target(cfg: FollowConfig, plugs_w: float, others_w: float, legal_limit_w: float) -> dict[str, float]:
    demand = max(0.0, plugs_w) + max(0.0, cfg.base_load_w)
    gap = max(0.0, demand - max(0.0, others_w))
    solmate = min(gap, cfg.max_w, legal_limit_w)
    return {
        "demand_w": round(demand),
        "others_w": round(max(0.0, others_w)),
        "gap_w": round(gap),
        "solmate_w": round(solmate) if solmate >= cfg.min_w else 0,
        "uncovered_w": round(max(0.0, gap - solmate)) if solmate >= cfg.min_w else round(gap),
    }
