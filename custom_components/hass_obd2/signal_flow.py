"""Signal selection steps shared by the config, reconfigure and options flows."""

from __future__ import annotations

from typing import Any

from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers.selector import (
    BooleanSelector,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
)
import voluptuous as vol

from .obdb.catalog import VehicleCatalog
from .obdb.selection import Item, build_items, categories, search, suggested_ids

MAX_PICK_OPTIONS = 400
BACK = "go_back"


def back_field() -> dict[Any, Any]:
    """Schema entry for the "Go back" toggle every form offers.

    Home Assistant forms have no back button, so a toggle is the only way to leave
    a form without filling it in. Fields that would otherwise be required are
    declared optional and checked by the step, so the toggle can be submitted alone.
    """
    return {vol.Optional(BACK, default=False): BooleanSelector()}


def wants_back(user_input: dict[str, Any] | None) -> bool:
    """Return True when the user asked to go back instead of submitting."""
    return bool(user_input and user_input.get(BACK))


class SignalSelectionMixin:
    """Menu driven multi-select of signals.

    The host flow provides ``async_step_signals_finish`` and must call
    ``_init_selection`` before showing ``signals_menu``.
    """

    _catalog: VehicleCatalog
    _items: list[Item]
    _selected: set[str]
    _show_hidden: bool
    _pick_ids: list[str]
    _pick_title: str
    _selection_warning: str

    def _init_selection(
        self, catalog: VehicleCatalog, selected: set[str], show_hidden: bool
    ) -> None:
        self._catalog = catalog
        self._items = build_items(catalog)
        known = {i.id for i in self._items}
        self._selected = {s for s in selected if s in known}
        self._show_hidden = show_hidden
        self._pick_ids = []
        self._pick_title = ""
        self._selection_warning = ""

    async def _async_signals_back(self) -> FlowResult:
        """Leave the selection for the previous step of the host flow."""
        raise NotImplementedError

    def _visible(self) -> list[Item]:
        return [i for i in self._items if self._show_hidden or not i.hidden]

    async def async_step_signals_menu(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Show the selection menu."""
        empty, self._selection_warning = bool(self._selection_warning), ""
        return self.async_show_menu(  # type: ignore[attr-defined,no-any-return]
            step_id="signals_menu_empty" if empty else "signals_menu",
            menu_options=[
                "signals_category",
                "signals_search",
                "signals_suggested",
                "signals_all",
                "signals_clear",
                "signals_advanced",
                "signals_done",
                "signals_back",
            ],
            description_placeholders={
                "selected": str(len(self._selected)),
                "available": str(len(self._visible())),
                "repo": self._catalog.repo,
            },
        )

    async def async_step_signals_menu_empty(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Same menu, shown with a hint after an empty selection was submitted."""
        return await self.async_step_signals_menu(user_input)

    async def async_step_signals_back(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Go back from the selection menu."""
        return await self._async_signals_back()

    async def async_step_signals_category(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Choose a category to edit."""
        groups = categories(self._items, include_hidden=self._show_hidden)
        errors: dict[str, str] = {}
        if wants_back(user_input):
            return await self.async_step_signals_menu()
        if user_input is not None and user_input.get("category") not in groups:
            errors["base"] = "field_required"
        elif user_input is not None:
            chosen = user_input["category"]
            self._pick_ids = [i.id for i in groups.get(chosen, [])]
            self._pick_title = chosen
            return await self.async_step_signals_pick()
        options = [
            SelectOptionDict(
                value=name,
                label=f"{name} ({sum(i.id in self._selected for i in group)}/{len(group)})",
            )
            for name, group in groups.items()
        ]
        return self.async_show_form(  # type: ignore[attr-defined,no-any-return]
            step_id="signals_category",
            data_schema=vol.Schema(
                {
                    vol.Optional("category"): SelectSelector(
                        SelectSelectorConfig(
                            options=options, mode=SelectSelectorMode.DROPDOWN
                        )
                    ),
                    **back_field(),
                }
            ),
            errors=errors,
        )

    async def async_step_signals_search(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Search signals by name, ID, path or description."""
        errors: dict[str, str] = {}
        if wants_back(user_input):
            return await self.async_step_signals_menu()
        if user_input is not None and not (user_input.get("query") or "").strip():
            errors["base"] = "field_required"
        elif user_input is not None:
            hits = search(
                self._items, user_input["query"], include_hidden=self._show_hidden
            )
            if hits:
                self._pick_ids = [i.id for i in hits][:MAX_PICK_OPTIONS]
                self._pick_title = user_input["query"]
                return await self.async_step_signals_pick()
            errors["base"] = "no_results"
        return self.async_show_form(  # type: ignore[attr-defined,no-any-return]
            step_id="signals_search",
            data_schema=vol.Schema(
                {vol.Optional("query"): TextSelector(), **back_field()}
            ),
            errors=errors,
        )

    async def async_step_signals_pick(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Tick the signals of the current category or search result."""
        by_id = {i.id: i for i in self._items}
        pick_ids = [i for i in self._pick_ids if i in by_id]
        if wants_back(user_input):
            return await self.async_step_signals_menu()
        if user_input is not None:
            chosen = set(user_input.get("signals", []))
            self._selected = (self._selected - set(pick_ids)) | (chosen & set(pick_ids))
            return await self.async_step_signals_menu()
        options = [SelectOptionDict(value=i, label=by_id[i].label) for i in pick_ids]
        default = [i for i in pick_ids if i in self._selected]
        return self.async_show_form(  # type: ignore[attr-defined,no-any-return]
            step_id="signals_pick",
            data_schema=vol.Schema(
                {
                    vol.Optional("signals", default=default): SelectSelector(
                        SelectSelectorConfig(
                            options=options, multiple=True, mode=SelectSelectorMode.LIST
                        )
                    ),
                    **back_field(),
                }
            ),
            description_placeholders={
                "title": self._pick_title,
                "count": str(len(pick_ids)),
            },
        )

    async def async_step_signals_suggested(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Add the signals OBDb flags with a suggested metric."""
        self._selected |= suggested_ids(self._items)
        return await self.async_step_signals_menu()

    async def async_step_signals_all(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Select every visible signal."""
        self._selected |= {i.id for i in self._visible()}
        return await self.async_step_signals_menu()

    async def async_step_signals_clear(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Deselect everything."""
        self._selected = set()
        return await self.async_step_signals_menu()

    async def async_step_signals_advanced(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Toggle display of signals OBDb marks as hidden."""
        if wants_back(user_input):
            return await self.async_step_signals_menu()
        if user_input is not None:
            self._show_hidden = user_input["show_hidden"]
            return await self.async_step_signals_menu()
        return self.async_show_form(  # type: ignore[attr-defined,no-any-return]
            step_id="signals_advanced",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        "show_hidden", default=self._show_hidden
                    ): BooleanSelector(),
                    **back_field(),
                }
            ),
        )

    async def async_step_signals_done(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Finish the selection."""
        if not self._selected:
            self._selection_warning = "empty"
            return await self.async_step_signals_menu()
        return await self.async_step_signals_finish()  # type: ignore[attr-defined,no-any-return]
