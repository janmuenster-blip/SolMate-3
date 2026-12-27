"""Stromtarif (z. B. EnBW) und Kosten.

EnBW bietet für Privatkunden keine öffentliche Schnittstelle an; die Tarifdaten (Arbeitspreis,
Grundpreis, Abschlag) stehen in der EnBW-App bzw. unter „Mein EnBW“ und werden einmal in die
``config.toml`` übernommen. Zählerstände trägt man in der Hausansicht ein (wie in der EnBW-App).

Daraus wird berechnet:
- Kosten heute/Monat aus dem Netzbezug (EcoFlow Smart Meter oder Shelly am Zählerkasten),
  bei zeitvariablen Tarifen mit dem Preis der jeweiligen Uhrzeit
- Ersparnis durch den eigenen Solarstrom (SolMate, Stream, PowerStream)
- Hochrechnung des Jahresverbrauchs aus den Zählerständen → voraussichtliche Nachzahlung oder Guthaben
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any, Callable, Iterable


@dataclass
class PricePeriod:
    """Arbeitspreis für ein Zeitfenster eines zeitvariablen Tarifs (Ende ausschließlich, 24:00 = Tagesende)."""

    start: time
    end: time
    ct_kwh: float

    def matches(self, t: time) -> bool:
        if self.end == time(23, 59, 59):
            return t >= self.start
        return self.start <= t < self.end


@dataclass
class Tariff:
    provider: str = "EnBW"
    name: str = ""
    price_ct_kwh: float = 0.0  # Arbeitspreis brutto
    base_eur_month: float = 0.0  # Grundpreis brutto
    deposit_eur_month: float = 0.0  # monatlicher Abschlag
    contract_start: date | None = None  # Beginn des Abrechnungsjahres
    meter_start_kwh: float | None = None  # Zählerstand zu Beginn des Abrechnungsjahres
    feed_in_ct_kwh: float = 0.0  # Einspeisevergütung (Balkonkraftwerk meist 0)
    app_url: str = "https://www.enbw.com/mein-enbw"
    customer_number: str = ""
    billing: str = "yearly"  # yearly (Jahresabrechnung mit Abschlag) | monthly (Abrechnung je Kalendermonat)
    prices: list[PricePeriod] = field(default_factory=list)  # zeitvariabler Arbeitspreis

    @property
    def configured(self) -> bool:
        return self.price_ct_kwh > 0 or bool(self.prices)

    @property
    def time_of_use(self) -> bool:
        return len({p.ct_kwh for p in self.prices}) > 1

    def price_at(self, when: datetime) -> float:
        """Arbeitspreis in ct/kWh zu einem Zeitpunkt (Ortszeit)."""
        t = when.astimezone().time() if when.tzinfo else when.time()
        for p in self.prices:
            if p.matches(t):
                return p.ct_kwh
        return self.price_ct_kwh

    def average_ct(self) -> float:
        """Zeitlich gemittelter Arbeitspreis (für Hochrechnungen aus Zählerständen)."""
        if not self.prices:
            return self.price_ct_kwh
        total = 0.0
        for h in range(24 * 4):
            total += self.price_at(datetime(2000, 1, 1) + timedelta(minutes=15 * h))
        return total / 96

    def schedule(self, now: datetime) -> dict[str, Any] | None:
        """Preisstufen des Tages, aktueller Preis und nächster Wechsel – für die Anzeige."""
        if not self.prices:
            return None
        lo, hi = min(p.ct_kwh for p in self.prices), max(p.ct_kwh for p in self.prices)

        def level(ct: float) -> str:
            return "low" if ct == lo and lo != hi else "high" if ct == hi and lo != hi else "mid"

        def hhmm(t: time) -> str:
            return "24:00" if t == time(23, 59, 59) else t.strftime("%H:%M")

        segments = [
            {"from": hhmm(p.start), "to": hhmm(p.end), "ct": p.ct_kwh, "level": level(p.ct_kwh)}
            for p in sorted(self.prices, key=lambda p: p.start)
        ]
        local = now.astimezone() if now.tzinfo else now
        current = self.price_at(local)
        # nächsten Wechsel suchen (in 15-Minuten-Schritten, max. 24 h)
        until = None
        nxt = None
        t = local.replace(second=0, microsecond=0)
        t -= timedelta(minutes=t.minute % 15)
        for _ in range(96):
            t += timedelta(minutes=15)
            ct = self.price_at(t)
            if ct != current:
                until, nxt = t, ct
                break
        return {
            "segments": segments,
            "now_ct": current,
            "now_level": level(current),
            "until": until.strftime("%H:%M") if until else None,
            "next_ct": nxt,
            "low_ct": lo,
            "high_ct": hi,
        }


def _eur(ct: float) -> float:
    return round(ct / 100, 2)


def integrate(rows: Iterable[tuple[str, float | None]], price: Callable[[datetime], float] | None = None) -> dict[str, float]:
    """Leistung (W) über die Zeit zu Energie (Wh), getrennt nach positiv/negativ, und mit Preis bewertet (ct).

    Trapezregel; Lücken über 30 min werden nicht überbrückt. Der Preis gilt zur Mitte jedes Intervalls.
    """
    out = {"pos_wh": 0.0, "neg_wh": 0.0, "pos_ct": 0.0, "neg_ct": 0.0}
    prev: tuple[datetime, float] | None = None
    for ts, value in rows:
        if value is None:
            continue
        t = datetime.fromisoformat(ts)
        if prev is not None:
            dt_h = (t - prev[0]).total_seconds() / 3600
            if 0 < dt_h <= 0.5:
                e = (prev[1] + value) / 2 * dt_h
                key = "pos" if e > 0 else "neg"
                out[f"{key}_wh"] += abs(e)
                if price is not None:
                    out[f"{key}_ct"] += abs(e) / 1000 * price(prev[0] + (t - prev[0]) / 2)
        prev = (t, value)
    return out


def period_costs(t: Tariff, e: dict[str, Any], days: float) -> dict[str, Any]:
    """Kosten und Ersparnis für einen Zeitraum (``days`` für den anteiligen Grundpreis).

    ``e`` enthält Energie (Wh) und bereits mit dem jeweiligen Arbeitspreis bewertete Beträge (ct):
    import_wh/import_ct (None ohne Netzzähler), own_wh/own_ct, export_wh/export_ct und charge_wh/charge_ct
    (Strom, den der SolMate aus dem Netz geladen hat).

    Nur Solarstrom ist kostenlos: own_ct ist der Wert von allem, was der SolMate ins Haus abgegeben hat (zum
    Preis der Abgabezeit); davon gehen die Kosten der Netzladung (zum Preis der Ladezeit) ab. Bei günstig
    geladenem Strom bleibt so nur der Preisunterschied als Ersparnis.
    """
    base = t.base_eur_month * 12 / 365 * days
    import_wh = e.get("import_wh")
    own_wh = e.get("own_wh") or 0.0
    export_wh = e.get("export_wh") or 0.0
    out: dict[str, Any] = {
        "import_kwh": round(import_wh / 1000, 2) if import_wh is not None else None,
        "own_kwh": round(own_wh / 1000, 2),
        "export_kwh": round(export_wh / 1000, 2),
        "charge_kwh": round((e.get("charge_wh") or 0.0) / 1000, 2),
        "charge_eur": _eur(e.get("charge_ct") or 0.0),
        "base_eur": round(base, 2),
    }
    out["energy_eur"] = _eur(e.get("import_ct") or 0.0) if import_wh is not None else None
    out["total_eur"] = round(out["energy_eur"] + base, 2) if out["energy_eur"] is not None else None
    used_own_ct = max(0.0, (e.get("own_ct") or 0.0) - (e.get("export_ct") or 0.0))
    out["saved_eur"] = _eur(used_own_ct - (e.get("charge_ct") or 0.0) + export_wh / 1000 * t.feed_in_ct_kwh)
    return out


def year_projection(t: Tariff, readings: list[dict[str, Any]], today: date) -> dict[str, Any] | None:
    """Hochrechnung aus Zählerständen. Braucht Startstand + einen Stand oder zwei Stände."""
    points = [(date.fromisoformat(r["day"]), float(r["kwh"])) for r in readings]
    if t.contract_start and t.meter_start_kwh is not None:
        points.append((t.contract_start, t.meter_start_kwh))
    points = sorted(set(points))
    if t.contract_start:
        points = [p for p in points if p[0] >= t.contract_start]
    if len(points) < 2:
        return None
    (d0, k0), (d1, k1) = points[0], points[-1]
    days = (d1 - d0).days
    if days < 7 or k1 < k0:
        return None
    per_day = (k1 - k0) / days
    year_kwh = per_day * 365
    avg_ct = t.average_ct()
    cost = year_kwh * avg_ct / 100 + t.base_eur_month * 12
    days_in_month = calendar.monthrange(today.year, today.month)[1]
    month_cost = per_day * days_in_month * avg_ct / 100 + t.base_eur_month
    deposits = t.deposit_eur_month * 12
    start = t.contract_start or d0
    return {
        "since": d0.isoformat(),
        "last_reading": {"day": d1.isoformat(), "kwh": k1},
        "used_kwh": round(k1 - k0, 1),
        "per_day_kwh": round(per_day, 2),
        "year_kwh": round(year_kwh),
        "year_cost_eur": round(cost, 2),
        "deposits_eur": round(deposits, 2),
        # positiv = Guthaben, negativ = Nachzahlung
        "balance_eur": round(deposits - cost, 2) if deposits else None,
        "fair_deposit_eur": round(cost / 12, 2),
        "month_kwh": round(per_day * days_in_month),
        "month_cost_eur": round(month_cost, 2),
        "avg_ct_kwh": round(avg_ct, 2),
        "days_into_year": (today - start).days,
        "reading_age_days": (today - d1).days,
    }


def summary(
    t: Tariff,
    readings: list[dict[str, Any]],
    today_energy: dict[str, Any],
    month_energy: dict[str, Any],
    today: date,
    day_fraction: float,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or datetime.now().astimezone()
    return {
        "configured": t.configured,
        "provider": t.provider,
        "name": t.name,
        "price_ct_kwh": round(t.price_at(now), 2) if t.configured else 0.0,
        "base_eur_month": t.base_eur_month,
        "deposit_eur_month": t.deposit_eur_month,
        "billing": t.billing,
        "customer_number": t.customer_number,
        "app_url": t.app_url,
        "schedule": t.schedule(now),
        "today": period_costs(t, today_energy, day_fraction),
        "month": period_costs(t, month_energy, today.day - 1 + day_fraction),
        "projection": year_projection(t, readings, today),
        "readings": readings[-12:],
    }
