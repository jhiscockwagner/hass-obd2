"""Config flow, reconfigure flow and options flow tests."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

from aioesphomeapi import (
    APIConnectionError,
    DeviceInfo,
    InvalidEncryptionKeyAPIError,
    RequiresEncryptionAPIError,
)
from homeassistant.config_entries import SOURCE_RECONFIGURE, SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.hass_obd2.const import (
    CONF_API_KEY_GENERATED,
    CONF_DEVICE_NAME,
    CONF_HOST,
    CONF_MAC,
    CONF_MAKE,
    CONF_MODEL,
    CONF_NOISE_PSK,
    CONF_PORT,
    CONF_REPO,
    CONF_SIGNALS,
    CONF_VEHICLE,
    CONF_VIN,
    CONF_YEAR,
    DOMAIN,
)
from custom_components.hass_obd2.firmware.generator import verify_hash

from .conftest import NHTSA_URL, ORG_URL, VIN
from .fakes import FORMATTED_MAC, MAC, FakeDevice

CONNECT = "custom_components.hass_obd2.config_flow.async_test_connection"
INFO = DeviceInfo(name="obd2-board", mac_address=MAC)
MANUAL = {
    CONF_HOST: "192.0.2.10",
    CONF_PORT: 6053,
    CONF_DEVICE_NAME: "obd2-board",
    CONF_NOISE_PSK: "dGVzdGtleXRlc3RrZXl0ZXN0a2V5dGVzdGtleXRlc3Q=",
}


@pytest.fixture(name="connect")
def connect_fixture(fake_device: FakeDevice):
    with patch(CONNECT, AsyncMock(return_value=INFO)) as mock:
        yield mock


async def menu(hass: HomeAssistant, flow_id: str, option: str) -> dict[str, Any]:
    return await hass.config_entries.flow.async_configure(
        flow_id, {"next_step_id": option}
    )


async def start_manual(hass: HomeAssistant) -> str:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], MANUAL)
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "vin_method"
    return result["flow_id"]


async def to_signals_menu(hass: HomeAssistant, flow_id: str) -> dict[str, Any]:
    result = await menu(hass, flow_id, "vin_manual")
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_VIN: VIN.lower()}
    )
    assert result["step_id"] == "vehicle_confirm"
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_MAKE: "HYUNDAI", CONF_MODEL: "Elantra", CONF_YEAR: 2022}
    )
    assert result["step_id"] == "repo"
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_REPO: "Hyundai-Elantra"}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "signals_menu"
    return result


@pytest.mark.usefixtures("connect", "obdb_http")
async def test_full_flow_with_manual_vin(hass: HomeAssistant, tmp_path: Path) -> None:
    flow_id = await start_manual(hass)
    result = await menu(hass, flow_id, "vin_manual")
    assert result["step_id"] == "vin_manual"
    result = await hass.config_entries.flow.async_configure(flow_id, {CONF_VIN: VIN})
    assert result["step_id"] == "vehicle_confirm"
    placeholders = result["description_placeholders"]
    assert (placeholders["make"], placeholders["model"], placeholders["year"]) == (
        "HYUNDAI",
        "Elantra",
        "2022",
    )
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_MAKE: "HYUNDAI", CONF_MODEL: "Elantra", CONF_YEAR: 2022}
    )
    assert result["step_id"] == "repo"
    assert result["description_placeholders"]["proposal"] == "Hyundai-Elantra"
    assert (
        result["data_schema"].schema[CONF_REPO].config["options"][0]["value"]
        == "Hyundai-Elantra"
    )
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_REPO: "Hyundai-Elantra"}
    )
    assert result["step_id"] == "signals_menu"
    assert (
        int(result["description_placeholders"]["selected"]) > 0
    )  # suggested metrics preselected

    result = await menu(hass, flow_id, "signals_clear")
    assert result["description_placeholders"]["selected"] == "0"
    result = await menu(hass, flow_id, "signals_done")
    assert result["step_id"] == "signals_menu_empty"

    result = await menu(hass, flow_id, "signals_category")
    assert result["step_id"] == "signals_category"
    result = await hass.config_entries.flow.async_configure(
        flow_id, {"category": "Engine"}
    )
    assert result["step_id"] == "signals_pick"
    values = {
        o["value"] for o in result["data_schema"].schema["signals"].config["options"]
    }
    assert {"RPM", "ECT"} <= values
    result = await hass.config_entries.flow.async_configure(
        flow_id, {"signals": ["RPM", "ECT"]}
    )
    assert result["description_placeholders"]["selected"] == "2"
    result = await menu(hass, flow_id, "signals_done")
    assert result["step_id"] == "firmware"
    assert result["description_placeholders"]["commands"] == "2"
    yaml_text = result["data_schema"].schema["yaml"].config  # selector config
    assert yaml_text["multiline"] is True

    result = await hass.config_entries.flow.async_configure(flow_id, {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "2022 Hyundai Elantra"
    data = result["data"]
    assert data[CONF_VIN] == VIN
    assert data[CONF_MAC] == FORMATTED_MAC
    assert data[CONF_REPO] == "Hyundai-Elantra"
    assert data[CONF_VEHICLE]["make"] == "HYUNDAI"
    assert data[CONF_API_KEY_GENERATED] is False
    assert result["options"][CONF_SIGNALS] == ["ECT", "RPM"]

    written = tmp_path / "hass_obd2" / "obd2-board"
    yaml_file = written / "obd2-board.yaml"
    assert yaml_file.is_file()
    assert verify_hash(yaml_file.read_text())
    assert VIN not in yaml_file.read_text()
    assert (written / "obd2_components" / "obd2_isotp" / "isotp_core.h").is_file()
    assert (written / "obd2-firmware-bundle.zip").is_file()
    assert not (tmp_path / "secrets.yaml").exists()


@pytest.mark.usefixtures("connect", "obdb_http")
async def test_reuses_esphome_entry(hass: HomeAssistant) -> None:
    source = MockConfigEntry(
        domain="esphome",
        title="OBD board",
        data={
            CONF_HOST: "192.0.2.77",
            CONF_PORT: 6053,
            CONF_NOISE_PSK: "abc=",
            CONF_DEVICE_NAME: "my-obd",
        },
        unique_id=FORMATTED_MAC,
    )
    source.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "user"
    result = await menu(hass, result["flow_id"], "esphome_entry")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"device": source.entry_id}
    )
    assert result["step_id"] == "vin_method"
    flow = hass.config_entries.flow._progress[result["flow_id"]]
    assert flow._device[CONF_HOST] == "192.0.2.77"
    assert flow._device[CONF_NOISE_PSK] == "abc="
    assert flow._device[CONF_DEVICE_NAME] == "my-obd"


@pytest.mark.parametrize(
    ("exc", "error"),
    [
        (APIConnectionError("x"), "cannot_connect"),
        (TimeoutError(), "cannot_connect"),
        (InvalidEncryptionKeyAPIError("x"), "invalid_auth"),
        (RequiresEncryptionAPIError("x"), "encryption_required"),
    ],
)
async def test_device_errors(hass: HomeAssistant, exc: Exception, error: str) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    with patch(CONNECT, AsyncMock(side_effect=exc)):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], MANUAL
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}
    with patch(CONNECT, AsyncMock(return_value=INFO)):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], MANUAL
        )
    assert result["step_id"] == "vin_method"


@pytest.mark.usefixtures("connect")
async def test_device_already_configured(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], MANUAL)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("connect")
async def test_generates_an_api_key_when_none_is_given(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**MANUAL, CONF_NOISE_PSK: ""}
    )
    flow = hass.config_entries.flow._progress[result["flow_id"]]
    assert len(flow._device[CONF_NOISE_PSK]) == 44
    assert flow._device[CONF_API_KEY_GENERATED] is True


@pytest.mark.usefixtures("connect", "obdb_http")
async def test_invalid_vin_is_rejected_locally(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    flow_id = await start_manual(hass)
    await menu(hass, flow_id, "vin_manual")
    calls = aioclient_mock.call_count
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_VIN: "TOO-SHORT"}
    )
    assert result["errors"] == {"base": "invalid_vin"}
    assert aioclient_mock.call_count == calls


@pytest.mark.usefixtures("connect", "obdb_http")
@pytest.mark.parametrize(
    ("nhtsa", "reason"),
    [
        ({"status": 503}, "unavailable"),
        ({"status": 429}, "rate_limited"),
        (
            {"json": {"Results": [{"Make": "", "Model": "", "ErrorCode": "7"}]}},
            "no_match",
        ),
    ],
)
async def test_nhtsa_failure_offers_manual_vehicle(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, nhtsa: dict, reason: str
) -> None:
    flow_id = await start_manual(hass)
    aioclient_mock.clear_requests()
    aioclient_mock.get(NHTSA_URL, **nhtsa)
    await menu(hass, flow_id, "vin_manual")
    result = await hass.config_entries.flow.async_configure(flow_id, {CONF_VIN: VIN})
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "vin_failed"
    assert result["description_placeholders"]["reason"] == reason
    result = await menu(hass, flow_id, "vehicle_manual")
    assert result["step_id"] == "vehicle_manual"


@pytest.mark.usefixtures("connect", "obdb_http")
async def test_flow_without_vin_never_stores_one(hass: HomeAssistant) -> None:
    flow_id = await start_manual(hass)
    result = await menu(hass, flow_id, "vehicle_manual")
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_MAKE: "Hyundai", CONF_MODEL: "Elantra", CONF_YEAR: 2022}
    )
    assert result["step_id"] == "repo"
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_REPO: "Hyundai-Elantra"}
    )
    result = await menu(hass, flow_id, "signals_suggested")
    result = await menu(hass, flow_id, "signals_done")
    result = await hass.config_entries.flow.async_configure(flow_id, {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert CONF_VIN not in result["data"]
    assert CONF_VEHICLE not in result["data"]


@pytest.mark.usefixtures("connect", "obdb_http")
async def test_unsupported_vehicle_search_and_override(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(
        "https://raw.githubusercontent.com/OBDb/Hyundai-Elantra-GT/main/signalsets/v3/default.json",
        status=404,
    )
    aioclient_mock.get(
        "https://api.github.com/repos/OBDb/Hyundai-Elantra-GT/git/trees/main:signalsets/v3",
        status=404,
    )
    flow_id = await start_manual(hass)
    await menu(hass, flow_id, "vehicle_manual")
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_MAKE: "Tesla", CONF_MODEL: "Model 3", CONF_YEAR: 2020}
    )
    assert result["step_id"] == "repo"
    assert result["description_placeholders"]["proposal"] == "-"
    values = [
        o["value"] for o in result["data_schema"].schema[CONF_REPO].config["options"]
    ]
    assert values == ["SAEJ1979", "__search__"]
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_REPO: "__search__"}
    )
    assert result["step_id"] == "repo_search"
    result = await hass.config_entries.flow.async_configure(
        flow_id, {"query": "nothing-matches"}
    )
    assert result["errors"] == {"base": "no_results"}
    result = await hass.config_entries.flow.async_configure(
        flow_id, {"query": "elantra"}
    )
    assert result["step_id"] == "repo_search_pick"
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_REPO: "Hyundai-Elantra-GT"}
    )
    assert result["errors"] == {"base": "no_signals"}


@pytest.mark.usefixtures("connect", "obdb_http")
async def test_repository_without_signals_is_reported(hass: HomeAssistant) -> None:
    flow_id = await start_manual(hass)
    await menu(hass, flow_id, "vehicle_manual")
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_MAKE: "Honda", CONF_MODEL: "Civic", CONF_YEAR: 2020}
    )
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_REPO: "Honda-Civic"}
    )
    assert result["step_id"] == "repo"
    assert result["errors"] == {"base": "no_signals"}


@pytest.mark.usefixtures("connect", "obdb_http")
async def test_multiple_candidates_are_listed(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    flow_id = await start_manual(hass)
    await menu(hass, flow_id, "vehicle_manual")
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_MAKE: "Hyundai", CONF_MODEL: "Elantra", CONF_YEAR: 2022}
    )
    values = [
        o["value"] for o in result["data_schema"].schema[CONF_REPO].config["options"]
    ]
    assert values[:2] == ["Hyundai-Elantra", "Hyundai-Elantra-GT"]


@pytest.mark.usefixtures("connect", "obdb_http")
async def test_rate_limited_index_aborts(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    flow_id = await start_manual(hass)
    aioclient_mock.clear_requests()
    aioclient_mock.get(ORG_URL, status=429, headers={"Retry-After": "60"})
    await menu(hass, flow_id, "vehicle_manual")
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_MAKE: "Hyundai", CONF_MODEL: "Elantra", CONF_YEAR: 2022}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "rate_limited"


@pytest.mark.usefixtures("connect", "obdb_http")
async def test_signal_search_hidden_all_and_pick(hass: HomeAssistant) -> None:
    flow_id = await start_manual(hass)
    result = await to_signals_menu(hass, flow_id)
    visible = int(result["description_placeholders"]["available"])
    result = await menu(hass, flow_id, "signals_advanced")
    result = await hass.config_entries.flow.async_configure(
        flow_id, {"show_hidden": True}
    )
    assert int(result["description_placeholders"]["available"]) > visible
    result = await menu(hass, flow_id, "signals_advanced")
    result = await hass.config_entries.flow.async_configure(
        flow_id, {"show_hidden": False}
    )

    result = await menu(hass, flow_id, "signals_search")
    result = await hass.config_entries.flow.async_configure(
        flow_id, {"query": "zzzqqq"}
    )
    assert result["errors"] == {"base": "no_results"}
    result = await hass.config_entries.flow.async_configure(
        flow_id, {"query": "coolant temperature"}
    )
    assert result["step_id"] == "signals_pick"
    result = await hass.config_entries.flow.async_configure(
        flow_id, {"signals": ["ECT"]}
    )
    assert "ECT" in hass.config_entries.flow._progress[flow_id]._selected

    result = await menu(hass, flow_id, "signals_all")
    assert result["description_placeholders"]["selected"] == str(visible)
    result = await menu(hass, flow_id, "signals_category")
    result = await hass.config_entries.flow.async_configure(
        flow_id, {"category": "Engine"}
    )
    result = await hass.config_entries.flow.async_configure(flow_id, {"signals": []})
    selected = hass.config_entries.flow._progress[flow_id]._selected
    assert "RPM" not in selected
    assert "ELANTRA_TRUNK" in selected


@pytest.mark.usefixtures("connect", "obdb_http")
async def test_hardware_vin_discovery(
    hass: HomeAssistant, fake_device: FakeDevice, tmp_path: Path
) -> None:
    flow_id = await start_manual(hass)
    result = await menu(hass, flow_id, "vin_hardware_intro")
    assert result["step_id"] == "vin_hardware_intro"
    probe = tmp_path / "hass_obd2" / "obd2-board" / "obd2-board-vin-probe.yaml"
    text = probe.read_text()
    assert "obd2_clear_vin" in text
    assert "vin_token" in text
    assert "commands: []" in text
    fake_device.expose_vin()
    fake_device.push_text("OBD2 VIN", VIN)
    result = await hass.config_entries.flow.async_configure(flow_id, {})
    assert result["step_id"] == "vin_hardware_read"
    result = await hass.config_entries.flow.async_configure(flow_id, {})
    assert result["step_id"] == "vehicle_confirm"
    assert fake_device.service_calls == ["obd2_clear_vin"]
    assert fake_device.stopped


@pytest.mark.usefixtures("connect", "obdb_http")
async def test_hardware_vin_timeout_allows_retry_and_manual(
    hass: HomeAssistant, fake_device: FakeDevice
) -> None:
    flow_id = await start_manual(hass)
    await menu(hass, flow_id, "vin_hardware_intro")
    await hass.config_entries.flow.async_configure(flow_id, {})
    fake_device.expose_vin()
    with patch("custom_components.hass_obd2.config_flow.VIN_READ_TIMEOUT", 0.05):
        result = await hass.config_entries.flow.async_configure(flow_id, {})
    assert result["step_id"] == "vin_hardware_read"
    assert result["errors"] == {"base": "vin_not_available"}
    assert fake_device.service_calls == []


@pytest.mark.usefixtures("connect", "obdb_http")
async def test_checksum_mismatch_warns_but_does_not_block(hass: HomeAssistant) -> None:
    flow_id = await start_manual(hass)
    await menu(hass, flow_id, "vin_manual")
    result = await hass.config_entries.flow.async_configure(flow_id, {CONF_VIN: VIN})
    assert result["step_id"] == "vehicle_confirm"
    assert result["description_placeholders"]["checksum"] == "check digit mismatch"
    flow = hass.config_entries.flow._progress[flow_id]
    assert flow._vin_checksum_ok is False


async def init_options(
    hass: HomeAssistant, entry: MockConfigEntry, device: FakeDevice
) -> dict[str, Any]:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return await hass.config_entries.options.async_init(entry.entry_id)


@pytest.mark.usefixtures("obdb_http")
async def test_options_change_signals_without_vin(
    hass: HomeAssistant, config_entry: MockConfigEntry, fake_device: FakeDevice
) -> None:
    result = await init_options(hass, config_entry, fake_device)
    assert result["type"] is FlowResultType.MENU
    flow_id = result["flow_id"]
    result = await menu_options(hass, flow_id, "signals_menu")
    assert result["description_placeholders"]["selected"] == str(
        len(config_entry.options[CONF_SIGNALS])
    )
    result = await menu_options(hass, flow_id, "signals_clear")
    result = await menu_options(hass, flow_id, "signals_search")
    result = await hass.config_entries.options.async_configure(
        flow_id, {"query": "vehicle speed"}
    )
    result = await hass.config_entries.options.async_configure(
        flow_id, {"signals": ["VSS"]}
    )
    result = await menu_options(hass, flow_id, "signals_done")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options[CONF_SIGNALS] == ["VSS"]
    assert config_entry.data[CONF_VIN] == VIN
    await hass.async_block_till_done()
    assert config_entry.state.value == "loaded"


async def menu_options(
    hass: HomeAssistant, flow_id: str, option: str
) -> dict[str, Any]:
    return await hass.config_entries.options.async_configure(
        flow_id, {"next_step_id": option}
    )


@pytest.mark.usefixtures("obdb_http")
async def test_options_settings_and_firmware(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    tmp_path: Path,
) -> None:
    result = await init_options(hass, config_entry, fake_device)
    flow_id = result["flow_id"]
    result = await menu_options(hass, flow_id, "settings")
    result = await hass.config_entries.options.async_configure(
        flow_id,
        {"bit_rate": "250000", "require_bus_activity": False, "github_token": "ghp_x"},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options["bit_rate"] == 250000
    assert config_entry.options["require_bus_activity"] is False
    assert config_entry.options["github_token"] == "ghp_x"

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await menu_options(hass, result["flow_id"], "firmware")
    assert result["step_id"] == "firmware"
    text = (tmp_path / "hass_obd2" / "obd2-board" / "obd2-board.yaml").read_text()
    assert "bit_rate: 250KBPS" in text
    assert "require_bus_activity: false" in text
    assert "0x7E0" in text


@pytest.mark.usefixtures("obdb_http")
async def test_options_abort_when_signal_set_unavailable(
    hass: HomeAssistant, config_entry: MockConfigEntry, fake_device: FakeDevice
) -> None:
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    with (
        patch(
            "custom_components.hass_obd2.config_flow.async_load_catalog",
            AsyncMock(side_effect=Exception("boom")),
        ),
        pytest.raises(Exception, match="boom"),
    ):
        await hass.config_entries.options.async_init(config_entry.entry_id)


async def start_reconfigure(
    hass: HomeAssistant, entry: MockConfigEntry
) -> dict[str, Any]:
    entry.add_to_hass(hass)
    return await entry.start_reconfigure_flow(hass)


@pytest.mark.usefixtures("obdb_http")
async def test_reconfigure_device(
    hass: HomeAssistant, config_entry: MockConfigEntry, fake_device: FakeDevice
) -> None:
    result = await start_reconfigure(hass, config_entry)
    assert result["type"] is FlowResultType.MENU
    result = await menu(hass, result["flow_id"], "reconfigure_device")
    with patch(
        CONNECT,
        AsyncMock(return_value=DeviceInfo(name="x", mac_address="11:22:33:44:55:66")),
    ):
        bad = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: "192.0.2.99", CONF_PORT: 6053, CONF_NOISE_PSK: "k="},
        )
    assert bad["errors"] == {"base": "wrong_device"}
    with (
        patch(CONNECT, AsyncMock(return_value=INFO)),
        patch("homeassistant.config_entries.ConfigEntries.async_schedule_reload"),
    ):
        done = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: "192.0.2.99", CONF_PORT: 6053, CONF_NOISE_PSK: "k="},
        )
    assert done["type"] is FlowResultType.ABORT
    assert done["reason"] == "reconfigure_successful"
    assert config_entry.data[CONF_HOST] == "192.0.2.99"
    assert config_entry.data[CONF_VIN] == VIN


@pytest.mark.usefixtures("obdb_http")
async def test_reconfigure_vehicle_keeps_vin_and_selection(
    hass: HomeAssistant, config_entry: MockConfigEntry, fake_device: FakeDevice
) -> None:
    result = await start_reconfigure(hass, config_entry)
    flow_id = result["flow_id"]
    result = await menu(hass, flow_id, "reconfigure_vehicle")
    assert result["step_id"] == "reconfigure_vehicle"
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_MAKE: "HYUNDAI", CONF_MODEL: "Elantra", CONF_YEAR: 2023}
    )
    assert result["step_id"] == "repo"
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_REPO: "Hyundai-Elantra"}
    )
    assert result["step_id"] == "signals_menu"
    assert result["description_placeholders"]["selected"] == str(
        len(config_entry.options[CONF_SIGNALS])
    )
    result = await menu(hass, flow_id, "signals_done")
    assert result["step_id"] == "firmware"
    with patch("homeassistant.config_entries.ConfigEntries.async_schedule_reload"):
        result = await hass.config_entries.flow.async_configure(flow_id, {})
    assert result["type"] is FlowResultType.ABORT
    assert config_entry.data[CONF_YEAR] == 2023
    assert config_entry.data[CONF_VIN] == VIN
    assert sorted(config_entry.options[CONF_SIGNALS]) == sorted(
        set(config_entry.options[CONF_SIGNALS])
    )
    assert SOURCE_RECONFIGURE == "reconfigure"


@pytest.mark.usefixtures("obdb_http")
async def test_options_firmware_export_folder(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    tmp_path: Path,
) -> None:
    """The YAML and components are also published to a folder ESPHome can read."""
    export = tmp_path / "esphome"
    result = await init_options(hass, config_entry, fake_device)
    flow_id = result["flow_id"]
    await menu_options(hass, flow_id, "settings")
    result = await hass.config_entries.options.async_configure(
        flow_id,
        {
            "bit_rate": "500000",
            "require_bus_activity": True,
            "firmware_dir": str(export),
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options["firmware_dir"] == str(export)

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await menu_options(hass, result["flow_id"], "firmware")
    assert result["step_id"] == "firmware"
    assert str(export) in result["description_placeholders"]["export"]
    assert (export / "obd2-board.yaml").is_file()
    assert (export / "obd2_components" / "obd2_twai_can" / "canbus.py").is_file()
    # The download copy stays available.
    assert (tmp_path / "hass_obd2" / "obd2-board" / "obd2-board.yaml").is_file()


@pytest.mark.usefixtures("obdb_http")
async def test_options_firmware_export_folder_not_allowed(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    result = await init_options(hass, config_entry, fake_device)
    flow_id = result["flow_id"]
    await menu_options(hass, flow_id, "settings")
    result = await hass.config_entries.options.async_configure(
        flow_id,
        {
            "bit_rate": "500000",
            "require_bus_activity": True,
            "firmware_dir": "/not-allowed-by-ha/esphome",
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"firmware_dir": "firmware_dir_not_allowed"}


BACK = {"go_back": True}


@pytest.mark.usefixtures("connect", "obdb_http")
async def test_every_setup_step_can_go_back(hass: HomeAssistant) -> None:
    """Each form and menu of the setup flow returns to the step before it."""
    flow_id = await start_manual(hass)
    flow = hass.config_entries.flow

    # VIN entry -> VIN method
    result = await menu(hass, flow_id, "vin_manual")
    result = await flow.async_configure(flow_id, BACK)
    assert result["step_id"] == "vin_method"

    # Hardware VIN: read -> intro -> method
    result = await menu(hass, flow_id, "vin_hardware_intro")
    result = await flow.async_configure(flow_id, {})
    assert result["step_id"] == "vin_hardware_read"
    result = await flow.async_configure(flow_id, BACK)
    assert result["step_id"] == "vin_hardware_intro"
    result = await flow.async_configure(flow_id, BACK)
    assert result["step_id"] == "vin_method"

    # Manual vehicle -> method
    result = await menu(hass, flow_id, "vehicle_manual")
    result = await flow.async_configure(flow_id, BACK)
    assert result["step_id"] == "vin_method"

    # VIN failure menu offers Back
    result = await menu(hass, flow_id, "vin_manual")
    result = await flow.async_configure(flow_id, {CONF_VIN: "not a vin"})
    assert result["errors"] == {"base": "invalid_vin"}
    result = await flow.async_configure(flow_id, BACK)
    assert result["step_id"] == "vin_method"

    # Method menu -> device form (no ESPHome entries, so the manual form)
    result = await menu(hass, flow_id, "user")
    assert result["step_id"] == "manual"
    assert "go_back" not in result["data_schema"].schema

    result = await flow.async_configure(flow_id, MANUAL)
    assert result["step_id"] == "vin_method"
    result = await menu(hass, flow_id, "vin_manual")
    result = await flow.async_configure(flow_id, {CONF_VIN: VIN})
    assert result["step_id"] == "vehicle_confirm"
    # confirm -> method; going forward again keeps working
    result = await flow.async_configure(flow_id, BACK)
    assert result["step_id"] == "vin_method"
    result = await menu(hass, flow_id, "vin_manual")
    result = await flow.async_configure(flow_id, {CONF_VIN: VIN})
    result = await flow.async_configure(
        flow_id, {CONF_MAKE: "HYUNDAI", CONF_MODEL: "Elantra", CONF_YEAR: 2022}
    )
    assert result["step_id"] == "repo"

    # repo -> vehicle confirm
    result = await flow.async_configure(flow_id, BACK)
    assert result["step_id"] == "vehicle_confirm"
    result = await flow.async_configure(
        flow_id, {CONF_MAKE: "HYUNDAI", CONF_MODEL: "Elantra", CONF_YEAR: 2022}
    )

    # repo search -> repo, search pick -> search
    result = await flow.async_configure(flow_id, {CONF_REPO: "__search__"})
    assert result["step_id"] == "repo_search"
    result = await flow.async_configure(flow_id, BACK)
    assert result["step_id"] == "repo"
    result = await flow.async_configure(flow_id, {CONF_REPO: "__search__"})
    result = await flow.async_configure(flow_id, {"query": "elantra"})
    assert result["step_id"] == "repo_search_pick"
    result = await flow.async_configure(flow_id, BACK)
    assert result["step_id"] == "repo_search"
    result = await flow.async_configure(flow_id, BACK)
    result = await flow.async_configure(flow_id, {CONF_REPO: "Hyundai-Elantra"})
    assert result["step_id"] == "signals_menu"

    # signal sub-steps return to the signal menu
    for option in ("signals_category", "signals_search", "signals_advanced"):
        result = await menu(hass, flow_id, option)
        assert result["step_id"] == option
        result = await flow.async_configure(flow_id, BACK)
        assert result["step_id"] == "signals_menu"
    result = await menu(hass, flow_id, "signals_category")
    result = await flow.async_configure(flow_id, {"category": "Engine"})
    assert result["step_id"] == "signals_pick"
    result = await flow.async_configure(flow_id, BACK)
    assert result["step_id"] == "signals_menu"

    # firmware -> signal menu, then the signal menu -> repo
    result = await menu(hass, flow_id, "signals_done")
    assert result["step_id"] == "firmware"
    result = await flow.async_configure(flow_id, BACK)
    assert result["step_id"] == "signals_menu"
    result = await menu(hass, flow_id, "signals_back")
    assert result["step_id"] == "repo"


@pytest.mark.usefixtures("connect", "obdb_http")
async def test_manual_vehicle_back_and_required_fields(hass: HomeAssistant) -> None:
    flow_id = await start_manual(hass)
    flow = hass.config_entries.flow
    await menu(hass, flow_id, "vehicle_manual")
    result = await flow.async_configure(flow_id, {CONF_YEAR: 2020})
    assert result["errors"] == {"base": "vehicle_incomplete"}
    result = await flow.async_configure(
        flow_id, {CONF_MAKE: "Hyundai", CONF_MODEL: "Elantra", CONF_YEAR: 2022}
    )
    assert result["step_id"] == "repo"
    result = await flow.async_configure(flow_id, BACK)
    assert result["step_id"] == "vehicle_manual"


async def test_device_form_back_and_required_host(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(
        domain="esphome", title="Board", data={CONF_HOST: "192.0.2.50", CONF_PORT: 6053}
    )
    entry.add_to_hass(hass)
    flow = hass.config_entries.flow
    result = await flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["step_id"] == "user"
    result = await menu(hass, result["flow_id"], "manual")
    assert "go_back" in result["data_schema"].schema
    result = await flow.async_configure(result["flow_id"], {CONF_PORT: 6053})
    assert result["errors"] == {"base": "field_required"}
    result = await flow.async_configure(result["flow_id"], BACK)
    assert result["step_id"] == "user"
    result = await menu(hass, result["flow_id"], "esphome_entry")
    result = await flow.async_configure(result["flow_id"], {})
    assert result["errors"] == {"base": "field_required"}
    result = await flow.async_configure(result["flow_id"], BACK)
    assert result["step_id"] == "user"


@pytest.mark.usefixtures("obdb_http")
async def test_options_flow_can_go_back(
    hass: HomeAssistant, config_entry: MockConfigEntry, fake_device: FakeDevice
) -> None:
    result = await init_options(hass, config_entry, fake_device)
    flow_id = result["flow_id"]
    options = hass.config_entries.options
    result = await menu_options(hass, flow_id, "settings")
    result = await options.async_configure(flow_id, BACK)
    assert result["step_id"] == "init"
    result = await menu_options(hass, flow_id, "firmware")
    result = await options.async_configure(flow_id, BACK)
    assert result["step_id"] == "init"
    result = await menu_options(hass, flow_id, "signals_menu")
    result = await menu_options(hass, flow_id, "signals_category")
    result = await options.async_configure(flow_id, BACK)
    assert result["step_id"] == "signals_menu"
    result = await menu_options(hass, flow_id, "signals_back")
    assert result["step_id"] == "init"


@pytest.mark.usefixtures("connect", "obdb_http")
async def test_tunnel_test_reads_the_vin_and_stops(
    hass: HomeAssistant, fake_device: FakeDevice, tmp_path: Path
) -> None:
    """The connection test reads the VIN once; no NHTSA, OBDb or entry follows."""
    flow_id = await start_manual(hass)
    result = await menu(hass, flow_id, "tunnel_test_intro")
    assert result["step_id"] == "tunnel_test_intro"
    probe = tmp_path / "hass_obd2" / "obd2-board" / "obd2-board-vin-probe.yaml"
    assert "commands: []" in probe.read_text()
    fake_device.expose_vin()
    fake_device.push_status(1000, bus="active")
    fake_device.push_text("OBD2 VIN", VIN)
    result = await hass.config_entries.flow.async_configure(flow_id, {})
    assert result["step_id"] == "tunnel_test_run"
    result = await hass.config_entries.flow.async_configure(flow_id, {})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "tunnel_test_passed"
    placeholders = result["description_placeholders"]
    assert placeholders["device"] == "obd2-board"
    assert placeholders["bus"] == "active"
    assert placeholders["vin"] == f"{VIN[:3]}{'*' * 14}"
    assert VIN not in str(placeholders)
    assert fake_device.service_calls == ["obd2_clear_vin"]
    assert fake_device.stopped
    assert hass.config_entries.async_entries(DOMAIN) == []


@pytest.mark.usefixtures("connect", "obdb_http")
@pytest.mark.parametrize(
    ("probe_firmware", "bus", "error"),
    [
        (False, "active", "not_probe_firmware"),
        (True, "active", "vehicle_no_answer"),
        (True, "idle", "bus_inactive"),
    ],
)
async def test_tunnel_test_reports_why_it_failed(
    hass: HomeAssistant,
    fake_device: FakeDevice,
    probe_firmware: bool,
    bus: str,
    error: str,
) -> None:
    flow_id = await start_manual(hass)
    await menu(hass, flow_id, "tunnel_test_intro")
    await hass.config_entries.flow.async_configure(flow_id, {})
    if probe_firmware:
        fake_device.expose_vin()
    fake_device.push_status(1000, bus=bus)
    with patch("custom_components.hass_obd2.config_flow.VIN_READ_TIMEOUT", 0.05):
        result = await hass.config_entries.flow.async_configure(flow_id, {})
    assert result["step_id"] == "tunnel_test_run"
    assert result["errors"] == {"base": error}
    assert fake_device.service_calls == []
    result = await hass.config_entries.flow.async_configure(flow_id, BACK)
    assert result["step_id"] == "tunnel_test_intro"
    result = await hass.config_entries.flow.async_configure(flow_id, BACK)
    assert result["step_id"] == "vin_method"


@pytest.mark.usefixtures("connect", "obdb_http")
async def test_tunnel_test_device_offline(
    hass: HomeAssistant, fake_device: FakeDevice
) -> None:
    flow_id = await start_manual(hass)
    await menu(hass, flow_id, "tunnel_test_intro")
    await hass.config_entries.flow.async_configure(flow_id, {})
    fake_device.online = False
    with patch("custom_components.hass_obd2.config_flow.VIN_READ_TIMEOUT", 0.05):
        result = await hass.config_entries.flow.async_configure(flow_id, {})
    assert result["errors"] == {"base": "cannot_connect"}
