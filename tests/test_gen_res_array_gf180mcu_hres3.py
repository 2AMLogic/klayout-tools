"""HRES.3 spacing warnings checked against streamed Poly2 and the native deck."""

from __future__ import annotations

import pytest

from klayout_tools import pdk
from klayout_tools.gen import generate
from test_gen_res_array_gf180mcu_hres import (
    _SKIP_NO_NATIVE_TIER,
    FOLDED,
    HIGH_SHEET,
    POLY2,
    _native_report,
    _regions,
)
from test_gen_res_array_gf180mcu_hres import gf180mcu_root as gf180mcu_root


def _hres3(tmp_path, root, flavor, spacing, /, **params):
    """A request's `HRES.3` warnings at `spacing_um: spacing`, the Poly2 spaces
    under HRES.3's 0.4 um it drew (um, one per marker of the rule's own check)
    and the GDS."""
    output = tmp_path / f"hres3_{len(list(tmp_path.iterdir()))}.gds"
    report = generate(
        {
            "generator": "res_array",
            "pdk": {"variant": "gf180mcuD", "root": str(root)},
            "params": {"flavor": flavor, **params, "spacing_um": spacing},
            "options": {"output": str(output)},
        }
    )
    warnings = [warning for warning in report["warnings"] if "HRES.3" in warning]
    close = _regions(output)[POLY2].space_check(400).each()
    return warnings, [round(pair.distance() * 0.001, 6) for pair in close], output


@pytest.mark.parametrize("flavor", HIGH_SHEET)
def test_close_bars_are_warned_about_hres3(tmp_path, gf180mcu_root, flavor):
    """`HRES.3` wants 0.4 um between Poly2 resistors (issue #10273). The fold
    at 0.395 um is warned and still draws its 14 row gaps as requested; at
    0.4 um there is nothing to report."""
    [warning], drawn, _ = _hres3(tmp_path, gf180mcu_root, flavor, 0.395, **FOLDED)

    assert drawn == [0.395] * 14
    assert "spacing_um=0.395um" in warning and "(14 drawn)" in warning
    assert _hres3(tmp_path, gf180mcu_root, flavor, 0.4, **FOLDED)[:2] == ([], [])


@pytest.mark.parametrize(
    ("flavor", "spacing", "params", "gaps", "warned"),
    [
        ("1k", 0.395, {"num": 1, "dummy": 0}, 0, False),  # a lone unit
        ("1k", 0.395, {"num": 1, "dummy": 1}, 2, True),  # dummies are neighbours
        ("1k", 0.395, {"num": 2, "dummy": 0}, 1, True),
        ("1k", 0.395, {"num": 2, "rows": 2, "dummy": 0}, 0, False),  # one column
        ("1k", 0.395, {"num": 2, "rows": 2, "dummy": 1}, 2, True),  # a dummy a row
        ("1k", 0, {"num": 4, "dummy": 1}, 0, False),  # abutting bars merge
        ("generic", 0.395, {"num": 4, "dummy": 1}, 5, False),  # never selected
    ],
)
def test_hres3_warning_follows_the_drawn_neighbours(
    tmp_path, gf180mcu_root, flavor, spacing, params, gaps, warned
):
    """Check isolated units, dummies, folded rows, abutment and the flavour gate."""
    unit = {"width_um": 1, "length_um": 20, **params}
    warnings, drawn, _ = _hres3(tmp_path, gf180mcu_root, flavor, spacing, **unit)

    assert len(drawn) == gaps
    named = [f"({gaps} drawn)" in warning for warning in warnings]
    assert named == ([True] if warned else [])


_SIX_ROWS = {"num": 12, "rows": 6, "dummy": 0, "width_um": 1.0075, "length_um": 20}
_MIXED_ROW = {"num": 8, "dummy": 1, "width_um": 1, "length_um": 20.0005, "snap": False}
_ROUNDING_CASES = [
    pytest.param(_SIX_ROWS, 0.4, [0.399] * 2, id="between-rows"),
    pytest.param(_SIX_ROWS, 0.395, [0.395] * 6 + [0.399] * 2, id="both-axes"),
    pytest.param(_SIX_ROWS, 0, [0.399], id="abutting-bars-between-rows"),
    pytest.param(
        {"num": 2, "rows": 2, "dummy": 1, "width_um": 1.0875, "length_um": 20},
        0.01,
        [0.01] * 2 + [0.399] * 6,
        id="dummy-corners",
    ),
    pytest.param(_MIXED_ROW, 0.3945, [0.394] + [0.395] * 8, id="mixed-row-gaps"),
]


@pytest.mark.parametrize("flavor", HIGH_SHEET)
@pytest.mark.parametrize(("params", "spacing", "expected"), _ROUNDING_CASES)
def test_hres3_uses_the_smallest_streamed_gap(
    tmp_path, gf180mcu_root, flavor, params, spacing, expected
):
    warnings, drawn, _ = _hres3(tmp_path, gf180mcu_root, flavor, spacing, **params)

    assert sorted(drawn) == expected
    [warning] = warnings
    assert f"smallest drawn gap is {min(expected)}um" in warning
    assert f"({len(expected)} drawn)" in warning


@_SKIP_NO_NATIVE_TIER
@pytest.mark.parametrize(("spacing", "markers"), [(0.395, 14), (0.4, 0), (0, 0)])
def test_native_hres3_reports_the_gaps_the_warning_names(tmp_path, spacing, markers):
    """Issue #10273's reproduction on the PDK's own deck: 14 `HRES.3` markers
    at 0.395 um, none at 0.4 um or between abutting bars, and a warning
    exactly when the deck reports one."""
    root = pdk.find_pdk(variant="gf180mcuD")["root"]
    warnings, drawn, gds = _hres3(tmp_path, root, "1k", spacing, **FOLDED)

    report = _native_report(gds, "hres")

    assert report["rule_counts"] == ({"HRES.3": markers} if markers else {})
    assert (len(drawn), len(warnings)) == (markers, 1 if markers else 0)


@_SKIP_NO_NATIVE_TIER
@pytest.mark.parametrize(("params", "spacing", "expected"), _ROUNDING_CASES)
def test_native_hres3_count_after_rounding(tmp_path, params, spacing, expected):
    root = pdk.find_pdk(variant="gf180mcuD")["root"]
    [warning], _, gds = _hres3(tmp_path, root, "1k", spacing, **params)

    markers = _native_report(gds, "hres")["rule_counts"]["HRES.3"]
    assert markers == len(expected)
    assert f"({markers} drawn)" in warning
