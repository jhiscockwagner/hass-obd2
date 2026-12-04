"""The integration's own connection to the ESPHome device (native API)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
import json
import logging
import re

from aioesphomeapi import (
    APIClient,
    APIConnectionError,
    DeviceInfo,
    EntityState,
    InvalidAuthAPIError,
    InvalidEncryptionKeyAPIError,
    ReconnectLogic,
    RequiresEncryptionAPIError,
    SensorInfo,
    SensorState,
    TextSensorInfo,
    TextSensorState,
    UserService,
)
from homeassistant.components import zeroconf
from homeassistant.core import HomeAssistant

from ..const import (
    CLEAR_VIN_SERVICE,
    CONNECT_TIMEOUT,
    RAW_SENSOR_PREFIX,
    STATUS_SENSOR_NAME,
    SUPPLY_SENSOR_NAME,
    VIN_SENSOR_NAME,
)

_LOGGER = logging.getLogger(__name__)

_SAMPLE_RE = re.compile(r"^(\d+):([0-9A-Fa-f]*)$")
_RAW_NAME_RE = re.compile(rf"^{re.escape(RAW_SENSOR_PREFIX)}([0-9a-f]{{8}})$")
AUTH_ERRORS = (
    RequiresEncryptionAPIError,
    InvalidEncryptionKeyAPIError,
    InvalidAuthAPIError,
)


@dataclass(frozen=True, slots=True)
class DeviceStatus:
    """The status text sensor of the firmware."""

    uptime_ms: int
    bus: str
    requests: int = 0
    ok: int = 0
    errors: int = 0
    timeouts: int = 0
    commands: int = 0


def parse_status(text: str) -> DeviceStatus | None:
    """Parse the JSON status string, or return None if it is not understood."""
    try:
        data = json.loads(text)
        return DeviceStatus(
            uptime_ms=int(data["up"]),
            bus=str(data["bus"]),
            requests=int(data.get("req", 0)),
            ok=int(data.get("ok", 0)),
            errors=int(data.get("err", 0)),
            timeouts=int(data.get("to", 0)),
            commands=int(data.get("cmds", 0)),
        )
    except ValueError, KeyError, TypeError:
        return None


def parse_sample(text: str) -> tuple[int, bytes] | None:
    """Parse ``<uptime_ms>:<hex payload>``."""
    match = _SAMPLE_RE.match(text)
    if not match or len(match.group(2)) % 2:
        return None
    return int(match.group(1)), bytes.fromhex(match.group(2))


@dataclass(slots=True)
class LinkCallbacks:
    """What the owner of a link wants to hear about."""

    connected: Callable[[DeviceInfo], None] | None = None
    disconnected: Callable[[], None] | None = None
    sample: Callable[[str, int, bytes], None] | None = None
    status: Callable[[DeviceStatus], None] | None = None
    vin: Callable[[str], None] | None = None
    supply_voltage: Callable[[float], None] | None = None


@dataclass(slots=True)
class _Entities:
    raw: dict[int, str] = field(default_factory=dict)
    status: int | None = None
    vin: int | None = None
    supply: int | None = None
    clear_vin: UserService | None = None


class Obd2Link:
    """Connect to the device, subscribe to the OBD2 sensors and relay them."""

    def __init__(
        self,
        hass: HomeAssistant,
        *,
        host: str,
        port: int,
        noise_psk: str | None,
        device_name: str | None,
        expected_mac: str | None,
        callbacks: LinkCallbacks,
    ) -> None:
        """Initialize the link."""
        self._hass = hass
        self._host = host
        self._port = port
        self._noise_psk = noise_psk or None
        self._device_name = device_name
        self._expected_mac = expected_mac
        self._callbacks = callbacks
        self._client: APIClient | None = None
        self._reconnect: ReconnectLogic | None = None
        self._entities = _Entities()
        self.connected = False
        self.last_error: Exception | None = None

    @property
    def can_clear_vin(self) -> bool:
        """Return True if the device exposes the clear-VIN action."""
        return self._entities.clear_vin is not None

    @property
    def has_vin_sensor(self) -> bool:
        """Return True if the device runs the VIN probe firmware."""
        return self._entities.vin is not None

    async def async_start(self) -> None:
        """Create the client and start (re)connecting in the background."""
        zc = await zeroconf.async_get_async_instance(self._hass)
        self._client = APIClient(
            self._host,
            self._port,
            None,
            client_info="hass_obd2",
            zeroconf_instance=zc,
            noise_psk=self._noise_psk,
            expected_name=self._device_name,
            expected_mac=self._expected_mac,
        )
        self._reconnect = ReconnectLogic(
            client=self._client,
            on_connect=self._on_connect,
            on_disconnect=self._on_disconnect,
            on_connect_error=self._on_connect_error,
            zeroconf_instance=zc,
            name=self._device_name or self._host,
        )
        await self._reconnect.start()

    async def async_stop(self) -> None:
        """Stop reconnecting and close the connection."""
        if self._reconnect is not None:
            await self._reconnect.stop()
            self._reconnect = None
        if self._client is not None:
            await self._client.disconnect()
            self._client = None
        self.connected = False

    async def async_clear_vin(self) -> bool:
        """Call the device action that clears the one-shot VIN flag."""
        service = self._entities.clear_vin
        if self._client is None or service is None:
            return False
        try:
            await self._client.execute_service(service, {})
        except APIConnectionError as err:
            _LOGGER.debug("Could not clear the VIN flag: %s", err)
            return False
        return True

    async def _on_connect(self) -> None:
        client = self._client
        if client is None:
            return
        info, entities, services = await client.device_info_and_list_entities()
        found = _Entities()
        for entity in entities:
            if isinstance(entity, TextSensorInfo):
                if entity.name == STATUS_SENSOR_NAME:
                    found.status = entity.key
                elif entity.name == VIN_SENSOR_NAME:
                    found.vin = entity.key
                elif match := _RAW_NAME_RE.match(entity.name):
                    found.raw[entity.key] = match.group(1)
            elif isinstance(entity, SensorInfo) and entity.name == SUPPLY_SENSOR_NAME:
                found.supply = entity.key
        found.clear_vin = next(
            (s for s in services if s.name == CLEAR_VIN_SERVICE), None
        )
        self._entities = found
        client.subscribe_states(self._on_state)
        self.connected = True
        self.last_error = None
        if self._callbacks.connected:
            self._callbacks.connected(info)

    async def _on_disconnect(self, expected_disconnect: bool) -> None:
        self.connected = False
        if self._callbacks.disconnected:
            self._callbacks.disconnected()

    async def _on_connect_error(self, err: Exception) -> None:
        self.last_error = err

    def _on_state(self, state: EntityState) -> None:
        entities = self._entities
        if isinstance(state, TextSensorState):
            if state.missing_state:
                return
            if state.key in entities.raw:
                parsed = parse_sample(state.state)
                if parsed and self._callbacks.sample:
                    self._callbacks.sample(entities.raw[state.key], *parsed)
            elif state.key == entities.status:
                status = parse_status(state.state)
                if status and self._callbacks.status:
                    self._callbacks.status(status)
            elif (
                state.key == entities.vin
                and self._callbacks.vin
                and len(state.state) == 17
            ):
                self._callbacks.vin(state.state)
        elif (
            isinstance(state, SensorState)
            and state.key == entities.supply
            and not state.missing_state
            and self._callbacks.supply_voltage
        ):
            self._callbacks.supply_voltage(state.state)


async def async_test_connection(
    hass: HomeAssistant,
    *,
    host: str,
    port: int,
    noise_psk: str | None,
) -> DeviceInfo:
    """Connect once and return the device info (used by the config flow)."""
    zc = await zeroconf.async_get_async_instance(hass)
    client = APIClient(
        host,
        port,
        None,
        client_info="hass_obd2",
        zeroconf_instance=zc,
        noise_psk=noise_psk or None,
    )
    try:
        async with asyncio.timeout(CONNECT_TIMEOUT):
            await client.connect(login=True)
            return await client.device_info()
    finally:
        await client.disconnect()
