"""Regelautomatik: liest zyklisch Messwerte, speichert sie und setzt die Einspeisegrenzen.

Mit EcoFlow-STREAM-Anbindung wird der SolMate zusätzlich auf den Smart Meter abgestimmt:
beide Speicher decken gemeinsam den Hausverbrauch, ohne ins Netz zu schieben, und zusammen
wird die Haushaltsgrenze (z. B. 800 W) nie überschritten.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .backend import SolMateBackend
from .charging import ChargePlan, plan as charge_plan
from .client import SolMateError
from .follow import target as follow_target
from .config import Config
from .ecoflow import StreamState
from .models import InjectionSettings, LiveValues
from .storage import Storage

log = logging.getLogger(__name__)

BOOST_MAX_MIN = 120  # längster Boost, der sich in der App einstellen lässt
BOOST_CHUNK_S = 600  # so lange gilt ein einzelner Boost-Befehl; wird vor Ablauf erneuert
MAX_MIN_INJECTION_W = 200.0  # Obergrenze der SolMate-Firmware für set_user_minimum_injection


@dataclass
class Decision:
    min_w: float
    max_w: float
    reason: str


def headroom(cfg: Config, stream: StreamState | None) -> float:
    """Wie viel der SolMate höchstens einspeisen darf, damit Stream + SolMate die Haushaltsgrenze einhalten."""
    limit = cfg.legal_limit_w
    if stream is not None and stream.feed_in_w is not None:
        limit = min(limit, cfg.household_limit_w - stream.feed_in_w)
    return max(0.0, limit)


def decide(cfg: Config, now: datetime, live: LiveValues | None) -> Decision:
    """Zeitplan + Schutzfunktionen, ohne EcoFlow."""
    rule = next((r for r in cfg.schedule if r.matches(now.weekday(), now.time())), None)
    if rule:
        min_w, max_w, reason = rule.min_w, rule.max_w, f"Zeitplan „{rule.name}“"
    else:
        min_w, max_w, reason = cfg.default_min_w, cfg.default_max_w, "Standard"

    if live and live.temperature_c is not None and live.temperature_c >= cfg.max_temp_c:
        max_w = min(max_w, cfg.derate_w)
        reason += f", Temperaturschutz ({live.temperature_c:.0f} °C)"

    # Gesetzliche Grenze (z. B. 800 W für Balkonkraftwerke in DE/AT) nie überschreiten.
    max_w = max(0.0, min(max_w, cfg.legal_limit_w))
    min_w = max(0.0, min(min_w, max_w))
    return Decision(round(min_w), round(max_w), reason)


def coordinate(
    cfg: Config, base: Decision, live: LiveValues, stream: StreamState, solmate_leads: bool
) -> Decision:
    """Abstimmung mit dem Stream über den Smart Meter (``grid_w`` > 0 = Netzbezug).

    Führt der SolMate, übernimmt er den Bedarf, den gerade Stream und Netz decken; der Stream regelt
    über seinen Smart Meter von selbst zurück. Führt der Stream, springt der SolMate nur bei Netzbezug ein.
    Ergebnis ist ein fester Sollwert (min = max), begrenzt durch Zeitplan-Maximum und Haushaltsgrenze.
    """
    cap = min(base.max_w, headroom(cfg, stream))
    grid = stream.grid_w or 0.0
    current = live.inject_w
    if solmate_leads:
        # Den ganzen Bedarf übernehmen, den gerade Stream und Netz decken; der Stream regelt dann zurück.
        target = current + (stream.feed_in_w or 0.0) + grid - cfg.coord_margin_w
        who = "SolMate führt"
    elif grid > cfg.coord_deadband_w:
        target = current + grid - cfg.coord_margin_w  # Stream schafft es nicht allein
        who = "Stream führt, SolMate hilft"
    else:
        target = current - 50  # langsam zurücknehmen, solange der Stream genug liefert
        who = "Stream führt"
    target = max(0.0, min(target, cap))
    return Decision(round(target), round(target), f"{base.reason}, {who} (Netz {grid:+.0f} W)")


class Controller:
    def __init__(
        self,
        cfg: Config,
        backend: SolMateBackend,
        storage: Storage,
        clock: Callable[[], datetime] | None = None,
        stream: Any | None = None,
    ):
        self.cfg = cfg
        self.backend = backend
        self.storage = storage
        self.stream_backend = stream
        self.clock = clock or getattr(backend, "now", None) or (lambda: datetime.now().astimezone())
        self.automatic = cfg.control_enabled
        self.override_until: datetime | None = None
        self.online = False
        self.last_live: LiveValues | None = None
        self.last_stream: StreamState | None = None
        self.stream_error: str | None = None
        self.last_decision: Decision | None = None
        self.applied: InjectionSettings | None = None
        self.last_error: str | None = None
        self.solmate_leads = True
        self.boost_until: datetime | None = None
        self.boost_requested_w = 0.0
        self.boost_total_s = 0
        self.boost_sent_w = 0.0
        self.boost_sent_until: datetime | None = None  # bis wann der SolMate den letzten Befehl ausführt
        self.boost_note: str | None = None
        self._apply_charging_overrides(storage.get_setting("charging") or {})
        f = storage.get_setting("follow") or {}
        if isinstance(f.get("enabled"), bool):
            cfg.follow.enabled = f["enabled"]
        # Verbrauch ausgleichen: liefert {"plugs_w", "others_w"} (wird von der Hausansicht gesetzt)
        self.demand_provider: Callable[[], dict[str, float] | None] | None = None
        self.follow_state: dict[str, Any] | None = None
        self.follow_sent_w = 0.0
        self.follow_until: datetime | None = None
        self.solmate_info: dict[str, Any] | None = None
        self.solmate_info_at: datetime | None = None
        self.charge_plan: ChargePlan | None = None
        self.charge_active = False
        self._charge_was_dry = True
        self.charge_sent_until: datetime | None = None
        self._task: asyncio.Task | None = None
        self._wake = asyncio.Event()
        self._lock = asyncio.Lock()

    # --- Lebenszyklus -----------------------------------------------------------------------------

    async def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="solmate-controller")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    def event(self, level: str, message: str) -> None:
        getattr(log, "warning" if level == "warn" else level, log.info)(message)
        self.storage.add_event(level, message)

    async def _run(self) -> None:
        backoff = self.cfg.interval_s
        last_prune = datetime.min.replace(tzinfo=timezone.utc)
        while True:
            try:
                await self.tick()
                backoff = self.cfg.interval_s
            except asyncio.CancelledError:
                raise
            except SolMateError as exc:  # Gerät antwortet, lehnt aber einen Befehl ab → bleibt online
                msg = f"SolMate hat einen Befehl abgelehnt: {exc}"
                if msg != self.last_error:
                    self.event("warn", msg)
                self.last_error = msg
            except Exception as exc:  # Gerät offline, Netz weg …
                self.online = False
                msg = f"Fehler bei der Kommunikation: {exc}"
                if msg != self.last_error:
                    self.event("error", msg)
                self.last_error = msg
                backoff = min(backoff * 2, 600)
            now = datetime.now(timezone.utc)
            if now - last_prune > timedelta(days=1):
                self.storage.prune(self.cfg.retention_days)
                last_prune = now
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), backoff)
            except asyncio.TimeoutError:
                pass

    def poke(self) -> None:
        """Nächsten Zyklus sofort ausführen (z. B. nach Änderung in der Weboberfläche)."""
        self._wake.set()

    # --- ein Regelzyklus --------------------------------------------------------------------------

    async def _read_stream(self) -> None:
        if self.stream_backend is None:
            return
        try:
            self.last_stream = await self.stream_backend.get_state()
            self.storage.add_stream_sample(self.last_stream)
            if self.stream_error:
                self.event("info", "EcoFlow Stream wieder erreichbar.")
            self.stream_error = None
        except Exception as exc:  # Stream-Ausfall darf den SolMate-Betrieb nicht stören
            msg = f"EcoFlow nicht erreichbar: {exc}"
            if msg != self.stream_error:
                self.event("warn", msg)
            self.stream_error = msg
            self.last_stream = None

    def _stream_fresh(self) -> StreamState | None:
        s = self.last_stream
        if s is None or self.stream_error:
            return None
        return s

    async def tick(self) -> None:
        async with self._lock:
            live = await self.backend.get_live_values()
            if not self.online:
                self.event("info", "SolMate ist online.")
            self.online = True
            self.last_error = None
            self.last_live = live
            self.storage.add_sample(live)
            await self._read_stream()

            if self.applied is None:
                self.applied = await self.backend.get_injection_settings()
            await self._charge_tick(live)
            await self._follow_tick()

            now = self.clock()
            if await self._boost_tick(now):
                return
            if self.override_until and now >= self.override_until:
                self.override_until = None
                self.event("info", "Manuelle Übersteuerung beendet, Automatik übernimmt wieder.")
            if not self.automatic or self.override_until:
                return

            decision = decide(self.cfg, now, live)
            stream = self._stream_fresh()
            if stream is not None:
                if self.cfg.ecoflow_strategy != "monitor" and stream.grid_w is not None:
                    self._update_leader(live, stream)
                    decision = coordinate(self.cfg, decision, live, stream, self.solmate_leads)
                    if (
                        self.applied
                        and self.applied.min_w == self.applied.max_w
                        and abs(decision.max_w - self.applied.max_w) < self.cfg.coord_deadband_w
                    ):
                        self.last_decision = decision
                        return  # kleine Änderungen nicht senden, schont das Gerät
                else:
                    cap = round(headroom(self.cfg, stream))
                    if decision.max_w > cap:
                        decision = Decision(min(decision.min_w, cap), cap, decision.reason + ", Haushaltsgrenze")
            self.last_decision = decision
            await self._apply(decision.min_w, decision.max_w, self.cfg.reserve_percent, decision.reason)

    # --- Günstig-Laden: Einstellungen aus der App ---------------------------------------------------

    CHARGING_KEYS = ("enabled", "dry_run", "target_percent")

    def _apply_charging_overrides(self, values: dict[str, Any]) -> None:
        c = self.cfg.charging
        if isinstance(values.get("enabled"), bool):
            c.enabled = values["enabled"]
        if isinstance(values.get("dry_run"), bool):
            c.dry_run = values["dry_run"]
        t = values.get("target_percent")
        if isinstance(t, (int, float)) and not isinstance(t, bool):
            c.target_percent = max(50.0, min(100.0, float(t)))

    async def update_charging(self, values: dict[str, Any]) -> None:
        """Einstellungen aus der App übernehmen und dauerhaft speichern (überschreiben die config.toml)."""
        values = {k: v for k, v in values.items() if k in self.CHARGING_KEYS}
        async with self._lock:
            was_active = self.charge_active
            self._apply_charging_overrides(values)
            stored = {**(self.storage.get_setting("charging") or {}), **values}
            self.storage.set_setting("charging", stored)
            c = self.cfg.charging
            if was_active and (not c.enabled or c.dry_run):  # laufendes echtes Laden sauber beenden
                if not self._charge_was_dry:
                    try:
                        await self.backend.set_boost_charging(0, 0)
                    except Exception as exc:
                        self.event("warn", f"Günstig-Laden ließ sich nicht beenden: {exc}")
                self.charge_active = False
                self.charge_sent_until = None
            self.event("info", "Günstig-Laden: " + ("aus" if not c.enabled else
                       f"an, Ziel {c.target_percent:.0f} %" + (" (Probemodus)" if c.dry_run else " (aktiv)")))
        self.poke()

    async def solmate_details(self, max_age_s: float = 600) -> dict[str, Any]:
        """Firmware, IP, WLAN-Signal, Lade-Boost – vom Gerät, 10 min zwischengespeichert."""
        now = datetime.now(timezone.utc)
        if self.solmate_info and self.solmate_info_at and (now - self.solmate_info_at).total_seconds() < max_age_s:
            return self.solmate_info
        info: dict[str, Any] = {}
        try:
            info["info"] = await self.backend.get_info()
        except Exception as exc:
            info["error"] = str(exc)
        request = getattr(self.backend, "request", None)
        if request is not None:
            for key, route in (("wifis", "list_wifis"), ("boost_charging", "get_boost_charging"),
                               ("flex_tariff", "get_flex_tariff_mode")):
                try:
                    info[key] = await request(route)
                except Exception:
                    info[key] = None
        self.solmate_info, self.solmate_info_at = info, now
        return info

    async def _stop_follow(self) -> None:
        if self.follow_until is not None:
            await self.backend.set_boost(0, 0)
            self.event("info", "Verbrauch ausgleichen: SolMate regelt wieder selbst")
        self.follow_until = None
        self.follow_sent_w = 0.0

    async def _follow_tick(self) -> None:
        """Verbrauch ausgleichen: SolMate per Boost auf die Lücke zwischen Steckdosen und Stream/PowerStream stellen."""
        c = self.cfg.follow
        if not c.enabled or self.demand_provider is None:
            if self.follow_until is not None:
                await self._stop_follow()
            self.follow_state = None
            return
        if self.boost_until is not None or self.charge_active:
            # eigener Boost oder Günstig-Laden hat Vorrang
            self.follow_until = None
            self.follow_sent_w = 0.0
            self.follow_state = {"paused": "Boost läuft" if self.boost_until else "Günstig-Laden läuft"}
            return
        snap = self.demand_provider() or {}
        t = follow_target(c, snap.get("plugs_w", 0.0), snap.get("others_w", 0.0), self.cfg.legal_limit_w)
        now = self.clock()
        self.follow_state = {**t, "active": t["solmate_w"] > 0}
        if t["solmate_w"] <= 0:
            await self._stop_follow()
            return
        expiring = self.follow_until is None or (self.follow_until - now).total_seconds() < 60
        if expiring or abs(t["solmate_w"] - self.follow_sent_w) >= c.deadband_w:
            try:
                await self.backend.set_boost(c.hold_s, t["solmate_w"])
            except SolMateError as exc:
                self.event("warn", f"Verbrauch ausgleichen: SolMate lehnt ab: {exc}")
                self.follow_state["error"] = str(exc)
                return
            if self.follow_until is None:
                self.event("info", f"Verbrauch ausgleichen: SolMate speist {t['solmate_w']} W ein "
                                   f"(Steckdosen {t['demand_w']} W, Stream/PowerStream {t['others_w']} W)")
            self.follow_until = now + timedelta(seconds=c.hold_s)
            self.follow_sent_w = t["solmate_w"]

    async def update_follow(self, enabled: bool) -> None:
        async with self._lock:
            self.cfg.follow.enabled = enabled
            self.storage.set_setting("follow", {"enabled": enabled})
            if not enabled:
                await self._stop_follow()
                self.follow_state = None
            self.event("info", f"Verbrauch ausgleichen {'an' if enabled else 'aus'}")
        self.poke()

    async def _charge_tick(self, live: LiveValues) -> None:
        """Günstig-Laden: im günstigen Tarif-Zeitfenster ohne Sonne rechtzeitig auf das Ziel laden."""
        c = self.cfg.charging
        if not c.enabled or self.boost_until is not None:
            return
        now = self.clock()
        p = charge_plan(c, self.cfg.home.tariff, now, live.soc_percent, live.pv_w)
        self.charge_plan = p
        probe = "[Probe] " if c.dry_run else ""
        if p.active:
            renew = self.charge_sent_until is None or (self.charge_sent_until - now) < timedelta(minutes=5)
            if not c.dry_run and renew:
                try:
                    await self.backend.set_boost_charging(p.seconds, p.watts)
                except SolMateError as exc:
                    self.event("warn", f"Günstig-Laden nicht möglich – SolMate lehnt ab: {exc}")
                    self.charge_sent_until = now + timedelta(minutes=30)  # nicht jede Runde neu versuchen
                    return
                self.charge_sent_until = now + timedelta(seconds=p.seconds)
            if not self.charge_active:
                self._charge_was_dry = c.dry_run
                self.event("info", f"{probe}Günstig-Laden: {p.watts:.0f} W aus dem Netz, Akku {live.soc_percent:.0f} % → "
                                   f"{c.target_percent:.0f} % bis {p.window_end:%H:%M} (≈{p.needed_wh:.0f} Wh)")
            self.charge_active = True
        elif self.charge_active:
            if not self._charge_was_dry:
                await self.backend.set_boost_charging(0, 0)
            self.charge_sent_until = None
            self.charge_active = False
            self.event("info", f"{probe}Günstig-Laden beendet: {p.reason}")

    def _update_leader(self, live: LiveValues, stream: StreamState) -> None:
        strategy = self.cfg.ecoflow_strategy
        if strategy == "solmate_first":
            self.solmate_leads = True
        elif strategy == "stream_first":
            self.solmate_leads = False
        elif stream.soc_percent is not None:
            # Batterieausgleich: der vollere Speicher führt; 5 % Hysterese gegen Hin- und Herspringen.
            diff = live.soc_percent - stream.soc_percent
            if self.solmate_leads and diff < -5:
                self.solmate_leads = False
            elif not self.solmate_leads and diff > 5:
                self.solmate_leads = True

    async def _apply(self, min_w: float, max_w: float, reserve: float, reason: str) -> None:
        # Die SolMate-Firmware lehnt Mindesteinspeisungen über 200 W ab (laut get_api_info).
        min_w = min(min_w, MAX_MIN_INJECTION_W, max_w)
        cur = self.applied
        changes = []
        # Reihenfolge so wählen, dass min <= max auch zwischendurch gilt.
        if cur is None or max_w != cur.max_w:
            if cur is None or max_w > cur.max_w:
                await self.backend.set_max_injection(max_w)
                changes.append(f"max {max_w:.0f} W")
        if cur is None or min_w != cur.min_w:
            await self.backend.set_min_injection(min_w)
            changes.append(f"min {min_w:.0f} W")
        if cur is not None and max_w < cur.max_w:
            await self.backend.set_max_injection(max_w)
            changes.append(f"max {max_w:.0f} W")
        if cur is None or reserve != cur.min_battery_percent:
            await self.backend.set_min_battery_percent(reserve)
            changes.append(f"Reserve {reserve:.0f} %")
        self.applied = InjectionSettings(min_w, max_w, reserve)
        if changes:
            self.event("info", f"Einstellungen gesetzt ({reason}): " + ", ".join(changes))

    # --- Boost ------------------------------------------------------------------------------------

    def _boost_allowed(self) -> tuple[float, str | None]:
        stream = self._stream_fresh()
        cap = headroom(self.cfg, stream)
        watts = min(self.boost_requested_w, cap)
        if watts < self.boost_requested_w - 1 and stream is not None:
            return watts, f"Stream speist {stream.feed_in_w:.0f} W ein – SolMate auf {watts:.0f} W begrenzt"
        return watts, None

    async def _boost_tick(self, now: datetime) -> bool:
        """Hält eine laufende Boost-Sitzung aktuell. Gibt True zurück, solange sie läuft."""
        if self.boost_until is None:
            return False
        if now >= self.boost_until:
            self.boost_until = None
            self.boost_note = None
            self.event("info", "Boost beendet, Automatik übernimmt wieder.")
            return False
        watts, note = self._boost_allowed()
        self.boost_note = note
        expiring = (self.boost_sent_until is not None and self.boost_sent_until < self.boost_until
                    and (self.boost_sent_until - now).total_seconds() < 60)
        if expiring or abs(watts - self.boost_sent_w) >= self.cfg.coord_deadband_w:
            try:
                await self._send_boost(now, watts)
            except SolMateError as exc:  # nicht jede Runde erneut versuchen
                self.boost_until = None
                self.boost_note = None
                self.event("warn", f"Boost abgebrochen – SolMate lehnt ab: {exc}")
                return False
        return True

    async def _send_boost(self, now: datetime, watts: float) -> None:
        """Boost-Befehl in Stücken von höchstens BOOST_CHUNK_S senden; _boost_tick erneuert vor Ablauf.

        So funktionieren auch lange oder nachträglich verlängerte Boosts, ohne dass der SolMate eine
        bestimmte Höchstdauer kennen muss – und endet SolMate OS unerwartet, hört der SolMate von selbst auf.
        """
        assert self.boost_until is not None
        seconds = max(1, min(int((self.boost_until - now).total_seconds()), BOOST_CHUNK_S))
        await self.backend.set_boost(seconds, watts)
        self.boost_sent_w = watts
        self.boost_sent_until = now + timedelta(seconds=seconds)

    async def start_boost(self, minutes: float, watts: float) -> None:
        async with self._lock:
            if minutes <= 0 or watts <= 0:
                await self._stop_boost()
                return
            minutes = min(minutes, BOOST_MAX_MIN)
            self.boost_requested_w = min(watts, self.cfg.legal_limit_w)
            allowed, note = self._boost_allowed()
            now = self.clock()
            previous = self.boost_until
            self.boost_until = now + timedelta(minutes=minutes)
            try:
                await self._send_boost(now, allowed)
            except SolMateError as exc:
                # erst nach erfolgreichem Befehl als laufend merken (sonst Wiederholung in jeder Runde)
                self.boost_until = previous
                self.event("warn", f"Boost nicht gestartet – SolMate lehnt ab: {exc}")
                raise
            self.boost_total_s = int(minutes * 60)
            self.boost_note = note
            self.event("info", f"Boost: {allowed:.0f} W für {minutes:.0f} min" + (f" ({self.boost_note})" if self.boost_note else ""))
        self.poke()

    async def adjust_boost(self, delta_minutes: float) -> None:
        """Laufenden Boost verlängern oder verkürzen (z. B. ±5 min); fällt die Restzeit unter 30 s, endet er."""
        async with self._lock:
            if self.boost_until is None:
                return
            now = self.clock()
            remaining = (self.boost_until - now).total_seconds() + delta_minutes * 60
            remaining = min(remaining, BOOST_MAX_MIN * 60)
            if remaining < 30:
                await self._stop_boost()
            else:
                self.boost_until = now + timedelta(seconds=remaining)
                self.boost_total_s = max(self.boost_total_s + int(delta_minutes * 60), int(remaining))
                await self._send_boost(now, self.boost_sent_w or self._boost_allowed()[0])
                self.event("info", f"Boost {'verlängert' if delta_minutes > 0 else 'verkürzt'}: noch {remaining / 60:.0f} min")
        self.poke()

    async def _stop_boost(self) -> None:
        await self.backend.set_boost(0, 0)
        if self.boost_until is not None:
            self.event("info", "Boost manuell beendet.")
        self.boost_until = None
        self.boost_note = None
        self.boost_sent_w = 0.0
        self.boost_sent_until = None

    async def boost(self, seconds: int, watts: float) -> None:
        """Kompatibel zur Kommandozeile/REST: 0 Sekunden beendet den Boost."""
        await self.start_boost(seconds / 60, watts)

    # --- manuelle Bedienung -----------------------------------------------------------------------

    async def manual(self, min_w: float, max_w: float, reserve: float, minutes: int) -> None:
        async with self._lock:
            max_w = max(0.0, min(max_w, headroom(self.cfg, self._stream_fresh())))
            min_w = max(0.0, min(min_w, max_w))
            reserve = max(0.0, min(reserve, 100.0))
            if self.applied is None:
                self.applied = await self.backend.get_injection_settings()
            await self._apply(round(min_w), round(max_w), round(reserve), "manuell")
            self.override_until = self.clock() + timedelta(minutes=minutes) if minutes > 0 else None

    def set_automatic(self, enabled: bool) -> None:
        self.automatic = enabled
        self.override_until = None
        self.event("info", "Automatik eingeschaltet." if enabled else "Automatik ausgeschaltet.")
        self.poke()

    def status(self) -> dict[str, Any]:
        now = self.clock()
        boost = None
        if self.boost_until and now < self.boost_until:
            boost = {
                "until": self.boost_until.isoformat(),
                "remaining_s": int((self.boost_until - now).total_seconds()),
                "total_s": self.boost_total_s,
                "watts": self.boost_sent_w,
                "requested_w": self.boost_requested_w,
                "note": self.boost_note,
            }
        stream = None
        if self.cfg.ecoflow_mode != "off":
            stream = {
                "mode": self.cfg.ecoflow_mode,
                "strategy": self.cfg.ecoflow_strategy,
                "leader": "solmate" if self.solmate_leads else "stream",
                "state": self.last_stream.to_dict() if self.last_stream else None,
                "error": self.stream_error,
                "household_limit_w": self.cfg.household_limit_w,
            }
        return {
            "serial": self.backend.serial,
            "mode": self.cfg.mode,
            "online": self.online,
            "device_time": now.isoformat(),
            "automatic": self.automatic,
            "override_until": self.override_until.isoformat() if self.override_until else None,
            "live": self.last_live.to_dict() if self.last_live else None,
            "applied": self.applied.to_dict() if self.applied else None,
            "decision": self.last_decision.__dict__ if self.last_decision else None,
            "error": self.last_error,
            "legal_limit_w": self.cfg.legal_limit_w,
            "max_min_injection_w": MAX_MIN_INJECTION_W,
            "wifi_report": (lambda e: {"ts": e["ts"], "level": e["level"], "message": e["message"]} if e else None)(
                self.storage.last_event("WLAN-Check")),
            "boost": boost,
            "boost_preset": {"watts": self.cfg.boost_watts, "minutes": self.cfg.boost_minutes,
                             "step_minutes": 5, "max_minutes": BOOST_MAX_MIN},
            "stream": stream,
            "follow": {
                "enabled": self.cfg.follow.enabled,
                "max_w": self.cfg.follow.max_w,
                "base_load_w": self.cfg.follow.base_load_w,
                "sent_w": self.follow_sent_w if self.follow_until else 0,
                "state": self.follow_state,
            },
            "charging": {
                "enabled": self.cfg.charging.enabled,
                "dry_run": self.cfg.charging.dry_run,
                "target_percent": self.cfg.charging.target_percent,
                "capacity_wh": self.cfg.charging.capacity_wh,
                "max_charge_w": self.cfg.charging.max_charge_w,
                "time_of_use": self.cfg.home.tariff.time_of_use,
                "active": self.charge_active,
                "plan": self.charge_plan.to_dict() if self.charge_plan else None,
            },
            "schedule": [
                {
                    "name": r.name,
                    "start": r.start.strftime("%H:%M"),
                    "end": r.end.strftime("%H:%M"),
                    "min_w": r.min_w,
                    "max_w": r.max_w,
                    "weekdays": list(r.weekdays),
                }
                for r in self.cfg.schedule
            ],
        }
