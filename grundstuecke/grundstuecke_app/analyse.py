"""Flurstück finden, alle Karten dazu abfragen und Baulücken im Kartenausschnitt suchen."""

from __future__ import annotations

import asyncio
import logging
import math

from shapely.geometry import Point, mapping
from shapely.strtree import STRtree

from . import bewertung as b
from .dienste import ALKIS, ARCHAEOLOGIE, ATKIS, BAUDENKMAL, BPL, FNP, REGIONALPLAN, DienstFehler, Dienste, Ebene

LOG = logging.getLogger(__name__)

NEBENGEBAEUDE = ("garage", "schuppen", "carport", "gartenhaus", "gewächshaus", "überdachung", "umformer", "wochenendhaus")
MAX_AUSSCHNITT_KM2 = 2.5
MAX_INSERAT_KM2 = 80
MAX_INSERAT_TREFFER = 60


class NichtGefunden(Exception):
    pass


def _nebengebaeude(name: str | None) -> bool:
    return any(w in (name or "").lower() for w in NEBENGEBAEUDE)


def _hauptgebaeude(features: list[dict]) -> list[dict]:
    return [f for f in features if (f["properties"].get("lage_oberflaeche_name") or "").lower().find("unter") < 0
            and not _nebengebaeude(f["properties"].get("gebaeudefunktion_name"))]


def _abstand(features: list[dict], parzelle_m, ebene: Ebene) -> tuple[float, dict] | None:
    werte = [(ebene.hin(f["geom"]).distance(parzelle_m), f) for f in features]
    return min(werte, key=lambda w: w[0]) if werte else None


def breite(geom_m) -> float:
    """Mittlere Breite: Fläche / Länge des kleinsten umschließenden Rechtecks."""
    ecken = list(geom_m.minimum_rotated_rectangle.exterior.coords)
    seiten = [math.dist(ecken[0], ecken[1]), math.dist(ecken[1], ecken[2])]
    return geom_m.area / max(max(seiten), 0.1)


async def flurstueck(d: Dienste, lon: float, lat: float) -> dict:
    delta = 0.00001
    punkt = Point(lon, lat)
    for f in await d.lgl(ALKIS, "v_al_flurstueck", (lon - delta, lat - delta, lon + delta, lat + delta)):
        if f["geom"].buffer(1e-9).contains(punkt):
            return f
    raise NichtGefunden("Hier liegt kein Flurstück aus Baden-Württemberg.")


async def analysiere(d: Dienste, lon: float, lat: float) -> dict:
    f = await flurstueck(d, lon, lat)
    geom, p = f["geom"], f["properties"]
    ebene = Ebene(geom.centroid.x, geom.centroid.y)
    pm = ebene.hin(geom)
    innen_m = pm.buffer(-0.5)                       # Nachbarflächen, die nur die Grenze berühren, zählen nicht
    innen_m = pm if innen_m.is_empty else innen_m
    innen = ebene.zurueck(innen_m)
    mitte = ebene.zurueck(pm.representative_point())
    wand = ebene.bbox

    async def hochwasser():
        async def betroffen(n, flaeche):
            return bool(await d.lubw(f"wms/UIS_0100000026600{n}/MapServer/0", flaeche))
        hq10, hq100, extrem = await asyncio.gather(*(betroffen(n, innen) for n in ("001", "003", "004")))
        nur_rand = False
        if hq10 or hq100:
            # Kern = Flurstück ohne Randstreifen von einem Viertel der Breite
            kern_m = pm.buffer(-breite(pm) / 4)
            if not kern_m.is_empty:
                nur_rand = not await betroffen("003" if hq100 else "001", ebene.zurueck(kern_m))
        return b.hochwasser(hq10, hq100, extrem, nur_rand)

    async def laerm():
        # UBA-Ebenen: je einmal Hauptlärmquellen und Ballungsräume (Stuttgart, Karlsruhe, Mannheim …)
        ebenen = (4110, 4210, 5110, 5210, 6110, 6210)
        *mitten, rand1, rand2, bahn, strassen = await asyncio.gather(
            *(d.uba_laerm(e, mitte) for e in ebenen), *(d.uba_laerm(e, innen) for e in (4110, 4210)),
            d.lgl(ATKIS, "v_verkehrslinie", wand(pm, 500), cql="objektart='Bahnstrecke'"),
            d.lgl(ATKIS, "v_verkehrslinie", wand(pm, 800),
                  cql="objektart IN ('Strassenachse','Fahrbahnachse') AND klasse<>'Gemeindestraße'"))

        def lauter(*werte):
            return max((w for w in werte if w is not None), default=None)
        b_m = _abstand([x for x in bahn if "Tunnel" not in str(x["properties"].get("bauwerk_name"))], pm, ebene)
        klassen = ("autobahn", "bundesstraße", "landesstraße", "kreisstraße")
        gross = [x for x in strassen if any(k in str(x["properties"].get("klasse")).lower() for k in klassen)
                 and "Tunnel" not in str(x["properties"].get("bauwerk_name"))]
        autobahn = _abstand([x for x in gross if "autobahn" in str(x["properties"]["klasse"]).lower()], pm, ebene)
        s_m = autobahn if autobahn and autobahn[0] < 800 else _abstand(gross, pm, ebene)
        art = str(s_m[1]["properties"]["klasse"]).split(",")[0] if s_m else ""
        return b.laerm(lauter(*mitten[:2]), lauter(*mitten[4:]), lauter(*mitten[2:4]),
                       b_m and b_m[0], s_m and s_m[0], art, lauter(rand1, rand2))

    async def strom():
        linien = await d.lgl(ATKIS, "v_versorgungslinie", wand(pm, 500))
        a = _abstand([x for x in linien if x["properties"].get("klasse") == "Freileitung"], pm, ebene)
        return b.strom(a[0] if a and a[0] <= 500 else None)

    async def wind():
        vorrang, *anlagen = await asyncio.gather(
            d.raumordnung(REGIONALPLAN, "pg_8174_windenergie", wand(pm, 3000)),
            *(d.lubw("wfs/Windkraft_Bestand/MapServer/0", mitte, umkreis=r) for r in (750, 1000, 2000, 3000)))
        v = _abstand(vorrang, pm, ebene)
        a = next((r for r, treffer in zip((750, 1000, 2000, 3000), anlagen)
                  if any("stillgelegt" not in str(t.get("ANLAGE_STATUS")).lower() for t in treffer)), None)
        # Der Umkreis ist eine Obergrenze: knapp darunter bewerten, damit die richtige Stufe greift
        return b.wind(v[0] if v and v[0] <= 3000 else None, a and a - 1)

    async def starkregen():
        wasser = await d.lgl(ATKIS, "v_gewaesserlinie", wand(pm, 60))
        a = _abstand(wasser, pm, ebene)
        return b.starkregen(a and a[0])

    async def denkmal():
        bau, anlagen, archaeo, grabung = await asyncio.gather(
            d.lgl(BAUDENKMAL, "v_bau_kunstdenkmalpflege_kulturdenkmale", wand(pm, 50)),
            d.lgl(BAUDENKMAL, "v_bau_kunstdenkmalpflege_gesamtanlagen", wand(pm, 1)),
            d.lgl(ARCHAEOLOGIE, "v_archaeologie_kulturdenkmale", wand(pm, 1)),
            d.lgl(ARCHAEOLOGIE, "v_archaeologie_grabungsschutzgebiete", wand(pm, 1)))

        def darauf(features):
            return [x for x in features if ebene.hin(x["geom"]).intersects(innen_m)]
        treffer = darauf(bau)
        name = "".join(str(treffer[0]["properties"].get("info") or "").splitlines()[:1])[:120] if treffer else None
        a = _abstand(bau, pm, ebene)
        return b.denkmal(name, bool(darauf(anlagen)), bool(darauf(archaeo)), bool(darauf(grabung)),
                         a[0] if a and a[0] <= 50 else None)

    gebaeude_aufgabe = asyncio.create_task(d.lgl(ALKIS, "v_al_gebaeude", wand(pm, 1)))

    async def bebaubarkeit():
        plaene, bplaene, gebaeude, nsg, lsg = await asyncio.gather(
            d.raumordnung(FNP, "fnp0", wand(pm, 200)), d.raumordnung(BPL, "bplgelt", wand(pm, 1)), gebaeude_aufgabe,
            d.lubw("wfs/Naturschutzgebiet/MapServer/0", innen), d.lubw("wfs/Landschaftsschutzgebiet/MapServer/0", innen))
        anteile: dict[str, float] = {}
        gewerbe = None
        for x in plaene:
            g, name = ebene.hin(x["geom"]), x["properties"].get("oa_nr_t", "")
            anteile[name] = anteile.get(name, 0) + g.intersection(pm).area
            if "gewerbliche" in name:
                gewerbe = min(gewerbe if gewerbe is not None else 1e9, g.distance(pm))
        fnp = max(anteile, key=anteile.get, default=None)
        if fnp is not None and anteile[fnp] < 0.2 * pm.area:
            fnp = None
        plan = max(((ebene.hin(x["geom"]).intersection(pm).area, x["properties"]) for x in bplaene),
                   key=lambda t: t[0], default=(0, None))
        schutz = "Naturschutzgebiet" if nsg else "Landschaftsschutzgebiet" if lsg else ""
        return b.bebaubarkeit(fnp, plan[1] if plan[0] > 0.3 * pm.area else None,
                              _bebaut_m2(gebaeude) >= 20, gewerbe, schutz)

    def _bebaut_m2(gebaeude):
        return sum(ebene.hin(g["geom"]).intersection(pm).area for g in _hauptgebaeude(gebaeude))

    async def hinweise():
        out = []
        for g in await d.lubw("wfs/Wasserschutzgebiet/MapServer/0", innen):
            out.append(f"Wasserschutzgebiet {g.get('KURZNAME') or g.get('LANGNAME') or ''}".strip()
                       + ": Auflagen möglich, z. B. für Erdwärme und Versickerung.")
        return list(dict.fromkeys(out))

    namen = {"bebaubarkeit": bebaubarkeit, "hochwasser": hochwasser, "laerm": laerm, "strom": strom, "wind": wind,
             "starkregen": starkregen, "denkmal": denkmal}
    ergebnisse = await asyncio.gather(*(fn() for fn in namen.values()), hinweise(), gebaeude_aufgabe,
                                      return_exceptions=True)

    karten, fehler = {}, []
    for key, r in zip(namen, ergebnisse):
        if isinstance(r, BaseException):
            if not isinstance(r, DienstFehler):
                LOG.error("Auswertung %s fehlgeschlagen", key, exc_info=r)
            fehler.append(b.KRITERIEN[key][0])
            r = b.note(None, "Kartendienst hat gerade nicht geantwortet. Später erneut prüfen.")
        karten[key] = r
    karten["radon"] = b.radon(p.get("gemeinde_id"))
    hin, geb = ergebnisse[-2], ergebnisse[-1]
    if isinstance(hin, BaseException):
        hin = ["Wasserschutzgebiet konnte nicht geprüft werden."]
    return {
        "flurstueck": {"kennzeichen": p["flurstueckskennzeichen"], "nummer": p["flurstueckstext"],
                       "gemarkung": p["gemarkung_name"], "gemeinde": p["gemeinde_name"], "gemeinde_id": p["gemeinde_id"],
                       "flaeche": p["amtliche_flaeche"], "breite": round(breite(pm)),
                       "bebaut": None if isinstance(geb, BaseException) else _bebaut_m2(geb) >= 20,
                       "lon": round(mitte.x, 6), "lat": round(mitte.y, 6), "geometrie": mapping(geom)},
        "karten": karten, "hinweise": hin, "fehler": fehler,
    }


async def luecken(d: Dienste, bbox, *, min_m2: float = 250, max_m2: float = 2000) -> dict:
    """Unbebaute Flurstücke auf Wohnbau- oder Mischflächen. Ob sie verkäuflich sind, steht in keiner Karte."""
    w, s, o, n = bbox
    ebene = Ebene((w + o) / 2, (s + n) / 2)
    if (o - w) * ebene.mx * (n - s) * ebene.my > MAX_AUSSCHNITT_KM2 * 1e6:
        raise ValueError("Bitte weiter hineinzoomen: Der Ausschnitt ist zu groß für die Baulückensuche.")
    flst, geb, nutzung = await asyncio.gather(
        d.lgl(ALKIS, "v_al_flurstueck", bbox, anzahl=12000), d.lgl(ALKIS, "v_al_gebaeude", ebene.bbox(
            ebene.hin(Point(w, s)).union(ebene.hin(Point(o, n))), 100), anzahl=15000),
        d.lgl(ALKIS, "v_al_tatsaechliche_nutzung", bbox, anzahl=5000))
    return {"type": "FeatureCollection", "features": _luecken(ebene, flst, geb, nutzung, min_m2, max_m2)}


async def nach_flaeche(d: Dienste, bbox, flaeche: float, *, ungefaehr: bool = False) -> dict:
    """Flurstücke mit der Fläche aus einem Inserat, bebaut oder unbebaut – um ein Angebot auf der Karte zu finden."""
    w, s, o, n = bbox
    ebene = Ebene((w + o) / 2, (s + n) / 2)
    if (o - w) * ebene.mx * (n - s) * ebene.my > MAX_INSERAT_KM2 * 1e6:
        raise ValueError("Bitte weiter hineinzoomen, etwa auf den Stadtbezirk aus dem Inserat.")
    spiel = max(2, flaeche * 0.03) if ungefaehr else 1
    try:
        flst = await d.lgl(ALKIS, "v_al_flurstueck", bbox, anzahl=1000,
                           cql=f"amtliche_flaeche BETWEEN {flaeche - spiel:.0f} AND {flaeche + spiel:.0f}")
    except DienstFehler as e:
        if "zu viele" in str(e):
            raise ValueError("Zu viele Flurstücke dieser Größe. Bitte weiter hineinzoomen.") from e
        raise
    passend = [f for f in flst if breite(ebene.hin(f["geom"])) >= 7]            # Wege und Streifen weglassen
    if len(passend) > MAX_INSERAT_TREFFER:
        raise ValueError(f"{len(passend)} Flurstücke passen. Bitte weiter hineinzoomen, etwa auf den Stadtteil.")

    async def eintrag(f):
        g, p = ebene.hin(f["geom"]), f["properties"]
        haeuser = _hauptgebaeude(await d.lgl(ALKIS, "v_al_gebaeude", ebene.bbox(g, 0)))
        arten = sorted({x["properties"].get("gebaeudefunktion_name") or "Gebäude" for x in haeuser
                        if ebene.hin(x["geom"]).intersection(g).area >= 15})
        m = f["geom"].representative_point()
        return {"type": "Feature", "geometry": mapping(f["geom"]), "properties": {
            "nummer": p["flurstueckstext"], "gemarkung": p["gemarkung_name"], "gemeinde": p["gemeinde_name"],
            "flaeche": p["amtliche_flaeche"], "bebaut": bool(arten), "gebaeude": ", ".join(arten[:3]),
            "lon": round(m.x, 6), "lat": round(m.y, 6)}}
    features = await asyncio.gather(*(eintrag(f) for f in passend))
    return {"type": "FeatureCollection",
            "features": sorted(features, key=lambda x: (abs(x["properties"]["flaeche"] - flaeche), x["properties"]["nummer"]))}


def _luecken(ebene: Ebene, flst, geb, nutzung, min_m2, max_m2) -> list[dict]:
    haeuser = [ebene.hin(g["geom"]) for g in geb]
    haupt = {id(g) for g in _hauptgebaeude(geb)}
    ist_haupt = [id(g) in haupt for g in geb]
    wohnen = [ebene.hin(x["geom"]) for x in nutzung if x["properties"].get("objektname") in
              ("Wohnbaufläche", "Fläche gemischter Nutzung")]
    baum_h, baum_w = STRtree(haeuser), STRtree(wohnen)
    out = []
    for f in flst:
        p = f["properties"]
        if not min_m2 <= (p.get("amtliche_flaeche") or 0) <= max_m2:
            continue
        g = ebene.hin(f["geom"])
        br = breite(g)
        if br < 11:                                  # Wege, Streifen und schmale Gärten
            continue
        if sum(wohnen[i].intersection(g).area for i in baum_w.query(g)) < 0.6 * g.area:
            continue
        flaeche = [(haeuser[i].intersection(g).area, ist_haupt[i]) for i in baum_h.query(g)]
        if sum(a for a, h in flaeche if h) >= 15 or sum(a for a, _ in flaeche) > 0.15 * g.area:
            continue
        out.append({"type": "Feature", "geometry": mapping(f["geom"]), "properties": {
            "kennzeichen": p["flurstueckskennzeichen"], "nummer": p["flurstueckstext"], "gemeinde": p["gemeinde_name"],
            "flaeche": p["amtliche_flaeche"], "breite": round(br), "nebengebaeude": any(a > 3 for a, _ in flaeche)}})
    return out
