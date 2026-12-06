"""`res_array` column pitch on the layout dbu (issue #9076).

A poly-body unit's column pitch is ``unit length + spacing_um``, and it used
to stay unsnapped: an off-dbu ``spacing_um`` put every column after the first
on a half-dbu offset, ``_insert_boxes`` rounds each edge on its own (ties to
even), and some unit bodies came out 1 dbu long or short with the ports half
a dbu off their pads. The pitch now rounds up to the layout dbu for a
poly-body request the way it already rounded up to the landing grid for a
floored ``metal_level`` (``test_gen_res_array_rm4_grid.py``).

PDK resolution uses a **fabricated** install (mirrors ``test_gen.py``); the
geometry assertions read the written GDS back in integer dbu.
"""

from __future__ import annotations

from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import make_install
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.gen import _res_array_layout, generate
from klayout_tools.gen_res_metal_floors import _res_column_pitch_um

pytestmark = pytest.mark.usefixtures("pdk_isolation")

DBU_UM = 0.001
MARKER, PAD = (66, 13), (67, 20)  # sky130 res_generic_po body mark, li1 end pad
#: 2001 dbu, an odd body length: a column offset on a half-dbu tie then rounds
#: one edge of the body up and the other down.
LENGTH_UM = 2.001
OFF_DBU_SPACINGS_UM = (0.4995, 0.5005, 1.0005)

#: ``metal_level`` geometry floors, as ``_res_array_describe`` forwards them.
_SKY130_MET5 = dict(via_min_w_um=0.8, via_enclosure_min_um=0.31, min_spacing_um=1.6)
_GF180_RM4 = dict(
    via_min_w_um=0.26,
    min_spacing_um=0.46,
    landing_min_um=0.75,
    landing_grid_um=0.005,
)


@pytest.fixture()
def pdk_root(tmp_path):
    """A fabricated open_pdks-layout install of both PDK families."""
    root = tmp_path / "pdk_install"
    make_install(root, "sky130A", assets=())
    make_install(root, "gf180mcuD", assets=())
    return root


def _gen(root, output, variant="sky130A", **params):
    return generate(
        {
            "generator": "res_array",
            "pdk": {"variant": variant, "root": str(root)},
            "params": {
                "length_um": LENGTH_UM,
                "width_um": 2.0,
                "num": 8,
                "dummy": 0,
                # sky130's poly `ongrid` snap moves length_um onto its own
                # grid first and hides an off-dbu pitch.
                "snap": False,
                **params,
            },
            "options": {"output": str(output)},
        }
    )


def _boxes(path, layer):
    """Merged polygons' bounding boxes in integer dbu, ``(x0, y0, x1, y1)``, sorted."""
    layout = kdb.Layout()
    layout.read(str(path))
    region = kdb.Region(layout.top_cell().begin_shapes_rec(layout.find_layer(*layer)))
    return sorted(
        (b.left, b.bottom, b.right, b.top)
        for b in (p.bbox() for p in region.merged().each())
    )


def _body_widths_dbu(path):
    return {x1 - x0 for x0, _, x1, _ in _boxes(path, MARKER)}


def _drawn_gaps_dbu(path):
    """The column-to-column gaps (dbu) actually drawn: from one unit's right
    end pad to the next unit's left end pad, per row."""
    pads = _boxes(path, PAD)
    gaps = set()
    for bottom in {b[1] for b in pads}:
        row = [b for b in pads if b[1] == bottom]
        gaps.update(
            left[0] - right[2]
            for right, left in zip(row[1:-1:2], row[2::2], strict=True)
        )
    return gaps


def _pad_centres_dbu(path):
    return {((x0 + x1) / 2, (y0 + y1) / 2) for x0, y0, x1, y1 in _boxes(path, PAD)}


def _port_centres_dbu(report):
    return {
        (round(p["x_um"] / DBU_UM, 3), round(p["y_um"] / DBU_UM, 3))
        for p in report["ports"]
    }


# --- the pitch function ------------------------------------------------------ #


@pytest.mark.parametrize(
    ("unit_um", "gap_um", "grid_um", "expected"),  # expected: (pitch, realised gap)
    (
        (2.841, 0.4995, 0.0, (3.3405, 0.4995)),  # no grid: unsnapped
        (2.5, 0.505, 0.005, (3.005, 0.505)),  # rm4 landing grid, all on-grid
        (2.5, 0.5035, 0.005, (3.005, 0.505)),  # rm4: only the gap rounds up
        (2.841, 0.5, 0.001, (3.341, 0.5)),  # on-dbu request: exact
        (2.841, 0.0, 0.001, (2.841, 0.0)),
        (2.841, 0.4995, 0.001, (3.341, 0.5)),
        (2.841, 0.5005, 0.001, (3.342, 0.501)),
        (2.8415, 0.5, 0.001, (3.342, 0.5005)),  # off-grid unit length
    ),
)
def test_res_column_pitch_um(unit_um, gap_um, grid_um, expected):
    assert _res_column_pitch_um(unit_um, gap_um, grid_um) == pytest.approx(expected)


@pytest.mark.parametrize("grid_um", (0.001, 0.005))
def test_a_grid_never_shrinks_the_requested_gap_whatever_the_unit_phase(grid_um):
    for unit_um in (2.5, 2.5005, 2.501, 2.7405, 2.8415, 5.5):
        for gap_um in (0.0, 0.2, 0.4995, 0.5, 0.5005, 1.0):
            pitch, drawn = _res_column_pitch_um(unit_um, gap_um, grid_um)
            assert gap_um - 1e-9 <= drawn < gap_um + grid_um
            assert drawn == pytest.approx(pitch - unit_um)
            assert pitch / grid_um == pytest.approx(round(pitch / grid_um))


# --- the layout: which grid, and what must not move -------------------------- #


def test_the_dbu_grid_puts_every_column_on_the_grid_for_an_off_dbu_spacing():
    info = _res_array_layout(LENGTH_UM, 2.0, 0.4995, 8, 2, dbu_um=DBU_UM)
    assert info["pitch_um"] == pytest.approx(3.341)  # 2.841 + 0.4995, rounded up
    assert info["spacing_um"] == pytest.approx(0.5)
    assert info["pitch_grid_um"] == pytest.approx(DBU_UM)
    for cell in info["cells"] + info["dummy_cells"]:
        assert cell["x0_um"] / DBU_UM == pytest.approx(round(cell["x0_um"] / DBU_UM))


def test_without_a_dbu_the_pitch_stays_unsnapped_for_every_other_caller():
    info = _res_array_layout(LENGTH_UM, 2.0, 0.4995, 8, 2)
    assert info["pitch_um"] == pytest.approx(3.3405)
    assert info["spacing_um"] == pytest.approx(0.4995)
    assert info["pitch_grid_um"] == 0.0


def _coordinates(info):
    """Every placed coordinate the layout reports, flattened for an approx compare."""
    return [
        info["pitch_um"],
        info["spacing_um"],
        *(
            v
            for c in info["cells"] + info["dummy_cells"]
            for v in (c["x0_um"], c["y0_um"])
        ),
        *(v for j in info["jumpers"] for v in j["box_um"]),
    ]


@pytest.mark.parametrize("spacing_um", (0.0, 0.5, 0.503))
@pytest.mark.parametrize(
    "floors", ({}, _SKY130_MET5, _GF180_RM4), ids=("poly", "met5", "rm4")
)
def test_an_on_dbu_request_keeps_its_pitch(floors, spacing_um):
    """An on-dbu spacing and length draw the same layout with or without the dbu."""
    args = (2.0, 2.0, spacing_um, 8, 1)
    snapped = _res_array_layout(*args, dbu_um=DBU_UM, **floors)
    unsnapped = _res_array_layout(*args, **floors)
    assert _coordinates(snapped) == pytest.approx(_coordinates(unsnapped))
    assert snapped["unit"] == unsnapped["unit"]


@pytest.mark.parametrize(
    ("floors", "spacing_um", "expected"),  # expected: (pitch, gap, grid used)
    (
        (_GF180_RM4, 0.5015, (3.005, 0.505, 0.005)),  # the landing grid wins
        (_SKY130_MET5, 1.6015, (5.442, 1.602, DBU_UM)),  # no landing floor: the dbu
        ({}, 0.5015, (2.342, 0.502, DBU_UM)),
    ),
    ids=("rm4", "met5", "poly"),
)
def test_the_grid_a_pitch_rounds_up_to(floors, spacing_um, expected):
    """Unit totals: rm4 2.5 (0.75um heads), met5 3.84 (1.42um), poly 1.84 (0.42um)."""
    info = _res_array_layout(1.0, 2.0, spacing_um, 2, 0, dbu_um=DBU_UM, **floors)
    got = (info["pitch_um"], info["spacing_um"], info["pitch_grid_um"])
    assert got == pytest.approx(expected)


# --- the written GDS, read back in dbu --------------------------------------- #


@pytest.mark.parametrize("spacing_um", OFF_DBU_SPACINGS_UM)
@pytest.mark.parametrize(("rows", "series"), ((1, False), (2, False), (1, True)))
def test_an_off_dbu_spacing_draws_every_body_exactly(
    tmp_path, pdk_root, spacing_um, rows, series
):
    output = tmp_path / "bodies.gds"
    _gen(pdk_root, output, spacing_um=spacing_um, rows=rows, series=series)
    assert len(_boxes(output, MARKER)) == 8
    assert _body_widths_dbu(output) == {2001}


@pytest.mark.parametrize("spacing_um", (*OFF_DBU_SPACINGS_UM, 0.5))
def test_the_drawn_gap_is_never_narrower_and_rounds_up_under_one_dbu(
    tmp_path, pdk_root, spacing_um
):
    output = tmp_path / "gap.gds"
    report = _gen(pdk_root, output, spacing_um=spacing_um)
    requested = spacing_um / DBU_UM
    gaps = _drawn_gaps_dbu(output)
    assert len(gaps) == 1
    (drawn,) = gaps
    assert requested <= drawn < requested + 1
    assert report["drc_hints"]["min_spacing_um"] == pytest.approx(drawn * DBU_UM)
    assert _body_widths_dbu(output) == {2001}


@pytest.mark.parametrize("spacing_um", OFF_DBU_SPACINGS_UM)
def test_ports_sit_on_the_drawn_pads_for_an_off_dbu_spacing(
    tmp_path, pdk_root, spacing_um
):
    output = tmp_path / "ports.gds"
    report = _gen(pdk_root, output, spacing_um=spacing_um)
    assert len(report["ports"]) == 16
    assert _pad_centres_dbu(output) == _port_centres_dbu(report)


def test_dummies_share_the_rounded_pitch(tmp_path, pdk_root):
    output = tmp_path / "dummies.gds"
    _gen(pdk_root, output, spacing_um=0.4995, dummy=2)
    assert len(_boxes(output, MARKER)) == 12
    assert _body_widths_dbu(output) == {2001}
    assert _drawn_gaps_dbu(output) == {500}


def test_a_zero_spacing_abuts_the_units_on_the_dbu_grid(tmp_path, pdk_root):
    output = tmp_path / "zero.gds"
    report = _gen(pdk_root, output, spacing_um=0)
    assert _body_widths_dbu(output) == {2001}
    # Abutting end pads merge on li1, so read the pitch off the body marks:
    # next body's left edge - this body's right edge is two 0.42um heads.
    bodies = _boxes(output, MARKER)
    assert {b[0] - a[2] for a, b in zip(bodies[:-1], bodies[1:], strict=True)} == {840}
    assert report["drc_hints"]["min_spacing_um"] == 0


# --- the report -------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("length_um", "spacing_um", "drawn_um", "tolerance_dbu", "generic_warned"),
    (
        (LENGTH_UM, 0.4995, 0.5, 0, True),  # off-dbu spacing
        (LENGTH_UM, 0.49955, 0.5, 0, True),  # finer than the dbu
        # An off-dbu length keeps its own half-dbu pad edges (#9066), so each
        # drawn gap is the reported one give or take half a dbu. The widened
        # gap is that length's own rounding: `length_drawn` and its warning
        # state it, and no generic "dimensions were rounded" entry joins them.
        (2.0005, 0.5, 0.5005, 0.5, False),
    ),
)
def test_a_widened_gap_is_reported_against_the_layout_grid(
    tmp_path, pdk_root, length_um, spacing_um, drawn_um, tolerance_dbu, generic_warned
):
    output = tmp_path / "note.gds"
    report = _gen(pdk_root, output, length_um=length_um, spacing_um=spacing_um)
    hints = report["drc_hints"]
    assert hints["min_spacing_um"] == pytest.approx(drawn_um)
    gaps = _drawn_gaps_dbu(output)
    assert gaps
    assert all(abs(g - drawn_um / DBU_UM) <= tolerance_dbu + 1e-9 for g in gaps)
    assert hints["snapped_to_grid"] is True
    assert hints["notes"] == [
        f"spacing_um was widened from {spacing_um}um to {drawn_um}um -- to round "
        f"the column pitch up onto the {DBU_UM}um layout grid, so every unit "
        "starts on the grid and the gap never shrinks"
    ]
    generic = "one or more dimensions were rounded to the technology grid"
    assert (generic in report["warnings"]) is generic_warned
    if not generic_warned:
        assert "length_drawn" in hints
        assert any(
            f"params.length_um={length_um}um is not a multiple" in warning
            for warning in report["warnings"]
        )


def test_an_on_dbu_spacing_adds_no_note(tmp_path, pdk_root):
    report = _gen(pdk_root, tmp_path / "exact.gds", spacing_um=0.5)
    assert report["drc_hints"]["min_spacing_um"] == pytest.approx(0.5)
    assert report["drc_hints"]["notes"] == []


def test_a_metal_level_spacing_floor_binds_before_the_dbu_round(tmp_path, pdk_root):
    """sky130 met5 floors the end-via spacing at 1.6um (met5.space.1)."""
    output = tmp_path / "met5.gds"
    report = _gen(pdk_root, output, spacing_um=0.4995, metal_level=5)
    hints = report["drc_hints"]
    assert hints["min_spacing_um"] == pytest.approx(1.6)
    assert len(hints["notes"]) == 1
    assert "spacing floor" in hints["notes"][0]
    assert "layout grid" not in hints["notes"][0]
    assert _drawn_gaps_dbu(output) == {1600}


# --- the reference docs ------------------------------------------------------ #


def test_docs_gen_md_res_array_spacing_row_documents_the_dbu_round_up():
    """The `spacing_um` params-table row itself must carry the dbu round-up,
    not only the changelog -- the docs-next-to-the-behaviour discipline
    `test_docs_gen_md_res_array_documents_per_flavour_width_floor` enforces."""
    doc = (Path(__file__).resolve().parents[1] / "docs" / "cli" / "gen.md").read_text(
        encoding="utf-8"
    )
    section = doc.split("### `res_array`")[1].split("### `cap_array`")[0]
    spacing_row = next(
        line for line in section.splitlines() if line.startswith("| `spacing_um`")
    )
    assert "rounded **up** to it (issue #9076)" in spacing_row
    assert "never narrower than requested" in spacing_row
