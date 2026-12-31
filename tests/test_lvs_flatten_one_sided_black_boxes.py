"""Issue #12245: a flatten must not delete a cell's calls when only one side
has the cell.

A pin-only circuit holds nothing to inline, so flattening it only deletes the
instance. When the other side had neither a declaration nor a call of that
cell, the two netlists then matched with zero errors. Issue #12238 covers the
cells both sides instantiate (``test_lvs_flatten_spice_black_boxes``).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import klayout.db as kdb
import pytest

import test_lvs as base
from klayout_tools.lvs import run_lvs
from test_lvs_abstract_stub_pins import _array_request

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_FORMS = ["plain-element", "subckt-call"]
_LAYOUT_ONLY = {"flatten_layout": True}
_REFERENCE_ONLY = {"flatten_reference": True}
_BOTH = {**_LAYOUT_ONLY, **_REFERENCE_ONLY}
_ALL_OPTIONS = [{}, _LAYOUT_ONLY, _REFERENCE_ONLY, _BOTH]
_OPTION_IDS = ["neither", "layout", "reference", "both"]

_CALLS = (
    ".subckt CELL A Y\n.ends CELL\n"
    ".subckt top in mid out\nX1 in mid CELL\nX2 mid out CELL\n.ends top\n"
)
_EMPTY = ".subckt top in mid out\n.ends top\n"


def _lvs(
    tmp_path: Path,
    layout: str,
    reference: str,
    options: dict[str, Any],
    form: str = "plain-element",
    *,
    layout_top: str = "top",
) -> dict[str, Any]:
    (tmp_path / "layout.spice").write_text(layout)
    (tmp_path / "reference.spice").write_text(reference)
    request: dict[str, Any] = {
        "layout": {"netlist": str(tmp_path / "layout.spice"), "top": layout_top},
        "reference": {
            "netlist": str(tmp_path / "reference.spice"),
            "top": "top",
            "form": form,
        },
        "options": options,
    }
    if form == "subckt-call":
        request["layout"]["deck"] = "sky130"
        request["reference"]["deck"] = "sky130"
    report = run_lvs(json.dumps(request))
    base._assert_lvs_report_conforms(report)
    return report


def _entries(report: dict[str, Any], category: str) -> list[dict[str, Any]]:
    return [m for m in report["mismatches"] if m["category"] == category]


@pytest.mark.parametrize("form", _FORMS)
@pytest.mark.parametrize("options", _ALL_OPTIONS, ids=_OPTION_IDS)
@pytest.mark.parametrize(
    ("layout", "reference"),
    [(_CALLS, _EMPTY), (_EMPTY, _CALLS)],
    ids=["layout-only-calls", "reference-only-calls"],
)
def test_calls_only_one_side_has_are_a_mismatch(
    tmp_path, layout, reference, options, form
):
    report = _lvs(tmp_path, layout, reference, options, form)

    assert report["status"] == "mismatch", report["mismatches"]
    assert report["category_error_counts"].get("topology", 0) > 0


@pytest.mark.parametrize("form", _FORMS)
@pytest.mark.parametrize(
    "options", [{}, _LAYOUT_ONLY, _BOTH], ids=["neither", "layout", "both"]
)
def test_the_same_calls_on_both_sides_still_match(tmp_path, options, form):
    """A layout flatten keeps its black boxes, so they still pair with the
    reference's."""
    report = _lvs(tmp_path, _CALLS, _CALLS, options, form)

    assert report["status"] == "match", report["mismatches"]
    assert report["error_count"] == 0


def test_reference_only_flatten_still_drops_a_stub_the_layout_calls(tmp_path):
    """Unchanged: the layout keeps its calls, so the compare sees the
    difference. A keep-list is what spares the stub (issue #5322)."""
    report = _lvs(tmp_path, _CALLS, _CALLS, _REFERENCE_ONLY)

    assert report["status"] == "mismatch"
    (flattened,) = _entries(report, "topology.flattened")
    assert flattened["details"] == {"uncompared_cells": ["CELL"]}
    kept = _lvs(tmp_path, _CALLS, _CALLS, {"flatten_reference": ["CELL"]})
    assert kept["status"] == "match", kept["mismatches"]


@pytest.mark.parametrize("options", [_REFERENCE_ONLY, _BOTH], ids=["one", "both"])
def test_a_cell_the_layout_declares_and_never_calls_is_a_mismatch(tmp_path, options):
    layout = ".subckt CELL A Y\n.ends\n" + _EMPTY

    report = _lvs(tmp_path, layout, _CALLS, options)

    assert report["status"] == "mismatch", report["mismatches"]


@pytest.mark.parametrize("options", [_REFERENCE_ONLY, _BOTH], ids=["one", "both"])
def test_a_keep_list_cannot_drop_a_cell_the_layout_lacks(tmp_path, options):
    keep = {**options, "flatten_reference": ["NOMATCH"]}

    report = _lvs(tmp_path, _EMPTY, _CALLS, keep)

    assert report["status"] == "mismatch", report["mismatches"]


@pytest.mark.parametrize("options", [_REFERENCE_ONLY, _BOTH], ids=["one", "both"])
def test_a_cell_missing_from_a_layout_with_devices_is_a_mismatch(tmp_path, options):
    """The devices agree. Only the reference's ``CELL`` call differs."""
    resistor = "R1 in out 1000\n"
    layout = f".subckt top in mid out\n{resistor}.ends\n"
    reference = (
        ".subckt CELL A Y\n.ends\n"
        f".subckt top in mid out\n{resistor}X1 in mid CELL\n.ends\n"
    )

    report = _lvs(tmp_path, layout, reference, options)

    assert report["status"] == "mismatch", report["mismatches"]


@pytest.mark.parametrize("form", _FORMS)
@pytest.mark.parametrize("options", [_REFERENCE_ONLY, _BOTH], ids=["one", "both"])
@pytest.mark.parametrize("body", ["", "R1 A Y 1000\n"], ids=["pin-only", "with-device"])
def test_the_selected_layout_top_is_not_an_instance(tmp_path, form, options, body):
    layout = f".subckt CELL A Y\n{body}.ends\n"
    reference = (
        ".subckt CELL A Y\n.ends\n"
        f".subckt TOP A Y\n{body}X1 A Y CELL\nX2 A Y CELL\n.ends\n"
    )

    report = _lvs(tmp_path, layout, reference, options, form, layout_top="CELL")

    assert report["status"] == "mismatch", report["mismatches"]
    assert report["category_error_counts"].get("topology", 0) > 0


@pytest.mark.parametrize("form", _FORMS)
@pytest.mark.parametrize("options", [_REFERENCE_ONLY, _BOTH], ids=["one", "both"])
def test_a_rail_only_call_outside_the_selected_layout_is_unverified(
    tmp_path, form, options
):
    fill = ".subckt FILL VDD VSS\n.ends\n"
    top = ".subckt TOP A Y VDD VSS\nR1 A Y 1000\n"
    reference = fill + top + "XF VDD VSS FILL\n.ends\n"
    unused = ".subckt UNUSED VDD VSS\nXF VDD VSS FILL\n.ends\n"

    for outside in ("", unused):
        report = _lvs(
            tmp_path, fill + top + ".ends\n" + outside, reference, options, form
        )

        assert report["status"] == "match", report["mismatches"]
        (warning,) = [
            m
            for m in _entries(report, "topology.flattened")
            if m["side"] == "reference"
        ]
        assert warning["details"] == {"uncompared_cells": ["FILL"]}


def test_a_removed_rail_only_cell_is_named_as_unverified(tmp_path):
    """A fill cell the layout never calls is still flattened away. The report
    says which calls it did not verify."""
    resistor = "R1 in out 1000\n"
    layout = f".subckt top in out VDD VSS\n{resistor}.ends\n"
    reference = (
        ".subckt FILL VDD VSS\n.ends\n"
        f".subckt top in out VDD VSS\n{resistor}X1 VDD VSS FILL\n.ends\n"
    )

    report = _lvs(tmp_path, layout, reference, _REFERENCE_ONLY)

    assert report["status"] == "match", report["mismatches"]
    (flattened,) = _entries(report, "topology.flattened")
    assert flattened["side"] == "reference"
    assert flattened["details"] == {"uncompared_cells": ["FILL"]}
    assert "NOT verified: FILL" in flattened["description"]


def test_a_flatten_that_removes_no_cell_names_none(tmp_path):
    resistor = "R1 in out 1000\n"
    layout = f".subckt top in out\n{resistor}.ends\n"
    reference = (
        f".subckt blk in out\n{resistor}.ends\n"
        ".subckt top in out\nX1 in out blk\n.ends\n"
    )

    report = _lvs(tmp_path, layout, reference, _REFERENCE_ONLY)

    assert report["status"] == "match", report["mismatches"]
    (flattened,) = _entries(report, "topology.flattened")
    assert flattened["details"] is None
    assert "NOT verified" not in flattened["description"]


# --------------------------------------------------------------------------- #
# `layout.file`: a device-level extraction has no calls, `abstract_cells` does
# --------------------------------------------------------------------------- #


def _file_lvs(
    tmp_path: Path,
    options: dict[str, Any],
    *,
    cell: str = "LEAF",
    declaration: str | None = None,
    **layout_spec: Any,
) -> dict[str, Any]:
    """Compare a poly wire labelled ``BUS`` and no placements against one cell call."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("PROBE")
    top.shapes(layout.layer(30, 0)).insert(kdb.Box(-1000, 0, 600, 500))
    top.shapes(layout.layer(30, 10)).insert(kdb.Text("BUS", -500, 250))
    leaf = layout.create_cell("LEAF")
    leaf.shapes(layout.layer(30, 0)).insert(kdb.Box(0, 0, 1000, 500))
    layout.write(str(tmp_path / "probe.gds"))
    (tmp_path / "reference.spice").write_text(
        f".subckt {declaration or cell} WL\n.ends\n"
        f".subckt PROBE BUS\nX0 BUS {cell}\n.ends\n"
    )
    request = {
        "layout": {
            "file": str(tmp_path / "probe.gds"),
            "deck": "gf180mcu",
            "top": "PROBE",
            "top_cell_pins": True,
            **layout_spec,
        },
        "reference": {
            "netlist": str(tmp_path / "reference.spice"),
            "top": "PROBE",
            "form": "subckt-call",
        },
        "options": options,
    }
    report = run_lvs(json.dumps(request))
    base._assert_lvs_report_conforms(report)
    return report


@pytest.mark.parametrize("options", [_REFERENCE_ONLY, _BOTH], ids=["one", "both"])
def test_a_device_level_extraction_names_the_cells_it_did_not_verify(tmp_path, options):
    report = _file_lvs(tmp_path, options)

    assert report["status"] == "match", report["mismatches"]
    (flattened,) = _entries(report, "topology.flattened")
    assert flattened["details"] == {"uncompared_cells": ["LEAF"]}


@pytest.mark.parametrize("options", [_REFERENCE_ONLY, _BOTH], ids=["one", "both"])
def test_an_abstracted_cell_with_no_instance_is_a_mismatch(tmp_path, options):
    report = _file_lvs(tmp_path, options, abstract_cells=["LEAF"])

    assert report["status"] == "mismatch", report["mismatches"]


@pytest.mark.parametrize("options", [_REFERENCE_ONLY, _BOTH], ids=["one", "both"])
@pytest.mark.parametrize(
    "declaration", ["MissingLeaf", r'"Mi\163singLeaf"'], ids=["bare", "quoted"]
)
def test_a_selected_cell_type_absent_from_the_gds_is_a_mismatch(
    tmp_path, options, declaration
):
    report = _file_lvs(
        tmp_path,
        options,
        cell="MissingLeaf",
        declaration=declaration,
        abstract_cells="Missing*",
    )

    assert report["status"] == "mismatch", report["mismatches"]
    assert report["category_error_counts"].get("topology", 0) > 0


def _array_lvs(
    tmp_path: Path,
    patterns: list[str],
    *,
    form: str = "subckt-call",
    declared: str = "LEAF",
    extra: tuple[str, str] | None = None,
    unplaced: str | None = None,
) -> dict[str, Any]:
    """Four placed ``LEAF`` cells with matching calls, flattened on both sides.
    ``extra`` adds one ``(declaration, call)`` the layout has no instance for,
    ``unplaced`` a GDS master of that name which nothing places."""
    request = _array_request(tmp_path, "WL", "BUS LEAF", _BOTH, abstract_cells=patterns)
    request["reference"]["form"] = form
    if unplaced:
        layout = kdb.Layout()
        layout.read(request["layout"]["file"])
        cell = layout.create_cell(unplaced)
        cell.shapes(layout.layer(30, 0)).insert(kdb.Box(0, 0, 1000, 500))
        layout.write(request["layout"]["file"])
    reference = tmp_path / "reference.spice"
    text = reference.read_text().replace(".subckt LEAF ", f".subckt {declared} ")
    if extra:
        declaration, call = extra
        text = f".subckt {declaration}\n.ends\n" + text
        text = text.replace(".ends PROBE", f"{call}\n.ends PROBE")
    reference.write_text(text)
    report = run_lvs(json.dumps(request))
    base._assert_lvs_report_conforms(report)
    return report


@pytest.mark.parametrize("form", _FORMS)
@pytest.mark.parametrize(
    ("declaration", "call"),
    [
        ("MissingLeaf WL drive=1", "XM BUS MissingLeaf"),
        ("MissingLeaf WL drive=1", "XM BUS MissingLeaf drive=2"),
        ("Missing(A=1) WL drive=1", "XM BUS Missing(A=1) drive=2"),
    ],
    ids=["default", "specialized", "parenthesized-name"],
)
def test_a_parameterized_call_to_a_selected_absent_cell_is_a_mismatch(
    tmp_path, form, declaration, call
):
    report = _array_lvs(
        tmp_path, ["LEAF", "Missing*"], form=form, extra=(declaration, call)
    )

    assert report["status"] == "mismatch", report["mismatches"]


@pytest.mark.parametrize("form", _FORMS)
@pytest.mark.parametrize("spelling", ["MissingLeaf", "MISSINGLEAF", "missingleaf"])
@pytest.mark.parametrize("unplaced", [None, "MissingLeaf"], ids=["absent", "unplaced"])
def test_the_header_spelling_cannot_hide_a_missing_placement(
    tmp_path, form, spelling, unplaced
):
    report = _array_lvs(
        tmp_path,
        ["LEAF", "MissingLeaf"],
        form=form,
        extra=(f"{spelling} WL", "XM BUS MISSINGLEAF"),
        unplaced=unplaced,
    )

    assert report["status"] == "mismatch", report["mismatches"]


@pytest.mark.parametrize("form", _FORMS)
@pytest.mark.parametrize("declared", ["LEAF", "leaf", "Leaf"])
@pytest.mark.parametrize("unplaced", [None, "leaf"], ids=["alone", "beside-leaf"])
def test_the_header_spelling_cannot_select_a_placed_cell(
    tmp_path, form, declared, unplaced
):
    """The glob selects no placed cell, not even beside an unplaced ``leaf``
    master it does name, so the placed ``LEAF`` cells are left unverified."""
    report = _array_lvs(
        tmp_path, ["leaf"], form=form, declared=declared, unplaced=unplaced
    )

    assert report["abstracted_cells"] == []
    assert report["status"] == "match", report["mismatches"]
    (flattened,) = _entries(report, "topology.flattened")
    assert flattened["details"] == {"uncompared_cells": ["LEAF"]}
