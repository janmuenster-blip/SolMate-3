"""Webserver der Grundstücks-App: REST-API und statische Oberfläche."""

from __future__ import annotations

import argparse
import logging
import math
import os
from pathlib import Path

import aiohttp
from aiohttp import web

from . import analyse, bewertung, portale
from .dienste import DienstFehler, Dienste, Ebene
from .speicher import Speicher

STATIC = Path(__file__).parent / "static"
DATEN = Path.home() / ".local" / "share" / "grundstuecke-app" / "daten.sqlite"
BW = (7.4, 47.4, 10.6, 49.9)
ZAHLEN = ("kaufpreis", "flaeche", "richtwert", *bewertung.STANDARD_KOSTEN)
RICHTWERT_UMKREIS_M = 500


def zahl(wert, name: str) -> float | None:
    if wert is None or wert == "":
        return None
    if isinstance(wert, bool) or not isinstance(wert, (int, float)) or not math.isfinite(wert) or not 0 <= wert <= 1e9:
        raise web.HTTPBadRequest(text=f"{name}: bitte eine Zahl ab 0 eingeben")
    return float(wert)


def punkt(quelle) -> tuple[float, float]:
    try:
        lon, lat = float(quelle["lon"]), float(quelle["lat"])
    except (KeyError, TypeError, ValueError):
        raise web.HTTPBadRequest(text="Koordinaten fehlen") from None
    if not (BW[0] <= lon <= BW[2] and BW[1] <= lat <= BW[3]):
        raise web.HTTPBadRequest(text="Der Punkt liegt außerhalb von Baden-Württemberg.")
    return lon, lat


def angaben(roh) -> dict:
    if not isinstance(roh, dict):
        raise web.HTTPBadRequest(text="Ungültige Angaben")
    out: dict = {k: zahl(roh.get(k), k) for k in ZAHLEN}
    out["titel"] = str(roh.get("titel") or "")[:200]
    out["notiz"] = str(roh.get("notiz") or "")[:4000]
    out["link"] = weblink(roh.get("link"))
    auskunft = roh.get("auskunft") or {}
    if not isinstance(auskunft, dict):
        raise web.HTTPBadRequest(text="Ungültige Angaben")
    out["auskunft"] = {k: v for k, v in auskunft.items()
                       if k in bewertung.ERFRAGBAR and isinstance(v, str) and v in bewertung.MANUELL}
    roh_portale = roh.get("portale") or {}
    if not isinstance(roh_portale, dict):
        raise web.HTTPBadRequest(text="Ungültige Angaben")
    out["portale"] = {k: {"stand": v["stand"], "datum": str(v.get("datum") or "")[:10]} for k, v in roh_portale.items()
                      if k in portale.PORTALE and isinstance(v, dict) and v.get("stand") in portale.STAND}
    return out


def ausschnitt(text: str | None) -> tuple[float, float, float, float]:
    try:
        w, s, o, n = (float(x) for x in (text or "").split(","))
    except ValueError:
        raise web.HTTPBadRequest(text="Ungültiger Ausschnitt") from None
    if not (BW[0] <= w < o <= BW[2] and BW[1] <= s < n <= BW[3]):
        raise web.HTTPBadRequest(text="Der Ausschnitt liegt außerhalb von Baden-Württemberg.")
    return w, s, o, n


def weblink(wert) -> str:
    link = str(wert or "").strip()[:1000]
    if link and not link.lower().startswith(("https://", "http://")):
        link = "https://" + link
    return link


def bewerten(karten: dict, a: dict) -> dict:
    kriterien = bewertung.mit_angaben(karten, a)
    return {"kriterien": kriterien, "gesamt": bewertung.gesamt(kriterien), "kosten": bewertung.kosten(a)}


async def _json(request: web.Request) -> dict:
    # Nur echtes JSON: Formulare fremder Webseiten können so nichts verändern
    if request.content_type != "application/json":
        raise web.HTTPUnsupportedMediaType(text="JSON erwartet")
    try:
        daten = await request.json()
    except ValueError:
        raise web.HTTPBadRequest(text="Ungültiges JSON") from None
    if not isinstance(daten, dict):
        raise web.HTTPBadRequest(text="Ungültiges JSON")
    return daten


@web.middleware
async def fehler(request, handler):
    try:
        antwort = await handler(request)
    except web.HTTPException:
        raise
    except analyse.NichtGefunden as e:
        return web.json_response({"fehler": str(e)}, status=404)
    except DienstFehler as e:
        return web.json_response({"fehler": f"Amtlicher Kartendienst: {e}"}, status=502)
    antwort.headers.setdefault("Cache-Control", "no-cache")
    return antwort


def create_app(speicher: Speicher, dienste: Dienste | None = None) -> web.Application:
    app = web.Application(middlewares=[fehler])
    routes = web.RouteTableDef()
    ctx: dict = {"d": dienste}

    async def sitzung(_):
        if dienste is None:
            async with aiohttp.ClientSession(trust_env=True) as s:
                ctx["d"] = Dienste(s)
                yield
        else:
            yield
    app.cleanup_ctx.append(sitzung)

    def richtwert_vorschlag(lon, lat) -> dict | None:
        e, best = Ebene(lon, lat), None
        for r in speicher.alle("richtwert"):
            m = math.hypot((r["lon"] - lon) * e.mx, (r["lat"] - lat) * e.my)
            if m <= RICHTWERT_UMKREIS_M and (best is None or m < best["meter"]):
                best = {"richtwert": r["richtwert"], "meter": round(m)}
        return best

    @routes.get("/")
    async def index(_):
        return web.FileResponse(STATIC / "index.html")

    @routes.get("/api/suche")
    async def suche(request):
        q = request.query.get("q", "").strip()[:200]
        return web.json_response(await ctx["d"].adresse(q) if len(q) >= 3 else [])

    @routes.get("/api/luecken")
    async def luecken(request):
        bbox = ausschnitt(request.query.get("bbox"))
        try:
            lo, hi = float(request.query.get("min", 250)), float(request.query.get("max", 2000))
        except ValueError:
            raise web.HTTPBadRequest(text="Ungültige Fläche") from None
        try:
            daten = await analyse.luecken(ctx["d"], bbox, min_m2=lo, max_m2=hi)
        except ValueError as e:
            raise web.HTTPBadRequest(text=str(e)) from None
        return web.json_response(daten)

    @routes.get("/api/inserat")
    async def inserat(request):
        bbox = ausschnitt(request.query.get("bbox"))
        try:
            flaeche = float(request.query.get("flaeche", ""))
        except ValueError:
            flaeche = 0
        if not 50 <= flaeche <= 100_000:
            raise web.HTTPBadRequest(text="Bitte die Grundstücksfläche in m² eingeben (50 bis 100.000).")
        try:
            return web.json_response(await analyse.nach_flaeche(ctx["d"], bbox, flaeche,
                                                                ungefaehr=request.query.get("ungefaehr") == "1"))
        except ValueError as e:
            raise web.HTTPBadRequest(text=str(e)) from None

    @routes.get("/api/portale")
    async def portalsuche(request):
        lon, lat = punkt(request.query)
        try:
            flaeche = float(request.query.get("flaeche") or 0)
        except ValueError:
            raise web.HTTPBadRequest(text="Ungültige Fläche") from None
        adresse = await ctx["d"].adresse_bei(lon, lat)
        return web.json_response({"adresse": adresse, **{
            art: portale.suchen(lon, lat, adresse, flaeche, haus=art == "haus") for art in ("grundstueck", "haus")}})

    @routes.get("/api/analyse")
    async def analysieren(request):
        lon, lat = punkt(request.query)
        erg = await analyse.analysiere(ctx["d"], lon, lat)
        f = erg["flurstueck"]
        gemerkt = next((m for m in speicher.alle("grundstueck") if m["flurstueck"]["kennzeichen"] == f["kennzeichen"]), None)
        a = gemerkt["angaben"] if gemerkt else angaben({"flaeche": f["flaeche"]})
        return web.json_response({**erg, "angaben": a, "gemerkt": gemerkt and gemerkt["id"],
                                  "vorschlag": richtwert_vorschlag(f["lon"], f["lat"]), **bewerten(erg["karten"], a)})

    def karten_aus(daten) -> dict:
        karten = daten.get("karten")
        ok = isinstance(karten, dict) and all(
            k in bewertung.KRITERIEN and isinstance(v, dict) and isinstance(v.get("text"), str) and "note" in v
            and all(v.get(x) is None or (type(v[x]) in (int, float) and 0 <= v[x] <= 10) for x in ("note", "grenze"))
            for k, v in karten.items())
        if not ok:
            raise web.HTTPBadRequest(text="Kartenbefunde fehlen")
        return karten

    @routes.post("/api/bewerten")
    async def neu_bewerten(request):
        daten = await _json(request)
        return web.json_response(bewerten(karten_aus(daten), angaben(daten.get("angaben") or {})))

    @routes.get("/api/merkliste")
    async def merkliste(_):
        return web.json_response([{**m, **bewerten(m["karten"], m["angaben"])} for m in speicher.alle("grundstueck")])

    @routes.post("/api/merkliste")
    async def merken(request):
        daten = await _json(request)
        karten, a, f = karten_aus(daten), angaben(daten.get("angaben") or {}), daten.get("flurstueck")
        if not isinstance(f, dict) or not f.get("kennzeichen"):
            raise web.HTTPBadRequest(text="Flurstück fehlt")
        lon, lat = punkt(f)
        id_ = speicher.sichern("grundstueck", str(f["kennzeichen"]), {
            "flurstueck": f, "karten": karten, "angaben": a, "hinweise": daten.get("hinweise") or []})
        if a["richtwert"]:
            speicher.sichern("richtwert", str(f["kennzeichen"]), {"lon": lon, "lat": lat, "richtwert": a["richtwert"]})
        return web.json_response({"id": id_})

    @routes.get("/api/kommunal")
    async def kommunal(_):
        return web.json_response(speicher.alle("kommunal"))

    @routes.post("/api/kommunal")
    async def kommunal_sichern(request):
        daten = await _json(request)
        gemeinde = str(daten.get("gemeinde") or "").strip()[:120]
        if not gemeinde:
            raise web.HTTPBadRequest(text="Bitte eine Gemeinde eingeben")
        status = daten.get("status") if daten.get("status") in ("beobachten", "angefragt", "warteliste", "keine") else "beobachten"
        return web.json_response({"id": speicher.sichern("kommunal", gemeinde.lower(), {
            "gemeinde": gemeinde, "status": status, "link": weblink(daten.get("link")),
            "notiz": str(daten.get("notiz") or "")[:2000]})})

    @routes.delete(r"/api/{art:merkliste|kommunal}/{id:\d+}")
    async def loeschen(request):
        art = {"merkliste": "grundstueck", "kommunal": "kommunal"}[request.match_info["art"]]
        if not speicher.loeschen(art, int(request.match_info["id"])):
            raise web.HTTPNotFound(text="Eintrag nicht gefunden")
        return web.json_response({"ok": True})

    app.add_routes(routes)
    app.router.add_static("/static", STATIC)
    return app


def main() -> None:
    p = argparse.ArgumentParser(description="Grundstücks-App für Baden-Württemberg")
    p.add_argument("--host", default="0.0.0.0", help="127.0.0.1 = nur auf diesem Rechner")
    p.add_argument("--port", type=int, default=8090)
    p.add_argument("--daten", type=Path, default=Path(os.environ.get("GRUNDSTUECKE_DATEN", DATEN)))
    a = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    web.run_app(create_app(Speicher(a.daten)), host=a.host, port=a.port, access_log=None)
