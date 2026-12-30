"""A plain ``request.latch_map`` entry on a library latch that has a reset or
a set (issue #11883): the ``$_DLATCH_*_`` primitive has no signal for that
control, so the rule holds the pin at its inactive level -- read from the
Liberty ``clear``/``preset`` the single-control keys already read (issue
#11072), never guessed -- and ``hilomap`` gives the constant a tie cell. The
response's ``latch_map.mapped.<key>.ties`` names each pin and level. What is
left untied, and why, is pinned here against a fixture liberty; the real
engine runs are in ``test_synthesize_latch_map_ties_live.py``."""

from __future__ import annotations

import pytest

from klayout_tools import synthesize, synthesize_driving_cell, synthesize_latch_map
from klayout_tools.synthesize import SynthesizeError
from klayout_tools.synthesize_x_scan import open_input_scan
from test_synthesize import _write
from test_synthesize_latch_map_reset_set import (
    _CONTROL_LIBERTY,
    _HEADER,
    _PLAIN,
    _PLAIN_RULE,
    _RESET_N,
    _cell,
    _refused,
    _resolve,
    _techmap,
)

#: The single-control fixture plus the shapes a tie must decline rather than
#: guess, and a tie cell for the open-input scan.
_EDGE_CELLS = "".join(
    [
        # The control is the enable pin the entry already maps.
        _cell("LAT_CLEAR_IS_ENABLE", 'enable : "E"; clear : "!E";', ("D", "E")),
        # One pin named as both controls: which it is is not for a reader to say.
        _cell(
            "LAT_BOTH_ON_X",
            'enable : "E"; clear : "!X"; preset : "X";',
            ("D", "E", "X"),
        ),
        # Two latch groups that disagree on the clear pin.
        "    cell (LAT_DISAGREE) {\n        area : 1;\n"
        '        latch (IQ1, IQN1) { data_in : "D"; enable : "E"; clear : "(!RN)"; }\n'
        '        latch (IQ2, IQN2) { data_in : "D"; enable : "E"; clear : "(!SN)"; }\n'
        "        pin (D) { direction : input; }\n"
        "        pin (E) { direction : input; }\n"
        "        pin (RN) { direction : input; }\n"
        "        pin (SN) { direction : input; }\n"
        "        pin (Q) { direction : output; }\n    }\n",
        "    cell (TIEHI) {\n        area : 1;\n"
        '        pin (HI) { direction : output; function : "1"; }\n    }\n',
    ]
)
_TIE_LIBERTY = _CONTROL_LIBERTY[:-2] + _EDGE_CELLS + "}\n"


def _entry(cell, enable="E"):
    return {"cell": cell, "enable": enable, "data": "D", "q": "Q"}


@pytest.fixture
def tie_liberty(tmp_path):
    return _write(tmp_path / "ties.lib", _TIE_LIBERTY)


def _ties(liberty, cell, enable="E"):
    return synthesize_latch_map.latch_control_ties(
        synthesize_driving_cell._parse_liberty_or_none(liberty),
        cell,
        _entry(cell, enable),
    )


# --------------------------------------------------------------------------- #
# What a cell ties, and what it leaves alone
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "cell, enable, ties",
    [
        ("LAT_RN", "E", {"RN": "high"}),
        ("LAT_R", "E", {"R": "low"}),
        ("LAT_SN", "E", {"SETN": "high"}),
        ("LAT_S", "E", {"S": "low"}),
        ("LAT_RSN", "E", {"RN": "high", "SETN": "high"}),
        ("LAT_N_RN", "EN", {"RN": "high"}),
        # An extra input the latch group does not name as a control is not
        # a control: it stays open for the scan to report.
        ("LAT_RN_X", "E", {"RN": "high"}),
        ("LAT_N", "E", {}),
        # A pin the cell has but its latch declares no control for.
        ("LAT_NOCTL", "E", {}),
        # Not one pin, two pins, the entry's own enable, or both controls.
        ("LAT_COMPOUND_CLEAR", "E", {}),
        ("LAT_CLEAR_IS_ENABLE", "E", {}),
        ("LAT_BOTH_ON_X", "E", {}),
        ("LAT_DISAGREE", "E", {}),
    ],
)
def test_control_pins_tie_at_their_inactive_level(tie_liberty, cell, enable, ties):
    assert _ties(tie_liberty, cell, enable) == ties


@pytest.mark.parametrize("cell", ["LAT_RN_NQ", "LAT_RN_TICK", "LAT_RN_NOFN"])
def test_inactive_level_does_not_depend_on_the_q_function(tie_liberty, cell):
    """``q`` carrying the state variable's complement swaps ``clear`` and
    ``preset`` as *kinds* (issue #11072), not the level a pin is idle at."""
    assert _ties(tie_liberty, cell) == {"RN": "high"}


def test_latch_map_ties_covers_plain_keys_only(tie_liberty):
    latch_map = {
        "negative": _entry("LAT_N_RN", "EN"),
        "positive": _entry("LAT_R"),
        "positive_reset": _RESET_N,
    }
    assert synthesize_latch_map.latch_map_ties(latch_map, tie_liberty) == {
        "negative": {"RN": "high"},
        "positive": {"R": "low"},
    }


def test_latch_map_ties_needs_a_readable_liberty(tie_liberty):
    assert (
        synthesize_latch_map.latch_map_ties(
            {"negative": _entry("LAT_RN")}, tie_liberty + ".missing"
        )
        == {}
    )


# --------------------------------------------------------------------------- #
# Rule file and response
# --------------------------------------------------------------------------- #


def _plain_rule(key, entry, tied):
    primitive = synthesize_driving_cell.LATCH_MAP_POLARITIES[key]
    enable = f".{entry['enable']}(E)"
    return (
        f"module \\{primitive} (input E, input D, output Q);\n"
        f"  {entry['cell']} _TECHMAP_REPLACE_ ({enable}, .D(D), .Q(Q){tied});\n"
        "endmodule\n"
    )


@pytest.mark.parametrize(
    "key, cell, enable, tied",
    [
        ("negative", "LAT_N_RN", "EN", ", .RN(1'b1)"),
        ("positive", "LAT_R", "E", ", .R(1'b0)"),
        ("positive", "LAT_RSN", "E", ", .RN(1'b1), .SETN(1'b1)"),
        ("positive", "LAT_RN_X", "E", ", .RN(1'b1)"),
        ("positive", "LAT_COMPOUND_CLEAR", "E", ""),
        ("positive", "LAT_CLEAR_IS_ENABLE", "E", ""),
        ("positive", "LAT_BOTH_ON_X", "E", ""),
        ("positive", "LAT_DISAGREE", "E", ""),
    ],
)
def test_rule_file_connects_each_tie_as_a_constant(tmp_path, key, cell, enable, tied):
    liberty = _write(tmp_path / "ties.lib", _TIE_LIBERTY)
    entry = _entry(cell, enable)
    assert _techmap({key: entry}, liberty) == _HEADER + "\n" + _plain_rule(
        key, entry, tied
    )


def test_tie_follows_an_inverted_enable(tmp_path):
    """``invert_enable`` (issue #9411) wires ``E`` through a ``$_NOT_``; the
    tie is appended after ``q`` either way."""
    liberty = _write(tmp_path / "ties.lib", _TIE_LIBERTY)
    entry = {**_entry("LAT_RN"), "invert_enable": True}
    text = _techmap({"negative": entry}, liberty)
    assert text == (
        _HEADER + "\nmodule \\$_DLATCH_N_ (input E, input D, output Q);\n"
        "  // request.latch_map.negative.invert_enable (issue #9411): the\n"
        "  // library latch has the opposite enable polarity, so E is\n"
        "  // inverted; abc -liberty maps $_NOT_ onto a library inverter.\n"
        "  wire enable_inv;\n"
        "  \\$_NOT_ enable_inverter (.A(E), .Y(enable_inv));\n"
        "  LAT_RN _TECHMAP_REPLACE_ (.E(enable_inv), .D(D), .Q(Q), .RN(1'b1));\n"
        "endmodule\n"
    )


def test_techmap_text_without_ties_is_byte_identical(tie_liberty):
    assert _techmap({"negative": _PLAIN}, tie_liberty) == _PLAIN_RULE
    assert (
        synthesize_latch_map.latch_map_techmap_text({"negative": _PLAIN}, {})
        == _PLAIN_RULE
    )


def test_response_echoes_each_tie_with_its_pin_and_level(tie_liberty):
    entry = _entry("LAT_RSN")
    block = synthesize._validate_latch_map_against_liberty(
        {"positive": entry}, tie_liberty
    )
    assert block == {
        "mapped": {"positive": {**entry, "ties": {"RN": "high", "SETN": "high"}}},
        "validated": True,
        "techmap_path": None,
    }


@pytest.mark.parametrize(
    "key, entry",
    [
        ("negative", _PLAIN),
        ("positive", _entry("LAT_NOCTL")),
        ("positive", _entry("LAT_COMPOUND_CLEAR")),
        # A single-control key wires its own control: nothing to tie.
        ("positive_reset", _RESET_N),
    ],
)
def test_response_without_ties_echoes_the_entry_as_before(tie_liberty, key, entry):
    block = synthesize._validate_latch_map_against_liberty({key: entry}, tie_liberty)
    assert block == {"mapped": {key: entry}, "validated": True, "techmap_path": None}


def test_unreadable_liberty_adds_no_ties(tmp_path):
    block = synthesize._validate_latch_map_against_liberty(
        {"negative": _entry("LAT_RN")}, str(tmp_path / "missing.lib")
    )
    assert block == {
        "mapped": {"negative": _entry("LAT_RN")},
        "validated": False,
        "techmap_path": None,
    }


def test_ties_are_derived_never_requested():
    """No request field states a tie: a ``ties`` key on an entry is unknown,
    like any other, so a pin or level the Liberty does not give cannot be
    asserted by hand."""
    with pytest.raises(SynthesizeError) as excinfo:
        _resolve("negative", {**_PLAIN, "ties": {"RN": "high"}})
    assert "unknown field 'latch_map.negative.ties'" in str(excinfo.value)


def test_tied_entry_still_meets_the_plain_key_checks(tie_liberty):
    """The ties change no check: a pin the cell lacks, and a cell of the
    wrong polarity, are refused as before."""
    assert _refused({"negative": _entry("LAT_R")}, tie_liberty) == (
        "request.latch_map.negative.cell 'LAT_R' is an active-high-enable latch "
        "in the resolved liberty 'ties.lib' (transparent while its enable is "
        "high), but 'negative' maps a latch transparent while its enable is low; "
        "latch_map substitutes pins without inverting the enable unless "
        "invert_enable is true, so set request.latch_map.negative.invert_enable "
        "to true to insert a library inverter on the enable, map this cell under "
        "'positive', or name an active-low-enable latch"
    )
    assert _refused({"positive": _entry("LAT_R", "NOPE")}, tie_liberty) == (
        "request.latch_map.positive.enable 'NOPE' is not a pin of cell 'LAT_R' "
        "in the resolved liberty 'ties.lib' (its pins are D, E, R, Q)"
    )


# --------------------------------------------------------------------------- #
# The written netlist as the open-input scan sees it
# --------------------------------------------------------------------------- #


def _scan(tmp_path, liberty, instance):
    netlist = _write(
        tmp_path / "top_synth.v",
        "module top(input e, input d, output q);\n"
        "  wire n;\n"
        f"  {instance}\n"
        "endmodule\n",
    )
    return open_input_scan(netlist, liberty, [], "top")


def test_scan_reports_a_control_pin_the_rule_left_open(tmp_path, tie_liberty):
    scan = _scan(tmp_path, tie_liberty, "LAT_RN u (.E(e), .D(d), .Q(q));")
    assert [finding["port"] for finding in scan["open_input_pins"]] == ["RN"]
    assert scan["undriven_nets"] == []


@pytest.mark.parametrize(
    "instance",
    [
        "LAT_RN u (.E(e), .D(d), .Q(q), .RN(1'b1));",
        "LAT_RN u (.E(e), .D(d), .Q(q), .RN(n));\n  TIEHI t (.HI(n));",
    ],
)
def test_scan_accepts_a_tied_control_pin(tmp_path, tie_liberty, instance):
    assert _scan(tmp_path, tie_liberty, instance) == {
        "open_input_pins": [],
        "undriven_nets": [],
        "unchecked_cells": [],
        "undriven_outputs": [],
    }
