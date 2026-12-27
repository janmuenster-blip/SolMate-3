"""Sonos: lokale Steuerung im Heimnetz (UPnP/SOAP auf Port 1400), ohne Cloud.

Jede Sonos-Gruppe erscheint als ein Lautsprecher (gesteuert wird immer der Gruppen-Koordinator).
Spotify: Playlists, Alben und Sender, die in der Sonos-App unter „Mein Sonos“ als Favoriten
gespeichert sind, lassen sich direkt starten.
"""

from __future__ import annotations

import asyncio
import html
import logging
import re
import socket
import xml.etree.ElementTree as ET
from typing import Any
from urllib.parse import urlparse

import aiohttp

from .model import PLAYBACK, SPEAKER, VOLUME, Device, IntegrationError, Scene

log = logging.getLogger(__name__)
NS = {
    "s": "http://schemas.xmlsoap.org/soap/envelope/",
    "didl": "urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/",
    "dc": "http://purl.org/dc/elements/1.1/",
    "upnp": "urn:schemas-upnp-org:metadata-1-0/upnp/",
    "r": "urn:schemas-rinconnetworks-com:metadata-1-0/",
}
SERVICES = {
    "AVTransport": "/MediaRenderer/AVTransport/Control",
    "RenderingControl": "/MediaRenderer/RenderingControl/Control",
    "GroupRenderingControl": "/MediaRenderer/GroupRenderingControl/Control",
    "ContentDirectory": "/MediaServer/ContentDirectory/Control",
    "ZoneGroupTopology": "/ZoneGroupTopology/Control",
}
QUEUE_SCHEMES = ("x-rincon-cpcontainer:", "x-rincon-playlist:", "file:", "x-file-cifs:")


def envelope(service: str, action: str, args: dict[str, Any]) -> str:
    body = "".join(f"<{k}>{html.escape(str(v), quote=False)}</{k}>" for k, v in args.items())
    return ('<?xml version="1.0" encoding="utf-8"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
            's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
            f'<u:{action} xmlns:u="urn:schemas-upnp-org:service:{service}:1">{body}</u:{action}></s:Body></s:Envelope>')


def parse_response(text: str) -> dict[str, str]:
    root = ET.fromstring(text)
    body = root.find("s:Body", NS)
    if body is None or not len(body):
        return {}
    return {child.tag.split("}")[-1]: (child.text or "") for child in body[0]}


def parse_topology(xml: str) -> list[dict[str, Any]]:
    """Gruppen mit Koordinator, Mitgliedern (sichtbar) und IP-Adressen."""
    root = ET.fromstring(xml)
    groups = []
    for g in root.iter("ZoneGroup"):
        coord = g.get("Coordinator")
        members = []
        for m in g.iter("ZoneGroupMember"):
            if m.get("Invisible") == "1":
                continue
            members.append({"uuid": m.get("UUID"), "name": m.get("ZoneName"),
                            "host": urlparse(m.get("Location", "")).hostname})
        lead = next((m for m in members if m["uuid"] == coord), None)
        if lead and lead["host"]:
            groups.append({"coordinator": coord, "host": lead["host"], "name": lead["name"], "members": members})
    return groups


def parse_didl(xml: str) -> list[dict[str, str | None]]:
    if not xml:
        return []
    root = ET.fromstring(xml)
    out = []
    for item in list(root):
        res = item.find("didl:res", NS)
        out.append({
            "id": item.get("id"),
            "title": item.findtext("dc:title", None, NS),
            "artist": item.findtext("dc:creator", None, NS),
            "album": item.findtext("upnp:album", None, NS),
            "art": item.findtext("upnp:albumArtURI", None, NS),
            "uri": res.text if res is not None else None,
            "meta": item.findtext("r:resMD", None, NS),
            "description": item.findtext("r:description", None, NS),
        })
    return out


async def ssdp_discover(timeout: float = 3.0) -> list[str]:
    """Sucht Sonos-Geräte per SSDP im Heimnetz und liefert ihre IP-Adressen."""
    msg = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: \"ssdp:discover\"\r\nMX: 1\r\n"
           "ST: urn:schemas-upnp-org:device:ZonePlayer:1\r\n\r\n").encode()
    found: set[str] = set()
    loop = asyncio.get_running_loop()

    class Proto(asyncio.DatagramProtocol):
        def datagram_received(self, data: bytes, addr) -> None:
            if b"Sonos" in data or b"ZonePlayer" in data:
                found.add(addr[0])

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
    sock.setblocking(False)
    transport, _ = await loop.create_datagram_endpoint(Proto, sock=sock)
    try:
        for _ in range(2):
            transport.sendto(msg, ("239.255.255.250", 1900))
            await asyncio.sleep(timeout / 2)
    finally:
        transport.close()
    return sorted(found)


class Sonos:
    key = "sonos"
    title = "Sonos"

    def __init__(self, cfg: dict[str, Any], *, session: aiohttp.ClientSession | None = None, port: int = 1400):
        self.hosts: list[str] = list(cfg.get("hosts", []))
        self.port = port
        self.poll_s = float(cfg.get("poll_s", 5))
        self.rooms: dict[str, str] = dict(cfg.get("rooms", {}))  # Sonos-Raumname → App-Raum
        self._session = session
        self._own_session = session is None
        self._favorites: list[dict[str, Any]] = []
        self._groups: dict[str, dict[str, Any]] = {}
        self._rounds = 0

    async def start(self) -> None:
        if self._session is None:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=6))
        if not self.hosts:
            self.hosts = await ssdp_discover()
            if not self.hosts:
                raise IntegrationError("Sonos: keine Lautsprecher gefunden – IP-Adresse unter [smarthome.sonos] hosts eintragen")

    async def stop(self) -> None:
        if self._own_session and self._session:
            await self._session.close()

    async def soap(self, host: str, service: str, action: str, **args: Any) -> dict[str, str]:
        assert self._session is not None
        headers = {"Content-Type": 'text/xml; charset="utf-8"',
                   "SOAPACTION": f'"urn:schemas-upnp-org:service:{service}:1#{action}"'}
        url = f"http://{host}:{self.port}{SERVICES[service]}"
        try:
            async with self._session.post(url, data=envelope(service, action, args).encode(), headers=headers) as r:
                text = await r.text()
                if r.status >= 400:
                    code = re.search(r"<errorCode>(\d+)</errorCode>", text)
                    raise IntegrationError(f"Sonos {action}: Fehler {code.group(1) if code else r.status}")
                return parse_response(text)
        except aiohttp.ClientError as err:
            raise IntegrationError(f"Sonos {host} nicht erreichbar") from err

    async def _topology(self) -> list[dict[str, Any]]:
        last: Exception | None = None
        for host in self.hosts:
            try:
                res = await self.soap(host, "ZoneGroupTopology", "GetZoneGroupState")
                return parse_topology(res.get("ZoneGroupState", ""))
            except IntegrationError as err:
                last = err
        raise last or IntegrationError("Sonos: keine Lautsprecher erreichbar")

    async def favorites(self, host: str) -> list[dict[str, Any]]:
        res = await self.soap(host, "ContentDirectory", "Browse", ObjectID="FV:2", BrowseFlag="BrowseDirectChildren",
                              Filter="*", StartingIndex=0, RequestedCount=200, SortCriteria="")
        favs = []
        for n, item in enumerate(parse_didl(res.get("Result", ""))):
            if item["uri"] is None and item["meta"] is None:
                continue
            favs.append({"id": f"fav{n}", "title": item["title"], "uri": item["uri"] or "", "meta": item["meta"] or "",
                         "source": item["description"], "art": item["art"]})
        return favs

    async def devices(self) -> list[Device]:
        groups = await self._topology()
        if groups and (not self._favorites or self._rounds % 60 == 0):
            try:
                self._favorites = await self.favorites(groups[0]["host"])
            except IntegrationError as err:
                log.info("Sonos-Favoriten nicht lesbar: %s", err)
        self._rounds += 1
        self._groups = {g["coordinator"]: g for g in groups}
        out = []
        for g in groups:
            host = g["host"]
            state: dict[str, Any] = {"favorites": [{"id": f["id"], "title": f["title"], "source": f["source"]}
                                                   for f in self._favorites],
                                     "members": [m["name"] for m in g["members"]]}
            online = True
            try:
                info = await self.soap(host, "AVTransport", "GetTransportInfo", InstanceID=0)
                state["playing"] = info.get("CurrentTransportState") in ("PLAYING", "TRANSITIONING")
                pos = await self.soap(host, "AVTransport", "GetPositionInfo", InstanceID=0)
                track = (parse_didl(pos.get("TrackMetaData", "")) or [{}])[0] if pos.get("TrackMetaData", "").startswith("<") else {}
                title = track.get("title")
                if track.get("meta") is None and (track.get("description") or "").startswith("Radio"):
                    title = track.get("description")
                state.update(title=title, artist=track.get("artist"), album=track.get("album"))
                vol_svc, prefix = ("GroupRenderingControl", "Group") if len(g["members"]) > 1 else ("RenderingControl", "")
                args = {"InstanceID": 0} if prefix else {"InstanceID": 0, "Channel": "Master"}
                vol = await self.soap(host, vol_svc, f"Get{prefix}Volume", **args)
                state["volume"] = int(vol.get("CurrentVolume", 0))
                mute = await self.soap(host, vol_svc, f"Get{prefix}Mute", **args)
                state["muted"] = mute.get("CurrentMute") == "1"
            except IntegrationError:
                online = False
            names = [m["name"] for m in g["members"]]
            name = g["name"] if len(names) == 1 else f"{g['name']} + {len(names) - 1}"
            out.append(Device(f"sonos:{g['coordinator']}", self.key, g["coordinator"], name, SPEAKER,
                              self.rooms.get(g["name"], g["name"]), online, {VOLUME, PLAYBACK}, state, model="Sonos"))
        return out

    async def scenes(self) -> list[Scene]:
        return []

    def _host(self, device: Device) -> str:
        g = self._groups.get(device.native_id)
        if not g:
            raise IntegrationError("Sonos-Gruppe nicht mehr vorhanden")
        return g["host"]

    async def set(self, device: Device, changes: dict[str, Any]) -> None:
        host = self._host(device)
        group = len(self._groups[device.native_id]["members"]) > 1
        svc, prefix = ("GroupRenderingControl", "Group") if group else ("RenderingControl", "")
        args = {"InstanceID": 0} if group else {"InstanceID": 0, "Channel": "Master"}
        if "volume" in changes:
            await self.soap(host, svc, f"Set{prefix}Volume", **args, **{f"Desired{'' if group else ''}Volume": int(changes["volume"])})
        if "muted" in changes:
            await self.soap(host, svc, f"Set{prefix}Mute", **args, DesiredMute=1 if changes["muted"] else 0)
        if "playing" in changes:
            if changes["playing"]:
                try:
                    await self.soap(host, "AVTransport", "Play", InstanceID=0, Speed=1)
                except IntegrationError as err:
                    if "701" in str(err):  # nichts geladen (leere Warteschlange, keine Quelle)
                        raise IntegrationError(f"{device.name}: nichts zum Abspielen – bitte einen Favoriten wählen") from err
                    raise
            else:
                await self.soap(host, "AVTransport", "Pause", InstanceID=0)

    async def action(self, device: Device, action: str, params: dict[str, Any]) -> None:
        host = self._host(device)
        if action == "next":
            await self.soap(host, "AVTransport", "Next", InstanceID=0)
        elif action == "previous":
            await self.soap(host, "AVTransport", "Previous", InstanceID=0)
        elif action == "favorite":
            fav = next((f for f in self._favorites if f["id"] == params.get("favorite") or f["title"] == params.get("favorite")), None)
            if fav is None:
                raise IntegrationError("Sonos-Favorit nicht gefunden")
            await self.play_favorite(host, device.native_id, fav)
        elif action == "join":
            target = str(params.get("to", "")).removeprefix("sonos:")
            if target not in self._groups:
                raise IntegrationError("Ziel-Gruppe nicht gefunden")
            await self.soap(host, "AVTransport", "SetAVTransportURI", InstanceID=0, CurrentURI=f"x-rincon:{target}",
                            CurrentURIMetaData="")
        elif action == "unjoin":
            await self.soap(host, "AVTransport", "BecomeCoordinatorOfStandaloneGroup", InstanceID=0)
        else:
            raise IntegrationError(f"Sonos: unbekannte Aktion {action!r}")

    async def play_favorite(self, host: str, coordinator: str, fav: dict[str, Any]) -> None:
        uri, meta = fav["uri"], fav["meta"]
        if uri.startswith(QUEUE_SCHEMES) or not uri:
            # Playlists/Alben (z. B. Spotify) kommen in die Warteschlange
            await self.soap(host, "AVTransport", "RemoveAllTracksFromQueue", InstanceID=0)
            await self.soap(host, "AVTransport", "AddURIToQueue", InstanceID=0, EnqueuedURI=uri,
                            EnqueuedURIMetaData=meta, DesiredFirstTrackNumberEnqueued=0, EnqueueAsNext=0)
            await self.soap(host, "AVTransport", "SetAVTransportURI", InstanceID=0,
                            CurrentURI=f"x-rincon-queue:{coordinator}#0", CurrentURIMetaData="")
        else:
            # Radiosender und Einzeltitel direkt abspielen
            await self.soap(host, "AVTransport", "SetAVTransportURI", InstanceID=0, CurrentURI=uri, CurrentURIMetaData=meta)
        await self.soap(host, "AVTransport", "Play", InstanceID=0, Speed=1)

    async def run_scene(self, native_id: str) -> None:
        raise IntegrationError("Sonos hat keine Szenen")
