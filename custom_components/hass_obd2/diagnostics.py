"""Diagnostics download."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import Obd2ConfigEntry
from .api.nhtsa import mask_vin
from .const import CONF_NOISE_PSK, CONF_SIGNALS, CONF_VIN

TO_REDACT = {CONF_NOISE_PSK, CONF_VIN, "github_token", "host", "mac", "yaml"}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: Obd2ConfigEntry
) -> dict[str, Any]:
    """Return diagnostics: counts, repository, signal set version and errors."""
    coordinator = entry.runtime_data.coordinator
    data = coordinator.data
    catalog = coordinator.catalog
    status = data.status
    vin = entry.data.get(CONF_VIN)
    return {
        "entry": {
            "data": async_redact_data(dict(entry.data), TO_REDACT),
            "options": async_redact_data(
                dict(entry.options), TO_REDACT | {CONF_SIGNALS}
            ),
            "vin": mask_vin(vin) if vin else None,
        },
        "hardware": {
            "esphome_connected": data.connected,
            "vehicle_bus": status.bus if status else None,
            "device_uptime_ms": status.uptime_ms if status else None,
            "requests": status.requests if status else None,
            "ok": status.ok if status else None,
            "errors": status.errors if status else None,
            "timeouts": status.timeouts if status else None,
            "supply_voltage": data.supply_voltage,
        },
        "vehicle": {
            "make": entry.data.get("make"),
            "model": entry.data.get("model"),
            "year": entry.data.get("year"),
            "vin_decoded": bool(entry.data.get("vehicle")),
            "obdb_repository": entry.data.get("repo"),
        },
        "signal_set": {
            "files": list(catalog.files),
            "version": catalog.version,
            "available_signals": catalog.signal_count,
            "configured_signals": len(coordinator.selected),
            "commands_polled": len(coordinator.commands),
            "skipped_commands": dict(catalog.skipped),
            "parse_issues": [f"{i.where}: {i.message}" for i in catalog.issues[:20]],
        },
        "communication": {
            "last_communication": (
                data.last_communication.isoformat() if data.last_communication else None
            ),
            "last_sample": data.last_sample.isoformat() if data.last_sample else None,
            "decode_errors": data.decode_errors,
            "last_error": data.last_error,
            "signals_with_values": len(data.signals),
        },
    }
