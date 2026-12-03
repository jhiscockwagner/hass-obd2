"""Constants for the hass OBD2 integration."""

from __future__ import annotations

from datetime import timedelta
from typing import Final

DOMAIN: Final = "hass_obd2"

CONF_HOST: Final = "host"
CONF_PORT: Final = "port"
CONF_NOISE_PSK: Final = "noise_psk"
CONF_DEVICE_NAME: Final = "device_name"
CONF_MAC: Final = "mac"
CONF_VIN: Final = "vin"
CONF_VIN_VALID_CHECKSUM: Final = "vin_checksum_ok"
CONF_VEHICLE: Final = "vehicle"
CONF_REPO: Final = "repo"
CONF_REPO_BRANCH: Final = "repo_branch"
CONF_YEAR: Final = "year"
CONF_MAKE: Final = "make"
CONF_MODEL: Final = "model"
CONF_API_KEY_GENERATED: Final = "api_key_generated"
CONF_SIGNALS: Final = "signals"
CONF_SHOW_HIDDEN: Final = "show_hidden"
CONF_BIT_RATE: Final = "bit_rate"
CONF_REQUIRE_BUS_ACTIVITY: Final = "require_bus_activity"
CONF_GITHUB_TOKEN: Final = "github_token"
CONF_FIRMWARE_DIR: Final = "firmware_dir"
CONF_CATALOG_VERSION: Final = "catalog_version"

DEFAULT_PORT: Final = 6053
DEFAULT_BIT_RATE: Final = 500000
BIT_RATE_OPTIONS: Final = (250000, 500000)

STATUS_SENSOR_NAME: Final = "OBD2 status"
VIN_SENSOR_NAME: Final = "OBD2 VIN"
SUPPLY_SENSOR_NAME: Final = "OBD2 supply voltage"
RAW_SENSOR_PREFIX: Final = "OBD2 raw "
CLEAR_VIN_SERVICE: Final = "obd2_clear_vin"

MIN_STALE_SECONDS: Final = 300
STALE_FACTOR: Final = 10
FRESHNESS_CHECK_INTERVAL: Final = timedelta(seconds=30)
STATUS_WAIT_SECONDS: Final = 5
VIN_READ_TIMEOUT: Final = 45
CONNECT_TIMEOUT: Final = 10
LIVE_SAMPLE_MAX_AGE: Final = timedelta(seconds=5)

FIRMWARE_DIR: Final = "hass_obd2"
FIRMWARE_URL_BASE: Final = "/api/hass_obd2/firmware"
FIRMWARE_LINK_TTL: Final = timedelta(hours=1)

STORAGE_CACHE: Final = "hass_obd2.cache"

ATTRIBUTION: Final = (
    "Vehicle data definitions from OBDb (CC BY-SA 4.0); VIN decoding by NHTSA vPIC"
)
