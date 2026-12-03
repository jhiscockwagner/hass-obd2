"""Sensor platform: numeric, enum and text signals plus diagnostics."""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, UnitOfElectricPotential
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType

from . import Obd2ConfigEntry
from .coordinator import Obd2Coordinator
from .entity import Obd2Entity, Obd2SignalEntity, SignalSpec, build_specs
from .obdb.units import unit_info

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: Obd2ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors of a vehicle."""
    coordinator = entry.runtime_data.coordinator
    entities: list[Obd2Entity] = [
        Obd2Sensor(coordinator, spec)
        for spec in build_specs(coordinator.catalog, coordinator.selected)
        if spec.kind in {"numeric", "enum", "text"}
    ]
    entities += [
        SupplyVoltageSensor(coordinator),
        LastSampleSensor(coordinator),
        RequestErrorsSensor(coordinator),
    ]
    async_add_entities(entities)


class Obd2Sensor(Obd2SignalEntity, SensorEntity):
    """A decoded vehicle signal."""

    def __init__(self, coordinator: Obd2Coordinator, spec: SignalSpec) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, spec)
        self._attr_native_unit_of_measurement = spec.unit
        if spec.kind == "enum":
            self._attr_device_class = SensorDeviceClass.ENUM
            self._attr_options = list(spec.options or ())
        elif spec.device_class:
            self._attr_device_class = SensorDeviceClass(spec.device_class)
        if spec.state_class:
            self._attr_state_class = SensorStateClass(spec.state_class)

    @property
    def native_unit_of_measurement(self) -> str | None:
        """Return the unit; ``unit`` synthetics relabel their number at run time."""
        if self._spec.synthetic:
            value = self.coordinator.signal_value(self._spec.id)
            if value and value.unit:
                return unit_info(value.unit).unit
        return self._spec.unit

    @property
    def native_value(self) -> StateType:
        """Return the decoded value."""
        value = self.coordinator.signal_value(self._spec.id)
        if value is None or value.value is None:
            return None
        return value.value


class SupplyVoltageSensor(Obd2Entity, SensorEntity):
    """Vehicle supply voltage measured on OBD2 pin 16 by the board."""

    _attr_translation_key = "supply_voltage"
    _attr_device_class = SensorDeviceClass.VOLTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfElectricPotential.VOLT
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator: Obd2Coordinator) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, "supply_voltage")

    @property
    def available(self) -> bool:
        """Return True while connected and a reading exists."""
        return (
            self.coordinator.data.connected
            and self.coordinator.data.supply_voltage is not None
        )

    @property
    def native_value(self) -> float | None:
        """Return the voltage."""
        return self.coordinator.data.supply_voltage


class LastSampleSensor(Obd2Entity, SensorEntity):
    """When the vehicle last answered a request."""

    _attr_translation_key = "last_sample"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: Obd2Coordinator) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, "last_sample")

    @property
    def native_value(self) -> datetime | None:
        """Return the time of the newest sample."""
        return self.coordinator.data.last_sample


class RequestErrorsSensor(Obd2Entity, SensorEntity):
    """Requests that got no valid answer, since the device booted."""

    _attr_translation_key = "request_errors"
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator: Obd2Coordinator) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, "request_errors")

    @property
    def available(self) -> bool:
        """Return True while connected and a status report exists."""
        return (
            self.coordinator.data.connected and self.coordinator.data.status is not None
        )

    @property
    def native_value(self) -> int | None:
        """Return the error count."""
        status = self.coordinator.data.status
        return status.errors if status else None
