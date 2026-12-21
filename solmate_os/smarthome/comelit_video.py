"""Kamerabild der Comelit-Außenstation über den Comelit-Hub (ICONA, Port 64100).

Der Ablauf ist aus einem Mitschnitt der Comelit-App nachgebaut (nicht offiziell dokumentiert):

1. Anmelden (UAUT), Konfiguration holen (UCFG), Kanal CTPP für die eigene Adresse öffnen.
2. Über CTPP die Außenstation „anrufen“ (Selbsteinschaltung der Kamera), Kanal UDPM öffnen.
3. Nach der Antwort zwei RTPC-Kanäle öffnen (Audio, Video) und das Video anfordern (800×480, 25 fps).
4. Der Hub schickt das Video als RTP mit H.264 – entweder im TCP-Kanal des Videos oder per UDP
   (8 Byte ICONA-Kopf + RTP). Beides wird angenommen.
5. Auflegen: Kanäle schließen, Ende-Nachricht über CTPP.

CTPP-Nachrichten: ``[flags, 0x18, Anruf-ID(2), eigene Nr, Nr der Gegenseite, Länge (BE, 2)] + Nutzdaten``,
auf 4 Byte aufgefüllt, dann ``ff ff ff ff`` + Absender + Empfänger (nullterminiert, auf gerade Länge).
Flags: 0x80 = neuer Dialog, 0x40 = mit Inhalt (muss quittiert werden), 0x20 = Ende, 0x00 = Quittung.
Die Tür wird hier nie geöffnet.

Dekodiert wird mit PyAV (``pip install ".[camera]"``); die Bilder kommen als JPEG heraus.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import socket
import struct
import time
from collections.abc import AsyncIterator
from fractions import Fraction
from typing import Any

from .model import IntegrationError

log = logging.getLogger(__name__)

PORT = 64100
ABCD, END = 0xABCD, 0x01EF
SC = b"\x00\x00\x00\x01"
JPEG_FPS = 8            # so viele Bilder pro Sekunde gehen an die App
MAX_CALL_S = 170        # die Außenstation nach spätestens so vielen Sekunden neu anrufen
IDLE_STOP_S = 4         # ohne Zuschauer so lange weiterlaufen lassen (kurzes Neuladen)


# --- Paketbau ------------------------------------------------------------------------------------

def addr(text: str) -> bytes:
    """Adresse nullterminiert, auf gerade Länge aufgefüllt."""
    b = text.encode("latin-1") + b"\0"
    return b + b"\0" if len(b) % 2 else b


def frame(rid: int, body: bytes) -> bytes:
    return b"\x00\x06" + struct.pack("<HI", len(body), rid) + body


def open_channel_packet(name: str, cid: int, flag: int = 0, extra: str | None = None) -> bytes:
    body = struct.pack("<HH", ABCD, 1) + struct.pack("<I", len(name) + 3) + name.encode() + struct.pack("<H", cid)
    body += bytes([flag])
    if extra is not None:
        body += b"\0" + struct.pack("<I", len(extra) + 1) + extra.encode() + b"\0"
    return frame(0, body)


def close_channel_packet(cid: int) -> bytes:
    return frame(0, struct.pack("<HHI", END, 3, 2) + struct.pack("<H", cid))


def ctpp_message(flags: int, call_id: bytes, own: int, peer: int, payload: bytes, sender: str, receiver: str) -> bytes:
    body = bytes([flags, 0x18]) + call_id + bytes([own & 0xFF, peer & 0xFF]) + struct.pack(">H", len(payload)) + payload
    body += b"\0" * (-len(body) % 4)
    return body + b"\xff\xff\xff\xff" + addr(sender) + addr(receiver)


def parse_ctpp(body: bytes) -> dict[str, Any] | None:
    if len(body) < 8 or body[1] != 0x18:
        return None
    size = struct.unpack_from(">H", body, 6)[0]
    return {"flags": body[0], "call_id": bytes([body[2] & 0x7F, body[3]]), "own": body[4], "peer": body[5],
            "payload": body[8:8 + size]}


def depacketize(rtp: bytes) -> bytes:
    """RTP (H.264, RFC 6184) → Annex-B-Bytes."""
    if len(rtp) < 13 or rtp[0] >> 6 != 2:
        return b""
    off = 12 + 4 * (rtp[0] & 0x0F)
    if rtp[0] & 0x10:
        off += 4 + 4 * struct.unpack_from(">H", rtp, off + 2)[0]
    pl = rtp[off:]
    if not pl:
        return b""
    nal = pl[0] & 0x1F
    if 1 <= nal <= 23:
        return SC + pl
    if nal == 24:  # STAP-A
        out, i = b"", 1
        while i + 2 <= len(pl):
            n = struct.unpack_from(">H", pl, i)[0]
            out += SC + pl[i + 2:i + 2 + n]
            i += 2 + n
        return out
    if nal == 28 and len(pl) > 2:  # FU-A
        if pl[1] & 0x80:
            return SC + bytes([(pl[0] & 0xE0) | (pl[1] & 0x1F)]) + pl[2:]
        return pl[2:]
    return b""


# --- Dekodieren ----------------------------------------------------------------------------------

class JpegDecoder:
    """H.264 (Annex B) → JPEG. Halbbilder (640×240) werden auf doppelte Höhe gebracht."""

    def __init__(self) -> None:
        try:
            import av  # noqa: PLC0415
        except ImportError as err:
            raise IntegrationError('Kamerabild: PyAV fehlt – pip install ".[camera]"') from err
        self.av = av
        self.dec = av.CodecContext.create("h264", "r")
        self.enc = None

    def feed(self, data: bytes, want_jpeg: bool) -> list[bytes]:
        out = []
        for packet in self.dec.parse(data):
            try:
                frames = self.dec.decode(packet)
            except self.av.error.FFmpegError:
                continue
            for f in frames:
                if want_jpeg:
                    out.append(self._jpeg(f))
                    want_jpeg = False  # höchstens ein JPEG pro Aufruf
        return out

    def _jpeg(self, f) -> bytes:
        w, h = f.width, f.height
        if h * 2 <= w:  # Halbbild
            h *= 2
        if self.enc is None or self.enc.width != w or self.enc.height != h:
            self.enc = self.av.CodecContext.create("mjpeg", "w")
            self.enc.width, self.enc.height = w, h
            self.enc.pix_fmt = "yuvj420p"
            self.enc.time_base = Fraction(1, 25)
            self.enc.bit_rate = 4_000_000
        img = f.reformat(width=w, height=h, format="yuvj420p")
        return b"".join(bytes(p) for p in self.enc.encode(img))


# --- Sitzung mit dem Hub -------------------------------------------------------------------------

class VideoCall:
    """Eine Kamera-Sitzung: anrufen, Video empfangen, auflegen."""

    def __init__(self, host: str, token: str, entrance: str, port: int = PORT, timeout: float = 6.0):
        self.host, self.port, self.token, self.entrance, self.timeout = host, port, token, entrance, timeout
        base = random.randint(0x1000, 0x7000)
        self.ids = {n: base + i for i, n in enumerate(("UAUT", "UCFG", "CTPP", "UDPM", "AUDIO", "VIDEO"))}
        self.reader: asyncio.StreamReader | None = None
        self.writer: asyncio.StreamWriter | None = None
        self.frames: asyncio.Queue = asyncio.Queue()
        self.rtp: asyncio.Queue = asyncio.Queue(maxsize=4000)
        self.me = ""
        self.apt = ""
        self.sock: socket.socket | None = None
        self.call_id = bytes([random.randint(0x10, 0x7F), random.randint(0, 255)])
        self.own, self.peer = random.randint(0x10, 0xE0), random.randint(0x10, 0xE0)
        self._tasks: list[asyncio.Task] = []
        self.closed = asyncio.Event()
        self._pending: list[tuple[int, bytes]] = []

    # Grundfunktionen
    def _send(self, data: bytes) -> None:
        assert self.writer is not None
        if log.isEnabledFor(logging.DEBUG) and b"user-token" not in data:
            log.debug("ich → rid=%#x %s", struct.unpack_from("<I", data, 4)[0], data[8:56].hex(" "))
        self.writer.write(data)

    async def _next(self, timeout: float | None = None) -> tuple[int, bytes]:
        if self._pending:
            return self._pending.pop(0)
        rid, body = await asyncio.wait_for(self.frames.get(), timeout or self.timeout)
        if rid is None:
            raise IntegrationError("Comelit: Verbindung zum Hub abgebrochen")
        return rid, body

    async def _reader(self) -> None:
        assert self.reader is not None
        try:
            while True:
                head = await self.reader.readexactly(8)
                size, rid = struct.unpack_from("<HI", head, 2)
                body = await self.reader.readexactly(size)
                if rid == self.ids["VIDEO"] and body[:1] and body[0] >> 6 == 2:
                    self._put_rtp(body)
                else:
                    if log.isEnabledFor(logging.DEBUG):
                        log.debug("Hub → rid=%#x %s", rid, body[:48].hex(" "))
                    await self.frames.put((rid, body))
        except (asyncio.IncompleteReadError, OSError, asyncio.CancelledError):
            pass
        finally:
            self.closed.set()
            await self.frames.put((None, b""))

    def _put_rtp(self, rtp: bytes) -> None:
        try:
            self.rtp.put_nowait(rtp)
        except asyncio.QueueFull:
            pass

    async def _open(self, name: str, key: str, flag: int = 0, extra: str | None = None) -> bytes:
        cid = self.ids[key]
        self._send(open_channel_packet(name, cid, flag, extra))
        held: list[tuple[int, bytes]] = []
        try:
            while True:
                rid, body = await self._next()
                if (rid == 0 and body[:4] == b"\xcd\xab\x02\x00" and len(body) >= 10
                        and struct.unpack_from("<H", body, 8)[0] == cid):
                    return body
                held.append((rid, body))  # gehört zum Gespräch, später auswerten
        finally:
            self._pending[:0] = held

    async def _json(self, key: str, payload: dict[str, Any]) -> dict[str, Any]:
        cid = self.ids[key]
        self._send(frame(cid, json.dumps(payload, separators=(",", ":")).encode()))
        while True:
            rid, body = await self._next()
            if rid == cid and body[:1] == b"{":
                return json.loads(body)

    def _ctpp(self, flags: int, payload: bytes = b"", *, receiver: str | None = None, call_id: bytes | None = None,
              own: int | None = None, peer: int | None = None) -> None:
        msg = ctpp_message(flags, call_id or self.call_id, self.own if own is None else own,
                           self.peer if peer is None else peer, payload, self.me, receiver or self.entrance)
        self._send(frame(self.ids["CTPP"], msg))

    def _ack(self, m: dict[str, Any], receiver: str | None = None, flags: int = 0x00) -> None:
        self._ctpp(flags, b"", receiver=receiver, call_id=m["call_id"], own=m["peer"], peer=m["own"] + 1)

    # Ablauf
    async def start(self) -> None:
        try:
            self.reader, self.writer = await asyncio.wait_for(asyncio.open_connection(self.host, self.port), self.timeout)
        except (OSError, asyncio.TimeoutError) as err:
            raise IntegrationError(f"Comelit-Hub {self.host}:{self.port} nicht erreichbar") from err
        self._tasks.append(asyncio.create_task(self._reader(), name="comelit-video-reader"))
        await self._open("UAUT", "UAUT")
        r = await self._json("UAUT", {"message": "access", "user-token": self.token, "message-type": "request", "message-id": 2})
        if r.get("response-code") != 200:
            raise IntegrationError(f"Comelit: Token abgelehnt (Code {r.get('response-code')})")
        await self._open("UCFG", "UCFG")
        conf = await self._json("UCFG", {"message": "get-configuration", "addressbooks": "none",
                                         "message-type": "request", "message-id": 3})
        vip = conf.get("vip") or {}
        self.apt = str(vip.get("apt-address", ""))
        self.me = f"{self.apt}{vip.get('apt-subaddress', '')}"
        if not self.apt:
            raise IntegrationError("Comelit: Konfiguration ohne eigene Adresse")
        await self._open("CTPP", "CTPP", 0, extra=self.me)
        await self._register()
        await self._call()

    async def _register(self) -> None:
        """Bei der eigenen Wohnungsadresse anmelden – so macht es die App vor jedem Anruf."""
        cid, own, peer = bytes([random.randint(0x10, 0x7F), random.randint(0, 255)]), random.randint(0, 255), random.randint(0, 255)
        payload = b"\x00\x40" + bytes([random.randint(0, 255), 0x18]) + addr(self.me) + b"\x10\x0e\x00"
        self._ctpp(0xC0, payload, receiver=self.apt, call_id=cid, own=own, peer=peer)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            try:
                rid, body = await self._next(max(0.1, deadline - time.monotonic()))
            except asyncio.TimeoutError:
                return
            m = parse_ctpp(body) if rid == self.ids["CTPP"] else None
            if m and m["flags"] & 0x40:
                self._ack(m, receiver=self.apt)
                self._ack(m, receiver=self.apt, flags=0x20)
                return

    async def _call(self) -> None:
        payload = b"\x00\x01" + addr(self.me) + addr(self.entrance) + b"\x01\x20" + os.urandom(4) + addr(self.me) + b"II"
        self._ctpp(0xC0, payload)
        udpm = await self._open("UDPM", "UDPM", 1)
        self.udp_token = udpm[-2:]
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("0.0.0.0", 0))
        self.sock.setblocking(False)
        self._udp_count = random.randint(0, 200)
        self._udp_flag = 0
        loop = asyncio.get_running_loop()
        loop.add_reader(self.sock.fileno(), self._udp_read)
        self._udp_ping()
        self._udp_ping()
        self._tasks.append(asyncio.create_task(self._dialog(), name="comelit-video-dialog"))

    def _udp_ping(self) -> None:
        if self.sock is None:
            return
        self._udp_count = (self._udp_count + 1) & 0xFF
        p = self.udp_token + bytes([0, self._udp_count, self._udp_flag, 0x80])
        msg = b"\x00\x06" + struct.pack("<H", len(p)) + struct.pack("<H", self.ids["UDPM"]) + b"\0\0" + p
        try:
            self.sock.sendto(msg, (self.host, self.port))
        except OSError:
            pass

    def _udp_read(self) -> None:
        assert self.sock is not None
        try:
            while True:
                d, _ = self.sock.recvfrom(65535)
                if len(d) > 20 and d[8] >> 6 == 2:
                    self._put_rtp(d[8:])
                elif len(d) >= 12 and d[8:10] == self.udp_token:
                    self._udp_flag = 1
        except (BlockingIOError, OSError):
            pass

    async def _dialog(self) -> None:
        """CTPP-Gespräch führen: quittieren, Medien aushandeln, Hub-Kanäle bestätigen, UDP wach halten."""
        sent_info = sent_media = sent_video = False
        last_ping = time.monotonic()
        try:
            while not self.closed.is_set():
                if time.monotonic() - last_ping > 5:
                    self._udp_ping()
                    last_ping = time.monotonic()
                try:
                    rid, body = await self._next(1.0)
                except asyncio.TimeoutError:
                    continue
                if rid == 0 and body[:2] == b"\xcd\xab" and len(body) >= 14 and body[2] == 1:
                    # Hub öffnet einen Kanal zu uns (RTPC) → bestätigen
                    cid = struct.unpack_from("<H", body, 12)[0]
                    self._send(frame(0, b"\xcd\xab\x02\x00\x04\x00\x00\x00" + struct.pack("<H", cid) + b"\0\0"))
                    continue
                if rid == 0 and body[:2] == b"\xef\x01" and len(body) >= 10 and body[2] == 3:
                    cid = struct.unpack_from("<H", body, 8)[0]
                    self._send(frame(0, b"\xef\x01\x04\x00\x04\x00\x00\x00" + struct.pack("<H", cid) + b"\0\0"))
                    continue
                m = parse_ctpp(body) if rid == self.ids["CTPP"] else None
                if not m:
                    continue
                if m["flags"] & 0xC0:  # Nachricht der Außenstation
                    self.own, self.peer = m["peer"], (m["own"] + 1) & 0xFF
                    self._ack(m)
                    if m["flags"] & 0x20 and m["payload"][:2] == b"\x00\x11":
                        log.info("Comelit-Kamera: Außenstation hat aufgelegt")
                        break
                    if m["payload"][:2] == b"\x00\x0c" and not sent_media:
                        sent_media = True
                        await self._open("RTPC", "AUDIO", 1)
                        await self._open("RTPC", "VIDEO", 1)
                        self._ctpp(0x40, b"\x00\x11\x18\x02\x00\x00\x00\x00" + struct.pack("<H", self.ids["AUDIO"]))
                elif m["flags"] & 0x20 and not m["payload"]:
                    log.info("Comelit-Kamera: Gespräch beendet")
                    break
                else:  # Quittung auf unsere Nachricht
                    self.own = m["peer"]
                    if not sent_info:
                        sent_info = True
                        self._ctpp(0x40, b"\x00\x03\x49\x00\x27\x00\x00\x00")
                    elif sent_media and not sent_video:
                        sent_video = True
                        self._ctpp(0x40, b"\x00\x11\x14\x32\x00\x00\x00\x00" + struct.pack("<H", self.ids["VIDEO"])
                                   + b"\xff\xff\xe8\x03\x00\x00\x20\x03\xe0\x01\x20\x03\xe0\x01\x19\x00")
        except IntegrationError:
            pass
        finally:
            self.closed.set()

    async def stop(self) -> None:
        if self.writer is not None and not self.writer.is_closing():
            try:
                self._send(close_channel_packet(self.ids["AUDIO"]))
                self._send(close_channel_packet(self.ids["VIDEO"]))
                self._ctpp(0x40, b"\x00\x0e\x00")
                await self.writer.drain()
                await asyncio.sleep(0.3)
                self._send(close_channel_packet(self.ids["UDPM"]))
                self._send(close_channel_packet(self.ids["CTPP"]))
                await self.writer.drain()
                await asyncio.sleep(0.2)
            except (OSError, AssertionError):
                pass
        if self.sock is not None:
            try:
                asyncio.get_running_loop().remove_reader(self.sock.fileno())
            except (ValueError, RuntimeError):
                pass
            self.sock.close()
            self.sock = None
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            try:
                await t
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        if self.writer is not None:
            self.writer.close()
            try:
                await self.writer.wait_closed()
            except OSError:
                pass


# --- Bildquelle für die App ----------------------------------------------------------------------

class CameraFeed:
    """Liefert JPEG-Bilder der Außenstation. Ruft nur an, solange jemand zuschaut (oder ein Standbild will)."""

    def __init__(self, host: str, token: str, entrance: str, port: int = PORT):
        self.host, self.token, self.entrance, self.port = host, token, entrance, port
        self.latest: bytes | None = None
        self.latest_t = 0.0
        self.error: str | None = None
        self._cond = asyncio.Condition()
        self._viewers = 0
        self._task: asyncio.Task | None = None
        self._idle_since: float | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def _ensure(self) -> None:
        if not self.running:
            self.error = None
            self._task = asyncio.create_task(self._run(), name="comelit-camera")

    async def _publish(self, jpeg: bytes | None) -> None:
        async with self._cond:
            if jpeg is not None:
                self.latest, self.latest_t = jpeg, time.monotonic()
            self._cond.notify_all()

    async def _run(self) -> None:
        failures = 0
        try:
            while True:
                decoder = JpegDecoder()  # je Anruf neu: neue SPS/PPS
                call = VideoCall(self.host, self.token, self.entrance, self.port)
                started = last_video = time.monotonic()
                got_video = False
                try:
                    await call.start()
                    log.info("Comelit-Kamera: eingeschaltet")
                    last_jpeg = 0.0
                    while not call.closed.is_set() and time.monotonic() - started < MAX_CALL_S:
                        now = time.monotonic()
                        if self._viewers == 0:
                            self._idle_since = self._idle_since or now
                            if now - self._idle_since > IDLE_STOP_S:
                                return
                        else:
                            self._idle_since = None
                        try:
                            rtp = await asyncio.wait_for(call.rtp.get(), 0.5)
                        except asyncio.TimeoutError:
                            if now - last_video > 8:
                                break  # Außenstation schickt nichts (mehr)
                            continue
                        got_video, last_video = True, time.monotonic()
                        want = last_video - last_jpeg >= 1 / JPEG_FPS
                        for jpeg in decoder.feed(depacketize(rtp), want):
                            last_jpeg = last_video
                            await self._publish(jpeg)
                finally:
                    await call.stop()
                    log.info("Comelit-Kamera: ausgeschaltet")
                if self._viewers == 0:
                    return
                if got_video:
                    failures = 0
                else:
                    failures += 1
                    if failures >= 3:
                        raise IntegrationError("Comelit-Kamera: kein Bild von der Außenstation (besetzt?)")
                    await asyncio.sleep(3)  # Außenstation war noch belegt – kurz warten, neu anrufen
        except IntegrationError as err:
            self.error = str(err)
            log.warning("%s", err)
        except Exception as err:  # noqa: BLE001
            self.error = f"Comelit-Kamera: {err}"
            log.exception("Comelit-Kamera")
        finally:
            await self._publish(None)

    async def _wait_frame(self, after: float, timeout: float) -> bytes:
        deadline = time.monotonic() + timeout
        async with self._cond:
            while self.latest is None or self.latest_t <= after:
                if not self.running and self.error:
                    raise IntegrationError(self.error)
                left = deadline - time.monotonic()
                if left <= 0:
                    raise IntegrationError(self.error or "Comelit-Kamera: kein Bild erhalten")
                try:
                    await asyncio.wait_for(self._cond.wait(), left)
                except asyncio.TimeoutError:
                    continue
            return self.latest

    async def snapshot(self, max_age_s: float = 2.0) -> bytes:
        if self.latest is not None and self.running and time.monotonic() - self.latest_t < max_age_s:
            return self.latest
        self._viewers += 1
        try:
            self._ensure()
            return await self._wait_frame(time.monotonic(), 15.0)
        finally:
            self._viewers -= 1

    async def frames(self) -> AsyncIterator[bytes]:
        """Laufende JPEG-Bilder, solange der Aufrufer liest."""
        self._viewers += 1
        try:
            self._ensure()
            t = time.monotonic() - (0.5 if self.running else 0)  # bei laufender Kamera sofort das letzte Bild
            while True:
                jpeg = await self._wait_frame(t, 15.0)
                t = self.latest_t
                yield jpeg
                if not self.running:
                    self._ensure()
        finally:
            self._viewers -= 1

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
