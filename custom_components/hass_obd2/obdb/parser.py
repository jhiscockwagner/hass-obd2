"""Strict, per-command parser for OBDb ``signalsets/v3`` files."""

from __future__ import annotations

import json
import re
from typing import Any

from .models import (
    Command,
    EcuEntry,
    EnumEntry,
    ParseIssue,
    Signal,
    SignalFormat,
    SignalGroup,
    SignalSet,
    Synthetic,
    YearFilter,
    command_key,
)

SERVICE_KEYS = ("01", "21", "22")
_HEX = re.compile(r"^[0-9A-Fa-f]+$")


class SignalSetError(ValueError):
    """The document is not usable as a signal set at all."""


class _Invalid(ValueError):
    """An item is malformed; the item is skipped."""


def parse_signalset(source: str | bytes | dict[str, Any]) -> SignalSet:
    """Parse a signal set document.

    A malformed command, signal or synthetic is recorded in ``SignalSet.issues`` and
    skipped; only a document that is not an object, or whose ``commands`` is not a
    list, raises ``SignalSetError``.
    """
    if isinstance(source, (str, bytes)):
        try:
            data = json.loads(source)
        except ValueError as err:
            raise SignalSetError("not valid JSON") from err
    else:
        data = source
    if not isinstance(data, dict):
        raise SignalSetError("top level is not an object")
    commands = data.get("commands", [])
    if not isinstance(commands, list):
        raise SignalSetError("'commands' is not a list")

    result = SignalSet(
        diagnostic_level=_opt_str(data.get("diagnosticLevel")),
        notice=_opt_str(data.get("notice")),
        extra={
            k: v
            for k, v in data.items()
            if k
            not in {
                "notice",
                "ecu",
                "diagnosticLevel",
                "commands",
                "signalGroups",
                "synthetics",
            }
        },
    )

    for index, entry in enumerate(data.get("ecu") or []):
        try:
            result.ecu.append(_parse_ecu(entry))
        except _Invalid as err:
            result.issues.append(ParseIssue(f"ecu[{index}]", str(err)))

    for index, raw in enumerate(commands):
        try:
            command = _parse_command(raw, result.ecu, result.issues, index)
        except _Invalid as err:
            result.issues.append(ParseIssue(f"commands[{index}]", str(err)))
            continue
        result.commands.append(command)

    for index, raw in enumerate(data.get("signalGroups") or []):
        try:
            result.signal_groups.append(_parse_group(raw))
        except _Invalid as err:
            result.issues.append(ParseIssue(f"signalGroups[{index}]", str(err)))

    for index, raw in enumerate(data.get("synthetics") or []):
        try:
            result.synthetics.append(_parse_synthetic(raw))
        except _Invalid as err:
            result.issues.append(ParseIssue(f"synthetics[{index}]", str(err)))
    return result


def _opt_str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _hex(value: Any, name: str, *, required: bool = False) -> str | None:
    if value is None:
        if required:
            raise _Invalid(f"missing '{name}'")
        return None
    if not isinstance(value, str) or not _HEX.match(value):
        raise _Invalid(f"'{name}' is not a hex string")
    return value.upper()


def _number(value: Any, name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _Invalid(f"'{name}' is not a number")
    return value


def _parse_filter(value: Any) -> YearFilter | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise _Invalid("filter is not an object")
    years = value.get("years", [])
    if not isinstance(years, list) or not all(
        isinstance(y, int) and not isinstance(y, bool) for y in years
    ):
        raise _Invalid("filter 'years' is not a list of integers")
    bounds: dict[str, int | None] = {}
    for key in ("from", "to"):
        bound = value.get(key)
        if bound is not None and (
            isinstance(bound, bool) or not isinstance(bound, int)
        ):
            raise _Invalid(f"filter '{key}' is not an integer")
        bounds[key] = bound
    return YearFilter(bounds["from"], bounds["to"], tuple(years), dict(value))


def _parse_ecu(raw: Any) -> EcuEntry:
    if not isinstance(raw, dict):
        raise _Invalid("not an object")
    ecu_type = raw.get("type")
    if not isinstance(ecu_type, str):
        raise _Invalid("missing 'type'")
    return EcuEntry(
        hdr=_hex(raw.get("hdr"), "hdr", required=True) or "",
        type=ecu_type,
        eax=_hex(raw.get("eax"), "eax"),
        rax=_hex(raw.get("rax"), "rax"),
        filter=_parse_filter(raw.get("filter")),
    )


def _parse_enum(raw: Any) -> dict[int, EnumEntry]:
    if not isinstance(raw, dict):
        raise _Invalid("'map' is not an object")
    entries: dict[int, EnumEntry] = {}
    for key, value in raw.items():
        try:
            number = int(key, 0) if isinstance(key, str) else int(key)
        except ValueError as err:
            raise _Invalid(f"map key {key!r} is not an integer") from err
        if isinstance(value, str):
            entries[number] = EnumEntry(number, value)
        elif isinstance(value, dict) and isinstance(value.get("value"), str):
            description = value.get("description")
            entries[number] = EnumEntry(
                number,
                value["value"],
                description if isinstance(description, str) else None,
            )
        elif isinstance(value, dict) and isinstance(value.get("description"), str):
            entries[number] = EnumEntry(
                number, value["description"], value["description"]
            )
        else:
            raise _Invalid(f"map entry {key!r} has no value")
    return entries


def _parse_format(raw: Any) -> SignalFormat:
    if not isinstance(raw, dict):
        raise _Invalid("'fmt' is not an object")
    length = raw.get("len")
    if isinstance(length, bool) or not isinstance(length, int) or length < 1:
        raise _Invalid("'fmt.len' must be a positive integer")
    bix = raw.get("bix", 0)
    if isinstance(bix, bool) or not isinstance(bix, int) or bix < 0:
        raise _Invalid("'fmt.bix' must be a non-negative integer")
    div = _number(raw.get("div"), "div")
    if div == 0:
        raise _Invalid("'fmt.div' is zero")
    unit = raw.get("unit")
    if unit is not None and not isinstance(unit, str):
        raise _Invalid("'fmt.unit' is not a string")
    return SignalFormat(
        length=length,
        bix=bix,
        blsb=bool(raw.get("blsb", False)),
        sign=bool(raw.get("sign", False)),
        min=_number(raw.get("min"), "min"),
        max=_number(raw.get("max"), "max"),
        add=_number(raw.get("add"), "add") or 0,
        mul=_number(raw.get("mul"), "mul") or 1,
        div=1 if div is None else div,
        unit=unit,
        nullmin=_number(raw.get("nullmin"), "nullmin"),
        nullmax=_number(raw.get("nullmax"), "nullmax"),
        omin=_number(raw.get("omin"), "omin"),
        omax=_number(raw.get("omax"), "omax"),
        oval=_number(raw.get("oval"), "oval"),
        enum=_parse_enum(raw["map"]) if raw.get("map") is not None else None,
        raw=dict(raw),
    )


def _parse_signal(raw: Any, key: str) -> Signal:
    if not isinstance(raw, dict):
        raise _Invalid("signal is not an object")
    signal_id = raw.get("id")
    name = raw.get("name")
    if not isinstance(signal_id, str) or not signal_id:
        raise _Invalid("signal has no 'id'")
    if not isinstance(name, str):
        raise _Invalid(f"signal {signal_id} has no 'name'")
    try:
        fmt = _parse_format(raw.get("fmt"))
    except _Invalid as err:
        raise _Invalid(f"signal {signal_id}: {err}") from err
    metric = raw.get("suggestedMetric")
    return Signal(
        id=signal_id,
        name=name,
        fmt=fmt,
        path=_opt_str(raw.get("path")),
        description=_opt_str(raw.get("description")),
        hidden=bool(raw.get("hidden", False)),
        suggested_metric=metric if isinstance(metric, str) else None,
        command_key=key,
        raw=dict(raw),
    )


def _parse_command(
    raw: Any, ecus: list[EcuEntry], issues: list[ParseIssue], index: int
) -> Command:
    if not isinstance(raw, dict):
        raise _Invalid("not an object")
    hdr = _hex(raw.get("hdr"), "hdr", required=True) or ""
    cmd = raw.get("cmd")
    if not isinstance(cmd, dict) or len(cmd) != 1:
        raise _Invalid("'cmd' must name exactly one service")
    service, pid = next(iter(cmd.items()))
    if not isinstance(pid, str) or not _HEX.match(pid):
        raise _Invalid("'cmd' PID is not hex")
    freq = raw.get("freq", 1)
    if isinstance(freq, bool) or not isinstance(freq, (int, float)) or freq <= 0:
        raise _Invalid("'freq' must be a positive number")
    signals_raw = raw.get("signals")
    if not isinstance(signals_raw, list):
        raise _Invalid("'signals' is not a list")
    rax = _hex(raw.get("rax"), "rax")
    eax = _hex(raw.get("eax"), "eax")
    pri = _hex(raw.get("pri"), "pri")
    tst = _hex(raw.get("tst"), "tst")
    key = command_key(hdr, rax, eax, pri, tst, service, pid.upper())
    signals: list[Signal] = []
    for s_index, s_raw in enumerate(signals_raw):
        try:
            signals.append(_parse_signal(s_raw, key))
        except _Invalid as err:
            issues.append(ParseIssue(f"commands[{index}].signals[{s_index}]", str(err)))
    baud = raw.get("baud")
    init = raw.get("init")
    return Command(
        hdr=hdr,
        service=service,
        pid=pid.upper(),
        signals=tuple(signals),
        rax=rax,
        eax=eax,
        pri=pri,
        tst=tst,
        tmo=_hex(raw.get("tmo"), "tmo"),
        fcm1=bool(raw.get("fcm1", False)),
        dbg=bool(raw.get("dbg", False)),
        din=_hex(raw.get("din"), "din"),
        dout=_hex(raw.get("dout"), "dout"),
        freq=float(freq),
        proto=raw.get("proto") if isinstance(raw.get("proto"), str) else None,
        baud=baud if isinstance(baud, int) else None,
        init=dict(init) if isinstance(init, dict) else None,
        filter=_parse_filter(raw.get("filter")),
        dbgfilter=_parse_filter(raw.get("dbgfilter")),
        ecu_type=None,
        raw=raw,
    )


def _parse_group(raw: Any) -> SignalGroup:
    if not isinstance(raw, dict):
        raise _Invalid("not an object")
    group_id = raw.get("id")
    regex = raw.get("matchingRegex")
    if not isinstance(group_id, str) or not isinstance(regex, str):
        raise _Invalid("needs 'id' and 'matchingRegex'")
    try:
        re.compile(regex)
    except re.error as err:
        raise _Invalid(f"bad regex: {err}") from err
    return SignalGroup(
        id=group_id,
        matching_regex=regex,
        path=_opt_str(raw.get("path")),
        name=_opt_str(raw.get("name")),
        suggested_metric_group=_opt_str(raw.get("suggestedMetricGroup")),
    )


def _parse_synthetic(raw: Any) -> Synthetic:
    if not isinstance(raw, dict):
        raise _Invalid("not an object")
    for required in ("id", "name", "path", "unit", "formula"):
        if required not in raw:
            raise _Invalid(f"missing '{required}'")
    formula = raw["formula"]
    if not isinstance(formula, dict) or formula.get("op") not in (
        "ratio",
        "select",
        "unit",
    ):
        raise _Invalid("unsupported formula")
    needed = {
        "ratio": ("a", "b"),
        "select": ("match", "cases"),
        "unit": ("value", "key", "units"),
    }[formula["op"]]
    if any(k not in formula for k in needed):
        raise _Invalid(f"formula '{formula['op']}' is incomplete")
    return Synthetic(
        id=raw["id"],
        name=raw["name"],
        path=raw["path"],
        unit=raw["unit"],
        max=_number(raw.get("max"), "max") or 0,
        formula=dict(formula),
        min=_number(raw.get("min"), "min"),
        suggested_metric=_opt_str(raw.get("suggestedMetric")),
    )
