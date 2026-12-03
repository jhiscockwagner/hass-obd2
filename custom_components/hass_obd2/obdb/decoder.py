"""Decode OBDb signals from raw response payloads.

This is the only decoder in the project: the firmware forwards raw payload bytes and
never interprets them.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeGuard

from .models import Command, Signal, SignalFormat, Synthetic

type Decoded = float | int | str | None

SERVICE_RESPONSE_OFFSET = 0x40


def response_data(command: Command, payload: bytes) -> bytes | None:
    """Strip the positive response header (service + 0x40 and the PID echo).

    ``payload`` is the reassembled UDS message (without ISO-TP framing). Returns the
    data bytes that ``bix`` indexes into, or None for a negative or mismatched reply.
    """
    expected = bytes(
        [int(command.service, 16) + SERVICE_RESPONSE_OFFSET]
    ) + bytes.fromhex(command.pid)
    if not payload.startswith(expected):
        return None
    return payload[len(expected) :]


def extract_raw(data: bytes, fmt: SignalFormat) -> int | None:
    """Extract the unsigned (or two's complement) raw integer of a signal.

    Bit 0 is the most significant bit of the first byte. ``blsb`` marks byte-aligned
    fields whose bytes are little endian (the corpus has no unaligned ``blsb`` field,
    and the flag is ignored for one).
    """
    start, length = fmt.bix, fmt.length
    end = start + length
    if end > len(data) * 8:
        return None
    if fmt.blsb and start % 8 == 0 and length % 8 == 0:
        raw = int.from_bytes(data[start // 8 : end // 8], "little")
    else:
        first_byte, last_byte = start // 8, (end - 1) // 8
        value = int.from_bytes(data[first_byte : last_byte + 1], "big")
        shift = (last_byte + 1) * 8 - end
        raw = (value >> shift) & ((1 << length) - 1)
    if fmt.sign and raw & (1 << (length - 1)):
        raw -= 1 << length
    return raw


def scale(raw: int, fmt: SignalFormat) -> float | int:
    """Apply multiplier, divisor and offset (``raw * mul / div + add``)."""
    value = round(raw * fmt.mul / fmt.div + fmt.add, 9)
    return int(value) if value == int(value) else value


def _clean(value: float) -> float:
    """Remove binary floating point noise (``0.30000000000000004``)."""
    return round(value, 9)


def clamp(value: float, fmt: SignalFormat) -> float:
    """Clamp to the declared ``min``/``max`` (OBDb's own test cases expect this)."""
    if fmt.min is not None and value < fmt.min:
        return fmt.min
    if fmt.max is not None and value > fmt.max:
        return fmt.max
    return value


def is_null(value: float, fmt: SignalFormat) -> bool:
    """Return True if the scaled value is in a null range."""
    if fmt.nullmin is not None and value <= fmt.nullmin:
        return True
    return fmt.nullmax is not None and value >= fmt.nullmax


def decode_signal(signal: Signal, data: bytes) -> Decoded:
    """Decode one signal from the response data bytes.

    Returns a number, an enum value string, an ASCII/hex string, or None when the
    data is too short, the value is in a null range, or an enum has no matching entry.
    """
    fmt = signal.fmt
    if fmt.unit == "ascii":
        return _decode_text(data, fmt, ascii_text=True)
    if fmt.unit == "hex":
        return _decode_text(data, fmt, ascii_text=False)
    raw = extract_raw(data, fmt)
    if raw is None:
        return None
    if fmt.enum is not None:
        entry = fmt.enum.get(raw)
        return entry.value if entry else None
    value = scale(raw, fmt)
    if is_null(value, fmt):
        return None
    return clamp(value, fmt)


def _decode_text(data: bytes, fmt: SignalFormat, *, ascii_text: bool) -> str | None:
    if ascii_text:
        start = fmt.bix // 8
        chunk = data[start : start + max(fmt.length // 8, 1)]
        if not chunk:
            return None
        return chunk.decode("ascii", errors="replace").rstrip("\x00 ")
    plain = SignalFormat(length=fmt.length, bix=fmt.bix, blsb=fmt.blsb)
    raw = extract_raw(data, plain)
    if raw is None:
        return None
    return f"{raw:0{(fmt.length + 3) // 4}X}"


def decode_command(command: Command, payload: bytes) -> dict[str, Decoded] | None:
    """Decode every signal of a command from a reassembled UDS response."""
    data = response_data(command, payload)
    if data is None:
        return None
    return {signal.id: decode_signal(signal, data) for signal in command.signals}


def compute_synthetic(
    synthetic: Synthetic,
    values: Mapping[str, Decoded],
    signals: Mapping[str, Signal],
) -> Decoded:
    """Compute a synthetic signal from already decoded values."""
    formula: Mapping[str, Any] = synthetic.formula
    match synthetic.op:
        case "ratio":
            a, b = values.get(formula["a"]), values.get(formula["b"])
            if not _is_number(a) or not _is_number(b) or b == 0:
                return None
            return _clean(float(a) / float(b))
        case "select":
            hits = [
                values.get(value_id)
                for key_id, value_id in formula["cases"].items()
                if values.get(key_id) == formula["match"]
            ]
            return hits[0] if len(hits) == 1 else None
        case "unit":
            return values.get(formula["value"])
    return None


def synthetic_unit(synthetic: Synthetic, values: Mapping[str, Decoded]) -> str:
    """Return the unit of a synthetic (``unit`` formulas relabel by an enum key)."""
    if synthetic.op == "unit":
        key_value = values.get(synthetic.formula["key"])
        if isinstance(key_value, str):
            return synthetic.formula["units"].get(key_value, synthetic.unit)
    return synthetic.unit


def _is_number(value: Decoded) -> TypeGuard[float | int]:
    return isinstance(value, (int, float)) and not isinstance(value, bool)
