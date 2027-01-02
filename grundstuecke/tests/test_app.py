import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from shapely.geometry import box, shape

from grundstuecke_app import analyse, dienste, portale
from grundstuecke_app.dienste import DienstFehler, Dienste, Ebene, gml_features
from grundstuecke_app.server import create_app
from grundstuecke_app.speicher import Speicher

E0 = Ebene(9.0, 48.6)


def m(x0, y0, x1, y1):
    return E0.zurueck(box(x0, y0, x1, y1))


def flst(nr, geom, flaeche=None):
    return {"geom": geom, "properties": {"flurstueckskennzeichen": nr, "flurstueckstext": nr, "gemarkung_name": "Test",
            "gemeinde_name": "Test", "gemeinde_id": 8336087, "amtliche_flaeche": flaeche or round(E0.hin(geom).area)}}


def haus(geom, name="Wohnhaus"):
    return {"geom": geom, "properties": {"gebaeudefunktion_name": name}}


class Falsch:
    """Ersatz für die amtlichen Dienste."""
    def __init__(self):
        self.ebenen = {"v_al_flurstueck": [flst("1", m(-15, -15, 15, 15))]}
        self.lubw_treffer, self.kaputt, self.laerm = {}, set(), {}

    async def lgl(self, url, typ, bbox, **kw):
        if typ in self.kaputt:
            raise DienstFehler("kaputt")
        return self.ebenen.get(typ, [])

    async def raumordnung(self, url, typ, bbox, anzahl=0):
        return self.ebenen.get(typ, [])

    async def adresse_bei(self, lon, lat):
        return {"strasse": "Musterweg", "plz": "70597", "ort": "Stuttgart", "ortsteil": "Degerloch"}

    async def uba_laerm(self, ebene, geom):
        return self.laerm.get(ebene)

    async def lubw(self, layer, geom, *, umkreis=0):
        t = self.lubw_treffer.get(layer, [])
        return t(geom) if callable(t) else t


def test_gml_achsen_und_loch():
    text = """<wfs:FeatureCollection xmlns:wfs="http://www.opengis.net/wfs/2.0" xmlns:gml="http://www.opengis.net/gml/3.2"
      xmlns:a="x"><wfs:member><a:fnp0><a:oa_nr_t>Wohnbaufläche (W) Bestand</a:oa_nr_t><a:geom><gml:MultiSurface><gml:surfaceMember>
      <gml:Surface><gml:patches><gml:PolygonPatch><gml:exterior><gml:LinearRing><gml:posList>48 9 48 10 49 10 49 9 48 9</gml:posList>
      </gml:LinearRing></gml:exterior><gml:interior><gml:LinearRing><gml:posList>48.2 9.2 48.2 9.4 48.4 9.4 48.4 9.2 48.2 9.2
      </gml:posList></gml:LinearRing></gml:interior></gml:PolygonPatch></gml:patches></gml:Surface></gml:surfaceMember>
      </gml:MultiSurface></a:geom></a:fnp0></wfs:member></wfs:FeatureCollection>"""
    f, = gml_features(text)
    assert f["properties"]["oa_nr_t"] == "Wohnbaufläche (W) Bestand"
    assert f["geom"].bounds == (9, 48, 10, 49) and f["geom"].area == pytest.approx(0.96)
    with pytest.raises(DienstFehler):
        gml_features("<ExceptionReport/>")


def test_ebene_rechnet_in_metern():
    e = Ebene(9.0, 48.0)
    g = e.hin(shape({"type": "LineString", "coordinates": [[9, 48], [9, 48.01], [9.01, 48.01]]}))
    assert g.length == pytest.approx(1111.9 + 746.1, abs=3)
    assert e.zurueck(g).coords[2] == pytest.approx((9.01, 48.01))


def test_baulueckenfilter():
    wohnen = [{"geom": m(-500, -500, 500, 500), "properties": {"objektname": "Wohnbaufläche"}}]
    f = [flst("frei", m(0, 0, 25, 25)), flst("bebaut", m(30, 0, 55, 25)), flst("garage", m(60, 0, 85, 25)),
         flst("streifen", m(0, 40, 100, 46)), flst("klein", m(0, 60, 12, 72)), flst("aussen", m(600, 0, 625, 25))]
    g = [haus(m(35, 5, 45, 15)), haus(m(61, 1, 67, 4), "Garage")]
    out = {x["properties"]["nummer"]: x["properties"] for x in analyse._luecken(E0, f, g, wohnen, 250, 2000)}
    assert set(out) == {"frei", "garage"}
    assert out["garage"]["nebengebaeude"] and not out["frei"]["nebengebaeude"]


async def test_ausfall_wird_gemeldet_statt_gut_bewertet():
    d = Falsch()
    d.kaputt = {"v_versorgungslinie"}
    r = await analyse.analysiere(d, 9.0, 48.6)
    assert r["karten"]["strom"]["note"] is None and r["fehler"] == ["Stromleitungen"]
    assert r["karten"]["hochwasser"]["note"] == 10 and r["karten"]["radon"]["note"] == 4


async def test_hochwasser_nur_am_rand():
    d = Falsch()
    streifen = m(-15, -15, 15, -12)
    d.lubw_treffer["wms/UIS_0100000026600003/MapServer/0"] = lambda g: [{}] if g.intersects(streifen) else []
    r = await analyse.analysiere(d, 9.0, 48.6)
    assert r["karten"]["hochwasser"]["note"] == 4
    d.lubw_treffer["wms/UIS_0100000026600003/MapServer/0"] = [{}]
    assert (await analyse.analysiere(d, 9.0, 48.6))["karten"]["hochwasser"]["grenze"] == 3


async def test_ballungsraumlaerm_und_denkmal():
    d = Falsch()
    d.laerm = {4210: 65, 5110: 55}
    d.ebenen["v_bau_kunstdenkmalpflege_kulturdenkmale"] = [{"geom": m(25, 0, 30, 5), "properties": {"info": "Villa\rText"}}]
    k = (await analyse.analysiere(d, 9.0, 48.6))["karten"]
    assert k["laerm"]["note"] == 3 and "Schienenlärm ab 55" in k["laerm"]["text"]
    assert k["denkmal"]["note"] == 8 and "10 m" in k["denkmal"]["text"]
    d.ebenen["v_bau_kunstdenkmalpflege_kulturdenkmale"][0]["geom"] = m(0, 0, 5, 5)
    k = (await analyse.analysiere(d, 9.0, 48.6))["karten"]
    assert k["denkmal"]["note"] == 2 and "(Villa)" in k["denkmal"]["text"]


async def test_laermklassen_lesen(monkeypatch):
    d = Dienste(None)

    async def antwort(*_):
        return [{"category": "Lden7074"}, {"category": "LdenGreaterThan75"}]
    monkeypatch.setattr(d, "_arcgis", antwort)
    assert await d.uba_laerm(4210, None) == 75


async def test_flaechennutzungsplan_groesster_anteil_und_freileitung():
    d = Falsch()
    d.ebenen["fnp0"] = [{"geom": m(-15, -15, -10, 15), "properties": {"oa_nr_t": "gewerbliche Baufläche (G) Bestand"}},
                        {"geom": m(-10, -15, 15, 15), "properties": {"oa_nr_t": "Wohnbaufläche (W) Bestand"}}]
    d.ebenen["v_versorgungslinie"] = [{"geom": E0.zurueck(shape({"type": "LineString", "coordinates": [[75, -99], [75, 99]]})),
                                       "properties": {"klasse": "Freileitung"}}]
    k = (await analyse.analysiere(d, 9.0, 48.6))["karten"]
    assert k["bebaubarkeit"]["text"].startswith("Wohnbaufläche") and k["bebaubarkeit"]["note"] == 6
    assert k["strom"]["note"] == 4 and "60 m" in k["strom"]["text"]


async def test_abgeschnittene_und_fehlerhafte_antworten():
    antworten = {"text": '{"error": {"code": 400}}'}

    async def handler(_):
        return web.Response(text=antworten["text"])
    app = web.Application()
    app.router.add_route("*", "/q", handler)
    async with TestServer(app) as srv, aiohttp.ClientSession() as s:
        d, url = Dienste(s), str(srv.make_url("/q"))
        with pytest.raises(DienstFehler):
            await d.lgl(url, "x", (9, 48, 9.1, 48.1))
        antworten["text"] = '{"features":[{"properties":{},"geometry":{"type":"Point","coordinates":[9,48]}}]}'
        assert len(await d.lgl(url, "x", (9, 48, 9.1, 48.1))) == 1      # Fehler wurde nicht zwischengespeichert
        with pytest.raises(DienstFehler, match="zu viele"):
            await d.lgl(url, "x", (9, 48, 9.1, 48.1), anzahl=1)


@pytest.fixture
async def client():
    async with TestClient(TestServer(create_app(Speicher(":memory:"), Falsch()))) as c:
        yield c


async def test_merken_bewerten_loeschen(client):
    d = await (await client.get("/api/analyse?lon=9.0&lat=48.6")).json()
    assert d["gemerkt"] is None and d["kosten"] is None and d["angaben"]["flaeche"] == 900
    a = d["angaben"] | {"richtwert": 500, "link": "javascript:alert(1)", "auskunft": {"altlasten": "gut"}}
    r = await client.post("/api/merkliste", json={"flurstueck": d["flurstueck"], "karten": d["karten"], "angaben": a})
    assert r.status == 200
    m1, = await (await client.get("/api/merkliste")).json()
    assert m1["kosten"]["posten"][0]["betrag"] == 450_000 and m1["angaben"]["link"].startswith("https://")
    d2 = await (await client.get("/api/analyse?lon=9.0&lat=48.6")).json()
    assert d2["gemerkt"] == m1["id"] and d2["angaben"]["richtwert"] == 500 and d2["vorschlag"]["richtwert"] == 500
    assert (await client.delete(f"/api/merkliste/{m1['id']}")).status == 200
    assert await (await client.get("/api/merkliste")).json() == []
    assert (await client.delete("/api/merkliste/99")).status == 404


def test_portaladressen():
    a = {"strasse": "Epplestraße", "plz": "70567", "ort": "Stuttgart", "ortsteil": "Möhringen"}
    g = {p["key"]: p["url"] for p in portale.suchen(9.17, 48.72, a, 512, haus=False)}
    h = {p["key"]: p["url"] for p in portale.suchen(9.17, 48.72, a, 512, haus=True)}
    assert tuple(g) == portale.PORTALE
    assert g["immoscout"].endswith("/radius/grundstueck-kaufen?geocoordinates=48.72000;9.17000;1.0")
    assert g["immowelt"].endswith("/suche/stuttgart-moehringen/grundstuecke/kaufen") and "/haeuser/" in h["immowelt"]
    assert g["kleinanzeigen"].endswith("/s-grundstuecke-garten/stuttgart/m%C3%B6hringen/k0c207l9280")
    assert h["ohnemakler"].endswith("/haus-kaufen/baden-wurttemberg/stuttgart-mohringen/")
    assert "Epplestra%C3%9Fe" in g["web"] and "512" in g["web"]
    b = portale.suchen(8.87, 48.59, a | {"ort": "Herrenberg", "ortsteil": ""}, None, haus=False)
    assert b[1]["url"].endswith("/suche/herrenberg/grundstuecke/kaufen") and b[2]["url"].endswith("/herrenberg/k0c207")


async def test_inserat_und_portale(client):
    falsch = Falsch()
    falsch.ebenen["v_al_flurstueck"] = [flst("weg", m(0, 0, 300, 3), 900), flst("haus", m(0, 20, 30, 50)), flst("frei", m(50, 20, 80, 50))]
    falsch.ebenen["v_al_gebaeude"] = [haus(m(5, 25, 15, 35))]
    d = await analyse.nach_flaeche(falsch, (8.99, 48.59, 9.01, 48.61), 900)
    assert {f["properties"]["nummer"]: f["properties"]["bebaut"] for f in d["features"]} == {"haus": True, "frei": False}
    with pytest.raises(ValueError):
        await analyse.nach_flaeche(falsch, (8, 48, 9, 49), 900)
    assert (await client.get("/api/inserat?bbox=9,48.6,9.01,48.61&flaeche=abc")).status == 400
    p = await (await client.get("/api/portale?lon=9&lat=48.6&flaeche=900")).json()
    assert p["adresse"]["ortsteil"] == "Degerloch" and len(p["haus"]) == len(p["grundstueck"]) == 6
    a = await (await client.get("/api/analyse?lon=9.0&lat=48.6")).json()
    stand = {"immoscout": {"stand": "gefunden", "datum": "2027-01-02"}, "boese": {"stand": "gefunden"}, "web": {"stand": "x"}}
    await client.post("/api/merkliste", json={"flurstueck": a["flurstueck"], "karten": a["karten"], "angaben": a["angaben"] | {"portale": stand}})
    m1, = await (await client.get("/api/merkliste")).json()
    assert m1["angaben"]["portale"] == {"immoscout": stand["immoscout"]}


async def test_eingabepruefung(client):
    assert (await client.get("/api/analyse?lon=13.4&lat=52.5")).status == 400
    assert (await client.get("/api/analyse?lon=nan&lat=48")).status == 400
    assert (await client.get("/api/analyse?lon=8.0&lat=48.0")).status == 404
    assert (await client.get("/api/luecken?bbox=8,48,9,49")).status == 400
    for schlecht in ({"angaben": {}}, {"karten": {"x": {}}}, {"karten": {}, "angaben": {"richtwert": "abc"}},
                     {"karten": {}, "angaben": {"flaeche": -1}}, {"karten": {}, "angaben": {"auskunft": {"denkmal": []}, "kaufpreis": True}}):
        assert (await client.post("/api/bewerten", json=schlecht)).status == 400
    assert (await client.post("/api/kommunal", data="gemeinde=x")).status == 415


async def test_kommunal_und_oberflaeche(client):
    for status in ("beobachten", "warteliste"):
        assert (await client.post("/api/kommunal", json={"gemeinde": "Herrenberg", "status": status})).status == 200
    k, = await (await client.get("/api/kommunal")).json()
    assert k["status"] == "warteliste"
    for pfad in ("/", "/static/app.js", "/static/leaflet/leaflet.js", "/static/leaflet/images/layers.png", "/static/gemeinden.json"):
        assert (await client.get(pfad)).status == 200
    assert dienste.ALKIS.startswith("https://")
