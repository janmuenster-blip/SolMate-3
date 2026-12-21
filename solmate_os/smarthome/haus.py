"""Steckdosen der Hausansicht (Shelly und EcoFlow Smart Plugs) im Smart Home zeigen und schalten."""

from __future__ import annotations

from typing import Any

from .model import ON_OFF, PLUG, Device, IntegrationError, Scene


class HausPlugs:
    """Nutzt den vorhandenen Hausdienst (``solmate_os.home.HomeService``) – keine zweite Verbindung."""

    key = "haus"
    title = "Steckdosen (Shelly/EcoFlow)"
    poll_s = 10.0

    def __init__(self, service: Any, rooms: dict[str, str] | None = None):
        self.service = service
        self.rooms = rooms or {}

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    async def devices(self) -> list[Device]:
        try:
            consumers = self.service.summary()["consumers"]
        except Exception as err:  # noqa: BLE001
            raise IntegrationError(f"Hausansicht: {err}") from err
        out = []
        for c in consumers:
            name = c["name"]
            state: dict[str, Any] = {"on": bool(c.get("switch_on")), "power_w": c.get("power_w")}
            if c.get("today_kwh") is not None:
                state["today_kwh"] = c["today_kwh"]
            out.append(Device(
                id=f"haus:{name}", integration=self.key, native_id=name, name=name, kind=PLUG,
                room=self.rooms.get(name), online=bool(c.get("online")),
                caps={ON_OFF} if c.get("switchable") else set(), state=state,
                model="Shelly" if c.get("source") == "shelly" else "EcoFlow Smart Plug",
            ))
        return out

    async def scenes(self) -> list[Scene]:
        return []

    async def set(self, device: Device, changes: dict[str, Any]) -> None:
        if "on" not in changes:
            raise IntegrationError("Steckdose kann nur ein- und ausgeschaltet werden")
        if ON_OFF not in device.caps:
            raise IntegrationError(f"„{device.name}“ ist nicht zum Schalten freigegeben (switchable = true)")
        try:
            await self.service.set_plug(device.native_id, bool(changes["on"]))
        except (KeyError, PermissionError) as err:
            raise IntegrationError(str(err)) from err

    async def action(self, device: Device, action: str, params: dict[str, Any]) -> dict[str, Any] | None:
        raise IntegrationError(f"Aktion „{action}“ gibt es für Steckdosen nicht")

    async def run_scene(self, scene: Scene) -> None:
        raise IntegrationError("Keine Szenen")
