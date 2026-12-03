"""What the user can pick from: signals and synthetics, grouped and searchable."""

from __future__ import annotations

from dataclasses import dataclass

from .catalog import VehicleCatalog, signal_label
from .units import unit_info


@dataclass(frozen=True, slots=True)
class Item:
    """One selectable signal."""

    id: str
    label: str
    category: str
    hidden: bool
    suggested: bool
    haystack: str
    description: str | None = None


def build_items(catalog: VehicleCatalog) -> list[Item]:
    """Build the selectable items: signals, plus synthetics whose inputs exist."""
    items: list[Item] = []
    for signal in catalog.signals.values():
        command = catalog.command_of(signal.id)
        unit = unit_info(signal.fmt.unit).unit
        if signal.fmt.enum is not None:
            unit = "enum"
        items.append(
            Item(
                id=signal.id,
                label=signal_label(signal, command, unit),
                category=signal.category,
                hidden=signal.hidden,
                suggested=bool(signal.suggested_metric) and not signal.hidden,
                haystack=" ".join(
                    [
                        signal.id,
                        signal.name,
                        signal.path or "",
                        signal.description or "",
                    ]
                ).lower(),
                description=signal.description,
            )
        )
    for synthetic in catalog.synthetics:
        if not all(dep in catalog.signals for dep in synthetic.dependencies):
            continue
        unit = unit_info(synthetic.unit).unit
        items.append(
            Item(
                id=synthetic.id,
                label=f"{synthetic.name} [{unit or synthetic.unit}] (calculated)",
                category=synthetic.path.split(".", 1)[0],
                hidden=False,
                suggested=bool(synthetic.suggested_metric),
                haystack=f"{synthetic.id} {synthetic.name} {synthetic.path}".lower(),
            )
        )
    return items


def categories(items: list[Item], *, include_hidden: bool) -> dict[str, list[Item]]:
    """Group visible items by category, sorted by category and label."""
    groups: dict[str, list[Item]] = {}
    for item in items:
        if item.hidden and not include_hidden:
            continue
        groups.setdefault(item.category, []).append(item)
    for group in groups.values():
        group.sort(key=lambda i: i.label.lower())
    return dict(sorted(groups.items()))


def search(items: list[Item], query: str, *, include_hidden: bool) -> list[Item]:
    """Return items whose text contains every word of the query."""
    words = query.lower().split()
    if not words:
        return []
    hits = [
        i
        for i in items
        if (include_hidden or not i.hidden) and all(w in i.haystack for w in words)
    ]
    return sorted(hits, key=lambda i: i.label.lower())


def suggested_ids(items: list[Item]) -> set[str]:
    """Return the IDs OBDb flags with a suggested metric."""
    return {i.id for i in items if i.suggested}
