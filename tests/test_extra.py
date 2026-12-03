"""Synthetic signals, stale selections and several vehicles."""

from __future__ import annotations

from datetime import timedelta
import json

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.hass_obd2.const import (
    CONF_DEVICE_NAME,
    CONF_MAC,
    CONF_REPO,
    CONF_SIGNALS,
    DOMAIN,
)
from custom_components.hass_obd2.firmware.generator import command_hash

from .conftest import ORG_URL, RAW, entry_data
from .fakes import FakeDevice
from .test_init import setup_entry

SYNTH = {
    "commands": [
        {
            "hdr": "7E0",
            "rax": "7E8",
            "cmd": {"22": "1111"},
            "freq": 2,
            "signals": [
                {
                    "id": "T_USED",
                    "name": "Used",
                    "path": "Battery",
                    "fmt": {"len": 8, "max": 255, "unit": "kilowattHours"},
                },
                {
                    "id": "T_CAP",
                    "name": "Capacity",
                    "path": "Battery",
                    "fmt": {"bix": 8, "len": 8, "max": 255, "unit": "kilowattHours"},
                },
                {
                    "id": "T_UNIT",
                    "name": "Display unit",
                    "path": "Battery",
                    "fmt": {
                        "bix": 16,
                        "len": 8,
                        "map": {"0": {"value": "KM"}, "1": {"value": "MI"}},
                    },
                },
                {
                    "id": "T_RANGE",
                    "name": "Range raw",
                    "path": "Battery",
                    "fmt": {"bix": 24, "len": 8, "max": 255, "unit": "scalar"},
                },
            ],
        }
    ],
    "synthetics": [
        {
            "id": "T_RATIO",
            "name": "Used ratio",
            "path": "Battery",
            "unit": "percent",
            "max": 1,
            "formula": {"op": "ratio", "a": "T_USED", "b": "T_CAP"},
        },
        {
            "id": "T_RANGE_U",
            "name": "Range",
            "path": "Battery",
            "unit": "kilometers",
            "max": 500,
            "formula": {
                "op": "unit",
                "value": "T_RANGE",
                "key": "T_UNIT",
                "units": {"KM": "kilometers", "MI": "miles"},
            },
        },
    ],
}
SYNTH_KEY = "7E0/7E8////221111"


@pytest.fixture(name="synth_http")
def synth_http_fixture(obdb_http: AiohttpClientMocker) -> AiohttpClientMocker:
    obdb_http.get(
        ORG_URL,
        json=[
            {"name": n, "default_branch": "main"} for n in ("Test-Synth", "SAEJ1979")
        ],
    )
    obdb_http.get(
        f"{RAW}/Test-Synth/main/signalsets/v3/default.json", text=json.dumps(SYNTH)
    )
    obdb_http.get(
        "https://api.github.com/repos/OBDb/Test-Synth/git/trees/main:signalsets/v3",
        json={"tree": [{"path": "default.json", "type": "blob"}]},
    )
    return obdb_http


@pytest.mark.usefixtures("synth_http")
async def test_synthetic_signals_become_entities(
    hass: HomeAssistant, fake_device: FakeDevice
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="aa:bb:cc:dd:ee:ff",
        title="Synth",
        data={**entry_data(), CONF_REPO: "Test-Synth"},
        options={CONF_SIGNALS: ["T_RATIO", "T_RANGE_U"]},
    )
    fake_device.expose_commands([SYNTH_KEY])
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = entry.runtime_data.coordinator
    # dependencies are requested even though only the synthetics were selected
    assert {s.id for s in coordinator.commands[command_hash(SYNTH_KEY)].signals} == {
        "T_USED",
        "T_CAP",
        "T_UNIT",
        "T_RANGE",
    }
    fake_device.push_status(10_000)
    fake_device.push_raw(SYNTH_KEY, 9_900, "6211110A280119")
    await hass.async_block_till_done()
    registry = er.async_get(hass)
    ratio = hass.states.get(
        registry.async_get_entity_id("sensor", DOMAIN, "aa:bb:cc:dd:ee:ff_T_RATIO")
    )
    assert float(ratio.state) == 0.25
    rng = hass.states.get(
        registry.async_get_entity_id("sensor", DOMAIN, "aa:bb:cc:dd:ee:ff_T_RANGE_U")
    )
    assert rng.state == "25"
    assert rng.attributes["unit_of_measurement"] == "mi"
    fake_device.push_raw(SYNTH_KEY, 9_950, "6211110A280019")
    await hass.async_block_till_done()
    assert hass.states.get(rng.entity_id).attributes["unit_of_measurement"] == "km"


@pytest.mark.usefixtures("obdb_http")
async def test_selected_signals_missing_from_obdb_are_ignored(
    hass: HomeAssistant, config_entry: MockConfigEntry, fake_device: FakeDevice
) -> None:
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry, options={CONF_SIGNALS: ["RPM", "REMOVED_BY_OBDB"]}
    )
    await setup_entry(hass, config_entry, fake_device)
    assert config_entry.state is ConfigEntryState.LOADED
    assert config_entry.runtime_data.coordinator.selected == {"RPM"}


@pytest.mark.usefixtures("obdb_http")
async def test_several_vehicles_coexist(
    hass: HomeAssistant, config_entry: MockConfigEntry, fake_device: FakeDevice
) -> None:
    second = MockConfigEntry(
        domain=DOMAIN,
        unique_id="11:22:33:44:55:66",
        title="Mach-E",
        data={
            **entry_data(),
            CONF_MAC: "11:22:33:44:55:66",
            CONF_DEVICE_NAME: "obd2-two",
            CONF_REPO: "Ford-Mustang-Mach-E",
            "year": 2022,
        },
        options={CONF_SIGNALS: ["MACHE_12V_V"]},
    )
    await setup_entry(hass, config_entry, fake_device)
    second.add_to_hass(hass)
    assert await hass.config_entries.async_setup(second.entry_id)
    await hass.async_block_till_done()
    assert second.state is ConfigEntryState.LOADED
    registry = er.async_get(hass)
    assert registry.async_get_entity_id(
        "sensor", DOMAIN, "11:22:33:44:55:66_MACHE_12V_V"
    )
    assert registry.async_get_entity_id("sensor", DOMAIN, "aa:bb:cc:dd:ee:ff_RPM")


@pytest.mark.usefixtures("obdb_http")
async def test_stale_threshold_follows_command_frequency(
    hass: HomeAssistant, config_entry: MockConfigEntry, fake_device: FakeDevice
) -> None:
    await setup_entry(hass, config_entry, fake_device)
    coordinator = config_entry.runtime_data.coordinator
    assert coordinator.stale_after("RPM") == timedelta(seconds=300)
    slow = next(
        s
        for s in coordinator.catalog.signals.values()
        if coordinator.catalog.command_of(s.id).freq >= 60
    )
    command = coordinator.catalog.command_of(slow.id)
    assert coordinator.stale_after(slow.id) == timedelta(seconds=10 * command.freq)
