"""Zentrale der Home-App: sammelt alle Geräte, Räume und Szenen und steuert sie."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import SmartHomeConfig
from .model import (
    CLEAN, BLIND, VIDEO, BRIGHTNESS, COLOR_TEMP, DOOR, LIGHT, LOCK, LOCKING, ON_OFF, OPEN, PLAYBACK, PLUG, POSITION, POWER, PROGRAM,
    SPEAKER, SWITCH, VOLUME, SWITCHABLE, Device, Integration, IntegrationError, Scene, clamp,
)

log = logging.getLogger(__name__)

GROUPS = {
    "all": SWITCHABLE,
    "all_lights": (LIGHT,),
    "all_plugs": (PLUG,),
    "all_switches": (SWITCH,),
    "all_speakers": (SPEAKER,),
}
NO_ROOM = "Ohne Raum"


class PinRequired(Exception):
    pass


class HomeHub:
    def __init__(
        self,
        cfg: SmartHomeConfig,
        integrations: list[Integration],
        *,
        unlock_pin: str | None = None,
        on_event: Callable[[str, str], None] | None = None,
        boost: Callable[[float, float], Awaitable[None]] | None = None,
        layout_path: Path | None = None,
    ):
        self.cfg = cfg
        # In der App gesetzte Favoriten (geordnet). None = noch nie geändert → favorite=true aus der config.toml
        self.layout_path = layout_path
        self.favorites: list[str] | None = self._load_favorites()
        self.integrations = {i.key: i for i in integrations}
        self.unlock_pin = cfg.unlock_pin or unlock_pin
        self.on_event = on_event
        self.boost = boost
        self.devices: dict[str, Device] = {}
        self.scenes: dict[str, Scene] = {}
        self.status_by_integration: dict[str, dict[str, Any]] = {
            i.key: {"title": i.title, "online": False, "error": None, "updated": None} for i in integrations
        }
        for n, s in enumerate(cfg.scenes):
            sid = f"local:{n}"
            self.scenes[sid] = Scene(sid, "local", str(n), s.name, s.icon)
        self.problems: list[str] = []
        self._tasks: list[asyncio.Task] = []
        self._refresh: dict[str, asyncio.Event] = {k: asyncio.Event() for k in self.integrations}

    # --- Lebenszyklus -----------------------------------------------------------------------------

    async def start(self) -> None:
        for integ in self.integrations.values():
            self._tasks.append(asyncio.create_task(self._run(integ), name=f"home-{integ.key}"))

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            try:
                await t
            except (asyncio.CancelledError, Exception):
                pass
        for integ in self.integrations.values():
            try:
                await integ.stop()
            except Exception:  # noqa: BLE001
                log.exception("Fehler beim Beenden von %s", integ.key)

    def event(self, level: str, message: str) -> None:
        if self.on_event:
            self.on_event(level, message)
        else:
            getattr(log, "warning" if level == "warn" else level, log.info)(message)

    async def _run(self, integ: Integration) -> None:
        st = self.status_by_integration[integ.key]
        started = False
        backoff = 10.0
        rounds = 0
        while True:
            try:
                if not started:
                    await integ.start()
                    started = True
                await self.refresh(integ, with_scenes=rounds % 20 == 0)
                rounds += 1
                if st["error"] or not st["online"]:
                    self.event("info", f"{integ.title}: verbunden")
                st.update(online=True, error=None)
                backoff = 10.0
                wait = integ.poll_s
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001
                msg = str(err) or err.__class__.__name__
                if msg != st["error"]:
                    self.event("error", f"{integ.title}: {msg}")
                st.update(online=False, error=msg)
                for d in self.devices.values():
                    if d.integration == integ.key:
                        d.online = False
                wait = backoff
                backoff = min(backoff * 2, 300.0)
            ev = self._refresh[integ.key]
            try:
                await asyncio.wait_for(ev.wait(), timeout=wait)
            except asyncio.TimeoutError:
                pass
            ev.clear()

    async def refresh(self, integ: Integration, with_scenes: bool = True) -> None:
        devices = await integ.devices()
        fresh: dict[str, Device] = {}
        for d in devices:
            o = self.cfg.devices.get(d.id)
            if o:
                d.name = o.name or d.name
                d.room = o.room or d.room
                d.kind = o.kind or d.kind
                d.hidden = o.hidden
                d.favorite = o.favorite
            fresh[d.id] = d
        for key in [k for k, d in self.devices.items() if d.integration == integ.key and k not in fresh]:
            del self.devices[key]
        self.devices.update(fresh)
        if with_scenes:
            scenes = await integ.scenes()
            for key in [k for k, s in self.scenes.items() if s.integration == integ.key]:
                del self.scenes[key]
            self.scenes.update({s.id: s for s in scenes})
        self.status_by_integration[integ.key]["updated"] = datetime.now(timezone.utc).isoformat()

    def poke(self, integration: str, delay: float = 1.5) -> None:
        """Nach einer Änderung bald neu abfragen, um den echten Zustand zu sehen."""
        ev = self._refresh.get(integration)
        if ev is not None:
            asyncio.get_running_loop().call_later(delay, ev.set)

    # --- Favoriten (in der App sortierbar) ----------------------------------------------------------

    def _load_favorites(self) -> list[str] | None:
        if not self.layout_path or not self.layout_path.exists():
            return None
        try:
            favs = json.loads(self.layout_path.read_text()).get("favorites")
        except (OSError, ValueError, AttributeError) as err:
            log.warning("Favoriten nicht lesbar (%s): %s", self.layout_path, err)
            return None
        return [str(f) for f in favs] if isinstance(favs, list) else None

    def favorite_ids(self) -> list[str]:
        if self.favorites is not None:
            return list(self.favorites)
        return [d.id for d in sorted(self.devices.values(), key=lambda d: (d.room or "~", d.name.lower())) if d.favorite]

    def set_favorites(self, ids: Any) -> dict[str, Any]:
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids) or len(ids) > 200:
            raise ValueError("Liste von Geräte-IDs erwartet")
        # Unbekannte IDs behalten (Gerät vielleicht gerade offline), doppelte entfernen
        self.favorites = list(dict.fromkeys(ids))
        if self.layout_path:
            self.layout_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.layout_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"favorites": self.favorites}, ensure_ascii=False, indent=1))
            os.replace(tmp, self.layout_path)
        return {"favorites": self.favorites}

    # --- Abfragen ---------------------------------------------------------------------------------

    def visible(self) -> list[Device]:
        return [d for d in self.devices.values() if not d.hidden]

    def rooms(self) -> list[str]:
        names = {d.room or NO_ROOM for d in self.visible()}
        order = [r for r in self.cfg.room_order if r in names]
        rest = sorted(n for n in names if n not in order and n != NO_ROOM)
        return order + rest + ([NO_ROOM] if NO_ROOM in names else [])

    def snapshot(self) -> dict[str, Any]:
        devs = sorted(self.visible(), key=lambda d: (d.room or "~", d.kind, d.name.lower()))
        on = lambda kind: sum(1 for d in devs if d.kind == kind and d.online and d.is_on)  # noqa: E731
        visible = {d.id for d in devs}
        favs = [f for f in self.favorite_ids() if f in visible]
        fav_set = set(favs)
        return {
            "rooms": self.rooms(),
            "devices": [{**d.to_dict(), "favorite": d.id in fav_set} for d in devs],
            "favorites": favs,
            "scenes": [s.to_dict() for s in self.scenes.values()],
            "integrations": [{"key": k, **v} for k, v in self.status_by_integration.items()],
            "summary": {
                "lights_on": on(LIGHT),
                "plugs_on": on(PLUG),
                "switches_on": on(SWITCH),
                "unlocked": sum(1 for d in devs if d.kind == LOCK and d.state.get("locked") is False),
                "playing": sum(1 for d in devs if d.kind == SPEAKER and d.state.get("playing")),
            },
            "pin_required": bool(self.unlock_pin),
            "problems": self.problems,
        }

    def get(self, device_id: str) -> Device:
        dev = self.devices.get(device_id)
        if dev is None:
            raise KeyError(device_id)
        return dev

    # --- Steuern ----------------------------------------------------------------------------------

    def _check_pin(self, pin: str | None) -> None:
        if self.unlock_pin and not hmac.compare_digest(str(pin or ""), self.unlock_pin):
            raise PinRequired("PIN falsch oder fehlt")

    @staticmethod
    def _clean(dev: Device, changes: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if "on" in changes and ON_OFF in dev.caps:
            out["on"] = bool(changes["on"])
        if "brightness" in changes and BRIGHTNESS in dev.caps:
            out["brightness"] = round(clamp(float(changes["brightness"]), 1, 100))
            out.setdefault("on", True)
        if "color_temp" in changes and COLOR_TEMP in dev.caps:
            lo = dev.state.get("color_temp_min", 2200)
            hi = dev.state.get("color_temp_max", 4000)
            out["color_temp"] = round(clamp(float(changes["color_temp"]), lo, hi))
        if "position" in changes and POSITION in dev.caps:
            out["position"] = round(clamp(float(changes["position"]), 0, 100))
        if "locked" in changes and LOCKING in dev.caps:
            out["locked"] = bool(changes["locked"])
        if "power" in changes and POWER in dev.caps:
            out["power"] = bool(changes["power"])
        if "volume" in changes and VOLUME in dev.caps:
            out["volume"] = round(clamp(float(changes["volume"]), 0, 100))
        if "muted" in changes and VOLUME in dev.caps:
            out["muted"] = bool(changes["muted"])
        if "playing" in changes and PLAYBACK in dev.caps:
            out["playing"] = bool(changes["playing"])
        return out

    async def set(self, device_id: str, changes: dict[str, Any], pin: str | None = None) -> Device:
        dev = self.get(device_id)
        clean = self._clean(dev, changes)
        if not clean:
            raise IntegrationError(f"{dev.name}: diese Änderung wird nicht unterstützt")
        if clean.get("locked") is False:
            self._check_pin(pin)
        integ = self.integrations[dev.integration]
        await integ.set(dev, clean)
        dev.state.update(clean)
        if "locked" in clean:
            self.event("warn" if not clean["locked"] else "info", f"{dev.name} {'verriegelt' if clean['locked'] else 'entriegelt'}")
        self.poke(dev.integration)
        return dev

    async def action(
        self, device_id: str, action: str, pin: str | None = None, params: dict[str, Any] | None = None
    ) -> Device:
        dev = self.get(device_id)
        params = params or {}
        if action in ("clean", "pause", "resume", "dock", "locate"):
            if CLEAN not in dev.caps:
                raise IntegrationError(f"{dev.name} ist kein Saugroboter")
        elif action in ("join", "unjoin"):
            if PLAYBACK not in dev.caps:
                raise IntegrationError(f"{dev.name} lässt sich nicht gruppieren")
        elif action in ("next", "previous", "favorite"):
            if PLAYBACK not in dev.caps:
                raise IntegrationError(f"{dev.name} spielt keine Musik ab")
            if action == "favorite" and not params.get("favorite"):
                raise IntegrationError("Kein Favorit gewählt")
        elif action == "open":
            if OPEN not in dev.caps:
                raise IntegrationError(f"{dev.name} lässt sich nicht öffnen")
            self._check_pin(pin)
        elif action == "stop":
            if PROGRAM not in dev.caps:
                raise IntegrationError(f"{dev.name}: kein Programm, das gestoppt werden kann")
        elif action == "toggle":
            if ON_OFF not in dev.caps:
                raise IntegrationError(f"{dev.name} lässt sich nicht schalten")
            return await self.set(device_id, {"on": not dev.is_on})
        else:
            raise IntegrationError(f"Unbekannte Aktion {action!r}")
        await self.integrations[dev.integration].action(dev, action, params)
        if action == "open":
            self.event("warn", f"{dev.name}: Tür geöffnet")
        self.poke(dev.integration)
        return dev

    def camera(self, device_id: str):
        """Bildquelle einer Kamera (hat ``snapshot()`` und ``frames()``)."""
        dev = self.get(device_id)
        if VIDEO not in dev.caps:
            raise IntegrationError(f"{dev.name} ist keine Kamera")
        integ = self.integrations[dev.integration]
        if not hasattr(integ, "camera"):
            raise IntegrationError(f"{dev.name}: kein Kamerabild verfügbar")
        return integ.camera(dev.native_id)

    def resolve(self, target: str) -> list[Device]:
        """Ziele: all, all_lights, all_plugs, all_switches, room:<Name>[:light|plug|switch], <Geräte-ID>."""
        devs = [d for d in self.visible() if d.online]
        if target in GROUPS:
            return [d for d in devs if d.kind in GROUPS[target]]
        if target.startswith("room:"):
            room, _, kind = target[5:].partition(":")
            kinds = tuple(kind.split(",")) if kind else SWITCHABLE + (BLIND,)
            return [d for d in devs if (d.room or NO_ROOM) == room and d.kind in kinds]
        dev_id = target.removeprefix("device:")
        if dev_id in self.devices:
            return [self.devices[dev_id]]
        raise IntegrationError(f"Unbekanntes Ziel {target!r}")

    async def group(self, target: str, changes: dict[str, Any]) -> dict[str, Any]:
        """Viele Geräte auf einmal schalten. Schlösser und Türöffner sind hier bewusst ausgenommen."""
        targets = [d for d in self.resolve(target) if d.kind not in (LOCK, DOOR)]
        if changes.get("locked") is False:
            raise IntegrationError("Entriegeln geht nur einzeln")
        sem = asyncio.Semaphore(6)

        async def one(d: Device) -> str | None:
            clean = self._clean(d, changes)
            if not clean:
                return None
            async with sem:
                try:
                    await self.integrations[d.integration].set(d, clean)
                    d.state.update(clean)
                    return None
                except Exception as err:  # noqa: BLE001
                    return f"{d.name}: {err}"

        errors = [e for e in await asyncio.gather(*(one(d) for d in targets)) if e]
        for key in {d.integration for d in targets}:
            self.poke(key)
        return {"count": len(targets) - len(errors), "errors": errors}

    async def run_scene(self, scene_id: str, pin: str | None = None) -> dict[str, Any]:
        scene = self.scenes.get(scene_id)
        if scene is None:
            raise KeyError(scene_id)
        if scene.integration != "local":
            await self.integrations[scene.integration].run_scene(scene.native_id)
            self.poke(scene.integration, 2.0)
            self.event("info", f"Szene „{scene.name}“ ausgeführt")
            return {"count": 1, "errors": []}
        errors: list[str] = []
        count = 0
        for step in self.cfg.scenes[int(scene.native_id)].actions:
            try:
                count += await self._scene_step(step, pin)
            except PinRequired:
                raise
            except Exception as err:  # noqa: BLE001
                errors.append(str(err))
        self.event("warn" if errors else "info", f"Szene „{scene.name}“ ausgeführt" + (f" ({len(errors)} Fehler)" if errors else ""))
        return {"count": count, "errors": errors}

    async def _scene_step(self, step: dict[str, Any], pin: str | None) -> int:
        if "delay_s" in step:
            await asyncio.sleep(clamp(float(step["delay_s"]), 0, 600))
            return 0
        if "scene" in step:
            await self.run_scene(str(step["scene"]), pin)
            return 1
        if "boost" in step:
            if self.boost is None:
                raise IntegrationError("Boost nicht verfügbar")
            b = step["boost"] if isinstance(step["boost"], dict) else {}
            await self.boost(float(b.get("minutes", 20)), float(b.get("watts", 800)))
            return 1
        changes = {k: v for k, v in step.items() if k in ("on", "brightness", "color_temp", "position", "locked", "power", "volume", "playing")}
        if "device" in step:
            dev = self.get(str(step["device"]))
            if step.get("action"):
                params = {k: step[k] for k in ("favorite", "rooms", "to") if k in step}
                await self.action(dev.id, str(step["action"]), pin, params)
            else:
                await self.set(dev.id, changes, pin)
            return 1
        if "target" in step:
            res = await self.group(str(step["target"]), changes)
            if res["errors"]:
                raise IntegrationError("; ".join(res["errors"]))
            return res["count"]
        raise IntegrationError(f"Unverständlicher Szenen-Schritt: {step}")
