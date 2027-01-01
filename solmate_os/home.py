"""Hausansicht: fasst Müllabfuhr, Akkus, Solarertrag mit Prognose und Stromkosten zusammen.

Läuft als eigene Hintergrundaufgabe neben der SolMate-Regelung und stört diese nicht:
fällt eine Quelle aus (Internet, EcoFlow-API), zeigt die Hausansicht die letzten bekannten Werte.
"""

from __future__ import annotations

import asyncio
import logging
import math
import random
from datetime import datetime, timedelta
from typing import Any, Callable

import aiohttp

from .config import Config, HomeDevice
from .ecoflow import EcoFlowClient, _find
from .ecoflow_history import today as ecoflow_today
from .forecast import SimulatedForecast, SolarForecast
from .shelly import ShellyClient, ShellyCloud, ShellyDevice, parse_any
from .storage import Storage
from .tariff import integrate
from .tariff import summary as tariff_summary
from .waste import WasteCalendar

log = logging.getLogger(__name__)

POWERSTREAM_KEYS = ("pv1InputWatts", "pv2InputWatts", "invOutputWatts")
SMARTPLUG_WATTS_SCALE = 0.1  # 2_1.watts in 0,1 W (echtes Gerät: 120 ↔ App 12 W)


def detect_kind(raw: dict[str, Any]) -> str:
    if any(_find(raw, k) is not None for k in POWERSTREAM_KEYS):
        return "powerstream"
    if any(k.endswith(".watts") or k == "watts" for k in raw) and _find(raw, "cmsBattSoc") is None:
        return "smartplug"
    return "stream"


def parse_device(dev: HomeDevice, raw: dict[str, Any]) -> dict[str, Any]:
    """Liest Ladestand, PV-Leistung und Abgabe aus den Rohdaten eines EcoFlow-Geräts.

    PowerStream (Feldnamen laut EcoFlow-Developer-Doku, Werte in 0,1 W):
    ``20_1.pv1InputWatts``, ``20_1.pv2InputWatts``, ``20_1.invOutputWatts``, ``20_1.batSoc``, ``20_1.batInputWatts``.
    """
    kind = dev.kind if dev.kind != "auto" else detect_kind(raw)
    if kind == "smartplug":
        # EcoFlow Smart Plug: 2_1.watts (Leistung), 2_1.switchSta (ein/aus)
        scale = dev.watts_scale if dev.watts_scale is not None else SMARTPLUG_WATTS_SCALE
        watts = _find(raw, "watts")
        switch = next((v for k, v in raw.items() if k.endswith("switchSta")), None)
        return {
            "kind": "smartplug",
            "power_w": round(max(0.0, watts * scale), 1) if watts is not None else None,
            "switch_on": bool(switch) if switch is not None else None,
        }
    if kind == "powerstream":
        scale = dev.watts_scale if dev.watts_scale is not None else 0.1
        pv1, pv2 = _find(raw, "pv1InputWatts"), _find(raw, "pv2InputWatts")
        out = _find(raw, "invOutputWatts")
        bat = _find(raw, "batInputWatts")
        soc = _find(raw, "batSoc")
        pv = None if pv1 is None and pv2 is None else ((pv1 or 0) + (pv2 or 0)) * scale
        return {
            "kind": kind,
            "pv_w": round(pv, 1) if pv is not None else None,
            "pv1_w": round(pv1 * scale, 1) if pv1 is not None else None,
            "pv2_w": round(pv2 * scale, 1) if pv2 is not None else None,
            "out_w": round(max(0.0, out * scale), 1) if out is not None else None,
            "battery_w": round(bat * scale, 1) if bat is not None else None,
            # Ohne angeschlossenen Akku meldet der PowerStream 0 %.
            "soc_percent": soc if soc else None,
        }
    scale = dev.watts_scale if dev.watts_scale is not None else 1.0
    conn = _find(raw, "gridConnectionPower")
    pv = _find(raw, "powGetPvSum")
    bat = _find(raw, "powGetBpCms")
    return {
        "kind": "stream",
        "pv_w": pv * scale if pv is not None else None,
        "out_w": max(0.0, -conn * scale) if conn is not None else None,
        "battery_w": bat * scale if bat is not None else None,
        "soc_percent": _find(raw, "cmsBattSoc") or _find(raw, "f32ShowSoc") or _find(raw, "soc"),
    }


REPORT_PREFIX = "WLAN-Check"
DROP_PREFIX = "Fehler bei der Kommunikation"
ONLINE_MSG = "SolMate ist online."


def connection_stats(events: list[dict[str, Any]], since: datetime, now: datetime) -> dict[str, Any]:
    """Verbindungsabbrüche zum SolMate seit ``since`` aus dem Ereignisprotokoll.

    Abbruch = Ereignis „Fehler bei der Kommunikation …“, wieder da = „SolMate ist online.“
    """
    drops = 0
    offline_s = 0.0
    down_since: datetime | None = None
    for e in events:
        ts = datetime.fromisoformat(e["ts"])
        if e["message"].startswith(DROP_PREFIX):
            drops += 1
            if down_since is None:
                down_since = max(ts, since)
        elif e["message"] == ONLINE_MSG and down_since is not None:
            offline_s += (ts - down_since).total_seconds()
            down_since = None
    still_offline = down_since is not None
    if still_offline:
        offline_s += (now - down_since).total_seconds()
    return {"drops": drops, "offline_min": round(offline_s / 60), "offline_now": still_offline}


def sum_series(series: list[list[tuple[str, float | None]]], bucket_min: int = 5) -> list[dict[str, Any]]:
    """Mehrere Leistungs-Zeitreihen (unterschiedliche Abfrageintervalle) zu einer Summenkurve.

    Je Zeitreihe wird pro Intervall (Standard 5 min) gemittelt, dann über alle Reihen summiert.
    """
    buckets: dict[datetime, float] = {}
    for rows in series:
        acc: dict[datetime, list[float]] = {}
        for ts, w in rows:
            if w is None:
                continue
            t = datetime.fromisoformat(ts)
            b = t.replace(minute=t.minute - t.minute % bucket_min, second=0, microsecond=0)
            acc.setdefault(b, []).append(float(w))
        for b, values in acc.items():
            buckets[b] = buckets.get(b, 0.0) + sum(values) / len(values)
    return [{"ts": (b + timedelta(minutes=bucket_min / 2)).isoformat(), "w": round(w, 1)} for b, w in sorted(buckets.items())]


class SimulatedDevices:
    """Weitere EcoFlow-Geräte für den Simulator: ein Stream AC Pro und ein PowerStream."""

    def __init__(self, forecast: SimulatedForecast, seed: int | None = None):
        self.forecast = forecast
        self.rng = random.Random(seed)
        self.soc = 72.0
        self.devices = [
            HomeDevice("SIM-STREAM-AC", "Stream AC Pro", "stream"),
            HomeDevice("SIM-POWERSTREAM", "PowerStream", "powerstream"),
        ]

    def read(self, sn: str, now: datetime) -> dict[str, Any]:
        h = now.hour + now.minute / 60
        sun = math.sin(math.pi * (h - 7) / 10) if 7 <= h <= 17 else 0.0
        if sn == "SIM-POWERSTREAM":
            pv = max(0.0, 760 * sun * self.rng.uniform(0.6, 1.0))
            return {"20_1.pv1InputWatts": round(pv * 5.2), "20_1.pv2InputWatts": round(pv * 4.8),
                    "20_1.invOutputWatts": round(min(800, pv) * 9.5), "20_1.batSoc": 0}
        self.soc = max(8.0, min(100.0, self.soc + (0.4 if sun > 0.3 else -0.2)))
        return {"cmsBattSoc": round(self.soc), "powGetPvSum": 0, "gridConnectionPower": -round(120 * (1 - sun)),
                "powGetBpCms": round(80 * sun - 120 * (1 - sun))}


class SimulatedShelly:
    """Zwei Verbraucher mit Shelly Plug für den Simulator."""

    def __init__(self, seed: int | None = None):
        self.rng = random.Random(seed)
        self.devices = [ShellyDevice("Waschmaschine", "sim", "load"), ShellyDevice("Kühlschrank", "sim", "load")]

    def read(self, name: str, now: datetime) -> dict[str, Any]:
        if name == "Waschmaschine":
            on = 10 <= now.hour < 12 or 18 <= now.hour < 19
            return {"power_w": round(self.rng.uniform(150, 2100), 1) if on else 0.0, "phases_w": []}
        return {"power_w": round(self.rng.choice([0.0, 0.0, 85.0, 92.0]), 1), "phases_w": []}


class HomeService:
    def __init__(
        self,
        cfg: Config,
        storage: Storage,
        ctl: Any = None,
        ecoflow: EcoFlowClient | None = None,
        clock: Callable[[], datetime] | None = None,
    ):
        self.cfg = cfg
        self.home = cfg.home
        self.storage = storage
        self.ctl = ctl
        # Für Leistungswerte die Gerätezeit verwenden (Simulator kann schneller laufen),
        # für Kalender und Kosten immer die echte Uhrzeit.
        self.power_clock = clock or (ctl.clock if ctl is not None else lambda: datetime.now().astimezone())
        self.wall_clock: Callable[[], datetime] = lambda: datetime.now().astimezone()
        self.waste = WasteCalendar(
            self.home.waste_types, self.home.waste_ics_urls, self.home.waste_ics_files, self.home.waste_rules
        )
        self.simulated = cfg.mode == "simulator"
        self.forecast: Any = None
        if self.home.forecast and self.home.forecast.planes:
            self.forecast = SolarForecast(self.home.forecast)
        elif self.simulated:
            self.forecast = SimulatedForecast(clock=self.power_clock)
        self.sim_devices = SimulatedDevices(self.forecast) if self.simulated and not self.home.devices else None
        self.devices = list(self.sim_devices.devices) if self.sim_devices else list(self.home.devices)
        if cfg.ecoflow_mode != "off":  # der Haupt-Stream kommt schon über die Regelung
            self.devices = [d for d in self.devices if d.sn != cfg.ecoflow_stream_sn]
        self.ecoflow = ecoflow
        self._own_ecoflow = False
        if self.ecoflow is None and self.devices and not self.sim_devices:
            if isinstance(getattr(ctl, "stream_backend", None), EcoFlowClient):
                self.ecoflow = ctl.stream_backend
            elif cfg.ecoflow_access_key and cfg.ecoflow_secret_key:
                self.ecoflow = EcoFlowClient(cfg.ecoflow_access_key, cfg.ecoflow_secret_key, "", host=cfg.ecoflow_host)
                self._own_ecoflow = True
        if ctl is not None:
            ctl.demand_provider = self.demand_snapshot
        self.sim_shelly = SimulatedShelly() if self.simulated and not self.home.shelly else None
        self.shelly_devices = self.sim_shelly.devices if self.sim_shelly else list(self.home.shelly)
        self.shelly_clients = {d.name: ShellyClient(d) for d in self.shelly_devices}
        # Shelly Cloud als Ersatzweg, wenn die Steckdosen lokal nicht erreichbar sind (Rechner unterwegs)
        self.shelly_cloud = (ShellyCloud(self.home.shelly_cloud_server, self.home.shelly_cloud_key)
                             if self.home.shelly_cloud_server and self.home.shelly_cloud_key and not self.sim_shelly
                             else None)
        self._shelly_local_retry: dict[str, float] = {}  # Name → monotonic-Zeit des nächsten lokalen Versuchs
        self.shelly_state: dict[str, dict[str, Any]] = {}
        self._shelly_task: asyncio.Task | None = None
        self.eco_today: dict[str, Any] | None = None
        self._eco_main_sn: str | None = None
        self.device_state: dict[str, dict[str, Any]] = {}
        self.device_error: dict[str, str] = {}
        self._session: aiohttp.ClientSession | None = None
        self._task: asyncio.Task | None = None
        self._energy_cache: tuple[datetime, dict[str, Any]] | None = None
        self._production_cache: dict[str, tuple[datetime, dict[str, Any]]] = {}
        self.refmeters: list[dict[str, Any]] | None = None   # Referenzzähler im SolMate (SolBrain)
        self.refmeter_error: str | None = None
        self._solbrain_samples: list[tuple[float, float, float]] = []  # (Zeit, SolMate-Abgabe, Summe Steckdosen)

    # --- Lebenszyklus -----------------------------------------------------------------------------

    async def start(self) -> None:
        self._session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=20), headers={"User-Agent": "solmate-os"}, trust_env=True
        )
        self._task = asyncio.create_task(self._run(), name="home-service")
        if self.shelly_devices:
            self._shelly_task = asyncio.create_task(self._shelly_run(), name="home-shelly")

    async def stop(self) -> None:
        for task in (self._task, self._shelly_task):
            if task:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        if self._session:
            await self._session.close()
        if self._own_ecoflow and self.ecoflow:
            await self.ecoflow.stop()

    async def _run(self) -> None:
        last_waste = last_forecast = last_eco = last_ref = datetime.min
        while True:
            now = datetime.now()
            try:
                await self.daily_report_if_due()
                if now - last_waste > timedelta(hours=6) or (self.waste.error and now - last_waste > timedelta(minutes=30)):
                    await self.waste.refresh(self._session, self.wall_clock().date())
                    last_waste = now
                if self.forecast and now - last_forecast > timedelta(minutes=30):
                    await self.forecast.refresh(self._session, self.power_clock())
                    last_forecast = now
                await self.poll_devices()
                if now - last_ref > timedelta(minutes=10):
                    last_ref = now
                    await self.poll_refmeters()
                if now - last_eco > timedelta(minutes=15):
                    last_eco = now
                    await self.poll_ecoflow_today()
            except asyncio.CancelledError:
                raise
            except Exception:  # nie die ganze Hausansicht anhalten
                log.exception("Hausansicht: Fehler beim Aktualisieren")
            await asyncio.sleep(self.home.interval_s)

    async def daily_report_if_due(self) -> dict[str, Any] | None:
        """Einmal täglich ab ``report_hour`` (Standard 20 Uhr): WLAN-Bericht zum SolMate ins Protokoll."""
        if self.ctl is None or self.cfg.mode == "simulator":
            return None
        now = self.wall_clock()
        if now.hour < self.home.report_hour:
            return None
        last = self.storage.last_event(REPORT_PREFIX)
        if last and datetime.fromisoformat(last["ts"]).astimezone().date() == now.date():
            return None
        return await self.daily_report(now)

    async def daily_report(self, now: datetime) -> dict[str, Any]:
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        stats = connection_stats(self.storage.events_since(midnight), midnight, now)
        signal = None
        request = getattr(self.ctl.backend, "request", None)
        if request is not None and getattr(self.ctl.backend, "local", False) and self.ctl.online:
            try:
                wifis = (await request("list_wifis") or {}).get("wifis", [])
                wifis = sorted(wifis, key=lambda w: -int(str(w.get("quality", "0/1")).split("/")[0]))
                signal = [{"ssid": w.get("ssid") or "(verborgen)", "quality": w.get("quality")} for w in wifis[:3]]
            except Exception as exc:  # Bericht trotzdem schreiben
                log.info("WLAN-Signal nicht abfragbar: %s", exc)
        parts = [f"{stats['drops']} Abbrüche" if stats["drops"] != 1 else "1 Abbruch",
                 f"{stats['offline_min']} min offline"]
        if stats["offline_now"]:
            parts.append("gerade offline")
        if signal:
            parts.append("Signal " + ", ".join(f"{w['ssid']} {w['quality']}" for w in signal))
        msg = f"{REPORT_PREFIX} {now:%H:%M}: SolMate " + ", ".join(parts)
        level = "warn" if stats["drops"] >= 3 or stats["offline_now"] else "info"
        self.ctl.event(level, msg)
        return {**stats, "signal": signal, "message": msg}

    def demand_snapshot(self) -> dict[str, float]:
        """Für „Verbrauch ausgleichen“: Steckdosen-Verbrauch und Abgabe von Stream/PowerStream (W)."""
        plugs = 0.0
        for d in self.shelly_devices:
            st = self.shelly_state.get(d.name, {})
            if d.role == "load" and st.get("online") and st.get("switch_on") is not False:
                plugs += st.get("power_w") or 0.0
        others = 0.0
        for dev in self.devices:
            st = self.device_state.get(dev.sn, {})
            if dev.sn in self.device_error or not st:
                continue
            if st.get("kind") == "smartplug":
                if st.get("switch_on") is not False:
                    plugs += st.get("power_w") or 0.0
            else:
                others += st.get("out_w") or 0.0
        ctl = self.ctl
        if ctl is not None and ctl.last_stream is not None and not ctl.stream_error:
            others += ctl.last_stream.feed_in_w or 0.0
        return {"plugs_w": round(plugs, 1), "others_w": round(others, 1)}

    def _ecoflow_devices(self, energy: dict[str, Any]) -> list[dict[str, Any]]:
        """Stream-Einheiten und PowerStream mit allen gelesenen Werten (für die EcoFlow-Seite)."""
        out = []
        for dev in self.devices:
            if self._is_plug(dev):
                continue
            st = self.device_state.get(dev.sn, {})
            e = energy["today"]["devices"].get(dev.sn, {})
            out.append({
                "name": dev.name or dev.sn, "sn": dev.sn, "kind": st.get("kind", dev.kind),
                "online": dev.sn not in self.device_error and bool(st), "error": self.device_error.get(dev.sn),
                **{k: st.get(k) for k in ("soc_percent", "pv_w", "pv1_w", "pv2_w", "out_w", "battery_w")},
                "today_pv_kwh": round(e.get("pv_wh", 0) / 1000, 2), "today_out_kwh": round(e.get("out_wh", 0) / 1000, 2),
            })
        return out

    def _boost_status(self) -> dict[str, Any] | None:
        if self.ctl is None:
            return None
        st = self.ctl.status()
        return {"active": st["boost"], "preset": st["boost_preset"], "online": self.ctl.online}

    def last_report(self) -> dict[str, Any] | None:
        e = self.storage.last_event(REPORT_PREFIX)
        if not e:
            return None
        return {"ts": e["ts"], "level": e["level"], "message": e["message"]}

    async def set_plug(self, name: str, on: bool) -> None:
        """Steckdose (Shelly oder EcoFlow Smart Plug) schalten – nur wenn in der Konfiguration freigegeben."""
        for d in self.shelly_devices:
            if d.name == name and d.role == "load":
                if not d.switchable:
                    raise PermissionError(f"„{name}“ ist nicht zum Schalten freigegeben (switchable = true).")
                if self.sim_shelly:
                    self.shelly_state.setdefault(name, {})["switch_on"] = on
                else:
                    await self._shelly_switch(d, on)
                    self.shelly_state.setdefault(name, {})["switch_on"] = on
                self._log_switch(name, on)
                return
        for dev in self.devices:
            if self._is_plug(dev) and self._plug_name(dev) == name:
                if not dev.switchable:
                    raise PermissionError(f"„{name}“ ist nicht zum Schalten freigegeben (switchable = true).")
                if self.ecoflow is None:
                    raise RuntimeError("EcoFlow nicht verbunden")
                await self.ecoflow.set_plug(dev.sn, on)
                self.device_state.setdefault(dev.sn, {})["switch_on"] = on
                self._log_switch(name, on)
                return
        raise KeyError(name)

    def _log_switch(self, name: str, on: bool) -> None:
        msg = f"Steckdose „{name}“ {'eingeschaltet' if on else 'ausgeschaltet'}"
        if self.ctl is not None:
            self.ctl.event("info", msg)
        else:
            self.storage.add_event("info", msg)

    async def poll_ecoflow_today(self) -> None:
        """Tageswerte des STREAM-Systems direkt von EcoFlow (alle 15 min)."""
        stream = next((d for d in self.devices if (self.device_state.get(d.sn, {}).get("kind") or d.kind) == "stream"),
                      None)
        if stream is None or self.ecoflow is None or self.sim_devices:
            return
        try:
            if self._eco_main_sn is None:
                self._eco_main_sn = await self.ecoflow.main_sn(stream.sn)
            data = await ecoflow_today(self.ecoflow, self._eco_main_sn, self.wall_clock())
            data["updated"] = self.wall_clock().isoformat()
            self.eco_today = data
        except Exception as exc:
            log.info("EcoFlow-Tageswerte nicht abrufbar: %s", exc)

    async def _shelly_run(self) -> None:
        while True:
            await self.poll_shelly()
            await asyncio.sleep(self.home.shelly_interval_s)

    LOCAL_RETRY_S = 300.0  # unterwegs: lokal nur alle 5 min erneut versuchen, sonst gleich über die Cloud

    async def _shelly_local(self, dev: ShellyDevice) -> dict[str, Any]:
        client = self.shelly_clients[dev.name]
        if self.shelly_cloud is None:
            return await client.read(self._session)
        # Mit Cloud als Ersatz: lokal kurz warten, damit unterwegs nicht jede Steckdose 20 s hängt
        return await asyncio.wait_for(client.read(self._session), timeout=4)

    async def _shelly_switch(self, dev: ShellyDevice, on: bool) -> None:
        via_cloud = self.shelly_state.get(dev.name, {}).get("via") == "cloud"
        if not via_cloud or self.shelly_cloud is None:
            try:
                if self.shelly_cloud is None:
                    await self.shelly_clients[dev.name].set_switch(self._session, on)
                else:
                    await asyncio.wait_for(self.shelly_clients[dev.name].set_switch(self._session, on), timeout=4)
                return
            except asyncio.CancelledError:
                raise
            except Exception:
                if self.shelly_cloud is None:
                    raise
        await self.shelly_cloud.devices(self._session, asyncio.get_running_loop().time())
        cid = self.shelly_cloud.find_id(dev)
        if cid is None:
            raise RuntimeError(f"„{dev.name}“ ist lokal nicht erreichbar und nicht in der Shelly Cloud")
        await self.shelly_cloud.set_switch(self._session, cid, on)

    async def poll_shelly(self) -> None:
        """Shelly-Messgeräte abfragen: lokal im Heimnetz (Standard alle 10 s), sonst über die Shelly Cloud."""
        now = self.power_clock()
        mono = asyncio.get_running_loop().time()
        missing: dict[str, str] = {}
        for dev in self.shelly_devices:
            if self.shelly_cloud is not None and self._shelly_local_retry.get(dev.name, 0.0) > mono:
                missing[dev.name] = "lokal nicht erreichbar"
                continue
            try:
                if self.sim_shelly:
                    data = self.sim_shelly.read(dev.name, now)
                else:
                    data = await self._shelly_local(dev)
                self._shelly_local_retry.pop(dev.name, None)
                self._store_shelly(dev, data, now, "local")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                missing[dev.name] = f"{exc or type(exc).__name__}"
                if self.shelly_cloud is not None:
                    self._shelly_local_retry[dev.name] = mono + self.LOCAL_RETRY_S
        if missing and self.shelly_cloud is not None:
            try:
                await self.shelly_cloud.devices(self._session, mono)
                status = await self.shelly_cloud.all_status(self._session)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                status = {}
                for name in missing:
                    missing[name] += f"; Cloud: {exc or type(exc).__name__}"
            for dev in self.shelly_devices:
                if dev.name not in missing:
                    continue
                cid = self.shelly_cloud.find_id(dev)
                st = status.get(cid) if cid else None
                if st is None:
                    missing[dev.name] += "; nicht in der Shelly Cloud" if status else ""
                    continue
                if (st.get("cloud") or {}).get("connected") is False:
                    missing[dev.name] += "; Cloud: Gerät offline"
                    continue
                try:
                    self._store_shelly(dev, parse_any(dev, st), now, "cloud")
                    missing.pop(dev.name)
                except ValueError as exc:
                    missing[dev.name] += f"; Cloud: {exc}"
        for name, err in missing.items():
            old = self.shelly_state.get(name, {})
            self.shelly_state[name] = {**old, "online": False, "error": f"{name}: {err}"}

    def _store_shelly(self, dev: ShellyDevice, data: dict[str, Any], now: datetime, via: str) -> None:
        self.shelly_state[dev.name] = {**data, "online": True, "error": None, "updated": now.isoformat(), "via": via}
        self.storage.add_shelly_sample(now, dev.name, data["power_w"])

    @staticmethod
    def _plug_name(dev: HomeDevice) -> str:
        return dev.name or dev.sn

    def _is_plug(self, dev: HomeDevice) -> bool:
        return (self.device_state.get(dev.sn, {}).get("kind") or dev.kind) == "smartplug"

    def _load_names(self) -> list[str]:
        """Alle Verbraucher-Steckdosen: Shelly (role = load) und EcoFlow Smart Plugs."""
        names = [d.name for d in self.shelly_devices if d.role == "load"]
        return names + [self._plug_name(d) for d in self.devices if self._is_plug(d)]

    def _grid_shellies(self) -> list[ShellyDevice]:
        return [d for d in self.shelly_devices if d.role == "grid"]

    async def poll_devices(self) -> None:
        now = self.power_clock()
        for dev in self.devices:
            try:
                if self.sim_devices:
                    raw = self.sim_devices.read(dev.sn, now)
                elif self.ecoflow:
                    raw = await self.ecoflow.quota_all(dev.sn)
                else:
                    raise RuntimeError("EcoFlow-Schlüssel fehlen")
                state = parse_device(dev, raw)
                state["updated"] = now.isoformat()
                self.device_state[dev.sn] = state
                self.device_error.pop(dev.sn, None)
                if state["kind"] == "smartplug":  # Verbraucher: wie Shelly-Steckdosen speichern
                    if state.get("power_w") is not None:
                        self.storage.add_shelly_sample(now, self._plug_name(dev), state["power_w"])
                    continue
                self.storage.add_home_sample(
                    now, dev.sn, state.get("soc_percent"), state.get("pv_w"), state.get("out_w"), state.get("battery_w")
                )
            except Exception as exc:
                self.device_error[dev.sn] = f"{dev.name or dev.sn}: {exc}"

    # --- Zusammenfassung --------------------------------------------------------------------------

    def _energy(self) -> dict[str, Any]:
        """Eigene Erzeugung, Netzbezug und Verbraucher für heute und den laufenden Monat.

        Energie in Wh und – mit dem Arbeitspreis zur jeweiligen Uhrzeit bewertet – in ct
        (wichtig bei zeitvariablen Tarifen). 5 Minuten zwischengespeichert.
        """
        now = self.wall_clock()
        if self._energy_cache and now - self._energy_cache[0] < timedelta(minutes=5):
            return self._energy_cache[1]
        st = self.storage
        price = self.home.tariff.price_at
        pnow = self.power_clock()
        midnight = pnow.replace(hour=0, minute=0, second=0, microsecond=0)
        month = midnight.replace(day=1)
        has_meter = self.has_grid_meter
        out = {}
        for key, since in (("today", midnight), ("month", month)):
            own_wh = own_ct = 0.0
            per_device = {}
            sources = [st.power_series("samples", "inject_w", since),
                       st.power_series("stream_samples", "feed_in_w", since)]
            for dev in self.devices:
                if self._is_plug(dev):
                    continue
                series = st.power_series("home_samples", "out_w", since, dev.sn)
                sources.append(series)
                per_device[dev.sn] = {
                    "out_wh": integrate(series)["pos_wh"],
                    "pv_wh": integrate(st.power_series("home_samples", "pv_w", since, dev.sn))["pos_wh"],
                }
            charge_wh = charge_ct = 0.0
            for n, series in enumerate(sources):
                e = integrate(series, price)
                own_wh += e["pos_wh"]
                own_ct += e["pos_ct"]
                if n == 0:  # SolMate: negative Einspeisung = Laden aus dem Netz (z. B. Günstig-Laden)
                    charge_wh, charge_ct = e["neg_wh"], e["neg_ct"]
            # Netzstrom, der im Akku landet und später wieder abgegeben wird, ist kein Solarstrom:
            # er kostet den Preis zur Ladezeit. Eigener Solarstrom = Abgabe ins Haus minus Netzladung.
            own_wh = max(0.0, own_wh - charge_wh)
            grid: dict[str, float] | None = None
            if self._grid_shellies():  # Shelly am Zählerkasten hat Vorrang
                grid = {"pos_wh": 0.0, "neg_wh": 0.0, "pos_ct": 0.0, "neg_ct": 0.0}
                for d in self._grid_shellies():
                    e = integrate(st.power_series("shelly_samples", "power_w", since, d.name), price)
                    for k in grid:
                        grid[k] += e[k]
            elif has_meter:
                grid = integrate(st.power_series("stream_samples", "grid_w", since), price)
            loads = {}
            if key == "today":  # Verbraucher nur für heute (Shelly misst alle 10 s → viele Werte)
                for name in self._load_names():
                    e = integrate(st.power_series("shelly_samples", "power_w", since, name), price)
                    loads[name] = {"wh": e["pos_wh"], "ct": e["pos_ct"]}
            out[key] = {
                "own_wh": own_wh, "own_ct": own_ct,
                "charge_wh": charge_wh, "charge_ct": charge_ct,
                "import_wh": grid["pos_wh"] if grid else None, "import_ct": grid["pos_ct"] if grid else None,
                "export_wh": grid["neg_wh"] if grid else 0.0, "export_ct": grid["neg_ct"] if grid else 0.0,
                "devices": per_device,
                "loads": loads,
            }
        self._energy_cache = (now, out)
        return out

    # --- SolBrain: Verbrauchserkennung des SolMate prüfen ------------------------------------------

    async def poll_refmeters(self) -> None:
        """Referenzzähler aus dem SolMate lesen (alle 10 min)."""
        backend = getattr(self.ctl, "backend", None)
        if backend is None or not hasattr(backend, "list_refmeters"):
            return
        try:
            self.refmeters = await backend.list_refmeters()
            self.refmeter_error = None
        except Exception as exc:  # SolMate offline, Route fehlt (ältere Firmware) …
            self.refmeter_error = str(exc) or type(exc).__name__

    @staticmethod
    def _host(host: str) -> str:
        return host.removeprefix("http://").removeprefix("https://").split("/")[0].split(":")[0]

    def solbrain(self) -> dict[str, Any] | None:
        """Vergleich: welche Steckdosen der SolMate kennt und ob er Daten von ihnen hat; Abgabe gegen Verbrauch."""
        live = self.ctl.last_live if self.ctl is not None else None
        if self.refmeters is None and self.refmeter_error is None:
            return None
        by_ip = {self._host(d.host): d for d in self.shelly_devices if d.role == "load"}
        meters, issues = [], []
        known: set[str] = set()
        plugs_w = 0.0
        plugs_ok = True
        for m in self.refmeters or []:
            dev = by_ip.get(str(m.get("ip_address") or ""))
            st = self.shelly_state.get(dev.name, {}) if dev else {}
            if dev:
                known.add(dev.name)
            power = st.get("power_w") if st.get("online") else None
            if power is None:
                plugs_ok = False
            else:
                plugs_w += power
            meters.append({"name": m.get("name"), "app_name": dev.name if dev else None, "has_data": bool(m.get("has_data")),
                           "ip": m.get("ip_address"), "power_w": power})
            if not m.get("has_data"):
                issues.append(f"SolMate bekommt keine Daten von „{m.get('name')}“ ({m.get('ip_address')})")
            if dev is None:
                issues.append(f"„{m.get('name')}“ ({m.get('ip_address')}) ist im SolMate, aber nicht in der App")
        for d in self.shelly_devices:
            if d.role == "load" and d.name not in known:
                issues.append(f"„{d.name}“ ist in der App, aber nicht als Referenzzähler im SolMate")
        reliable = bool(live.raw.get("solbrain_reliable")) if live is not None and "solbrain_reliable" in live.raw else None
        inject = live.inject_w if live is not None else None
        now = datetime.now().timestamp()
        if inject is not None and plugs_ok and meters:
            if not self._solbrain_samples or now - self._solbrain_samples[-1][0] >= 60:
                self._solbrain_samples.append((now, max(0.0, inject), plugs_w))
        self._solbrain_samples = [x for x in self._solbrain_samples if now - x[0] <= 3600]
        hour = None
        if len(self._solbrain_samples) >= 5:
            n = len(self._solbrain_samples)
            hour = {"inject_w": round(sum(x[1] for x in self._solbrain_samples) / n),
                    "plugs_w": round(sum(x[2] for x in self._solbrain_samples) / n), "samples": n}
        return {
            "reliable": reliable, "error": self.refmeter_error, "meters": meters, "issues": issues,
            "inject_w": round(inject) if inject is not None else None,
            "plugs_w": round(plugs_w) if plugs_ok and meters else None,
            "deviation_w": round(max(0.0, inject) - plugs_w) if inject is not None and plugs_ok and meters else None,
            "hour": hour,
        }

    # --- Erzeugung: Tages-, Wochen- und Monatsübersicht ------------------------------------------

    PERIODS = {"day": 14, "week": 8, "month": 12}

    def _bucket_start(self, period: str, t: datetime) -> datetime:
        d = t.replace(hour=0, minute=0, second=0, microsecond=0)
        if period == "week":
            return d - timedelta(days=d.weekday())
        if period == "month":
            return d.replace(day=1)
        return d

    def _bucket_starts(self, period: str, now: datetime) -> list[datetime]:
        cur = self._bucket_start(period, now)
        out = [cur]
        for _ in range(self.PERIODS[period] - 1):
            if period == "day":
                cur = (cur - timedelta(days=1)).replace(hour=0)
            elif period == "week":
                cur = (cur - timedelta(days=7)).replace(hour=0)
            else:
                cur = (cur - timedelta(days=1)).replace(day=1)
            out.append(cur)
        return [b.replace(tzinfo=None).astimezone() for b in reversed(out)]  # Sommer-/Winterzeit richtig

    def production(self, period: str = "day") -> dict[str, Any]:
        """Erzeugung je Tag (14), Woche (8) oder Monat (12): Solar, Abgabe ins Haus, Netzladung, Ersparnis.

        Solar = PV aller eigenen Geräte (SolMate, Stream, PowerStream …). Ersparnis wie in der Kostenrechnung:
        Wert der Abgabe zum Preis der Abgabezeit minus Kosten der Netzladung zum Preis der Ladezeit.
        """
        if period not in self.PERIODS:
            raise ValueError("period muss day, week oder month sein")
        now = self.power_clock()
        cached = self._production_cache.get(period)
        if cached and self.wall_clock() - cached[0] < timedelta(minutes=10):
            return cached[1]
        starts = self._bucket_starts(period, now)
        since = starts[0]
        st = self.storage
        price = self.home.tariff.price_at

        def split(rows: list[tuple[str, float]]) -> list[list[tuple[str, float]]]:
            parts: list[list[tuple[str, float]]] = [[] for _ in starts]
            i = 0
            for ts, v in rows:
                t = datetime.fromisoformat(ts)
                while i + 1 < len(starts) and t >= starts[i + 1]:
                    i += 1
                parts[i].append((ts, v))
            return parts

        pv_series = [st.power_series("samples", "pv_w", since), st.power_series("stream_samples", "pv_w", since)]
        out_series = [st.power_series("stream_samples", "feed_in_w", since)]
        for dev in self.devices:
            if self._is_plug(dev):
                continue
            pv_series.append(st.power_series("home_samples", "pv_w", since, dev.sn))
            out_series.append(st.power_series("home_samples", "out_w", since, dev.sn))
        solmate = split(st.power_series("samples", "inject_w", since))
        pv_parts = [split(s) for s in pv_series]
        out_parts = [split(s) for s in out_series]
        buckets = []
        for n, start in enumerate(starts):
            solar_wh = sum(integrate(p[n])["pos_wh"] for p in pv_parts)
            sm = integrate(solmate[n], price)
            house_wh, house_ct = sm["pos_wh"], sm["pos_ct"]
            for p in out_parts:
                e = integrate(p[n], price)
                house_wh += e["pos_wh"]
                house_ct += e["pos_ct"]
            buckets.append({
                "start": start.date().isoformat(),
                "solar_kwh": round(solar_wh / 1000, 2),
                "house_kwh": round(house_wh / 1000, 2),
                "charge_kwh": round(sm["neg_wh"] / 1000, 2),
                "charge_eur": round(sm["neg_ct"] / 100, 2),
                "saved_eur": round((house_ct - sm["neg_ct"]) / 100, 2),
            })
        total = {k: round(sum(b[k] for b in buckets), 2)
                 for k in ("solar_kwh", "house_kwh", "charge_kwh", "charge_eur", "saved_eur")}
        result = {"period": period, "buckets": buckets, "total": total, "simulated": self.simulated}
        self._production_cache[period] = (self.wall_clock(), result)
        return result

    def _batteries(self) -> list[dict[str, Any]]:
        out = []
        ctl = self.ctl
        if ctl is not None and ctl.last_live is not None:
            l = ctl.last_live
            out.append({
                "name": "SolMate 3", "kind": "solmate", "soc_percent": l.soc_percent, "pv_w": l.pv_w,
                "out_w": l.inject_w, "battery_w": l.battery_w, "online": ctl.online,
                "capacity_wh": ctl.cfg.charging.capacity_wh,
                "error": None if ctl.online else ctl.last_error,
                "follow": (ctl.follow_state or {}).get("solmate_w") if ctl.cfg.follow.enabled
                and (ctl.follow_state or {}).get("active") else None,
                "charge": {"active": ctl.charge_active, "dry_run": ctl.cfg.charging.dry_run,
                           "reason": ctl.charge_plan.reason if ctl.charge_plan else None}
                if ctl.cfg.charging.enabled else None,
            })
        elif ctl is not None:  # noch nie erreicht (z. B. beim Start offline): trotzdem anzeigen
            out.append({
                "name": "SolMate 3", "kind": "solmate", "soc_percent": None, "pv_w": None,
                "out_w": None, "battery_w": None, "online": False, "error": ctl.last_error,
                "capacity_wh": ctl.cfg.charging.capacity_wh,
            })
        if ctl is not None and ctl.cfg.ecoflow_mode != "off":
            s = ctl.last_stream
            out.append({
                "name": "Stream", "kind": "stream", "online": s is not None and not ctl.stream_error,
                "soc_percent": s.soc_percent if s else None, "pv_w": s.pv_w if s else None,
                "out_w": s.feed_in_w if s else None, "battery_w": s.battery_w if s else None,
                "error": ctl.stream_error, "capacity_wh": self.home.stream_capacity_wh,
            })
        for dev in self.devices:
            st = self.device_state.get(dev.sn, {})
            if st.get("kind", dev.kind) == "powerstream" and st.get("soc_percent") is None:
                continue  # PowerStream ohne Akku → nur in der Solar-Kachel
            if self._is_plug(dev):
                continue  # Steckdosen stehen bei den Verbrauchern
            out.append({
                "name": dev.name or dev.sn, "kind": st.get("kind", dev.kind), "online": dev.sn not in self.device_error,
                "soc_percent": st.get("soc_percent"), "pv_w": st.get("pv_w"), "out_w": st.get("out_w"),
                "battery_w": st.get("battery_w"), "error": self.device_error.get(dev.sn),
                "capacity_wh": dev.capacity_wh or (self.home.stream_capacity_wh
                                                   if st.get("kind", dev.kind) == "stream" else None),
            })
        return out

    def overview(self) -> dict[str, Any]:
        """Gesamtanzeige: Ladestand aller Akkus (nach Kapazität gewichtet) und aktueller Verbrauch."""
        parts, cap_sum, stored, flow = [], 0.0, 0.0, 0.0
        for b in self._batteries():
            soc, cap = b.get("soc_percent"), b.get("capacity_wh")
            parts.append({"name": b["name"], "soc_percent": soc, "online": b.get("online", False),
                          "capacity_wh": cap, "battery_w": b.get("battery_w"), "out_w": b.get("out_w")})
            if soc is None or not b.get("online", False):
                continue
            cap = cap or 1000.0  # unbekannte Kapazität: nur grob mitzählen
            cap_sum += cap
            stored += cap * soc / 100
            flow += b.get("battery_w") or 0.0
        battery = {
            "percent": round(stored / cap_sum * 100) if cap_sum else None,
            "stored_kwh": round(stored / 1000, 2), "capacity_kwh": round(cap_sum / 1000, 2),
            "power_w": round(flow),  # positiv = laden, negativ = entladen
            "parts": parts,
        }
        house = self._house()
        own_w = sum(max(0.0, p.get("out_w") or 0.0) for p in parts)
        if house.get("load_w") is not None:
            load = {"w": round(house["load_w"]), "source": "meter", "grid_w": house.get("grid_w")}
        else:
            plugs = [c for c in self._consumers(self._energy()) if c.get("online") and c.get("power_w") is not None]
            load = {"w": round(sum(c["power_w"] for c in plugs)), "source": "plugs", "plugs": len(plugs)}
        load["own_w"] = round(own_w)
        return {"battery": battery, "load": load}

    def _solar_sources(self) -> list[dict[str, Any]]:
        """Momentane Solarleistung der Geräte, die laut solar_source zählen."""
        ps = [{"pv_w": self.device_state.get(d.sn, {}).get("pv_w")} for d in self.devices
              if self.device_state.get(d.sn, {}).get("kind", d.kind) == "powerstream"]
        mode = self.home.solar_source
        if mode == "auto":
            mode = "powerstream" if ps else "solmate"
        out = ps if mode in ("powerstream", "sum") else []
        if mode in ("solmate", "sum") and self.ctl is not None and self.ctl.last_live is not None:
            out.append({"pv_w": self.ctl.last_live.pv_w})
        return out

    def _solar(self, energy: dict[str, Any]) -> dict[str, Any]:
        pnow = self.power_clock()
        powerstreams = []
        for dev in self.devices:
            st = self.device_state.get(dev.sn)
            kind = st.get("kind") if st else dev.kind
            if kind != "powerstream":
                continue
            powerstreams.append({
                "sn": dev.sn, "name": dev.name or "PowerStream", "pv_w": st.get("pv_w") if st else None,
                "pv1_w": st.get("pv1_w") if st else None, "pv2_w": st.get("pv2_w") if st else None,
                "out_w": st.get("out_w") if st else None,
                "today_kwh": round(energy["today"]["devices"].get(dev.sn, {}).get("pv_wh", 0) / 1000, 2),
                "error": self.device_error.get(dev.sn),
            })
        since = pnow.replace(hour=0, minute=0, second=0, microsecond=0)
        mode = self.home.solar_source
        has_solmate = self.ctl is not None and self.ctl.last_live is not None
        if mode == "auto":
            mode = "powerstream" if powerstreams else "solmate"
        if mode == "solmate":
            powerstreams = []
        series = [self.storage.power_series("home_samples", "pv_w", since, p["sn"]) for p in powerstreams]
        if has_solmate and mode in ("solmate", "sum"):
            # SolMate als Solarquelle (eigene Module) – bei "sum" zusätzlich zum PowerStream.
            live = self.ctl.last_live
            powerstreams.append({
                "sn": self.ctl.backend.serial, "name": "SolMate 3", "pv_w": live.pv_w,
                "pv1_w": None, "pv2_w": None, "out_w": live.inject_w,
                "today_kwh": round(self.storage.energy(since)["pv_wh"] / 1000, 2),
                "error": None if self.ctl.online else self.ctl.last_error,
            })
            series.append(self.storage.power_series("samples", "pv_w", since))
        kinds = {("solmate" if p["name"] == "SolMate 3" else "powerstream") for p in powerstreams}
        source = "both" if len(kinds) > 1 else (kinds.pop() if kinds else "powerstream")
        actual = sum_series(series)
        if self.forecast:
            self.forecast.recompute(pnow)
        return {
            "powerstreams": powerstreams,
            "source": source,
            "actual": actual,
            "forecast": self.forecast.data if self.forecast else None,
            "forecast_error": self.forecast.error if self.forecast else None,
            "forecast_configured": self.forecast is not None,
        }

    def summary(self) -> dict[str, Any]:
        wall = self.wall_clock()
        pnow = self.power_clock()
        energy = self._energy()
        day_fraction = (pnow.hour * 3600 + pnow.minute * 60 + pnow.second) / 86400
        return {
            "title": self.home.title,
            "now": wall.isoformat(),
            "device_time": pnow.isoformat(),
            "simulated": self.simulated,
            "waste": self.waste.summary(wall.date()),
            "batteries": self._batteries(),
            "solar": self._solar(energy),
            "tariff": tariff_summary(
                self.home.tariff, self.storage.meter_readings(), energy["today"], energy["month"],
                pnow.date(), day_fraction, wall,
            ),
            "has_smart_meter": self.has_grid_meter,
            "house": self._house(),
            "wifi_report": self.last_report(),
            "boost": self._boost_status(),
            "ecoflow_today": self.eco_today,
            "ecoflow_devices": self._ecoflow_devices(energy),
            "consumers": self._consumers(energy),
            "solbrain": self.solbrain(),
            "overview": self.overview(),
        }

    @property
    def has_grid_meter(self) -> bool:
        return bool(self._grid_shellies()) or (self.ctl is not None and self.ctl.stream_backend is not None)

    def _consumers(self, energy: dict[str, Any]) -> list[dict[str, Any]]:
        out = []
        for d in self.shelly_devices:
            if d.role != "load":
                continue
            st = self.shelly_state.get(d.name, {})
            out.append({
                "name": d.name, "power_w": st.get("power_w"), "online": st.get("online", False),
                "switchable": d.switchable, "switch_on": st.get("switch_on"), "source": "shelly",
                "error": st.get("error"),
                "today_kwh": round(energy["today"]["loads"].get(d.name, {}).get("wh", 0.0) / 1000, 2),
                "today_eur": round(energy["today"]["loads"].get(d.name, {}).get("ct", 0.0) / 100, 2),
            })
        for dev in self.devices:
            if not self._is_plug(dev):
                continue
            name = self._plug_name(dev)
            st = self.device_state.get(dev.sn, {})
            out.append({
                "name": name, "power_w": st.get("power_w"), "online": dev.sn not in self.device_error and bool(st),
                "switchable": dev.switchable, "switch_on": st.get("switch_on"), "source": "ecoflow",
                "error": self.device_error.get(dev.sn),
                "today_kwh": round(energy["today"]["loads"].get(name, {}).get("wh", 0.0) / 1000, 2),
                "today_eur": round(energy["today"]["loads"].get(name, {}).get("ct", 0.0) / 100, 2),
            })
        return out

    def _house(self) -> dict[str, Any]:
        """Momentaufnahme fürs ganze Haus: Solar aller Geräte, Verbrauch und Netz (Smart Meter)."""
        ctl = self.ctl
        stream = ctl.last_stream if ctl is not None and not ctl.stream_error else None
        # Solar nach derselben Regel wie die Solar-Kachel (kein Doppelzählen gemeinsamer Module)
        solar = sum(p.get("pv_w") or 0.0 for p in self._solar_sources())
        if stream is not None and stream.pv_w is not None:
            solar += stream.pv_w
        for dev in self.devices:
            st = self.device_state.get(dev.sn, {})
            if st.get("kind") == "stream":
                solar += st.get("pv_w") or 0.0
        house = {
            "solar_w": round(solar),
            "load_w": stream.load_w if stream else None,
            "grid_w": stream.grid_w if stream else None,
            "source": "ecoflow" if stream else None,
            "phases_w": [],
        }
        grid_states = [self.shelly_state.get(d.name) for d in self._grid_shellies()]
        grid_states = [g for g in grid_states if g and g.get("online") and g.get("power_w") is not None]
        if grid_states:
            # Hausverbrauch = Netz + alles, was die eigenen Geräte gerade ins Hausnetz abgeben.
            own = 0.0
            if ctl is not None and ctl.last_live is not None:
                own += ctl.last_live.inject_w
            if stream is not None and stream.feed_in_w is not None:
                own += stream.feed_in_w
            for dev in self.devices:
                own += self.device_state.get(dev.sn, {}).get("out_w") or 0.0
            grid = sum(g["power_w"] for g in grid_states)
            house.update({
                "grid_w": round(grid, 1), "load_w": round(max(0.0, grid + own), 1), "source": "shelly",
                "phases_w": grid_states[0].get("phases_w", []) if len(grid_states) == 1 else [],
            })
        return house
