"""Config, reconfigure and options flows."""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass
import logging
import secrets
from typing import Any

from aioesphomeapi import (
    APIConnectionError,
    DeviceInfo,
    InvalidAuthAPIError,
    InvalidEncryptionKeyAPIError,
    RequiresEncryptionAPIError,
)
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
)
import voluptuous as vol

from . import async_get_domain_data
from .api.esphome_link import (
    DeviceStatus,
    LinkCallbacks,
    Obd2Link,
    async_test_connection,
)
from .api.github import (
    STANDARD_REPO,
    GitHubError,
    GitHubRateLimited,
    GitHubUnavailable,
    RepoInfo,
)
from .api.loader import NoSignalSet, async_load_catalog
from .api.nhtsa import (
    InvalidVin,
    NhtsaError,
    NhtsaNoMatch,
    NhtsaRateLimited,
    VehicleInfo,
    check_vin,
    mask_vin,
    normalize_vin,
)
from .const import (
    BIT_RATE_OPTIONS,
    CONF_API_KEY_GENERATED,
    CONF_BIT_RATE,
    CONF_CATALOG_VERSION,
    CONF_DEVICE_NAME,
    CONF_FIRMWARE_DIR,
    CONF_GITHUB_TOKEN,
    CONF_HOST,
    CONF_MAC,
    CONF_MAKE,
    CONF_MODEL,
    CONF_NOISE_PSK,
    CONF_PORT,
    CONF_REPO,
    CONF_REPO_BRANCH,
    CONF_REQUIRE_BUS_ACTIVITY,
    CONF_SHOW_HIDDEN,
    CONF_SIGNALS,
    CONF_VEHICLE,
    CONF_VIN,
    CONF_VIN_VALID_CHECKSUM,
    CONF_YEAR,
    DEFAULT_BIT_RATE,
    DEFAULT_PORT,
    DOMAIN,
    VIN_READ_TIMEOUT,
)
from .firmware.delivery import export_path_error
from .firmware.generator import slugify
from .firmware.service import FirmwareResult, async_generate_firmware
from .obdb.catalog import VehicleCatalog
from .obdb.matcher import detect_variants, match_repos, search_repos
from .obdb.selection import build_items, suggested_ids
from .signal_flow import SignalSelectionMixin, back_field, wants_back

_LOGGER = logging.getLogger(__name__)

ESPHOME_DOMAIN = "esphome"
SEARCH_OPTION = "__search__"


@dataclass(slots=True)
class ProbeResult:
    """What a one-shot VIN probe learned about the device and the vehicle."""

    vin: str | None = None
    connected: bool = False
    probe_firmware: bool = False
    info: DeviceInfo | None = None
    bus: str | None = None
    supply_voltage: float | None = None


def _generate_key() -> str:
    return base64.b64encode(secrets.token_bytes(32)).decode()


def _text(multiline: bool = False) -> TextSelector:
    return TextSelector(TextSelectorConfig(multiline=multiline))


class Obd2FlowBase(SignalSelectionMixin):
    """State and helpers used by the config and reconfigure flows."""

    hass: Any

    def _init_base(self) -> None:
        self._device: dict[str, Any] = {}
        self._vin: str | None = None
        self._vin_checksum_ok = True
        self._vin_message = ""
        self._vehicle: dict[str, Any] = {}
        self._vehicle_info: VehicleInfo | None = None
        self._repo: RepoInfo | None = None
        self._repo_names: list[RepoInfo] = []
        self._probe_token = secrets.randbelow(0x7FFFFFFE) + 1
        self._firmware: FirmwareResult | None = None
        self._options: dict[str, Any] = {}

    async def _async_repo_index(self) -> list[RepoInfo]:
        domain = await async_get_domain_data(self.hass)
        if not self._repo_names:
            self._repo_names = await domain.github.async_get_repo_index()
        return self._repo_names

    def _vehicle_placeholders(self) -> dict[str, str]:
        vehicle = self._vehicle
        return {
            "year": str(vehicle.get(CONF_YEAR) or "?"),
            "make": str(vehicle.get(CONF_MAKE) or "?"),
            "model": str(vehicle.get(CONF_MODEL) or "?"),
        }

    def _preselection(self, catalog: VehicleCatalog) -> set[str]:
        """Keep an earlier selection when reconfiguring, else suggest OBDb's metrics."""
        previous = set(self._options.get(CONF_SIGNALS, []))
        return previous or suggested_ids(build_items(catalog))

    async def _async_load_catalog(
        self, repo: RepoInfo
    ) -> tuple[VehicleCatalog | None, str | None]:
        domain = await async_get_domain_data(self.hass)
        try:
            catalog = await async_load_catalog(
                domain.github, repo, self._vehicle.get(CONF_YEAR)
            )
        except GitHubRateLimited:
            return None, "rate_limited"
        except GitHubUnavailable:
            return None, "github_unavailable"
        except NoSignalSet:
            return None, "no_signals"
        except GitHubError:
            return None, "github_unavailable"
        return catalog, None

    async def _async_back_to_vehicle(self) -> ConfigFlowResult:
        """Return to the vehicle step that precedes the repository."""
        raise NotImplementedError

    def _variants(self) -> tuple[str, ...]:
        """Return the powertrain variants (hybrid, EV, ...) of the vehicle."""
        info = self._vehicle_info
        if info is None:
            return detect_variants(
                descriptors=[str(self._vehicle.get(CONF_MODEL) or "")]
            )
        return detect_variants(
            electrification=info.electrification,
            fuel_primary=info.fuel_type,
            fuel_secondary=info.fuel_type_secondary,
            descriptors=[
                str(self._vehicle.get(CONF_MODEL) or ""),
                info.series,
                info.trim,
            ],
        )

    async def async_step_repo(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the proposed OBDb repository and let the user override it."""
        if wants_back(user_input):
            return await self._async_back_to_vehicle()
        errors: dict[str, str] = {}
        try:
            index = await self._async_repo_index()
        except GitHubRateLimited:
            return self.async_abort(reason="rate_limited")  # type: ignore[attr-defined,no-any-return]
        except GitHubError:
            return self.async_abort(reason="github_unavailable")  # type: ignore[attr-defined,no-any-return]
        names = {r.name: r for r in index}
        match = match_repos(
            names,
            str(self._vehicle.get(CONF_MAKE) or ""),
            str(self._vehicle.get(CONF_MODEL) or ""),
            self._vehicle_info.series if self._vehicle_info else None,
            self._variants(),
        )
        if user_input is not None:
            choice = user_input[CONF_REPO]
            if choice == SEARCH_OPTION:
                return await self.async_step_repo_search()
            self._repo = names[choice]
            catalog, error = await self._async_load_catalog(self._repo)
            if catalog is not None:
                self._init_selection(catalog, self._preselection(catalog), False)
                return await self.async_step_signals_menu()
            errors["base"] = error or "github_unavailable"
        options = [
            SelectOptionDict(value=c.name, label=f"{c.name} ({c.reason})")
            for c in match.candidates
        ]
        if STANDARD_REPO in names and STANDARD_REPO not in {
            c.name for c in match.candidates
        }:
            options.append(
                SelectOptionDict(
                    value=STANDARD_REPO, label=f"{STANDARD_REPO} (standard OBD-II only)"
                )
            )
        options.append(
            SelectOptionDict(value=SEARCH_OPTION, label="Search all repositories…")
        )
        default = (
            match.proposal.name
            if match.proposal
            else (match.candidates[0].name if match.candidates else SEARCH_OPTION)
        )
        placeholders = {
            **self._vehicle_placeholders(),
            "proposal": match.proposal.name if match.proposal else "-",
            "found": str(len(match.candidates)),
        }
        return self.async_show_form(  # type: ignore[attr-defined,no-any-return]
            step_id="repo",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_REPO, default=default): SelectSelector(
                        SelectSelectorConfig(
                            options=options, mode=SelectSelectorMode.LIST
                        )
                    ),
                    **back_field(),
                }
            ),
            description_placeholders=placeholders,
            errors=errors,
        )

    async def async_step_repo_search(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Search every OBDb repository by name."""
        if wants_back(user_input):
            return await self.async_step_repo()
        errors: dict[str, str] = {}
        index = await self._async_repo_index()
        if user_input is not None and not (user_input.get("query") or "").strip():
            errors["base"] = "field_required"
        elif user_input is not None:
            hits = search_repos([r.name for r in index], user_input["query"])
            if hits:
                self._search_hits = hits
                return await self.async_step_repo_search_pick()
            errors["base"] = "no_results"
        return self.async_show_form(  # type: ignore[attr-defined,no-any-return]
            step_id="repo_search",
            data_schema=vol.Schema({vol.Optional("query"): _text(), **back_field()}),
            errors=errors,
        )

    async def async_step_repo_search_pick(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose one of the search results."""
        if wants_back(user_input):
            return await self.async_step_repo_search()
        errors: dict[str, str] = {}
        if user_input is not None:
            names = {r.name: r for r in await self._async_repo_index()}
            self._repo = names[user_input[CONF_REPO]]
            catalog, error = await self._async_load_catalog(self._repo)
            if catalog is not None:
                self._init_selection(catalog, self._preselection(catalog), False)
                return await self.async_step_signals_menu()
            errors["base"] = error or "github_unavailable"
        options = [SelectOptionDict(value=n, label=n) for n in self._search_hits]
        return self.async_show_form(  # type: ignore[attr-defined,no-any-return]
            step_id="repo_search_pick",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_REPO, default=self._search_hits[0]
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=options, mode=SelectSelectorMode.LIST
                        )
                    ),
                    **back_field(),
                }
            ),
            errors=errors,
        )

    def _entry_data(self) -> dict[str, Any]:
        """Return the config entry data assembled by the flow."""
        assert self._repo is not None
        data: dict[str, Any] = {
            **self._device,
            **{
                k: self._vehicle[k]
                for k in (CONF_MAKE, CONF_MODEL, CONF_YEAR)
                if k in self._vehicle
            },
            CONF_REPO: self._repo.name,
            CONF_REPO_BRANCH: self._repo.default_branch,
        }
        if self._vehicle_info is not None:
            data[CONF_VEHICLE] = self._vehicle_info.as_dict()
        if self._vin:
            data[CONF_VIN] = self._vin
            data[CONF_VIN_VALID_CHECKSUM] = self._vin_checksum_ok
        return data

    def _entry_options(self) -> dict[str, Any]:
        return {
            **self._options,
            CONF_SIGNALS: sorted(self._selected),
            CONF_SHOW_HIDDEN: self._show_hidden,
            CONF_CATALOG_VERSION: self._catalog.version,
        }

    async def async_step_firmware(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Generate the ESPHome configuration and show how to install it."""
        if wants_back(user_input):
            return await self.async_step_signals_menu()
        if user_input is not None:
            return await self._async_finish()
        data = self._entry_data()
        options = self._entry_options()
        self._firmware = await async_generate_firmware(
            self.hass,
            data=data,
            options=options,
            catalog=self._catalog,
            selected=self._selected,
        )
        return self.async_show_form(  # type: ignore[attr-defined,no-any-return]
            step_id="firmware",
            data_schema=vol.Schema(
                {
                    vol.Optional("yaml", default=self._firmware.yaml_text): _text(True),
                    **back_field(),
                }
            ),
            description_placeholders=self._firmware_placeholders(self._firmware),
        )

    @staticmethod
    def _firmware_placeholders(firmware: FirmwareResult) -> dict[str, str]:
        return {
            "directory": str(firmware.directory),
            "yaml_name": firmware.yaml_name,
            "yaml_url": firmware.yaml_url,
            "bundle_url": firmware.bundle_url,
            "commands": str(firmware.command_count),
            "skipped": str(sum(firmware.skipped.values())),
            "export": _export_note(firmware),
        }

    async def async_step_signals_finish(self) -> ConfigFlowResult:
        """Continue after the selection is complete."""
        return await self.async_step_firmware()

    async def _async_signals_back(self) -> ConfigFlowResult:
        """Leave the selection menu for the repository choice."""
        return await self.async_step_repo()

    async def _async_finish(self) -> ConfigFlowResult:
        raise NotImplementedError


class Obd2ConfigFlow(Obd2FlowBase, ConfigFlow, domain=DOMAIN):
    """Add a vehicle."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the flow."""
        self._init_base()
        self._search_hits: list[str] = []
        self._esphome_entries: dict[str, ConfigEntry] = {}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> Obd2OptionsFlow:
        """Return the options flow."""
        return Obd2OptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Start: reuse an ESPHome device or enter one."""
        self._esphome_entries = {
            e.entry_id: e
            for e in self.hass.config_entries.async_entries(ESPHOME_DOMAIN)
        }
        if not self._esphome_entries:
            return await self.async_step_manual()
        return self.async_show_menu(
            step_id="user", menu_options=["esphome_entry", "manual"]
        )

    async def async_step_esphome_entry(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick an ESPHome device Home Assistant already knows."""
        self._esphome_entries = {
            e.entry_id: e
            for e in self.hass.config_entries.async_entries(ESPHOME_DOMAIN)
        }
        errors: dict[str, str] = {}
        if wants_back(user_input):
            return await self.async_step_user()
        if user_input is not None and user_input.get("device") not in (
            self._esphome_entries
        ):
            errors["base"] = "field_required"
        elif user_input is not None:
            source = self._esphome_entries[user_input["device"]]
            candidate = {
                CONF_HOST: source.data[CONF_HOST],
                CONF_PORT: source.data.get(CONF_PORT, DEFAULT_PORT),
                CONF_NOISE_PSK: source.data.get(CONF_NOISE_PSK) or "",
                CONF_DEVICE_NAME: source.data.get(CONF_DEVICE_NAME)
                or slugify(source.title),
            }
            errors = await self._async_check_device(candidate)
            if not errors:
                return await self.async_step_vin_method()
        options = [
            SelectOptionDict(
                value=e.entry_id, label=f"{e.title} ({e.data.get(CONF_HOST)})"
            )
            for e in self._esphome_entries.values()
        ]
        return self.async_show_form(
            step_id="esphome_entry",
            data_schema=vol.Schema(
                {
                    vol.Optional("device"): SelectSelector(
                        SelectSelectorConfig(
                            options=options, mode=SelectSelectorMode.DROPDOWN
                        )
                    ),
                    **back_field(),
                }
            ),
            errors=errors,
        )

    async def async_step_manual(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Enter the connection details of the ESPHome device by hand."""
        errors: dict[str, str] = {}
        if wants_back(user_input) and self._esphome_entries:
            return await self.async_step_user()
        if user_input is not None and not (user_input.get(CONF_HOST) or "").strip():
            errors["base"] = "field_required"
        elif user_input is not None:
            candidate = {
                CONF_HOST: user_input[CONF_HOST].strip(),
                CONF_PORT: int(user_input.get(CONF_PORT, DEFAULT_PORT)),
                CONF_NOISE_PSK: (user_input.get(CONF_NOISE_PSK) or "").strip(),
                CONF_DEVICE_NAME: slugify(user_input[CONF_DEVICE_NAME]),
            }
            errors = await self._async_check_device(candidate)
            if not errors:
                return await self.async_step_vin_method()
        return self.async_show_form(
            step_id="manual",
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_HOST): _text(),
                    vol.Required(CONF_PORT, default=DEFAULT_PORT): NumberSelector(
                        NumberSelectorConfig(
                            min=1, max=65535, mode=NumberSelectorMode.BOX
                        )
                    ),
                    vol.Required(CONF_DEVICE_NAME, default="obd2-board"): _text(),
                    vol.Optional(CONF_NOISE_PSK): _text(),
                    **(back_field() if self._esphome_entries else {}),
                }
            ),
            errors=errors,
        )

    async def _async_check_device(self, candidate: dict[str, Any]) -> dict[str, str]:
        """Connect once, record the MAC and refuse a device that is already added."""
        try:
            info = await async_test_connection(
                self.hass,
                host=candidate[CONF_HOST],
                port=candidate[CONF_PORT],
                noise_psk=candidate[CONF_NOISE_PSK],
            )
        except RequiresEncryptionAPIError:
            return {"base": "encryption_required"}
        except InvalidEncryptionKeyAPIError, InvalidAuthAPIError:
            return {"base": "invalid_auth"}
        except APIConnectionError, TimeoutError, OSError:
            return {"base": "cannot_connect"}
        mac = dr.format_mac(info.mac_address)
        await self.async_set_unique_id(mac)
        self._abort_if_unique_id_configured()
        generated = not candidate[CONF_NOISE_PSK]
        self._device = {
            **candidate,
            CONF_NOISE_PSK: candidate[CONF_NOISE_PSK] or _generate_key(),
            CONF_MAC: mac,
            CONF_API_KEY_GENERATED: generated,
        }
        if not candidate[CONF_DEVICE_NAME] or candidate[CONF_DEVICE_NAME] == "obd2":
            self._device[CONF_DEVICE_NAME] = slugify(info.name)
        return {}

    async def async_step_vin_method(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose how to identify the vehicle."""
        return self.async_show_menu(
            step_id="vin_method",
            menu_options=[
                "vin_hardware_intro",
                "tunnel_test_intro",
                "vin_manual",
                "vehicle_manual",
                "user",
            ],
        )

    async def async_step_vin_hardware_intro(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Generate the VIN probe firmware and explain how to flash it."""
        if wants_back(user_input):
            return await self.async_step_vin_method()
        if user_input is not None:
            return await self.async_step_vin_hardware_read()
        firmware = await async_generate_firmware(
            self.hass,
            data=self._device,
            options=self._options,
            catalog=None,
            selected=set(),
            vin_token=self._probe_token,
            probe=True,
        )
        return self.async_show_form(
            step_id="vin_hardware_intro",
            data_schema=vol.Schema(back_field()),
            description_placeholders=self._firmware_placeholders(firmware),
        )

    async def async_step_vin_hardware_read(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Read the VIN from the vehicle through the probe firmware."""
        errors: dict[str, str] = {}
        if wants_back(user_input):
            return await self.async_step_vin_hardware_intro()
        if user_input is not None:
            vin = await self._async_read_vin_from_device()
            if vin:
                return await self._async_decode_vin(vin)
            errors["base"] = "vin_not_available"
        return self.async_show_form(
            step_id="vin_hardware_read",
            data_schema=vol.Schema(back_field()),
            errors=errors,
        )

    async def async_step_tunnel_test_intro(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Connection test: explain it and offer the one-shot probe firmware."""
        if wants_back(user_input):
            return await self.async_step_vin_method()
        if user_input is not None:
            return await self.async_step_tunnel_test_run()
        firmware = await async_generate_firmware(
            self.hass,
            data=self._device,
            options=self._options,
            catalog=None,
            selected=set(),
            vin_token=self._probe_token,
            probe=True,
        )
        return self.async_show_form(
            step_id="tunnel_test_intro",
            data_schema=vol.Schema(back_field()),
            description_placeholders=self._firmware_placeholders(firmware),
        )

    async def async_step_tunnel_test_run(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Check the car, board and Home Assistant talk: one VIN request, no more.

        Nothing is stored and the VIN is not decoded or sent anywhere. On success
        the flow ends with a report; the setup can then be started again.
        """
        errors: dict[str, str] = {}
        if wants_back(user_input):
            return await self.async_step_tunnel_test_intro()
        if user_input is not None:
            probe = await self._async_probe_vehicle()
            if probe.vin:
                return self.async_abort(
                    reason="tunnel_test_passed",
                    description_placeholders=_tunnel_report(probe),
                )
            if not probe.connected:
                errors["base"] = "cannot_connect"
            elif not probe.probe_firmware:
                errors["base"] = "not_probe_firmware"
            elif probe.bus == "active":
                errors["base"] = "vehicle_no_answer"
            else:
                errors["base"] = "bus_inactive"
        return self.async_show_form(
            step_id="tunnel_test_run",
            data_schema=vol.Schema(back_field()),
            errors=errors,
        )

    async def _async_read_vin_from_device(self) -> str | None:
        return (await self._async_probe_vehicle()).vin

    async def _async_probe_vehicle(self) -> ProbeResult:
        """Connect to the probe firmware and wait for the one-shot VIN read.

        Nothing but the VIN request is ever made: the result only says what the
        device reported (its info, the bus state, the supply voltage) and the VIN.
        """
        found: asyncio.Future[str] = self.hass.loop.create_future()
        result = ProbeResult()

        def on_vin(vin: str) -> None:
            if not found.done():
                found.set_result(vin)

        def on_connected(info: DeviceInfo) -> None:
            result.info = info

        def on_status(status: DeviceStatus) -> None:
            result.bus = status.bus

        def on_supply(volts: float) -> None:
            result.supply_voltage = volts

        link = Obd2Link(
            self.hass,
            host=self._device[CONF_HOST],
            port=self._device[CONF_PORT],
            noise_psk=self._device[CONF_NOISE_PSK],
            device_name=self._device[CONF_DEVICE_NAME],
            expected_mac=None,
            callbacks=LinkCallbacks(
                connected=on_connected,
                status=on_status,
                vin=on_vin,
                supply_voltage=on_supply,
            ),
        )
        await link.async_start()
        try:
            async with asyncio.timeout(VIN_READ_TIMEOUT):
                result.vin = await found
        except TimeoutError:
            result.connected = link.connected
            result.probe_firmware = link.has_vin_sensor
        else:
            result.connected = True
            result.probe_firmware = True
            await link.async_clear_vin()
        finally:
            await link.async_stop()
        return result

    async def async_step_vin_manual(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Type the VIN."""
        errors: dict[str, str] = {}
        if wants_back(user_input):
            return await self.async_step_vin_method()
        if user_input is not None:
            vin = normalize_vin(user_input.get(CONF_VIN) or "")
            if not check_vin(vin).format_ok:
                errors["base"] = "invalid_vin"
            else:
                return await self._async_decode_vin(vin)
        return self.async_show_form(
            step_id="vin_manual",
            data_schema=vol.Schema({vol.Optional(CONF_VIN): _text(), **back_field()}),
            errors=errors,
        )

    async def _async_decode_vin(self, vin: str) -> ConfigFlowResult:
        domain = await async_get_domain_data(self.hass)
        self._vin = vin
        self._vin_checksum_ok = check_vin(vin).checksum_ok
        try:
            info = await domain.nhtsa.async_decode(vin)
        except InvalidVin:
            self._vin_message = "invalid_vin"
        except NhtsaRateLimited:
            self._vin_message = "rate_limited"
        except NhtsaNoMatch:
            self._vin_message = "no_match"
        except NhtsaError:
            self._vin_message = "unavailable"
        else:
            self._vehicle_info = info
            self._vehicle = {
                CONF_MAKE: info.make,
                CONF_MODEL: info.model,
                CONF_YEAR: info.year,
            }
            return await self.async_step_vehicle_confirm()
        self._vin = None
        return await self.async_step_vin_failed()

    async def async_step_vin_failed(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The VIN could not be decoded: retry or enter the vehicle by hand."""
        return self.async_show_menu(
            step_id="vin_failed",
            menu_options=["vin_manual", "vehicle_manual", "vin_method"],
            description_placeholders={"reason": self._vin_message},
        )

    async def async_step_vehicle_manual(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Enter make, model and year without a VIN."""
        self._vin = None
        self._vehicle_info = None
        return await self._async_vehicle_form("vehicle_manual", user_input, {})

    async def async_step_vehicle_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the NHTSA result; the user confirms or corrects it."""
        info = self._vehicle_info
        assert info is not None
        placeholders = {
            "make": info.make or "?",
            "model": info.model or "?",
            "year": str(info.year or "?"),
            "type": info.vehicle_type or "?",
            "body": info.body_class or "?",
            "trim": info.trim or info.series or "?",
            "engine": info.engine or "?",
            "fuel": info.fuel_type or "?",
            "warnings": ((info.error_text or "") if info.warnings else ""),
            "checksum": "" if self._vin_checksum_ok else "check digit mismatch",
        }
        return await self._async_vehicle_form(
            "vehicle_confirm", user_input, placeholders
        )

    async def _async_vehicle_form(
        self,
        step_id: str,
        user_input: dict[str, Any] | None,
        placeholders: dict[str, str],
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if wants_back(user_input):
            if step_id == "reconfigure_vehicle":
                return await self.async_step_reconfigure()
            return await self.async_step_vin_method()
        if user_input is not None:
            make = (user_input.get(CONF_MAKE) or "").strip()
            model = (user_input.get(CONF_MODEL) or "").strip()
            year = int(user_input[CONF_YEAR])
            if not make or not model:
                errors["base"] = "vehicle_incomplete"
            else:
                self._vehicle = {CONF_MAKE: make, CONF_MODEL: model, CONF_YEAR: year}
                return await self.async_step_repo()
        defaults = self._vehicle
        return self.async_show_form(
            step_id=step_id,
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        CONF_MAKE, default=defaults.get(CONF_MAKE) or ""
                    ): _text(),
                    vol.Optional(
                        CONF_MODEL, default=defaults.get(CONF_MODEL) or ""
                    ): _text(),
                    vol.Required(
                        CONF_YEAR, default=defaults.get(CONF_YEAR) or 2020
                    ): NumberSelector(
                        NumberSelectorConfig(
                            min=1980, max=2035, mode=NumberSelectorMode.BOX
                        )
                    ),
                    **back_field(),
                }
            ),
            description_placeholders=placeholders,
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the device connection or the vehicle without a new VIN."""
        entry = self._get_reconfigure_entry()
        self._device = {
            k: entry.data[k]
            for k in (CONF_HOST, CONF_PORT, CONF_NOISE_PSK, CONF_DEVICE_NAME, CONF_MAC)
            if k in entry.data
        }
        self._options = dict(entry.options)
        return self.async_show_menu(
            step_id="reconfigure",
            menu_options=["reconfigure_device", "reconfigure_vehicle"],
        )

    async def async_step_reconfigure_device(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the host, port and encryption key."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if wants_back(user_input):
            return await self.async_step_reconfigure()
        if user_input is not None and not (user_input.get(CONF_HOST) or "").strip():
            errors["base"] = "field_required"
        elif user_input is not None:
            candidate = {
                CONF_HOST: user_input[CONF_HOST].strip(),
                CONF_PORT: int(user_input[CONF_PORT]),
                CONF_NOISE_PSK: (user_input.get(CONF_NOISE_PSK) or "").strip(),
            }
            try:
                info = await async_test_connection(
                    self.hass,
                    host=candidate[CONF_HOST],
                    port=candidate[CONF_PORT],
                    noise_psk=candidate[CONF_NOISE_PSK],
                )
            except RequiresEncryptionAPIError:
                errors["base"] = "encryption_required"
            except InvalidEncryptionKeyAPIError, InvalidAuthAPIError:
                errors["base"] = "invalid_auth"
            except APIConnectionError, TimeoutError, OSError:
                errors["base"] = "cannot_connect"
            else:
                if dr.format_mac(info.mac_address) != entry.data.get(CONF_MAC):
                    errors["base"] = "wrong_device"
                else:
                    return self.async_update_reload_and_abort(
                        entry, data_updates=candidate
                    )
        return self.async_show_form(
            step_id="reconfigure_device",
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_HOST, default=entry.data[CONF_HOST]): _text(),
                    vol.Required(
                        CONF_PORT, default=entry.data.get(CONF_PORT, DEFAULT_PORT)
                    ): NumberSelector(
                        NumberSelectorConfig(
                            min=1, max=65535, mode=NumberSelectorMode.BOX
                        )
                    ),
                    vol.Optional(
                        CONF_NOISE_PSK, default=entry.data.get(CONF_NOISE_PSK, "")
                    ): _text(),
                    **back_field(),
                }
            ),
            errors=errors,
        )

    async def async_step_reconfigure_vehicle(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change make, model, year and repository, keeping the stored VIN."""
        entry = self._get_reconfigure_entry()
        if user_input is None or not self._vehicle:
            self._vehicle = {
                k: entry.data[k]
                for k in (CONF_MAKE, CONF_MODEL, CONF_YEAR)
                if k in entry.data
            }
        if entry.data.get(CONF_VEHICLE):
            self._vehicle_info = VehicleInfo.from_dict(entry.data[CONF_VEHICLE])
        if user_input is not None:
            return await self._async_vehicle_form("reconfigure_vehicle", user_input, {})
        return await self._async_vehicle_form("reconfigure_vehicle", None, {})

    async def _async_back_to_vehicle(self) -> ConfigFlowResult:
        """Return to the vehicle form the repository step followed."""
        if self.source == "reconfigure":
            return await self.async_step_reconfigure_vehicle()
        if self._vehicle_info is not None:
            return await self.async_step_vehicle_confirm()
        return await self.async_step_vehicle_manual()

    async def _async_finish(self) -> ConfigFlowResult:
        """Create the entry, or update it when reconfiguring."""
        if self.source == "reconfigure":
            entry = self._get_reconfigure_entry()
            data = self._entry_data()
            for key in (CONF_VIN, CONF_VIN_VALID_CHECKSUM, CONF_VEHICLE):
                if key in entry.data and key not in data:
                    data[key] = entry.data[key]
            return self.async_update_reload_and_abort(
                entry, data_updates=data, options=self._entry_options()
            )
        data = self._entry_data()
        title = " ".join(
            str(p)
            for p in (data.get(CONF_YEAR), data.get(CONF_MAKE), data.get(CONF_MODEL))
            if p
        ).title()
        return self.async_create_entry(
            title=title, data=data, options=self._entry_options()
        )


def _tunnel_report(probe: ProbeResult) -> dict[str, str]:
    """Describe a passed connection test (the VIN is shown masked)."""
    info = probe.info
    return {
        "device": (info.name if info else "") or "?",
        "model": (info.model if info else "") or "?",
        "esphome_version": (info.esphome_version if info else "") or "?",
        "bus": probe.bus or "?",
        "supply": (
            f"{probe.supply_voltage:.1f} V" if probe.supply_voltage is not None else "?"
        ),
        "vin": mask_vin(probe.vin) if probe.vin else "?",
    }


def _export_note(firmware: FirmwareResult) -> str:
    """Describe the optional copy into the ESPHome export folder (markdown)."""
    if firmware.export_directory is not None:
        return (
            f"The YAML and the `obd2_components` folder were also copied to "
            f"`{firmware.export_directory}`.\n\n"
        )
    if firmware.export_error:
        return (
            f"The copy to the ESPHome export folder failed ({firmware.export_error}). "
            "Use the downloads below, or fix the folder in the options.\n\n"
        )
    return ""


class Obd2OptionsFlow(SignalSelectionMixin, OptionsFlowWithReload):
    """Change the selected signals and firmware settings later."""

    def __init__(self) -> None:
        """Initialize the flow."""
        self._firmware: FirmwareResult | None = None
        self._loaded = False

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> Any:
        """Load the signal set and show the options menu."""
        if not self._loaded:
            error = await self._async_prepare()
            if error:
                return self.async_abort(reason=error)
        return self.async_show_menu(
            step_id="init", menu_options=["signals_menu", "settings", "firmware"]
        )

    async def _async_prepare(self) -> str | None:
        from . import repo_info_from_entry

        domain = await async_get_domain_data(self.hass)
        entry = self.config_entry
        try:
            catalog = await async_load_catalog(
                domain.github, repo_info_from_entry(entry), entry.data.get(CONF_YEAR)
            )
        except GitHubRateLimited:
            return "rate_limited"
        except GitHubError, NoSignalSet:
            return "signal_set_unavailable"
        self._options = dict(entry.options)
        self._init_selection(
            catalog,
            set(entry.options.get(CONF_SIGNALS, [])),
            entry.options.get(CONF_SHOW_HIDDEN, False),
        )
        self._loaded = True
        return None

    def _entry_options(self) -> dict[str, Any]:
        return {
            **self._options,
            CONF_SIGNALS: sorted(self._selected),
            CONF_SHOW_HIDDEN: self._show_hidden,
            CONF_CATALOG_VERSION: self._catalog.version,
        }

    async def async_step_signals_finish(self) -> Any:
        """Save the selection."""
        self._options = self._entry_options()
        return self.async_create_entry(data=self._options)

    async def _async_signals_back(self) -> Any:
        """Leave the selection menu for the options menu."""
        return await self.async_step_init()

    async def async_step_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> Any:
        """Edit the bus settings and the optional GitHub token."""
        errors: dict[str, str] = {}
        export_dir = ""
        if wants_back(user_input):
            return await self.async_step_init()
        if user_input is not None:
            export_dir = (user_input.get(CONF_FIRMWARE_DIR) or "").strip()
            if export_dir:
                error = await self.hass.async_add_executor_job(
                    export_path_error, self.hass, export_dir
                )
                if error:
                    errors[CONF_FIRMWARE_DIR] = error
        if user_input is not None and not errors:
            options = dict(self._entry_options())
            options[CONF_BIT_RATE] = int(user_input[CONF_BIT_RATE])
            if export_dir:
                options[CONF_FIRMWARE_DIR] = export_dir
            else:
                options.pop(CONF_FIRMWARE_DIR, None)
            options[CONF_REQUIRE_BUS_ACTIVITY] = user_input[CONF_REQUIRE_BUS_ACTIVITY]
            token = (user_input.get(CONF_GITHUB_TOKEN) or "").strip()
            if token:
                options[CONF_GITHUB_TOKEN] = token
            else:
                options.pop(CONF_GITHUB_TOKEN, None)
            return self.async_create_entry(data=options)
        current = (
            {**self._entry_options(), **user_input}
            if user_input is not None
            else self._entry_options()
        )
        return self.async_show_form(
            step_id="settings",
            errors=errors,
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_BIT_RATE,
                        default=str(current.get(CONF_BIT_RATE, DEFAULT_BIT_RATE)),
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=[str(b) for b in BIT_RATE_OPTIONS],
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    ),
                    vol.Required(
                        CONF_REQUIRE_BUS_ACTIVITY,
                        default=current.get(CONF_REQUIRE_BUS_ACTIVITY, True),
                    ): BooleanSelector(),
                    vol.Optional(
                        CONF_FIRMWARE_DIR, default=current.get(CONF_FIRMWARE_DIR, "")
                    ): _text(),
                    vol.Optional(
                        CONF_GITHUB_TOKEN, default=current.get(CONF_GITHUB_TOKEN, "")
                    ): _text(),
                    **back_field(),
                }
            ),
        )

    async def async_step_firmware(
        self, user_input: dict[str, Any] | None = None
    ) -> Any:
        """Regenerate the firmware for the current selection."""
        if wants_back(user_input):
            return await self.async_step_init()
        if user_input is not None:
            return self.async_abort(reason="firmware_regenerated")
        entry = self.config_entry
        self._firmware = await async_generate_firmware(
            self.hass,
            data=entry.data,
            options=self._entry_options(),
            catalog=self._catalog,
            selected=self._selected,
        )
        return self.async_show_form(
            step_id="firmware",
            data_schema=vol.Schema(
                {
                    vol.Optional("yaml", default=self._firmware.yaml_text): _text(True),
                    **back_field(),
                }
            ),
            description_placeholders=Obd2FlowBase._firmware_placeholders(
                self._firmware
            ),
        )
