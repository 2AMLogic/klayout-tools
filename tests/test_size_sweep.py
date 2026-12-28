"""Unit tests for ``klayout_tools.size_sweep``, the ``klt size`` ngspice
sweep leaf split out of ``size.py`` (issue #8283): the log-space /
log-interpolation curve math, the monotonic bracket search, inversion-level
classification, sweep-log parsing, operating-point normalization, and the
forward gm/Id(W) interpolation -- all pure functions, no ``ngspice``.
Lives apart from ``tests/test_size.py`` so that file stays under its
file-size ratchet, mirroring ``tests/test_size_scratch_cleanup.py``.
"""

from __future__ import annotations

import ast
import math
from pathlib import Path

import pytest

from klayout_tools import size_sweep


def test_log_space_endpoints_and_count():
    values = size_sweep._log_space(1.0, 100.0, 5)
    assert len(values) == 5
    assert values[0] == pytest.approx(1.0)
    assert values[-1] == pytest.approx(100.0)
    # log-spaced: equal ratios between consecutive points.
    ratios = [values[i + 1] / values[i] for i in range(len(values) - 1)]
    assert ratios == pytest.approx([ratios[0]] * len(ratios))


def test_log_space_single_point():
    assert size_sweep._log_space(2.0, 50.0, 1) == [2.0]


def test_log_interp_exact_bracket_endpoints():
    # Target equal to the low point's own value -> returns the low width.
    assert size_sweep._log_interp(1.0, 5.0, 10.0, 15.0, 5.0) == pytest.approx(1.0)
    assert size_sweep._log_interp(1.0, 5.0, 10.0, 15.0, 15.0) == pytest.approx(10.0)


def test_log_interp_midpoint_is_geometric_mean_for_linear_gm_id():
    # gm_id at w=1 is 5, at w=4 is 15 -- target 10 (the linear midpoint in
    # gm_id) should land at the geometric mean of the two widths in log
    # space (linear interpolation in ln(w)).
    w = size_sweep._log_interp(1.0, 5.0, 4.0, 15.0, 10.0)
    assert w == pytest.approx(math.sqrt(1.0 * 4.0))


def _pt(w_um, gm_id):
    return {"w_um": w_um, "gm_id": gm_id}


def test_find_bracket_within_range():
    points = [_pt(1, 5), _pt(2, 10), _pt(4, 20)]
    bracket, note = size_sweep._find_bracket(points, 8)
    assert note == ""
    lo, hi = bracket
    assert lo["w_um"] == 1
    assert hi["w_um"] == 2


def test_find_bracket_below_range_returns_none():
    points = [_pt(1, 5), _pt(2, 10), _pt(4, 20)]
    bracket, note = size_sweep._find_bracket(points, 1.0)
    assert bracket is None
    assert "below" in note


def test_find_bracket_above_range_returns_none():
    points = [_pt(1, 5), _pt(2, 10), _pt(4, 20)]
    bracket, note = size_sweep._find_bracket(points, 100.0)
    assert bracket is None
    assert "exceeds" in note


def test_find_bracket_exact_hit_on_grid_point():
    points = [_pt(1, 5), _pt(2, 10), _pt(4, 20)]
    bracket, _ = size_sweep._find_bracket(points, 10.0)
    assert bracket is not None


@pytest.mark.parametrize(
    "vov,expected",
    [
        (None, "unknown"),
        (-0.05, "weak"),
        (0.0, "weak"),
        (0.05, "moderate"),
        (0.2, "strong"),
    ],
)
def test_classify_inversion(vov, expected):
    assert size_sweep._classify_inversion(vov) == expected


def test_parse_sweep_log_basic():
    log_text = (
        "KLT_SIZE_POINT 0 1.5\n"
        "@m.x1.mdev[gm] = 1.000000e-04\n"
        "@m.x1.mdev[id] = 2.000000e-05\n"
        "@m.x1.mdev[vgs] = 7.500000e-01\n"
        "KLT_SIZE_POINT 1 3.0\n"
        "@m.x1.mdev[gm] = 2.000000e-04\n"
        "@m.x1.mdev[id] = 2.000000e-05\n"
        "@m.x1.mdev[vgs] = 6.500000e-01\n"
    )
    points = size_sweep._parse_sweep_log(log_text, 2, [1.5, 3.0])
    assert points[0]["gm_s"] == pytest.approx(1e-4)
    assert points[0]["id_a"] == pytest.approx(2e-5)
    assert points[0]["vth_v"] is None
    assert points[1]["gm_s"] == pytest.approx(2e-4)


def test_parse_sweep_log_missing_point_stays_none():
    # Only one marker printed for a 2-point request (e.g. ngspice crashed
    # partway through the sweep) -- the un-run point is None, not dropped.
    log_text = "KLT_SIZE_POINT 0 1.5\n@m.x1.mdev[gm] = 1.000000e-04\n"
    points = size_sweep._parse_sweep_log(log_text, 2, [1.5, 3.0])
    assert points[0]["gm_s"] == pytest.approx(1e-4)
    assert points[1]["gm_s"] is None
    assert points[1]["w_um"] == 3.0


def test_op_point_from_confirmed_normalizes_pmos_overdrive_polarity():
    """Two PDK conventions report a PMOS operating point differently: a bare
    SPICE `level=1` device returns negative Vgs/Vth, sky130's
    `__pfet_01v8` subcircuit returns positive magnitudes. Both describe the
    same strongly-inverted device, and both must classify as `strong` --
    keying the polarity off `sign(Vth)` is what makes that true (issue #768:
    the coupled topology's mirror load is a PMOS)."""
    device = {"kind": "pmos", "l_um": 0.5, "nf": 1, "mult": 1}
    negative_convention = {
        "w_um": 4.0,
        "gm_s": -1e-4,
        "id_a": -1e-5,
        "vgs_v": -0.9,
        "vth_v": -0.5,
        "vdsat_v": None,
    }
    positive_convention = dict(negative_convention, vgs_v=1.2, vth_v=1.0)

    negative_op, _gm_id, negative_vov, _approx = size_sweep._op_point_from_confirmed(
        negative_convention, device
    )
    positive_op, _gm_id, positive_vov, _approx = size_sweep._op_point_from_confirmed(
        positive_convention, device
    )

    assert negative_vov == pytest.approx(0.4)
    assert negative_op["inversion_level"] == "strong"
    assert positive_vov == pytest.approx(0.2)
    assert positive_op["inversion_level"] == "strong"


def test_interp_gm_id_at_width_interpolates_and_clamps():
    points = [
        {"w_um": 1.0, "gm_id": 4.0},
        {"w_um": 4.0, "gm_id": 10.0},
    ]
    # Exact grid points.
    assert size_sweep._interp_gm_id_at_width(points, 1.0) == pytest.approx(4.0)
    assert size_sweep._interp_gm_id_at_width(points, 4.0) == pytest.approx(10.0)
    # Interior point: linear in ln(w). w=2 is the geometric mean of 1 and 4
    # (ln(2) is exactly halfway between ln(1) and ln(4)), so gm_id should be
    # exactly halfway between 4.0 and 10.0.
    assert size_sweep._interp_gm_id_at_width(points, 2.0) == pytest.approx(
        7.0, rel=1e-6
    )
    # Out of range clamps to the nearest endpoint rather than extrapolating.
    assert size_sweep._interp_gm_id_at_width(points, 0.1) == pytest.approx(4.0)
    assert size_sweep._interp_gm_id_at_width(points, 100.0) == pytest.approx(10.0)


def test_valid_curve_points_drops_unusable_points_and_annotates_gm_id():
    points = [
        {"w_um": 1.0, "gm_s": 1e-4, "id_a": 1e-5},
        {"w_um": 2.0, "gm_s": None, "id_a": 1e-5},
        {"w_um": 4.0, "gm_s": 3e-4, "id_a": 0.0},
    ]
    valid = size_sweep._valid_curve_points(points)

    assert [p["w_um"] for p in valid] == [1.0]
    assert valid[0]["gm_id"] == pytest.approx(10.0)
    # The dropped points are left untouched, exactly as the inline filter did.
    assert "gm_id" not in points[1] and "gm_id" not in points[2]
    assert size_sweep._point_unusable({"gm_s": 1.0, "id_a": None})
    assert size_sweep._point_unusable({"gm_s": None, "id_a": 1.0})
    assert not size_sweep._point_unusable({"gm_s": 1.0, "id_a": 1e-12})


def test_size_sweep_is_an_acyclic_leaf():
    """The leaf must never import back from the solvers that consume it
    (issue #8283) -- a back-edge into ``size``/``size_topology`` would
    re-create the cycle the split exists to remove. Covers function-level
    imports too, not just the module header."""
    source = Path(size_sweep.__file__).read_text(encoding="utf-8")
    relative_imports = {
        node.module or ""
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.ImportFrom) and node.level
    }

    assert not relative_imports & {"size", "size_topology"}, relative_imports
