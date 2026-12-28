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


def part(kind, number, state):
    return ["/spa-command/component-state", {**CMD, "componentType": kind, "deviceNumber": number, "state": state}]


def temp(fahrenheit):
    return ["/spa-commands/temperature/value", {**CMD, "value": fahrenheit}]


def test_medium_widget_buttons():
    r = run(widget="medium")
    assert [a[1] for a in r["actions"]] == ["kaelter", "waermer", "lights:0:an", "jets:0:an", "jets:1:aus"]


def test_small_widget_buttons():
    assert [a[1] for a in run(widget="small")["actions"]] == ["kaelter", "waermer", "lights:0:an"]


def test_old_ios_uses_links():
    r = run(widget="medium", old=True)
    assert r["actions"] == [] and sum("aktion=" in u for u in r["urls"]) == 6
    assert run(widget="small", old=True)["widget"]


@pytest.mark.parametrize("action, expected", [
    ("lights:0:an", part("light", 0, "HIGH")), ("jets:1:aus", part("jet", 1, "OFF")),
    ("waermer", temp(102.2)), ("kaelter", temp(98.6)),
])
def test_button_switches_without_app(action, expected):
    r = run(widget="medium", action=action)
    assert commands(r) == [expected] and r["widget"] and r["alerts"] == []


def test_repeated_taps_add_up_while_cloud_lags():
    first = run(widget="medium", action="waermer")
    assert "39°" in first["texts"]  # die Cloud meldet noch 38
    second = run(widget="medium", action="waermer", cache=first["cache"])
    assert commands(second) == [temp(104)] and "40°" in second["texts"]
    third = run(widget="medium", action="waermer", cache=second["cache"])
    assert commands(third) == [] and "Maximum 40°" in third["texts"]


def test_sent_value_expires():
    cache = run(widget="medium", action="lights:0:an")["cache"]
    assert "lights:0:aus" in [a[1] for a in run(widget="medium", cache=cache)["actions"]]
    cache["pending"]["lights:0"]["time"] -= 120_000
    assert "lights:0:an" in [a[1] for a in run(widget="medium", cache=cache)["actions"]]


def test_failed_command_is_shown_and_not_pretended():
    r = run(widget="medium", action="waermer", failCommands=True)
    assert "Nicht gesendet" in r["texts"] and "38°" in r["texts"]
    assert "Nicht gesendet" in run(widget="medium", cache=r["cache"])["texts"]  # auch nach dem Neuladen


def test_no_command_while_offline():
    r = run(widget="medium", action="lights:0:an", dashboard=dashboard(isOnline=False))
    assert commands(r) == [] and "Offline, nicht gesendet" in r["texts"]


@pytest.mark.parametrize("action", ["quatsch", "jets:9:an", "lights:0:HIGH"])
def test_unknown_action_sends_nothing(action):
    assert commands(run(widget="medium", action=action)) == []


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


def test_link_switches_in_app():
    assert commands(run(query={"aktion": "lights:0:an"})) == [part("light", 0, "HIGH")]


def test_menu_shows_sent_state():
    r = run(answers=[{"tap": "Düse 2 ausschalten"}, {"tap": "Düse 2 einschalten"}])
    assert commands(r) == [part("jet", 1, "OFF"), part("jet", 1, "HIGH")]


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
    assert r["keychain"] == {} and r["cache"] is None
