"""The hass OBD2 integration: vehicle data from OBDb over a custom ESPHome CAN board."""

from __future__ import annotations

from dataclasses import dataclass, field
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.helpers.typing import ConfigType

from .api.cache import JsonCache
from .api.esphome_link import LinkCallbacks, Obd2Link
from .api.github import GitHubClient, GitHubError, RepoInfo
from .api.loader import NoSignalSet, async_load_catalog
from .api.nhtsa import NhtsaClient
from .const import (
    CONF_DEVICE_NAME,
    CONF_GITHUB_TOKEN,
    CONF_HOST,
    CONF_MAC,
    CONF_NOISE_PSK,
    CONF_PORT,
    CONF_REPO,
    CONF_REPO_BRANCH,
    CONF_SIGNALS,
    CONF_YEAR,
    DEFAULT_PORT,
    DOMAIN,
    STORAGE_CACHE,
)
from .coordinator import Obd2Coordinator
from .firmware.delivery import FirmwareDownloadView

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.SENSOR, Platform.BINARY_SENSOR]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
SERVICE_REFRESH = "refresh_definitions"


@dataclass(slots=True)
class DomainData:
    """Shared clients and caches."""

    cache: JsonCache
    nhtsa: NhtsaClient
    github: GitHubClient
    force_refresh: set[str] = field(default_factory=set)


@dataclass(slots=True)
class Obd2RuntimeData:
    """Per config entry runtime state."""

    coordinator: Obd2Coordinator


type Obd2ConfigEntry = ConfigEntry[Obd2RuntimeData]


async def async_get_domain_data(hass: HomeAssistant) -> DomainData:
    """Return the shared clients, creating them on first use."""
    if (data := hass.data.get(DOMAIN)) is not None:
        return data
    cache = JsonCache(hass, STORAGE_CACHE)
    await cache.async_load()
    session = async_get_clientsession(hass)
    data = DomainData(cache, NhtsaClient(session, cache), GitHubClient(session, cache))
    hass.data[DOMAIN] = data
    return data


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the firmware download view and the refresh action."""
    hass.http.register_view(FirmwareDownloadView())

    async def refresh(call: ServiceCall) -> None:
        domain = await async_get_domain_data(hass)
        for entry in hass.config_entries.async_loaded_entries(DOMAIN):
            domain.force_refresh.add(entry.entry_id)
            await hass.config_entries.async_reload(entry.entry_id)

    async_register_admin_service(hass, DOMAIN, SERVICE_REFRESH, refresh)
    return True


def repo_info_from_entry(entry: ConfigEntry) -> RepoInfo:
    """Return the OBDb repository of an entry."""
    return RepoInfo(entry.data[CONF_REPO], entry.data.get(CONF_REPO_BRANCH, "main"))


async def async_setup_entry(hass: HomeAssistant, entry: Obd2ConfigEntry) -> bool:
    """Set up a vehicle."""
    domain = await async_get_domain_data(hass)
    domain.github.set_token(entry.options.get(CONF_GITHUB_TOKEN))
    force = entry.entry_id in domain.force_refresh
    domain.force_refresh.discard(entry.entry_id)
    try:
        catalog = await async_load_catalog(
            domain.github,
            repo_info_from_entry(entry),
            entry.data.get(CONF_YEAR),
            force=force,
        )
    except (GitHubError, NoSignalSet) as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="signal_set_unavailable",
            translation_placeholders={"repo": entry.data[CONF_REPO]},
        ) from err

    known = set(catalog.signals) | {s.id for s in catalog.synthetics}
    selected = {s for s in entry.options.get(CONF_SIGNALS, []) if s in known}
    missing = set(entry.options.get(CONF_SIGNALS, [])) - known
    if missing:
        _LOGGER.debug("%d selected signals are no longer defined by OBDb", len(missing))

    def make_link(callbacks: LinkCallbacks) -> Obd2Link:
        return Obd2Link(
            hass,
            host=entry.data[CONF_HOST],
            port=entry.data.get(CONF_PORT, DEFAULT_PORT),
            noise_psk=entry.data.get(CONF_NOISE_PSK),
            device_name=entry.data.get(CONF_DEVICE_NAME),
            expected_mac=entry.data.get(CONF_MAC),
            callbacks=callbacks,
        )

    coordinator = Obd2Coordinator(hass, entry, catalog, selected, make_link)
    entry.runtime_data = Obd2RuntimeData(coordinator)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await coordinator.async_start()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: Obd2ConfigEntry) -> bool:
    """Unload a vehicle."""
    if unloaded := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        await entry.runtime_data.coordinator.async_shutdown()
    return unloaded
