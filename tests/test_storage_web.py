from datetime import datetime, timedelta, timezone

from aiohttp.test_utils import TestClient, TestServer

from solmate_os.config import Config
from solmate_os.controller import Controller
from solmate_os.models import LiveValues
from solmate_os.simulator import SimulatedSolMate
from solmate_os.storage import Storage
from solmate_os.web import create_app


def test_energy_integration(tmp_path):
    st = Storage(tmp_path / "db")
    t0 = datetime(2026, 10, 20, 12, tzinfo=timezone.utc)
    for i in range(61):  # eine Stunde konstant 400 W PV, 300 W Einspeisung, 100 W Laden
        st.add_sample(LiveValues(t0 + timedelta(minutes=i), 400, 300, 100, 50))
    e = st.energy(t0, t0 + timedelta(hours=2))
    assert e == {"pv_wh": 400.0, "inject_wh": 300.0, "charge_wh": 100.0, "discharge_wh": 0.0}


async def test_api_roundtrip(tmp_path):
    cfg = Config()
    sim = SimulatedSolMate(seed=1)
    ctl = Controller(cfg, sim, Storage(tmp_path / "db"))
    await ctl.tick()
    async with TestClient(TestServer(create_app(ctl))) as client:
        r = await client.get("/api/status")
        body = await r.json()
        assert body["online"] and body["live"]["soc_percent"] >= 0
        r = await client.post("/api/settings", json={"min_w": 100, "max_w": 500, "reserve_percent": 25, "minutes": 10})
        assert r.status == 200 and sim.settings.max_w == 500 and sim.settings.min_battery_percent == 25
        r = await client.post("/api/settings", json={"min_w": "x", "max_w": 500})
        assert r.status == 400
        r = await client.post("/api/boost", json={"watts": 600, "minutes": 5})
        assert r.status == 200
        assert (await client.get("/api/history")).status == 200
        assert (await client.get("/api/energy")).status == 200
        assert len(await (await client.get("/api/events")).json()) >= 1
        page = await (await client.get("/")).text()
        assert "SolMate 3" in page and "Günstig-Laden" in page and "‹ HOME" in page


def test_live_values_firmware_1_2_local():
    """Echter SolMate 3, Firmware 1.2.6, lokale Schnittstelle (Nov. 2026), abgeglichen mit der SolMate-App:
    App zeigte 86 W Erzeugung, ~10 W Einspeisung → system_power ist die Einspeisung."""
    raw = {"pv_power": 88.0, "offgrid_power": 0, "battery_state": 0.68, "system_power": 8.0,
           "solbrain_reliable": False, "grid_mode": "on_grid", "temperature": 22.1}
    v = LiveValues.from_api(raw)
    assert (v.pv_w, v.inject_w, v.battery_w, v.soc_percent) == (88.0, 8.0, 80.0, 68.0)
    full = LiveValues.from_api({"pv_power": 300, "inject_power": 200, "battery_flow": -50, "battery_state": 0.5})
    assert (full.inject_w, full.battery_w) == (200, -50)  # Messwerte haben Vorrang


def test_load_env_file(tmp_path, monkeypatch):
    from solmate_os.cli import load_env_file
    f = tmp_path / "env"
    f.write_text("# Kommentar\nECOFLOW_ACCESS_KEY='alt'\nECOFLOW_ACCESS_KEY=''\nECOFLOW_ACCESS_KEY='abc'\nexport SHELLY_PASSWORD=\"x y\"\nSOLMATE_PASSWORD=vorher\n")
    monkeypatch.delenv("ECOFLOW_ACCESS_KEY", raising=False)
    monkeypatch.delenv("SHELLY_PASSWORD", raising=False)
    monkeypatch.setenv("SOLMATE_PASSWORD", "gesetzt")
    load_env_file(f)
    import os
    assert os.environ["ECOFLOW_ACCESS_KEY"] == "abc"         # letzte gültige Zeile gilt, leere übersprungen
    assert os.environ["SHELLY_PASSWORD"] == "x y"
    assert os.environ["SOLMATE_PASSWORD"] == "gesetzt"        # vorhandene Variable hat Vorrang


def test_live_values_ac_charging_from_grid():
    """Echter SolMate 3, 29.11.2026 15:28 (günstiger Tarif): kein PV, system_power negativ = Laden aus dem Netz."""
    v = LiveValues.from_api({"pv_power": 0.0, "offgrid_power": 0, "battery_state": 0.70, "system_power": -1153.0,
                             "grid_mode": "on_grid", "temperature": 20.5})
    assert (v.pv_w, v.inject_w, v.battery_w, v.soc_percent) == (0.0, -1153.0, 1153.0, 70.0)


async def test_charging_settings_api_persist(tmp_path):
    cfg = Config.from_dict({"charging": {"enabled": False}})
    st = Storage(tmp_path / "db")
    ctl = Controller(cfg, SimulatedSolMate(seed=1), st)
    await ctl.tick()
    async with TestClient(TestServer(create_app(ctl))) as client:
        r = await client.post("/api/charging", json={"enabled": True, "dry_run": True, "target_percent": 90})
        ch = (await r.json())["charging"]
        assert r.status == 200 and ch["enabled"] and ch["dry_run"] and ch["target_percent"] == 90
        assert (await client.post("/api/charging", json={"enabled": "ja"})).status == 400
        info = await (await client.get("/api/solmate")).json()
        assert info["info"]["serial"] == "SIM-0001"
    # nach Neustart (neuer Controller, gleiche Datenbank) bleiben die Einstellungen erhalten
    cfg2 = Config.from_dict({"charging": {"enabled": False}})
    ctl2 = Controller(cfg2, SimulatedSolMate(seed=1), st)
    assert cfg2.charging.enabled and cfg2.charging.target_percent == 90
