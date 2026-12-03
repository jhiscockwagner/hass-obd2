"""Model-year selection and merging of signal set layers."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import replace
import re

from .models import Command, EcuEntry, Signal, SignalSet

_YEAR_FILE = re.compile(r"^(\d{4})(?:-(\d{4}))?\.json$")


def year_file_range(name: str) -> tuple[int, int] | None:
    """Return the inclusive year range encoded in ``YYYY.json`` / ``YYYY-YYYY.json``."""
    match = _YEAR_FILE.match(name)
    if not match:
        return None
    start = int(match.group(1))
    end = int(match.group(2)) if match.group(2) else start
    return (start, end) if start <= end else (end, start)


def select_year_files(names: Iterable[str], year: int) -> list[str]:
    """Return the year files containing ``year``, narrowest range first."""
    matching = []
    for name in names:
        span = year_file_range(name)
        if span and span[0] <= year <= span[1]:
            matching.append((span[1] - span[0], name))
    return [name for _, name in sorted(matching)]


def command_applies(command: Command, year: int | None) -> bool:
    """Return True if the command's production ``filter`` admits the model year.

    ``dbgfilter`` is debug metadata and is never consulted.
    """
    if command.filter is None or year is None:
        return True
    return command.filter.matches(year)


def ecu_type_for(
    command: Command, ecus: Sequence[EcuEntry], year: int | None
) -> str | None:
    """Return the ECU type for a command: the matching entry setting the most keys."""
    best: tuple[int, str] | None = None
    for entry in ecus:
        if entry.hdr != command.hdr:
            continue
        if entry.eax is not None and entry.eax != command.eax:
            continue
        if entry.rax is not None and entry.rax != command.rax:
            continue
        if (
            entry.filter is not None
            and year is not None
            and not entry.filter.matches(year)
        ):
            continue
        specificity = (
            (entry.eax is not None)
            + (entry.rax is not None)
            + (entry.filter is not None)
        )
        if best is None or specificity > best[0]:
            best = (specificity, entry.type)
    return best[1] if best else None


def _merge_layer(commands: Sequence[Command]) -> Command:
    """Merge duplicate rows of the same command into one request."""
    first = commands[0]
    if len(commands) == 1:
        return first
    seen: dict[str, Signal] = {}
    for command in commands:
        for signal in command.signals:
            seen.setdefault(signal.id, signal)
    return replace(
        first,
        signals=tuple(seen.values()),
        freq=min(c.freq for c in commands),
        fcm1=any(c.fcm1 for c in commands),
    )


def build_vehicle_commands(
    layers: Sequence[SignalSet], year: int | None
) -> list[Command]:
    """Build the commands for a vehicle.

    ``layers`` run from highest to lowest precedence (year files narrowest first, then
    ``default``, then the standard SAE J1979 set). For a command key defined in
    several layers, the highest layer that has an applicable row wins; rows of the
    same key within that layer are merged into one request.
    """
    chosen: dict[str, list[Command]] = {}
    order: list[str] = []
    for layer in layers:
        by_key: dict[str, list[Command]] = {}
        for command in layer.commands:
            if not command_applies(command, year):
                continue
            by_key.setdefault(command.key, []).append(command)
        for key, rows in by_key.items():
            if key in chosen:
                continue
            chosen[key] = [
                replace(row, ecu_type=ecu_type_for(row, layer.ecu, year))
                for row in rows
            ]
            order.append(key)
    return [_merge_layer(chosen[key]) for key in order]
