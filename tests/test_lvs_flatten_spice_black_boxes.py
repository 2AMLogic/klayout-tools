"""Issue #12238: against a SPICE reference, ``options.flatten_layout`` plus
``flatten_reference`` keep the black boxes.

A pin-only circuit holds nothing to inline, so flattening it only deletes the
instance. With both options on, each side lost its black-box instances and two
empty tops matched, whatever was missing, extra or miswired.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import klayout.db as kdb
import pytest

import test_lvs as base
from klayout_tools.lvs import run_lvs
from klayout_tools.lvs_flatten_black_boxes import (
    layout_black_boxes,
    reference_flatten,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_BOTH = {"flatten_layout": True, "flatten_reference": True}
_FORMS = ["plain-element", "subckt-call"]
_CELL = ".subckt CELL A Y\n.ends\n"
_OTHER = ".subckt OTHER A Y\n.ends\n"
_X1 = "X1 in mid CELL"
_X2 = "X2 mid out CELL"
_X3 = "X3 in out CELL"


def _top(*calls: str) -> str:
    return ".subckt top in mid out\n" + "".join(f"{c}\n" for c in calls) + ".ends\n"


_PAIR = _CELL + _top(_X1, _X2)
#: ``_PAIR`` with the two instances behind a one-instance wrapper.
_WRAPPED = (
    _CELL + f".subckt blk in mid out\n{_X1}\n{_X2}\n.ends\n" + _top("XB in mid out blk")
)


def _lvs(
    tmp_path: Path,
    layout: str,
    reference: str,
    options: dict[str, Any],
    form: str = "plain-element",
) -> dict[str, Any]:
    (tmp_path / "layout.spice").write_text(layout)
    (tmp_path / "reference.spice").write_text(reference)
    request: dict[str, Any] = {
        "layout": {"netlist": str(tmp_path / "layout.spice"), "top": "top"},
        "reference": {
            "netlist": str(tmp_path / "reference.spice"),
            "top": "top",
            "form": form,
        },
        "options": options,
    }
    if form == "subckt-call":
        request["layout"]["deck"] = "sky130"
    report = run_lvs(json.dumps(request))
    base._assert_lvs_report_conforms(report)
    return report


@pytest.mark.parametrize("form", _FORMS)
@pytest.mark.parametrize("options", [{}, _BOTH], ids=["hierarchical", "both-flat"])
def test_an_extra_reference_instance_is_reported(tmp_path, form, options):
    """The issue's fixture: ``X3`` only in the reference. Both flags give the
    verdict and the one topology error the hierarchy-preserving run gives."""
    report = _lvs(tmp_path, _PAIR, _CELL + _top(_X1, _X2, _X3), options, form)

    assert report["status"] == "mismatch"
    assert report["category_error_counts"] == {"topology": 1}


@pytest.mark.parametrize("form", _FORMS)
def test_matching_black_boxes_still_match(tmp_path, form):
    report = _lvs(tmp_path, _PAIR, _PAIR, _BOTH, form)

    assert report["status"] == "match", report["mismatches"]
    assert report["error_count"] == 0


@pytest.mark.parametrize(
    ("layout", "reference"),
    [
        (_CELL + _top(_X1, _X2, _X3), _PAIR),
        (_PAIR, _CELL + _top(_X1, "X2 in out CELL")),
        (_PAIR, _CELL + _OTHER + _top(_X1, _X2, "X3 in out OTHER")),
        (_PAIR, _top()),
        (_CELL + _top(), _PAIR),
    ],
    ids=[
        "extra-layout-instance",
        "miswired",
        "cell-type-only-in-reference",
        "cell-type-only-in-layout",
        "layout-declares-but-never-calls",
    ],
)
def test_other_black_box_differences_are_reported(tmp_path, layout, reference):
    report = _lvs(tmp_path, layout, reference, _BOTH)

    assert report["status"] == "mismatch"
    assert report["error_count"] > 0


def test_the_hierarchy_around_the_black_boxes_is_still_flattened(tmp_path):
    report = _lvs(tmp_path, _WRAPPED, _PAIR, _BOTH)

    assert report["status"] == "match", report["mismatches"]
    (flattened,) = [
        m for m in report["mismatches"] if m["category"] == "topology.flattened"
    ]
    assert flattened["side"] == "layout"
    assert "kept un-flattened: CELL" in flattened["description"]


def test_a_wire_cut_inside_a_layout_wrapper_is_an_open_pin(tmp_path):
    """``in`` reaches the wrapper's pin and nothing inside it. The black boxes
    stay, so the #9246 exemption for pins a flatten bares does not apply."""
    layout = (
        _CELL
        + ".subckt blk a b c\nX1 n1 b CELL\nX2 b c CELL\n.ends\n"
        + _top("XB in mid out blk")
    )

    report = _lvs(tmp_path, layout, _PAIR, _BOTH)

    assert report["status"] == "mismatch"
    assert report["category_error_counts"] == {"pin.open": 1}


@pytest.mark.parametrize("keep", [["CELL"], ["NOMATCH"]], ids=["named", "unnamed"])
@pytest.mark.parametrize(
    ("reference", "status"),
    [
        (_PAIR, "match"),
        (_CELL + _top(_X1, _X2, _X3), "mismatch"),
        (_CELL + _OTHER + _top(_X1, _X2, "X3 in out OTHER"), "mismatch"),
    ],
    ids=["matching", "extra-instance", "extra-cell-type"],
)
def test_a_keep_list_keeps_the_black_box_stubs_too(tmp_path, keep, reference, status):
    """A list that leaves a black box's stub out would flatten it away, so the
    stubs are kept whatever the list names."""
    options = {"flatten_layout": True, "flatten_reference": keep}

    report = _lvs(tmp_path, _PAIR, reference, options)

    assert report["status"] == status, report["mismatches"]


def test_a_glob_character_in_a_cell_name_is_literal(tmp_path):
    """A kept name is matched as written, not as an ``fnmatch`` pattern."""
    text = ".subckt CELL[1] A Y\n.ends\n" + _top("X1 in mid CELL[1]")
    extra = ".subckt CELL[1] A Y\n.ends\n" + _top(
        "X1 in mid CELL[1]", "X2 mid out CELL[1]"
    )

    assert _lvs(tmp_path, text, text, _BOTH)["status"] == "match"
    assert _lvs(tmp_path, text, extra, _BOTH)["status"] == "mismatch"


# --------------------------------------------------------------------------- #
# The two keep-lists
# --------------------------------------------------------------------------- #


def _netlist(text: str, tmp_path: Path, name: str) -> kdb.Netlist:
    path = tmp_path / name
    path.write_text(text)
    netlist = kdb.Netlist()
    netlist.read(str(path), kdb.NetlistSpiceReader())
    return netlist


def _opts(
    flatten_reference: bool | list[str] = True,
    *,
    flatten_layout: bool = True,
    supply_nets: tuple[str, ...] = (),
) -> SimpleNamespace:
    """The run options the two keep-lists read."""
    return SimpleNamespace(
        flatten_layout=flatten_layout,
        flatten_reference=flatten_reference,
        supply_nets=list(supply_nets),
    )


@pytest.mark.parametrize(
    ("reference_spec", "opts"),
    [
        ({}, _opts(False)),
        ({}, _opts([])),
        ({}, _opts(flatten_layout=False)),
        ({"form": "gate-level-verilog"}, _opts()),
        ({"form": "subckt-call", "gate_level_verilog": "block.v"}, _opts()),
    ],
    ids=[
        "reference-not-flattened",
        "empty-list",
        "layout-not-flattened",
        "gate-level",
        "composite",
    ],
)
def test_no_black_box_is_kept_without_both_flattens_of_a_spice_reference(
    tmp_path, reference_spec, opts
):
    netlist = _netlist(_PAIR, tmp_path, "layout.spice")

    assert layout_black_boxes(netlist, "top", reference_spec, opts) is None
    assert (
        reference_flatten(reference_spec, netlist, netlist, {"CELL"}, opts)
        == opts.flatten_reference
    )


def test_a_feed_through_is_not_a_black_box(tmp_path):
    """Its net has to join its callers' nets, so it is flattened as before."""
    netlist = _netlist(
        ".subckt FT A A\n.ends\n" + _CELL + _top("X1 in mid FT", _X2),
        tmp_path,
        "layout.spice",
    )

    assert layout_black_boxes(netlist, "top", {}, _opts()) == ["CELL"]


@pytest.mark.parametrize(
    ("layout", "keep"),
    [
        # A rail-only stub needs a layout call; a rail label alone can leave
        # an uncalled circuit behind. The called one also makes the layout one
        # with black boxes, so the signal cells it lacks are kept.
        (_top("X1 VDD VSS FILL"), ["CELL", "FILL", "SIG"]),
        (_top(), True),
        # Absent altogether from a layout with black boxes: a signal cell is
        # missing, a rail-only one is a physical-only cell and is flattened.
        (_CELL + _top(_X1), ["CELL", "SIG"]),
    ],
    ids=["instantiated", "declared-only", "absent"],
)
def test_which_rail_only_stubs_are_kept(tmp_path, layout, keep):
    fill = ".subckt FILL VDD VSS\n.ends\n"
    layout_netlist = _netlist(
        ("" if "CELL" in layout else fill) + layout, tmp_path, "layout.spice"
    )
    reference = _netlist(
        fill
        + _CELL
        + ".subckt SIG A Y\n.ends\n"
        + _top("X1 VDD VSS FILL", _X1, "X2 mid out SIG"),
        tmp_path,
        "reference.spice",
    )
    names = {circuit.name.upper() for circuit in layout_netlist.each_circuit()}

    result = reference_flatten({}, reference, layout_netlist, names, _opts())

    assert (result if result is True else sorted(result)) == keep


def test_a_declared_supply_net_counts_as_a_rail(tmp_path):
    """``options.supply_nets`` extends the rail names, so a stub with only
    those pins also needs a layout call."""
    stub = ".subckt TAP VPB VNB\n.ends\n"
    layout = _netlist(stub + _top(), tmp_path, "layout.spice")
    reference = _netlist(stub + _top("X1 VPB VNB TAP"), tmp_path, "reference.spice")
    names = {"TAP", "TOP"}
    rails = _opts(supply_nets=("VPB", "VNB"))

    assert reference_flatten({}, reference, layout, names, _opts()) == ["TAP"]
    assert reference_flatten({}, reference, layout, names, rails) is True
