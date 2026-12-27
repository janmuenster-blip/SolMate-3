from datetime import datetime, timedelta, timezone

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer

from solmate_os.config import Config, HomeConfig
from solmate_os.controller import Controller
from solmate_os.home import HomeService
from solmate_os.shelly import ShellyClient, ShellyDevice, parse_gen1, parse_gen2
from solmate_os.simulator import SimulatedSolMate
from solmate_os.storage import Storage

PRO_3EM = {"em:0": {"id": 0, "a_act_power": 120.5, "b_act_power": -40.0, "c_act_power": 300.0,
                    "total_act_power": 380.5}, "emdata:0": {"total_act": 123456.0}}


def test_parse_variants():
    assert parse_gen2(PRO_3EM) == {"power_w": 380.5, "phases_w": [120.5, -40.0, 300.0]}
    assert parse_gen2({"switch:0": {"apower": 1850.2, "output": True}})["power_w"] == 1850.2  # Plus Plug S
    assert parse_gen2({"em1:0": {"act_power": 200}, "em1:1": {"act_power": 50}})["power_w"] == 250  # Pro EM
    assert parse_gen2({"pm1:0": {"apower": 12}})["power_w"] == 12  # Plus PM Mini
    gen1_3em = {"emeters": [{"power": 100}, {"power": 200}, {"power": -50}], "total_power": 250}
    assert parse_gen1(gen1_3em) == {"power_w": 250, "phases_w": [100, 200, -50]}
    assert parse_gen1({"meters": [{"power": 75.5}]})["power_w"] == 75.5  # Plug S Gen1


async def _server(gen2: bool):
    async def shelly(_):
        return web.json_response({"id": "shellypro3em-x", "gen": 2} if gen2 else {"type": "SHEM-3"})

    async def rpc(_):
        return web.json_response(PRO_3EM)

    async def status(_):
        return web.json_response({"emeters": [{"power": -400}]})

    app = web.Application()
    app.router.add_get("/shelly", shelly)
    app.router.add_get("/rpc/Shelly.GetStatus", rpc)
    app.router.add_get("/status", status)
    server = TestServer(app)
    await server.start_server()
    return server


async def test_client_gen2_and_gen1_inverted():
    s2, s1 = await _server(True), await _server(False)
    try:
        async with aiohttp.ClientSession() as session:
            c2 = ShellyClient(ShellyDevice("Zähler", f"{s2.host}:{s2.port}", "grid"))
            assert (await c2.read(session))["power_w"] == 380.5 and c2.gen == 2
            c1 = ShellyClient(ShellyDevice("Alt", f"http://{s1.host}:{s1.port}", "grid", invert=True))
            assert (await c1.read(session))["power_w"] == 400  # Klemmen vertauscht → umgedreht
            plug = ShellyClient(ShellyDevice("Plug", f"{s1.host}:{s1.port}", "load"))
            assert (await plug.read(session))["power_w"] == 400  # Verbraucher immer positiv
    finally:
        await s1.close()
        await s2.close()


async def test_home_with_shelly_grid(tmp_path):
    server = await _server(True)
    try:
        cfg = Config()
        cfg.home = HomeConfig.from_dict({"shelly": [{"name": "Hauptzähler", "host": f"{server.host}:{server.port}",
                                                     "role": "grid"}]})
        sim = SimulatedSolMate(seed=2, start_time=datetime(2026, 6, 1, 12, tzinfo=timezone.utc).astimezone())
        storage = Storage(tmp_path / "db")
        ctl = Controller(cfg, sim, storage)
        await ctl.tick()
        home = HomeService(cfg, storage, ctl)
        home._session = aiohttp.ClientSession()
        try:
            await home.poll_shelly()
            await home.poll_devices()
            house = home.summary()["house"]
            own = ctl.last_live.inject_w + sum((s.get("out_w") or 0) for s in home.device_state.values())
            assert house["source"] == "shelly" and house["grid_w"] == 380.5
            assert house["load_w"] == round(380.5 + own, 1)
            assert house["phases_w"] == [120.5, -40.0, 300.0]
            assert home.has_grid_meter and home.summary()["consumers"] == []
        finally:
            await home._session.close()
    finally:
        await server.close()


def test_shelly_energy(tmp_path):
    st = Storage(tmp_path / "db")
    t0 = datetime(2026, 11, 22, 10, tzinfo=timezone.utc)
    for i in range(61):  # 30 min Bezug 1000 W, dann 30 min Einspeisung 200 W
        st.add_shelly_sample(t0 + timedelta(minutes=i), "Z", 1000.0 if i <= 30 else -200.0)
    e = st.shelly_energy("Z", t0)
    assert round(e["import_wh"]) == 500 + 7 and round(e["export_wh"]) == 100 - 3


async def test_switch_shelly_gen2_and_gen1():
    calls = []

    async def shelly2(_):
        return web.json_response({"gen": 3})

    async def switch_set(req):
        calls.append(("gen2", dict(req.query)))
        return web.json_response({"was_on": True})

    async def shelly1(_):
        return web.json_response({"type": "SHPLG-S"})

    async def relay(req):
        calls.append(("gen1", dict(req.query)))
        return web.json_response({"ison": False})

    a2 = web.Application(); a2.router.add_get("/shelly", shelly2); a2.router.add_get("/rpc/Switch.Set", switch_set)
    a1 = web.Application(); a1.router.add_get("/shelly", shelly1); a1.router.add_get("/relay/0", relay)
    s2, s1 = TestServer(a2), TestServer(a1)
    await s2.start_server(); await s1.start_server()
    try:
        async with aiohttp.ClientSession() as session:
            c2 = ShellyClient(ShellyDevice("Kaffee", f"{s2.host}:{s2.port}"))
            c2.gen = 3
            await c2.set_switch(session, False)
            c1 = ShellyClient(ShellyDevice("Alt", f"{s1.host}:{s1.port}"))
            c1.gen = 1
            await c1.set_switch(session, True)
        assert calls == [("gen2", {"id": "0", "on": "false"}), ("gen1", {"turn": "on"})]
    finally:
        await s1.close(); await s2.close()


def test_switch_state_parsing():
    from solmate_os.shelly import switch_state
    assert switch_state({"switch:0": {"output": False, "apower": 0}}) is False
    assert switch_state({"relays": [{"ison": True}]}) is True
    assert switch_state(PRO_3EM) is None


async def test_shelly_cloud_fallback(tmp_path, monkeypatch):
    """Rechner unterwegs: Steckdosen lokal nicht erreichbar → Messwerte und Schalten über die Shelly Cloud."""
    calls = []

    async def device_list(req):
        form = await req.post()
        assert form["auth_key"] == "geheim"
        return web.json_response({"isok": True, "data": {"devices": {
            "aa01": {"name": "Wasserkocher / Toaster", "ip": "192.168.1.13"},
            "bb02": {"name": "Kühlschrank", "ip": "192.168.1.16"},
            "cc03": {"name": "Poollicht", "ip": "192.168.1.78"}}}})

    async def all_status(req):
        return web.json_response({"isok": True, "data": {"devices_status": {
            "aa01": {"switch:0": {"output": True, "apower": 1850.0}, "cloud": {"connected": True}},
            "bb02": {"switch:0": {"output": True, "apower": 56.8}},
            "cc03": {"switch:0": {"output": False, "apower": 0}}}}})

    async def control(req):
        form = await req.post()
        calls.append((form["id"], form["channel"], form["turn"]))
        return web.json_response({"isok": True, "data": {}})

    app = web.Application()
    app.router.add_post("/interface/device/list", device_list)
    app.router.add_post("/device/all_status", all_status)
    app.router.add_post("/device/relay/control", control)
    server = TestServer(app)
    await server.start_server()
    monkeypatch.setenv("SHELLY_CLOUD_SERVER", f"http://127.0.0.1:{server.port}")
    monkeypatch.setenv("SHELLY_CLOUD_KEY", "geheim")
    try:
        cfg = Config()
        cfg.home = HomeConfig.from_dict({"shelly": [
            # lokal nicht erreichbar (Port 1 lehnt sofort ab); Zuordnung über Name bzw. feste cloud_id
            {"name": "Wasserkocher/Toaster", "host": "127.0.0.1:1", "role": "load", "switchable": True},
            {"name": "Kühlschrank/Mikrowelle", "host": "127.0.0.1:1", "role": "load", "cloud_id": "bb02"},
        ]})
        storage = Storage(tmp_path / "db")
        home = HomeService(cfg, storage, Controller(cfg, SimulatedSolMate(seed=1), storage))
        assert home.shelly_cloud is not None
        home._session = aiohttp.ClientSession()
        try:
            await home.poll_shelly()
            st = home.shelly_state
            assert st["Wasserkocher/Toaster"]["via"] == "cloud" and st["Wasserkocher/Toaster"]["power_w"] == 1850.0
            assert st["Kühlschrank/Mikrowelle"]["online"] and st["Kühlschrank/Mikrowelle"]["power_w"] == 56.8
            assert "Poollicht" not in st  # nicht konfiguriert → wird übergangen
            await home.set_plug("Wasserkocher/Toaster", False)
            assert calls == [("aa01", "0", "off")]
            # Beim nächsten Durchlauf wird lokal 5 min nicht erneut versucht
            await home.poll_shelly()
            assert st["Wasserkocher/Toaster"]["online"]
        finally:
            await home._session.close()
    finally:
        await server.close()


async def test_solbrain_check(tmp_path):
    """Verbrauchserkennung des SolMate: Referenzzähler mit den Steckdosen der App abgleichen."""
    from solmate_os.models import LiveValues

    cfg = Config()
    cfg.home = HomeConfig.from_dict({"shelly": [
        {"name": "TV", "host": "192.168.1.15", "role": "load"},
        {"name": "Kühlschrank/Mikrowelle", "host": "192.168.1.16", "role": "load"},
        {"name": "Kaffee", "host": "192.168.1.17", "role": "load"},
    ]})
    storage = Storage(tmp_path / "db")
    sim = SimulatedSolMate(seed=1)

    async def list_refmeters():
        return [{"id": 19, "name": "Kühlschrank | Mikrowelle", "has_data": True, "ip_address": "192.168.1.16"},
                {"id": 21, "name": "TV", "has_data": True, "ip_address": "192.168.1.15"},
                {"id": 24, "name": "Thermomix", "has_data": False, "ip_address": "192.168.1.14"}]

    sim.list_refmeters = list_refmeters
    ctl = Controller(cfg, sim, storage)
    home = HomeService(cfg, storage, ctl)
    assert home.solbrain() is None  # noch nicht abgefragt
    await home.poll_refmeters()
    ctl.last_live = LiveValues(datetime.now(timezone.utc), 50.0, 70.0, -20.0, 40.0, raw={"solbrain_reliable": False})
    home.shelly_state = {"TV": {"online": True, "power_w": 8.0}, "Kühlschrank/Mikrowelle": {"online": True, "power_w": 56.0}}
    sb = home.solbrain()
    assert sb["reliable"] is False and sb["inject_w"] == 70 and sb["plugs_w"] is None  # Thermomix ohne Wert
    text = " ".join(sb["issues"])
    assert "keine Daten von „Thermomix“" in text and "„Thermomix“ (192.168.1.14) ist im SolMate, aber nicht in der App" in text
    assert "„Kaffee“ ist in der App, aber nicht als Referenzzähler" in text
    assert [m["app_name"] for m in sb["meters"]] == ["Kühlschrank/Mikrowelle", "TV", None]

    async def two_meters():
        return (await list_refmeters())[:2]

    sim.list_refmeters = two_meters
    await home.poll_refmeters()
    sb = home.solbrain()
    assert sb["plugs_w"] == 64 and sb["deviation_w"] == 6
    assert "summary" not in sb and home.summary()["solbrain"]["plugs_w"] == 64
