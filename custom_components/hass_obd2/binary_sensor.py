"""Binary sensor platform: on/off signals and connection diagnostics."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import Obd2ConfigEntry
from .coordinator import Obd2Coordinator
from .entity import Obd2Entity, Obd2SignalEntity, SignalSpec, build_specs

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: Obd2ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the binary sensors of a vehicle."""
    coordinator = entry.runtime_data.coordinator
    entities: list[Obd2Entity] = [
        Obd2BinarySensor(coordinator, spec)
        for spec in build_specs(coordinator.catalog, coordinator.selected)
        if spec.kind == "binary"
    ]
    entities += [DeviceConnectedSensor(coordinator), BusActiveSensor(coordinator)]
    async_add_entities(entities)


class Obd2BinarySensor(Obd2SignalEntity, BinarySensorEntity):
    """A decoded on/off vehicle signal."""

    def __init__(self, coordinator: Obd2Coordinator, spec: SignalSpec) -> None:
        """Initialize the binary sensor."""
        super().__init__(coordinator, spec)
        if spec.device_class:
            self._attr_device_class = BinarySensorDeviceClass(spec.device_class)

    @property
    def is_on(self) -> bool | None:
        """Return True if the decoded raw value means "on"."""
        value = self.coordinator.signal_value(self._spec.id)
        if value is None or value.value is None:
            return None
        return value.value == self._spec.on_value


class DeviceConnectedSensor(Obd2Entity, BinarySensorEntity):
    """Whether Home Assistant is connected to the ESPHome device."""

    _attr_translation_key = "device_connected"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: Obd2Coordinator) -> None:
        """Initialize the binary sensor."""
        super().__init__(coordinator, "device_connected")

    @property
    def available(self) -> bool:
        """Always available: it reports the connection itself."""
        return True

    @property
    def is_on(self) -> bool:
        """Return True while connected."""
        return self.coordinator.data.connected


class BusActiveSensor(Obd2Entity, BinarySensorEntity):
    """Whether the vehicle CAN bus carries traffic."""

    _attr_translation_key = "bus_active"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: Obd2Coordinator) -> None:
        """Initialize the binary sensor."""
        super().__init__(coordinator, "bus_active")

    @property
    def available(self) -> bool:
        """Return True while connected and a status report exists."""
        return (
            self.coordinator.data.connected and self.coordinator.data.status is not None
        )

    @property
    def is_on(self) -> bool | None:
        """Return True while the bus is active."""
        status = self.coordinator.data.status
        return status.bus == "active" if status else None
