import pytest
from datetime import date, datetime, timedelta, timezone

from aiohttp.test_utils import TestClient, TestServer

from solmate_os.config import Config, HomeConfig, HomeDevice
from solmate_os.controller import Controller
from solmate_os.forecast import ForecastConfig, Plane, build_forecast
from solmate_os.home import HomeService, parse_device
from solmate_os.simulator import SimulatedSolMate
from solmate_os.storage import Storage
from solmate_os.tariff import PricePeriod, Tariff, integrate, period_costs, year_projection
from solmate_os.waste import DEFAULT_TYPES, WasteCalendar, WasteRule, classify, parse_ics, summarize
from solmate_os.web import create_app

ICS = """BEGIN:VCALENDAR\r
VERSION:2.0\r
BEGIN:VEVENT\r
DTSTART;VALUE=DATE:20261124\r
SUMMARY:Gelber Sack\r
END:VEVENT\r
BEGIN:VEVENT\r
DTSTART:20261126T050000Z\r
SUMMARY:Abfuhr Papier\r
 tonne\r
END:VEVENT\r
BEGIN:VEVENT\r
DTSTART;VALUE=DATE:20261123\r
RRULE:FREQ=WEEKLY;INTERVAL=2;COUNT=4\r
EXDATE;VALUE=DATE:20261207\r
SUMMARY:Restmüll\r
END:VEVENT\r
BEGIN:VEVENT\r
DTSTART;VALUE=DATE:20261125\r
SUMMARY:Schadstoffmobil\r
END:VEVENT\r
END:VCALENDAR\r
"""


def test_parse_ics_and_classify():
    events = parse_ics(ICS, date(2027, 6, 1))
    by = {}
    for d, title in events:
        key = classify(title, DEFAULT_TYPES)
        if key:
            by.setdefault(key, []).append(d)
    assert by["gelb"] == [date(2026, 11, 24)]
    assert by["papier"] == [date(2026, 11, 26)]  # Zeilenumbruch (Folding) korrekt zusammengefügt
    assert by["rest"] == [date(2026, 11, 23), date(2026, 12, 21), date(2027, 1, 4)]  # EXDATE entfernt
    assert classify("Schadstoffmobil", DEFAULT_TYPES) is None


def test_waste_rules_and_summary():
    rule = WasteRule("gelb", date(2026, 11, 27), 2, {date(2026, 12, 25): date(2026, 12, 27), date(2027, 1, 8): None})
    ds = rule.dates(date(2026, 12, 1), date(2027, 1, 31))
    assert ds == [date(2026, 12, 11), date(2026, 12, 27), date(2027, 1, 22)]
    s = summarize({"gelb": ds, "rest": [date(2026, 12, 10)]}, DEFAULT_TYPES, date(2026, 12, 10))
    bins = {b["key"]: b for b in s["bins"]}
    assert bins["gelb"]["label"] == "Morgen" and bins["rest"]["label"] == "Heute"
    assert bins["papier"]["next"] is None
    assert s["reminder"] == "Heute Abend rausstellen: Gelber Sack"


async def test_waste_calendar_from_file(tmp_path):
    f = tmp_path / "abfall.ics"
    f.write_text(ICS, encoding="utf-8")
    cal = WasteCalendar(ics_files=[f])
    await cal.refresh(None, date(2026, 11, 22))
    s = cal.summary(date(2026, 11, 22))
    assert s["configured"] and not s["error"]
    assert {b["key"]: b["in_days"] for b in s["bins"]} == {"gelb": 2, "papier": 4, "rest": 1}


def test_parse_powerstream_and_stream():
    ps = parse_device(HomeDevice("HW51", kind="auto"), {
        "20_1.pv1InputWatts": 2105, "20_1.pv2InputWatts": 1890, "20_1.invOutputWatts": 3800, "20_1.batSoc": 0,
    })
    assert ps["kind"] == "powerstream"
    assert (ps["pv_w"], ps["pv1_w"], ps["out_w"], ps["soc_percent"]) == (399.5, 210.5, 380.0, None)
    st = parse_device(HomeDevice("BK31"), {"20_1.cmsBattSoc": 64, "gridConnectionPower": -250, "powGetPvSum": 0})
    assert (st["kind"], st["soc_percent"], st["out_w"]) == ("stream", 64, 250)


def test_forecast_build():
    cfg = ForecastConfig(48.8, 9.2, [Plane(0.8, 30, 0), Plane(0.4, 30, 90)], system_factor=1.0, max_ac_w=800)
    times = ["2026-11-22T11:00", "2026-11-22T12:00", "2026-11-23T12:00"]
    r1 = {"hourly": {"time": times, "global_tilted_irradiance": [500, 1000, 250], "temperature_2m": [15, 15, 15]},
          "current": {"temperature_2m": 6.1, "weather_code": 2},
          "daily": {"time": ["2026-11-22", "2026-11-23"], "weather_code": [2, 3], "temperature_2m_max": [8, 7],
                    "temperature_2m_min": [1, 2], "sunshine_duration": [7200, 0]}}
    r2 = {"hourly": {"time": times, "global_tilted_irradiance": [500, 1000, 250], "temperature_2m": [15, 15, 15]}}
    fc = build_forecast(cfg, [r1, r2], datetime(2026, 11, 22, 11, 0))
    # 12-Uhr-Wert: 1,2 kWp · 1000 W/m² → über 800 W → begrenzt; als 11:30 dargestellt
    assert fc["points"][1] == {"ts": "2026-11-22T11:30", "w": 800}
    assert fc["today_kwh"] > fc["tomorrow_kwh"] > 0
    assert fc["weather"]["text"] == "Teils bewölkt" and fc["days"][0]["sun_h"] == 2.0
    assert fc["rest_today_kwh"] == 0.8  # nur der Wert ab 11:30


def test_tariff_math():
    t = Tariff(price_ct_kwh=40, base_eur_month=15.2083, deposit_eur_month=100,
               contract_start=date(2026, 1, 1), meter_start_kwh=10000)
    c = period_costs(t, {"import_wh": 2000, "import_ct": 80, "own_wh": 3000, "own_ct": 120,
                         "export_wh": 500, "export_ct": 20}, days=1)
    assert c["energy_eur"] == 0.8 and c["saved_eur"] == 1.0 and c["base_eur"] == 0.5
    p = year_projection(t, [{"day": "2026-07-02", "kwh": 11000}], date(2026, 7, 10))
    assert p["per_day_kwh"] == round(1000 / 182, 2)
    # ~2005 kWh · 0,40 € + 182,50 € Grundpreis ≈ 984,70 € < 1200 € Abschläge → Guthaben
    assert p["balance_eur"] == 215.3 and p["fair_deposit_eur"] == 82.06
    assert year_projection(t, [], date(2026, 7, 10)) is None


async def test_home_api_simulator(tmp_path):
    cfg = Config()
    cfg.home = HomeConfig.from_dict({
        "waste": {"rules": [{"type": "rest", "start": date.today().isoformat(), "every_weeks": 2}]},
        "tariff": {"price_ct_kwh": 35, "base_eur_month": 12, "deposit_eur_month": 80,
                   "contract_start": (date.today() - timedelta(days=60)).isoformat(), "meter_start_kwh": 5000},
    })
    sim = SimulatedSolMate(seed=1, start_time=datetime(2026, 6, 1, 12, tzinfo=timezone.utc).astimezone())
    storage = Storage(tmp_path / "db")
    ctl = Controller(cfg, sim, storage)
    await ctl.tick()
    home = HomeService(cfg, storage, ctl)
    await home.waste.refresh(None, date.today())
    await home.forecast.refresh(None, home.power_clock())
    await home.poll_devices()
    async with TestClient(TestServer(create_app(ctl, home))) as client:
        body = await (await client.get("/api/home")).json()
        assert body["waste"]["bins"][2]["label"] == "Heute"
        names = [b["name"] for b in body["batteries"]]
        assert names == ["SolMate 3", "Stream AC Pro"]  # PowerStream ohne Akku nur in der Solar-Kachel
        assert body["solar"]["powerstreams"][0]["pv_w"] > 0
        assert body["solar"]["forecast"]["tomorrow_kwh"] > 0
        assert body["tariff"]["configured"] and body["tariff"]["projection"] is None
        r = await client.post("/api/home/meter", json={"kwh": 5300})
        body = await r.json()
        assert body["tariff"]["projection"]["year_kwh"] == round(300 / 60 * 365)
        assert (await client.post("/api/home/meter", json={"kwh": "x"})).status == 400
        r = await client.post("/api/home/meter", json={"day": date.today().isoformat(), "delete": True})
        assert (await r.json())["tariff"]["readings"] == []
        page = await (await client.get("/haus")).text()
        assert "Müllabfuhr" in page and "EcoFlow ›" in page
        eco = await (await client.get("/ecoflow")).text()
        assert "Smart Plugs" in eco and "PowerStream" in eco
        devs = {d["name"]: d for d in body["ecoflow_devices"]}
        assert devs["PowerStream"]["kind"] == "powerstream" and devs["Stream AC Pro"]["soc_percent"] is not None


STUTTGART_ICS = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Sabre//Sabre VObject 4.5.8//EN
X-WR-CALNAME:Abfallwirtschaft Stuttgart
BEGIN:VTIMEZONE
TZID:Europe/Berlin
BEGIN:DAYLIGHT
DTSTART:19700329T020000
RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU
END:DAYLIGHT
END:VTIMEZONE
BEGIN:VEVENT
SUMMARY:Restmüll 02-wöchentl.
DTSTART;TZID=Europe/Berlin:20261124T063000
DESCRIPTION:02-wöchentl.
BEGIN:VALARM
TRIGGER:-PT11H30M
DESCRIPTION:Restmüll
END:VALARM
END:VEVENT
BEGIN:VEVENT
SUMMARY:Altpapier 03-wöchentl.
DTSTART;TZID=Europe/Berlin:20261126T063000
END:VEVENT
BEGIN:VEVENT
SUMMARY:Gelber Sack 03-wöchentl.
DTSTART;TZID=Europe/Berlin:20261203T063000
END:VEVENT
BEGIN:VEVENT
SUMMARY:Biomüll 01-wöchentl.
DTSTART;TZID=Europe/Berlin:20261125T063000
END:VEVENT
END:VCALENDAR
"""


def test_stuttgart_format():
    """Format der Abfallwirtschaft Stuttgart (service.stuttgart.de/lhs-services/aws/api/ical)."""
    by = {}
    for d, title in parse_ics(STUTTGART_ICS, date(2027, 6, 1)):
        by.setdefault(classify(title, DEFAULT_TYPES), []).append(d)
    assert by == {"rest": [date(2026, 11, 24)], "papier": [date(2026, 11, 26)],
                  "gelb": [date(2026, 12, 3)], None: [date(2026, 11, 25)]}  # Bio nur, wenn eingerichtet


def enbw_tariff():
    """Zeitvariabler EnBW-Tarif: 00–06 und 10–16 Uhr günstig, 06–10 und 16–24 Uhr teuer, monatliche Abrechnung."""
    return HomeConfig.from_dict({"tariff": {
        "base_eur_month": 13.47, "billing": "monthly",
        "prices": [
            {"from": "00:00", "to": "06:00", "ct_kwh": 32.81},
            {"from": "06:00", "to": "10:00", "ct_kwh": 38.79},
            {"from": "10:00", "to": "16:00", "ct_kwh": 32.81},
            {"from": "16:00", "to": "24:00", "ct_kwh": 38.79},
        ],
    }}).tariff


def test_time_of_use_tariff():
    t = enbw_tariff()
    assert t.configured and t.time_of_use and t.billing == "monthly"
    assert t.price_at(datetime(2026, 11, 29, 5, 59)) == 32.81
    assert t.price_at(datetime(2026, 11, 29, 6, 0)) == 38.79
    assert t.price_at(datetime(2026, 11, 29, 13, 0)) == 32.81
    assert t.price_at(datetime(2026, 11, 29, 23, 59, 30)) == 38.79
    assert round(t.average_ct(), 2) == 35.8  # je 12 h günstig/teuer
    sch = t.schedule(datetime(2026, 11, 29, 13, 20))
    assert (sch["now_ct"], sch["now_level"], sch["until"], sch["next_ct"]) == (32.81, "low", "16:00", 38.79)
    assert [g["to"] for g in sch["segments"]] == ["06:00", "10:00", "16:00", "24:00"]
    assert t.schedule(datetime(2026, 11, 29, 22, 0))["until"] == "00:00"


def test_integrate_with_time_of_use():
    t = enbw_tariff()
    # 1 kW von 15:00 bis 17:00 (lokal, ohne Zone): je 1 kWh günstig und teuer
    rows = [((datetime(2026, 11, 29, 15) + timedelta(minutes=m)).isoformat(), 1000.0) for m in range(0, 121)]
    e = integrate(rows, t.price_at)
    assert round(e["pos_wh"]) == 2000 and round(e["pos_ct"], 2) == round(32.81 + 38.79, 2)
    c = period_costs(t, {"import_wh": e["pos_wh"], "import_ct": e["pos_ct"], "own_wh": 0}, days=1)
    assert c["energy_eur"] == 0.72 and c["base_eur"] == 0.44  # 13,47 € · 12 / 365


async def test_home_shelly_load_costs(tmp_path):
    cfg = Config()
    cfg.home = HomeConfig.from_dict({"tariff": {"prices": [{"from": "00:00", "to": "24:00", "ct_kwh": 30}]}})
    storage = Storage(tmp_path / "db")
    sim = SimulatedSolMate(seed=1)
    ctl = Controller(cfg, sim, storage)
    home = HomeService(cfg, storage, ctl)
    now = home.power_clock()
    start = now.replace(hour=0, minute=5, second=0, microsecond=0)
    for m in range(61):  # 1 h lang 2 kW am Kühlschrank-Plug
        storage.add_shelly_sample(start + timedelta(minutes=m), "Kühlschrank", 2000.0)
    cons = {c["name"]: c for c in home.summary()["consumers"]}
    assert cons["Kühlschrank"]["today_kwh"] == 2.0 and cons["Kühlschrank"]["today_eur"] == 0.6


def test_parse_ecoflow_smart_plug():
    # Echter EcoFlow Smart Plug (Nov. 2026): 2_1.watts = 120, App zeigt 12 W → Einheit 0,1 W
    raw = {"2_1.watts": 120, "2_1.current": 355, "2_1.volt": 232, "2_1.switchSta": True, "2_1.consWatt": -170}
    st = parse_device(HomeDevice("HW52", "Büro Jan"), raw)
    assert st == {"kind": "smartplug", "power_w": 12.0, "switch_on": True}
    assert parse_device(HomeDevice("HW52", kind="smartplug", watts_scale=1.0), raw)["power_w"] == 120.0


async def test_home_ecoflow_plugs_are_consumers(tmp_path):
    class FakeEcoFlow:
        async def quota_all(self, sn):
            return {"HW52A": {"2_1.watts": 270, "2_1.switchSta": True},
                    "BK51": {"cmsBattSoc": 53.0, "gridConnectionPower": 28.9, "powGetPvSum": 0.0},
                    "HW51": {"20_1.pv1InputWatts": 720, "20_1.pv2InputWatts": 720, "20_1.invOutputWatts": 1440,
                             "20_1.batSoc": 0}}[sn]

    cfg = Config()
    cfg.mode = "cloud"
    cfg.home = HomeConfig.from_dict({"devices": [
        {"name": "STREAM AC", "sn": "BK51"}, {"name": "PowerStream", "sn": "HW51"}, {"name": "Kühlschrank", "sn": "HW52A"},
    ]})
    storage = Storage(tmp_path / "db")
    home = HomeService(cfg, storage, None, ecoflow=FakeEcoFlow(), clock=lambda: datetime.now().astimezone())
    await home.poll_devices()
    s = home.summary()
    assert [b["name"] for b in s["batteries"]] == ["STREAM AC"]  # PowerStream ohne Akku, Plug kein Akku
    assert s["batteries"][0]["soc_percent"] == 53.0
    assert s["solar"]["powerstreams"][0]["pv_w"] == 144.0 and s["solar"]["powerstreams"][0]["out_w"] == 144.0
    assert s["consumers"] == [{"name": "Kühlschrank", "power_w": 27.0, "online": True, "switchable": False,
                               "switch_on": True, "source": "ecoflow", "error": None, "today_kwh": 0.0,
                               "today_eur": 0.0}]


def test_sum_series_combines_devices():
    from solmate_os.home import sum_series
    t0 = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
    ps = [((t0 + timedelta(minutes=m)).isoformat(), 140.0) for m in range(0, 10)]          # 1-min-Takt
    sol = [((t0 + timedelta(seconds=30 * i)).isoformat(), 80.0 + i % 2 * 10) for i in range(20)]  # 30-s-Takt
    out = sum_series([ps, sol])
    assert [o["w"] for o in out] == [225.0, 225.0] and out[0]["ts"].startswith("2026-11-29T12:02:30")


async def test_solar_source_avoids_double_counting(tmp_path):
    """Ein Modulsatz (2 × 400 W) an PowerStream und SolMate: standardmäßig zählt nur der PowerStream."""
    class FakeEcoFlow:
        async def quota_all(self, sn):
            return {"20_1.pv1InputWatts": 720, "20_1.pv2InputWatts": 720, "20_1.invOutputWatts": 1440, "20_1.batSoc": 0}

    for source, expected in (("auto", ["PowerStream"]), ("solmate", ["SolMate 3"]), ("sum", ["PowerStream", "SolMate 3"])):
        cfg = Config()
        cfg.home = HomeConfig.from_dict({"solar_source": source, "devices": [{"name": "PowerStream", "sn": "HW51"}]})
        storage = Storage(tmp_path / f"{source}.db")
        sim = SimulatedSolMate(seed=1)
        ctl = Controller(cfg, sim, storage)
        await ctl.tick()
        home = HomeService(cfg, storage, ctl, ecoflow=FakeEcoFlow())
        home.sim_devices = None
        home.devices = cfg.home.devices
        await home.poll_devices()
        assert [p["name"] for p in home.summary()["solar"]["powerstreams"]] == expected, source


def test_connection_stats():
    from solmate_os.home import connection_stats
    d = datetime(2026, 11, 30, tzinfo=timezone.utc)
    ev = lambda h, m, msg: {"ts": (d + timedelta(hours=h, minutes=m)).isoformat(), "message": msg}
    events = [
        ev(0, 5, "SolMate ist online."),
        ev(9, 0, "Fehler bei der Kommunikation: Connect call failed"),
        ev(9, 12, "SolMate ist online."),
        ev(14, 0, "Einstellungen gesetzt"),
        ev(19, 50, "Fehler bei der Kommunikation: timeout"),
    ]
    s = connection_stats(events, d, d + timedelta(hours=20))
    assert s == {"drops": 2, "offline_min": 12 + 10, "offline_now": True}


async def test_daily_wifi_report(tmp_path):
    class LocalSolMate(SimulatedSolMate):
        local = True

        async def request(self, route, data=None):
            assert route == "list_wifis"
            return {"wifis": [{"ssid": "Vodafone-5FDC", "quality": "36/70"}, {"ssid": "ORBI", "quality": "28/70"}]}

    cfg = Config()
    cfg.mode = "local"
    storage = Storage(tmp_path / "db")
    ctl = Controller(cfg, LocalSolMate(seed=1), storage)
    await ctl.tick()
    home = HomeService(cfg, storage, ctl)
    now = datetime.now().astimezone().replace(hour=20, minute=0)
    home.wall_clock = lambda: now
    rep = await home.daily_report_if_due()
    assert rep["drops"] == 0 and rep["signal"][1] == {"ssid": "ORBI", "quality": "28/70"}
    assert rep["message"] == "WLAN-Check 20:00: SolMate 0 Abbrüche, 0 min offline, Signal Vodafone-5FDC 36/70, ORBI 28/70"
    assert await home.daily_report_if_due() is None              # nur einmal pro Tag
    assert home.summary()["wifi_report"]["message"] == rep["message"]
    home.wall_clock = lambda: now.replace(hour=19)
    assert await home.daily_report_if_due() is None              # vor 20 Uhr nichts


async def test_plug_switch_api_respects_switchable(tmp_path):
    class FakeEcoFlow:
        sent = []

        async def quota_all(self, sn):
            return {"2_1.watts": 6000, "2_1.switchSta": True}

        async def set_plug(self, sn, on):
            FakeEcoFlow.sent.append((sn, on))

    cfg = Config()
    cfg.mode = "cloud"
    cfg.home = HomeConfig.from_dict({"devices": [
        {"name": "Kaffeemaschine", "sn": "HW52K", "kind": "smartplug", "switchable": True},
        {"name": "Kühlschrank", "sn": "HW52F", "kind": "smartplug"},
    ]})
    storage = Storage(tmp_path / "db")
    sim = SimulatedSolMate(seed=1)
    ctl = Controller(cfg, sim, storage)
    home = HomeService(cfg, storage, ctl, ecoflow=FakeEcoFlow())
    await home.poll_devices()
    async with TestClient(TestServer(create_app(ctl, home))) as client:
        r = await client.post("/api/home/plug", json={"name": "Kaffeemaschine", "on": False})
        assert r.status == 200 and FakeEcoFlow.sent == [("HW52K", False)]
        cons = {c["name"]: c for c in (await r.json())["consumers"]}
        assert cons["Kaffeemaschine"]["switch_on"] is False and cons["Kaffeemaschine"]["switchable"]
        assert (await client.post("/api/home/plug", json={"name": "Kühlschrank", "on": False})).status == 403
        assert (await client.post("/api/home/plug", json={"name": "Gibtsnicht", "on": True})).status == 404
        assert FakeEcoFlow.sent == [("HW52K", False)]
    assert any("Kaffeemaschine" in e["message"] and "ausgeschaltet" in e["message"] for e in storage.events())


def test_grid_charging_costs_cheap_price():
    """Nur Solarstrom ist kostenlos: geladener Netzstrom kostet den Preis zur Ladezeit."""
    t = enbw_tariff()
    # 2 kWh abgegeben (teuer, 38,79 ct), davon 1 kWh vorher günstig geladen (32,81 ct)
    c = period_costs(t, {"own_wh": 1000, "own_ct": 2 * 38.79, "charge_wh": 1000, "charge_ct": 32.81}, days=1)
    assert c["own_kwh"] == 1.0 and c["charge_kwh"] == 1.0 and c["charge_eur"] == 0.33
    assert c["saved_eur"] == round((2 * 38.79 - 32.81) / 100, 2)  # 0,45 €


async def test_home_energy_separates_grid_charging(tmp_path):
    from solmate_os.models import LiveValues

    cfg = Config()
    cfg.home = HomeConfig.from_dict({"tariff": {"prices": [
        {"from": "00:00", "to": "06:00", "ct_kwh": 30}, {"from": "06:00", "to": "24:00", "ct_kwh": 40}]}})
    storage = Storage(tmp_path / "db")
    ctl = Controller(cfg, SimulatedSolMate(seed=1), storage)
    home = HomeService(cfg, storage, ctl)
    day = home.power_clock().replace(hour=0, minute=0, second=0, microsecond=0)

    def sample(at, pv, inject):
        storage.add_sample(LiveValues(at, pv, inject, pv - inject, 50.0, 25.0))

    for m in range(61):  # 01:00–02:00 Günstig-Laden: 1 kW aus dem Netz (Einspeisung −1000 W)
        sample(day + timedelta(hours=1, minutes=m), 0.0, -1000.0)
    for m in range(61):  # 07:00–08:00: 2 kW ins Haus, 1 kW davon Solar
        sample(day + timedelta(hours=7, minutes=m), 1000.0, 2000.0)
    e = home._energy()["today"]
    assert round(e["charge_wh"]) == 1000 and round(e["charge_ct"], 1) == 30.0
    assert round(e["own_wh"]) == 1000  # nur der Solaranteil
    c = home.summary()["tariff"]["today"]
    assert c["own_kwh"] == 1.0 and c["charge_kwh"] == 1.0 and c["saved_eur"] == 0.5  # 80 ct − 30 ct


async def test_production_overview(tmp_path):
    from solmate_os.models import LiveValues

    cfg = Config()
    cfg.home = HomeConfig.from_dict({"tariff": {"prices": [
        {"from": "00:00", "to": "06:00", "ct_kwh": 30}, {"from": "06:00", "to": "24:00", "ct_kwh": 40}]}})
    storage = Storage(tmp_path / "db")
    ctl = Controller(cfg, SimulatedSolMate(seed=1), storage)
    home = HomeService(cfg, storage, ctl)
    today = home.power_clock().replace(hour=0, minute=0, second=0, microsecond=0)

    def hour(day, h, pv, inject):
        for m in range(61):
            at = day + timedelta(hours=h, minutes=m)
            storage.add_sample(LiveValues(at, pv, inject, pv - inject, 50.0, 25.0))

    yesterday = (today - timedelta(days=1)).replace(hour=0)
    hour(yesterday, 12, 500.0, 500.0)    # gestern 0,5 kWh Solar, direkt ins Haus
    hour(today, 1, 0.0, -1000.0)        # heute nachts 1 kWh günstig geladen
    hour(today, 8, 1000.0, 2000.0)      # heute 1 kWh Solar + 1 kWh aus dem Akku ins Haus
    day = home.production("day")
    assert len(day["buckets"]) == 14 and day["buckets"][-1]["start"] == today.date().isoformat()
    t, y = day["buckets"][-1], day["buckets"][-2]
    assert (t["solar_kwh"], t["house_kwh"], t["charge_kwh"], t["saved_eur"]) == (1.0, 2.0, 1.0, 0.5)
    assert (y["solar_kwh"], y["saved_eur"]) == (0.5, 0.2)
    assert day["total"]["solar_kwh"] == 1.5
    month = home.production("month")
    assert len(month["buckets"]) == 12 and month["total"]["solar_kwh"] == 1.5
    assert len(home.production("week")["buckets"]) == 8
    with pytest.raises(ValueError):
        home.production("year")


async def test_overview_total_battery_and_load(tmp_path):
    from solmate_os.models import LiveValues

    cfg = Config()
    cfg.home = HomeConfig.from_dict({"devices": [{"sn": "BK51", "name": "STREAM AC", "kind": "stream"}],
                                     "shelly": [{"name": "TV", "host": "10.0.0.5", "role": "load"}]})
    storage = Storage(tmp_path / "db")
    ctl = Controller(cfg, SimulatedSolMate(seed=1), storage)
    home = HomeService(cfg, storage, ctl)
    ctl.last_live = LiveValues(datetime.now(timezone.utc), 0.0, 227.0, -227.0, 50.0, 25.0)
    ctl.online = True
    home.device_state["BK51"] = {"kind": "stream", "soc_percent": 80.0, "out_w": 0.0, "battery_w": -50.0}
    home.shelly_state = {"TV": {"online": True, "power_w": 230.0}}
    ov = home.overview()
    b = ov["battery"]
    # 1,6 kWh × 50 % + 1,92 kWh × 80 % = 0,8 + 1,536 = 2,336 kWh von 3,52 kWh → 66 %
    assert b["capacity_kwh"] == 3.52 and b["stored_kwh"] == 2.34 and b["percent"] == 66
    assert b["power_w"] == -277 and [p["name"] for p in b["parts"]] == ["SolMate 3", "STREAM AC"]
    assert ov["load"] == {"w": 230, "source": "plugs", "plugs": 1, "own_w": 227}
    home.device_state["BK51"]["soc_percent"] = None  # Gerät ohne Wert zählt nicht mit
    assert home.overview()["battery"]["percent"] == 50
