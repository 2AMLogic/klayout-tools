"""``res_array`` on sg13g2 draws masks the maximal DRC deck accepts (issue #9799).

The generator drew EXTBlock, pSD and nSD over the resistor *body* only and gave
SalBlock neither a side extension nor a contact clearance, so a freshly
generated ``generic``/``rppd``/``rhigh`` stripe passed the curated deck and the
PDK's main deck yet failed ``sg13g2_maximal.drc`` (``Rsil.e``; ``Rppd.b``,
``pSD.n``, ``Sal.c``, ``Sal.e``; ``Rhi.c``, ``Sal.c``, ``Sal.e``). The deck
measures ``GatPoly_res = GatPoly | PolyRes`` -- heads and body -- so:

* EXTBlock, pSD and nSD enclose the whole unit by 0.18 um (``Rsil.e``,
  ``Rppd.b``/``Rppd.d``, ``Rhi.c``/``Rhi.e``, ``pSD.n``), nSD identical to pSD
  (``Rhi.b``);
* SalBlock covers the body only, 0.20 um past its long edges (``Sal.c``);
* each end contact sits *exactly* 0.20 um from the SalBlock end -- ``Sal.e`` is
  the minimum and ``Rppd.c``/``Rhi.d`` the maximum, which only bites once the
  masks reach the heads. The cut is the PDK's fixed 0.16 um, so the head is
  ``0.16 + 2 * 0.20`` = 0.56 um long.

The geometric tests need no PDK and always run. The native tests run the real
``sg13g2_maximal.drc`` through ``klt drc --engine klayout`` and skip where the
deck or KLayout is absent; their negative controls nudge the SalBlock by 10 nm
so a clean result cannot be a rule that never saw the contacts.
"""

from __future__ import annotations

import json
import shutil
from itertools import pairwise
from pathlib import Path
from typing import Any

import klayout.db as kdb
import pytest

from helpers.ihp_sg13g2_root import find_sg13g2_maximal_deck
from klayout_tools.cli import main
from klayout_tools.gen import generate
from klayout_tools.gen_res_head import (
    _res_head_len_um,
    _res_mask_head_enclosure_um,
    _res_unit_head_len_um,
)
from klayout_tools.gen_res_sab import _res_sab_head_len_um
from test_gen import _SG13G2_VARIANT, sg13g2_pdk_root  # noqa: F401
from test_gen_res_head import _assert_mask_grid

_GATPOLY = (5, 0)
_CONT = (6, 0)
_NSD = (7, 0)
_PSD = (14, 0)
_SALBLOCK = (28, 0)
_EXTBLOCK = (111, 0)
_POLYRES = (128, 0)

_ENCLOSURE_DBU = 180  # Rsil.e / Rppd.b / Rppd.d / Rhi.c / Rhi.e / pSD.n
_SAB_CLEARANCE_DBU = 200  # Sal.c / Sal.e / Rppd.c / Rhi.d
_CNT_D_DBU = 70  # GatPoly enclosure of Cont

_MASKS_BY_FLAVOR = {
    "generic": (_EXTBLOCK,),
    "rppd": (_EXTBLOCK, _PSD, _SALBLOCK),
    "rhigh": (_EXTBLOCK, _PSD, _NSD, _SALBLOCK),
}
_SALICIDE_BLOCKED = ("rppd", "rhigh")
# A column gap of an odd number of dbu and of grid steps (issue #10431).
_ODD_GAP = {"num": 4, "length_um": 5, "width_um": 0.5, "spacing_um": 0.405}


def _gen(
    tmp_path: Path,
    root: Path,
    flavor: str,
    *,
    variant: str = _SG13G2_VARIANT,
    **params: Any,
) -> tuple[Path, dict[str, Any]]:
    output = tmp_path / f"res_{flavor}.gds"
    report = generate(
        {
            "generator": "res_array",
            "pdk": {"variant": variant, "root": str(root)},
            "params": {
                "flavor": flavor,
                "num": 1,
                "dummy": 0,
                "length_um": 4.0,
                "width_um": 1.0,
                **params,
            },
            "options": {"output": str(output)},
        }
    )
    return output, report


def _region(path: Path, layer: tuple[int, int]) -> kdb.Region:
    """The flattened, merged shapes on ``layer`` in dbu (0.001 um)."""
    layout = kdb.Layout()
    layout.read(str(path))
    assert layout.dbu == 0.001
    top = layout.top_cell()
    return kdb.Region(top.begin_shapes_rec(layout.layer(*layer))).merged()


@pytest.mark.parametrize("flavor", sorted(_MASKS_BY_FLAVOR))
def test_masks_enclose_the_whole_resistor_by_0p18(
    tmp_path,
    sg13g2_pdk_root,  # noqa: F811
    flavor,
):
    """EXTBlock, pSD and nSD cover heads *and* body with the deck's 0.18 um on
    every side -- the baseline drew them over the body only."""
    path, _ = _gen(tmp_path, sg13g2_pdk_root, flavor)
    resistor = (_region(path, _GATPOLY) + _region(path, _POLYRES)).merged()
    head_dbu = 560 if flavor in _SALICIDE_BLOCKED else 420
    assert resistor.bbox().width() == 4000 + 2 * head_dbu
    for layer in _MASKS_BY_FLAVOR[flavor]:
        if layer == _SALBLOCK:
            continue
        mask = _region(path, layer)
        assert not mask.is_empty(), layer
        assert (resistor - mask.sized(-_ENCLOSURE_DBU)).is_empty(), layer


def test_generic_draws_no_implant_or_salicide_block(
    tmp_path,
    sg13g2_pdk_root,  # noqa: F811
):
    """rsil (``generic``) must not carry pSD/nSD/SalBlock: the extraction deck
    excludes them from that class, and ``Rsil.d`` keeps pSD off its GatPoly."""
    path, _ = _gen(tmp_path, sg13g2_pdk_root, "generic")
    for layer in (_PSD, _NSD, _SALBLOCK):
        assert _region(path, layer).is_empty(), layer


def test_rhigh_nsd_is_identical_to_psd(tmp_path, sg13g2_pdk_root):  # noqa: F811
    """``Rhi.b``: nSD:drawing is permitted only where it equals pSD."""
    path, _ = _gen(tmp_path, sg13g2_pdk_root, "rhigh")
    assert (_region(path, _PSD) ^ _region(path, _NSD)).is_empty()
    path, _ = _gen(tmp_path, sg13g2_pdk_root, "rppd")
    assert _region(path, _NSD).is_empty()  # rppd excludes nSD


@pytest.mark.parametrize("flavor", _SALICIDE_BLOCKED)
@pytest.mark.parametrize(
    "geometry",
    [
        {},
        {"length_um": 2.0, "width_um": 0.5},
        {"length_um": 9.5, "width_um": 2.0},
    ],
    ids=["4x1", "2x0.5", "9.5x2"],
)
def test_salblock_covers_the_body_and_sits_0p20_from_each_contact(
    tmp_path,
    sg13g2_pdk_root,  # noqa: F811
    flavor,
    geometry,
):
    path, _ = _gen(tmp_path, sg13g2_pdk_root, flavor, **geometry)
    body = _region(path, _POLYRES).bbox()
    sal = _region(path, _SALBLOCK)
    sal_box = sal.bbox()
    assert sal.count() == 1 and (sal ^ kdb.Region(sal_box)).is_empty()  # one rectangle
    # Along the current flow SalBlock is the body, so L is unchanged ...
    assert (sal_box.left, sal_box.right) == (body.left, body.right)
    # ... and Sal.c: 0.20 um past each long edge.
    assert sal_box.bottom == body.bottom - _SAB_CLEARANCE_DBU
    assert sal_box.top == body.top + _SAB_CLEARANCE_DBU
    # Sal.e (min) and Rppd.c / Rhi.d (max): exactly 0.20 um to the end cuts.
    cuts = sorted(_region(path, _CONT), key=lambda p: p.bbox().left)
    assert len(cuts) == 2
    assert cuts[0].bbox().right + _SAB_CLEARANCE_DBU == sal_box.left
    assert sal_box.right + _SAB_CLEARANCE_DBU == cuts[1].bbox().left
    # The longer head keeps GatPoly around the cut (Cnt.d).
    heads = _region(path, _GATPOLY)
    assert (_region(path, _CONT) - heads.sized(-_CNT_D_DBU)).is_empty()


def test_array_masks_merge_and_each_unit_keeps_its_own_salblock(
    tmp_path,
    sg13g2_pdk_root,  # noqa: F811
):
    """Neighbouring units' EXTBlock/pSD abut into one mask (``EXTB.b``,
    ``pSD.b``); each body keeps a SalBlock of its own, 1.62 um from the next
    (``Sal.b``)."""
    path, _ = _gen(tmp_path, sg13g2_pdk_root, "rppd", num=3)
    assert _region(path, _EXTBLOCK).count() == 1
    assert _region(path, _PSD).count() == 1
    assert _region(path, _SALBLOCK).count() == 3


@pytest.mark.parametrize("flavor", sorted(_MASKS_BY_FLAVOR))
def test_masks_on_grid_and_merged_across_an_odd_column_gap(
    tmp_path,
    sg13g2_pdk_root,  # noqa: F811
    flavor,
):
    """Issue #10431: the curated deck declares no ``ongrid`` rule for pSD, nSD
    or EXTBlock, so facing edges used to be rounded to the dbu one by one and
    left a 1 nm gap at x = 6.322 / 6.323 um."""
    path, _ = _gen(tmp_path, sg13g2_pdk_root, flavor, **_ODD_GAP)
    for layer in _MASKS_BY_FLAVOR[flavor]:
        if layer != _SALBLOCK:
            _assert_mask_grid(path, layer, merged_count=1)
    # The mask grew, not the unit pitch: the resistors keep their spacing.
    units = (_region(path, _GATPOLY) + _region(path, _POLYRES)).merged()
    spans = sorted((u.bbox().left, u.bbox().right) for u in units.each())
    assert len(spans) == 4
    assert {left - right for (_, right), (left, _) in pairwise(spans)} == {405}


@pytest.mark.parametrize("flavor", _SALICIDE_BLOCKED)
def test_a_short_length_is_not_lengthened_to_a_mask_width_floor(
    tmp_path,
    sg13g2_pdk_root,  # noqa: F811
    flavor,
):
    """pSD now spans the whole unit, so the curated pSD width floor (0.31 um)
    must not govern ``length_um``: the request is drawn as given, with no
    ``length_snap`` and no warning (the ``#4203``/``#4666`` floor stays a
    body-sized-mask rule, as it was for sg13g2 before this change)."""
    path, report = _gen(tmp_path, sg13g2_pdk_root, flavor, length_um=0.3)
    assert _region(path, _POLYRES).bbox().width() == 300
    assert report["drc_hints"].get("length_snap") is None
    assert not report.get("warnings")


def test_head_resolvers_price_the_clearance_per_family():
    """The head is ``cut + 2 * clearance`` for the two salicide-blocked
    flavours alone; sky130's table, gf180mcu and metal bodies are untouched."""
    assert _res_sab_head_len_um("sg13g2", "rppd") == pytest.approx(0.56)
    assert _res_sab_head_len_um("sg13g2", "rhigh") == pytest.approx(0.56)
    for family, flavor in (
        ("sg13g2", "generic"),
        ("sg13g2", "rsil"),
        ("sky130", "high"),
        ("gf180mcu", "generic"),
    ):
        assert _res_sab_head_len_um(family, flavor) == 0.0
    assert _res_sab_head_len_um("sg13g2", "rppd", metal_level=1) == 0.0
    assert _res_unit_head_len_um("sg13g2", "rppd") == pytest.approx(0.56)
    assert _res_unit_head_len_um("sky130", "high") == 2.16
    assert _res_unit_head_len_um("gf180mcu", "generic") == 0.0
    # The #5704 table itself still says "sky130 precision poly only".
    assert _res_head_len_um("sg13g2", "rppd") == 0.0


def test_mask_enclosure_resolver_keeps_sky130_and_leaves_the_markers_alone():
    for pair, expected in (((86, 20), 0.2), ((94, 20), 0.11), ((95, 20), 0.095)):
        assert _res_mask_head_enclosure_um("sky130", pair) == expected
    assert _res_mask_head_enclosure_um("sky130", (66, 13)) == 0.0  # poly.res
    for pair in (_EXTBLOCK, _PSD, _NSD):
        assert _res_mask_head_enclosure_um("sg13g2", pair) == 0.18
    for pair in (_SALBLOCK, (24, 0), _POLYRES):  # SalBlock, RES, PolyRes
        assert _res_mask_head_enclosure_um("sg13g2", pair) == 0.0
    assert _res_mask_head_enclosure_um("sg13g2", None) == 0.0
    assert _res_mask_head_enclosure_um("gf180mcu", (49, 0)) == 0.0


# --------------------------------------------------------------------------- #
# The real maximal deck
# --------------------------------------------------------------------------- #


@pytest.fixture(scope="module")
def maximal_deck() -> Path:
    deck = find_sg13g2_maximal_deck()
    if deck is None or shutil.which("klayout") is None:
        pytest.skip("needs KLayout and a fetched IHP-Open-PDK sg13g2_maximal.drc")
    return deck


def _maximal_drc(capsys, deck: Path, path: Path, cell: str) -> dict[str, Any]:
    main(
        [
            "drc",
            str(path),
            "--engine",
            "klayout",
            "--deck-file",
            str(deck),
            "--deck-var",
            f"topcell={cell}",
            "--deck-var",
            "run_mode=flat",
            "--deck-var",
            "threads=2",
            "--format",
            "json",
        ]
    )
    report = json.loads(capsys.readouterr().out)
    assert report["engine"] == "klayout"
    return report


@pytest.mark.parametrize("flavor", sorted(_MASKS_BY_FLAVOR))
@pytest.mark.parametrize(
    "geometry",
    [
        {},
        {"length_um": 2.0, "width_um": 0.5},
        {"num": 4, "rows": 2, "dummy": 1},
        _ODD_GAP,
    ],
    ids=["4x1", "2x0.5", "folded-4+dummies", "odd-gap"],
)
def test_generated_stripe_is_clean_on_the_maximal_deck(
    tmp_path,
    sg13g2_pdk_root,  # noqa: F811
    maximal_deck,
    capsys,
    flavor,
    geometry,
):
    path, report = _gen(tmp_path, sg13g2_pdk_root, flavor, **geometry)
    result = _maximal_drc(capsys, maximal_deck, path, report["cell_name"])
    assert result["rule_counts"] == {}
    assert result["violation_count"] == 0
    assert result["status"] != "violations"


@pytest.mark.parametrize(
    ("flavor", "nudge_dbu", "expected"),
    [
        ("rppd", 10, {"Rppd.c"}),
        ("rppd", -10, {"Rppd.c", "Sal.e"}),
        ("rhigh", 10, {"Rhi.d"}),
    ],
    ids=["rppd-too-close", "rppd-too-far", "rhigh-too-close"],
)
def test_nudging_the_salblock_10nm_trips_the_exact_clearance_rules(
    tmp_path,
    sg13g2_pdk_root,  # noqa: F811
    maximal_deck,
    capsys,
    flavor,
    nudge_dbu,
    expected,
):
    """Negative control: with the masks over the heads ``Rppd.c``/``Rhi.d``
    see the contacts, so a SalBlock 10 nm off the 0.20 um clearance -- shorter
    (``+``) or longer (``-``) -- is flagged. The generated stripe is clean
    above, so that is the drawn clearance being exact, not a rule that never ran."""
    path, report = _gen(tmp_path, sg13g2_pdk_root, flavor)
    layout = kdb.Layout()
    layout.read(str(path))
    top = layout.top_cell()
    top.flatten(True)  # the PCell's shapes live in a sub-cell
    layer = layout.layer(*_SALBLOCK)
    box = next(top.shapes(layer).each()).box
    top.shapes(layer).clear()
    top.shapes(layer).insert(
        kdb.Box(box.left + nudge_dbu, box.bottom, box.right - nudge_dbu, box.top)
    )
    nudged = tmp_path / "nudged.gds"
    layout.write(str(nudged))
    result = _maximal_drc(capsys, maximal_deck, nudged, report["cell_name"])
    assert set(result["rule_counts"]) == expected
