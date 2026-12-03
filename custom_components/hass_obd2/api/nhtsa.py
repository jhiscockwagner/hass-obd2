"""NHTSA vPIC VIN decoder client."""

from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass, field
import hashlib
import logging
import time
from typing import Any

from aiohttp import ClientError, ClientSession

from .cache import JsonCache

_LOGGER = logging.getLogger(__name__)

URL = (
    "https://vpic.nhtsa.dot.gov/api/vehicles/DecodeVinValuesExtended/{vin}?format=json"
)
REQUEST_TIMEOUT = 20
CACHE_TTL = 90 * 24 * 3600
VIN_ALPHABET = "ABCDEFGHJKLMNPRSTUVWXYZ0123456789"
_TRANSLITERATE = {
    **{str(d): d for d in range(10)},
    **dict(zip("ABCDEFGH", range(1, 9), strict=True)),
    **dict(zip("JKLMN", range(1, 6), strict=True)),
    "P": 7,
    "R": 9,
    **dict(zip("STUVWXYZ", range(2, 10), strict=True)),
}
_WEIGHTS = (8, 7, 6, 5, 4, 3, 2, 10, 0, 9, 8, 7, 6, 5, 4, 3, 2)
CHECKSUM_ERROR_CODES = {"1"}


class NhtsaError(Exception):
    """Base error of the NHTSA client."""


class NhtsaUnavailable(NhtsaError):
    """The service could not be reached or answered with a server error."""


class NhtsaRateLimited(NhtsaError):
    """The service asked the client to slow down."""

    def __init__(self, retry_after: float | None = None) -> None:
        """Initialize with the suggested delay in seconds."""
        super().__init__("rate limited")
        self.retry_after = retry_after


class NhtsaInvalidResponse(NhtsaError):
    """The response could not be understood."""


class NhtsaNoMatch(NhtsaError):
    """The VIN did not decode to a vehicle."""


class InvalidVin(NhtsaError):
    """The VIN is malformed."""


@dataclass(frozen=True, slots=True)
class VinCheck:
    """Result of local VIN validation."""

    format_ok: bool
    checksum_ok: bool


def normalize_vin(vin: str) -> str:
    """Upper-case and strip a VIN."""
    return vin.strip().upper().replace(" ", "")


def check_vin(vin: str) -> VinCheck:
    """Validate the VIN format and the North American check digit."""
    vin = normalize_vin(vin)
    if len(vin) != 17 or any(c not in VIN_ALPHABET for c in vin):
        return VinCheck(False, False)
    total = sum(_TRANSLITERATE[c] * w for c, w in zip(vin, _WEIGHTS, strict=True))
    remainder = total % 11
    expected = "X" if remainder == 10 else str(remainder)
    return VinCheck(True, vin[8] == expected)


def mask_vin(vin: str) -> str:
    """Return a log-safe form of a VIN: only the manufacturer prefix survives."""
    vin = normalize_vin(vin)
    return f"{vin[:3]}{'*' * max(len(vin) - 3, 0)}"


def vin_cache_key(vin: str) -> str:
    """Return a cache key that does not contain the VIN."""
    return hashlib.sha256(normalize_vin(vin).encode()).hexdigest()[:24]


@dataclass(frozen=True, slots=True)
class VehicleInfo:
    """The relevant parts of an NHTSA decode."""

    make: str | None = None
    model: str | None = None
    year: int | None = None
    vehicle_type: str | None = None
    series: str | None = None
    trim: str | None = None
    body_class: str | None = None
    fuel_type: str | None = None
    fuel_type_secondary: str | None = None
    engine: str | None = None
    drive_type: str | None = None
    manufacturer: str | None = None
    electrification: str | None = None
    error_codes: tuple[str, ...] = ()
    error_text: str | None = None
    extra: dict[str, str] = field(default_factory=dict)

    @property
    def complete(self) -> bool:
        """Return True if make, model and year are all known."""
        return bool(self.make and self.model and self.year)

    @property
    def warnings(self) -> tuple[str, ...]:
        """Return the non-fatal NHTSA error codes."""
        return tuple(c for c in self.error_codes if c != "0")

    @property
    def checksum_failed(self) -> bool:
        """Return True if NHTSA reported a bad check digit."""
        return bool(CHECKSUM_ERROR_CODES & set(self.error_codes))

    def as_dict(self) -> dict[str, Any]:
        """Serialize to plain data for the config entry or cache."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> VehicleInfo:
        """Restore from ``as_dict`` output."""
        data = dict(data)
        data["error_codes"] = tuple(data.get("error_codes", ()))
        return cls(**data)


def _text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value if value and value.lower() != "not applicable" else None


def parse_decode(payload: Any) -> VehicleInfo:
    """Parse and validate a ``DecodeVinValuesExtended`` response."""
    if not isinstance(payload, dict):
        raise NhtsaInvalidResponse("not a JSON object")
    results = payload.get("Results")
    if not isinstance(results, list) or not results or not isinstance(results[0], dict):
        raise NhtsaInvalidResponse("no results")
    row: dict[str, Any] = results[0]
    codes = tuple(
        c.strip() for c in str(row.get("ErrorCode", "")).split(",") if c.strip()
    )
    year_text = _text(row.get("ModelYear"))
    year = int(year_text) if year_text and year_text.isdigit() else None
    engine_bits = [
        _text(row.get("DisplacementL")) and f"{float(row['DisplacementL']):.1f} L",
        _text(row.get("EngineCylinders")) and f"{row['EngineCylinders']} cyl",
        _text(row.get("EngineModel")),
    ]
    info = VehicleInfo(
        make=_text(row.get("Make")),
        model=_text(row.get("Model")),
        year=year,
        vehicle_type=_text(row.get("VehicleType")),
        series=_text(row.get("Series")),
        trim=_text(row.get("Trim")),
        body_class=_text(row.get("BodyClass")),
        fuel_type=_text(row.get("FuelTypePrimary")),
        fuel_type_secondary=_text(row.get("FuelTypeSecondary")),
        engine=" ".join(b for b in engine_bits if b) or None,
        drive_type=_text(row.get("DriveType")),
        manufacturer=_text(row.get("Manufacturer")),
        electrification=_text(row.get("ElectrificationLevel")),
        error_codes=codes,
        error_text=_text(row.get("ErrorText")),
    )
    if not info.make and not info.model:
        raise NhtsaNoMatch("NHTSA returned no vehicle")
    return info


class NhtsaClient:
    """Decode VINs through NHTSA vPIC, with a persistent cache."""

    def __init__(self, session: ClientSession, cache: JsonCache) -> None:
        """Initialize the client."""
        self._session = session
        self._cache = cache

    async def async_decode(self, vin: str) -> VehicleInfo:
        """Decode a VIN. A cached result is returned without a request."""
        vin = normalize_vin(vin)
        if not check_vin(vin).format_ok:
            raise InvalidVin("VIN must be 17 characters without I, O or Q")
        key = f"vin_{vin_cache_key(vin)}"
        cached = self._cache.get(key)
        if cached and time.time() - cached["time"] < CACHE_TTL:
            return VehicleInfo.from_dict(cached["info"])
        payload = await self._async_request(vin)
        info = parse_decode(payload)
        if info.complete:
            self._cache.set(key, {"time": time.time(), "info": info.as_dict()})
        _LOGGER.debug("Decoded VIN %s: %s %s", mask_vin(vin), info.make, info.model)
        return info

    async def _async_request(self, vin: str) -> Any:
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                response = await self._session.get(URL.format(vin=vin))
                if response.status == 429:
                    raise NhtsaRateLimited(
                        _retry_after(response.headers.get("Retry-After"))
                    )
                if response.status >= 500:
                    raise NhtsaUnavailable(f"HTTP {response.status}")
                if response.status >= 400:
                    raise NhtsaInvalidResponse(f"HTTP {response.status}")
                return await response.json(content_type=None)
        except TimeoutError as err:
            raise NhtsaUnavailable("timeout") from err
        except ClientError as err:
            raise NhtsaUnavailable("connection failed") from err
        except ValueError as err:
            raise NhtsaInvalidResponse("not JSON") from err


def _retry_after(value: str | None) -> float | None:
    try:
        return float(value) if value is not None else None
    except ValueError:
        return None
