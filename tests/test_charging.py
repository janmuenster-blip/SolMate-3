from datetime import datetime, timedelta

from solmate_os.charging import ChargeConfig, plan
from solmate_os.config import Config, HomeConfig
from solmate_os.controller import Controller
from solmate_os.simulator import SimulatedSolMate
from solmate_os.storage import Storage

ENBW = {"tariff": {"base_eur_month": 13.47, "billing": "monthly", "prices": [
    {"from": "00:00", "to": "06:00", "ct_kwh": 32.81}, {"from": "06:00", "to": "10:00", "ct_kwh": 38.79},
    {"from": "10:00", "to": "16:00", "ct_kwh": 32.81}, {"from": "16:00", "to": "24:00", "ct_kwh": 38.79}]}}


def tariff():
    return HomeConfig.from_dict(ENBW).tariff


def test_plan_starts_just_in_time():
    c = ChargeConfig(enabled=True, capacity_wh=1600, max_charge_w=1000, margin_min=30, efficiency=0.9)
    t = tariff()
    # 50 % fehlen → 889 Wh → 53 min laden + 30 min Puffer → Start 04:36 für Ende 06:00
    p = plan(c, t, datetime(2026, 11, 30, 2, 0), 50, 0)
    assert not p.active and p.start_at.strftime("%H:%M") == "04:36" and p.reason == "Start um 04:36"
    p = plan(c, t, datetime(2026, 11, 30, 4, 40), 50, 0)
    assert p.active and p.watts == 1000 and p.seconds == 80 * 60 and p.window_end.hour == 6
    assert plan(c, t, datetime(2026, 11, 30, 7, 0), 50, 0).reason == "kein günstiges Zeitfenster"
    assert plan(c, t, datetime(2026, 11, 30, 15, 50), 50, 400).reason.startswith("Solarstrom")
    assert plan(c, t, datetime(2026, 11, 30, 15, 50), 100, 0).reason.startswith("Akku voll")
    # Nachmittagsfenster: kurz vor 16 Uhr ohne Sonne → laden
    assert plan(c, t, datetime(2026, 11, 30, 15, 0), 70, 0).active


def make_ctl(tmp_path, dry_run):
    cfg = Config.from_dict({"home": ENBW, "charging": {"enabled": True, "dry_run": dry_run, "capacity_wh": 1600,
                                                        "max_charge_w": 1000}, "control": {"enabled": False}})
    t = [0.0]
    sim = SimulatedSolMate(start_time=datetime(2026, 11, 30, 4, 50).astimezone(), seed=1, clock=lambda: t[0],
                           start_soc=40)
    return Controller(cfg, sim, Storage(tmp_path / "db")), sim, t


async def test_dry_run_sends_nothing(tmp_path):
    ctl, sim, t = make_ctl(tmp_path, dry_run=True)
    await ctl.tick()
    assert ctl.charge_active and sim.charge_calls == []
    assert any("[Probe] Günstig-Laden" in e["message"] for e in ctl.storage.events())


async def test_charging_until_full_then_stop(tmp_path):
    ctl, sim, t = make_ctl(tmp_path, dry_run=False)
    await ctl.tick()
    assert sim.charge_calls[0][1] == 1000 and sim.charge_calls[0][0] == 70 * 60   # bis 06:00
    for _ in range(160):  # bis 80 Minuten in 30-s-Schritten
        t[0] += 30
        await ctl.tick()
        if not ctl.charge_active:
            break
    assert ctl.last_live.soc_percent >= 99.5 and not ctl.charge_active
    assert sim.charge_calls[-1] == (0, 0.0)                                        # sauber beendet
    msgs = [e["message"] for e in ctl.storage.events()]
    assert any("Günstig-Laden beendet: Akku voll" in m for m in msgs)


def test_request_more_than_planned():
    """Echter SolMate: 2500 W angefordert, ~1160 W erreicht → mit 1150 W planen, 2500 W anfordern."""
    c = ChargeConfig.from_dict({"enabled": True, "capacity_wh": 2500, "max_charge_w": 1150, "request_w": 2500,
                                "margin_min": 30, "efficiency": 0.9})
    t = tariff()
    # 60 % fehlen → 1667 Wh → 87 min bei 1150 W + 30 min Puffer → Start 04:03 für Ende 06:00
    p = plan(c, t, datetime(2026, 11, 30, 3, 0), 40, 0)
    assert p.start_at.strftime("%H:%M") == "04:03"
    p = plan(c, t, datetime(2026, 11, 30, 4, 10), 40, 0)
    assert p.active and p.watts == 2500
