"""Setup, entities, availability and reload tests."""

from __future__ import annotations

from datetime import timedelta

from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.hass_obd2.const import DOMAIN
from custom_components.hass_obd2.firmware.generator import command_hash

from .conftest import ORG_URL
from .fakes import FORMATTED_MAC, FakeDevice

RPM_KEY = "7E0/7E8////010C"
ECT_KEY = "7E0/7E8////0105"
DOORS_KEY = "770/778////22BC03"
MIL_KEY = "7E0/7E8////0101"
TB_KEY = "7A0/7A8////22C00B"


async def setup_entry(
    hass: HomeAssistant, entry: MockConfigEntry, device: FakeDevice
) -> None:
    device.expose_commands([RPM_KEY, ECT_KEY, DOORS_KEY, MIL_KEY, TB_KEY])
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def entity_id(hass: HomeAssistant, domain: str, signal: str) -> str:
    registry = er.async_get(hass)
    found = registry.async_get_entity_id(domain, DOMAIN, f"{FORMATTED_MAC}_{signal}")
    assert found, f"no {domain} entity for {signal}"
    return found


@pytest.mark.usefixtures("obdb_http")
async def test_setup_creates_entities_with_stable_unique_ids(
    hass: HomeAssistant, config_entry: MockConfigEntry, fake_device: FakeDevice
) -> None:
    await setup_entry(hass, config_entry, fake_device)
    assert config_entry.state is ConfigEntryState.LOADED
    registry = er.async_get(hass)
    ids = {
        e.unique_id
        for e in er.async_entries_for_config_entry(registry, config_entry.entry_id)
    }
    assert {
        f"{FORMATTED_MAC}_{s}"
        for s in ("RPM", "ECT", "ELANTRA_TRUNK", "ELANTRA_DOOR_FL", "MIL")
    } <= ids
    assert not any("KMHLN" in i or "000000" in i for i in ids)
    assert all("kmhln4" not in e.entity_id for e in registry.entities.values())


@pytest.mark.usefixtures("obdb_http")
async def test_values_units_and_device_classes(
    hass: HomeAssistant, config_entry: MockConfigEntry, fake_device: FakeDevice
) -> None:
    await setup_entry(hass, config_entry, fake_device)
    fake_device.push_status(60_000)
    fake_device.push_raw(RPM_KEY, 59_900, "410C09FC")
    fake_device.push_raw(ECT_KEY, 59_900, "41055A")
    fake_device.push_raw(DOORS_KEY, 59_900, "62BC03" + "0A" + "00" * 7)
    await hass.async_block_till_done()

    rpm = hass.states.get(entity_id(hass, "sensor", "RPM"))
    assert rpm.state == "639"
    assert rpm.attributes["unit_of_measurement"] == "rpm"
    assert "device_class" not in rpm.attributes
    assert rpm.attributes["state_class"] == "measurement"
    assert rpm.attributes["replayed"] is False

    ect = hass.states.get(entity_id(hass, "sensor", "ECT"))
    assert ect.state == "50"
    assert ect.attributes["device_class"] == "temperature"
    assert ect.attributes["unit_of_measurement"] == "°C"


@pytest.mark.usefixtures("obdb_http")
async def test_binary_sensor_values(
    hass: HomeAssistant, config_entry: MockConfigEntry, fake_device: FakeDevice
) -> None:
    await setup_entry(hass, config_entry, fake_device)
    fake_device.push_status(1000)
    # byte 4 (bix 32..) carries trunk bit 32 -> MSB of byte 4; door FL bit 34
    fake_device.push_raw(DOORS_KEY, 900, "62BC03" + "00000000" + "A0" + "000000")
    await hass.async_block_till_done()
    assert (
        hass.states.get(entity_id(hass, "binary_sensor", "ELANTRA_TRUNK")).state == "on"
    )
    assert (
        hass.states.get(entity_id(hass, "binary_sensor", "ELANTRA_DOOR_FL")).state
        == "on"
    )
    fake_device.push_raw(DOORS_KEY, 950, "62BC03" + "00000000" + "00" + "000000")
    await hass.async_block_till_done()
    assert (
        hass.states.get(entity_id(hass, "binary_sensor", "ELANTRA_TRUNK")).state
        == "off"
    )


@pytest.mark.usefixtures("obdb_http")
async def test_mil_binary_sensor_from_standard_pid(
    hass: HomeAssistant, config_entry: MockConfigEntry, fake_device: FakeDevice
) -> None:
    await setup_entry(hass, config_entry, fake_device)
    fake_device.push_status(1000)
    fake_device.push_raw(MIL_KEY, 990, "41018300FF00")
    await hass.async_block_till_done()
    assert hass.states.get(entity_id(hass, "binary_sensor", "MIL")).state == "on"


@pytest.mark.usefixtures("obdb_http")
async def test_enum_sensor(
    hass: HomeAssistant, config_entry: MockConfigEntry, fake_device: FakeDevice
) -> None:
    await setup_entry(hass, config_entry, fake_device)
    tb = entity_id(hass, "sensor", "ELANTRA_TB_FL")
    state = hass.states.get(tb)
    assert state.state == STATE_UNAVAILABLE
    assert state.attributes["device_class"] == "enum"
    assert state.attributes["options"] == ["3V+", "27_3V", "2_4_2_7V", "2_4-"]


@pytest.mark.usefixtures("obdb_http")
async def test_unavailable_until_data_and_when_disconnected(
    hass: HomeAssistant, config_entry: MockConfigEntry, fake_device: FakeDevice
) -> None:
    await setup_entry(hass, config_entry, fake_device)
    rpm = entity_id(hass, "sensor", "RPM")
    assert hass.states.get(rpm).state == STATE_UNAVAILABLE
    fake_device.push_status(10_000)
    fake_device.push_raw(RPM_KEY, 9_900, "410C09FC")
    await hass.async_block_till_done()
    assert hass.states.get(rpm).state == "639"

    await fake_device.go_offline()
    await hass.async_block_till_done()
    assert hass.states.get(rpm).state == STATE_UNAVAILABLE
    connected = entity_id(hass, "binary_sensor", "device_connected")
    assert hass.states.get(connected).state == "off"

    await fake_device.go_online()
    await hass.async_block_till_done()
    fake_device.push_status(20_000)
    await hass.async_block_till_done()
    assert hass.states.get(connected).state == "on"
    assert hass.states.get(rpm).state == "639"  # recent enough to still show


@pytest.mark.usefixtures("obdb_http")
async def test_replayed_sample_has_real_time_and_is_flagged(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    freezer: FrozenDateTimeFactory,
) -> None:
    # The device had already sampled 90 s before it connected; the dump arrives
    # before the status that tells us the device uptime.
    fake_device.expose_commands([RPM_KEY])
    fake_device.push_raw(RPM_KEY, 10_000, "410C09FC")
    fake_device.push_status(100_000)
    await setup_entry(hass, config_entry, fake_device)
    rpm = hass.states.get(entity_id(hass, "sensor", "RPM"))
    assert rpm.state == "639"
    assert rpm.attributes["replayed"] is True
    expected = dt_util.utcnow() - timedelta(seconds=90)
    sampled = dt_util.parse_datetime(rpm.attributes["sampled_at"])
    assert abs(sampled - expected) < timedelta(seconds=2)
    assert (
        hass.states.get(entity_id(hass, "sensor", "RPM")).attributes["obd_command"]
        == "7E0 010C"
    )


@pytest.mark.usefixtures("obdb_http")
async def test_old_replay_stays_unavailable_until_fresh_poll(
    hass: HomeAssistant, config_entry: MockConfigEntry, fake_device: FakeDevice
) -> None:
    # RPM is polled every 0.25 s, so its limit is the 300 s floor; the sample is 400 s old.
    fake_device.expose_commands([RPM_KEY])
    fake_device.push_raw(RPM_KEY, 1_000, "410C09FC")
    fake_device.push_status(401_000)
    await setup_entry(hass, config_entry, fake_device)
    rpm = entity_id(hass, "sensor", "RPM")
    assert hass.states.get(rpm).state == STATE_UNAVAILABLE
    fake_device.push_raw(RPM_KEY, 400_900, "410C0A00")
    await hass.async_block_till_done()
    assert hass.states.get(rpm).state == "640"


@pytest.mark.usefixtures("obdb_http")
async def test_values_go_stale_while_connected(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    freezer: FrozenDateTimeFactory,
) -> None:
    await setup_entry(hass, config_entry, fake_device)
    fake_device.push_status(1_000)
    fake_device.push_raw(RPM_KEY, 900, "410C09FC")
    await hass.async_block_till_done()
    rpm = entity_id(hass, "sensor", "RPM")
    assert hass.states.get(rpm).state == "639"
    freezer.tick(timedelta(seconds=310))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(rpm).state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("obdb_http")
async def test_null_value_is_unknown_not_unavailable(
    hass: HomeAssistant, config_entry: MockConfigEntry, fake_device: FakeDevice
) -> None:
    await setup_entry(hass, config_entry, fake_device)
    fake_device.push_status(1_000)
    fake_device.push_raw(RPM_KEY, 900, "410CFFFF")  # 16383.75 rpm is the null value
    await hass.async_block_till_done()
    assert hass.states.get(entity_id(hass, "sensor", "RPM")).state == STATE_UNKNOWN


@pytest.mark.usefixtures("obdb_http")
async def test_negative_or_wrong_response_counts_as_decode_error(
    hass: HomeAssistant, config_entry: MockConfigEntry, fake_device: FakeDevice
) -> None:
    await setup_entry(hass, config_entry, fake_device)
    fake_device.push_status(1_000)
    fake_device.push_raw(RPM_KEY, 900, "7F0112")
    await hass.async_block_till_done()
    assert config_entry.runtime_data.coordinator.data.decode_errors == 1
    assert hass.states.get(entity_id(hass, "sensor", "RPM")).state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("obdb_http")
async def test_diagnostic_entities(
    hass: HomeAssistant, config_entry: MockConfigEntry, fake_device: FakeDevice
) -> None:
    await setup_entry(hass, config_entry, fake_device)
    fake_device.push_status(5_000, bus="idle", errors=3)
    fake_device.push_supply(12.634)
    await hass.async_block_till_done()
    assert (
        hass.states.get(entity_id(hass, "binary_sensor", "bus_active")).state == "off"
    )
    supply = hass.states.get(entity_id(hass, "sensor", "supply_voltage"))
    assert supply.state == "12.63"
    assert supply.attributes["device_class"] == "voltage"
    errors = er.async_get(hass).async_get(entity_id(hass, "sensor", "request_errors"))
    assert errors.disabled_by is er.RegistryEntryDisabler.INTEGRATION


@pytest.mark.usefixtures("obdb_http")
async def test_only_one_request_per_command(
    hass: HomeAssistant, config_entry: MockConfigEntry, fake_device: FakeDevice
) -> None:
    await setup_entry(hass, config_entry, fake_device)
    coordinator = config_entry.runtime_data.coordinator
    keys = [c.key for c in coordinator.commands.values()]
    assert len(keys) == len(set(keys))
    assert set(keys) == {RPM_KEY, ECT_KEY, DOORS_KEY, MIL_KEY, TB_KEY}
    doors = coordinator.commands[command_hash(DOORS_KEY)]
    assert {s.id for s in doors.signals} == {"ELANTRA_TRUNK", "ELANTRA_DOOR_FL"}


@pytest.mark.usefixtures("obdb_http")
async def test_reload_keeps_entity_ids(
    hass: HomeAssistant, config_entry: MockConfigEntry, fake_device: FakeDevice
) -> None:
    await setup_entry(hass, config_entry, fake_device)
    before = {
        e.entity_id
        for e in er.async_entries_for_config_entry(
            er.async_get(hass), config_entry.entry_id
        )
    }
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    after = {
        e.entity_id
        for e in er.async_entries_for_config_entry(
            er.async_get(hass), config_entry.entry_id
        )
    }
    assert before == after
    assert fake_device.stopped


@pytest.mark.usefixtures("obdb_http")
async def test_unload(
    hass: HomeAssistant, config_entry: MockConfigEntry, fake_device: FakeDevice
) -> None:
    await setup_entry(hass, config_entry, fake_device)
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.NOT_LOADED
    assert fake_device.stopped


async def test_setup_retries_when_obdb_is_unreachable(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    aioclient_mock.get(ORG_URL, status=503)
    aioclient_mock.get(
        "https://raw.githubusercontent.com/OBDb/Hyundai-Elantra/main/signalsets/v3/default.json",
        status=503,
    )
    aioclient_mock.get(
        "https://api.github.com/repos/OBDb/Hyundai-Elantra/git/trees/main:signalsets/v3",
        status=503,
    )
    config_entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.usefixtures("obdb_http")
async def test_selection_changes_apply_on_options_update(
    hass: HomeAssistant, config_entry: MockConfigEntry, fake_device: FakeDevice
) -> None:
    await setup_entry(hass, config_entry, fake_device)
    registry = er.async_get(hass)
    assert (
        registry.async_get_entity_id("sensor", DOMAIN, f"{FORMATTED_MAC}_VSS") is None
    )
    hass.config_entries.async_update_entry(
        config_entry,
        options={
            **config_entry.options,
            "signals": [*config_entry.options["signals"], "VSS"],
        },
    )
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert registry.async_get_entity_id("sensor", DOMAIN, f"{FORMATTED_MAC}_VSS")
