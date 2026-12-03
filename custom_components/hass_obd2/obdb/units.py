"""Map OBDb units and metrics to Home Assistant units, device classes and kinds."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from .models import Signal

type Kind = Literal["numeric", "enum", "binary", "text"]


@dataclass(frozen=True, slots=True)
class UnitInfo:
    """Home Assistant presentation of an OBDb unit (values are HA enum strings)."""

    unit: str | None = None
    device_class: str | None = None


UNITS: dict[str, UnitInfo] = {
    "celsius": UnitInfo("°C", "temperature"),
    "fahrenheit": UnitInfo("°F", "temperature"),
    "kelvin": UnitInfo("K", "temperature"),
    "kilometersPerHour": UnitInfo("km/h", "speed"),
    "milesPerHour": UnitInfo("mph", "speed"),
    "metersPerSecond": UnitInfo("m/s", "speed"),
    "volts": UnitInfo("V", "voltage"),
    "millivolts": UnitInfo("mV", "voltage"),
    "kilovolts": UnitInfo("kV", "voltage"),
    "amps": UnitInfo("A", "current"),
    "milliamps": UnitInfo("mA", "current"),
    "kiloamps": UnitInfo("kA"),
    "kilometers": UnitInfo("km", "distance"),
    "miles": UnitInfo("mi", "distance"),
    "meters": UnitInfo("m", "distance"),
    "centimeters": UnitInfo("cm", "distance"),
    "millimeters": UnitInfo("mm", "distance"),
    "feet": UnitInfo("ft", "distance"),
    "inches": UnitInfo("in", "distance"),
    "yards": UnitInfo("yd", "distance"),
    "kilopascal": UnitInfo("kPa", "pressure"),
    "psi": UnitInfo("psi", "pressure"),
    "bars": UnitInfo("bar", "pressure"),
    "watts": UnitInfo("W", "power"),
    "kilowatts": UnitInfo("kW", "power"),
    "milliwatts": UnitInfo("mW", "power"),
    "kilowattHours": UnitInfo("kWh", "energy_storage"),
    "joules": UnitInfo("J", "energy_storage"),
    "kilojoules": UnitInfo("kJ", "energy_storage"),
    "hertz": UnitInfo("Hz", "frequency"),
    "kilohertz": UnitInfo("kHz", "frequency"),
    "megahertz": UnitInfo("MHz", "frequency"),
    "gigahertz": UnitInfo("GHz", "frequency"),
    "millihertz": UnitInfo("mHz", "frequency"),
    "milliseconds": UnitInfo("ms", "duration"),
    "seconds": UnitInfo("s", "duration"),
    "minutes": UnitInfo("min", "duration"),
    "hours": UnitInfo("h", "duration"),
    "liters": UnitInfo("L", "volume_storage"),
    "gallons": UnitInfo("gal", "volume_storage"),
    "litersPerHour": UnitInfo("L/h", "volume_flow_rate"),
    "gallonsPerHour": UnitInfo("gal/h", "volume_flow_rate"),
    "kilowattHoursPer100Kilometers": UnitInfo("kWh/100km", "energy_distance"),
    "milesPerKilowattHour": UnitInfo("mi/kWh", "energy_distance"),
    "ampereHours": UnitInfo("Ah"),
    "milliampereHours": UnitInfo("mAh"),
    "kiloampereHours": UnitInfo("kAh"),
    "coulombs": UnitInfo("C"),
    "gramsPerSecond": UnitInfo("g/s"),
    "kilogramsPerHour": UnitInfo("kg/h"),
    "gramsPerLiter": UnitInfo("g/L"),
    "milligramsPerStroke": UnitInfo("mg/stroke"),
    "milligramsPerDeciliter": UnitInfo("mg/dL"),
    "ohms": UnitInfo("Ω"),
    "kiloohms": UnitInfo("kΩ"),
    "megaohms": UnitInfo("MΩ"),
    "milliohms": UnitInfo("mΩ"),
    "microohms": UnitInfo("μΩ"),
    "newtonMeters": UnitInfo("N⋅m"),
    "poundFoot": UnitInfo("lbf⋅ft"),
    "inchPound": UnitInfo("lbf⋅in"),
    "degrees": UnitInfo("°"),
    "radians": UnitInfo("rad"),
    "gravity": UnitInfo("g"),
    "metersPerSecondSquared": UnitInfo("m/s²"),
    "percent": UnitInfo("%"),
    "rpm": UnitInfo("rpm"),
    "framesPerSecond": UnitInfo("fps"),
    "kilowattHoursPer100Miles": UnitInfo("kWh/100mi"),
    "scalar": UnitInfo(),
    "unknown": UnitInfo(),
    "normal": UnitInfo(),
}

BINARY_UNITS = {"noyes": True, "offon": True, "yesno": False, "onoff": False}
TEXT_UNITS = {"ascii", "hex"}

METRIC_BINARY_CLASS = {
    "checkEngineLightOn": "problem",
    "pluggedIn": "plug",
    "isCharging": "battery_charging",
}
TOTAL_INCREASING_METRICS = {"odometer", "distanceSinceDTCsCleared"}
BATTERY_METRICS = {"stateOfCharge"}

DIAGNOSTIC_CATEGORIES = {"DTCs", "OBD", "ECU", "Monitors", "Clocks"}
DISABLED_CATEGORIES = {"ECU"}


def kind_of(signal: Signal) -> Kind:
    """Return how a signal is presented: numeric, enum, binary or text."""
    fmt = signal.fmt
    if fmt.enum is not None:
        return "enum"
    if fmt.unit in BINARY_UNITS:
        return "binary"
    if fmt.unit in TEXT_UNITS:
        return "text"
    return "numeric"


def binary_on_value(unit: str | None) -> int:
    """Return the raw value that means "on" for a binary unit."""
    return 1 if BINARY_UNITS.get(unit or "", True) else 0


def unit_info(unit: str | None) -> UnitInfo:
    """Return the Home Assistant unit info for an OBDb unit."""
    return UNITS.get(unit or "", UnitInfo())


def device_class_for(signal: Signal) -> str | None:
    """Return the sensor device class, only where it is semantically right."""
    if kind_of(signal) != "numeric":
        return None
    info = unit_info(signal.fmt.unit)
    if info.unit == "%":
        return "battery" if signal.suggested_metric in BATTERY_METRICS else None
    return info.device_class


def binary_device_class_for(signal: Signal) -> str | None:
    """Return the binary sensor device class (from the suggested metric only)."""
    return METRIC_BINARY_CLASS.get(signal.suggested_metric or "")


def state_class_for(signal: Signal) -> str | None:
    """Return the sensor state class; only numeric values have one."""
    if kind_of(signal) != "numeric":
        return None
    if signal.suggested_metric in TOTAL_INCREASING_METRICS:
        return "total_increasing"
    return "measurement"


def is_diagnostic(signal: Signal) -> bool:
    """Return True if the signal belongs to a diagnostic category."""
    return signal.category in DIAGNOSTIC_CATEGORIES


def enabled_by_default(signal: Signal) -> bool:
    """Return the registry default for a signal."""
    return not signal.hidden and signal.category not in DISABLED_CATEGORIES
