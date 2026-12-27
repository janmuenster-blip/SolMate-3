"""Comelit-Gegensprechanlage (Innenstation mit WLAN, z. B. 6741W / Mini Wi-Fi) über die ICONA-Bridge.

Die Innenstation spricht im Heimnetz ein eigenes Binärprotokoll auf TCP-Port 64100. Diese
Umsetzung folgt der Open-Source-Bibliothek „comelit-client“ (madchicken), die das Protokoll
nachgebaut hat. Gebraucht wird der Benutzer-Token der Comelit-App (siehe README).

Funktionen: Türen/Tore und Aktoren auflisten, Türöffner auslösen, Kamerabild der Außenstation
(``comelit_video.py``, braucht PyAV). Klingel-Ereignisse sind nicht enthalten.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import struct
from typing import Any

from .model import CAMERA, DOOR, OPEN, VIDEO, Device, IntegrationError, Scene

log = logging.getLogger(__name__)
PORT = 64100
HEADER = bytes([0x00, 0x06, 0, 0, 0, 0, 0, 0])
NUL = b"\x00"
COMMAND, END = 0xABCD, 0x01EF
UAUT, UCFG, CTPP = "UAUT", "UCFG", "CTPP"
MSG_ID = {UAUT: 2, UCFG: 3}


def _s(text: str, nul: bool = False) -> bytes:
    return text.encode("latin-1") + (NUL if nul else b"")


def json_packet(request_id: int, payload: dict[str, Any]) -> bytes:
    text = json.dumps(payload, separators=(",", ":")).encode()
    return HEADER[:2] + struct.pack("<HH", len(text), request_id) + HEADER[6:] + text


def binary_packet(request_id: int, *parts: bytes) -> bytes:
    body = b"".join(parts)
    return HEADER[:2] + struct.pack("<HH", len(body), request_id) + HEADER[6:] + body


def command_packet(request_id: int, seq: int, msg_type: int, *messages: str | None) -> bytes:
    body = struct.pack("<HH", msg_type, seq)
    for i, m in enumerate(x for x in messages if x is not None):
        if i == 0:
            text = _s(m) + struct.pack("<H", request_id) + NUL
            body += struct.pack("<I", len(m) + 3) + text + NUL
        else:
            body += struct.pack("<I", len(m) + 1) + _s(m) + NUL
    return HEADER[:2] + struct.pack("<H", len(body)) + HEADER[4:] + body


def open_door_packet(request_id: int, vip: dict[str, Any], door: dict[str, Any], confirm: bool, short: bool) -> bytes:
    lead = bytes([0x20 if confirm else 0x00]) + (b"" if short else b"\x18")
    return binary_packet(
        request_id,
        lead + bytes([0x5C, 0x8B]),
        bytes([0x2C, 0x74, 0x00, 0x00]),
        b"\xff\xff\xff\xff",
        _s(f"{vip['apt-address']}{door['output-index']}", True),
        _s(str(door["apt-address"])),
        NUL,
    )


def init_open_door_packet(request_id: int, vip: dict[str, Any], door: dict[str, Any]) -> bytes:
    return binary_packet(
        request_id,
        bytes([0xC0, 0x18, 0x70, 0xAB]),
        bytes([0x29, 0x9F, 0x00, 0x0D]),
        bytes([0x00, 0x2D]),
        _s(str(door["apt-address"]), True),
        NUL,
        bytes([int(door["output-index"]) & 0xFF, 0, 0, 0]),
        b"\xff\xff\xff\xff",
        _s(f"{vip['apt-address']}{door['output-index']}", True),
        _s(str(door["apt-address"]), True),
        NUL,
    )


def ctpp_init_packet(request_id: int, vip: dict[str, Any]) -> bytes:
    me = f"{vip['apt-address']}{vip['apt-subaddress']}"
    return binary_packet(
        request_id,
        bytes([0xC0, 0x18, 0x5C, 0x8B]),
        bytes([0x2B, 0x73, 0x00, 0x11]),
        bytes([0x00, 0x40, 0xAC, 0x23]),
        _s(me, True),
        bytes([0x10, 0x0E]),
        bytes([0, 0, 0, 0]),
        b"\xff\xff\xff\xff",
        _s(me, True),
        _s(str(vip["apt-address"]), True),
        NUL,
    )


def actuator_packets(request_id: int, vip: dict[str, Any], act: dict[str, Any]) -> tuple[bytes, bytes, bytes]:
    me, addr = _s(f"{vip['apt-address']}{act['output-index']}", True), _s(str(act["apt-address"]), True)
    init = binary_packet(request_id, bytes([0xC0, 0x18, 0x45, 0xBE]), bytes([0x8F, 0x5C, 0x00, 0x04]),
                         bytes([0x00, 0x20, 0xFF, 0x01]), b"\xff\xff\xff\xff", me, addr, NUL)
    op = [binary_packet(request_id, bytes([c, 0x18, 0x45, 0xBE]), bytes([0x8F, 0x5C, 0x00, 0x04]),
                        b"\xff\xff\xff\xff", me, addr, NUL) for c in (0x00, 0x20)]
    return init, op[0], op[1]


class IconaConnection:
    """Eine Sitzung mit der Innenstation (Kanäle öffnen, Anfragen, schließen)."""

    def __init__(self, host: str, port: int = PORT, timeout: float = 5.0):
        self.host, self.port, self.timeout = host, port, timeout
        self.next_id = random.randint(8000, 8010)
        self.channels: dict[str, dict[str, int]] = {}
        self.reader: asyncio.StreamReader | None = None
        self.writer: asyncio.StreamWriter | None = None

    async def __aenter__(self) -> "IconaConnection":
        try:
            self.reader, self.writer = await asyncio.wait_for(asyncio.open_connection(self.host, self.port), self.timeout)
        except (OSError, asyncio.TimeoutError) as err:
            raise IntegrationError(f"Innenstation {self.host}:{self.port} nicht erreichbar") from err
        return self

    async def __aexit__(self, *exc) -> None:
        if self.writer:
            self.writer.close()
            try:
                await self.writer.wait_closed()
            except OSError:
                pass

    async def send(self, packet: bytes) -> None:
        assert self.writer is not None
        self.writer.write(packet)
        await self.writer.drain()

    async def read(self) -> dict[str, Any] | None:
        assert self.reader is not None
        try:
            header = await asyncio.wait_for(self.reader.readexactly(8), self.timeout)
            size = struct.unpack_from("<H", header, 2)[0]
            request_id = struct.unpack_from("<I", header, 4)[0]
            body = await asyncio.wait_for(self.reader.readexactly(size), self.timeout)
        except (asyncio.IncompleteReadError, asyncio.TimeoutError, OSError):
            return None
        if request_id == 0:
            number, seq = struct.unpack_from("<HH", body, 0)
            return {"binary": True, "type": number, "seq": seq}
        if body[:1] == b"{":
            return {"binary": False, "json": json.loads(body.decode("utf-8", "replace"))}
        return {"binary": True, "type": None, "seq": None}

    async def open_channel(self, channel: str, extra: str | None = None) -> dict[str, int]:
        if channel in self.channels:
            return self.channels[channel]
        self.next_id += 1
        data = {"id": self.next_id, "seq": 1}
        await self.send(command_packet(data["id"], 1, COMMAND, channel, extra))
        resp = await self.read()
        if not resp or not resp["binary"] or resp["seq"] != 2:
            raise IntegrationError(f"Comelit: Kanal {channel} lässt sich nicht öffnen")
        data["seq"] = 2
        self.channels[channel] = data
        return data

    async def close_channel(self, channel: str) -> None:
        data = self.channels.pop(channel, None)
        if data:
            data["seq"] += 1
            await self.send(command_packet(data["id"], data["seq"], END))
            await self.read()

    async def request(self, channel: str, payload: dict[str, Any]) -> dict[str, Any]:
        ch = await self.open_channel(channel)
        await self.send(json_packet(ch["id"], {**payload, "message-type": "request", "message-id": MSG_ID[channel]}))
        resp = await self.read()
        await self.close_channel(channel)
        if not resp or resp["binary"]:
            raise IntegrationError(f"Comelit: keine Antwort auf {payload.get('message')}")
        return resp["json"]

    async def authenticate(self, token: str) -> None:
        resp = await self.request(UAUT, {"message": "access", "user-token": token})
        if resp.get("response-code") != 200:
            raise IntegrationError(f"Comelit: Token abgelehnt (Code {resp.get('response-code')})")

    async def config(self) -> dict[str, Any]:
        return await self.request(UCFG, {"message": "get-configuration", "addressbooks": "all"})

    async def open_door(self, vip: dict[str, Any], door: dict[str, Any], short: bool = False) -> None:
        ch = await self.open_channel(CTPP, f"{vip['apt-address']}{vip['apt-subaddress']}")
        await self.send(ctpp_init_packet(ch["id"], vip))
        await self.read()
        await self.read()
        await self.send(open_door_packet(ch["id"], vip, door, False, short))
        await self.send(open_door_packet(ch["id"], vip, door, True, short))
        await self.send(init_open_door_packet(ch["id"], vip, door))
        await self.read()
        await self.read()
        await self.send(open_door_packet(ch["id"], vip, door, False, short))
        await self.send(open_door_packet(ch["id"], vip, door, True, short))

    async def open_actuator(self, vip: dict[str, Any], act: dict[str, Any]) -> None:
        ch = await self.open_channel(CTPP, f"{vip['apt-address']}{vip['apt-subaddress']}")
        await self.send(ctpp_init_packet(ch["id"], vip))
        await self.read()
        await self.read()
        init, op, confirm = actuator_packets(ch["id"], vip, act)
        await self.send(init)
        await self.read()
        await self.read()
        await self.send(op)
        await self.send(confirm)


class ComelitIntercom:
    key = "comelit"
    title = "Comelit"
    poll_s = 600.0  # die Türliste ändert sich praktisch nie

    def __init__(self, cfg: dict[str, Any]):
        if not cfg.get("host"):
            raise IntegrationError("Comelit: host (IP der Innenstation) fehlt in der config.toml")
        if not cfg.get("token"):
            raise IntegrationError("Comelit: token fehlt (config.toml oder Umgebungsvariable COMELIT_TOKEN)")
        self.host = cfg["host"]
        self.port = int(cfg.get("port", PORT))
        self.token = cfg["token"]
        self.room = cfg.get("room", "Eingang")
        self.short_frame = cfg.get("open_frame", "standard") == "short"
        self.camera_enabled = bool(cfg.get("camera", True))
        self._feeds: dict[str, Any] = {}
        self._vip: dict[str, Any] | None = None
        self._items: dict[str, tuple[str, dict[str, Any]]] = {}
        self._lock = asyncio.Lock()

    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        for feed in self._feeds.values():
            await feed.stop()

    async def load(self) -> dict[str, Any]:
        async with self._lock, IconaConnection(self.host, self.port) as c:
            await c.authenticate(self.token)
            conf = await c.config()
        vip = conf.get("vip")
        if not vip:
            raise IntegrationError("Comelit: Konfiguration ohne Türen erhalten")
        self._vip = vip
        params = vip.get("user-parameters", {})
        self._items = {}
        for kind in ("opendoor", "actuator", "entrance"):
            for item in params.get(f"{kind}-address-book", []):
                self._items[f"{kind}-{item.get('id', item.get('name'))}"] = (kind, item)
        return conf

    async def devices(self) -> list[Device]:
        await self.load()
        out = [Device(f"comelit:{nid}", self.key, nid, item.get("name") or "Tür", DOOR, self.room, True, {OPEN},
                      {"door_type": "Tor/Aktor" if kind == "actuator" else "Tür"})
               for nid, (kind, item) in self._items.items() if kind != "entrance"]
        if self.camera_enabled and _video_available():
            for nid, (kind, item) in self._items.items():
                if kind == "entrance":
                    cam_id = nid.replace("entrance-", "camera-")
                    feed = self._feeds.get(cam_id)
                    state = {"live": bool(feed and feed.running), "error": feed.error if feed else None,
                             "entrance": item.get("apt-address")}
                    out.append(Device(f"comelit:{cam_id}", self.key, cam_id, f"Kamera {item.get('name') or 'Eingang'}",
                                      CAMERA, self.room, True, {VIDEO}, state, model="Comelit-Außenstation"))
        return out

    def camera(self, native_id: str):
        """Bildquelle (CameraFeed) einer Außenstation."""
        from .comelit_video import CameraFeed  # noqa: PLC0415

        if native_id not in self._feeds:
            item = self._items.get(native_id.replace("camera-", "entrance-"))
            if item is None:
                raise IntegrationError("Comelit: diese Kamera gibt es nicht")
            self._feeds[native_id] = CameraFeed(self.host, self.token, str(item[1]["apt-address"]), self.port)
        return self._feeds[native_id]

    async def scenes(self) -> list[Scene]:
        return []

    async def set(self, device: Device, changes: dict[str, Any]) -> None:
        raise IntegrationError("Türöffner kennen nur „Öffnen“")

    async def action(self, device: Device, action: str, params: dict[str, Any]) -> None:
        if action != "open":
            raise IntegrationError("Türöffner kennen nur „Öffnen“")
        if self._vip is None or device.native_id not in self._items:
            await self.load()
        kind, item = self._items[device.native_id]
        assert self._vip is not None
        async with self._lock, IconaConnection(self.host, self.port) as c:
            await c.authenticate(self.token)
            if kind == "actuator":
                await c.open_actuator(self._vip, item)
            else:
                await c.open_door(self._vip, item, self.short_frame)

    async def run_scene(self, native_id: str) -> None:
        raise IntegrationError("Comelit hat keine Szenen")


def _video_available() -> bool:
    try:
        import av  # noqa: F401, PLC0415
    except ImportError:
        return False
    return True
