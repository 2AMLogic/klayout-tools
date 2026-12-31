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
from klayout_tools.lvs import _reachable_circuits, run_lvs
from klayout_tools.lvs_flatten import _spice_stub_keep, layout_keep
from klayout_tools.lvs_layout_stage import _stack_normalise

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


def test_both_flattens_compare_black_boxes_inside_the_selected_top(tmp_path):
    wrapper = ".subckt outer A B C\nXT A B C top\n"
    layout = _PAIR + wrapper + ".ends\n"
    # The extra CELL in the reference's outer wrapper is outside the comparison.
    outer = wrapper + "Xextra A C CELL\n.ends\n"
    assert _lvs(tmp_path, layout, _PAIR + outer, _BOTH)["status"] == "match"

    extra_inside = _CELL + _top(_X1, _X2, _X3) + outer
    assert _lvs(tmp_path, layout, extra_inside, _BOTH)["status"] == "mismatch"


def test_a_user_glob_can_keep_a_reference_wrapper_alongside_a_black_box(tmp_path):
    options = {"flatten_layout": True, "flatten_reference": ["bL*"]}

    assert _lvs(tmp_path, _PAIR, _WRAPPED, _BOTH)["status"] == "match"
    assert _lvs(tmp_path, _PAIR, _WRAPPED, options)["status"] == "mismatch"


def test_a_flattened_wrapper_and_a_missing_cell_have_distinct_spice_names(tmp_path):
    """KLayout distinguishes MAß from MASS. Python uppercases both to MASS."""
    layout = _WRAPPED.replace(".subckt blk", '.subckt "Maß"').replace(
        "out blk", "out Maß"
    )
    reference = _CELL + ".subckt MASS A Y\n.ends\n" + _top(_X1, _X2, "X3 in out MASS")

    assert _lvs(tmp_path, layout, _PAIR, _BOTH)["status"] == "match"
    report = _lvs(tmp_path, layout, reference, _BOTH)

    assert report["status"] == "mismatch"
    assert report["category_error_counts"].get("topology", 0) > 0


@pytest.mark.parametrize("keep", [True, ["NOMATCH"]], ids=["automatic", "keep-list"])
@pytest.mark.parametrize("form", _FORMS)
def test_an_uncalled_layout_caller_cannot_hide_a_missing_cell(tmp_path, form, keep):
    """``OTHER`` is called only outside ``top``, so the layout flatten removes
    it. That is not a cell the selected hierarchy inlined."""
    layout = _CELL + _OTHER + _top(_X1)
    reference = _CELL + _OTHER + _top(_X1, "X2 in out OTHER")
    unused = ".subckt UNUSED a b\nXo a b OTHER\n.ends\n"
    options = {"flatten_layout": True, "flatten_reference": keep}

    for text in (layout, layout + unused):
        report = _lvs(tmp_path, text, reference, options, form)

        assert report["status"] == "mismatch", report["mismatches"]
        assert report["category_error_counts"].get("topology", 0) > 0


def test_an_uncalled_layout_caller_cannot_hide_a_cell_from_the_deferred_flatten(
    tmp_path,
):
    """``options.normalize_stacks`` flattens in ``_stack_normalise`` instead."""
    unused = ".subckt UNUSED a b\nXo a b OTHER\n.ends\n"
    layout = _netlist(_CELL + _OTHER + _top(_X1) + unused, tmp_path, "layout.spice")
    reference = _netlist(
        _CELL + _OTHER + _top(_X1, "X2 in out OTHER"), tmp_path, "reference.spice"
    )
    opts = SimpleNamespace(
        normalize_stacks=True, finfet_layout=False, supply_nets=[], **_BOTH
    )
    request = {
        "layout": {"netlist": "layout.spice", "top": "top"},
        "reference": {"top": "top"},
    }

    _stack_normalise((layout, reference), request, opts, [])

    top = reference.circuit_by_name("TOP")
    assert sum(1 for _ in top.each_subcircuit()) == 2


@pytest.mark.parametrize("form", _FORMS)
def test_an_uncalled_feed_through_declaration_keeps_nothing(tmp_path, form):
    """The reference's ``LINK`` joins the two nets it is wired to when inlined,
    whether or not the layout file also declares it."""
    link = ".subckt LINK A A\n.ends\n"
    layout = ".subckt top in out\nR1 in out 1000\n.ends\n"
    reference = link + ".subckt top in out\nXF in n LINK\nR1 n out 1000\n.ends\n"

    for text in (layout, link + layout):
        report = _lvs(tmp_path, text, reference, _BOTH, form)

        assert report["status"] == "match", report["mismatches"]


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


def test_an_unrelated_hierarchy_cannot_supply_the_spice_layout_keep_list(tmp_path):
    unrelated = ".subckt unrelated A Y\nX1 A Y CELL\n.ends\n"
    layout = _netlist(_CELL + unrelated + _top(), tmp_path, "layout.spice")

    assert layout_keep(layout, {}, True, "top") is None
    assert layout_keep(layout, {}, True, "unrelated") == {"CELL"}


def test_a_feed_through_is_not_a_black_box(tmp_path):
    """Its net has to join its callers' nets, so it is flattened as before."""
    netlist = _netlist(
        ".subckt FT A A\n.ends\n" + _CELL + _top("X1 in mid FT", _X2),
        tmp_path,
        "layout.spice",
    )

    assert layout_keep(netlist, {}, True, "top") == {"CELL"}


@pytest.mark.parametrize(
    ("layout", "keep"),
    [
        # A rail-only stub needs a layout call; a rail label alone can leave
        # an uncalled circuit behind. Missing signal cells in a SPICE layout
        # are retained regardless of whether it also calls a fill cell.
        (_top("X1 VDD VSS FILL"), ["CELL", "FILL", "SIG"]),
        (_top(), ["CELL", "SIG"]),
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
    callees = {c.name for c in _reachable_circuits(layout_netlist, "top", "layout")[1:]}

    result = _spice_stub_keep(
        reference,
        layout_netlist,
        callees,
        [],
        layout_flattened=True,
        expected_cells=None,
    )

    assert sorted(result) == keep


def test_a_declared_supply_net_counts_as_a_rail(tmp_path):
    """``options.supply_nets`` extends the rail names, so a stub with only
    those pins also needs a layout call."""
    stub = ".subckt TAP VPB VNB\n.ends\n"
    layout = _netlist(stub + _top(), tmp_path, "layout.spice")
    reference = _netlist(stub + _top("X1 VPB VNB TAP"), tmp_path, "reference.spice")
    assert _spice_stub_keep(
        reference, layout, set(), [], layout_flattened=True, expected_cells=None
    ) == {"TAP"}
    assert (
        _spice_stub_keep(
            reference,
            layout,
            set(),
            ["VPB", "VNB"],
            layout_flattened=True,
            expected_cells=None,
        )
        == set()
    )
