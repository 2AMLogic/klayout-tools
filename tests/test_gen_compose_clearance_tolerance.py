"""Float tolerance of ``gen_compose``'s explicit-placement clearance advisory
(#8613). Split out of `test_gen_compose.py` to keep it under its file-size
ceiling.
"""

from __future__ import annotations

from klayout_tools.gen_compose import _explicit_placement_clearance_warnings


def _clearance_pair(gap_um):
    """Two 2um-wide blocks, `a` declaring 0.40um of clearance, `b` placed
    ``gap_um`` to its right (x0 - x1 computed exactly like the placer does, so
    the IEEE-754 noise of ``16.41 - 16.01`` is reproduced, not idealised)."""
    blocks = {
        "a": {"min_spacing_um": 0.4, "foreign_clearance_um": None},
        "b": {"min_spacing_um": 0.0, "foreign_clearance_um": None},
    }
    placed = {
        "a": {"x0": 14.01, "y0": 0.0, "x1": 16.01, "y1": 1.0},
        "b": {"x0": 16.01 + gap_um, "y0": 0.0, "x1": 18.01 + gap_um, "y1": 1.0},
    }
    return ["a", "b"], blocks, placed


def test_explicit_clearance_advisory_tolerates_float_noise_at_the_boundary():
    # Issue #8613: a neighbour placed exactly at the declared minimum can land
    # a hair under it after the float subtraction. That is not a shortfall and
    # must not warn "placed 0.40um ... closer than ... 0.40um".
    order, blocks, placed = _clearance_pair(0.4)
    gap = placed["b"]["x0"] - placed["a"]["x1"]
    assert gap < 0.4  # the premise: float noise really does put it under
    warnings, notes = _explicit_placement_clearance_warnings(order, blocks, placed)
    assert warnings == []
    assert notes == []


def test_explicit_clearance_advisory_still_warns_on_a_real_shortfall():
    # The tolerance is float-noise sized (1e-9um), not a loosening: a gap
    # 0.01um short of the declared minimum still gets the advisory.
    order, blocks, placed = _clearance_pair(0.39)
    warnings, _ = _explicit_placement_clearance_warnings(order, blocks, placed)
    assert len(warnings) == 1
    assert (
        "closer than a's own declared drc_hints.min_spacing_um of 0.40um"
        in (warnings[0])
    )
