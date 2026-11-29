"""Tageswerte des EcoFlow-STREAM-Systems aus EcoFlows eigener Auswertung (Verlaufsdaten-API).

Kennzahlen-Codes laut EcoFlow-Developer-Doku (STREAM). Genauer als die eigene Hochrechnung aus
Minutenwerten, weil EcoFlow direkt im Gerät zählt.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

CODES = {
    "solar_wh": "BK621-App-HOME-SOLAR-ENERGY-FLOW-solor-line-NOTDISTINGUISH-MASTER_DATA",
    "load_wh": "BK621-App-HOME-LOAD-ENERGY-FLOW-consumption-prop_arc-NOTDISTINGUISH-MASTER_DATA",
    "grid": "BK621-App-HOME-GRID-ENERGY-FLOW-grid_prop_bar-NOTDISTINGUISH-MASTER_DATA",
    "battery": "BK621-App-HOME-SOC-ENERGY-FLOW-battery-prop_bar-NOTDISTINGUISH-MASTER_DATA",
    "independence_pct": "BK621-App-HOME-INDEPENDENCE-PERCENT-FLOW-indep-progress_bar-NOTDISTINGUISH-MASTER_DATA",
    "saving": "BK621-App-HOME-SAVING-CURRENCY-FLOW-earnings-progress_arc-NOTDISTINGUISH-MASTER_DATA",
    "co2_g": "BK621-App-HOME-CO2-WEIGHT-FLOW-impact-progress_arc-NOTDISTINGUISH-MASTER_DATA",
}


def _num(v: Any) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def parse(key: str, rows: list[dict[str, Any]]) -> Any:
    """Einzelwert bzw. {extra: Wert} bei Kennzahlen mit mehreren Anteilen (Netz, Akku)."""
    if not rows:
        return None
    if any("extra" in r for r in rows):
        return {str(r.get("extra")): _num(r.get("indexValue")) for r in rows}
    total = 0.0
    found = False
    for r in rows:
        v = _num(r.get("indexValue"))
        if v is not None:
            total += v
            found = True
    return round(total, 1) if found else None


async def today(client: Any, sn: str, now: datetime) -> dict[str, Any]:
    """Alle Kennzahlen für den heutigen Tag (Ortszeit) des Systems mit Hauptgerät ``sn``."""
    begin = now.replace(hour=0, minute=0, second=0, microsecond=0)
    end = begin + timedelta(days=1) - timedelta(seconds=1)
    out: dict[str, Any] = {"errors": {}}
    for key, code in CODES.items():
        try:
            out[key] = parse(key, await client.history(sn, code, begin, end))
        except Exception as exc:  # einzelne Kennzahl darf fehlen
            out[key] = None
            out["errors"][key] = str(exc)[:200]
    return out
