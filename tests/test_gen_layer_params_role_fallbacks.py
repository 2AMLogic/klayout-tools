"""The "family lacks it" fallbacks of `gen_layer_params`' per-family lookups.

Each helper here resolves a neutral value (`0.0`, `None`, "no floor") when the
family has no such role, layer or level, so the generators draw their generic
geometry there. The curated PDK families are the fixtures: `sg13g2` has no
`nplus` role and `sg13cmos5l` has no `tap`, `pplus` or `nplus` role at all.

Nothing else in the suite called these helpers on the neutral side, so their
branches were uncovered and counted against `gen_layer_params.py`'s branch floor
in `coverage-baseline.json`. The floor is checked only on the merge queue (the
PR leg of CI does not measure coverage), where moving covered code out of the
file in issue #9085 tipped it under the line.
"""

from __future__ import annotations

import pytest

from klayout_tools.gen_layer_params import (
    _METAL_RES_GEOMETRY_MIN_KEYS,
    _bjt_unit_implant_margin_um,
    _metal_res_geometry_min_um,
    _ring_tap_implant_layer,
    mfg_grid_um,
)
from klayout_tools.gen_layer_tables import PDK_ROLE_LAYERS


@pytest.mark.parametrize(
    ("family", "has_margin"),
    (
        ("sky130", True),
        ("gf180mcu", True),
        # `sg13g2` declares `pplus` but no `nplus`; `sg13cmos5l` declares neither.
        # Either one missing leaves the unit geometry byte-for-byte unchanged.
        ("sg13g2", False),
        ("sg13cmos5l", False),
    ),
)
def test_bjt_unit_implant_margin_needs_both_implant_roles(family, has_margin):
    """A per-unit implant margin only where the family has both implant roles."""
    roles = PDK_ROLE_LAYERS[family]
    assert (roles.get("pplus") is not None and roles.get("nplus") is not None) is (
        has_margin
    )

    margin_um = _bjt_unit_implant_margin_um(family)

    assert (margin_um > 0.0) is has_margin
    if not has_margin:
        assert margin_um == 0.0


@pytest.mark.parametrize(
    ("level", "variant"),
    (
        (0, None),  # the poly-body default is never in the table
        (1, None),  # a metal level without a variant: the table alone
        (0, "sky130A"),  # a variant only matters for a metal-body level
    ),
)
def test_metal_res_geometry_floors_are_zero_without_a_variant_landing(level, variant):
    """No floor, so the generic geometry is drawn, unless a metal-body level
    comes with a variant to read the landing floors for."""
    floors = _metal_res_geometry_min_um("sky130", level, variant)

    assert tuple(floors) == _METAL_RES_GEOMETRY_MIN_KEYS
    assert set(floors.values()) == {0.0}


def test_mfg_grid_is_zero_for_no_layer():
    """A `None` layer draws the generator's own coordinates, even on a family
    whose deck declares a grid on its real layers."""
    active = PDK_ROLE_LAYERS["gf180mcu"]["active"]
    assert mfg_grid_um("gf180mcu", active) > 0.0

    assert mfg_grid_um("gf180mcu", None) == 0.0


@pytest.mark.parametrize("well_tie", (True, False))
def test_ring_tap_implant_is_absent_for_a_family_without_a_tap_role(well_tie):
    """`sg13cmos5l` declares no `tap` role to cover, so neither a well tie nor a
    substrate tie has an implant layer to resolve."""
    assert PDK_ROLE_LAYERS["sg13cmos5l"].get("tap") is None

    assert _ring_tap_implant_layer("sg13cmos5l", well_tie) is None
