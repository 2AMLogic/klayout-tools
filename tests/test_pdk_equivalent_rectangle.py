"""`equivalent_rectangle_um` on a square, and the bound capacitor card it
feeds (issue #10526): a plate drawn square states its drawn side, and a plate
one database unit off square keeps both of its sides.

A size-split: `test_extract.py` sits at its file-size ceiling, so these tests
live here and borrow its gf180mcu MiM fixture and card helpers. The solver's
older cases stay in `test_extract.py`
(`test_equivalent_rectangle_um_matches_n_squares_and_solves_geometry`).
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from klayout_tools.extract import run_extract
from klayout_tools.extract_parasitics import _n_squares
from klayout_tools.pdk_equivalent_rectangle import equivalent_rectangle_um
from klayout_tools.pdk_models import format_um
from test_extract import (
    _box_um,
    _device_cards,
    _make_gf180mcu_mim_square_layout,
    _make_pdk_install,
    _write_gds,
)


def _make_gf180mcu_mim_rect_layout(width_um: float, height_um: float) -> kdb.Layout:
    """`test_extract.py`'s square `FuseTop`-over-`Metal4` MiM cap with its top
    plate redrawn `width_um`x`height_um`, for a plate that is *not* square.
    The square is drawn at the longer side, so its `Metal4` and
    `CAP_MK`/`MIM_L_MK` boxes still clear the plate by the same margins."""
    layout = _make_gf180mcu_mim_square_layout(max(width_um, height_um))
    fusetop = layout.top_cell().shapes(layout.layer(75, 0))
    fusetop.clear()
    fusetop.insert(_box_um(0, 0, width_um, height_um))
    return layout


def _bound_card(layout: kdb.Layout, tmp_path) -> str:
    """The one device card `klt extract --deck gf180mcu --pdk` writes for
    ``layout``."""
    path = _write_gds(layout, tmp_path / "mim.gds")
    out = str(tmp_path / "mim.spice")
    run_extract(
        path,
        "gf180mcu",
        pdk_variant="gf180mcuA",
        pdk_root=_make_pdk_install(tmp_path, "gf180mcuA"),
        output=out,
    )
    (card,) = _device_cards(out)
    return card


@pytest.mark.parametrize("side_um, expected", [(63.3, "63.3U"), (50.005, "50.005U")])
def test_pdk_bound_capacitor_card_states_a_square_plates_drawn_side(
    tmp_path, side_um, expected
):
    """Issue #10526: a square MiM plate is written with the side that was
    drawn. The card states the rectangle recovered from the extractor's
    measured `A`/`P`, and for a square that quadratic's discriminant is zero
    in exact arithmetic -- so its sign and size were decided by the last-bit
    rounding the two doubles carry, which moved each recovered side ~1e-6 um
    off the plate: these two sizes wrote `c_length=63.300001U
    c_width=63.299999U` and `c_length=50.005001U c_width=50.004999U`. The
    10um square of `test_extract.py`'s
    `test_pdk_resolved_binds_capacitor_gf180mcu` never showed it, so that is
    no guard."""
    card = _bound_card(_make_gf180mcu_mim_square_layout(side_um), tmp_path)
    assert card.split()[4:] == [f"c_length={expected}", f"c_width={expected}"]


@pytest.mark.parametrize("width_um, height_um", [(63.3, 63.301), (63.301, 63.3)])
def test_pdk_bound_capacitor_card_keeps_a_plate_one_dbu_off_square(
    tmp_path, width_um, height_um
):
    """Issue #10526: reading a rounding-noise discriminant as a square must
    not swallow a plate that really is not one. Sides one database unit
    (1 nm) apart keep both their values, the longer as `c_length` whichever
    way round the plate was drawn."""
    card = _bound_card(_make_gf180mcu_mim_rect_layout(width_um, height_um), tmp_path)
    assert card.split()[4:] == ["c_length=63.301U", "c_width=63.3U"]


def test_equivalent_rectangle_um_reads_rounding_noise_as_an_exact_square():
    """Issue #10526: for a square the discriminant is zero in exact
    arithmetic, but `A` and `P` reach the solver as rounded doubles (the
    extractor scales exact integer counts by the database unit), and the
    cancellation leaves a discriminant of either sign a few epsilon from zero,
    whose square root splits the recovered sides by ~1e-6 um. Both pairs here
    are the 63.3um square plate's -- the first as the extractor itself
    reports it, the second with `P` rounded to its decimal value -- and both
    must read as the one square they are, with `_n_squares` seeing exactly one
    square; a plate one database unit off square keeps its two distinct sides,
    and a genuinely negative discriminant still has no rectangle."""
    for area_um2, perimeter_um in ((4006.89, 253.20000000000002), (4006.89, 253.2)):
        dims = equivalent_rectangle_um(area_um2, perimeter_um)
        assert dims is not None and dims[0] == dims[1]
        assert format_um(dims[0]) == format_um(dims[1]) == "63.3U"
    assert _n_squares(4006.89, 253.20000000000002) == 1.0

    dims = equivalent_rectangle_um(63.3 * 63.301, 2.0 * (63.3 + 63.301))
    assert dims is not None and dims[0] > dims[1]
    assert dims == pytest.approx((63.301, 63.3), rel=1e-9)
    assert equivalent_rectangle_um(100.0, 20.0) is None
