"""Push based coordinator: the firmware polls the car, Home Assistant listens."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .api.esphome_link import DeviceStatus, LinkCallbacks, Obd2Link
from .const import (
    DOMAIN,
    FRESHNESS_CHECK_INTERVAL,
    LIVE_SAMPLE_MAX_AGE,
    MIN_STALE_SECONDS,
    STALE_FACTOR,
    STATUS_WAIT_SECONDS,
)
from .firmware.generator import command_hash
from .obdb.catalog import VehicleCatalog
from .obdb.decoder import Decoded, compute_synthetic, decode_command, synthetic_unit
from .obdb.models import Command

_LOGGER = logging.getLogger(__name__)

BOOT_DRIFT_TOLERANCE = timedelta(seconds=3)


@dataclass(frozen=True, slots=True)
class SignalValue:
    """The latest decoded value of a signal."""

    value: Decoded
    sampled_at: datetime
    replayed: bool
    unit: str | None = None


@dataclass(slots=True)
class Obd2Data:
    """Everything the entities read."""

    signals: dict[str, SignalValue] = field(default_factory=dict)
    status: DeviceStatus | None = None
    connected: bool = False
    supply_voltage: float | None = None
    last_sample: datetime | None = None
    last_communication: datetime | None = None
    decode_errors: int = 0
    last_error: str | None = None


type _RawSample = tuple[str, int, bytes, datetime]


class Obd2Coordinator(DataUpdateCoordinator[Obd2Data]):
    """Receives device pushes and turns them into signal values."""

    config_entry: ConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        catalog: VehicleCatalog,
        selected: set[str],
        link_factory: Callable[[LinkCallbacks], Obd2Link],
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass, _LOGGER, config_entry=entry, name=DOMAIN, update_interval=None
        )
        self.catalog = catalog
        self.selected = selected
        self.commands: dict[str, Command] = {
            command_hash(c.key): c for c in catalog.commands_for(selected)
        }
        self._synthetics = [s for s in catalog.synthetics if s.id in selected]
        self._needed = {sig.id for c in self.commands.values() for sig in c.signals}
        self._boot_time: datetime | None = None
        self._last_uptime: int | None = None
        self._pending: list[_RawSample] = []
        self._pending_timer: CALLBACK_TYPE | None = None
        self._freshness_unsub: CALLBACK_TYPE | None = None
        self.data = Obd2Data()
        self.link = link_factory(
            LinkCallbacks(
                connected=self._link_connected,
                disconnected=self._link_disconnected,
                sample=self._link_sample,
                status=self._link_status,
                supply_voltage=self._link_supply,
            )
        )

    async def async_start(self) -> None:
        """Connect to the device and start the freshness timer."""
        self._freshness_unsub = async_track_time_interval(
            self.hass, self._check_freshness, FRESHNESS_CHECK_INTERVAL
        )
        await self.link.async_start()

    async def async_shutdown(self) -> None:
        """Stop the link and timers."""
        await super().async_shutdown()
        if self._freshness_unsub:
            self._freshness_unsub()
            self._freshness_unsub = None
        self._cancel_pending_timer()
        await self.link.async_stop()

    def stale_after(self, signal_id: str) -> timedelta:
        """Return how old a sample may be before the value is unavailable."""
        ids = self._dependencies(signal_id) or (signal_id,)
        freqs = [c.freq for i in ids if (c := self.catalog.command_of(i)) is not None]
        return timedelta(
            seconds=max(STALE_FACTOR * max(freqs, default=0), MIN_STALE_SECONDS)
        )

    def _dependencies(self, signal_id: str) -> tuple[str, ...]:
        synthetic = self.catalog.synthetic(signal_id)
        return synthetic.dependencies if synthetic else ()

    def signal_value(self, signal_id: str) -> SignalValue | None:
        """Return the value if the device is connected and the sample is fresh."""
        data = self.data
        if not data.connected:
            return None
        value = data.signals.get(signal_id)
        if value is None:
            return None
        if dt_util.utcnow() - value.sampled_at > self.stale_after(signal_id):
            return None
        return value

    @callback
    def _check_freshness(self, _now: datetime) -> None:
        self.async_update_listeners()

    @callback
    def _link_connected(self, _info: object) -> None:
        self.data = replace(
            self.data, connected=True, last_communication=dt_util.utcnow()
        )
        self.async_set_updated_data(self.data)

    @callback
    def _link_disconnected(self) -> None:
        self._boot_time = None
        self._last_uptime = None
        self.data = replace(self.data, connected=False)
        self.async_set_updated_data(self.data)

    @callback
    def _link_supply(self, volts: float) -> None:
        self.data = replace(self.data, supply_voltage=round(volts, 2))
        self.async_set_updated_data(self.data)

    @callback
    def _link_status(self, status: DeviceStatus) -> None:
        now = dt_util.utcnow()
        boot_time = now - timedelta(milliseconds=status.uptime_ms)
        rebooted = (
            self._last_uptime is not None and status.uptime_ms < self._last_uptime
        )
        if (
            self._boot_time is None
            or rebooted
            or abs(boot_time - self._boot_time) > BOOT_DRIFT_TOLERANCE
        ):
            self._boot_time = boot_time
        self._last_uptime = status.uptime_ms
        self.data = replace(self.data, status=status, last_communication=now)
        self._flush_pending()
        self.async_set_updated_data(self.data)

    @callback
    def _link_sample(self, key: str, uptime_ms: int, payload: bytes) -> None:
        now = dt_util.utcnow()
        if self._boot_time is None:
            self._pending.append((key, uptime_ms, payload, now))
            if self._pending_timer is None:
                self._pending_timer = async_call_later(
                    self.hass, STATUS_WAIT_SECONDS, self._status_wait_expired
                )
            return
        self._apply_sample(key, uptime_ms, payload, now)
        self.async_set_updated_data(self.data)

    @callback
    def _status_wait_expired(self, _now: datetime) -> None:
        self._pending_timer = None
        self._flush_pending(assume_live=True)
        self.async_set_updated_data(self.data)

    def _cancel_pending_timer(self) -> None:
        if self._pending_timer:
            self._pending_timer()
            self._pending_timer = None

    def _flush_pending(self, *, assume_live: bool = False) -> None:
        self._cancel_pending_timer()
        pending, self._pending = self._pending, []
        for key, uptime_ms, payload, received in pending:
            self._apply_sample(
                key, uptime_ms, payload, received, assume_live=assume_live
            )

    def _apply_sample(
        self,
        key: str,
        uptime_ms: int,
        payload: bytes,
        received: datetime,
        *,
        assume_live: bool = False,
    ) -> None:
        command = self.commands.get(key)
        if command is None:
            return
        if assume_live or self._boot_time is None:
            sampled_at = received
        else:
            sampled_at = self._boot_time + timedelta(milliseconds=uptime_ms)
            sampled_at = min(sampled_at, received)
        replayed = received - sampled_at > LIVE_SAMPLE_MAX_AGE
        decoded = decode_command(command, payload)
        if decoded is None:
            self.data = replace(
                self.data,
                decode_errors=self.data.decode_errors + 1,
                last_error=f"unexpected response to {command.hdr} {command.request_hex}",
            )
            return
        signals = dict(self.data.signals)
        for signal in command.signals:
            if signal.id not in self._needed:
                continue
            existing = signals.get(signal.id)
            if existing and existing.sampled_at > sampled_at:
                continue
            signals[signal.id] = SignalValue(decoded[signal.id], sampled_at, replayed)
        self._update_synthetics(signals, sampled_at, replayed)
        last_sample = self.data.last_sample
        if last_sample is None or sampled_at > last_sample:
            last_sample = sampled_at
        self.data = replace(self.data, signals=signals, last_sample=last_sample)

    def _update_synthetics(
        self, signals: dict[str, SignalValue], sampled_at: datetime, replayed: bool
    ) -> None:
        if not self._synthetics:
            return
        values = {sid: v.value for sid, v in signals.items()}
        for synthetic in self._synthetics:
            if not any(dep in signals for dep in synthetic.dependencies):
                continue
            value = compute_synthetic(synthetic, values, self.catalog.signals)
            unit = synthetic_unit(synthetic, values)
            signals[synthetic.id] = SignalValue(value, sampled_at, replayed, unit)
