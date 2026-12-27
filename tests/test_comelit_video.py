"""Kamerabild der Comelit-Außenstation: Paketbau (gegen Bytes aus einem echten Mitschnitt), RTP→H.264,
Kamera-Gerät und MJPEG-Strom der Web-API."""

import struct

from aiohttp.test_utils import TestClient, TestServer

from solmate_os.config import Config
from solmate_os.controller import Controller
from solmate_os.simulator import SimulatedSolMate
from solmate_os.smarthome import comelit
from solmate_os.smarthome.comelit import ComelitIntercom
from solmate_os.smarthome.comelit_video import (
    addr, close_channel_packet, ctpp_message, depacketize, open_channel_packet, parse_ctpp,
)
from solmate_os.smarthome.config import SmartHomeConfig
from solmate_os.smarthome.hub import HomeHub
from solmate_os.smarthome.model import CAMERA, VIDEO, Device
from solmate_os.storage import Storage
from solmate_os.web import create_app


def test_ctpp_ack_matches_capture():
    # Quittung der App aus dem Mitschnitt: 00 18 77 42 dd fd 00 00 ff ff ff ff SB0000072\0 SB100001\0\0
    want = bytes.fromhex("00187742ddfd0000ffffffff") + b"SB0000072\0" + b"SB100001\0\0"
    assert ctpp_message(0x00, b"\x77\x42", 0xDD, 0xFD, b"", "SB0000072", "SB100001") == want


def test_ctpp_video_request_padding_matches_capture():
    payload = bytes.fromhex("0011143200000000" "8f63" "ffff" "e8030000" "2003e001" "2003e001" "1900")
    msg = ctpp_message(0x40, b"\x77\x42", 0xDE, 0xFE, payload, "SB0000072", "SB100001")
    assert msg[:8] == bytes.fromhex("40187742defe001a") and msg[8:34] == payload
    assert msg[34:36] == b"\0\0" and msg[36:40] == b"\xff" * 4  # auf 4 Byte aufgefüllt
    m = parse_ctpp(msg)
    assert m["flags"] == 0x40 and m["call_id"] == b"\x77\x42" and (m["own"], m["peer"]) == (0xDE, 0xFE)
    assert m["payload"] == payload


def test_channel_packets_match_capture():
    # cd ab 01 00 07 00 00 00 "RTPC" 8e 63 01  bzw.  ef 01 03 00 02 00 00 00 8e 63
    assert open_channel_packet("RTPC", 0x638E, 1)[8:] == bytes.fromhex("cdab010007000000") + b"RTPC" + bytes.fromhex("8e6301")
    assert close_channel_packet(0x638E)[8:] == bytes.fromhex("ef010300020000008e63")
    ctpp = open_channel_packet("CTPP", 0x6386, 0, extra="SB0000072")[8:]
    assert ctpp == bytes.fromhex("cdab010007000000") + b"CTPP" + bytes.fromhex("866300000a000000") + b"SB0000072\0"
    assert addr("SB100001") == b"SB100001\0\0" and addr("SB0000072") == b"SB0000072\0"


def rtp(payload: bytes, seq: int = 1) -> bytes:
    return bytes([0x80, 0x63]) + struct.pack(">HII", seq, 1000, 0x16A15C65) + payload


def test_depacketize_h264():
    sps = bytes.fromhex("6742001fe9")
    assert depacketize(rtp(sps)) == b"\0\0\0\1" + sps                       # einzelne NAL-Einheit
    stap = b"\x18" + struct.pack(">H", 3) + b"\x67\x01\x02" + struct.pack(">H", 2) + b"\x68\x03"
    assert depacketize(rtp(stap)) == b"\0\0\0\1\x67\x01\x02\0\0\0\1\x68\x03"  # STAP-A
    start = depacketize(rtp(b"\x7c\x85" + b"AB"))                           # FU-A Anfang (IDR)
    middle = depacketize(rtp(b"\x7c\x05" + b"CD"))
    assert start == b"\0\0\0\1\x65AB" and middle == b"CD"
    assert depacketize(b"\x00\x01") == b""                                  # kein RTP


async def test_comelit_lists_camera(monkeypatch):
    monkeypatch.setattr(comelit, "_video_available", lambda: True)
    c = ComelitIntercom({"host": "127.0.0.1", "token": "x"})

    async def fake_load():
        c._items = {
            "opendoor-0": ("opendoor", {"id": 0, "name": "Entrance lock", "apt-address": "SB100001", "output-index": 1}),
            "entrance-0": ("entrance", {"id": 0, "name": "Entrance", "apt-address": "SB100001"}),
        }
        return {}

    c.load = fake_load
    devs = {d.id: d for d in await c.devices()}
    cam = devs["comelit:camera-0"]
    assert cam.kind == CAMERA and VIDEO in cam.caps and cam.state["entrance"] == "SB100001"
    assert devs["comelit:opendoor-0"].kind == "door" and "comelit:entrance-0" not in devs
    feed = c.camera("camera-0")
    assert feed.entrance == "SB100001" and c.camera("camera-0") is feed
    monkeypatch.setattr(comelit, "_video_available", lambda: False)
    assert "comelit:camera-0" not in {d.id for d in await c.devices()}  # ohne PyAV keine Kachel


class FakeFeed:
    running = False
    error = None

    async def snapshot(self):
        return b"\xff\xd8JPEG1\xff\xd9"

    async def frames(self):
        for i in range(3):
            yield b"\xff\xd8JPEG%d\xff\xd9" % i


class FakeCams:
    key, title, poll_s = "cam", "Kamera", 600.0

    async def start(self): ...
    async def stop(self): ...
    async def scenes(self): return []

    async def devices(self):
        return [Device("cam:camera-0", "cam", "camera-0", "Kamera Eingang", CAMERA, "Eingang", True, {VIDEO})]

    def camera(self, native_id):
        return FakeFeed()


async def test_camera_web_api(tmp_path):
    ctl = Controller(Config(), SimulatedSolMate(seed=1), Storage(tmp_path / "db"))
    cams = FakeCams()
    hub = HomeHub(SmartHomeConfig(), [cams])
    await hub.refresh(cams)
    async with TestClient(TestServer(create_app(ctl, smarthome=hub))) as c:
        r = await c.get("/api/smarthome/camera.jpg", params={"id": "cam:camera-0"})
        assert r.status == 200 and r.content_type == "image/jpeg" and await r.read() == b"\xff\xd8JPEG1\xff\xd9"
        r = await c.get("/api/smarthome/camera.mjpg", params={"id": "cam:camera-0"})
        assert r.status == 200 and r.headers["Content-Type"].startswith("multipart/x-mixed-replace")
        body = await r.read()
        assert body.count(b"--frame\r\nContent-Type: image/jpeg") == 3 and b"JPEG2" in body
        assert (await c.get("/api/smarthome/camera.jpg", params={"id": "nix"})).status == 404
