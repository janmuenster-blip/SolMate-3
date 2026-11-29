"""Kommandozeile: ``solmate-os run|status|set|boost``."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import logging
import os
import signal
from pathlib import Path

import aiohttp
from aiohttp import web

from .backend import SolMateBackend
from .client import SolMateClient, SolMateError, TokenStore
from .config import Config, HomeDevice
from .controller import Controller
from .ecoflow import EcoFlowClient, SimulatedStream
from .home import HomeService, parse_device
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
    try:
        await backend.start()
    except Exception as exc:
        # SolMate nicht erreichbar (offline, Kabel/WLAN weg): Dienst trotzdem starten. Die Regelung
        # versucht es mit wachsendem Abstand erneut; Hausansicht (Müll, Steckdosen, Tarif …) läuft weiter.
        logging.warning("SolMate beim Start nicht erreichbar, neuer Versuch läuft im Hintergrund: %s", exc)
        storage.add_event("warn", f"SolMate beim Start nicht erreichbar: {exc}")
    stream = make_stream(cfg, backend)
    if stream is not None:
        await stream.start()
    ctl = Controller(cfg, backend, storage, stream=stream)
    await ctl.start()
    home = HomeService(cfg, storage, ctl)
    await home.start()
    runner = web.AppRunner(create_app(ctl, home))
    await runner.setup()
    await web.TCPSite(runner, cfg.host, cfg.port).start()
    logging.info("Weboberfläche: http://%s:%s  ·  Hausansicht fürs iPad: http://%s:%s/haus",
                 cfg.host, cfg.port, cfg.host, cfg.port)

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
    await home.stop()
    await ctl.stop()
    await backend.stop()
    if stream is not None:
        await stream.stop()
    storage.close()


async def ecoflow_tool(cfg: Config, action: str, sn: str | None = None) -> None:
    client = make_ecoflow_client(cfg)
    await client.start()
    try:
        if action == "ecoflow-devices":
            for dev in await client.device_list():
                print(f"{dev.get('sn')}  {dev.get('productName', '')}  {dev.get('deviceName', '')}  online={dev.get('online')}")
            print("\nWeitere Stream-Einheiten und PowerStream für die Hausansicht unter [[home.devices]] eintragen.")
        elif sn:  # beliebiges Gerät, z. B. PowerStream
            raw = await client.quota_all(sn)
            print(json.dumps(raw, indent=2, ensure_ascii=False))
            dev = next((d for d in cfg.home.devices if d.sn == sn), HomeDevice(sn))
            print("\nErkannt:", json.dumps(parse_device(dev, raw), indent=2, ensure_ascii=False))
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
    try:
        await backend.start()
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


def explain(exc: BaseException, cfg: Config) -> str:
    """Kurze, verständliche Fehlermeldung statt eines Python-Tracebacks."""
    text = str(exc)
    if "SolmateNotConnected" in text:
        return (
            f"Der EET-Server erreicht den SolMate {cfg.serial} gerade nicht (SolmateNotConnected).\n"
            "Der SolMate hat vermutlich keine Internetverbindung: WLAN-Empfang prüfen, Gerät neu starten,\n"
            "oder im Heimnetz direkt verbinden ([device] mode = \"local\")."
        )
    if isinstance(exc, aiohttp.ClientConnectorDNSError) or "nodename nor servname" in text:
        host = getattr(getattr(exc, "_conn_key", None), "host", None) or "der Name"
        return (
            f"{host} wurde im Netz nicht gefunden.\n"
            "Ist der SolMate im selben Netz? Dann seine IP-Adresse eintragen: "
            "[device] uri = \"ws://<IP>:9124/\""
        )
    if isinstance(exc, (aiohttp.ClientConnectorError, ConnectionError, OSError, asyncio.TimeoutError)):
        return f"Keine Verbindung: {text or type(exc).__name__}"
    if isinstance(exc, SolMateError):
        return f"SolMate meldet: {text}"
    return f"{type(exc).__name__}: {text}"


ENV_FILE = Path.home() / ".config" / "solmate-os" / "env"


def load_env_file(path: Path = ENV_FILE) -> None:
    """Liest Passwörter/Schlüssel aus ~/.config/solmate-os/env (KEY='wert'), falls nicht schon gesetzt.

    So funktionieren auch einzelne Befehle (status, ecoflow-devices …) ohne vorheriges ``set -a; . env``.
    Bereits gesetzte Umgebungsvariablen haben Vorrang.
    """
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    values: dict[str, str] = {}
    for line in lines:  # wie in der Shell: spätere Zeilen überschreiben frühere
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip().removeprefix("export ").strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        if key.isidentifier() and value:
            values[key] = value
    for key, value in values.items():
        os.environ.setdefault(key, value)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="solmate-os", description="Steuerung für den EET SolMate 3")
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
    d = sub.add_parser("ecoflow-dump", help="Rohdaten des Stream oder eines anderen Geräts anzeigen (zur Fehlersuche)")
    d.add_argument("sn", nargs="?", help="Seriennummer, z. B. des PowerStream (Standard: stream_sn)")
    args = p.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    load_env_file()
    cfg = Config.load(args.config)
    if args.cmd.startswith("ecoflow-"):
        asyncio.run(ecoflow_tool(cfg, args.cmd, getattr(args, "sn", None)))
        return
    if cfg.mode != "simulator" and not cfg.password and not TokenStore(cfg.token_path).get(
        f"{cfg.mode}:{cfg.serial}"
    ):
        cfg.password = getpass.getpass(f"Passwort für SolMate {cfg.serial}: ")

    if args.cmd == "run":
        asyncio.run(run_service(cfg))
        return
    try:
        asyncio.run(one_shot(cfg, args.cmd, args))
    except (SolMateError, aiohttp.ClientError, OSError, asyncio.TimeoutError) as exc:
        if args.verbose:
            raise
        raise SystemExit(f"Fehler: {explain(exc, cfg)}\n(Details mit: solmate-os -v …)")


if __name__ == "__main__":
    main()
