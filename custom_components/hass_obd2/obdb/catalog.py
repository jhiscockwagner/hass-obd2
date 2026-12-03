"""The vehicle signal catalog: what can be offered for a repository and model year."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field, replace
import hashlib

from .filters import build_vehicle_commands
from .models import Command, ParseIssue, Signal, SignalGroup, SignalSet, Synthetic
from .safety import unsupported_reason


@dataclass(slots=True)
class VehicleCatalog:
    """Commands and signals applicable to one vehicle, after filtering."""

    repo: str
    year: int | None
    files: tuple[str, ...]
    version: str
    commands: list[Command]
    synthetics: list[Synthetic] = field(default_factory=list)
    groups: list[SignalGroup] = field(default_factory=list)
    issues: list[ParseIssue] = field(default_factory=list)
    skipped: Counter[str] = field(default_factory=Counter)
    notice: str | None = None
    _signals: dict[str, Signal] = field(default_factory=dict, repr=False)
    _command_of: dict[str, Command] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        """Index signals by ID (the first definition wins)."""
        for command in self.commands:
            for signal in command.signals:
                if signal.id not in self._signals:
                    self._signals[signal.id] = signal
                    self._command_of[signal.id] = command

    @property
    def signals(self) -> dict[str, Signal]:
        """Return all signals keyed by ID."""
        return self._signals

    def command_of(self, signal_id: str) -> Command | None:
        """Return the command a signal is decoded from."""
        return self._command_of.get(signal_id)

    def synthetic(self, synthetic_id: str) -> Synthetic | None:
        """Return a synthetic signal by ID."""
        return next((s for s in self.synthetics if s.id == synthetic_id), None)

    @property
    def signal_count(self) -> int:
        """Return the number of real (non synthetic) signals."""
        return len(self._signals)

    def categories(self, *, include_hidden: bool = False) -> dict[str, list[Signal]]:
        """Group offered signals by the top level of their path."""
        groups: dict[str, list[Signal]] = {}
        for signal in self._signals.values():
            if signal.hidden and not include_hidden:
                continue
            groups.setdefault(signal.category, []).append(signal)
        for signals in groups.values():
            signals.sort(key=lambda s: (s.path or "", s.name))
        return dict(sorted(groups.items()))

    def suggested(self) -> list[str]:
        """Return IDs of visible signals that OBDb flags with a suggested metric."""
        return [
            s.id for s in self._signals.values() if s.suggested_metric and not s.hidden
        ]

    def search(self, query: str, *, include_hidden: bool = False) -> list[Signal]:
        """Find signals whose name, ID, path or description contain every word."""
        words = query.lower().split()
        if not words:
            return []
        hits = []
        for signal in self._signals.values():
            if signal.hidden and not include_hidden:
                continue
            haystack = " ".join(
                [signal.id, signal.name, signal.path or "", signal.description or ""]
            ).lower()
            if all(word in haystack for word in words):
                hits.append(signal)
        return sorted(hits, key=lambda s: (s.path or "", s.name))

    def commands_for(self, signal_ids: set[str]) -> list[Command]:
        """Return the commands needed to read the signals, one per request.

        Each command lists only the selected signals (D12: one request serves every
        selected signal of a command), and the poll interval is the command's own
        OBDb ``freq``.
        """
        needed = _with_synthetic_dependencies(signal_ids, self.synthetics)
        result: list[Command] = []
        for command in self.commands:
            kept = tuple(
                signal
                for signal in command.signals
                if signal.id in needed
                and self._command_of[signal.id].key == command.key
            )
            if kept:
                result.append(replace(command, signals=kept))
        return result


def _with_synthetic_dependencies(
    signal_ids: set[str], synthetics: list[Synthetic]
) -> set[str]:
    needed = set(signal_ids)
    by_id = {s.id: s for s in synthetics}
    changed = True
    while changed:
        changed = False
        for synthetic_id in list(needed):
            synthetic = by_id.get(synthetic_id)
            if synthetic is None:
                continue
            for dep in synthetic.dependencies:
                if dep not in needed:
                    needed.add(dep)
                    changed = True
    return needed


def build_catalog(
    repo: str,
    year: int | None,
    layers: list[tuple[str, SignalSet]],
    *,
    versions: dict[str, str] | None = None,
) -> VehicleCatalog:
    """Build the catalog from parsed layers (highest precedence first).

    Commands that would write to the vehicle, need a diagnostic session or use an
    unsupported protocol are dropped here and counted in ``skipped``.
    """
    sets = [signalset for _, signalset in layers]
    skipped: Counter[str] = Counter()
    commands: list[Command] = []
    for command in build_vehicle_commands(sets, year):
        reason = unsupported_reason(command)
        if reason is not None:
            skipped[reason] += 1
            continue
        if command.signals:
            commands.append(command)
    names = tuple(name for name, _ in layers)
    digest = hashlib.sha256(
        "|".join(f"{n}={(versions or {}).get(n, '')}" for n in names).encode()
    ).hexdigest()[:12]
    primary = sets[0] if sets else SignalSet()
    return VehicleCatalog(
        repo=repo,
        year=year,
        files=names,
        version=digest,
        commands=commands,
        synthetics=[s for signalset in sets for s in signalset.synthetics],
        groups=[g for signalset in sets for g in signalset.signal_groups],
        issues=[i for signalset in sets for i in signalset.issues],
        skipped=skipped,
        notice=primary.notice,
    )


def signal_label(signal: Signal, command: Command | None, unit_text: str | None) -> str:
    """Build the multi-select label: name, unit, ECU, metric."""
    parts = [signal.name]
    if unit_text:
        parts.append(f"[{unit_text}]")
    details = []
    if command is not None:
        ecu = command.ecu_type or command.hdr
        details.append(ecu)
    if signal.suggested_metric:
        details.append(f"metric: {signal.suggested_metric}")
    if signal.hidden:
        details.append("hidden")
    label = " ".join(parts)
    return f"{label} ({', '.join(details)})" if details else label
