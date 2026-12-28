"""Physical-only wells inside hard macros on the merged GDS (issue #10203).

``physical_only_well_overlap`` is a geometric check on the merged layout:
every tap, end-cap and filler instance's transformed N-well against each
``request.macros[]`` footprint. These tests build small layouts by hand so
the transform handling (a mirrored or rotated placement), the positive-area
test and the missing-evidence paths are each exercised on their own; the
live regression is ``tests/test_place_and_route_row_cut_halo_live.py``.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from klayout_tools.place_and_route_cell_libraries import _FILLER_CELLS, _TAPCELL_CELLS
from klayout_tools.place_and_route_well_overlap import (
    MAX_REPORTED_OVERLAPS,
    inserted_physical_only_masters,
    merged_gds_well_overlap,
    physical_only_well_overlap,
    well_overlap_warnings,
)

_DBU = 0.0005
_TOP = "top"
_ENDCAP_CELL = "gf180mcu_fd_sc_mcu9t5v0__endcap"
#: The end cap's N-well and cell as its LEF draws them (um).
_ENDCAP_WELL = (-2.93, 2.265, 1.55, 5.47)
_ENDCAP_SIZE = (1.12, 5.04)
_TAPCELL, _ENDCAP, _ = _TAPCELL_CELLS["gf180mcu_fd_sc_mcu9t5v0"]
_GES = "gf180mcuD"
_SKIPPED = {"layer": [21, 0], "count": 0, "overlaps": []}


def _dbu(value: float) -> int:
    return round(value / _DBU)


def _macro(**overrides) -> dict:
    """A 22.4 x 25.2 um macro at (100, 80) in R0: the validated
    ``request.macros[]`` entry shape the merge receives."""
    return {
        "instance": "u_analog",
        "cell_name": "analog_block",
        "x_um": 100.0,
        "y_um": 80.0,
        "orientation": "R0",
        "width_um": 22.4,
        "height_um": 25.2,
        "gds": None,
        **overrides,
    }


class _Layout:
    """A merged-layout stand-in: an end-cap cell with the real N-well, an
    empty macro cell and whatever other masters a test asks for."""

    def __init__(self, *, masters: dict[str, tuple] | None = None, nwell: bool = True):
        self.layout = kdb.Layout()
        self.layout.dbu = _DBU
        self.layer = self.layout.layer(21, 0) if nwell else None
        self.endcap = self.layout.create_cell(_ENDCAP_CELL)
        if nwell:
            self.endcap.shapes(self.layer).insert(kdb.Box(*map(_dbu, _ENDCAP_WELL)))
        self.layout.create_cell("analog_block")
        for name, box in (masters or {}).items():
            cell = self.layout.create_cell(name)
            if box is not None and nwell:
                cell.shapes(self.layer).insert(kdb.Box(*map(_dbu, box)))
        self.top = self.layout.create_cell(_TOP)

    def place(self, cell_name: str, x: float, y: float, orient=kdb.Trans.R0):
        """Instantiate ``cell_name`` with its origin at ``(x, y)`` um in
        ``orient`` -- a KLayout transform, so a test states exactly where
        the cell frame lands."""
        trans = kdb.Trans(orient, kdb.Vector(_dbu(x), _dbu(y)))
        return self.top.insert(
            kdb.CellInstArray(self.layout.cell(cell_name).cell_index(), trans)
        )

    def _endcap(self, x: float, y: float, orient, *, edge: str):
        """The end cap at a cut row end: ``edge="left"`` ends its cell box
        at ``x`` (the row piece left of a macro), ``edge="right"`` starts
        it at ``x``; the cell box's bottom is ``y`` in both, as OpenROAD
        places it. The cell frame's (0..w, 0..h) box maps under ``orient``
        to ``x0..x1``, ``y0..y1`` around the origin."""
        width, height = _ENDCAP_SIZE
        mirrored_x = orient in (kdb.Trans.R180, kdb.Trans.M90)
        flipped_y = orient in (kdb.Trans.R180, kdb.Trans.M0)
        x0, x1 = (-width, 0.0) if mirrored_x else (0.0, width)
        y0 = -height if flipped_y else 0.0
        ox = x - (x1 if edge == "left" else x0)
        return self.place(_ENDCAP_CELL, ox, y - y0, orient)

    def left_endcap(self, row_end_x: float, row_y: float, orient=kdb.Trans.R180):
        return self._endcap(row_end_x, row_y, orient, edge="left")

    def right_endcap(self, row_start_x: float, row_y: float, orient=kdb.Trans.R0):
        return self._endcap(row_start_x, row_y, orient, edge="right")

    def check(self, macros: list[dict] | None = None, masters=(_ENDCAP_CELL,)) -> dict:
        return physical_only_well_overlap(
            kdb,
            layout=self.layout,
            top_cell=self.top,
            variant=_GES,
            macros=[_macro()] if macros is None else macros,
            physical_only_masters=masters,
        )


# --------------------------------------------------------------------------- #
# The geometry
# --------------------------------------------------------------------------- #


def test_rotated_left_endcap_at_the_old_clearance_overlaps_the_macro():
    """The issue's geometry: OpenROAD puts the end cap of a row that ends
    left of a macro in ``S`` (R180), which turns the cell's 2.93 um left
    overhang toward the macro. At the 2 um default the row ends 2.24 um
    out and the well stands 0.69 um inside the outline."""
    layout = _Layout()
    layout.left_endcap(100.0 - 2.24, 85.68)

    report = layout.check()

    assert report == {
        "status": "overlap",
        "reason": None,
        "layer": [21, 0],
        "count": 1,
        "overlaps": [
            {
                "macro": "u_analog",
                "cell": "analog_block",
                "master": _ENDCAP_CELL,
                "overlap_um2": pytest.approx(0.69 * 3.205, abs=1e-3),
                "bbox_um": pytest.approx([100.0, 85.25, 100.69, 88.455]),
            }
        ],
    }


def test_unrotated_right_endcap_at_the_old_clearance_overlaps_too():
    """The rows right of the macro end-start in ``N``: the cell keeps its
    overhang on the left, i.e. toward the macro's right edge."""
    layout = _Layout()
    layout.right_endcap(122.4 + 2.24, 85.68)

    report = layout.check()

    assert report["status"] == "overlap"
    (overlap,) = report["overlaps"]
    assert overlap["bbox_um"] == pytest.approx([121.71, 87.945, 122.4, 91.15])


@pytest.mark.parametrize(
    "place",
    [
        # 4.48 um out: the cut the default halo produces -- clear.
        lambda layout: layout.left_endcap(100.0 - 4.48, 85.68),
        # The mirrored (``FS``) end cap: its overhang points away.
        lambda layout: layout.right_endcap(122.4 + 2.24, 80.64, kdb.Trans.M90),
        # The rotated end cap at the macro's x, but one row above its top.
        lambda layout: layout.left_endcap(100.0 - 2.24, 105.2 + 5.04),
    ],
    ids=["default_halo", "mirrored_endcap", "above_the_macro"],
)
def test_clear_placements_report_no_overlap(place):
    layout = _Layout()
    place(layout)

    assert layout.check() == {"status": "clear", "reason": None, **_SKIPPED}


def test_touching_well_edge_is_not_an_overlap():
    """Positive area only: a well ending exactly on the outline does not
    reach inside it."""
    layout = _Layout(masters={"my_tap": (-2.0, 0.0, -1.0, 1.0)})
    layout.place("my_tap", 101.0, 90.0)

    assert layout.check(masters=("my_tap",))["status"] == "clear"


def test_rotated_macro_is_measured_by_its_placed_outline():
    """``R90`` swaps the LEF size: the footprint is 25.2 um wide and 22.4
    um tall, so a well at y 103.5..104.5 is inside the R0 outline (top at
    105.2) and outside the rotated one (top at 102.4)."""
    layout = _Layout(masters={"my_tap": (-0.7, 0.0, 0.3, 1.0)})
    layout.place("my_tap", 100.0, 103.5)

    assert layout.check(masters=("my_tap",))["status"] == "overlap"
    rotated = layout.check([_macro(orientation="R90")], masters=("my_tap",))
    assert rotated["status"] == "clear"


def test_every_macro_footprint_is_checked_and_every_overlap_counted():
    layout = _Layout()
    layout.left_endcap(100.0 - 2.24, 85.68)
    layout.left_endcap(100.0 - 2.24, 90.72)
    layout.left_endcap(200.0 - 2.24, 10.08)

    report = layout.check([_macro(), _macro(instance="u_far", x_um=200.0, y_um=10.08)])

    assert report["count"] == 3
    assert sorted(o["macro"] for o in report["overlaps"]) == [
        "u_analog",
        "u_analog",
        "u_far",
    ]


def test_reported_overlaps_are_capped_but_count_is_not():
    layout = _Layout(masters={"my_tap": (-0.7, 0.0, 0.3, 1.0)})
    for index in range(MAX_REPORTED_OVERLAPS + 8):
        layout.place("my_tap", 100.0, 80.0 + index)

    report = layout.check([_macro(height_um=60.0)], masters=("my_tap",))

    assert report["count"] == MAX_REPORTED_OVERLAPS + 8
    assert len(report["overlaps"]) == MAX_REPORTED_OVERLAPS
    # A count beyond the cap is a lower bound, and the warning says so.
    (warning,) = well_overlap_warnings(report)
    assert warning.startswith(
        f"physical-only well overlap (issue #10203): at least {MAX_REPORTED_OVERLAPS} "
        "my_tap instances beside macro 'u_analog'"
    )


# --------------------------------------------------------------------------- #
# Missing evidence is skipped, never clean
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "macros, masters, nwell, reason",
    [
        ([], (), True, "no request.macros[] entry with a LEF SIZE"),
        (
            [_macro(width_um=None, height_um=None)],
            (),
            True,
            "no request.macros[] entry with a LEF SIZE",
        ),
        (None, (), True, "the run inserted no physical-only cells"),
        (None, ("no_such_master",), True, "no physical-only master draws Nwell"),
        (None, ("analog_block",), True, "no physical-only master draws Nwell"),
        (None, (_ENDCAP_CELL,), False, "the merged GDS has no Nwell 21/0 layer"),
    ],
)
def test_nothing_to_measure_is_skipped_with_a_reason(macros, masters, nwell, reason):
    """No macro, no SIZE, no physical-only master, an abstract cell with no
    well, or a GDS without the Nwell layer: each is a named skip."""
    layout = _Layout(nwell=nwell)
    layout.left_endcap(100.0 - 2.24, 85.68)

    report = layout.check(None if macros is None else list(macros), masters=masters)

    assert report == {"status": "skipped", "reason": reason, **_SKIPPED}


def test_another_pdk_family_is_a_no_op():
    layout = _Layout()
    layout.left_endcap(100.0 - 2.24, 85.68)
    report = physical_only_well_overlap(
        kdb,
        layout=layout.layout,
        top_cell=layout.top,
        variant="sky130A",
        macros=[_macro()],
        physical_only_masters=(_ENDCAP_CELL,),
    )

    assert report == {
        "status": "skipped",
        "reason": "PDK family of 'sky130A' is not gf180mcu",
        **_SKIPPED,
    }


# --------------------------------------------------------------------------- #
# The warnings
# --------------------------------------------------------------------------- #


def test_one_warning_per_macro_and_master_naming_counts_and_extent():
    layout = _Layout(masters={"my_tap": (-0.7, 0.0, 0.3, 1.0)})
    layout.place("my_tap", 100.0, 90.0)
    layout.place("my_tap", 100.0, 91.0)
    layout.left_endcap(100.0 - 2.24, 85.68)
    layout.left_endcap(200.0 - 2.24, 10.08)

    warnings = well_overlap_warnings(
        layout.check(
            [_macro(), _macro(instance="u_far", x_um=200.0, y_um=10.08)],
            masters=("my_tap", _ENDCAP_CELL),
        )
    )

    assert len(warnings) == 3
    assert warnings[0] == (
        "physical-only well overlap (issue #10203): 2 my_tap instances beside "
        "macro 'u_analog' (analog_block) draw N-well 21/0 inside the macro "
        "outline (one over x 100.0..100.3, y 90.0..91.0 um), which klt drc "
        "--deck gf180mcu reports as nwell.space.1 or nwell.enclosing.comp.1 "
        "where the macro has wells or diffusion there; "
        "route_drc_violation_count covers signal routing only -- raise "
        "library.tapcell.row_cut_halo (power.row_cut_halo_um names what this "
        "run applied) and run klt drc --deck gf180mcu on gds_path for the "
        "verdict"
    )
    assert warnings[1].startswith(
        f"physical-only well overlap (issue #10203): {_ENDCAP_CELL} instance "
        "beside macro 'u_analog' (analog_block) draws N-well"
    )
    assert warnings[2].startswith(
        f"physical-only well overlap (issue #10203): {_ENDCAP_CELL} instance "
        "beside macro 'u_far'"
    )


@pytest.mark.parametrize(
    "block",
    [
        None,
        {"status": "clear", "overlaps": []},
        {"status": "skipped", "reason": "x", "overlaps": []},
    ],
)
def test_no_warning_without_an_overlap(block):
    assert well_overlap_warnings(block) == []


# --------------------------------------------------------------------------- #
# Which masters the merge is asked about
# --------------------------------------------------------------------------- #


def test_powered_run_hands_the_merge_tap_endcap_and_fillers():
    masters = inserted_physical_only_masters(
        "gf180mcu_fd_sc_mcu9t5v0", None, {"straps": []}
    )
    assert masters[:2] == [_TAPCELL, _ENDCAP]
    assert "gf180mcu_fd_sc_mcu9t5v0__fill_1" in masters


def test_powerless_run_hands_over_only_the_row_rail_fillers():
    """Without ``request.power`` only the sky130 row-rail fallback inserts
    physical-only cells (fillers); gf180mcu is not covered by it."""
    sky = inserted_physical_only_masters("sky130_fd_sc_hd", None, None)
    assert sky == list(_FILLER_CELLS["sky130_fd_sc_hd"])
    assert inserted_physical_only_masters("gf180mcu_fd_sc_mcu9t5v0", None, None) == []


# --------------------------------------------------------------------------- #
# The merged GDS, read back
# --------------------------------------------------------------------------- #


def _merged(layout: _Layout, tmp_path, name: str = _TOP) -> str:
    path = str(tmp_path / "merged.gds")
    layout.layout.write(path)
    return path


def test_merged_gds_is_read_back_and_checked(tmp_path):
    """The response path: the merged GDS as written, read back and checked
    for the run's own physical-only masters."""
    layout = _Layout()
    layout.left_endcap(100.0 - 2.24, 85.68)

    report = merged_gds_well_overlap(
        _merged(layout, tmp_path),
        _TOP,
        {"variant": _GES},
        [_macro()],
        "gf180mcu_fd_sc_mcu9t5v0",
        None,
        {"straps": []},
    )

    assert report["status"] == "overlap"
    assert report["count"] == 1
    assert report["overlaps"][0]["master"] == _ENDCAP_CELL


def test_merged_gds_without_the_top_cell_is_skipped(tmp_path):
    report = merged_gds_well_overlap(
        _merged(_Layout(), tmp_path),
        "no_such_top",
        {"variant": _GES},
        [_macro()],
        "gf180mcu_fd_sc_mcu9t5v0",
        None,
        {"straps": []},
    )

    assert report == {
        "status": "skipped",
        "reason": "the merged GDS has no top cell 'no_such_top'",
        **_SKIPPED,
    }
