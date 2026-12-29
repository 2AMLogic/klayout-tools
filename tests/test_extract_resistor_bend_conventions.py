"""Long folded IHP poly resistors: each deck's bend-term convention (#11970).

The compact model's bend term ``2 / kappa * weff + ps`` carries the width
offset at sg13g2's PDK pin and the drawn ``w`` at sg13cmos5l's. Over 41 or 55
bends the two are microns apart, so the expected ``L``/``R`` are pinned here
as literals.
"""

from __future__ import annotations

import pytest

from test_extract_resistor_bends import _DECKS, _extract, _write_folded

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

#: Long folds at ``w = 1.0``, ``ps = 0.4``, worked out apart from the code:
#: ``(flavour, run_l, runs, {deck: (l_um, r_ohm)})``. sg13g2 carries the width
#: offset in the bend term and sg13cmos5l does not, so e.g. the 41-bend
#: ``rhigh`` differs by ``41 * 2 / 1.85 * 0.04 = 1.772973`` um.
_LONG_FOLDS = (
    (
        "rhigh",
        22.0,
        42,
        {
            "sg13g2": (1024.951351, 1452174.414414),
            "sg13cmos5l": (1026.724324, 1454686.126126),
        },
    ),
    (
        "rhigh",
        16.0,
        56,
        {
            "sg13g2": (1031.081081, 1460858.198198),
            "sg13cmos5l": (1033.459459, 1464227.567568),
        },
    ),
    (
        "rppd",
        22.0,
        42,
        {
            "sg13g2": (1026.990270, 265494.920746),
            "sg13cmos5l": (1026.724324, 265426.187201),
        },
    ),
    (
        "rsil",
        22.0,
        42,
        {
            "sg13g2": (1027.167568, 7127.983142),
            "sg13cmos5l": (1026.724324, 7124.911159),
        },
    ),
)


@pytest.mark.parametrize("deck", _DECKS)
@pytest.mark.parametrize(("flavour", "run_l", "runs", "expected"), _LONG_FOLDS)
def test_long_fold_follows_the_deck_bend_convention(
    tmp_path, deck, flavour, run_l, runs, expected
):
    """41 and 55 bends, where the two conventions are microns apart (issue
    #11970)."""
    body_spec = (flavour, 1.0, 0.4, run_l, runs, runs - 1, run_l + 1.0)
    report = _extract(
        _write_folded(tmp_path / "long.gds", deck, flavour, body_spec),
        deck,
        tmp_path,
        "long",
    )
    (device,) = report["devices"]
    l_um, r_ohm = expected[deck]
    assert device["params"]["b"] == runs - 1
    assert device["params"]["l_um"] == pytest.approx(l_um, abs=1e-6)
    assert device["params"]["r_ohm"] == pytest.approx(r_ohm, abs=1e-6)
