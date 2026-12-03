"""Shared test helpers: fixture loading and ISO-TP reassembly of OBDb test frames."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

FIXTURES = Path(__file__).parent / "fixtures" / "obdb"


def load_fixture(name: str) -> Any:
    """Load a JSON fixture from tests/fixtures/obdb."""
    return json.loads((FIXTURES / name).read_text())


def reassemble(response: str, *, id_len: int, extended: bool) -> bytes:
    """Rebuild the UDS message from OBDb test-case CAN frames (ISO 15765-2).

    Each line is ``<CAN id><data bytes>`` in hex. With ``extended`` addressing the
    first data byte is an address byte and is dropped.
    """
    payload = bytearray()
    expected = 0
    for line in response.split():
        data = bytes.fromhex(line[id_len:])
        if extended:
            data = data[1:]
        pci = data[0] >> 4
        if pci == 0:
            return bytes(data[1 : 1 + (data[0] & 0x0F)])
        if pci == 1:
            expected = ((data[0] & 0x0F) << 8) | data[1]
            payload += data[2:]
        elif pci == 2:
            payload += data[1:]
    return bytes(payload[:expected])
