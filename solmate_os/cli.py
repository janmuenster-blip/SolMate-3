"""Kommandozeile: ``solmate-os run|status|set|boost``."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import logging
import signal
from pathlib import Path

from aiohttp import web

from .backend import SolMateBackend
from .client import SolMateClient, TokenStore
from .config import Config
from .controller import Controller
from .ecoflow import EcoFlowClient, SimulatedStream
from .home import build_hub
from .simulator import SimulatedSolMate
from .storage import Storage
from .web import create_app


def make_backend(cfg: Config) -> SolMateBackend:
    if cfg.mode == "simulator":
        return SimulatedSolMate(
            cfg.serial,
            capacity_wh=cfg.sim_capacity_wh,
            pv_peak_w=cfg.sim_pv_peak_w,
            inverter_limit_w=cfg.legal_limit_w,
            speed=cfg.sim_speed,
        )
    return SolMateClient(
        cfg.serial,
        cfg.password,
        local=cfg.mode == "local",
        uri=cfg.uri,
        token_store=TokenStore(cfg.token_path),
    )


def make_stream(cfg: Config, solmate: SolMateBackend):
    if cfg.ecoflow_mode == "simulator":
        if not isinstance(solmate, SimulatedSolMate):
            raise SystemExit("Der EcoFlow-Simulator funktioniert nur zusammen mit dem SolMate-Simulator.")
        return SimulatedStream(solmate)
    if cfg.ecoflow_mode == "cloud":
        return make_ecoflow_client(cfg)
    return None


def make_ecoflow_client(cfg: Config) -> EcoFlowClient:
    if not (cfg.ecoflow_access_key and cfg.ecoflow_secret_key):
        raise SystemExit("EcoFlow: access_key und secret_key fehlen (config.toml oder ECOFLOW_ACCESS_KEY/ECOFLOW_SECRET_KEY).")
    return EcoFlowClient(
        cfg.ecoflow_access_key,
        cfg.ecoflow_secret_key,
        cfg.ecoflow_stream_sn,
        cfg.ecoflow_meter_sn,
        host=cfg.ecoflow_host,
        grid_import_positive=cfg.ecoflow_grid_import_positive,
    )


async def run_service(cfg: Config) -> None:
    backend = make_backend(cfg)
    storage = Storage(cfg.db_path)
    await backend.start()
    stream = make_stream(cfg, backend)
    if stream is not None:
        await stream.start()
    ctl = Controller(cfg, backend, storage, stream=stream)
    await ctl.start()
    home = build_hub(cfg.home, cfg.token_path, unlock_pin=cfg.pin, on_event=ctl.event, boost=ctl.start_boost)
    if home is not None:
        await home.start()
    runner = web.AppRunner(create_app(ctl, home))
    await runner.setup()
    await web.TCPSite(runner, cfg.host, cfg.port).start()
    logging.info("Weboberfläche: http://%s:%s", cfg.host, cfg.port)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:  # Windows
            pass
    await stop.wait()
    logging.info("Beende …")
    await runner.cleanup()
    if home is not None:
        await home.stop()
    await ctl.stop()
    await backend.stop()
    if stream is not None:
        await stream.stop()
    storage.close()


async def ecoflow_tool(cfg: Config, action: str) -> None:
    client = make_ecoflow_client(cfg)
    await client.start()
    try:
        if action == "ecoflow-devices":
            for dev in await client.device_list():
                print(f"{dev.get('sn')}  {dev.get('productName', '')}  {dev.get('deviceName', '')}  online={dev.get('online')}")
        else:
            if not cfg.ecoflow_stream_sn:
                raise SystemExit("stream_sn fehlt in der config.toml")
            raw = await client.quota_all(cfg.ecoflow_stream_sn)
            print(json.dumps(raw, indent=2, ensure_ascii=False))
            state = await client.get_state()
            print("\nErkannt:", json.dumps(state.to_dict(), indent=2, ensure_ascii=False))
    finally:
        await client.stop()


async def one_shot(cfg: Config, action: str, args: argparse.Namespace) -> None:
    backend = make_backend(cfg)
    await backend.start()
    try:
        if action == "status":
            live = await backend.get_live_values()
            settings = await backend.get_injection_settings()
            print(json.dumps({"live": live.to_dict(), "settings": settings.to_dict()}, indent=2, ensure_ascii=False))
        elif action == "set":
            if args.max is not None:
                await backend.set_max_injection(min(args.max, cfg.legal_limit_w))
            if args.min is not None:
                await backend.set_min_injection(min(args.min, cfg.legal_limit_w))
            if args.reserve is not None:
                await backend.set_min_battery_percent(args.reserve)
            print("OK")
        elif action == "boost":
            await backend.set_boost(int(args.minutes * 60), min(args.watts, cfg.legal_limit_w))
            print("OK")
    finally:
        await backend.stop()


async def home_tool(cfg: Config, args: argparse.Namespace) -> None:
    """Einrichtung der Smart-Home-Anbindungen (Koppeln, Anmelden, Geräte auflisten)."""
    from .home import Secrets, make_integrations
    from .home.model import IntegrationError

    secrets = Secrets(cfg.token_path)
    h = cfg.home
    cmd = args.cmd
    try:
        if cmd == "ikea-pair":
            from .home import dirigera

            host = args.host or (h.ikea or {}).get("host")
            if not host:
                raise SystemExit("Bitte --host <IP des DIRIGERA> angeben")

            async def wait() -> None:
                await asyncio.to_thread(input, "Jetzt die Aktionstaste unten am DIRIGERA drücken, dann Enter … ")

            token = await dirigera.pair(host, wait)
            secrets.save(f"ikea:{host}", {"token": token})
            print(f"Gekoppelt. Token gespeichert in {cfg.token_path}")
        elif cmd in ("aqara-login", "aqara-resources"):
            from .home.aqara import AqaraCloud

            if h.aqara is None:
                raise SystemExit("Abschnitt [home.aqara] fehlt in der config.toml")
            aq = AqaraCloud(h.aqara, *secrets.loader("aqara"))
            await aq.start()
            try:
                if cmd == "aqara-login":
                    account = args.account or h.aqara.get("account") or input("E-Mail oder Telefonnummer des Aqara-Kontos: ")
                    await aq.request_code(account)
                    code = (await asyncio.to_thread(input, "Bestätigungscode (per E-Mail/SMS): ")).strip()
                    await aq.login(account, code)
                    print("Angemeldet. Geräte:")
                    for d in await aq.devices():
                        print(f"  {d.id:40} {d.kind:9} {d.room or '-':15} {d.name}  ({d.model})")
                else:
                    dids = [args.did] if args.did else [d["did"] for d in await aq._paged("query.device.info", {"dids": [], "positionId": ""})]
                    values = await aq.resource_values(dids)
                    for did in dids:
                        print(did, aq._models.get(did, ""))
                        for rid, val in sorted(values.get(did, {}).items()):
                            print(f"    {rid:12} = {val}")
            finally:
                await aq.stop()
        elif cmd == "homeconnect-login":
            from .home.homeconnect import device_login

            if h.homeconnect is None:
                raise SystemExit("Abschnitt [home.homeconnect] fehlt in der config.toml")

            def show(url: str, code: str) -> None:
                print(f"Bitte im Browser öffnen: {url}\nCode (falls gefragt): {code}\nWarte auf Freigabe …")

            tokens = await device_login(h.homeconnect["client_id"], h.homeconnect.get("client_secret"), show)
            secrets.save("homeconnect", tokens)
            print("Angemeldet.")
        elif cmd in ("homekit-discover", "homekit-pair"):
            from .home import homekit

            path = Path((h.homekit or {}).get("pairing_file") or cfg.token_path.with_name("homekit.json")).expanduser()
            if cmd == "homekit-discover":
                for d in await homekit.discover(path):
                    print(f"{d['id']}  {'gekoppelt  ' if d['paired'] else 'frei       '} {d['name']}  {d['model']}  ({d['category']})")
                print("\nFreie Geräte lassen sich koppeln: solmate-os homekit-pair <ID> <Code 123-45-678> <Name>")
            else:
                await homekit.pair(path, args.device, args.code, args.alias)
                print(f"„{args.alias}“ gekoppelt.")
        elif cmd == "comelit-doors":
            from .home.comelit import ComelitIntercom

            if h.comelit is None:
                raise SystemExit("Abschnitt [home.comelit] fehlt in der config.toml")
            for d in await ComelitIntercom(h.comelit).devices():
                print(f"  {d.id:30} {d.name}  ({d.state.get('door_type')})")
        elif cmd == "sonos-discover":
            from .home.sonos import ssdp_discover

            hosts = await ssdp_discover()
            print("Gefundene Sonos-Lautsprecher:", ", ".join(hosts) or "keine")
        elif cmd == "home-devices":
            integrations, problems = make_integrations(h, secrets, cfg.token_path.with_name("homekit.json"))
            for p in problems:
                print("!", p)
            for integ in integrations:
                print(f"== {integ.title}")
                try:
                    await integ.start()
                    for d in await integ.devices():
                        print(f"  {d.id:45} {d.kind:9} {d.room or '-':15} {d.name}")
                    for sc in await integ.scenes():
                        print(f"  {sc.id:45} {'szene':9} {'':15} {sc.name}")
                except IntegrationError as err:
                    print("  Fehler:", err)
                finally:
                    await integ.stop()
    except IntegrationError as err:
        raise SystemExit(f"Fehler: {err}") from err


HOME_COMMANDS = {"ikea-pair", "aqara-login", "aqara-resources", "homeconnect-login", "homekit-discover", "homekit-pair",
                 "comelit-doors", "sonos-discover", "home-devices"}


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="solmate-os", description="Home-App und Steuerung für den EET SolMate 3")
    p.add_argument("-c", "--config", type=Path, help="Pfad zur config.toml")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run", help="Dienst mit Automatik und Weboberfläche starten")
    sub.add_parser("status", help="Aktuelle Werte einmalig ausgeben")
    s = sub.add_parser("set", help="Einspeisegrenzen direkt setzen")
    s.add_argument("--min", type=float)
    s.add_argument("--max", type=float)
    s.add_argument("--reserve", type=float, help="Batteriereserve in Prozent")
    b = sub.add_parser("boost", help="Boost-Einspeisung starten (0 Minuten = beenden)")
    b.add_argument("minutes", type=float)
    b.add_argument("watts", type=float)
    sub.add_parser("ecoflow-devices", help="Geräte im EcoFlow-Konto auflisten (Seriennummern)")
    sub.add_parser("ecoflow-dump", help="Rohdaten des Stream anzeigen (zur Fehlersuche)")
    hp = sub.add_parser("ikea-pair", help="IKEA DIRIGERA koppeln")
    hp.add_argument("--host", help="IP-Adresse des DIRIGERA")
    a = sub.add_parser("aqara-login", help="Beim Aqara-Konto anmelden (Code per E-Mail/SMS)")
    a.add_argument("--account")
    r = sub.add_parser("aqara-resources", help="Ressourcen-Werte eines Aqara-Geräts anzeigen (z. B. Türschloss)")
    r.add_argument("did", nargs="?")
    sub.add_parser("homeconnect-login", help="Bei Home Connect anmelden")
    sub.add_parser("homekit-discover", help="HomeKit-Geräte im Netz suchen")
    k = sub.add_parser("homekit-pair", help="HomeKit-Gerät koppeln")
    k.add_argument("device", help="Geräte-ID aus homekit-discover")
    k.add_argument("code", help="HomeKit-Code, z. B. 123-45-678")
    k.add_argument("alias", help="frei wählbarer Name")
    sub.add_parser("comelit-doors", help="Türen der Comelit-Gegensprechanlage anzeigen")
    sub.add_parser("sonos-discover", help="Sonos-Lautsprecher im Netz suchen")
    sub.add_parser("home-devices", help="Alle Smart-Home-Geräte mit IDs auflisten")
    args = p.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    cfg = Config.load(args.config)
    if args.cmd in HOME_COMMANDS:
        asyncio.run(home_tool(cfg, args))
        return
    if args.cmd.startswith("ecoflow-"):
        asyncio.run(ecoflow_tool(cfg, args.cmd))
        return
    if cfg.mode != "simulator" and not cfg.password and not TokenStore(cfg.token_path).get(
        f"{cfg.mode}:{cfg.serial}"
    ):
        cfg.password = getpass.getpass(f"Passwort für SolMate {cfg.serial}: ")

    if args.cmd == "run":
        asyncio.run(run_service(cfg))
    else:
        asyncio.run(one_shot(cfg, args.cmd, args))


if __name__ == "__main__":
    main()
