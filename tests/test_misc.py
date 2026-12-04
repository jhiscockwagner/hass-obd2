"""Unit mapping, translations, manifest, diagnostics, link parsing, services."""

from __future__ import annotations

import json
from pathlib import Path

from homeassistant.components.sensor.const import (
    DEVICE_CLASS_STATE_CLASSES,
    DEVICE_CLASS_UNITS,
    SensorDeviceClass,
    SensorStateClass,
)
from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator

from custom_components.hass_obd2.api.esphome_link import parse_sample, parse_status
from custom_components.hass_obd2.const import DOMAIN
from custom_components.hass_obd2.firmware.generator import command_hash
from custom_components.hass_obd2.obdb.models import Signal, SignalFormat
from custom_components.hass_obd2.obdb.parser import parse_signalset
from custom_components.hass_obd2.obdb.units import (
    BINARY_UNITS,
    UNITS,
    binary_device_class_for,
    binary_on_value,
    device_class_for,
    enabled_by_default,
    is_diagnostic,
    kind_of,
    state_class_for,
)

from .fakes import FakeDevice
from .helpers import load_fixture
from .test_init import DOORS_KEY, RPM_KEY, setup_entry

ROOT = Path(__file__).parent.parent / "custom_components" / DOMAIN
SCHEMA_UNITS = json.loads(
    '["ampereHours","amps","ascii","bars","celsius","centimeters","coulombs","degrees",'
    '"fahrenheit","feet","framesPerSecond","gallons","gallonsPerHour","gigahertz",'
    '"gramsPerLiter","gramsPerSecond","gravity","hertz","hex","hours","inches","inchPound",'
    '"joules","kelvin","kiloampereHours","kiloamps","kilogramsPerHour","kilohertz",'
    '"kilojoules","kilometers","kilometersPerHour","kiloohms","kilopascal","kilovolts",'
    '"kilowattHours","kilowattHoursPer100Kilometers","kilowattHoursPer100Miles","kilowatts",'
    '"liters","litersPerHour","megahertz","megaohms","meters","metersPerSecond",'
    '"metersPerSecondSquared","microhertz","microohms","miles","milesPerKilowattHour",'
    '"milesPerHour","milliampereHours","milliamps","milligramsPerDeciliter",'
    '"milligramsPerStroke","millihertz","millimeters","milliohms","milliseconds","millivolts",'
    '"milliwatts","minutes","nanohertz","newtonMeters","normal","noyes","offon","ohms",'
    '"onoff","percent","poundFoot","psi","radians","rpm","scalar","seconds","terahertz",'
    '"unknown","volts","watts","yards","yesno"]'
)


def signal(
    unit: str | None,
    *,
    metric: str | None = None,
    enum: bool = False,
    path: str = "Engine",
) -> Signal:
    fmt = {"len": 8, "max": 1, "unit": unit}
    if enum:
        fmt = {"len": 8, "map": {"0": {"value": "A"}}}
    parsed = parse_signalset(
        {
            "commands": [
                {
                    "hdr": "7E0",
                    "cmd": {"01": "01"},
                    "freq": 1,
                    "signals": [
                        {
                            "id": "S",
                            "name": "S",
                            "path": path,
                            "fmt": fmt,
                            **({"suggestedMetric": metric} if metric else {}),
                        }
                    ],
                }
            ]
        }
    )
    return parsed.commands[0].signals[0]


@pytest.mark.parametrize("unit", sorted(UNITS))
def test_every_mapped_unit_is_valid_in_home_assistant(unit: str) -> None:
    info = UNITS[unit]
    if info.device_class is None:
        return
    device_class = SensorDeviceClass(info.device_class)
    assert info.unit in {str(u) for u in DEVICE_CLASS_UNITS[device_class]}, (unit, info)
    assert SensorStateClass.MEASUREMENT in DEVICE_CLASS_STATE_CLASSES[device_class]


def test_every_obdb_unit_is_handled() -> None:
    handled = set(UNITS) | set(BINARY_UNITS) | {"ascii", "hex"}
    missing = set(SCHEMA_UNITS) - handled
    assert missing <= {"microhertz", "nanohertz", "terahertz"}, missing


@pytest.mark.parametrize(
    ("unit", "metric", "device_class", "state_class"),
    [
        ("celsius", None, "temperature", "measurement"),
        ("rpm", "engineSpeed", None, "measurement"),
        ("degrees", None, None, "measurement"),
        ("scalar", None, None, "measurement"),
        ("percent", None, None, "measurement"),
        ("percent", "stateOfCharge", "battery", "measurement"),
        ("percent", "fuelTankLevel", None, "measurement"),
        ("kilometers", "odometer", "distance", "total_increasing"),
        ("kilometers", None, "distance", "measurement"),
        ("kilometersPerHour", "speed", "speed", "measurement"),
        ("kilowattHours", None, "energy_storage", "measurement"),
    ],
)
def test_device_and_state_classes_only_where_appropriate(
    unit, metric, device_class, state_class
) -> None:
    s = signal(unit, metric=metric)
    assert kind_of(s) == "numeric"
    assert device_class_for(s) == device_class
    assert state_class_for(s) == state_class


def test_non_numeric_signals_have_no_classes() -> None:
    enum = signal(None, enum=True)
    assert kind_of(enum) == "enum"
    assert device_class_for(enum) is None
    assert state_class_for(enum) is None
    assert kind_of(signal("hex")) == "text"
    assert state_class_for(signal("ascii")) is None


@pytest.mark.parametrize(
    ("unit", "on_value"), [("noyes", 1), ("offon", 1), ("yesno", 0), ("onoff", 0)]
)
def test_binary_units(unit: str, on_value: int) -> None:
    s = signal(unit)
    assert kind_of(s) == "binary"
    assert binary_on_value(unit) == on_value
    assert device_class_for(s) is None


def test_binary_device_class_comes_from_metric_only() -> None:
    assert (
        binary_device_class_for(signal("offon", metric="checkEngineLightOn"))
        == "problem"
    )
    assert binary_device_class_for(signal("noyes", metric="pluggedIn")) == "plug"
    assert binary_device_class_for(signal("noyes")) is None


def test_hidden_and_ecu_signals_are_disabled_by_default() -> None:
    assert enabled_by_default(signal("celsius"))
    assert not enabled_by_default(signal("celsius", path="ECU.Info"))
    hidden = Signal("H", "H", SignalFormat(length=8), hidden=True, path="Engine")
    assert not enabled_by_default(hidden)
    assert is_diagnostic(signal("scalar", path="DTCs.Generic"))
    assert not is_diagnostic(signal("scalar", path="Engine"))


def test_real_corpus_units_all_map() -> None:
    for fixture in (
        "Hyundai-Elantra",
        "Ford-Mustang-Mach-E",
        "SAEJ1979",
        "Volkswagen-ID.4",
    ):
        parsed = parse_signalset(load_fixture(f"{fixture}.default.json"))
        for s in parsed.signals():
            unit = s.fmt.unit
            if kind_of(s) == "numeric":
                assert unit is None or unit in UNITS, (fixture, s.id, unit)


CONFIG_STEPS = {
    "user",
    "esphome_entry",
    "manual",
    "vin_method",
    "vin_hardware_intro",
    "vin_hardware_read",
    "tunnel_test_intro",
    "tunnel_test_run",
    "vin_manual",
    "vin_failed",
    "vehicle_manual",
    "vehicle_confirm",
    "repo",
    "repo_search",
    "repo_search_pick",
    "firmware",
    "reconfigure",
    "reconfigure_device",
    "reconfigure_vehicle",
}
OPTIONS_STEPS = {"init", "settings", "firmware"}
SELECTION_STEPS = {
    "signals_menu",
    "signals_menu_empty",
    "signals_category",
    "signals_search",
    "signals_pick",
    "signals_advanced",
}


def test_strings_and_translation_are_identical_and_cover_every_step() -> None:
    strings = json.loads((ROOT / "strings.json").read_text())
    translation = json.loads((ROOT / "translations" / "en.json").read_text())
    assert strings == translation
    assert set(strings["config"]["step"]) == CONFIG_STEPS | SELECTION_STEPS
    assert set(strings["options"]["step"]) == OPTIONS_STEPS | SELECTION_STEPS
    for section in ("config", "options"):
        for name, step in strings[section]["step"].items():
            assert "title" in step, (section, name)
    from custom_components.hass_obd2.config_flow import Obd2ConfigFlow, Obd2OptionsFlow

    for step in CONFIG_STEPS | SELECTION_STEPS:
        assert hasattr(Obd2ConfigFlow, f"async_step_{step}"), step
    for step in OPTIONS_STEPS | SELECTION_STEPS:
        assert hasattr(Obd2OptionsFlow, f"async_step_{step}"), step
    for entity in ("supply_voltage", "last_sample", "request_errors"):
        assert entity in strings["entity"]["sensor"]
    for entity in ("device_connected", "bus_active"):
        assert entity in strings["entity"]["binary_sensor"]


def test_manifest_follows_custom_integration_rules() -> None:
    manifest = json.loads((ROOT / "manifest.json").read_text())
    for key in (
        "domain",
        "name",
        "documentation",
        "codeowners",
        "version",
        "requirements",
        "iot_class",
        "issue_tracker",
    ):
        assert key in manifest
    assert manifest["domain"] == "hass_obd2"
    assert manifest["name"] == "hass OBD2"
    assert manifest["config_flow"] is True
    assert manifest["iot_class"] == "local_push"
    assert manifest["integration_type"] == "device"
    assert manifest["version"].count(".") == 2
    assert list(manifest) == sorted(
        manifest, key=lambda k: (k not in ("domain", "name"), k)
    )
    hacs = json.loads((ROOT.parent.parent / "hacs.json").read_text())
    assert hacs["name"] == "hass OBD2"


def test_services_yaml_matches_registered_services() -> None:
    assert "refresh_definitions" in (ROOT / "services.yaml").read_text()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("123:410C09FC", (123, bytes.fromhex("410C09FC"))),
        ("0:", (0, b"")),
        ("123:410C0", None),
        ("abc", None),
        ("12:ZZ", None),
        ("", None),
    ],
)
def test_parse_sample(text: str, expected) -> None:
    assert parse_sample(text) == expected


def test_parse_status() -> None:
    status = parse_status(
        '{"v":1,"up":5000,"bus":"active","req":3,"ok":2,"err":1,"to":1,"cmds":4}'
    )
    assert (status.uptime_ms, status.bus, status.errors, status.commands) == (
        5000,
        "active",
        1,
        4,
    )
    assert parse_status("{bad") is None
    assert parse_status('{"bus":"x"}') is None


@pytest.mark.usefixtures("obdb_http")
async def test_diagnostics_are_redacted(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    await setup_entry(hass, config_entry, fake_device)
    fake_device.push_status(5_000)
    fake_device.push_raw(RPM_KEY, 4_900, "410C09FC")
    await hass.async_block_till_done()
    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, config_entry
    )
    text = json.dumps(diagnostics)
    assert "KMHLN4AJ0NU000000" not in text
    assert config_entry.data["noise_psk"] not in text
    assert "192.0.2.10" not in text
    assert diagnostics["entry"]["data"]["vin"] == "**REDACTED**"
    assert diagnostics["entry"]["vin"] == "KMH**************"
    assert diagnostics["hardware"]["esphome_connected"] is True
    assert diagnostics["hardware"]["vehicle_bus"] == "active"
    assert diagnostics["vehicle"]["obdb_repository"] == "Hyundai-Elantra"
    assert diagnostics["signal_set"]["configured_signals"] == 6
    assert diagnostics["signal_set"]["available_signals"] > 100
    assert diagnostics["signal_set"]["version"]
    assert diagnostics["communication"]["last_sample"]
    assert diagnostics["communication"]["signals_with_values"] == 1


@pytest.mark.usefixtures("obdb_http")
async def test_refresh_action_reloads_and_refetches(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    aioclient_mock,
) -> None:
    await setup_entry(hass, config_entry, fake_device)
    before = aioclient_mock.call_count
    await hass.services.async_call(
        DOMAIN, "refresh_definitions", {}, blocking=True, context=None
    )
    await hass.async_block_till_done()
    raw_calls = [
        c for c in aioclient_mock.mock_calls if "raw.githubusercontent" in str(c[1])
    ]
    assert aioclient_mock.call_count > before
    assert len(raw_calls) >= 3
    assert fake_device.connects == 2


@pytest.mark.usefixtures("obdb_http")
async def test_device_reboot_resets_the_boot_time_estimate(
    hass: HomeAssistant, config_entry: MockConfigEntry, fake_device: FakeDevice
) -> None:
    await setup_entry(hass, config_entry, fake_device)
    coordinator = config_entry.runtime_data.coordinator
    fake_device.push_status(500_000)
    first = coordinator._boot_time
    fake_device.push_status(5_000)
    assert coordinator._boot_time > first
    assert command_hash(DOORS_KEY) in coordinator.commands
