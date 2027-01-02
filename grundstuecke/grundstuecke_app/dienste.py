"""Abfragen der amtlichen Geodienste (LGL, LUBW, UBA, Denkmalpflege, Geoportal Raumordnung) und der Adresssuche.

Alle Geometrien kommen als WGS84 (Länge, Breite) herein und werden mit `Ebene` in ein lokales
Meter-Raster umgerechnet; auf den hier üblichen Entfernungen (< 5 km) ist das genau genug.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
import time
import xml.etree.ElementTree as ET

import aiohttp
from shapely import transform
from shapely.geometry import Polygon, shape
from shapely.ops import unary_union

ALKIS = "https://owsproxy.lgl-bw.de/owsproxy/wfs/WFS_LGL-BW_ALKIS"
ATKIS = "https://owsproxy.lgl-bw.de/owsproxy/wfs/WFS_LGL-BW_ATKIS_Basis-DLM"
LUBW = "https://rips-gdi.lubw.baden-wuerttemberg.de/arcgis/rest/services/"
UBA = "https://datahub.uba.de/server/rest/services/VeLa/LK/MapServer/"
BAUDENKMAL = "https://owsproxy.lgl-bw.de/owsproxy/wfs/WFS_LAD_Kulturdenkmale_Bau_Kunstdenkmalpflege"
ARCHAEOLOGIE = "https://owsproxy.lgl-bw.de/owsproxy/wfs/WFS_LAD_Archaeologische_Kulturdenkmale_BW"
RAUM = "https://www.geoportal-raumordnung-bw.de/ows/services/"
FNP = RAUM + "org.1.893a6cec-c94d-46bc-8b73-f46e29232f43_wfs"
BPL = RAUM + "org.1.89ce64b3-5e63-440c-ae65-cbbe2f7a08c0_wfs"
REGIONALPLAN = RAUM + "org.1.09570b44-6616-4482-8680-90743239483d_wfs"
NOMINATIM = "https://nominatim.openstreetmap.org/"

GML = "{http://www.opengis.net/gml/3.2}"
WFS = "{http://www.opengis.net/wfs/2.0}"
AGENT = "grundstuecke-app/0.1 (private Nutzung)"


class DienstFehler(Exception):
    """Ein Kartendienst hat nicht oder nicht vollständig geantwortet."""


class Ebene:
    """Lokale Ebene in Metern um einen Bezugspunkt."""

    def __init__(self, lon: float, lat: float):
        self.lon, self.lat = lon, lat
        phi = math.radians(lat)
        self.my = 111132.92 - 559.82 * math.cos(2 * phi) + 1.175 * math.cos(4 * phi)
        self.mx = 111412.84 * math.cos(phi) - 93.5 * math.cos(3 * phi)

    def hin(self, geom):
        return transform(geom, lambda p: (p - (self.lon, self.lat)) * (self.mx, self.my))

    def zurueck(self, geom):
        return transform(geom, lambda p: p / (self.mx, self.my) + (self.lon, self.lat))

    def bbox(self, geom_m, rand: float) -> tuple[float, float, float, float]:
        """Rechteck (West, Süd, Ost, Nord) in Grad um eine Geometrie in Metern."""
        x0, y0, x1, y1 = geom_m.bounds
        return ((x0 - rand) / self.mx + self.lon, (y0 - rand) / self.my + self.lat,
                (x1 + rand) / self.mx + self.lon, (y1 + rand) / self.my + self.lat)


def _bbox(b) -> str:
    w, s, o, n = b
    return f"{s:.7f},{w:.7f},{n:.7f},{o:.7f},urn:ogc:def:crs:EPSG::4326"


def gml_features(text: str) -> list[dict]:
    """GML 3.2 (EPSG:4326, Reihenfolge Breite/Länge) → Liste mit `properties` und Shapely-`geom`."""
    root = ET.fromstring(text)
    if root.tag != WFS + "FeatureCollection":
        raise DienstFehler("Dienst meldet einen Fehler")
    out = []
    for member in root.iter(WFS + "member"):
        for feat in member:
            props, polys = {}, []
            for child in feat:
                if len(child) == 0:
                    props[child.tag.split("}")[-1]] = (child.text or "").strip()
            # PolygonPatch (Surface/MultiSurface) und Polygon kommen beide vor
            for teil in [*feat.iter(GML + "PolygonPatch"), *feat.iter(GML + "Polygon")]:
                aussen, innen = None, []
                for art in ("exterior", "interior"):
                    for ring in teil.iter(GML + art):
                        zahlen = [float(v) for p in ring.iter(GML + "posList") for v in (p.text or "").split()]
                        punkte = [(zahlen[i + 1], zahlen[i]) for i in range(0, len(zahlen) - 1, 2)]
                        if len(punkte) < 4:
                            continue
                        if art == "exterior":
                            aussen = punkte
                        else:
                            innen.append(punkte)
                if aussen:
                    polys.append(Polygon(aussen, innen).buffer(0))
            if polys:
                out.append({"properties": props, "geom": unary_union(polys)})
    return out


class Dienste:
    def __init__(self, session: aiohttp.ClientSession):
        self.session = session
        self._cache: dict[str, tuple[float, object]] = {}
        self._grenze = asyncio.Semaphore(8)     # die amtlichen Server nicht überlasten
        self._nominatim = asyncio.Lock()
        self._nominatim_zuletzt = 0.0

    async def _text(self, url: str, params: dict, *, post: bool = False, haltbar: float = 3600) -> str:
        key = url + json.dumps(params, sort_keys=True)
        hit = self._cache.get(key)
        if hit and hit[0] > time.monotonic():
            return hit[1]
        async with self._grenze:
            for versuch in (1, 2):
                try:
                    kw = {"data": params} if post else {"params": params}
                    async with self.session.request("POST" if post else "GET", url, **kw,
                                                    headers={"User-Agent": AGENT},
                                                    timeout=aiohttp.ClientTimeout(total=25)) as r:
                        if r.status != 200:
                            raise DienstFehler(f"HTTP {r.status}")
                        text = await r.text()
                        break
                except (aiohttp.ClientError, asyncio.TimeoutError, DienstFehler, UnicodeDecodeError) as e:
                    if versuch == 2:
                        raise DienstFehler(str(e) or "keine Antwort") from e
                    await asyncio.sleep(0.5)
        if len(self._cache) > 300:
            self._cache.clear()
        self._cache[key] = (time.monotonic() + haltbar, text)
        return text

    def _verwerfen(self, url: str, params: dict) -> None:
        """Fehlermeldungen mit Status 200 nicht im Zwischenspeicher behalten."""
        self._cache.pop(url + json.dumps(params, sort_keys=True), None)

    async def lgl(self, url: str, typ: str, bbox, *, cql: str = "", anzahl: int = 5000) -> list[dict]:
        params = {"service": "WFS", "version": "2.0.0", "request": "GetFeature", "typeNames": ("" if "_LAD_" in url else "nora:") + typ,
                  "outputFormat": "application/json", "srsName": "EPSG:4326", "count": str(anzahl)}
        if cql:
            w, s, o, n = bbox
            params["cql_filter"] = f"{cql} AND BBOX(geom,{w:.7f},{s:.7f},{o:.7f},{n:.7f},'EPSG:4326')"
        else:
            params["bbox"] = _bbox(bbox)
        try:
            features = json.loads(await self._text(url, params))["features"]
        except (ValueError, KeyError, TypeError) as e:
            self._verwerfen(url, params)
            raise DienstFehler("unerwartete Antwort") from e
        if len(features) >= anzahl:
            raise DienstFehler("zu viele Objekte – bitte weiter hineinzoomen")
        return [{"properties": f["properties"], "geom": shape(f["geometry"])} for f in features if f.get("geometry")]

    async def raumordnung(self, url: str, typ: str, bbox, anzahl: int = 1000) -> list[dict]:
        params = {"service": "WFS", "version": "2.0.0", "request": "GetFeature", "typeNames": typ,
                  "srsName": "urn:ogc:def:crs:EPSG::4326", "count": str(anzahl), "bbox": _bbox(bbox)}
        try:
            features = gml_features(await self._text(url, params))
        except (ET.ParseError, ValueError, DienstFehler) as e:
            self._verwerfen(url, params)
            raise DienstFehler(str(e) or "unerwartete Antwort") from e
        if len(features) >= anzahl:
            raise DienstFehler("zu viele Objekte")
        return features

    async def lubw(self, layer: str, geom, *, umkreis: float = 0) -> list[dict]:
        return await self._arcgis(LUBW + layer, geom, umkreis)

    async def uba_laerm(self, ebene: int, geom) -> int | None:
        """Lauteste Lden-Klasse (Untergrenze in dB) der bundesweiten Lärmkartierung an einer Stelle."""
        werte = []
        for a in await self._arcgis(f"{UBA}{ebene}", geom, 0):
            treffer = re.search(r"Lden\D*(\d{2})", str(a.get("category")))
            if not treffer:
                raise DienstFehler("unbekannte Lärmklasse")
            werte.append(int(treffer[1]))
        return max(werte, default=None)

    async def _arcgis(self, layer: str, geom, umkreis: float) -> list[dict]:
        """Attribute aller Objekte, die eine WGS84-Geometrie schneiden (optional mit Umkreis)."""
        if geom.geom_type == "Point":
            g, art = f"{geom.x:.7f},{geom.y:.7f}", "esriGeometryPoint"
        else:
            teile = geom.geoms if geom.geom_type == "MultiPolygon" else [geom]
            ringe = [[[round(x, 7), round(y, 7)] for x, y, *_ in t.exterior.coords] for t in teile]
            g, art = json.dumps({"rings": ringe, "spatialReference": {"wkid": 4326}}), "esriGeometryPolygon"
        params = {"where": "1=1", "geometry": g, "geometryType": art, "inSR": "4326", "outFields": "*",
                  "spatialRel": "esriSpatialRelIntersects", "returnGeometry": "false", "f": "json"}
        if umkreis:
            params |= {"distance": str(umkreis), "units": "esriSRUnit_Meter"}
        url = f"{layer}/query"
        try:
            daten = json.loads(await self._text(url, params, post=True))
            return [f["attributes"] for f in daten["features"]]
        except (ValueError, KeyError, TypeError) as e:
            self._verwerfen(url, params)
            raise DienstFehler("unerwartete Antwort") from e

    async def adresse(self, text: str) -> list[dict]:
        params = {"q": text, "format": "jsonv2", "limit": "6", "countrycodes": "de", "bounded": "1",
                  "viewbox": "7.5,49.8,10.5,47.5", "accept-language": "de"}
        try:
            return [{"name": d["display_name"], "lat": float(d["lat"]), "lon": float(d["lon"])}
                    for d in await self._osm("search", params)]
        except (ValueError, KeyError, TypeError) as e:
            raise DienstFehler("unerwartete Antwort der Adresssuche") from e

    async def adresse_bei(self, lon: float, lat: float) -> dict:
        """Straße, Ortsteil und Ort an einer Stelle (für die Portalsuche)."""
        d = await self._osm("reverse", {"lat": f"{lat:.6f}", "lon": f"{lon:.6f}", "format": "jsonv2", "zoom": "18",
                                        "addressdetails": "1", "accept-language": "de"})
        a = d.get("address") if isinstance(d, dict) else None
        if not isinstance(a, dict):
            raise DienstFehler("keine Adresse gefunden")
        ort = a.get("city") or a.get("town") or a.get("village") or a.get("municipality") or ""
        teil = (a.get("suburb") or a.get("city_district") or "").removeprefix(ort + "-")
        return {"strasse": a.get("road") or "", "plz": a.get("postcode") or "", "ort": ort,
                "ortsteil": "" if teil == ort else teil}

    async def _osm(self, pfad: str, params: dict):
        async with self._nominatim:             # Nutzungsregel von OpenStreetMap: höchstens 1 Anfrage/s
            warten = 1.1 - (time.monotonic() - self._nominatim_zuletzt)
            if warten > 0:
                await asyncio.sleep(warten)
            try:
                return json.loads(await self._text(NOMINATIM + pfad, params, haltbar=86400))
            except ValueError as e:
                raise DienstFehler("unerwartete Antwort der Adresssuche") from e
            finally:
                self._nominatim_zuletzt = time.monotonic()
