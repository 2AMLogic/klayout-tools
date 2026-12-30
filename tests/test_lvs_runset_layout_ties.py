"""``hints.layout_short_nets`` on ``klt lvs --engine klayout-runset`` (issue
#11557): a request-side assertion of a drawn well/substrate tie.

A schematic that ties every body terminal to its rail cannot match a layout
drawing the PDK's tap cells between the rail and the body net: the runset
extracts each tap as a real two-terminal device and its compare has no tie
fold. Here the hint runs the foundry compare behind a wrapper that removes
the tap devices bridging each ``[rail, body_net]`` pair of the extracted
layout netlist and joins the body net into the rail, so the report keeps
binding the schematic flow's own file.

This module is the hermetic half: the request validation, the echo, the
replay and the grading of the wrapper's record, with the standalone
``klayout`` mocked at the ``subprocess.run`` boundary. The same deck run on
the real binary is ``tests/test_lvs_runset_layout_ties_deck.py``; the pinned
IHP ``sg13g2.lvs`` reproducer is
``tests/test_lvs_runset_layout_ties_sg13g2.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import lvs_tmp_repo
from helpers import lvs_layout_tie_fixtures as fx
from helpers import lvs_runset_fixtures as runset_fx
from klayout_tools import lvs
from klayout_tools.lvs import LvsError, run_lvs
from klayout_tools.lvs_runset_layout_ties import (
    LAYOUT_TIES_INPUT,
    LAYOUT_TIES_RECORD,
    hints_echo,
    layout_tie_section,
    parse_layout_ties,
    parse_tie_request,
    read_layout_ties,
    validated_tie_groups,
)
from klayout_tools.lvs_runset_name_binding import OVERLAY_SCRIPT, name_binding_script

CATEGORY = fx.CATEGORY
TIE = fx.TIE
CELL, OPTION = fx.CELL, fx.OPTION
SELECTOR = {"rail": "vss", "device_class": "ptap1"}

tmp_path = lvs_tmp_repo.tmp_path  # pytest collects the fixture by name


@pytest.fixture
def fake_klayout(monkeypatch, tmp_path):
    return runset_fx.install_fake_klayout(monkeypatch, tmp_path)


_request = fx.request
_warnings = fx.warnings


# --- Request validation: hermetic, before the runset is launched ------------


@pytest.mark.parametrize(
    ("hints", "message"),
    [
        ({"layout_short_nets": "vss"}, "must be a JSON object with a 'nets' key"),
        ({"layout_short_nets": None}, "must be a JSON object with a 'nets' key"),
        ({"layout_short_nets": {}}, "must declare a non-empty 'nets' key"),
        ({"layout_short_nets": {"nets": []}}, "must declare a non-empty 'nets'"),
        ({"layout_short_nets": {"nets": "vss"}}, "must declare a non-empty 'nets'"),
        (
            {"layout_short_nets": {"nets": [["vss"]]}},
            "must be a list of two or more layout net names",
        ),
        (
            {"layout_short_nets": {"nets": [["vss", ""]]}},
            "must be a list of two or more layout net names",
        ),
        (
            {"layout_short_nets": {"nets": [["vss", "VSS"]]}},
            "must name two or more distinct nets",
        ),
        (
            {"layout_short_nets": {"nets": [["vss", "sub"], ["vdd", "sub"]]}},
            "'sub' is named as a body net by two groups",
        ),
        (
            {"layout_short_nets": {"nets": [["vss", "sub"], ["sub", "vdd"]]}},
            "'sub' is a body net of group \\['vss', 'sub'\\] and a rail of",
        ),
        (
            {"layout_short_nets": {"nets": [], "devices": ["R1"]}},
            "hints.layout_short_nets.devices is not supported",
        ),
        ({"layout_short_nets": {"taps": []}}, "must declare a non-empty 'taps' key"),
        ({"layout_short_nets": {"taps": "vss"}}, "must declare a non-empty 'taps'"),
        (
            {"layout_short_nets": {"nets": [["vss", "sub"]], "taps": []}},
            "must declare a non-empty 'taps'",
        ),
        ({"layout_short_nets": {"taps": ["vss"]}}, "must be an object with exactly"),
        (
            {"layout_short_nets": {"taps": [{"rail": "vss"}]}},
            "must be an object with exactly",
        ),
        (
            {"layout_short_nets": {"taps": [{"rail": "vss", "device_class": ""}]}},
            "must be an object with exactly",
        ),
        (
            {"layout_short_nets": {"taps": [{**SELECTOR, "body": "$9"}]}},
            "must be an object with exactly",
        ),
        (
            {
                "layout_short_nets": {
                    "taps": [SELECTOR, {"rail": "VSS", "device_class": "PTAP1"}]
                }
            },
            "repeats the selector",
        ),
    ],
)
def test_malformed_entries_are_application_errors_before_the_launch(
    tmp_path, fake_klayout, hints, message
):
    request = _request(tmp_path, hints=hints)
    with pytest.raises(LvsError, match=message):
        run_lvs(json.dumps(request))
    assert "cmd" not in fake_klayout


def test_a_rail_may_lead_several_groups():
    groups = validated_tie_groups([["vdd", "W1", "W2"], ["vdd", "W3"], ["vss", "sub"]])
    assert groups == [["vdd", "W1", "W2"], ["vdd", "W3"], ["vss", "sub"]]
    assert parse_layout_ties(TIE, "klayout-runset") == [["vss", "sub"]]
    assert parse_layout_ties(None, "klayout-runset") == []
    assert parse_layout_ties({"same_nets": []}, "klayout-runset") == []


def test_no_hint_is_the_unchanged_request(tmp_path, fake_klayout):
    """The fake runset's own verdict is whatever its fixture compares; what
    matters here is that nothing of the tie machinery runs or is echoed."""
    plain = run_lvs(json.dumps(_request(tmp_path)))
    assert "hints" not in plain
    assert plain["provenance"]["runset"]["comparison_mode"] == "foundry_runset"
    assert not _warnings(plain)
    cmd = fake_klayout["cmd"]
    assert cmd[cmd.index("-r") + 1] == str(tmp_path / "pdk.lvs")
    assert not (tmp_path / LAYOUT_TIES_INPUT).exists()


def test_every_other_hints_entry_stays_refused(tmp_path, fake_klayout):
    request = _request(tmp_path, hints={"same_nets": [["a", "b"]], **TIE})
    with pytest.raises(LvsError, match="only supported for engine 'klayout'"):
        run_lvs(json.dumps(request))
    assert "cmd" not in fake_klayout


# --- The echo and the replay: hermetic ---------------------------------------


def test_the_echo_merges_both_hints_and_the_replay_reads_it_back(tmp_path):
    net_ties = {"hints": {"short_nets": {"nets": [["VSS", "body"]]}}}
    groups = parse_layout_ties(TIE, "klayout-runset")
    echo = hints_echo(net_ties, groups)
    assert echo == {
        "hints": {
            "short_nets": {"nets": [["VSS", "body"]]},
            "layout_short_nets": {"nets": [["vss", "sub"]]},
        }
    }
    assert hints_echo({}, groups) == {"hints": TIE}
    assert hints_echo(net_ties, []) == net_ties
    assert hints_echo({}, []) == {}
    committed = {
        "engine": "klayout-runset",
        "layout": {"path": None, "scope": "external"},
        "reference": "ref.sp",
        "deck_file": "pdk.lvs",
        **echo,
    }
    assert lvs._reconstruct_runset_request(committed)["hints"] == echo["hints"]
    assert (
        lvs._reconstruct_runset_request({**committed, "hints": TIE}).get("hints") == TIE
    )


def test_layout_tie_section_writes_the_pairs_and_names_the_record(tmp_path):
    assert layout_tie_section(str(tmp_path), []) == ""
    assert not (tmp_path / LAYOUT_TIES_INPUT).exists()
    section = layout_tie_section(str(tmp_path), [["vdd", "W1", "W2"], ["vss", "sub"]])
    assert json.loads((tmp_path / LAYOUT_TIES_INPUT).read_text()) == {
        "pairs": [["vdd", "W1"], ["vdd", "W2"], ["vss", "sub"]]
    }
    assert f'File.read("{LAYOUT_TIES_INPUT}")' in section
    assert f'File.write("{LAYOUT_TIES_RECORD}"' in section
    assert "RBA::DeviceClassResistor" in section
    deck = tmp_path / "pdk.lvs"
    deck.write_text("compare\n")
    script = name_binding_script(str(tmp_path), str(deck), {}, {}, pre_compare=section)
    assert script == str(tmp_path / OVERLAY_SCRIPT)
    text = Path(script).read_text()
    assert text.startswith('require "json"\n\ndef compare(*args)\n  ties = JSON.parse')
    assert text.rstrip("\n").splitlines()[-1] == (
        f"# %include {json.dumps(str(deck.resolve()))}"
    )
    assert "selected = JSON.parse" not in text
    # With the name binding opted in, the same wrapper runs the ties first.
    echo = {
        "abstract_cells": [CELL],
        "abstracted_cells": [{"cell": CELL, "ports": ["A"]}],
    }
    both = Path(
        name_binding_script(
            str(tmp_path), str(deck), echo, {OPTION: True}, pre_compare=section
        )
    ).read_text()
    order = [
        both.index(s)
        for s in ("ties = JSON.parse", "selected = JSON.parse", "super(*args)")
    ]
    assert order == sorted(order)
    assert both.rstrip("\n").splitlines()[-1] == (
        f"# %include {json.dumps(str(deck.resolve()))}"
    )


# --- Grading the wrapper's record: hermetic ----------------------------------


def _record(tmp_path: Path, applied, failed, resolved=()) -> None:
    (tmp_path / LAYOUT_TIES_RECORD).write_text(
        json.dumps({"applied": applied, "failed": failed, "resolved": list(resolved)})
    )


def test_read_layout_ties_turns_the_record_into_warnings(tmp_path):
    _record(
        tmp_path,
        [["TOP", ["vss", "sub"], {"ptap1": 1}], ["LEAF", ["vss", "sub"], {"ntap1": 2}]],
        [["OTHER", ["vss", "sub"], "no_tap_device"]],
    )
    ties = read_layout_ties(str(tmp_path), [["vss", "sub"]])
    assert ties.applied == [
        {"circuit": "TOP", "members": ["vss", "sub"], "taps": {"ptap1": 1}},
        {"circuit": "LEAF", "members": ["vss", "sub"], "taps": {"ntap1": 2}},
    ]
    assert [w["severity"] for w in ties.warnings] == ["warning"] * 2
    assert [w["side"] for w in ties.warnings] == ["layout"] * 2
    assert {w["category"] for w in ties.warnings} == {CATEGORY}
    assert ties.warnings[0]["details"] == {
        "circuit": "TOP",
        "members": ["vss", "sub"],
        "taps": {"ptap1": 1},
        "merged_net": "vss",
    }
    assert "removed 1 tap device(s) ({'ptap1': 1})" in ties.warnings[0]["description"]
    assert "removed 2 tap device(s)" in ties.warnings[1]["description"]
    assert read_layout_ties(str(tmp_path), []) == ([], [])


@pytest.mark.parametrize(
    ("applied", "failed", "message"),
    [
        (
            [],
            [[None, ["vss", "sub"], "net_not_found", "sub"]],
            "'sub' in group \\['vss', 'sub'\\] names no net",
        ),
        (
            [],
            [["TOP", ["vss", "sub"], "no_tap_device"]],
            "no tap device .* bridges layout nets 'vss' and 'sub'",
        ),
        (
            [],
            [["TOP", ["vss", "sub"], "ambiguous_layout_net"]],
            "carried by more than one net of layout circuit 'TOP'",
        ),
        (
            [["TOP", ["vss", "sub"], {"ptap1": 1}]],
            [["TOP", ["vdd", "W1"], "no_tap_device"]],
            "bridges layout nets 'vdd' and 'W1'",
        ),
    ],
)
def test_an_unresolved_or_unbridged_tie_is_an_error(tmp_path, applied, failed, message):
    _record(tmp_path, applied, failed)
    with pytest.raises(LvsError, match=message):
        read_layout_ties(str(tmp_path), [["vss", "sub"], ["vdd", "W1"]])


def test_a_missing_or_unreadable_record_is_an_error(tmp_path):
    with pytest.raises(LvsError, match="no usable record"):
        read_layout_ties(str(tmp_path), [["vss", "sub"]])
    (tmp_path / LAYOUT_TIES_RECORD).write_text(json.dumps({"applied": [["TOP"]]}))
    with pytest.raises(LvsError, match="no usable record"):
        read_layout_ties(str(tmp_path), [["vss", "sub"]])


# --- Tap selectors (issue #12166): hermetic ----------------------------------


def test_selectors_parse_echo_replay_and_reach_the_wrapper(tmp_path):
    hints = {"layout_short_nets": {"taps": [SELECTOR]}}
    assert parse_tie_request(hints, "klayout-runset") == ([], [SELECTOR])
    assert parse_tie_request(TIE, "klayout-runset") == ([["vss", "sub"]], [])
    assert hints_echo({}, [], [SELECTOR]) == {"hints": hints}
    assert hints_echo({}, [["vss", "sub"]], [SELECTOR]) == {
        "hints": {"layout_short_nets": {"nets": [["vss", "sub"]], "taps": [SELECTOR]}}
    }
    committed = {
        "engine": "klayout-runset",
        "layout": {"path": None, "scope": "external"},
        "reference": "ref.sp",
        "deck_file": "pdk.lvs",
        "hints": hints,
    }
    assert lvs._reconstruct_runset_request(committed)["hints"] == hints
    section = layout_tie_section(str(tmp_path), [], [SELECTOR])
    assert json.loads((tmp_path / LAYOUT_TIES_INPUT).read_text()) == {
        "pairs": [],
        "taps": [SELECTOR],
    }
    assert f'File.read("{LAYOUT_TIES_INPUT}")' in section


def test_a_resolved_selector_is_one_warning_per_body(tmp_path):
    _record(
        tmp_path,
        [["TOP", ["vss", "$4"], {"ptap1": 1}], ["TOP", ["vss", "$5"], {"ptap1": 1}]],
        [],
        resolved=[0],
    )
    ties = read_layout_ties(str(tmp_path), [], [SELECTOR])
    assert [w["details"]["members"] for w in ties.warnings] == [
        ["vss", "$4"],
        ["vss", "$5"],
    ]
    assert {w["category"] for w in ties.warnings} == {CATEGORY}


@pytest.mark.parametrize(
    ("failed", "message"),
    [
        ([], "no 'ptap1' tap device .* connects rail 'vss'"),
        (
            [[None, SELECTOR, "net_not_found", "vss"]],
            "rail 'vss' of selector .* names no net",
        ),
        (
            [["TOP", SELECTOR, "ambiguous_layout_net"]],
            "rail 'vss' is carried by more than one net of layout circuit 'TOP'",
        ),
        (
            [["TOP", ["vss", "$4"], "conflicting_ties"]],
            "the tie of 'vss' to '\\$4' conflicts with another",
        ),
    ],
)
def test_an_unresolved_or_conflicting_selector_is_an_error(tmp_path, failed, message):
    _record(tmp_path, [], failed)
    with pytest.raises(LvsError, match=message):
        read_layout_ties(str(tmp_path), [], [SELECTOR])


def test_selectors_need_the_record_to_say_which_resolved(tmp_path):
    (tmp_path / LAYOUT_TIES_RECORD).write_text(
        json.dumps({"applied": [], "failed": []})
    )
    with pytest.raises(LvsError, match="no usable record"):
        read_layout_ties(str(tmp_path), [], [SELECTOR])
