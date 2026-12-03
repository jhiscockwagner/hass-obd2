"""A fake ESPHome device and API client for tests (no network, no hardware)."""

from __future__ import annotations

from collections.abc import Callable
import json
from typing import Any

from aioesphomeapi import (
    DeviceInfo,
    SensorInfo,
    SensorState,
    TextSensorInfo,
    TextSensorState,
    UserService,
)

from custom_components.hass_obd2.firmware.generator import command_hash

MAC = "AA:BB:CC:DD:EE:FF"
FORMATTED_MAC = "aa:bb:cc:dd:ee:ff"


class FakeDevice:
    """The device side of the connection."""

    def __init__(self) -> None:
        self.name = "obd2-board"
        self.mac = MAC
        self.online = True
        self.state_callback: Callable[[Any], None] | None = None
        self.reconnect: FakeReconnectLogic | None = None
        self.service_calls: list[str] = []
        self.keys: dict[str, int] = {}
        self.initial_states: list[Any] = []
        self.has_vin_sensor = False
        self.has_clear_service = True
        self.connects = 0
        self.started = False
        self.stopped = False
        self.raise_on_connect: Exception | None = None
        self._next_key = 1
        self.add_entity("OBD2 status")
        self.add_entity("OBD2 supply voltage", sensor=True)

    def add_entity(self, name: str, *, sensor: bool = False) -> int:
        key = self._next_key
        self._next_key += 1
        self.keys[name] = key
        self.sensor_names = getattr(self, "sensor_names", set())
        if sensor:
            self.sensor_names.add(name)
        return key

    def expose_commands(self, command_keys: list[str]) -> None:
        for key in command_keys:
            name = f"OBD2 raw {command_hash(key)}"
            if name not in self.keys:
                self.add_entity(name)

    def expose_vin(self) -> None:
        self.has_vin_sensor = True
        self.add_entity("OBD2 VIN")

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(name=self.name, mac_address=self.mac)

    @property
    def entities(self) -> list[Any]:
        result = []
        for name, key in self.keys.items():
            if name in self.sensor_names:
                result.append(
                    SensorInfo(
                        object_id=name.lower().replace(" ", "_"), key=key, name=name
                    )
                )
            else:
                result.append(
                    TextSensorInfo(
                        object_id=name.lower().replace(" ", "_"), key=key, name=name
                    )
                )
        return result

    @property
    def services(self) -> list[UserService]:
        return (
            [UserService(name="obd2_clear_vin", key=99)]
            if self.has_clear_service
            else []
        )

    def push_text(self, name: str, text: str) -> None:
        state = TextSensorState(key=self.keys[name], state=text)
        if self.state_callback:
            self.state_callback(state)
        else:
            self.initial_states.append(state)

    def push_raw(self, command_key: str, uptime_ms: int, payload_hex: str) -> None:
        self.push_text(
            f"OBD2 raw {command_hash(command_key)}", f"{uptime_ms}:{payload_hex}"
        )

    def push_status(self, uptime_ms: int, bus: str = "active", errors: int = 0) -> None:
        self.push_text(
            "OBD2 status",
            json.dumps(
                {
                    "v": 1,
                    "up": uptime_ms,
                    "bus": bus,
                    "req": 10,
                    "ok": 9,
                    "err": errors,
                    "to": 1,
                    "cmds": 3,
                }
            ),
        )

    def push_supply(self, volts: float) -> None:
        state = SensorState(key=self.keys["OBD2 supply voltage"], state=volts)
        assert self.state_callback
        self.state_callback(state)

    async def go_offline(self) -> None:
        assert self.reconnect
        self.online = False
        self.state_callback = None
        await self.reconnect.on_disconnect(False)

    async def go_online(self) -> None:
        assert self.reconnect
        self.online = True
        await self.reconnect.on_connect()


class FakeAPIClient:
    """Stands in for aioesphomeapi.APIClient."""

    device: FakeDevice

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.args = args
        self.kwargs = kwargs

    async def device_info_and_list_entities(self):
        return self.device.device_info, self.device.entities, self.device.services

    def subscribe_states(self, callback: Callable[[Any], None]) -> None:
        self.device.state_callback = callback
        pending, self.device.initial_states = self.device.initial_states, []
        for state in pending:
            callback(state)

    async def execute_service(self, service: UserService, data: dict[str, Any]) -> None:
        self.device.service_calls.append(service.name)

    async def connect(self, login: bool = False) -> None:
        if self.device.raise_on_connect:
            raise self.device.raise_on_connect

    async def device_info(self) -> DeviceInfo:
        return self.device.device_info

    async def disconnect(self, force: bool = False) -> None:
        self.device.state_callback = None


class FakeReconnectLogic:
    """Stands in for aioesphomeapi.ReconnectLogic."""

    device: FakeDevice

    def __init__(self, *, client, on_connect, on_disconnect, **kwargs: Any) -> None:
        self.client = client
        self.on_connect = on_connect
        self.on_disconnect = on_disconnect
        self.device.reconnect = self

    async def start(self) -> None:
        self.device.started = True
        if self.device.online:
            self.device.connects += 1
            await self.on_connect()

    async def stop(self) -> None:
        self.device.stopped = True
