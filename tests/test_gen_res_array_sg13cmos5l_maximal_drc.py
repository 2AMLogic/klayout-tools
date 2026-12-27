"""SG13CMOS5L square resistor contacts, mask enclosures and native DRC (#9804)."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from klayout_tools.pdk import PdkNotFoundError, find_pdk
from test_gen import _SG13CMOS5L_VARIANT, sg13cmos5l_pdk_root  # noqa: F401
from test_gen_res_array_sg13g2_maximal_drc import (
    _CONT,
    _EXTBLOCK,
    _GATPOLY,
    _NSD,
    _ODD_GAP,
    _POLYRES,
    _PSD,
    _SALBLOCK,
    _gen,
    _maximal_drc,
    _region,
)


@pytest.mark.parametrize(
    ("flavor", "masks"),
    [
        ("generic", [_EXTBLOCK]),
        ("rsil", [_EXTBLOCK]),
        ("rppd", [_EXTBLOCK, _PSD]),
        ("rhigh", [_EXTBLOCK, _PSD, _NSD]),
    ],
)
def test_square_contacts_and_mask_clearances(
    tmp_path,
    sg13cmos5l_pdk_root,  # noqa: F811
    flavor,
    masks,
):
    path, _ = _gen(tmp_path, sg13cmos5l_pdk_root, flavor, variant=_SG13CMOS5L_VARIANT)
    left, right = sorted((p.bbox() for p in _region(path, _CONT)), key=lambda b: b.left)
    assert [(b.width(), b.height()) for b in (left, right)] == [(160, 160)] * 2

    body = _region(path, _POLYRES)
    resistor = (_region(path, _GATPOLY) + body).merged()
    for layer in masks:
        assert (resistor.sized(180) - _region(path, layer)).is_empty(), layer
    if flavor in ("rppd", "rhigh"):
        sal = _region(path, _SALBLOCK)
        assert (sal ^ body.sized(0, 200, 2)).is_empty()  # Sal.c
        assert sal.bbox().left - left.right == right.left - sal.bbox().right == 200
    else:
        marker = _region(path, (24, 0)).bbox()  # RES
        assert marker.left - left.right >= 120  # Rsil.b
        assert right.left - marker.right >= 120
        assert _region(path, _SALBLOCK).is_empty()


@pytest.fixture(scope="module")
def native_pdk():
    if shutil.which("klayout") is None:
        pytest.skip("KLayout binary absent")
    fetched = Path(__file__).resolve().parents[1] / "pdks" / "ihp-open-pdk"
    for root in (None, str(fetched)):
        try:
            info = find_pdk(variant=_SG13CMOS5L_VARIANT, root=root)
        except PdkNotFoundError:
            continue
        if info["assets"]["klayout"]:
            deck = (
                Path(info["assets"]["klayout"])
                / "tech/drc/rule_decks/sg13cmos5l_maximal.drc"
            )
            if deck.is_file():
                return Path(info["root"]), deck
    pytest.skip("SG13CMOS5L maximal DRC deck absent")


@pytest.mark.parametrize("geometry", [{}, _ODD_GAP], ids=["4x1", "odd-gap"])
@pytest.mark.parametrize("flavor", ["generic", "rppd", "rhigh"])
def test_generated_stripe_is_clean_on_the_maximal_deck(
    tmp_path, native_pdk, capsys, flavor, geometry
):
    root, deck = native_pdk
    path, report = _gen(tmp_path, root, flavor, variant=_SG13CMOS5L_VARIANT, **geometry)
    drc = _maximal_drc(capsys, deck, path, report["cell_name"])
    assert drc["rule_counts"] == {}
    assert drc["violation_count"] == 0
    # A bare native run reports coverage_unknown even with zero findings.
    assert {"CntB.a", "CntB.a1", "Rsil.b", "Rppd.c", "Rhi.d"} <= set(
        drc["coverage"]["rule_categories"]
    )
