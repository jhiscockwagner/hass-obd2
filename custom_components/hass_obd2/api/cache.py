"""A small persistent JSON cache on top of Home Assistant's ``Store``."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

STORAGE_VERSION = 1
SAVE_DELAY = 5


class JsonCache:
    """Key/value cache persisted in ``.storage``."""

    def __init__(self, hass: HomeAssistant, name: str) -> None:
        """Initialize the cache."""
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, name)
        self._data: dict[str, Any] = {}
        self._loaded = False

    async def async_load(self) -> None:
        """Load the cache from disk once."""
        if self._loaded:
            return
        self._data = await self._store.async_load() or {}
        self._loaded = True

    def get(self, key: str) -> Any | None:
        """Return a cached value."""
        return self._data.get(key)

    def set(self, key: str, value: Any) -> None:
        """Store a value and schedule a save."""
        self._data[key] = value
        self._store.async_delay_save(lambda: self._data, SAVE_DELAY)

    async def async_flush(self) -> None:
        """Write pending changes immediately."""
        await self._store.async_save(self._data)

    def clear(self) -> None:
        """Drop every entry."""
        self._data = {}
        self._store.async_delay_save(lambda: self._data, SAVE_DELAY)
