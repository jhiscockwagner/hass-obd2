"""OBDb access through GitHub: repository index and signal set files."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
import logging
import re
import time
from typing import Any
from urllib.parse import quote

from aiohttp import ClientError, ClientResponse, ClientSession

from .cache import JsonCache

_LOGGER = logging.getLogger(__name__)

ORG = "OBDb"
API = "https://api.github.com"
RAW = "https://raw.githubusercontent.com"
SIGNALSET_DIR = "signalsets/v3"
STANDARD_REPO = "SAEJ1979"
INDEX_TTL = 24 * 3600
SIGNALSET_TTL = 24 * 3600
REQUEST_TIMEOUT = 30
PAGE_SIZE = 100
MAX_PAGES = 30
INDEX_KEY = "repo_index"


class GitHubError(Exception):
    """Base error of the GitHub client."""


class GitHubUnavailable(GitHubError):
    """GitHub could not be reached."""


class GitHubRateLimited(GitHubError):
    """The API rate limit is exhausted."""

    def __init__(self, retry_after: float | None = None) -> None:
        """Initialize with the delay in seconds until requests are allowed."""
        super().__init__("rate limited")
        self.retry_after = retry_after


class GitHubNotFound(GitHubError):
    """The repository or file does not exist."""


@dataclass(frozen=True, slots=True)
class RepoInfo:
    """An OBDb repository."""

    name: str
    default_branch: str = "main"


@dataclass(frozen=True, slots=True)
class SignalSetDocument:
    """A downloaded signal set file."""

    repo: str
    filename: str
    data: dict[str, Any]
    etag: str | None
    fetched_at: float
    from_cache: bool = False


def _headers(token: str | None, extra: dict[str, str] | None = None) -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "hass-obd2-integration",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if extra:
        headers.update(extra)
    return headers


def rate_limit_delay(response: ClientResponse | Any) -> float | None:
    """Return seconds until the limit resets, from ``Retry-After`` or the reset header."""
    retry = response.headers.get("Retry-After")
    if retry is not None:
        try:
            return float(retry)
        except ValueError:
            return None
    reset = response.headers.get("X-RateLimit-Reset")
    if reset is not None:
        try:
            return max(float(reset) - time.time(), 0)
        except ValueError:
            return None
    return None


def is_rate_limited(response: ClientResponse | Any) -> bool:
    """Return True for a 429 or a 403 with an exhausted quota."""
    if response.status == 429:
        return True
    return (
        response.status == 403 and response.headers.get("X-RateLimit-Remaining") == "0"
    )


class GitHubClient:
    """Fetch repository metadata and signal sets with caching and ETags."""

    def __init__(
        self, session: ClientSession, cache: JsonCache, token: str | None = None
    ) -> None:
        """Initialize the client."""
        self._session = session
        self._cache = cache
        self._token = token or None

    def set_token(self, token: str | None) -> None:
        """Use (or stop using) a personal access token for API requests."""
        self._token = token or None

    async def async_get_repo_index(self, *, force: bool = False) -> list[RepoInfo]:
        """Return all OBDb repositories, cached for 24 hours."""
        cached = self._cache.get(INDEX_KEY)
        fresh = cached and time.time() - cached["time"] < INDEX_TTL
        if cached and fresh and not force:
            return _repos_from_cache(cached)
        try:
            repos = await self._async_fetch_index(cached)
        except (GitHubRateLimited, GitHubUnavailable) as err:
            if cached:
                _LOGGER.debug("Using stale OBDb repository index: %s", err)
                return _repos_from_cache(cached)
            raise
        return repos

    async def _async_fetch_index(self, cached: dict[str, Any] | None) -> list[RepoInfo]:
        url: str | None = f"{API}/orgs/{ORG}/repos?per_page={PAGE_SIZE}&page=1"
        etag = cached.get("etag") if cached else None
        repos: list[RepoInfo] = []
        first_etag: str | None = None
        for page in range(1, MAX_PAGES + 1):
            headers = {"If-None-Match": etag} if etag and page == 1 else None
            response = await self._get(url or "", headers)
            async with response:
                if response.status == 304 and cached:
                    cached["time"] = time.time()
                    self._cache.set(INDEX_KEY, cached)
                    return _repos_from_cache(cached)
                self._raise_for_status(response)
                body = await response.json(content_type=None)
                if page == 1:
                    first_etag = response.headers.get("ETag")
                if not isinstance(body, list):
                    raise GitHubError("unexpected repository list")
                repos.extend(
                    RepoInfo(r["name"], r.get("default_branch") or "main")
                    for r in body
                    if isinstance(r, dict) and r.get("name") and not r.get("archived")
                )
                url = _next_link(response.headers.get("Link"))
            if not url:
                break
        self._cache.set(
            INDEX_KEY,
            {
                "time": time.time(),
                "etag": first_etag,
                "repos": [[r.name, r.default_branch] for r in repos],
            },
        )
        return repos

    async def async_list_signalset_files(self, repo: RepoInfo) -> list[str]:
        """List the file names in ``signalsets/v3`` (one API request)."""
        key = f"tree_{repo.name}"
        cached = self._cache.get(key)
        if cached and time.time() - cached["time"] < SIGNALSET_TTL:
            return list(cached["files"])
        url = (
            f"{API}/repos/{ORG}/{quote(repo.name)}/git/trees/"
            f"{quote(repo.default_branch)}:{SIGNALSET_DIR}"
        )
        try:
            response = await self._get(url, None)
            async with response:
                self._raise_for_status(response)
                body = await response.json(content_type=None)
        except GitHubRateLimited, GitHubUnavailable:
            if cached:
                return list(cached["files"])
            raise
        files = [
            item["path"]
            for item in body.get("tree", [])
            if item.get("type") == "blob" and item["path"].endswith(".json")
        ]
        self._cache.set(key, {"time": time.time(), "files": files})
        return files

    async def async_get_signalset(
        self, repo: RepoInfo, filename: str = "default.json", *, force: bool = False
    ) -> SignalSetDocument:
        """Download a signal set file, revalidating a cached copy with its ETag."""
        key = f"signalset_{repo.name}_{filename}"
        cached = self._cache.get(key)
        if cached and not force and time.time() - cached["time"] < SIGNALSET_TTL:
            return _document(repo.name, filename, cached, from_cache=True)
        url = (
            f"{RAW}/{ORG}/{quote(repo.name)}/{quote(repo.default_branch)}/"
            f"{SIGNALSET_DIR}/{quote(filename)}"
        )
        headers = (
            {"If-None-Match": cached["etag"]} if cached and cached.get("etag") else None
        )
        try:
            response = await self._get(url, headers, api=False)
            async with response:
                if response.status == 304 and cached:
                    cached["time"] = time.time()
                    self._cache.set(key, cached)
                    return _document(repo.name, filename, cached, from_cache=True)
                self._raise_for_status(response)
                text = await response.text()
                etag = response.headers.get("ETag")
        except GitHubRateLimited, GitHubUnavailable:
            if cached:
                return _document(repo.name, filename, cached, from_cache=True)
            raise
        try:
            data = json.loads(text)
        except ValueError as err:
            raise GitHubError(f"{repo.name}/{filename} is not valid JSON") from err
        entry = {"time": time.time(), "etag": etag, "data": data}
        self._cache.set(key, entry)
        return _document(repo.name, filename, entry, from_cache=False)

    async def _get(
        self, url: str, headers: dict[str, str] | None, *, api: bool = True
    ) -> ClientResponse:
        request_headers = _headers(self._token if api else None, headers)
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                return await self._session.get(url, headers=request_headers)
        except TimeoutError as err:
            raise GitHubUnavailable("timeout") from err
        except ClientError as err:
            raise GitHubUnavailable("connection failed") from err

    @staticmethod
    def _raise_for_status(response: ClientResponse) -> None:
        if is_rate_limited(response):
            raise GitHubRateLimited(rate_limit_delay(response))
        if response.status == 404:
            raise GitHubNotFound(str(response.url))
        if response.status >= 500:
            raise GitHubUnavailable(f"HTTP {response.status}")
        if response.status >= 400:
            raise GitHubError(f"HTTP {response.status}")


def _next_link(header: str | None) -> str | None:
    """Return the ``rel="next"`` URL of a ``Link`` header."""
    if not header:
        return None
    match = re.search(r'<([^>]+)>\s*;\s*rel="next"', header)
    return match.group(1) if match else None


def _repos_from_cache(cached: dict[str, Any]) -> list[RepoInfo]:
    return [RepoInfo(name, branch) for name, branch in cached["repos"]]


def _document(
    repo: str, filename: str, entry: dict[str, Any], *, from_cache: bool
) -> SignalSetDocument:
    return SignalSetDocument(
        repo, filename, entry["data"], entry.get("etag"), entry["time"], from_cache
    )
