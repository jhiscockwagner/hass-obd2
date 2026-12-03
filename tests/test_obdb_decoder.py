"""Decoder tests, replaying OBDb's own test cases."""

from __future__ import annotations

import pytest

from custom_components.hass_obd2.obdb.decoder import decode_command
from custom_components.hass_obd2.obdb.parser import parse_signalset

from .helpers import load_fixture, reassemble


def _cases(repo: str, extended: bool = False):
    signalset = parse_signalset(load_fixture(f"{repo}.default.json"))
    cases = load_fixture(f"{repo}.test_cases.json")
    index = {}
    for command in signalset.commands:
        rax = command.rax or ""
        index.setdefault(f"{command.hdr}.{rax}.{command.request_hex}", command)
        index.setdefault(f"{command.hdr}.{command.request_hex}", command)
    out = []
    for command_id, tests in sorted(cases.items()):
        command = index.get(command_id)
        if command is None:
            continue
        for number, case in enumerate(tests):
            out.append(pytest.param(command, case, id=f"{command_id}-{number}"))
    return out


@pytest.mark.parametrize(("command", "case"), _cases("Hyundai-Elantra"))
def test_replays_elantra_test_cases(command, case) -> None:
    payload = reassemble(case["response"], id_len=3, extended=False)
    decoded = decode_command(command, payload)
    assert decoded is not None
    for signal_id, expected in case["expected_values"].items():
        assert decoded[signal_id] == pytest.approx(expected, abs=0.051), signal_id


@pytest.mark.parametrize(("command", "case"), _cases("Ford-Mustang-Mach-E"))
def test_replays_mach_e_test_cases(command, case) -> None:
    payload = reassemble(case["response"], id_len=3, extended=False)
    decoded = decode_command(command, payload)
    assert decoded is not None
    for signal_id, expected in case["expected_values"].items():
        assert decoded[signal_id] == pytest.approx(expected, abs=0.051), signal_id
