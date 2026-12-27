"""Tests der Home-App: Zentrale, Web-API und die einzelnen Anbindungen (mit nachgebauten Gegenstellen)."""

import asyncio
import json
import struct

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from solmate_os.config import Config
from solmate_os.controller import Controller
from solmate_os.smarthome import Secrets, build_hub
from solmate_os.smarthome.aqara import AqaraCloud, sign
from solmate_os.smarthome.comelit import ComelitIntercom, command_packet, json_packet
from solmate_os.smarthome.config import SmartHomeConfig
from solmate_os.smarthome.demo import DemoHome
from solmate_os.smarthome.dirigera import DirigeraHub, code_challenge, merge_related, parse_device
from solmate_os.smarthome.homeconnect import HomeConnect
from solmate_os.smarthome.homekit import parse_accessories, short
from solmate_os.smarthome.hub import HomeHub, PinRequired
from solmate_os.smarthome.model import Device, IntegrationError
from solmate_os.smarthome.sonos import Sonos, parse_didl, parse_topology
from solmate_os.simulator import SimulatedSolMate
from solmate_os.storage import Storage
from solmate_os.web import create_app


async def demo_hub(**kw) -> tuple[HomeHub, DemoHome]:
    demo = DemoHome()
    cfg = kw.pop("cfg", SmartHomeConfig())
    hub = HomeHub(cfg, [demo], **kw)
    await hub.refresh(demo)
    return hub, demo


# --- Zentrale --------------------------------------------------------------------------------------

async def test_groups_rooms_and_summary():
    hub, demo = await demo_hub()
    snap = hub.snapshot()
    assert "Wohnzimmer" in snap["rooms"] and snap["summary"]["lights_on"] == 3
    res = await hub.group("all_lights", {"on": False})
    assert res["errors"] == [] and res["count"] == len([d for d in hub.devices.values() if d.kind == "light"])
    assert hub.snapshot()["summary"]["lights_on"] == 0
    # Raum „Küche“ aus: Licht, Schalter und Steckdose, aber nicht der Geschirrspüler
    await hub.group("room:Küche", {"on": False})
    touched = {nid for nid, _ in demo.calls}
    assert {"ku-spots", "ku-schalter", "ku-kaffee"} <= touched and "ku-gsp" not in touched
    # Schlösser bleiben bei Gruppen außen vor
    with pytest.raises(IntegrationError):
        await hub.group("all", {"locked": False})
    assert hub.get("demo:fl-schloss").state["locked"] is True


async def test_unlock_and_door_need_pin():
    hub, demo = await demo_hub(unlock_pin="4711")
    with pytest.raises(PinRequired):
        await hub.set("demo:fl-schloss", {"locked": False})
    with pytest.raises(PinRequired):
        await hub.action("demo:fl-tuer", "open", "0000")
    await hub.set("demo:fl-schloss", {"locked": True})  # Verriegeln geht ohne PIN
    await hub.set("demo:fl-schloss", {"locked": False}, "4711")
    await hub.action("demo:fl-tuer", "open", "4711")
    assert ("fl-tuer", "open") in demo.calls


async def test_values_are_clamped_and_unsupported_rejected():
    hub, demo = await demo_hub()
    await hub.set("demo:wz-decke", {"brightness": 250, "color_temp": 9000})
    assert demo.calls[-1][1] == {"brightness": 100, "on": True, "color_temp": 4000}
    with pytest.raises(IntegrationError):
        await hub.set("demo:wz-temp", {"on": True})  # Sensor


async def test_local_scene_with_boost_and_overrides():
    boosts = []

    async def boost(minutes, watts):
        boosts.append((minutes, watts))

    cfg = SmartHomeConfig.from_dict({
        "devices": {"demo:wz-steh": {"name": "Leselampe", "room": "Lesezimmer", "favorite": True},
                    "demo:fl-taster": {"hidden": True}},
        "scenes": [{"name": "Waschtag", "icon": "🧺", "actions": [
            {"target": "all_lights", "on": False},
            {"device": "demo:wz-steh", "on": True, "brightness": 30},
            {"device": "demo:wz-sonos", "action": "favorite", "favorite": "fav3"},
            {"scene": "demo:kino"},
            {"boost": {"minutes": 20, "watts": 800}},
        ]}],
    })
    hub, demo = await demo_hub(cfg=cfg, boost=boost)
    lamp = hub.get("demo:wz-steh")
    assert lamp.name == "Leselampe" and lamp.room == "Lesezimmer" and lamp.favorite
    assert "demo:fl-taster" not in [d["id"] for d in hub.snapshot()["devices"]]
    res = await hub.run_scene("local:0")
    assert res["errors"] == [] and boosts == [(20.0, 800.0)]
    assert ("scene", "kino") in demo.calls and ("wz-sonos", "favorite") in demo.calls


def test_scene_without_actions_is_rejected():
    with pytest.raises(ValueError):
        SmartHomeConfig.from_dict({"scenes": [{"name": "Leer"}]})


async def test_web_api(tmp_path):
    cfg = Config()
    ctl = Controller(cfg, SimulatedSolMate(seed=1), Storage(tmp_path / "db"))
    hub, _ = await demo_hub(unlock_pin="1234")
    async with TestClient(TestServer(create_app(ctl, smarthome=hub))) as c:
        body = await (await c.get("/api/smarthome")).json()
        assert body["pin_required"] and len(body["devices"]) > 10
        r = await c.post("/api/smarthome/device", json={"id": "demo:wz-decke", "on": False})
        assert r.status == 200
        r = await c.post("/api/smarthome/device", json={"id": "demo:fl-schloss", "locked": False})
        assert r.status == 403
        r = await c.post("/api/smarthome/device", json={"id": "gibt-es-nicht", "on": True})
        assert r.status == 404
        r = await c.post("/api/smarthome/group", json={"target": "all_plugs", "on": False})
        assert (await r.json())["result"]["count"] >= 3
        r = await c.post("/api/smarthome/action", json={"id": "demo:wz-sonos", "action": "favorite", "favorite": "fav1"})
        assert r.status == 200
        r = await c.post("/api/smarthome/scene", json={"id": "demo:kino"})
        assert r.status == 200
        r = await c.post("/api/smarthome/group", data="kein json")
        assert r.status == 400
        assert "Zuhause" in await (await c.get("/smarthome")).text()


async def test_build_hub_collects_config_problems(tmp_path, monkeypatch):
    for var in ("COMELIT_TOKEN", "AQARA_APP_KEY", "HOMECONNECT_CLIENT_SECRET", "ECOVACS_PASSWORD", "HOME_UNLOCK_PIN"):
        monkeypatch.delenv(var, raising=False)  # auf dem Mac stehen echte Werte in der Umgebung
    cfg = SmartHomeConfig.from_dict({"demo": True, "ikea": {"host": "10.0.0.2"}, "comelit": {"host": "10.0.0.3"}})
    hub = build_hub(cfg, tmp_path / "tokens.json")
    assert hub is not None and list(hub.integrations) == ["demo"]
    assert any("IKEA" in p for p in hub.problems) and any("Comelit" in p for p in hub.problems)


def test_secrets_roundtrip(tmp_path):
    s = Secrets(tmp_path / "t.json")
    s.save("aqara", {"access_token": "a"})
    assert s.load("aqara") == {"access_token": "a"} and s.load("x") is None
    assert oct((tmp_path / "t.json").stat().st_mode)[-3:] == "600"


# --- IKEA DIRIGERA -------------------------------------------------------------------------------

IKEA_DEVICES = [
    {"id": "l1", "type": "light", "deviceType": "light", "isReachable": True, "room": {"name": "Küche"},
     "capabilities": {"canReceive": ["isOn", "lightLevel", "colorTemperature"]},
     "attributes": {"customName": "Spots", "isOn": True, "lightLevel": 60, "colorTemperature": 2700,
                    "colorTemperatureMin": 4000, "colorTemperatureMax": 2202, "model": "TRADFRI"}},
    {"id": "o1", "type": "outlet", "deviceType": "outlet", "isReachable": True, "room": {"name": "Büro"},
     "capabilities": {"canReceive": ["isOn"]}, "attributes": {"customName": "PC", "isOn": False, "currentActivePower": 3.5}},
    {"id": "b1", "type": "blinds", "deviceType": "blinds", "isReachable": True,
     "capabilities": {"canReceive": ["blindsTargetLevel"]}, "attributes": {"customName": "Rollo", "blindsCurrentLevel": 30}},
    {"id": "r1", "type": "controller", "deviceType": "shortcutController", "isReachable": True,
     "capabilities": {"canReceive": []}, "attributes": {"customName": "Taster", "batteryPercentage": 80}},
    {"id": "g", "type": "gateway", "deviceType": "gateway", "attributes": {}},
]


def test_dirigera_parsing():
    devs = [d for d in map(parse_device, IKEA_DEVICES) if d]
    assert [d.kind for d in devs] == ["light", "plug", "blind", "remote"]
    light = devs[0]
    assert light.state["color_temp_min"] == 2202 and light.state["color_temp_max"] == 4000 and light.room == "Küche"
    assert devs[2].state["position"] == 70  # IKEA 30 % geschlossen = 70 % offen
    assert len(code_challenge("x" * 128)) == 43


async def test_dirigera_roundtrip():
    patches = []
    app = web.Application()

    async def devices(req):
        assert req.headers["Authorization"] == "Bearer tok"
        return web.json_response(IKEA_DEVICES)

    async def patch(req):
        patches.append((req.match_info["id"], await req.json()))
        return web.Response(status=202)

    async def scenes(_):
        return web.json_response([{"id": "s1", "info": {"name": "Abend", "icon": "scenes_book"}}])

    async def trigger(req):
        patches.append(("scene", req.match_info["id"]))
        return web.Response(status=202)

    app.router.add_get("/v1/devices", devices)
    app.router.add_patch("/v1/devices/{id}", patch)
    app.router.add_get("/v1/scenes", scenes)
    app.router.add_post("/v1/scenes/{id}/trigger", trigger)
    async with TestServer(app) as srv:
        hub = DirigeraHub("x", "tok", base_url=str(srv.make_url("/v1")))
        await hub.start()
        devs = await hub.devices()
        await hub.set(devs[0], {"on": True, "brightness": 40})
        await hub.set(devs[2], {"position": 100})
        await hub.run_scene((await hub.scenes())[0].native_id)
        await hub.stop()
    assert patches == [("l1", [{"attributes": {"isOn": True}}]), ("l1", [{"attributes": {"lightLevel": 40}}]),
                       ("b1", [{"attributes": {"blindsTargetLevel": 0}}]), ("scene", "s1")]


def test_dirigera_merges_multipart_devices():
    """Wie am echten Hub: TIMMERFLOTTE meldet Temperatur und Feuchte als zwei Teile, BILRESA jede Taste einzeln."""
    def dev(i, typ, dtype, rel, room, **attrs):
        return {"id": i, "type": typ, "deviceType": dtype, "relationId": rel, "attributes": attrs,
                "room": {"name": room} if room else None, "isReachable": True}
    raw = [
        dev("t_1", "sensor", "environmentSensor", "t", "Büro", customName="Temperatursensor", currentTemperature=22.3, batteryPercentage=84),
        dev("t_2", "sensor", "environmentSensor", "t", None, customName="Temperatursensor", currentRH=67, batteryPercentage=84),
        dev("s_3", "controller", "genericSwitch", "s", "Wohnzimmer", customName="Schalter Rot", model="BILRESA scroll wheel"),
        dev("s_6", "controller", "genericSwitch", "s", None, customName="Schalter Rot", model="BILRESA scroll wheel"),
        dev("l_1", "light", "light", "l", "Flur", customName="Flur", isOn=True),
        dev("l_2", "light", "light", "l", "Flur", customName="Flur 2", isOn=False),
        dev("v_1", "sensor", "environmentSensor", None, "Schlafzimmer\xa0", customName="Luft Sensor ", currentPM25=2),
    ]
    devs = {d.native_id: d for d in merge_related(raw)}
    assert set(devs) == {"t_1", "s_3", "l_1", "l_2", "v_1"}  # Lampen bleiben einzeln
    assert devs["t_1"].state["temperature_c"] == 22.3 and devs["t_1"].state["humidity"] == 67 and devs["t_1"].room == "Büro"
    assert devs["v_1"].name == "Luft Sensor" and devs["v_1"].room == "Schlafzimmer"


def test_dirigera_needs_token():
    with pytest.raises(IntegrationError):
        DirigeraHub("1.2.3.4", None)


# --- Aqara ---------------------------------------------------------------------------------------

def test_aqara_sign_lowercases_before_md5():
    h = {"Accesstoken": "TOK", "Appid": "APP", "Keyid": "K", "Nonce": "n", "Time": "1"}
    import hashlib
    expected = hashlib.md5("accesstoken=tok&appid=app&keyid=k&nonce=n&time=1secret".encode()).hexdigest()
    assert sign(h, "SECRET") == expected


async def test_aqara_devices_lock_and_switch():
    calls = []
    tokens = {"access_token": "t", "refresh_token": "r", "expires_at": 4e9}
    app = web.Application()

    async def api(req):
        body = await req.json()
        assert req.headers["Sign"] == sign(dict(req.headers), "key")
        calls.append(body)
        intent, data = body["intent"], body["data"]
        if intent == "query.device.info":
            result = {"data": [
                {"did": "lumi.sw1", "model": "lumi.switch.n2aeu1", "deviceName": "Wandschalter", "positionId": "r1", "state": 1},
                {"did": "lumi.lock1", "model": "aqara.lock.agl003", "deviceName": "Schloss", "positionId": "r2", "state": 1},
                {"did": "lumi.plug1", "model": "lumi.plug.maeu01", "deviceName": "Steckdose", "positionId": "r1", "state": 0},
            ], "totalCount": 3}
        elif intent == "query.position.info":
            result = {"data": [{"positionId": "home", "positionName": "Zuhause"}] if not data["parentPositionId"]
                      else [{"positionId": "r1", "positionName": "Küche"}, {"positionId": "r2", "positionName": "Flur"}], "totalCount": 1}
        elif intent == "query.resource.value":
            result = [
                {"subjectId": "lumi.sw1", "resourceId": "4.1.85", "value": "1"},
                {"subjectId": "lumi.sw1", "resourceId": "4.2.85", "value": "0"},
                {"subjectId": "lumi.lock1", "resourceId": "13.17.85", "value": "1"},
                {"subjectId": "lumi.lock1", "resourceId": "8.0.2001", "value": "77"},
                {"subjectId": "lumi.plug1", "resourceId": "4.1.85", "value": "1"},
                {"subjectId": "lumi.plug1", "resourceId": "0.12.85", "value": "42.5"},
            ]
        else:
            result = {}
        return web.json_response({"code": 0, "result": result})

    app.router.add_post("/v3.0/open/api", api)
    cfg = {"app_id": "app", "key_id": "kid", "app_key": "key",
           "locks": [{"did": "lumi.lock1", "state_resource": "13.17.85", "locked_values": [1],
                      "lock_scene": "sc-lock", "unlock_scene": "sc-unlock"}]}
    async with TestServer(app) as srv:
        aq = AqaraCloud(cfg, lambda: tokens, lambda t: None, base_url=str(srv.make_url("/v3.0/open/api")))
        await aq.start()
        devs = {d.id: d for d in await aq.devices()}
        assert devs["aqara:lumi.sw1#4.1.85"].state["on"] is True and devs["aqara:lumi.sw1#4.2.85"].name == "Wandschalter 2"
        lock = devs["aqara:lumi.lock1"]
        assert lock.kind == "lock" and lock.state["locked"] is True and lock.state["battery"] == 77 and lock.room == "Flur"
        assert devs["aqara:lumi.plug1"].state["power_w"] == 42.5 and not devs["aqara:lumi.plug1"].online
        await aq.set(devs["aqara:lumi.sw1#4.2.85"], {"on": True})
        await aq.set(lock, {"locked": False})
        await aq.stop()
    assert calls[-2] == {"intent": "write.resource.device",
                         "data": [{"subjectId": "lumi.sw1", "resources": [{"resourceId": "4.2.85", "value": "1"}]}]}
    assert calls[-1] == {"intent": "config.scene.run", "data": {"sceneId": "sc-unlock"}}


# --- Home Connect --------------------------------------------------------------------------------

async def test_homeconnect_fetch_events_and_control():
    seen = []
    app = web.Application()

    async def apps(_):
        return web.json_response({"data": {"homeappliances": [
            {"haId": "HA1", "name": "Spüler", "type": "Dishwasher", "brand": "Bosch", "connected": True}]}})

    async def status(_):
        return web.json_response({"data": {"status": [
            {"key": "BSH.Common.Status.OperationState", "value": "BSH.Common.EnumType.OperationState.Run"},
            {"key": "BSH.Common.Status.DoorState", "value": "BSH.Common.EnumType.DoorState.Closed"}]}})

    async def settings(_):
        return web.json_response({"data": {"settings": [
            {"key": "BSH.Common.Setting.PowerState", "value": "BSH.Common.EnumType.PowerState.On"}]}})

    async def active(_):
        return web.json_response({"data": {"key": "Dishcare.Dishwasher.Program.Eco50", "options": [
            {"key": "BSH.Common.Option.RemainingProgramTime", "value": 3600},
            {"key": "BSH.Common.Option.ProgramProgress", "value": 40}]}})

    async def put_setting(req):
        seen.append(("PUT", req.match_info["key"], json.loads(await req.text())))
        if "Off" in await req.text():
            return web.json_response({"error": {"description": "nicht erlaubt"}}, status=403)
        return web.Response(status=204)

    async def stop(_):
        seen.append(("DELETE",))
        return web.Response(status=204)

    app.router.add_get("/api/homeappliances", apps)
    app.router.add_get("/api/homeappliances/HA1/status", status)
    app.router.add_get("/api/homeappliances/HA1/settings", settings)
    app.router.add_get("/api/homeappliances/HA1/programs/active", active)
    app.router.add_put("/api/homeappliances/HA1/settings/{key}", put_setting)
    app.router.add_delete("/api/homeappliances/HA1/programs/active", stop)
    tokens = {"access_token": "a", "refresh_token": "r", "expires_at": 4e9}
    async with TestServer(app) as srv:
        hc = HomeConnect({"client_id": "cid", "rooms": {"HA1": "Küche"}}, lambda: tokens, lambda t: None,
                         base_url=str(srv.make_url("")).rstrip("/"), events=False)
        await hc.start()
        dev = (await hc.devices())[0]
        assert dev.state["operation"] == "Läuft" and dev.state["program"] == "Eco50" and dev.state["remaining_s"] == 3600
        assert dev.room == "Küche" and dev.state["door_open"] is False
        hc.handle_event("NOTIFY", json.dumps({"haId": "HA1", "items": [
            {"key": "BSH.Common.Option.RemainingProgramTime", "value": 1200}]}))
        hc.handle_event("STATUS", json.dumps({"haId": "HA1", "items": [
            {"key": "BSH.Common.Status.OperationState", "value": "BSH.Common.EnumType.OperationState.Finished"}]}))
        hc.full_refresh_s = 1e9
        dev = (await hc.devices())[0]
        assert dev.state["operation"] == "Fertig" and dev.state["remaining_s"] is None
        await hc.set(dev, {"power": False})  # Off abgelehnt → Standby
        await hc.action(dev, "stop", {})
        await hc.stop()
    assert [s[2]["data"]["value"].rsplit(".", 1)[-1] for s in seen if s[0] == "PUT"] == ["Off", "Standby"]
    assert seen[-1] == ("DELETE",)


# --- Comelit -------------------------------------------------------------------------------------

def test_comelit_packet_layout():
    p = command_packet(8001, 1, 0xABCD, "UAUT")
    assert p[:2] == b"\x00\x06" and struct.unpack_from("<H", p, 2)[0] == len(p) - 8
    assert struct.unpack_from("<HH", p, 8) == (0xABCD, 1)
    assert struct.unpack_from("<I", p, 12)[0] == len("UAUT") + 3 and p[16:20] == b"UAUT"
    assert struct.unpack_from("<H", p, 20)[0] == 8001
    j = json_packet(8001, {"a": 1})
    assert struct.unpack_from("<HH", j, 2) == (7, 8001) and j[8:] == b'{"a":1}'


async def test_comelit_against_fake_station():
    """Nachgebaute Innenstation: beantwortet Kanäle, Anmeldung, Konfiguration und zählt Türöffner-Pakete."""
    received = []

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        def reply_seq(seq: int) -> None:
            body = struct.pack("<HH", 0xABCD, seq) + struct.pack("<I", 2) + b"\x00\x00"
            writer.write(b"\x00\x06" + struct.pack("<H", len(body)) + b"\x00\x00\x00\x00" + body)

        def reply_json(req_id: int, obj: dict) -> None:
            text = json.dumps(obj).encode()
            writer.write(b"\x00\x06" + struct.pack("<HH", len(text), req_id) + b"\x00\x00" + text)

        try:
            while True:
                head = await reader.readexactly(8)
                size, req_id = struct.unpack_from("<HH", head, 2)
                body = await reader.readexactly(size)
                if req_id == 0:  # Kanal öffnen/schließen
                    _, seq = struct.unpack_from("<HH", body, 0)
                    received.append(("cmd", seq))
                    reply_seq(seq + 1)
                elif body[:1] == b"{":
                    msg = json.loads(body)
                    received.append(("json", msg["message"]))
                    if msg["message"] == "access":
                        reply_json(req_id, {"response-code": 200 if msg["user-token"] == "geheim" else 401})
                    else:
                        reply_json(req_id, {"vip": {"apt-address": "SB000006", "apt-subaddress": 2, "user-parameters": {
                            "opendoor-address-book": [{"id": 0, "name": "Haustür", "apt-address": "00000100", "output-index": 2}],
                            "actuator-address-book": [{"id": 0, "name": "Garage", "apt-address": "SBIO0255", "output-index": 1}]}}})
                else:
                    received.append(("bin", body[:4]))
                    if body[:2] in (b"\xc0\x18",):
                        reply_seq(0)  # zwei Antworten auf Init-Pakete
                        reply_seq(0)
                await writer.drain()
        except asyncio.IncompleteReadError:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        c = ComelitIntercom({"host": "127.0.0.1", "port": port, "token": "geheim"})
        devs = await c.devices()
        assert sorted(d.name for d in devs) == ["Garage", "Haustür"] and all(d.kind == "door" for d in devs)
        await c.action(next(d for d in devs if d.name == "Haustür"), "open", {})
        await asyncio.sleep(0.2)  # Gegenstelle liest die letzten Pakete nach
        opens = [b for kind, b in received if kind == "bin" and b[1:4] == b"\x18\x5c\x8b"]
        assert len(opens) == 5 and opens[1][0] == 0x00 and opens[2][0] == 0x20
        bad = ComelitIntercom({"host": "127.0.0.1", "port": port, "token": "falsch"})
        with pytest.raises(IntegrationError):
            await bad.devices()
    finally:
        server.close()
        await server.wait_closed()


# --- HomeKit -------------------------------------------------------------------------------------

def test_homekit_parsing():
    accs = [{"aid": 1, "services": [
        {"iid": 1, "type": "0000003E-0000-1000-8000-0026BB765291", "characteristics": [
            {"iid": 2, "type": "00000023-0000-1000-8000-0026BB765291", "value": "Stehlampe"}]},
        {"iid": 9, "type": "43", "characteristics": [
            {"iid": 10, "type": "25", "value": True}, {"iid": 11, "type": "8", "value": 50},
            {"iid": 12, "type": "CE", "value": 300, "minValue": 140, "maxValue": 500}]},
        {"iid": 20, "type": "8A", "characteristics": [{"iid": 21, "type": "11", "value": 20.5}]},
    ]}, {"aid": 2, "services": [
        {"iid": 1, "type": "45", "characteristics": [{"iid": 3, "type": "1D", "value": 1}, {"iid": 4, "type": "1E", "value": 1}]}]}]
    devs, chars = parse_accessories("wohn", accs)
    kinds = {d.kind: d for d in devs}
    assert set(kinds) == {"light", "sensor", "lock"}
    assert kinds["light"].name == "Stehlampe" and kinds["light"].state["color_temp_max"] == 7143
    assert chars["wohn/1/9"]["brightness"] == (1, 11) and chars["wohn/2/1"]["locked_target"] == (2, 4)
    assert kinds["sensor"].state["temperature_c"] == 20.5
    assert short("00000043-0000-1000-8000-0026BB765291") == "43"


# --- Sonos ---------------------------------------------------------------------------------------

TOPOLOGY = """<ZoneGroupState><ZoneGroups>
<ZoneGroup Coordinator="RINCON_A" ID="g1"><ZoneGroupMember UUID="RINCON_A" Location="http://127.0.0.1:1400/xml" ZoneName="Wohnzimmer"/>
<ZoneGroupMember UUID="RINCON_SUB" Location="http://127.0.0.1:1400/xml" ZoneName="Wohnzimmer" Invisible="1"/></ZoneGroup>
<ZoneGroup Coordinator="RINCON_B" ID="g2"><ZoneGroupMember UUID="RINCON_B" Location="http://127.0.0.1:1400/xml" ZoneName="Küche"/></ZoneGroup>
</ZoneGroups></ZoneGroupState>"""
FAVS = ('<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" xmlns:dc="http://purl.org/dc/elements/1.1/" '
        'xmlns:r="urn:schemas-rinconnetworks-com:metadata-1-0/" xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/">'
        '<item id="FV:2/1"><dc:title>Mix der Woche</dc:title><r:description>Spotify</r:description>'
        '<res>x-rincon-cpcontainer:1006206cspotify%3aplaylist%3a37i9</res><r:resMD>&lt;DIDL-Lite/&gt;</r:resMD></item>'
        '<item id="FV:2/2"><dc:title>SWR3</dc:title><res>x-sonosapi-stream:s24896?sid=254</res><r:resMD>&lt;DIDL-Lite/&gt;</r:resMD></item>'
        '</DIDL-Lite>')


def test_sonos_xml_parsing():
    groups = parse_topology(TOPOLOGY)
    assert [g["name"] for g in groups] == ["Wohnzimmer", "Küche"] and len(groups[0]["members"]) == 1
    favs = parse_didl(FAVS)
    assert favs[0]["title"] == "Mix der Woche" and favs[0]["uri"].startswith("x-rincon-cpcontainer:")


async def test_sonos_against_fake_player():
    actions = []
    app = web.Application()

    async def control(req):
        action = req.headers["SOAPACTION"].strip('"').split("#")[1]
        actions.append(action)
        values = {
            "GetZoneGroupState": {"ZoneGroupState": TOPOLOGY},
            "Browse": {"Result": FAVS},
            "GetTransportInfo": {"CurrentTransportState": "PLAYING"},
            "GetPositionInfo": {"TrackMetaData": ""},
            "GetVolume": {"CurrentVolume": "23"},
            "GetMute": {"CurrentMute": "0"},
        }.get(action, {})
        from xml.sax.saxutils import escape
        inner = "".join(f"<{k}>{escape(v)}</{k}>" for k, v in values.items())
        return web.Response(text=f'<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body>'
                                 f'<u:{action}Response xmlns:u="x">{inner}</u:{action}Response></s:Body></s:Envelope>')

    app.router.add_post("/{tail:.*}", control)
    async with TestServer(app) as srv:
        s = Sonos({"hosts": ["127.0.0.1"]}, port=srv.port)
        await s.start()
        devs = {d.name: d for d in await s.devices()}
        wz = devs["Wohnzimmer"]
        assert wz.kind == "speaker" and wz.state["playing"] and wz.state["volume"] == 23
        assert [f["title"] for f in wz.state["favorites"]] == ["Mix der Woche", "SWR3"]
        actions.clear()
        await s.action(wz, "favorite", {"favorite": "fav0"})
        assert actions == ["RemoveAllTracksFromQueue", "AddURIToQueue", "SetAVTransportURI", "Play"]
        actions.clear()
        await s.action(wz, "favorite", {"favorite": "SWR3"})
        assert actions == ["SetAVTransportURI", "Play"]
        actions.clear()
        await s.set(wz, {"volume": 30, "playing": False})
        assert actions == ["SetVolume", "Pause"]
        await s.stop()


async def test_haus_plugs_in_smarthome(tmp_path):
    from solmate_os.home import HomeService
    from solmate_os.smarthome.haus import HausPlugs

    cfg = Config.from_dict({"home": {"shelly": [
        {"name": "Waschmaschine", "host": "10.0.0.9", "role": "load", "switchable": True},
        {"name": "Kühlschrank", "host": "10.0.0.10", "role": "load"},
    ]}})
    storage = Storage(tmp_path / "db")
    service = HomeService(cfg, storage)
    switched = []

    async def set_plug(name, on):
        switched.append((name, on))

    service.set_plug = set_plug
    service.shelly_state = {"Waschmaschine": {"online": True, "power_w": 5.0, "switch_on": True},
                            "Kühlschrank": {"online": True, "power_w": 80.0}}
    plugs = HausPlugs(service)
    hub = HomeHub(SmartHomeConfig(), [plugs])
    await hub.refresh(plugs)
    devs = {d["name"]: d for d in hub.snapshot()["devices"]}
    assert devs["Waschmaschine"]["kind"] == "plug" and "on_off" in devs["Waschmaschine"]["caps"]
    assert "on_off" not in devs["Kühlschrank"]["caps"]
    await hub.set("haus:Waschmaschine", {"on": True})
    assert switched == [("Waschmaschine", True)]
    with pytest.raises(IntegrationError):
        await hub.set("haus:Kühlschrank", {"on": False})
    res = await hub.group("all_plugs", {"on": False})
    assert ("Waschmaschine", False) in switched and len(res["errors"]) == 0


def test_empty_section_enables_integration():
    cfg = Config.from_dict({"smarthome": {"sonos": {}}})
    assert cfg.smarthome.sonos == {} and not cfg.smarthome.demo
    assert Config.from_dict({}).smarthome.demo  # Simulator ohne [smarthome]: Demo-Zuhause


async def test_sonos_play_with_nothing_loaded_gives_clear_message():
    """Echte Beam ohne Quelle: Play → UPnP-Fehler 701; die App soll sagen, was zu tun ist."""
    s = Sonos({"hosts": ["10.0.0.9"]})
    s._groups = {"RINCON_1": {"host": "10.0.0.9", "members": [{"name": "Wohnzimmer"}]}}

    async def soap(host, service, action, **args):
        raise IntegrationError(f"Sonos {action}: Fehler 701")

    s.soap = soap
    dev = Device("sonos:RINCON_1", "sonos", "RINCON_1", "Wohnzimmer", "speaker")
    with pytest.raises(IntegrationError, match="Favoriten wählen"):
        await s.set(dev, {"playing": True})


async def test_favorites_set_in_app_are_ordered_and_persisted(tmp_path):
    layout = tmp_path / "smarthome-layout.json"
    hub, _ = await demo_hub(layout_path=layout)
    ids = [d["id"] for d in hub.snapshot()["devices"]][:3]
    hub.set_favorites([ids[2], ids[0], ids[2], "ikea:gibt-es-nicht"])
    snap = hub.snapshot()
    assert snap["favorites"] == [ids[2], ids[0]]  # Reihenfolge bleibt, Doppelte/Unbekannte nicht angezeigt
    assert {d["id"] for d in snap["devices"] if d["favorite"]} == {ids[0], ids[2]}
    hub2, _ = await demo_hub(layout_path=layout)  # nach Neustart noch da
    assert hub2.snapshot()["favorites"] == [ids[2], ids[0]]
    with pytest.raises(ValueError):
        hub.set_favorites("kaputt")


async def test_favorites_api(tmp_path):
    hub, _ = await demo_hub(layout_path=tmp_path / "l.json")
    ctl = Controller(Config(), SimulatedSolMate(), Storage(":memory:"))
    client = TestClient(TestServer(create_app(ctl, smarthome=hub)))
    await client.start_server()
    try:
        dev = hub.snapshot()["devices"][0]["id"]
        r = await client.post("/api/smarthome/favorites", json={"ids": [dev]})
        assert r.status == 200 and (await r.json())["favorites"] == [dev]
        r = await client.post("/api/smarthome/favorites", json={"ids": 5})
        assert r.status == 502
    finally:
        await client.close()
