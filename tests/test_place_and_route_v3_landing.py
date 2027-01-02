"""Tests for the ASAP7 ``V3.M4.AUX.2`` landing check (issue #12601).

An M3 -> M5 stack whose M4 pad is taller than its V3 cut fails the packaged
deck's ``V3.M4.AUX.2`` before and after the merge's repairs, and the repair
reports alone read ``repaired``. This file holds the tiers that need no
binary and no install, on generated geometry:

- the check itself: what counts as a cut and as an edge, the marker cap,
  and the layers it reads;
- the check inside the grid repair's report: that the band leaves the count
  as it found it, that a clean landing stays protected, and the skip shape;
- the response warning.

``test_place_and_route_v3_landing_from_def.py`` drives the same geometry
through ``klt place-and-route --from-def`` and runs the packaged deck on
the GDS it writes.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from klayout_tools.cli.place_and_route_from_def_text import _print_v3_landing_check
from klayout_tools.place_and_route_v3_landing import (
    check_v3_landings,
    v3_landing_report,
    v3_landing_warnings,
)
from klayout_tools.place_and_route_warnings import merge_warnings
from test_place_and_route_m4_grid import LEF_TO_GDS, M4, V3, _Builder, _nm


def _check(b: _Builder) -> dict:
    return check_v3_landings(
        kdb, layout=b.layout, top_cell=b.top, lef_to_gds=LEF_TO_GDS
    )


def _stack(b: _Builder, x: int, *, pad: tuple[int, int] | None) -> None:
    """A V3 on the 1056-1080 nm track at ``x`` with the two via pads, and
    the stack pad over y ``pad`` when there is one."""
    b.box(V3, x + 14, 1056, x + 32, 1080)
    b.box(M4, x + 3, 1056, x + 43, 1080)
    b.box(M4, x, 1056, x + 46, 1080)
    if pad is not None:
        b.box(M4, x, pad[0], x + 46, pad[1])


# --------------------------------------------------------------------------- #
# The check on generated geometry
# --------------------------------------------------------------------------- #


def test_tall_pad_counts_one_cut_and_both_of_its_edges():
    b = _Builder()
    _stack(b, 949, pad=(1045, 1091))
    assert _check(b) == {
        "status": "violations",
        "reason": None,
        "rule": "V3.M4.AUX.2",
        "cuts": 1,
        "edges": 2,
        "markers": [{"box_um": [0.963, 1.056, 0.981, 1.08]}],
        "markers_truncated": False,
    }


def test_single_edge_pad_counts_one_cut_and_one_edge():
    """The pad shares the cut's lower edge, so only the upper one is inside
    the M4: still one affected cut."""
    b = _Builder()
    _stack(b, 949, pad=(1056, 1128))
    report = _check(b)
    assert (report["status"], report["cuts"], report["edges"]) == ("violations", 1, 1)


def test_landing_exactly_as_high_as_the_cut_is_clean():
    b = _Builder()
    _stack(b, 949, pad=None)
    assert _check(b) == v3_landing_report("clean")


def test_cut_that_only_touches_m4_is_not_measured():
    """The deck takes ``v3.overlapping(m4)``: a cut beside an M4 edge, or
    over no M4 at all, is outside the rule."""
    b = _Builder()
    b.box(M4, 0, 1056, 300, 1128)
    b.box(V3, 100, 1032, 118, 1056)
    b.box(V3, 600, 1056, 618, 1080)
    assert _check(b) == v3_landing_report("clean")


def test_touching_cuts_are_one_cut_with_the_fragments_the_deck_marks():
    """Two abutting V3 rectangles merge into one polygon, as every Region
    the deck reads does: one cut, its two long horizontal edges."""
    b = _Builder()
    b.box(M4, 0, 1032, 300, 1104)
    b.box(V3, 100, 1056, 118, 1080)
    b.box(V3, 118, 1056, 136, 1080)
    report = _check(b)
    assert (report["cuts"], report["edges"]) == (1, 2)
    assert report["markers"] == [{"box_um": [0.1, 1.056, 0.136, 1.08]}]


def test_edge_partly_on_the_m4_outline_counts_its_uncovered_part():
    """A notch puts half of the cut's upper edge on the M4 outline: the
    deck subtracts edge fragments, so the other half is one marker and the
    lower edge, on the outline, is none."""
    b = _Builder()
    b.box(M4, 0, 1056, 300, 1080)
    b.box(M4, 0, 1080, 109, 1128)
    b.box(V3, 100, 1056, 118, 1080)
    report = _check(b)
    assert (report["cuts"], report["edges"]) == (1, 1)


def test_markers_are_sorted_and_capped_while_the_counts_stay_full():
    b = _Builder()
    for i in reversed(range(203)):
        _stack(b, i * 200, pad=(1045, 1091))
    report = _check(b)
    assert (report["cuts"], report["edges"]) == (203, 406)
    assert report["markers_truncated"] is True
    assert len(report["markers"]) == 200
    lefts = [marker["box_um"][0] for marker in report["markers"]]
    assert lefts == [round((i * 200 + 14) / 1000.0, 6) for i in range(200)]


def test_v3_is_found_on_its_default_layer_when_the_map_omits_it():
    b = _Builder()
    _stack(b, 949, pad=(1045, 1091))
    report = check_v3_landings(
        kdb, layout=b.layout, top_cell=b.top, lef_to_gds={"M4": M4}
    )
    assert report["cuts"] == 1


@pytest.mark.parametrize("missing", [M4, V3])
def test_layout_without_one_of_the_layers_is_clean(missing):
    b = _Builder()
    b.box(V3 if missing == M4 else M4, 0, 1056, 300, 1080)
    assert _check(b) == v3_landing_report("clean")
    assert check_v3_landings(
        kdb, layout=b.layout, top_cell=b.top, lef_to_gds={}
    ) == v3_landing_report("clean")


# --------------------------------------------------------------------------- #
# The check inside the grid repair's report
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("pad", "grid", "edges", "merged_m4"),
    [
        # 46 x 46 off the grid: banded to 72 nm, both V3 edges still inside.
        ((1045, 1091), ("repaired", 1, 1, 0), 2, (1032, 1104)),
        # Already an on-grid 72 nm pad: no target, one V3 edge inside.
        ((1056, 1128), ("clean", 0, 0, 0), 1, (1056, 1128)),
    ],
)
def test_grid_repair_leaves_the_count_it_found_and_reports_it(
    pad, grid, edges, merged_m4
):
    """The band neither creates the violation nor clears it (2 -> 2 edges
    on the tall pad), the grid counts keep describing the M4 families
    alone, and the residual is in ``v3_landing_check`` either way."""
    b = _Builder()
    _stack(b, 949, pad=pad)
    before = _check(b)
    report = b.run()
    assert (
        report["status"],
        report["targets"],
        report["repaired"],
        report["left"],
    ) == grid
    assert report["targets"] == report["repaired"] + report["left"]
    assert report["v3_landing_check"] == before == _check(b)
    assert (before["cuts"], before["edges"]) == (1, edges)
    assert b.merged(M4) == [
        kdb.Box(_nm(949), _nm(merged_m4[0]), _nm(995), _nm(merged_m4[1]))
    ]
    assert b.merged(V3) == [kdb.Box(_nm(963), _nm(1056), _nm(981), _nm(1080))]


def test_clean_landing_on_an_off_grid_wire_stays_protected():
    """The protection the check must not replace: a wire whose V3 edges
    coincide with its own is left rather than banded into a violation, so
    ``left`` counts it and the check still reads clean."""
    b = _Builder()
    b.reporter_shapes(own_v3=True)
    report = b.run()
    assert (report["targets"], report["repaired"], report["left"]) == (2, 1, 1)
    assert report["v3_landing_check"] == v3_landing_report("clean")


def test_skipped_pass_reports_a_skipped_check_with_its_reason():
    b = _Builder()
    _stack(b, 949, pad=(1045, 1091))
    reason = "PDK family of 'sky130A' is not ASAP7; no-op"
    assert b.run(variant="sky130A")["v3_landing_check"] == v3_landing_report(
        "skipped", reason
    )
    # Nothing was drawn or measured off ASAP7.
    assert b.merged(M4) == [kdb.Box(_nm(949), _nm(1045), _nm(995), _nm(1091))]


def test_warning_names_the_rule_and_the_counts_once():
    assert v3_landing_warnings(None) == []
    assert v3_landing_warnings({"status": "skipped"}) == []
    assert v3_landing_warnings({"v3_landing_check": v3_landing_report("clean")}) == []
    one = {**v3_landing_report("violations"), "cuts": 1, "edges": 1}
    (warning,) = v3_landing_warnings({"v3_landing_check": one})
    assert warning.startswith(
        "1 V3 cut fails V3.M4.AUX.2 in the merged GDS (1 marker from"
    )
    many = {**v3_landing_report("violations"), "cuts": 510, "edges": 1020}
    (warning,) = v3_landing_warnings({"v3_landing_check": many})
    assert warning.startswith(
        "510 V3 cuts fail V3.M4.AUX.2 in the merged GDS (1020 markers from"
    )
    assert "m4_grid_repair.v3_landing_check" in warning


def test_merge_reports_the_landing_and_an_empty_macro_master_together():
    """The landing entry and the missing-macro-view entry (issue #12594)
    are independent: one merge can carry both, and neither needs the other."""
    check = {**v3_landing_report("violations"), "cuts": 1, "edges": 2}
    landing = {"m4_grid_repair": {"v3_landing_check": check}}
    macro = {"lef_only_macros": ["BLOCKX"]}
    (landing_entry,) = merge_warnings(landing)
    (macro_entry,) = merge_warnings(macro)
    assert "V3.M4.AUX.2" in landing_entry
    assert "'BLOCKX' is missing its GDS view" in macro_entry
    assert merge_warnings({**landing, **macro}) == [landing_entry, macro_entry]
    assert merge_warnings({}) == []


def test_text_rendering_prints_nothing_for_a_report_without_the_check(capsys):
    """A merge that reported no ``m4_grid_repair``, or one from before the
    check existed, gets no line rather than a made-up status."""
    _print_v3_landing_check(None)
    _print_v3_landing_check({"status": "skipped", "reason": "stubbed merge"})
    assert capsys.readouterr().out == ""
    _print_v3_landing_check({"v3_landing_check": v3_landing_report("clean")})
    assert capsys.readouterr().out == (
        "m4_grid_repair.v3_landing_check: clean, rule=V3.M4.AUX.2, cuts=0, edges=0\n"
    )
