"""Parser, filter and year-selection tests against real OBDb files."""

from __future__ import annotations

import pytest

from custom_components.hass_obd2.obdb.decoder import compute_synthetic, decode_signal
from custom_components.hass_obd2.obdb.filters import (
    build_vehicle_commands,
    command_applies,
    ecu_type_for,
    select_year_files,
    year_file_range,
)
from custom_components.hass_obd2.obdb.models import YearFilter
from custom_components.hass_obd2.obdb.parser import SignalSetError, parse_signalset
from custom_components.hass_obd2.obdb.safety import unsupported_reason

from .helpers import load_fixture


@pytest.fixture(name="elantra")
def elantra_fixture():
    return parse_signalset(load_fixture("Hyundai-Elantra.default.json"))


@pytest.fixture(name="saej1979")
def saej_fixture():
    return parse_signalset(load_fixture("SAEJ1979.default.json"))


def test_parses_real_files_without_issues(elantra, saej1979) -> None:
    assert len(elantra.commands) == 78
    assert not elantra.issues
    assert not saej1979.issues
    assert elantra.notice is not None
    assert "support@clutch.engineering" in elantra.notice


def test_parses_commands_and_ecus(elantra) -> None:
    command = next(c for c in elantra.commands if c.hdr == "7E0")
    assert command.service in {"21", "22"}
    assert command.key.startswith("7E0/")
    assert command.freq > 0
    assert elantra.ecu[0].hdr == "7A0"
    assert ecu_type_for(command, elantra.ecu, 2020) == "engine"


def test_multiple_signals_per_command(saej1979) -> None:
    command = next(c for c in saej1979.commands if c.key.endswith("/0101"))
    assert {"MIL", "DTC_CNT", "CCM_RDY"} <= {s.id for s in command.signals}
    assert all(s.command_key == command.key for s in command.signals)


def test_signal_format_defaults_and_scaling(saej1979) -> None:
    rpm = saej1979.signal_index()["RPM"]
    assert rpm.fmt.bix == 0
    assert rpm.fmt.div == 4
    assert rpm.fmt.nullmax == 16383.5
    assert rpm.suggested_metric == "engineSpeed"
    ect = saej1979.signal_index()["ECT"]
    assert ect.fmt.add == -40


def test_enum_maps_with_descriptions(elantra) -> None:
    signal = elantra.signal_index()["ELANTRA_TB_FL"]
    assert signal.fmt.enum[0].value == "3V+"
    assert signal.fmt.enum[0].description == ">3 V"
    assert decode_signal(signal, bytes([0, 0, 0, 0, 0, 0, 2])) == "2_4_2_7V"
    assert decode_signal(signal, bytes([0] * 6 + [9])) is None


def test_hidden_signals_are_kept(saej1979) -> None:
    hidden = [s for s in saej1979.signals() if s.hidden]
    assert hidden
    assert saej1979.signal_index()["CIM_SUP"].hidden


def test_signal_groups_parsed(elantra) -> None:
    group = elantra.signal_groups[0]
    assert group.suggested_metric_group == "batteryModulesVoltage"


def test_original_definitions_preserved(elantra) -> None:
    command = elantra.commands[0]
    assert command.raw["hdr"] == command.hdr
    assert command.signals[0].raw["id"] == command.signals[0].id
    assert command.signals[0].fmt.raw["len"] == command.signals[0].fmt.length


def test_unknown_keys_survive() -> None:
    parsed = parse_signalset(
        {
            "futureKey": 1,
            "commands": [
                {
                    "hdr": "7E0",
                    "cmd": {"01": "0C"},
                    "freq": 1,
                    "newField": "x",
                    "signals": [
                        {
                            "id": "A",
                            "name": "A",
                            "extra": 5,
                            "fmt": {
                                "len": 8,
                                "max": 1,
                                "unit": "scalar",
                                "future": True,
                            },
                        }
                    ],
                }
            ],
        }
    )
    assert parsed.extra == {"futureKey": 1}
    assert parsed.commands[0].raw["newField"] == "x"
    assert parsed.commands[0].signals[0].raw["extra"] == 5
    assert parsed.commands[0].signals[0].fmt.raw["future"] is True


def test_malformed_data_fails_per_command() -> None:
    parsed = parse_signalset(
        {
            "commands": [
                {"hdr": "ZZZ", "cmd": {"01": "0C"}, "signals": []},
                {"hdr": "7E0", "cmd": {"01": "0C", "22": "1234"}, "signals": []},
                {"hdr": "7E0", "cmd": {"01": "0D"}, "freq": -1, "signals": []},
                {"hdr": "7E0", "cmd": {"01": "05"}, "signals": "no"},
                "garbage",
                {
                    "hdr": "7E0",
                    "cmd": {"01": "0F"},
                    "freq": 2,
                    "signals": [
                        {"id": "OK", "name": "ok", "fmt": {"len": 8}},
                        {"id": "BAD", "name": "bad", "fmt": {"len": 0}},
                        {"name": "no id", "fmt": {"len": 8}},
                    ],
                },
            ]
        }
    )
    assert [c.pid for c in parsed.commands] == ["0F"]
    assert [s.id for s in parsed.commands[0].signals] == ["OK"]
    assert len(parsed.issues) == 7


@pytest.mark.parametrize("source", ["not json", "[]", '{"commands": 3}', b"\xff"])
def test_unusable_documents_raise(source) -> None:
    with pytest.raises(SignalSetError):
        parse_signalset(source)


def test_empty_template_is_valid() -> None:
    parsed = parse_signalset('{"commands": []}')
    assert parsed.commands == []


@pytest.mark.parametrize(
    ("flt", "year", "expected"),
    [
        (YearFilter(from_year=2015), 2014, False),
        (YearFilter(from_year=2015), 2015, True),
        (YearFilter(to_year=2018), 2019, False),
        (YearFilter(to_year=2018), 2018, True),
        (YearFilter(2010, 2015), 2012, True),
        (YearFilter(2010, 2015), 2016, False),
        (YearFilter(2015, 2015), 2015, True),
        (YearFilter(2015, 2015), 2016, False),
        (YearFilter(from_year=2022, to_year=2018), 2020, False),
        (YearFilter(from_year=2022, to_year=2018), 2017, True),
        (YearFilter(from_year=2022, to_year=2018), 2023, True),
        (YearFilter(years=(2012, 2014)), 2013, False),
        (YearFilter(years=(2012, 2014)), 2014, True),
        (YearFilter(2021, 2010, (2013,)), 2013, True),
        (YearFilter(2021, 2010, (2013,)), 2015, False),
        (YearFilter(), 1999, True),
    ],
)
def test_year_filter(flt: YearFilter, year: int, expected: bool) -> None:
    assert flt.matches(year) is expected


def test_dbgfilter_never_excludes_production_signals() -> None:
    parsed = parse_signalset(
        {
            "commands": [
                {
                    "hdr": "7E0",
                    "cmd": {"01": "0C"},
                    "freq": 1,
                    "filter": {"from": 2015},
                    "dbgfilter": {"from": 2030},
                    "dbg": True,
                    "signals": [{"id": "A", "name": "A", "fmt": {"len": 8}}],
                }
            ]
        }
    )
    command = parsed.commands[0]
    assert command_applies(command, 2020)
    assert not command_applies(command, 2010)
    assert command.dbgfilter == YearFilter(from_year=2030)


def test_model_year_filtering_on_real_data(elantra) -> None:
    old = build_vehicle_commands([elantra], 2015)
    new = build_vehicle_commands([elantra], 2022)
    old_ids = {s.id for c in old for s in c.signals}
    new_ids = {s.id for c in new for s in c.signals}
    assert "ELANTRA_TRUNK" not in old_ids
    assert "ELANTRA_TRUNK" in new_ids


def test_year_file_names() -> None:
    names = ["default.json", "2010-2014.json", "2012-2013.json", "2020.json", "x.json"]
    assert year_file_range("2010-2014.json") == (2010, 2014)
    assert year_file_range("2020.json") == (2020, 2020)
    assert year_file_range("default.json") is None
    assert select_year_files(names, 2013) == ["2012-2013.json", "2010-2014.json"]
    assert select_year_files(names, 2020) == ["2020.json"]
    assert select_year_files(names, 2001) == []


def test_year_specific_set_overrides_default_and_standard(elantra, saej1979) -> None:
    override = parse_signalset(
        {
            "commands": [
                {
                    "hdr": "7E0",
                    "rax": "7E8",
                    "cmd": {"01": "0C"},
                    "freq": 0.5,
                    "signals": [
                        {
                            "id": "RPM_YEAR",
                            "name": "Year RPM",
                            "fmt": {"len": 16, "max": 100, "unit": "rpm"},
                        }
                    ],
                }
            ]
        }
    )
    commands = build_vehicle_commands([override, elantra, saej1979], 2020)
    keys = [c.key for c in commands]
    assert len(keys) == len(set(keys))
    rpm = next(c for c in commands if c.key == "7E0/7E8////010C")
    assert [s.id for s in rpm.signals] == ["RPM_YEAR"]
    assert any(c.key.endswith("/0105") for c in commands)


def test_duplicate_rows_merge_into_one_request() -> None:
    row = {
        "hdr": "7E0",
        "cmd": {"22": "1234"},
        "freq": 5,
        "signals": [{"id": "A", "name": "A", "fmt": {"len": 8}}],
    }
    other = {**row, "freq": 2, "signals": [{"id": "B", "name": "B", "fmt": {"len": 8}}]}
    commands = build_vehicle_commands(
        [parse_signalset({"commands": [row, other]})], 2020
    )
    assert len(commands) == 1
    assert commands[0].freq == 2
    assert [s.id for s in commands[0].signals] == ["A", "B"]


def test_parses_29bit_and_priority_commands() -> None:
    parsed = parse_signalset(load_fixture("Volkswagen-ID.4.default.json"))
    extended = [c for c in parsed.commands if c.pri]
    assert extended
    command = extended[0]
    assert command.is_29bit
    assert len(command.hdr) == 4
    assert command.tst


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({}, None),
        ({"din": "03"}, "needs_diagnostic_session"),
        ({"dout": "01"}, "needs_diagnostic_session"),
        ({"proto": "14230"}, "protocol_not_supported"),
        ({"proto": "15765-4-29bit", "rax": "FE0076", "pri": "17"}, None),
        ({"baud": 10400, "proto": "9141-2"}, "protocol_not_supported"),
        ({"eax": "07"}, "missing_reply_address"),
    ],
)
def test_safety_policy(overrides: dict, reason: str | None) -> None:
    base = {
        "hdr": "7E0",
        "cmd": {"22": "1234"},
        "freq": 1,
        "signals": [{"id": "A", "name": "A", "fmt": {"len": 8}}],
    }
    command = parse_signalset({"commands": [{**base, **overrides}]}).commands[0]
    assert unsupported_reason(command) == reason


def test_vin_service_is_refused() -> None:
    command = parse_signalset(
        {"commands": [{"hdr": "7E0", "cmd": {"22": "F190"}, "freq": 1, "signals": []}]}
    ).commands[0]
    assert unsupported_reason(command) == "vin_service_refused"


def test_real_corpus_commands_are_classified(elantra, saej1979) -> None:
    reasons = {unsupported_reason(c) for c in elantra.commands + saej1979.commands}
    assert reasons == {None}


def test_synthetic_signals() -> None:
    parsed = parse_signalset(
        {
            "commands": [],
            "synthetics": [
                {
                    "id": "RATIO",
                    "name": "Ratio",
                    "path": "Engine",
                    "unit": "percent",
                    "max": 100,
                    "formula": {"op": "ratio", "a": "X", "b": "Y"},
                },
                {
                    "id": "PICK",
                    "name": "Pick",
                    "path": "Tires",
                    "unit": "psi",
                    "max": 60,
                    "formula": {
                        "op": "select",
                        "match": "FL",
                        "cases": {"SLOT1": "P1", "SLOT2": "P2"},
                    },
                },
                {
                    "id": "BAD",
                    "name": "bad",
                    "path": "Engine",
                    "unit": "psi",
                    "formula": {"op": "magic"},
                },
            ],
        }
    )
    assert [s.id for s in parsed.synthetics] == ["RATIO", "PICK"]
    assert len(parsed.issues) == 1
    ratio, pick = parsed.synthetics
    assert ratio.dependencies == ("X", "Y")
    assert compute_synthetic(ratio, {"X": 50, "Y": 200}, {}) == 0.25
    assert compute_synthetic(ratio, {"X": 50, "Y": 0}, {}) is None
    values = {"SLOT1": "FL", "SLOT2": "FR", "P1": 33, "P2": 35}
    assert compute_synthetic(pick, values, {}) == 33
    assert compute_synthetic(pick, {**values, "SLOT2": "FL"}, {}) is None


def test_catalog_groups_selection_and_commands(elantra, saej1979) -> None:
    from custom_components.hass_obd2.obdb.catalog import build_catalog

    catalog = build_catalog(
        "Hyundai-Elantra",
        2022,
        [("default.json", elantra), ("SAEJ1979/default.json", saej1979)],
        versions={"default.json": "a"},
    )
    assert catalog.signal_count > 100
    categories = catalog.categories()
    assert "Engine" in categories
    assert all(not s.hidden for signals in categories.values() for s in signals)
    assert any(
        s.hidden
        for signals in catalog.categories(include_hidden=True).values()
        for s in signals
    )
    assert "RPM" in catalog.suggested()
    assert "RPM" in [s.id for s in catalog.search("engine rpm")]
    commands = catalog.commands_for({"RPM", "ELANTRA_TRUNK"})
    assert {c.key for c in commands} == {
        catalog.command_of("RPM").key,
        catalog.command_of("ELANTRA_TRUNK").key,
    }
    assert all(len(c.signals) == 1 for c in commands)
    both = catalog.commands_for({"MIL", "DTC_CNT"})
    assert len(both) == 1
    assert {s.id for s in both[0].signals} == {"MIL", "DTC_CNT"}
    assert (
        catalog.version
        == build_catalog(
            "x",
            2022,
            [("default.json", elantra), ("SAEJ1979/default.json", saej1979)],
            versions={"default.json": "a"},
        ).version
    )
