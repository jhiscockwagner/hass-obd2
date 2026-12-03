"""Download and assemble the signal set of a vehicle from OBDb."""

from __future__ import annotations

import hashlib
import json
import logging

from ..obdb.catalog import VehicleCatalog, build_catalog
from ..obdb.filters import select_year_files
from ..obdb.models import SignalSet
from ..obdb.parser import SignalSetError, parse_signalset
from .github import (
    STANDARD_REPO,
    GitHubClient,
    GitHubError,
    GitHubNotFound,
    RepoInfo,
    SignalSetDocument,
)

_LOGGER = logging.getLogger(__name__)
DEFAULT_FILE = "default.json"


class NoSignalSet(Exception):
    """The repository has no usable signal definitions."""


def _version(document: SignalSetDocument) -> str:
    if document.etag:
        return document.etag
    return hashlib.sha256(
        json.dumps(document.data, sort_keys=True).encode()
    ).hexdigest()[:16]


async def async_load_catalog(
    client: GitHubClient,
    repo: RepoInfo,
    year: int | None,
    *,
    force: bool = False,
) -> VehicleCatalog:
    """Fetch ``default.json``, the matching year files and the standard PIDs.

    Raises ``NoSignalSet`` if the repository has no signals at all, and the GitHub
    errors if the files cannot be fetched.
    """
    year_files: list[str] = []
    if year is not None:
        try:
            names = await client.async_list_signalset_files(repo)
        except GitHubError as err:
            _LOGGER.debug("Could not list year files for %s: %s", repo.name, err)
        else:
            year_files = select_year_files(names, year)

    layers: list[tuple[str, SignalSet]] = []
    versions: dict[str, str] = {}
    for filename in [*year_files, DEFAULT_FILE]:
        try:
            document = await client.async_get_signalset(repo, filename, force=force)
        except GitHubNotFound:
            if filename == DEFAULT_FILE:
                raise NoSignalSet(f"{repo.name} has no {DEFAULT_FILE}") from None
            continue
        try:
            layers.append((filename, parse_signalset(document.data)))
        except SignalSetError as err:
            if filename == DEFAULT_FILE:
                raise NoSignalSet(f"{repo.name}/{filename}: {err}") from err
            _LOGGER.warning("Ignoring unusable %s/%s: %s", repo.name, filename, err)
            continue
        versions[filename] = _version(document)

    if repo.name != STANDARD_REPO:
        standard = RepoInfo(STANDARD_REPO)
        try:
            document = await client.async_get_signalset(
                standard, DEFAULT_FILE, force=force
            )
            layers.append(
                (f"{STANDARD_REPO}/{DEFAULT_FILE}", parse_signalset(document.data))
            )
            versions[f"{STANDARD_REPO}/{DEFAULT_FILE}"] = _version(document)
        except (GitHubError, SignalSetError) as err:
            _LOGGER.warning("Standard OBD-II PIDs unavailable: %s", err)

    vehicle_layers = [
        layer for layer in layers if not layer[0].startswith(STANDARD_REPO)
    ]
    if repo.name == STANDARD_REPO:
        vehicle_layers = layers
    if not build_catalog(repo.name, year, vehicle_layers).signals:
        raise NoSignalSet(f"{repo.name} defines no signals for {year}")
    return build_catalog(repo.name, year, layers, versions=versions)
