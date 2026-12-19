"""Why an n-well pin stays unchecked in ``power_connectivity.excluded_pins``
(issue #8319, review of PR #8326).

The reason must say what actually happened: a header-less pre-extracted netlist
cannot tell a pre-#8319 extraction from a current klt that bound nothing, while
an inline run, or a netlist whose header binds other pins, is known current --
re-extracting it would change nothing. The header-less case itself is covered
in ``test_abstract_nwell_body_pins.py``.
"""

from pathlib import Path

from klayout_tools.extract_abstract import NWELL_BODY_BINDING_MARKER
from test_abstract_nwell_body_pins import (
    _SYN_CELL,
    _SYN_LEF,
    _SYN_PINS,
    _extract,
    _lvs,
    _rail_labelled_row,
    _write,
)


def test_unbound_pin_beside_other_bindings_says_the_extraction_declined(tmp_path):
    """A netlist whose header binds another master's pin was extracted by a
    current klt, so an unbound pin's reason names the declined binding and
    never advises a re-extract that would change nothing."""
    report, lef = _extract(
        tmp_path, _rail_labelled_row(broken_well=True), "sky130", _SYN_CELL, _SYN_LEF
    )
    netlist = Path(report["netlist_path"])
    netlist.write_text(
        f"* {NWELL_BODY_BINDING_MARKER} OTHER VPB\n" + netlist.read_text()
    )
    power = _lvs(
        tmp_path, report, lef, _SYN_CELL, _SYN_PINS, ("A", "Y"), 2, {"VPB": "VPWR"}
    )
    assert power["unchecked_expected_pins"] == ["VPB"]
    (excluded,) = power["excluded_pins"]
    assert excluded["reason"].startswith("well/substrate-layer")
    assert "did not bind" in excluded["reason"]
    assert "extracted before" not in excluded["reason"]


def test_inline_unbound_pin_says_the_extraction_declined(tmp_path):
    """An inline `klt lvs` run extracted the layout itself, so there is no
    layout netlist file or staleness to blame: the reason names the declined
    binding."""
    gds = _write(tmp_path, _rail_labelled_row(broken_well=True), "inline.gds")
    lef = tmp_path / "inline.lef"
    lef.write_text(_SYN_LEF)
    power = _lvs(
        tmp_path,
        {"netlist_path": None},
        str(lef),
        _SYN_CELL,
        _SYN_PINS,
        ("A", "Y"),
        2,
        {"VPB": "VPWR"},
        layout={
            "file": gds,
            "deck": "sky130",
            "top": "top",
            "abstract_cells": [_SYN_CELL],
            "abstract_cell_lef": [str(lef)],
        },
    )
    assert power["unchecked_expected_pins"] == ["VPB"]
    (excluded,) = power["excluded_pins"]
    assert "did not bind" in excluded["reason"]
    assert "layout netlist" not in excluded["reason"]
