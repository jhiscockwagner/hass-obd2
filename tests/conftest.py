"""Fixtures for hass OBD2 tests."""

from __future__ import annotations

from collections.abc import Generator
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.hass_obd2.const import (
    CONF_DEVICE_NAME,
    CONF_HOST,
    CONF_MAC,
    CONF_MAKE,
    CONF_MODEL,
    CONF_NOISE_PSK,
    CONF_PORT,
    CONF_REPO,
    CONF_REPO_BRANCH,
    CONF_SIGNALS,
    CONF_YEAR,
    DOMAIN,
)
from custom_components.hass_obd2.obdb.catalog import build_catalog
from custom_components.hass_obd2.obdb.parser import parse_signalset

from .fakes import FORMATTED_MAC, FakeAPIClient, FakeDevice, FakeReconnectLogic
from .helpers import load_fixture

LINK = "custom_components.hass_obd2.api.esphome_link"
VIN = "KMHLN4AJ0NU000000"
NHTSA_URL = (
    f"https://vpic.nhtsa.dot.gov/api/vehicles/DecodeVinValuesExtended/{VIN}?format=json"
)
ORG_URL = "https://api.github.com/orgs/OBDb/repos?per_page=100&page=1"
RAW = "https://raw.githubusercontent.com/OBDb"
REPOS = [
    "Hyundai-Elantra",
    "Hyundai-Elantra-GT",
    "Ford-Mustang-Mach-E",
    "Volkswagen-ID.4",
    "Honda-Civic",
    "SAEJ1979",
]
NHTSA_ELANTRA = {
    "Count": 1,
    "Results": [
        {
            "Make": "HYUNDAI",
            "Model": "Elantra",
            "ModelYear": "2022",
            "VehicleType": "PASSENGER CAR",
            "BodyClass": "Sedan/Saloon",
            "FuelTypePrimary": "Gasoline",
            "DisplacementL": "2.0",
            "EngineCylinders": "4",
            "ErrorCode": "0",
            "ErrorText": "0 - VIN decoded clean. Check Digit (9th position) is correct",
        }
    ],
}


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Enable loading of the custom integration under test."""


@pytest.fixture(name="fake_device")
def fake_device_fixture() -> Generator[FakeDevice]:
    """Replace the aioesphomeapi client with an in-memory device."""
    device = FakeDevice()
    FakeAPIClient.device = device
    FakeReconnectLogic.device = device
    with (
        patch(f"{LINK}.APIClient", FakeAPIClient),
        patch(f"{LINK}.ReconnectLogic", FakeReconnectLogic),
        patch(
            f"{LINK}.zeroconf.async_get_async_instance",
            AsyncMock(return_value=MagicMock()),
        ),
    ):
        yield device


@pytest.fixture(name="obdb_http")
def obdb_http_fixture(aioclient_mock: AiohttpClientMocker) -> AiohttpClientMocker:
    """Serve real OBDb signal sets and a canned NHTSA answer."""
    aioclient_mock.get(
        ORG_URL,
        json=[{"name": r, "default_branch": "main", "archived": False} for r in REPOS],
    )
    aioclient_mock.get(NHTSA_URL, json=NHTSA_ELANTRA)
    for repo, fixture in (
        ("Hyundai-Elantra", "Hyundai-Elantra.default.json"),
        ("Ford-Mustang-Mach-E", "Ford-Mustang-Mach-E.default.json"),
        ("SAEJ1979", "SAEJ1979.default.json"),
        ("Volkswagen-ID.4", "Volkswagen-ID.4.default.json"),
    ):
        aioclient_mock.get(
            f"{RAW}/{repo}/main/signalsets/v3/default.json",
            text=json.dumps(load_fixture(fixture)),
            headers={"ETag": f'"{repo}"'},
        )
        aioclient_mock.get(
            f"https://api.github.com/repos/OBDb/{repo}/git/trees/main:signalsets/v3",
            json={"tree": [{"path": "default.json", "type": "blob"}]},
        )
    aioclient_mock.get(
        f"{RAW}/Honda-Civic/main/signalsets/v3/default.json",
        text=json.dumps({"commands": []}),
    )
    aioclient_mock.get(
        "https://api.github.com/repos/OBDb/Honda-Civic/git/trees/main:signalsets/v3",
        json={"tree": [{"path": "default.json", "type": "blob"}]},
    )
    return aioclient_mock


@pytest.fixture(name="elantra_catalog")
def elantra_catalog_fixture():
    """The 2022 Elantra catalog built from the real files."""
    return build_catalog(
        "Hyundai-Elantra",
        2022,
        [
            (
                "default.json",
                parse_signalset(load_fixture("Hyundai-Elantra.default.json")),
            ),
            (
                "SAEJ1979/default.json",
                parse_signalset(load_fixture("SAEJ1979.default.json")),
            ),
        ],
    )


SELECTED = ["RPM", "ECT", "ELANTRA_TRUNK", "ELANTRA_DOOR_FL", "MIL", "ELANTRA_TB_FL"]


def entry_data() -> dict[str, Any]:
    return {
        CONF_HOST: "192.0.2.10",
        CONF_PORT: 6053,
        CONF_NOISE_PSK: "dGVzdGtleXRlc3RrZXl0ZXN0a2V5dGVzdGtleXRlc3Q=",
        CONF_DEVICE_NAME: "obd2-board",
        CONF_MAC: FORMATTED_MAC,
        CONF_MAKE: "HYUNDAI",
        CONF_MODEL: "Elantra",
        CONF_YEAR: 2022,
        CONF_REPO: "Hyundai-Elantra",
        CONF_REPO_BRANCH: "main",
        "vin": VIN,
    }


@pytest.fixture(name="config_entry")
def config_entry_fixture() -> MockConfigEntry:
    """A configured vehicle."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="2022 Hyundai Elantra",
        unique_id=FORMATTED_MAC,
        data=entry_data(),
        options={CONF_SIGNALS: SELECTED},
    )


@pytest.fixture(autouse=True)
def isolated_config_dir(hass: HomeAssistant, tmp_path: Path) -> None:
    """Write generated firmware into a temporary configuration directory."""
    hass.config.config_dir = str(tmp_path)
