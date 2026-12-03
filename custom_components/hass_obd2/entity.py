"""Base entity and the signal specifications shared by the platforms."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.const import EntityCategory
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import ATTRIBUTION, CONF_MAKE, CONF_MODEL, CONF_YEAR, DOMAIN
from .coordinator import Obd2Coordinator
from .obdb.catalog import VehicleCatalog
from .obdb.models import Signal, Synthetic
from .obdb.units import (
    Kind,
    binary_device_class_for,
    binary_on_value,
    device_class_for,
    enabled_by_default,
    is_diagnostic,
    kind_of,
    state_class_for,
    unit_info,
)


@dataclass(frozen=True, slots=True)
class SignalSpec:
    """Everything a platform needs to create the entity of one signal."""

    id: str
    name: str
    kind: Kind
    unit: str | None
    device_class: str | None
    state_class: str | None
    enabled_default: bool
    diagnostic: bool
    options: tuple[str, ...] | None
    on_value: int
    command_label: str
    category: str
    description: str | None
    synthetic: bool = False


def spec_for_signal(signal: Signal, catalog: VehicleCatalog) -> SignalSpec:
    """Build the entity spec of a real signal."""
    kind = kind_of(signal)
    command = catalog.command_of(signal.id)
    enum = signal.fmt.enum
    return SignalSpec(
        id=signal.id,
        name=signal.name,
        kind=kind,
        unit=unit_info(signal.fmt.unit).unit if kind == "numeric" else None,
        device_class=(
            binary_device_class_for(signal)
            if kind == "binary"
            else device_class_for(signal)
        ),
        state_class=state_class_for(signal),
        enabled_default=enabled_by_default(signal),
        diagnostic=is_diagnostic(signal),
        options=tuple(dict.fromkeys(e.value for e in enum.values())) if enum else None,
        on_value=binary_on_value(signal.fmt.unit),
        command_label=(f"{command.hdr} {command.request_hex}" if command else ""),
        category=signal.category,
        description=signal.description,
    )


def spec_for_synthetic(synthetic: Synthetic) -> SignalSpec:
    """Build the entity spec of a synthetic signal."""
    info = unit_info(synthetic.unit)
    return SignalSpec(
        id=synthetic.id,
        name=synthetic.name,
        kind="numeric",
        unit=info.unit,
        device_class=None if info.unit == "%" else info.device_class,
        state_class="measurement",
        enabled_default=True,
        diagnostic=False,
        options=None,
        on_value=1,
        command_label="synthetic",
        category=synthetic.path.split(".", 1)[0],
        description=None,
        synthetic=True,
    )


def build_specs(catalog: VehicleCatalog, selected: set[str]) -> list[SignalSpec]:
    """Build specs for the selected signals, skipping ones the catalog no longer has."""
    specs: list[SignalSpec] = []
    for signal_id in sorted(selected):
        if signal_id in catalog.signals:
            specs.append(spec_for_signal(catalog.signals[signal_id], catalog))
        elif (synthetic := catalog.synthetic(signal_id)) is not None:
            specs.append(spec_for_synthetic(synthetic))
    return specs


def vehicle_device_info(coordinator: Obd2Coordinator) -> DeviceInfo:
    """Return the device registry entry of the vehicle."""
    entry = coordinator.config_entry
    make = entry.data.get(CONF_MAKE)
    model = entry.data.get(CONF_MODEL)
    year = entry.data.get(CONF_YEAR)
    return DeviceInfo(
        identifiers={(DOMAIN, entry.unique_id or entry.entry_id)},
        name=entry.title,
        manufacturer=str(make).title() if make else None,
        model=str(model) if model else None,
        model_id=str(year) if year else None,
        sw_version=coordinator.catalog.version,
        hw_version="WeAct ESP32-C5 CAN board",
    )


class Obd2Entity(CoordinatorEntity[Obd2Coordinator]):
    """Base class of every entity of the integration."""

    _attr_has_entity_name = True
    _attr_attribution = ATTRIBUTION

    def __init__(self, coordinator: Obd2Coordinator, key: str) -> None:
        """Initialize with the unique key of the entity."""
        super().__init__(coordinator)
        entry = coordinator.config_entry
        self._attr_unique_id = f"{entry.unique_id or entry.entry_id}_{key}"
        self._attr_device_info = vehicle_device_info(coordinator)


class Obd2SignalEntity(Obd2Entity):
    """Base class of entities backed by one signal."""

    def __init__(self, coordinator: Obd2Coordinator, spec: SignalSpec) -> None:
        """Initialize from the signal spec."""
        super().__init__(coordinator, spec.id)
        self._spec = spec
        self._attr_name = spec.name
        self._attr_entity_registry_enabled_default = spec.enabled_default
        if spec.diagnostic:
            self._attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def available(self) -> bool:
        """Return True while the device is connected and the sample is fresh."""
        return self.coordinator.signal_value(self._spec.id) is not None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return when the value was sampled and whether it was replayed."""
        value = self.coordinator.signal_value(self._spec.id)
        if value is None:
            return None
        return {
            "sampled_at": value.sampled_at.isoformat(),
            "replayed": value.replayed,
            "obd_signal": self._spec.id,
            "obd_command": self._spec.command_label,
        }
