"""Weboberfläche (installierbare Web-App) und REST-API."""

from __future__ import annotations

import asyncio
import hashlib
import os
import signal
import hmac
from datetime import date, timedelta
from pathlib import Path

from aiohttp import web

from . import credentials
from .client import SolMateError
from .controller import Controller
from .smarthome.hub import HomeHub, PinRequired
from .smarthome.model import IntegrationError

STATIC = Path(__file__).parent / "static"
COOKIE = "solmate_os"
CAMERA_PATHS = {"/api/smarthome/camera.jpg", "/api/smarthome/camera.mjpg"}
PUBLIC = {
    "/login", "/manifest.webmanifest", "/haus.webmanifest", "/smarthome.webmanifest", "/sw.js", "/icon-180.png", "/icon-192.png", "/icon-512.png",
}


def _number(body: dict, key: str, default: float | None = None) -> float:
    value = body.get(key, default)
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise web.HTTPBadRequest(text=f"'{key}' muss eine Zahl sein")
    return float(value)


def _token(pin: str) -> str:
    return hmac.new(pin.encode(), b"solmate-os-session", hashlib.sha256).hexdigest()


LOGIN_PAGE = """<!doctype html><html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="apple-mobile-web-app-capable" content="yes"><meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-title" content="SolMate"><link rel="apple-touch-icon" href="/icon-180.png">
<link rel="manifest" href="/manifest.webmanifest"><title>SolMate – Anmelden</title>
<style>body{margin:0;min-height:100vh;display:grid;place-items:center;font:16px system-ui,sans-serif;
background:#12151b;color:#e7eaf0}form{width:min(320px,90vw);display:grid;gap:12px}
input,button{font:inherit;padding:14px;border-radius:12px;border:1px solid #2b3240}
input{background:#1b2029;color:inherit;text-align:center;font-size:24px;letter-spacing:.3em}
button{background:#5b9cf0;color:#fff;border:0;font-weight:600}p{color:#ef6b6b;text-align:center;margin:0}</style>
</head><body><form method="post" action="/login"><h1 style="text-align:center;margin:0 0 8px">SolMate</h1>
<input name="pin" type="password" inputmode="numeric" autocomplete="current-password" placeholder="PIN" autofocus required>
<input type="hidden" name="next" value="__NEXT__"><button>Anmelden</button>__ERROR__</form></body></html>"""


def _login_page(error: str, nxt: str) -> str:
    nxt = nxt if nxt in ("/", "/haus", "/smarthome", "/zugang") else "/"
    return LOGIN_PAGE.replace("__ERROR__", error).replace("__NEXT__", nxt)


def _restart_soon() -> None:
    """Dienst sauber beenden – launchd/systemd starten ihn neu (KeepAlive / Restart)."""
    asyncio.get_running_loop().call_later(1.0, os.kill, os.getpid(), signal.SIGTERM)


def create_app(ctl: Controller, home=None, smarthome: HomeHub | None = None, *,
               env_path: Path | None = None, restart=_restart_soon) -> web.Application:
    routes = web.RouteTableDef()
    pin = ctl.cfg.pin

    @web.middleware
    async def auth(request: web.Request, handler):
        if pin and request.path not in PUBLIC:
            by_cookie = hmac.compare_digest(request.cookies.get(COOKIE, ""), _token(pin))
            by_header = hmac.compare_digest(request.headers.get("X-PIN", ""), pin)  # z. B. iPhone-Kurzbefehl
            # Kamerabild für Programme ohne eigene Header (Home Assistant: MJPEG-Kamera) – nur lesend
            by_query = (request.method == "GET" and request.path in CAMERA_PATHS
                        and hmac.compare_digest(request.query.get("pin", ""), pin))
            if not (by_cookie or by_header or by_query):
                if request.path.startswith("/api/"):
                    raise web.HTTPUnauthorized(text="PIN erforderlich")
                raise web.HTTPFound(f"/login?next={request.path}" if request.path in ("/haus", "/smarthome", "/zugang") else "/login")
        response = await handler(request)
        if request.path.startswith("/api/") and not response.prepared:  # Livebild ist schon unterwegs
            response.headers["Cache-Control"] = "no-store"
        return response

    @routes.get("/login")
    async def login_form(req: web.Request) -> web.Response:
        if not pin:
            raise web.HTTPFound("/")
        return web.Response(text=_login_page("", req.query.get("next", "/")), content_type="text/html")

    @routes.post("/login")
    async def login(req: web.Request) -> web.Response:
        form = await req.post()
        if pin and hmac.compare_digest(str(form.get("pin", "")), pin):
            target = str(form.get("next", "/"))
            resp = web.HTTPFound(target if target in ("/", "/haus") else "/")
            resp.set_cookie(COOKIE, _token(pin), max_age=400 * 24 * 3600, httponly=True, samesite="Strict")
            raise resp
        await asyncio.sleep(1.5)  # bremst Durchprobieren
        return web.Response(
            text=_login_page("<p>Falsche PIN</p>", str(form.get("next", "/"))), content_type="text/html", status=401
        )

    @routes.get("/")
    async def index(_: web.Request) -> web.FileResponse:
        return web.FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})

    @routes.get("/manifest.webmanifest")
    async def manifest(_: web.Request) -> web.FileResponse:
        return web.FileResponse(STATIC / "manifest.webmanifest", headers={"Content-Type": "application/manifest+json"})

    @routes.get("/haus")
    async def haus(_: web.Request) -> web.FileResponse:
        return web.FileResponse(STATIC / "haus.html", headers={"Cache-Control": "no-cache"})

    @routes.get("/ecoflow")
    async def ecoflow_page(_: web.Request) -> web.FileResponse:
        return web.FileResponse(STATIC / "ecoflow.html", headers={"Cache-Control": "no-cache"})

    @routes.get("/haus.webmanifest")
    async def haus_manifest(_: web.Request) -> web.FileResponse:
        return web.FileResponse(STATIC / "haus.webmanifest", headers={"Content-Type": "application/manifest+json"})

    @routes.get("/api/home")
    async def home_status(_: web.Request) -> web.Response:
        if home is None:
            raise web.HTTPNotFound(text="Hausansicht nicht aktiv")
        return web.json_response(home.summary())

    @routes.get("/api/overview")
    async def overview(_: web.Request) -> web.Response:
        if home is None:
            raise web.HTTPNotFound(text="Hausansicht nicht aktiv")
        return web.json_response(home.overview())

    @routes.get("/api/production")
    async def production(req: web.Request) -> web.Response:
        if home is None:
            raise web.HTTPNotFound(text="Hausansicht nicht aktiv")
        try:
            data = home.production(req.query.get("period", "day"))  # 10 min zwischengespeichert
        except ValueError as exc:
            raise web.HTTPBadRequest(text=str(exc))
        return web.json_response(data)

    @routes.post("/api/home/meter")
    async def meter_reading(req: web.Request) -> web.Response:
        if home is None:
            raise web.HTTPNotFound(text="Hausansicht nicht aktiv")
        body = await req.json()
        try:
            day = date.fromisoformat(body.get("day") or date.today().isoformat())
        except (TypeError, ValueError):
            raise web.HTTPBadRequest(text="'day' muss JJJJ-MM-TT sein")
        if body.get("delete"):
            ctl.storage.delete_meter_reading(day.isoformat())
        else:
            kwh = _number(body, "kwh")
            if kwh < 0 or day > date.today():
                raise web.HTTPBadRequest(text="Zählerstand ungültig")
            ctl.storage.set_meter_reading(day.isoformat(), kwh)
        return web.json_response(home.summary())

    @routes.post("/api/home/plug")
    async def plug(req: web.Request) -> web.Response:
        if home is None:
            raise web.HTTPNotFound(text="Hausansicht nicht aktiv")
        body = await req.json()
        name, on = body.get("name"), body.get("on")
        if not isinstance(name, str) or not isinstance(on, bool):
            raise web.HTTPBadRequest(text="'name' (Text) und 'on' (true/false) nötig")
        try:
            await home.set_plug(name, on)
        except KeyError:
            raise web.HTTPNotFound(text=f"Steckdose „{name}“ unbekannt")
        except PermissionError as exc:
            raise web.HTTPForbidden(text=str(exc))
        except Exception as exc:
            raise web.HTTPBadGateway(text=f"Schalten fehlgeschlagen: {exc}")
        return web.json_response(home.summary())

    @routes.get("/sw.js")
    async def service_worker(_: web.Request) -> web.FileResponse:
        return web.FileResponse(
            STATIC / "sw.js", headers={"Content-Type": "text/javascript", "Cache-Control": "no-cache"}
        )

    @routes.get("/icon-{size:(180|192|512)}.png")
    async def icon(req: web.Request) -> web.FileResponse:
        return web.FileResponse(STATIC / f"icon-{req.match_info['size']}.png")

    @routes.get("/api/status")
    async def status(_: web.Request) -> web.Response:
        return web.json_response(ctl.status())

    @routes.get("/api/history")
    async def history(req: web.Request) -> web.Response:
        hours = min(float(req.query.get("hours", 24)), 24 * 31)
        since = ctl.clock() - timedelta(hours=hours)
        return web.json_response(
            {"solmate": ctl.storage.history(since), "stream": ctl.storage.stream_history(since)}
        )

    @routes.get("/api/energy")
    async def energy(_: web.Request) -> web.Response:
        # Gerätezeit verwenden (im Simulator läuft die Uhr ggf. schneller).
        midnight = ctl.clock().replace(hour=0, minute=0, second=0, microsecond=0)
        week = midnight - timedelta(days=6)
        return web.json_response(
            {
                "today": {**ctl.storage.energy(midnight), **ctl.storage.grid_energy(midnight)},
                "last_7_days": {**ctl.storage.energy(week), **ctl.storage.grid_energy(week)},
            }
        )

    @routes.get("/api/events")
    async def events(_: web.Request) -> web.Response:
        return web.json_response(ctl.storage.events())

    @routes.post("/api/automatic")
    async def automatic(req: web.Request) -> web.Response:
        body = await req.json()
        ctl.set_automatic(bool(body.get("enabled")))
        return web.json_response(ctl.status())

    @routes.post("/api/settings")
    async def settings(req: web.Request) -> web.Response:
        body = await req.json()
        await ctl.manual(
            _number(body, "min_w"),
            _number(body, "max_w"),
            _number(body, "reserve_percent", ctl.cfg.reserve_percent),
            int(_number(body, "minutes", 60)),
        )
        return web.json_response(ctl.status())

    @routes.post("/api/charging")
    async def charging(req: web.Request) -> web.Response:
        body = await req.json()
        if not isinstance(body, dict):
            raise web.HTTPBadRequest(text="JSON-Objekt erwartet")
        for key in ("enabled", "dry_run"):
            if key in body and not isinstance(body[key], bool):
                raise web.HTTPBadRequest(text=f"'{key}' muss true/false sein")
        if "target_percent" in body:
            _number(body, "target_percent")
        await ctl.update_charging(body)
        return web.json_response(ctl.status())

    @routes.post("/api/follow")
    async def follow(req: web.Request) -> web.Response:
        body = await req.json()
        if not isinstance(body, dict) or not isinstance(body.get("enabled"), bool):
            raise web.HTTPBadRequest(text="'enabled' muss true/false sein")
        await ctl.update_follow(body["enabled"])
        return web.json_response(ctl.status())

    @routes.get("/api/solmate")
    async def solmate(req: web.Request) -> web.Response:
        fresh = req.query.get("fresh") == "1"
        return web.json_response(await ctl.solmate_details(0 if fresh else 600))

    @routes.post("/api/boost")
    async def boost(req: web.Request) -> web.Response:
        body = await req.json() if req.can_read_body else {}
        adjust = _number(body, "adjust_minutes") if "adjust_minutes" in body else None
        minutes = _number(body, "minutes", ctl.cfg.boost_minutes)
        watts = _number(body, "watts", ctl.cfg.boost_watts)
        try:
            if adjust is not None:  # laufenden Boost verlängern/verkürzen
                await ctl.adjust_boost(adjust)
            else:
                await ctl.start_boost(minutes, watts)
        except SolMateError as exc:
            raise web.HTTPBadGateway(text=f"SolMate lehnt den Boost ab: {exc}")
        except (OSError, ConnectionError, asyncio.TimeoutError):
            raise web.HTTPServiceUnavailable(text="SolMate ist gerade nicht erreichbar.")
        return web.json_response(ctl.status())

    # --- Smart Home (IKEA, Aqara, Home Connect, Comelit, HomeKit, Sonos, Ecovacs) ------------------

    @routes.get("/smarthome")
    async def smarthome_page(_: web.Request) -> web.FileResponse:
        return web.FileResponse(STATIC / "smarthome.html", headers={"Cache-Control": "no-cache"})

    @routes.get("/smarthome.webmanifest")
    async def smarthome_manifest(_: web.Request) -> web.FileResponse:
        return web.FileResponse(STATIC / "smarthome.webmanifest", headers={"Content-Type": "application/manifest+json"})

    def need_hub() -> HomeHub:
        if smarthome is None:
            raise web.HTTPNotFound(text="Smart Home ist ausgeschaltet")
        return smarthome

    async def body_of(req: web.Request) -> dict:
        try:
            body = await req.json()
        except Exception:  # noqa: BLE001
            raise web.HTTPBadRequest(text="JSON erwartet")
        if not isinstance(body, dict):
            raise web.HTTPBadRequest(text="JSON-Objekt erwartet")
        return body

    async def hub_call(coro) -> web.Response:
        try:
            result = await coro
        except PinRequired as err:
            raise web.HTTPForbidden(text=str(err))
        except KeyError as err:
            raise web.HTTPNotFound(text=f"Nicht gefunden: {err.args[0] if err.args else ''}")
        except (IntegrationError, ValueError, TypeError, PermissionError) as err:
            raise web.HTTPBadGateway(text=str(err) or err.__class__.__name__)
        payload = need_hub().snapshot()
        if isinstance(result, dict):
            payload["result"] = result
        return web.json_response(payload)

    @routes.get("/api/smarthome")
    async def smarthome_state(_: web.Request) -> web.Response:
        return web.json_response(need_hub().snapshot())

    @routes.post("/api/smarthome/device")
    async def smarthome_device(req: web.Request) -> web.Response:
        hub, body = need_hub(), await body_of(req)
        changes = {k: v for k, v in body.items() if k not in ("id", "pin")}
        return await hub_call(hub.set(str(body.get("id", "")), changes, body.get("pin")))

    @routes.post("/api/smarthome/favorites")
    async def smarthome_favorites(req: web.Request) -> web.Response:
        """Favoriten in der gewünschten Reihenfolge setzen: {"ids": ["ikea:…", "haus:…"]}."""
        hub, body = need_hub(), await body_of(req)

        async def run():
            return hub.set_favorites(body.get("ids"))
        return await hub_call(run())

    @routes.post("/api/smarthome/action")
    async def smarthome_action(req: web.Request) -> web.Response:
        hub, body = need_hub(), await body_of(req)
        params = {k: v for k, v in body.items() if k not in ("id", "action", "pin")}
        return await hub_call(hub.action(str(body.get("id", "")), str(body.get("action", "")), body.get("pin"), params))

    @routes.post("/api/smarthome/group")
    async def smarthome_group(req: web.Request) -> web.Response:
        hub, body = need_hub(), await body_of(req)
        changes = {k: v for k, v in body.items() if k != "target"}
        return await hub_call(hub.group(str(body.get("target", "")), changes))

    @routes.post("/api/smarthome/scene")
    async def smarthome_scene(req: web.Request) -> web.Response:
        hub, body = need_hub(), await body_of(req)
        return await hub_call(hub.run_scene(str(body.get("id", "")), body.get("pin")))

    @routes.get("/api/smarthome/camera.jpg")
    async def smarthome_camera_jpg(req: web.Request) -> web.Response:
        try:
            jpeg = await need_hub().camera(req.query.get("id", "")).snapshot()
        except KeyError:
            raise web.HTTPNotFound(text="Kamera nicht gefunden")
        except IntegrationError as err:
            raise web.HTTPBadGateway(text=str(err))
        return web.Response(body=jpeg, content_type="image/jpeg")

    @routes.get("/api/smarthome/camera.mjpg")
    async def smarthome_camera_mjpg(req: web.Request) -> web.StreamResponse:
        """Livebild als MJPEG (multipart/x-mixed-replace) – läuft in jedem <img>, auch in Safari 16."""
        try:
            feed = need_hub().camera(req.query.get("id", ""))
        except KeyError:
            raise web.HTTPNotFound(text="Kamera nicht gefunden")
        except IntegrationError as err:
            raise web.HTTPBadGateway(text=str(err))
        resp = web.StreamResponse(headers={"Content-Type": "multipart/x-mixed-replace; boundary=frame",
                                           "Cache-Control": "no-store"})
        await resp.prepare(req)
        try:
            async for jpeg in feed.frames():
                await resp.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                 + str(len(jpeg)).encode() + b"\r\n\r\n" + jpeg + b"\r\n")
        except (ConnectionResetError, asyncio.CancelledError):
            pass  # App geschlossen
        except IntegrationError:
            pass  # Kamera nicht erreichbar – Verbindung endet, die App zeigt das an
        return resp

    # --- Zugangsdaten vom iPhone eintragen (/zugang) -------------------------------------------------
    env_file = env_path or credentials.ENV_FILE

    @routes.get("/zugang")
    async def zugang_page(_: web.Request) -> web.FileResponse:
        return web.FileResponse(STATIC / "zugang.html", headers={"Cache-Control": "no-cache"})

    async def json_body(req: web.Request) -> dict:
        if req.content_type != "application/json":  # schützt vor Formularen fremder Seiten
            raise web.HTTPBadRequest(text="JSON erwartet")
        try:
            body = await req.json()
        except Exception:  # noqa: BLE001
            raise web.HTTPBadRequest(text="JSON erwartet")
        if not isinstance(body, dict):
            raise web.HTTPBadRequest(text="JSON-Objekt erwartet")
        return body

    def cred_status() -> dict:
        st = credentials.status(env_file)
        return {"pin_set": bool(pin), "fields": [
            {"name": n, "label": label, "secret": secret, "set": st[n]} for n, (label, secret) in credentials.FIELDS.items()]}

    @routes.get("/api/credentials")
    async def cred_list(_: web.Request) -> web.Response:
        return web.json_response(cred_status())

    @routes.post("/api/credentials")
    async def cred_save(req: web.Request) -> web.Response:
        if not pin:
            raise web.HTTPForbidden(text="Erst eine PIN für die App festlegen")
        body = await json_body(req)
        try:
            credentials.save(str(body.get("name", "")), str(body.get("value", "")), env_file)
        except credentials.CredentialError as exc:
            raise web.HTTPBadRequest(text=str(exc))
        ctl.event("info", f"Zugangsdaten gespeichert: {credentials.FIELDS[body['name']][0]}")
        return web.json_response(cred_status())

    @routes.post("/api/credentials/pin")
    async def cred_pin(req: web.Request) -> web.Response:
        if pin:  # eine bestehende PIN lässt sich hier nicht ändern
            raise web.HTTPForbidden(text="Die App hat schon eine PIN")
        body = await json_body(req)
        try:
            credentials.save(credentials.PIN_NAME, str(body.get("pin", "")), env_file)
        except credentials.CredentialError as exc:
            raise web.HTTPBadRequest(text=str(exc))
        ctl.event("info", "App-PIN festgelegt – Dienst startet neu")
        restart()
        return web.json_response({"ok": True, "restart": True})

    @routes.post("/api/restart")
    async def restart_service(req: web.Request) -> web.Response:
        if not pin:
            raise web.HTTPForbidden(text="Neustart über die App nur mit PIN")
        await json_body(req)
        ctl.event("info", "Neustart über die App")
        restart()
        return web.json_response({"ok": True})

    app = web.Application(middlewares=[auth])
    app.add_routes(routes)
    return app
