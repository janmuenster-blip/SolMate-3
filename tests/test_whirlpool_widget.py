"""Whirlpool-Widget für Scriptable (tools/ios/Whirlpool.js) gegen eine nachgebaute ControlMySpa-Cloud."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node fehlt")

HERE = Path(__file__).parent
SCRIPT = HERE.parent / "tools" / "ios" / "Whirlpool.js"
LOGIN = {"whirlpool.email": "a@example.com", "whirlpool.password": "richtig"}
READY = {**LOGIN, "whirlpool.token": "neu"}
CMD = {"spaId": "b", "via": "MOBILE"}


def dashboard(**changes):
    return {
        "hasCurrentState": True, "isOnline": True, "isCelsius": True, "currentTemp": "97.7", "desiredTemp": "100.4",
        "tempRange": "HIGH", "heaterMode": "READY",
        "components": [
            {"componentType": "PUMP", "port": "0", "value": "OFF"},
            {"componentType": "PUMP", "port": "1", "value": "HIGH"},
            {"componentType": "LIGHT", "port": "0", "value": "OFF"},
        ],
        **changes,
    }


def run(**scenario):
    scenario.setdefault("dashboard", dashboard())
    scenario.setdefault("keychain", READY)
    p = subprocess.run(["node", str(HERE / "whirlpool_harness.js"), str(SCRIPT)], input=json.dumps(scenario),
                       capture_output=True, text=True, timeout=30)
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout)


def commands(result):
    return [c[1:] for c in result["calls"] if c[0] == "POST" and c[1] != "/auth/login"]


@pytest.mark.parametrize("family", ["small", "medium", "accessoryRectangular", "accessoryCircular", "accessoryInline"])
def test_widget_shows_temperature(family):
    r = run(widget=family)
    assert r["widget"] and "36,5" in " ".join(r["texts"])


def test_medium_widget_has_buttons():
    urls = run(widget="medium")["urls"]
    assert [u.split("aktion=")[1] for u in urls if "aktion" in u] == ["temperatur", "licht", "duesen"]


def test_expired_token_logs_in_again_once():
    r = run(widget="small", keychain={**LOGIN, "whirlpool.token": "alt"})
    assert [c[1] for c in r["calls"]] == ["/spas/owned", "/auth/login", "/spas/owned", "/spas/b/dashboard"]
    assert r["keychain"]["whirlpool.token"] == "neu"


def test_rejected_login_is_not_repeated():
    bad = {**LOGIN, "whirlpool.password": "falsch"}
    first = run(widget="small", keychain=bad)
    assert "Anmeldung prüfen" in first["texts"]
    assert run(widget="small", keychain=first["keychain"])["calls"] == []


def test_no_network_keeps_last_reading():
    cache = {"id": "b", "time": 0, "celsius": True, "current": 35.5, "desired": 38, "range": "HIGH",
             "lights": [], "jets": [], "blowers": []}
    texts = run(widget="medium", noNetwork=True, cache=cache)["texts"]
    assert "35,5°C" in texts and any("Keine Verbindung" in t for t in texts)


def test_spa_offline():
    assert "Offline" in run(widget="small", dashboard=dashboard(hasCurrentState=False))["texts"]


def test_first_start_asks_for_login():
    r = run(keychain={}, answers=[{"tap": "Anmelden", "values": ["a@example.com", "richtig"]}])
    assert r["alerts"][-1]["title"] == "Whirlpool"
    assert r["keychain"]["whirlpool.password"] == "richtig"


def test_light_button_toggles_directly():
    r = run(query={"aktion": "licht"})
    assert commands(r) == [["/spa-command/component-state",
                            {**CMD, "componentType": "light", "deviceNumber": 0, "state": "HIGH"}]]


def test_running_jet_is_switched_off():
    r = run(query={"aktion": "duesen"}, answers=[{"tap": "Düsen 2 ausschalten"}])
    assert commands(r) == [["/spa-command/component-state",
                            {**CMD, "componentType": "jet", "deviceNumber": 1, "state": "OFF"}]]


def test_target_temperature_is_sent_in_fahrenheit():
    r = run(query={"aktion": "temperatur"}, answers=[{"tap": "Einstellen", "values": ["37,5"]}])
    assert commands(r) == [["/spa-commands/temperature/value", {**CMD, "value": 99.5}]]


@pytest.mark.parametrize("value", ["45", "5", "", "warm"])
def test_invalid_temperature_is_not_sent(value):
    r = run(query={"aktion": "temperatur"}, answers=[{"tap": "Einstellen", "values": [value]}])
    assert commands(r) == [] and r["alerts"][-1]["title"] == "Nicht eingestellt"


def test_heater_mode_and_logout():
    more = {"tap": "Weitere Einstellungen"}
    r = run(answers=[more, {"tap": "Heizmodus: Ruhe (heizt nur beim Filtern)"}, more, {"tap": "Abmelden"}])
    assert commands(r) == [["/spa-commands/temperature/heater-mode", {**CMD, "mode": "REST"}]]
    assert r["keychain"] == {} and not r["cached"]
