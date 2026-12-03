"""Generate and write the firmware bundle for a config entry or flow."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from homeassistant.core import HomeAssistant

from ..const import (
    CONF_BIT_RATE,
    CONF_DEVICE_NAME,
    CONF_FIRMWARE_DIR,
    CONF_MAKE,
    CONF_MODEL,
    CONF_NOISE_PSK,
    CONF_REPO,
    CONF_REQUIRE_BUS_ACTIVITY,
    CONF_YEAR,
    DEFAULT_BIT_RATE,
)
from ..obdb.catalog import VehicleCatalog
from .delivery import (
    BUNDLE_NAME,
    async_export_bundle,
    async_write_bundle,
    signed_url,
)
from .generator import FirmwareOptions, generate_yaml, slugify


@dataclass(frozen=True, slots=True)
class FirmwareResult:
    """The generated firmware files and where to get them."""

    slug: str
    directory: Path
    yaml_name: str
    yaml_text: str
    yaml_url: str
    bundle_url: str
    command_count: int
    skipped: dict[str, int]
    export_directory: Path | None = None
    export_error: str | None = None


def _options(
    data: Mapping[str, Any], options: Mapping[str, Any], vin_token: int | None
) -> FirmwareOptions:
    return FirmwareOptions(
        device_name=data[CONF_DEVICE_NAME],
        api_key=data[CONF_NOISE_PSK],
        bit_rate=options.get(CONF_BIT_RATE, DEFAULT_BIT_RATE),
        require_bus_activity=options.get(CONF_REQUIRE_BUS_ACTIVITY, True),
        vin_token=vin_token,
    )


def vehicle_label(data: Mapping[str, Any]) -> str:
    """Describe the vehicle in the file header (never the VIN)."""
    parts = [data.get(CONF_YEAR), data.get(CONF_MAKE), data.get(CONF_MODEL)]
    label = " ".join(str(p) for p in parts if p)
    return (
        f"{label} (OBDb {data[CONF_REPO]})" if CONF_REPO in data else label or "unknown"
    )


async def async_generate_firmware(
    hass: HomeAssistant,
    *,
    data: Mapping[str, Any],
    options: Mapping[str, Any],
    catalog: VehicleCatalog | None,
    selected: set[str],
    vin_token: int | None = None,
    probe: bool = False,
) -> FirmwareResult:
    """Write ``<device>.yaml`` plus the components and return the download links."""
    firmware_options = _options(data, options, vin_token if probe else None)
    commands = [] if probe or catalog is None else catalog.commands_for(selected)
    label = "VIN probe" if probe else vehicle_label(data)
    yaml_text = generate_yaml(commands, firmware_options, vehicle=label, probe=probe)
    slug = slugify(data[CONF_DEVICE_NAME])
    yaml_name = f"{slug}{'-vin-probe' if probe else ''}.yaml"
    directory = await async_write_bundle(hass, slug, {yaml_name: yaml_text})
    export_directory: Path | None = None
    export_error: str | None = None
    if configured := str(options.get(CONF_FIRMWARE_DIR) or "").strip():
        export_directory, export_error = await async_export_bundle(
            hass, configured, {yaml_name: yaml_text}
        )
    return FirmwareResult(
        slug=slug,
        directory=directory,
        yaml_name=yaml_name,
        yaml_text=yaml_text,
        yaml_url=signed_url(hass, slug, yaml_name),
        bundle_url=signed_url(hass, slug, BUNDLE_NAME),
        command_count=len(commands),
        skipped=dict(catalog.skipped) if catalog else {},
        export_directory=export_directory,
        export_error=export_error,
    )
