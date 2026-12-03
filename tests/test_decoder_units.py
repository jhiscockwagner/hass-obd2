"""Decoder edge cases and the device link."""

from __future__ import annotations

from aioesphomeapi import APIConnectionError
from homeassistant.core import HomeAssistant
import pytest

from custom_components.hass_obd2.api.esphome_link import (
    LinkCallbacks,
    Obd2Link,
    async_test_connection,
)
from custom_components.hass_obd2.obdb.decoder import (
    decode_command,
    decode_signal,
    extract_raw,
    response_data,
)
from custom_components.hass_obd2.obdb.models import SignalFormat
from custom_components.hass_obd2.obdb.parser import parse_signalset

from .fakes import MAC, FakeDevice


def signal(**fmt):
    fmt.setdefault("len", 8)
    fmt.setdefault("max", 100000)
    fmt.setdefault("unit", "scalar")
    parsed = parse_signalset(
        {
            "commands": [
                {
                    "hdr": "7E0",
                    "cmd": {"22": "ABCD"},
                    "freq": 1,
                    "signals": [{"id": "S", "name": "S", "fmt": fmt}],
                }
            ]
        }
    )
    return parsed.commands[0].signals[0]


@pytest.mark.parametrize(
    ("fmt", "data", "expected"),
    [
        ({"len": 8}, b"\x7f", 127),
        ({"len": 8, "sign": True}, b"\xff", -1),
        ({"len": 16, "sign": True}, b"\x80\x00", -32768),
        ({"len": 16}, b"\x12\x34", 0x1234),
        ({"len": 16, "blsb": True}, b"\x12\x34", 0x3412),
        ({"len": 24, "blsb": True, "bix": 8}, b"\x00\x01\x02\x03", 0x030201),
        ({"len": 4, "bix": 4}, b"\xa5", 0x5),
        ({"len": 4, "bix": 0}, b"\xa5", 0xA),
        ({"len": 1, "bix": 7}, b"\x01", 1),
        ({"len": 12, "bix": 4}, b"\xab\xcd", 0xBCD),
        ({"len": 3, "bix": 5, "sign": True}, b"\x07", -1),
        ({"len": 16, "bix": 8}, b"\x00\x01", None),
    ],
)
def test_bit_extraction(fmt: dict, data: bytes, expected: int | None) -> None:
    fmt = {"len": 8, **fmt}
    parsed = signal(**fmt)
    assert extract_raw(data, parsed.fmt) == expected


def test_scaling_offsets_and_float_noise() -> None:
    assert decode_signal(signal(len=8, mul=0.1), b"\x03") == 0.3
    assert decode_signal(signal(len=8, div=10, add=-5), b"\x64") == 5
    assert decode_signal(signal(len=8, mul=2, div=4), b"\x05") == 2.5
    assert decode_signal(signal(len=8, add=-40, min=-40, max=215), b"\x00") == -40


def test_null_ranges_and_clamping() -> None:
    assert decode_signal(signal(len=8, nullmax=255), b"\xff") is None
    assert decode_signal(signal(len=8, nullmin=0), b"\x00") is None
    assert decode_signal(signal(len=8, nullmin=0), b"\x01") == 1
    assert decode_signal(signal(len=8, max=50), b"\x64") == 50
    assert decode_signal(signal(len=8, min=10), b"\x01") == 10


def test_short_data_is_none() -> None:
    assert decode_signal(signal(len=16), b"\x01") is None


def test_text_units() -> None:
    assert decode_signal(signal(len=24, unit="ascii", bix=8), b"\x00ABC") == "ABC"
    assert decode_signal(signal(len=24, unit="ascii", bix=8), b"\x00AB\x00") == "AB"
    assert decode_signal(signal(len=16, unit="hex"), b"\x0a\xff") == "0AFF"
    assert decode_signal(signal(len=12, unit="hex"), b"\x0a\xff") == "0AF"
    assert decode_signal(signal(len=16, unit="hex"), b"\x0a") is None
    assert decode_signal(signal(len=8, unit="ascii", bix=64), b"A") is None


def test_response_header_checks() -> None:
    command = signal().command_key
    parsed = parse_signalset(
        {
            "commands": [
                {
                    "hdr": "7E0",
                    "cmd": {"22": "ABCD"},
                    "freq": 1,
                    "signals": [{"id": "S", "name": "S", "fmt": {"len": 8}}],
                }
            ]
        }
    )
    cmd = parsed.commands[0]
    assert command
    assert response_data(cmd, bytes.fromhex("62ABCD05")) == b"\x05"
    assert response_data(cmd, bytes.fromhex("62ABCE05")) is None
    assert response_data(cmd, bytes.fromhex("7F2231")) is None
    assert decode_command(cmd, bytes.fromhex("7F2231")) is None
    assert decode_command(cmd, bytes.fromhex("62ABCD05")) == {"S": 5}


def test_signal_format_defaults() -> None:
    fmt = SignalFormat(length=8)
    assert (fmt.bix, fmt.mul, fmt.div, fmt.add, fmt.sign, fmt.blsb) == (
        0,
        1,
        1,
        0,
        False,
        False,
    )


async def test_connection_test(hass: HomeAssistant, fake_device: FakeDevice) -> None:
    info = await async_test_connection(hass, host="h", port=6053, noise_psk=None)
    assert info.mac_address == MAC
    fake_device.raise_on_connect = APIConnectionError("down")
    with pytest.raises(APIConnectionError):
        await async_test_connection(hass, host="h", port=6053, noise_psk=None)


async def test_link_without_clear_action_reports_it(
    hass: HomeAssistant, fake_device: FakeDevice
) -> None:
    fake_device.has_clear_service = False
    link = Obd2Link(
        hass,
        host="h",
        port=6053,
        noise_psk=None,
        device_name="obd2-board",
        expected_mac=None,
        callbacks=LinkCallbacks(),
    )
    await link.async_start()
    assert link.connected
    assert not link.can_clear_vin
    assert await link.async_clear_vin() is False
    await link.async_stop()
    assert not link.connected


async def test_link_ignores_unknown_and_malformed_states(
    hass: HomeAssistant, fake_device: FakeDevice
) -> None:
    samples: list[tuple] = []
    link = Obd2Link(
        hass,
        host="h",
        port=6053,
        noise_psk=None,
        device_name="obd2-board",
        expected_mac=None,
        callbacks=LinkCallbacks(sample=lambda *a: samples.append(a)),
    )
    fake_device.expose_commands(["7E0/7E8////010C"])
    await link.async_start()
    fake_device.push_text("OBD2 status", "not json")
    fake_device.push_text("OBD2 raw dc0bca9d", "garbage")
    fake_device.push_text("OBD2 raw dc0bca9d", "5:410C")
    assert samples == [("dc0bca9d", 5, bytes.fromhex("410C"))]
    await link.async_stop()
