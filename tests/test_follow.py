from datetime import datetime

from solmate_os.config import Config
from solmate_os.controller import Controller
from solmate_os.follow import FollowConfig, target
from solmate_os.simulator import SimulatedSolMate
from solmate_os.storage import Storage


def test_target_math():
    c = FollowConfig(enabled=True, base_load_w=100, min_w=50, max_w=800)
    # Airfryer 1500 W + 100 W Grundlast, Stream/PowerStream liefern 600 W → Lücke 1000 → SolMate 800, 200 fehlen
    t = target(c, 1500, 600, 800)
    assert t == {"demand_w": 1600, "others_w": 600, "gap_w": 1000, "solmate_w": 800, "uncovered_w": 200}
    assert target(c, 300, 600, 800)["solmate_w"] == 0                     # Stream deckt alles
    assert target(c, 0, 30, 800)["solmate_w"] == 70                       # nur Grundlast: Lücke 70 W ≥ 50
    assert target(FollowConfig(min_w=50), 60, 0, 800)["solmate_w"] == 60
    assert target(FollowConfig(min_w=50), 40, 0, 800)["solmate_w"] == 0   # unter min_w: SolMate regelt selbst


def make(tmp_path, snap):
    cfg = Config.from_dict({"follow": {"enabled": True, "deadband_w": 25}, "control": {"enabled": False}})
    t = [0.0]
    sim = SimulatedSolMate(start_time=datetime(2026, 12, 3, 19, 0).astimezone(), seed=1, clock=lambda: t[0], start_soc=80)
    calls = []
    orig = sim.set_boost

    async def spy(seconds, watts):
        calls.append((seconds, round(watts)))
        await orig(seconds, watts)
    sim.set_boost = spy
    ctl = Controller(cfg, sim, Storage(tmp_path / "db"))
    ctl.demand_provider = lambda: snap
    return ctl, sim, t, calls


async def test_follow_tracks_and_stops(tmp_path):
    snap = {"plugs_w": 1400.0, "others_w": 900.0}
    ctl, sim, t, calls = make(tmp_path, snap)
    await ctl.tick()
    assert calls == [(180, 500)] and ctl.follow_state["active"]
    snap["plugs_w"] = 1410.0                      # kleine Änderung → nicht neu senden
    t[0] += 30; await ctl.tick()
    assert len(calls) == 1
    snap["plugs_w"] = 2000.0                      # große Änderung → nachführen, max 800
    t[0] += 30; await ctl.tick()
    assert calls[-1] == (180, 800) and ctl.follow_state["uncovered_w"] == 300
    t[0] += 30; await ctl.tick()
    assert ctl.last_live.inject_w == 800          # Simulator speist tatsächlich 800 W ein
    snap["plugs_w"] = 100.0                       # Verbrauch weg → zurückgeben
    t[0] += 30; await ctl.tick()
    assert calls[-1] == (0, 0) and ctl.follow_until is None


async def test_follow_pauses_for_user_boost_and_can_be_switched_off(tmp_path):
    snap = {"plugs_w": 1200.0, "others_w": 0.0}
    ctl, sim, t, calls = make(tmp_path, snap)
    await ctl.tick()
    await ctl.start_boost(10, 300)                # eigener Boost hat Vorrang
    t[0] += 30; await ctl.tick()
    assert ctl.follow_state == {"paused": "Boost läuft"} and calls[-1] == (600, 300)
    await ctl.start_boost(0, 0)                   # Boost aus → Ausgleich übernimmt wieder
    t[0] += 30; await ctl.tick()
    assert calls[-1] == (180, 800)
    await ctl.update_follow(False)
    assert calls[-1] == (0, 0) and not ctl.cfg.follow.enabled
    assert ctl.storage.get_setting("follow") == {"enabled": False}
