"""Typed models for OBDb signal sets (schema: OBDb/.schemas signals.json)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class YearFilter:
    """A ``filter`` / ``dbgfilter`` object: ``from``, ``to`` and ``years``."""

    from_year: int | None = None
    to_year: int | None = None
    years: tuple[int, ...] = ()
    raw: Mapping[str, Any] = field(default_factory=dict, compare=False, hash=False)

    @property
    def inverted(self) -> bool:
        """Return True for the ``from > to`` form, which excludes the gap between."""
        return (
            self.from_year is not None
            and self.to_year is not None
            and self.from_year > self.to_year
        )

    def matches(self, year: int) -> bool:
        """Return True if a vehicle of the given model year is included."""
        if year in self.years:
            return True
        low, high = self.from_year, self.to_year
        if low is None and high is None:
            return bool(not self.years)
        if low is not None and high is not None and low > high:
            return year >= low or year <= high
        if low is not None and year < low:
            return False
        return not (high is not None and year > high)


@dataclass(frozen=True, slots=True)
class EnumEntry:
    """One entry of a signal ``map``."""

    raw: int
    value: str
    description: str | None = None


@dataclass(frozen=True, slots=True)
class SignalFormat:
    """The ``fmt`` object of a signal, with defaults applied."""

    length: int
    bix: int = 0
    blsb: bool = False
    sign: bool = False
    min: float | None = None
    max: float | None = None
    add: float = 0
    mul: float = 1
    div: float = 1
    unit: str | None = None
    nullmin: float | None = None
    nullmax: float | None = None
    omin: float | None = None
    omax: float | None = None
    oval: float | None = None
    enum: Mapping[int, EnumEntry] | None = None
    raw: Mapping[str, Any] = field(default_factory=dict, compare=False, hash=False)


@dataclass(frozen=True, slots=True)
class Signal:
    """A signal definition, bound to the command it is decoded from."""

    id: str
    name: str
    fmt: SignalFormat
    path: str | None = None
    description: str | None = None
    hidden: bool = False
    suggested_metric: str | None = None
    command_key: str = ""
    raw: Mapping[str, Any] = field(default_factory=dict, compare=False, hash=False)

    @property
    def category(self) -> str:
        """Return the top level of the signal path (``Engine`` for ``Engine.Generic``)."""
        return self.path.split(".", 1)[0] if self.path else "Other"


@dataclass(frozen=True, slots=True)
class Command:
    """A request definition (one row of ``commands``)."""

    hdr: str
    service: str
    pid: str
    signals: tuple[Signal, ...]
    rax: str | None = None
    eax: str | None = None
    pri: str | None = None
    tst: str | None = None
    tmo: str | None = None
    fcm1: bool = False
    dbg: bool = False
    din: str | None = None
    dout: str | None = None
    freq: float = 1.0
    proto: str | None = None
    baud: int | None = None
    init: Mapping[str, Any] | None = None
    filter: YearFilter | None = None
    dbgfilter: YearFilter | None = None
    ecu_type: str | None = None
    raw: Mapping[str, Any] = field(default_factory=dict, compare=False, hash=False)

    @property
    def key(self) -> str:
        """Return the grouping key ``(hdr, rax, eax, pri, tst, cmd)`` as a string."""
        return command_key(
            self.hdr, self.rax, self.eax, self.pri, self.tst, self.service, self.pid
        )

    @property
    def request_hex(self) -> str:
        """Return the UDS request payload (service and PID) as hex."""
        return f"{self.service}{self.pid}"

    @property
    def is_29bit(self) -> bool:
        """Return True if the command uses 29-bit CAN identifiers."""
        return (
            len(self.hdr) > 3
            or self.proto == "15765-4-29bit"
            or self.pri is not None
            or self.tst is not None
        )


def command_key(
    hdr: str,
    rax: str | None,
    eax: str | None,
    pri: str | None,
    tst: str | None,
    service: str,
    pid: str,
) -> str:
    """Build the stable grouping key of a command."""
    parts = [
        hdr.upper(),
        (rax or "").upper(),
        (eax or "").upper(),
        (pri or "").upper(),
        (tst or "").upper(),
        f"{service}{pid}".upper(),
    ]
    return "/".join(parts)


@dataclass(frozen=True, slots=True)
class EcuEntry:
    """An ``ecu`` entry naming the module behind an address."""

    hdr: str
    type: str
    eax: str | None = None
    rax: str | None = None
    filter: YearFilter | None = None


@dataclass(frozen=True, slots=True)
class SignalGroup:
    """A ``signalGroups`` entry."""

    id: str
    matching_regex: str
    path: str | None = None
    name: str | None = None
    suggested_metric_group: str | None = None


@dataclass(frozen=True, slots=True)
class Synthetic:
    """A synthetic signal computed from other signals."""

    id: str
    name: str
    path: str
    unit: str
    max: float
    formula: Mapping[str, Any]
    min: float | None = None
    suggested_metric: str | None = None

    @property
    def op(self) -> str:
        """Return the formula operation."""
        return str(self.formula["op"])

    @property
    def dependencies(self) -> tuple[str, ...]:
        """Return the signal IDs the formula reads."""
        f = self.formula
        if self.op == "ratio":
            return (f["a"], f["b"])
        if self.op == "select":
            return tuple(f["cases"]) + tuple(f["cases"].values())
        if self.op == "unit":
            return (f["value"], f["key"])
        return ()


@dataclass(frozen=True, slots=True)
class ParseIssue:
    """A problem found while parsing; the offending item was skipped."""

    where: str
    message: str


@dataclass(slots=True)
class SignalSet:
    """A parsed signal set (one or several merged files)."""

    commands: list[Command] = field(default_factory=list)
    ecu: list[EcuEntry] = field(default_factory=list)
    signal_groups: list[SignalGroup] = field(default_factory=list)
    synthetics: list[Synthetic] = field(default_factory=list)
    diagnostic_level: str | None = None
    notice: str | None = None
    issues: list[ParseIssue] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)

    def signals(self) -> list[Signal]:
        """Return every signal of every command."""
        return [s for c in self.commands for s in c.signals]

    def signal_index(self) -> dict[str, Signal]:
        """Return signals keyed by ID (first definition wins)."""
        index: dict[str, Signal] = {}
        for signal in self.signals():
            index.setdefault(signal.id, signal)
        return index

    def command_index(self) -> dict[str, Command]:
        """Return commands keyed by their grouping key."""
        return {c.key: c for c in self.commands}
