"""Tests for the NHTSA and GitHub clients and the repository matcher."""

from __future__ import annotations

import json
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
import pytest
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.hass_obd2.api.cache import JsonCache
from custom_components.hass_obd2.api.github import (
    GitHubClient,
    GitHubNotFound,
    GitHubRateLimited,
    GitHubUnavailable,
    RepoInfo,
)
from custom_components.hass_obd2.api.nhtsa import (
    InvalidVin,
    NhtsaClient,
    NhtsaInvalidResponse,
    NhtsaNoMatch,
    NhtsaRateLimited,
    NhtsaUnavailable,
    check_vin,
    mask_vin,
    parse_decode,
)
from custom_components.hass_obd2.obdb.matcher import (
    detect_variants,
    match_repos,
    search_repos,
)

VIN = "5YJ3E1EA7KF317000"
NHTSA_URL = (
    f"https://vpic.nhtsa.dot.gov/api/vehicles/DecodeVinValuesExtended/{VIN}?format=json"
)
NHTSA_OK = {
    "Count": 1,
    "Message": "Results returned successfully.",
    "Results": [
        {
            "Make": "TESLA",
            "Model": "Model 3",
            "ModelYear": "2019",
            "VehicleType": "PASSENGER CAR",
            "BodyClass": "Sedan/Saloon",
            "FuelTypePrimary": "Electric",
            "ElectrificationLevel": "BEV (Battery Electric Vehicle)",
            "DisplacementL": "",
            "ErrorCode": "1",
            "ErrorText": "1 - Check Digit (9th position) does not calculate properly",
        }
    ],
}


@pytest.fixture(name="cache")
async def cache_fixture(hass: HomeAssistant) -> JsonCache:
    cache = JsonCache(hass, "hass_obd2_test")
    await cache.async_load()
    return cache


@pytest.mark.parametrize(
    ("vin", "format_ok", "checksum_ok"),
    [
        ("1M8GDM9AXKP042788", True, True),
        ("1m8gdm9axkp042788", True, True),
        (VIN, True, False),
        ("1M8GDM9A", False, False),
        ("1M8GDM9AXKP04278O", False, False),
        ("", False, False),
    ],
)
def test_vin_validation(vin: str, format_ok: bool, checksum_ok: bool) -> None:
    result = check_vin(vin)
    assert (result.format_ok, result.checksum_ok) == (format_ok, checksum_ok)


def test_vin_is_masked_for_logs() -> None:
    assert mask_vin(VIN) == "5YJ**************"
    assert VIN[3:] not in mask_vin(VIN)


async def test_decode_success_and_cache(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, cache: JsonCache
) -> None:
    aioclient_mock.get(NHTSA_URL, json=NHTSA_OK)
    client = NhtsaClient(async_get_clientsession(hass), cache)
    info = await client.async_decode(VIN)
    assert (info.make, info.model, info.year) == ("TESLA", "Model 3", 2019)
    assert info.complete
    assert info.checksum_failed
    again = await client.async_decode(VIN.lower())
    assert again == info
    assert aioclient_mock.call_count == 1
    assert VIN not in json.dumps(cache._data)


async def test_decode_invalid_vin_does_not_call_api(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, cache: JsonCache
) -> None:
    client = NhtsaClient(async_get_clientsession(hass), cache)
    with pytest.raises(InvalidVin):
        await client.async_decode("SHORT")
    assert aioclient_mock.call_count == 0


async def test_decode_incomplete_vin_is_returned_but_not_cached(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, cache: JsonCache
) -> None:
    partial = {
        "Results": [{"Make": "FORD", "Model": "", "ModelYear": "", "ErrorCode": "6,8"}]
    }
    aioclient_mock.get(NHTSA_URL, json=partial)
    client = NhtsaClient(async_get_clientsession(hass), cache)
    info = await client.async_decode(VIN)
    assert info.make == "FORD"
    assert not info.complete
    assert info.warnings == ("6", "8")
    await client.async_decode(VIN)
    assert aioclient_mock.call_count == 2


async def test_decode_no_match(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, cache: JsonCache
) -> None:
    aioclient_mock.get(
        NHTSA_URL, json={"Results": [{"Make": "", "Model": "", "ErrorCode": "7"}]}
    )
    with pytest.raises(NhtsaNoMatch):
        await NhtsaClient(async_get_clientsession(hass), cache).async_decode(VIN)


@pytest.mark.parametrize(
    ("kwargs", "error"),
    [
        ({"status": 500}, NhtsaUnavailable),
        ({"status": 503}, NhtsaUnavailable),
        ({"status": 429, "headers": {"Retry-After": "12"}}, NhtsaRateLimited),
        ({"status": 404}, NhtsaInvalidResponse),
        ({"status": 200, "text": "<html>"}, NhtsaInvalidResponse),
        ({"status": 200, "json": {"Results": []}}, NhtsaInvalidResponse),
        ({"status": 200, "json": []}, NhtsaInvalidResponse),
        ({"exc": TimeoutError()}, NhtsaUnavailable),
    ],
)
async def test_decode_errors(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    cache: JsonCache,
    kwargs: dict,
    error: type[Exception],
) -> None:
    aioclient_mock.get(NHTSA_URL, **kwargs)
    with pytest.raises(error):
        await NhtsaClient(async_get_clientsession(hass), cache).async_decode(VIN)


async def test_rate_limit_carries_retry_after(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, cache: JsonCache
) -> None:
    aioclient_mock.get(NHTSA_URL, status=429, headers={"Retry-After": "12"})
    with pytest.raises(NhtsaRateLimited) as err:
        await NhtsaClient(async_get_clientsession(hass), cache).async_decode(VIN)
    assert err.value.retry_after == 12


def test_parse_decode_rejects_non_objects() -> None:
    with pytest.raises(NhtsaInvalidResponse):
        parse_decode("nope")


ORG_URL = "https://api.github.com/orgs/OBDb/repos?per_page=100&page=1"
ORG_URL_2 = "https://api.github.com/organizations/1/repos?per_page=100&page=2"


def _repo(name: str, branch: str = "main", archived: bool = False) -> dict:
    return {"name": name, "default_branch": branch, "archived": archived}


async def test_repo_index_paginates_and_caches(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, cache: JsonCache
) -> None:
    aioclient_mock.get(
        ORG_URL,
        json=[_repo("Hyundai-Elantra"), _repo("Old", archived=True)],
        headers={
            "Link": f'<{ORG_URL_2}>; rel="next", <{ORG_URL_2}>; rel="last"',
            "ETag": 'W/"a"',
        },
    )
    aioclient_mock.get(ORG_URL_2, json=[_repo("Ford-Mustang-Mach-E", "master")])
    client = GitHubClient(async_get_clientsession(hass), cache)
    repos = await client.async_get_repo_index()
    assert repos == [
        RepoInfo("Hyundai-Elantra"),
        RepoInfo("Ford-Mustang-Mach-E", "master"),
    ]
    assert aioclient_mock.call_count == 2
    assert await client.async_get_repo_index() == repos
    assert aioclient_mock.call_count == 2


async def test_repo_index_revalidates_with_etag(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, cache: JsonCache
) -> None:
    aioclient_mock.get(ORG_URL, json=[_repo("A-B")], headers={"ETag": 'W/"a"'})
    client = GitHubClient(async_get_clientsession(hass), cache, token="tok")
    await client.async_get_repo_index()
    aioclient_mock.clear_requests()
    aioclient_mock.get(ORG_URL, status=304)
    repos = await client.async_get_repo_index(force=True)
    assert repos == [RepoInfo("A-B")]
    headers = aioclient_mock.mock_calls[0][3]
    assert headers["If-None-Match"] == 'W/"a"'
    assert headers["Authorization"] == "Bearer tok"


@pytest.mark.parametrize(
    ("status", "headers"),
    [
        (429, {"Retry-After": "30"}),
        (403, {"X-RateLimit-Remaining": "0", "Retry-After": "30"}),
    ],
)
async def test_rate_limited_index_raises_with_retry_after(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    cache: JsonCache,
    status: int,
    headers: dict,
) -> None:
    aioclient_mock.get(ORG_URL, status=status, headers=headers)
    with pytest.raises(GitHubRateLimited) as err:
        await GitHubClient(async_get_clientsession(hass), cache).async_get_repo_index()
    assert err.value.retry_after == 30


async def test_stale_index_used_when_github_is_down(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, cache: JsonCache
) -> None:
    aioclient_mock.get(ORG_URL, json=[_repo("A-B")])
    client = GitHubClient(async_get_clientsession(hass), cache)
    await client.async_get_repo_index()
    aioclient_mock.clear_requests()
    aioclient_mock.get(ORG_URL, status=503)
    assert await client.async_get_repo_index(force=True) == [RepoInfo("A-B")]


async def test_index_unavailable_without_cache(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, cache: JsonCache
) -> None:
    aioclient_mock.get(ORG_URL, status=502)
    with pytest.raises(GitHubUnavailable):
        await GitHubClient(async_get_clientsession(hass), cache).async_get_repo_index()


RAW = "https://raw.githubusercontent.com/OBDb/Hyundai-Elantra/main/signalsets/v3"


async def test_signalset_download_etag_and_cache(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, cache: JsonCache
) -> None:
    aioclient_mock.get(
        f"{RAW}/default.json", json={"commands": []}, headers={"ETag": '"x"'}
    )
    client = GitHubClient(async_get_clientsession(hass), cache)
    repo = RepoInfo("Hyundai-Elantra")
    doc = await client.async_get_signalset(repo)
    assert doc.data == {"commands": []}
    assert not doc.from_cache
    assert (await client.async_get_signalset(repo)).from_cache
    assert aioclient_mock.call_count == 1
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{RAW}/default.json", status=304)
    revalidated = await client.async_get_signalset(repo, force=True)
    assert revalidated.from_cache
    assert aioclient_mock.mock_calls[0][3]["If-None-Match"] == '"x"'


async def test_signalset_not_found_and_invalid_json(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, cache: JsonCache
) -> None:
    client = GitHubClient(async_get_clientsession(hass), cache)
    aioclient_mock.get(f"{RAW}/2020.json", status=404)
    aioclient_mock.get(f"{RAW}/default.json", text="{broken")
    repo = RepoInfo("Hyundai-Elantra")
    with pytest.raises(GitHubNotFound):
        await client.async_get_signalset(repo, "2020.json")
    with pytest.raises(Exception, match="not valid JSON"):
        await client.async_get_signalset(repo)


async def test_list_signalset_files(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, cache: JsonCache
) -> None:
    aioclient_mock.get(
        "https://api.github.com/repos/OBDb/Hyundai-Elantra/git/trees/main:signalsets/v3",
        json={
            "tree": [
                {"path": "default.json", "type": "blob"},
                {"path": "2018-2020.json", "type": "blob"},
                {"path": "README.md", "type": "blob"},
            ]
        },
    )
    client = GitHubClient(async_get_clientsession(hass), cache)
    files = await client.async_list_signalset_files(RepoInfo("Hyundai-Elantra"))
    assert files == ["default.json", "2018-2020.json"]


REPOS = [
    "Hyundai-Elantra",
    "Hyundai-Elantra-GT",
    "Ford-Mustang",
    "Ford-Mustang-Mach-E",
    "Ford-F-150",
    "Ford-F-150-Lightning",
    "Chevrolet-Silverado",
    "Chevrolet-Silverado-1500",
    "Volkswagen-ID.4",
    "Mercedes-Benz-C-Class",
    "Land-Rover-Defender",
    "Honda-Civic",
    "Honda-Civic-Type-R",
]


@pytest.mark.parametrize(
    ("make", "model", "series", "proposal"),
    [
        ("HYUNDAI", "Elantra", None, "Hyundai-Elantra"),
        ("FORD", "Mustang Mach-E", None, "Ford-Mustang-Mach-E"),
        ("FORD", "Mustang", None, "Ford-Mustang"),
        ("FORD", "F-150", None, "Ford-F-150"),
        ("VOLKSWAGEN", "ID.4", None, "Volkswagen-ID.4"),
        ("VW", "ID.4", None, "Volkswagen-ID.4"),
        ("MERCEDES-BENZ", "C-Class", None, "Mercedes-Benz-C-Class"),
        ("LAND ROVER", "Defender", None, "Land-Rover-Defender"),
        ("CHEVROLET", "Silverado 1500", None, "Chevrolet-Silverado-1500"),
        ("CHEVROLET", "Silverado 2500HD", None, "Chevrolet-Silverado"),
        ("HONDA", "Civic Hatchback", "Civic", "Honda-Civic"),
    ],
)
def test_make_model_matching(
    make: str, model: str, series: str | None, proposal: str
) -> None:
    result = match_repos(REPOS, make, model, series)
    assert result.proposal is not None
    assert result.proposal.name == proposal
    assert result.candidates[0] == result.proposal


def test_no_matching_repository() -> None:
    result = match_repos(REPOS, "TESLA", "Model 3")
    assert result.proposal is None
    assert result.candidates == ()
    assert result.ambiguous


def test_closest_matches_are_suggestions_not_proposals() -> None:
    result = match_repos(REPOS, "HYUNDAI", "Elantr")
    assert result.proposal is None
    assert result.candidates[0].name.startswith("Hyundai-Elantra")


def test_multiple_possible_repositories() -> None:
    result = match_repos(REPOS, "FORD", "F")
    assert result.proposal is None
    assert {c.name for c in result.candidates} >= {"Ford-F-150", "Ford-Mustang"} - {
        "Ford-Mustang"
    }
    assert len(result.candidates) >= 2


def test_search_repos() -> None:
    assert search_repos(REPOS, "mach e") == ["Ford-Mustang-Mach-E"]
    assert search_repos(REPOS, "civic")[:1] == ["Honda-Civic"]
    assert search_repos(REPOS, "   ") == []


VARIANT_REPOS = [
    "Toyota-RAV4",
    "Toyota-RAV4-Hybrid",
    "Toyota-RAV4-Prime",
    "Toyota-Camry",
    "Ford-Escape",
    "Ford-Escape-PHEV",
]


@pytest.mark.parametrize(
    ("make", "model", "kwargs", "proposal"),
    [
        ("TOYOTA", "RAV4", {}, "Toyota-RAV4"),
        (
            "TOYOTA",
            "RAV4",
            {"electrification": "HEV (Hybrid Electric Vehicle)"},
            "Toyota-RAV4-Hybrid",
        ),
        (
            "TOYOTA",
            "RAV4",
            {"fuel_primary": "Gasoline", "fuel_secondary": "Electric"},
            "Toyota-RAV4-Hybrid",
        ),
        ("TOYOTA", "RAV4", {"descriptors": ["Hybrid XLE"]}, "Toyota-RAV4-Hybrid"),
        (
            "TOYOTA",
            "RAV4",
            {"electrification": "PHEV (Plug-in Hybrid Electric Vehicle)"},
            "Toyota-RAV4-Prime",
        ),
        ("TOYOTA", "RAV4", {"descriptors": ["Prime"]}, "Toyota-RAV4-Prime"),
        (
            "TOYOTA",
            "RAV4",
            {"electrification": "Mild Hybrid (MHEV)"},
            "Toyota-RAV4",
        ),
        (
            "FORD",
            "Escape",
            {"electrification": "PHEV (Plug-in Hybrid Electric Vehicle)"},
            "Ford-Escape-PHEV",
        ),
        ("TOYOTA", "Camry", {"electrification": "HEV"}, "Toyota-Camry"),
    ],
)
def test_powertrain_variant_matching(
    make: str, model: str, kwargs: dict[str, Any], proposal: str
) -> None:
    variants = detect_variants(**kwargs)
    result = match_repos(VARIANT_REPOS, make, model, None, variants)
    assert result.proposal is not None
    assert result.proposal.name == proposal


def test_plug_in_hybrid_falls_back_to_hybrid_repository() -> None:
    variants = detect_variants(electrification="PHEV (Plug-in Hybrid Electric Vehicle)")
    result = match_repos(
        ["Toyota-RAV4", "Toyota-RAV4-Hybrid"], "TOYOTA", "RAV4", None, variants
    )
    assert result.proposal is not None
    assert result.proposal.name == "Toyota-RAV4-Hybrid"
