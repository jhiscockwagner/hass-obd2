"""Firmware generation, safety, delivery and (optional) toolchain checks."""

from __future__ import annotations

import dataclasses
import io
import os
from pathlib import Path
import shutil
import subprocess
import zipfile

from homeassistant.core import HomeAssistant
import pytest
from syrupy.assertion import SnapshotAssertion

from custom_components.hass_obd2.firmware.delivery import (
    BUNDLE_NAME,
    COMPONENTS_SOURCE,
    build_bundle_files,
    build_zip,
    export_bundle,
    write_bundle,
)
from custom_components.hass_obd2.firmware.generator import (
    FirmwareOptions,
    UnsafeCommandError,
    addressing_for,
    command_hash,
    generate_yaml,
    interval_ms,
    sensor_name,
    slugify,
    timeout_ms,
    verify_hash,
)
from custom_components.hass_obd2.obdb.catalog import build_catalog
from custom_components.hass_obd2.obdb.parser import parse_signalset

from .helpers import load_fixture

OPTIONS = FirmwareOptions(
    device_name="obd2-board",
    api_key="dGVzdGtleXRlc3RrZXl0ZXN0a2V5dGVzdGtleXRlc3Q=",
)
SELECTION = {"RPM", "ECT", "VSS", "ELANTRA_TRUNK", "ELANTRA_DOOR_FL"}


def command(**overrides):
    base = {
        "hdr": "7E0",
        "rax": "7E8",
        "cmd": {"22": "1234"},
        "freq": 1,
        "signals": [
            {"id": "A", "name": "A", "fmt": {"len": 8, "max": 1, "unit": "scalar"}}
        ],
    }
    return parse_signalset({"commands": [{**base, **overrides}]}).commands[0]


def test_golden_yaml(elantra_catalog, snapshot: SnapshotAssertion) -> None:
    commands = elantra_catalog.commands_for(SELECTION)
    text = generate_yaml(
        commands, OPTIONS, vehicle="2022 Hyundai Elantra (OBDb Hyundai-Elantra)"
    )
    assert text == snapshot


def test_probe_golden_yaml(snapshot: SnapshotAssertion) -> None:
    text = generate_yaml(
        [],
        dataclasses.replace(OPTIONS, vin_token=12345),
        vehicle="VIN probe",
        probe=True,
    )
    assert text == snapshot


def test_generation_is_deterministic_and_idempotent(elantra_catalog) -> None:
    first = generate_yaml(elantra_catalog.commands_for(SELECTION), OPTIONS, vehicle="x")
    second = generate_yaml(
        elantra_catalog.commands_for(SELECTION), OPTIONS, vehicle="x"
    )
    assert first == second
    assert verify_hash(first)
    assert not verify_hash(first.replace("500KBPS", "250KBPS"))
    assert not verify_hash("no header")


def test_yaml_contains_no_vin_and_no_secrets_file_edits(elantra_catalog) -> None:
    text = generate_yaml(elantra_catalog.commands_for(SELECTION), OPTIONS, vehicle="x")
    assert "!secret wifi_ssid" in text
    assert "reboot_timeout: 0s" in text
    assert "vin:" not in text
    assert "obd2_clear_vin" not in text
    for pin in ("GPIO23", "GPIO24", "GPIO1", "GPIO27"):
        assert pin in text


def test_only_selected_commands_are_requested(elantra_catalog) -> None:
    text = generate_yaml(elantra_catalog.commands_for({"RPM"}), OPTIONS, vehicle="x")
    assert text.count("tx_id:") == 1
    assert "service: 0x01" in text
    assert text.count("- name: OBD2 raw") == 1


def test_poll_interval_is_never_faster_than_obdb(elantra_catalog) -> None:
    for c in elantra_catalog.commands_for(SELECTION):
        assert interval_ms(c) >= round(c.freq * 1000)
    assert interval_ms(command(freq=0.001)) == 100


def test_probe_firmware_has_vin_read_and_no_commands() -> None:
    text = generate_yaml(
        [], dataclasses.replace(OPTIONS, vin_token=777), vehicle="probe", probe=True
    )
    assert "vin_token: 777" in text
    assert "action: obd2_clear_vin" in text
    assert "commands: []" in text
    with pytest.raises(ValueError, match="vin_token"):
        generate_yaml([], OPTIONS, vehicle="probe", probe=True)


@pytest.mark.parametrize(
    "overrides",
    [
        {"din": "03"},
        {"dout": "01"},
        {"proto": "14230"},
        {"baud": 10400, "proto": "9141-2"},
        {"cmd": {"2E": "1234"}},
    ],
)
def test_generator_refuses_unsafe_commands(overrides: dict) -> None:
    parsed = parse_signalset(
        {
            "commands": [
                {
                    "hdr": "7E0",
                    "rax": "7E8",
                    "cmd": {"22": "1234"},
                    "freq": 1,
                    "signals": [{"id": "A", "name": "A", "fmt": {"len": 8}}],
                    **overrides,
                }
            ]
        }
    )
    if not parsed.commands:
        return
    with pytest.raises(UnsafeCommandError):
        generate_yaml(parsed.commands, OPTIONS, vehicle="x")


def test_vin_did_is_refused() -> None:
    with pytest.raises(UnsafeCommandError):
        generate_yaml([command(cmd={"22": "F190"})], OPTIONS, vehicle="x")


@pytest.mark.parametrize(
    ("overrides", "tx", "rx", "extended", "address"),
    [
        ({}, 0x7E0, 0x7E8, False, None),
        ({"rax": None, "hdr": "7E2"}, 0x7E2, 0x7EA, False, None),
        ({"hdr": "6F1", "rax": "607", "eax": "07"}, 0x6F1, 0x607, False, 0x07),
        (
            {"hdr": "FC00", "rax": "FE0076", "pri": "17", "tst": "76"},
            0x17FC0076,
            0x17FE0076,
            True,
            None,
        ),
        (
            {"hdr": "DA10", "rax": "18DAF110", "pri": "18"},
            0x18DA10F1,
            0x18DAF110,
            True,
            None,
        ),
    ],
)
def test_addressing(overrides, tx, rx, extended, address) -> None:
    if overrides.get("rax", 1) is None:
        overrides = {k: v for k, v in overrides.items() if k != "rax"}
        parsed = parse_signalset(
            {
                "commands": [
                    {
                        "hdr": overrides["hdr"],
                        "cmd": {"22": "1234"},
                        "freq": 1,
                        "signals": [{"id": "A", "name": "A", "fmt": {"len": 8}}],
                    }
                ]
            }
        )
        addr = addressing_for(parsed.commands[0])
    else:
        addr = addressing_for(command(**overrides))
    assert (addr.tx_id, addr.rx_id, addr.extended_ids, addr.address_byte) == (
        tx,
        rx,
        extended,
        address,
    )


def test_real_29bit_vw_command_addressing() -> None:
    parsed = parse_signalset(load_fixture("Volkswagen-ID.4.default.json"))
    catalog = build_catalog("Volkswagen-ID.4", 2022, [("default.json", parsed)])
    extended = [c for c in catalog.commands if c.pri]
    assert extended
    addr = addressing_for(extended[0])
    assert addr.extended_ids
    assert addr.tx_id >> 24 == 0x17
    assert addr.tx_id & 0xFF == 0x76


def test_timeout_from_tmo_is_in_4ms_units() -> None:
    assert timeout_ms(command()) == 300
    assert timeout_ms(command(tmo="32")) == 200
    assert timeout_ms(command(tmo="01")) == 50
    assert timeout_ms(command(tmo="FF")) == 1020


def test_names_and_slugs() -> None:
    assert (
        sensor_name("7E0/7E8////010C") == f"OBD2 raw {command_hash('7E0/7E8////010C')}"
    )
    assert len(command_hash("x")) == 8
    assert slugify("My Car!! 2022") == "my-car-2022"
    assert slugify("!!!") == "obd2"


def test_bundle_contains_both_components_and_is_deterministic() -> None:
    files = build_bundle_files({"obd2-board.yaml": "esphome: {}\n"})
    assert "obd2-board.yaml" in files
    for name in (
        "obd2_components/obd2_isotp/__init__.py",
        "obd2_components/obd2_isotp/isotp_core.h",
        "obd2_components/obd2_isotp/obd2_isotp.cpp",
        "obd2_components/obd2_twai_can/canbus.py",
        "obd2_components/obd2_twai_can/obd2_twai_can.cpp",
    ):
        assert name in files
    assert build_zip(files) == build_zip(dict(reversed(files.items())))
    archive = zipfile.ZipFile(io.BytesIO(build_zip(files)))
    assert archive.testzip() is None
    assert not any("__pycache__" in n for n in archive.namelist())


def test_write_bundle_touches_only_its_own_directory(tmp_path: Path) -> None:
    secrets = tmp_path / "secrets.yaml"
    other = tmp_path / "other-project.yaml"
    secrets.write_text("wifi_ssid: keep\n")
    other.write_text("esphome: {name: other}\n")
    target = tmp_path / "hass_obd2" / "obd2-board"
    write_bundle(target, {"obd2-board.yaml": "a: 1\n"})
    write_bundle(target, {"obd2-board.yaml": "a: 2\n"})
    assert secrets.read_text() == "wifi_ssid: keep\n"
    assert other.read_text() == "esphome: {name: other}\n"
    assert (target / "obd2-board.yaml").read_text() == "a: 2\n"
    assert (target / BUNDLE_NAME).is_file()
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "hass_obd2",
        "other-project.yaml",
        "secrets.yaml",
    ]


async def test_download_view_serves_admin_only(
    hass: HomeAssistant, hass_client, hass_read_only_access_token, tmp_path: Path
) -> None:
    from homeassistant.setup import async_setup_component

    assert await async_setup_component(hass, "hass_obd2", {})
    await hass.async_add_executor_job(
        write_bundle,
        tmp_path / "hass_obd2" / "obd2-board",
        {"obd2-board.yaml": "a: 1\n"},
    )
    client = await hass_client()
    response = await client.get("/api/hass_obd2/firmware/obd2-board/obd2-board.yaml")
    assert response.status == 200
    assert await response.text() == "a: 1\n"
    assert "attachment" in response.headers["Content-Disposition"]
    response = await client.get(f"/api/hass_obd2/firmware/obd2-board/{BUNDLE_NAME}")
    assert response.status == 200
    assert response.content_type == "application/zip"
    assert (
        await client.get("/api/hass_obd2/firmware/obd2-board/missing.yaml")
    ).status == 404
    assert (
        await client.get("/api/hass_obd2/firmware/obd2-board/.hidden")
    ).status == 400
    assert (await client.get("/api/hass_obd2/firmware/..%2Fetc/passwd")).status in {
        400,
        404,
    }
    read_only = await hass_client(hass_read_only_access_token)
    assert (
        await read_only.get("/api/hass_obd2/firmware/obd2-board/obd2-board.yaml")
    ).status == 401


@pytest.mark.hostfirmware
@pytest.mark.skipif(shutil.which("g++") is None, reason="g++ is not installed")
def test_isotp_core_on_host(tmp_path: Path) -> None:
    source = Path(__file__).parent / "firmware" / "isotp_core_test.cpp"
    binary = tmp_path / "isotp_test"
    subprocess.run(
        [
            "g++",
            "-std=c++17",
            "-Wall",
            "-Wextra",
            "-Werror",
            f"-I{COMPONENTS_SOURCE / 'obd2_isotp'}",
            str(source),
            "-o",
            str(binary),
        ],
        check=True,
        capture_output=True,
    )
    result = subprocess.run([str(binary)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout
    assert "all ISO-TP core checks passed" in result.stdout


def _esphome_binary() -> str | None:
    return os.environ.get("ESPHOME_BIN") or shutil.which("esphome")


@pytest.mark.esphome_config
@pytest.mark.skipif(
    _esphome_binary() is None, reason="set ESPHOME_BIN to run `esphome config`"
)
@pytest.mark.parametrize("probe", [False, True], ids=["normal", "probe"])
def test_generated_yaml_is_valid_esphome_config(
    elantra_catalog, tmp_path: Path, probe: bool
) -> None:
    options = dataclasses.replace(OPTIONS, vin_token=4242) if probe else OPTIONS
    commands = [] if probe else elantra_catalog.commands_for(SELECTION)
    text = generate_yaml(commands, options, vehicle="test", probe=probe)
    (tmp_path / "node.yaml").write_text(text)
    (tmp_path / "secrets.yaml").write_text(
        "wifi_ssid: ssid\nwifi_password: passwordpassword\n"
    )
    shutil.copytree(
        COMPONENTS_SOURCE,
        tmp_path / "obd2_components",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    result = subprocess.run(
        [_esphome_binary(), "config", "node.yaml"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert "Configuration is valid!" in result.stdout + result.stderr, (
        result.stdout + result.stderr
    )
    assert "WARNING" not in result.stdout + result.stderr.replace(
        "WARNING Skipping", ""
    )


def test_export_bundle_writes_yaml_and_components_side_by_side(tmp_path: Path) -> None:
    secrets = tmp_path / "secrets.yaml"
    secrets.write_text("wifi_ssid: keep\n")
    export_bundle(tmp_path, {"obd2-board.yaml": "a: 1\n"})
    export_bundle(tmp_path, {"obd2-board.yaml": "a: 2\n"})
    assert (tmp_path / "obd2-board.yaml").read_text() == "a: 2\n"
    assert (tmp_path / "obd2_components" / "obd2_isotp" / "isotp_core.h").is_file()
    assert not (tmp_path / BUNDLE_NAME).exists()
    assert secrets.read_text() == "wifi_ssid: keep\n"
