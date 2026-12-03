"""Write the generated firmware files and serve them for download.

Files always go to ``<config>/hass_obd2/<slug>/``, which is what the download links serve.
That directory is only visible to Home Assistant: on Home Assistant OS ESPHome runs in a
separate add-on container and cannot read it. So the YAML and the components can also be
published into a user chosen *export folder* that ESPHome can see (for example a shared
folder). Only the generated YAML files and ``obd2_components`` are written there: not other
ESPHome projects, not ``secrets.yaml``.
"""

from __future__ import annotations

import io
from pathlib import Path
import re
from typing import Final
import zipfile

from aiohttp import web
from homeassistant.components.http import KEY_HASS_USER, HomeAssistantView
from homeassistant.components.http.auth import async_sign_path
from homeassistant.core import HomeAssistant

from ..const import FIRMWARE_DIR, FIRMWARE_LINK_TTL, FIRMWARE_URL_BASE
from .generator import COMPONENT_DIR

COMPONENTS_SOURCE: Final = Path(__file__).parent / "obd2_components"
SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")
BUNDLE_NAME = "obd2-firmware-bundle.zip"


def component_files() -> dict[str, bytes]:
    """Return the external component sources, keyed by their path in the bundle."""
    files: dict[str, bytes] = {}
    for path in sorted(COMPONENTS_SOURCE.rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
            relative = path.relative_to(COMPONENTS_SOURCE)
            files[f"{COMPONENT_DIR}/{relative.as_posix()}"] = path.read_bytes()
    return files


def build_bundle_files(yaml_files: dict[str, str]) -> dict[str, bytes]:
    """Return every file of the bundle: the YAML files and the components."""
    files = {name: text.encode() for name, text in sorted(yaml_files.items())}
    files.update(component_files())
    return files


def build_zip(files: dict[str, bytes]) -> bytes:
    """Zip the files deterministically."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in sorted(files.items()):
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.external_attr = 0o644 << 16
            archive.writestr(info, data)
    return buffer.getvalue()


def firmware_path(hass: HomeAssistant, slug: str) -> Path:
    """Return the directory the files of a vehicle are written to."""
    return Path(hass.config.path(FIRMWARE_DIR, slug))


def write_bundle(directory: Path, yaml_files: dict[str, str]) -> list[str]:
    """Write the bundle into ``directory`` (blocking). Returns the written file names."""
    files = build_bundle_files(yaml_files)
    written: list[str] = []
    for name, data in files.items():
        target = directory / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists() or target.read_bytes() != data:
            target.write_bytes(data)
        written.append(name)
    (directory / BUNDLE_NAME).write_bytes(build_zip(files))
    return written


def export_bundle(directory: Path, yaml_files: dict[str, str]) -> list[str]:
    """Publish the YAML files and components straight into ``directory`` (blocking).

    ESPHome expects the YAML and ``obd2_components`` side by side in its configuration
    folder, so there is no per-vehicle subfolder and no zip here.
    """
    directory.mkdir(parents=True, exist_ok=True)
    written: list[str] = []
    for name, data in build_bundle_files(yaml_files).items():
        target = directory / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists() or target.read_bytes() != data:
            target.write_bytes(data)
        written.append(name)
    return written


def _export_directory(hass: HomeAssistant, configured: str) -> Path:
    """Resolve the configured export folder; relative paths are inside the config dir."""
    return Path(hass.config.path(configured))


def _inside_config_dir(hass: HomeAssistant, directory: Path) -> bool:
    """Return whether ``directory`` is the configuration folder or inside it (blocking)."""
    try:
        directory.resolve().relative_to(Path(hass.config.config_dir).resolve())
    except ValueError:
        return False
    return True


def export_path_error(hass: HomeAssistant, configured: str) -> str | None:
    """Return an error key if ``configured`` cannot be used as an export folder (blocking)."""
    directory = _export_directory(hass, configured)
    if not _inside_config_dir(hass, directory) and not hass.config.is_allowed_path(
        str(directory)
    ):
        return "firmware_dir_not_allowed"
    try:
        directory.mkdir(parents=True, exist_ok=True)
        probe = directory / ".hass_obd2_write_test"
        probe.write_bytes(b"")
        probe.unlink()
    except OSError:
        return "firmware_dir_not_writable"
    return None


async def async_export_bundle(
    hass: HomeAssistant, configured: str, yaml_files: dict[str, str]
) -> tuple[Path | None, str | None]:
    """Publish into the export folder. Returns ``(directory, None)`` or ``(None, error)``."""
    error = await hass.async_add_executor_job(export_path_error, hass, configured)
    if error:
        return None, error
    directory = _export_directory(hass, configured)
    try:
        await hass.async_add_executor_job(export_bundle, directory, yaml_files)
    except OSError:
        return None, "firmware_dir_not_writable"
    return directory, None


async def async_write_bundle(
    hass: HomeAssistant, slug: str, yaml_files: dict[str, str]
) -> Path:
    """Write the firmware bundle for a vehicle without blocking the event loop."""
    directory = firmware_path(hass, slug)
    await hass.async_add_executor_job(write_bundle, directory, yaml_files)
    return directory


def signed_url(hass: HomeAssistant, slug: str, filename: str) -> str:
    """Return a time limited download URL for a generated file."""
    path = f"{FIRMWARE_URL_BASE}/{slug}/{filename}"
    try:
        return async_sign_path(hass, path, FIRMWARE_LINK_TTL)
    except KeyError:
        return path


class FirmwareDownloadView(HomeAssistantView):
    """Serve generated firmware files to administrators."""

    url = FIRMWARE_URL_BASE + "/{slug}/{filename}"
    name = "api:hass_obd2:firmware"
    requires_auth = True

    async def get(self, request: web.Request, slug: str, filename: str) -> web.Response:
        """Return one generated file."""
        user = request.get(KEY_HASS_USER)
        if user is None or not user.is_admin:
            raise web.HTTPUnauthorized
        if not SAFE_NAME.match(slug) or not SAFE_NAME.match(filename):
            raise web.HTTPBadRequest
        hass: HomeAssistant = request.app["hass"]
        path = firmware_path(hass, slug) / filename
        if not await hass.async_add_executor_job(path.is_file):
            raise web.HTTPNotFound
        data = await hass.async_add_executor_job(path.read_bytes)
        content_type = "application/zip" if filename.endswith(".zip") else "text/yaml"
        return web.Response(
            body=data,
            content_type=content_type,
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
