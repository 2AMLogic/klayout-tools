"""`klt yield`'s per-corner `target_sigma` gate (issue #9408).

`klt yield` pools a multi-corner Monte Carlo draw into one population. The
pooled sigma-to-spec figure averages across corners, so a corner that is
below `target_sigma` on its own can hide behind a pool that passes -- and the
old "worst-case envelope" warning described that average as a bound it never
was. ``limits.target_sigma_scope: "per_corner"`` runs the same lower-bound
rule once per originating corner, on that corner's own draw.

Lives beside ``tests/test_yield.py`` rather than inside it only because that
file is at its file-size ratchet ceiling. The reader plumbing that carries
the per-sample attribution is ``tests/test_yield_sample_corners.py``.
"""

from __future__ import annotations

import importlib.util

import pytest

from _yield_corner_support import (
    _CORNER_A,
    _CORNER_B,
    _PER_CORNER,
    _grid,
    _hiding_report,
    _mc_report,
    _write_json,
)
from klayout_tools.cli import main
from klayout_tools.yield_analysis import YieldError, derive_sample_set, run_yield

requires_native = pytest.mark.skipif(
    importlib.util.find_spec("klt_yield_native") is None,
    reason=(
        "klt_yield_native is not built -- run `maturin develop --release` in "
        "native/yield/ (or `uv sync --group yield`); see "
        "docs/cli/yield.md#building-the-native-extension"
    ),
)


@requires_native
def test_per_corner_gate_fails_the_corner_the_pool_hid(tmp_path, capsys):
    """The issue's motivating case: the pooled lower bound clears `k`, one
    corner's own does not, and the measurement fails naming that corner."""
    path = _hiding_report(tmp_path)
    report = run_yield(path)
    m = report["measurements"][0]
    st = m["sigma_target"]
    assert st["met"] is False
    assert st["lower_bound"] >= 3.0
    assert [(c["corner"], c["met"]) for c in st["corners"]] == [
        (_CORNER_A, True),
        (_CORNER_B, False),
    ]
    (failing,) = [c for c in st["corners"] if c["met"] is False]
    assert failing["n"] == 2000
    assert failing["sigma_to_spec"] < 3.0 <= st["sigma_to_spec"]
    assert failing["lower_bound"] < 3.0
    assert m["status"] == report["status"] == "fail"
    assert any(
        f"corner '{_CORNER_B}'" in w and "below target_sigma 3" in w
        for w in m["warnings"]
    )
    assert main(["yield", path]) == 3
    out = capsys.readouterr().out
    assert "-> NOT met (pooled figures; verdict per corner)" in out
    assert f"corner {_CORNER_A}: n=2000" in out and out.count("-> met\n") == 1
    assert f"corner {_CORNER_B}: n=2000" in out and "lower_bound=" in out


@requires_native
def test_pooled_scope_stays_the_default_and_the_warning_stops_calling_it_a_bound(
    tmp_path,
):
    """A spec that does not opt in is unchanged: one pooled verdict, no corner
    entries, no scope in the `limits` echo -- but the pooling warning now
    says what pooling actually does."""
    path = _hiding_report(
        tmp_path, {k: v for k, v in _PER_CORNER.items() if not k.endswith("scope")}
    )
    m = run_yield(path)["measurements"][0]
    assert m["status"] == "pass"
    assert m["sigma_target"]["met"] is True
    assert "corners" not in m["sigma_target"]
    assert "target_sigma_scope" not in m["limits"]
    (warning,) = [w for w in m["warnings"] if "pooled across 2" in w]
    assert "worst-case envelope" not in warning
    assert "averages across them" in warning and "hide" in warning
    assert "target_sigma_scope" in warning


@requires_native
def test_a_named_corner_with_no_attributable_draw_is_never_a_pass(tmp_path):
    """A sample set that names a corner but attributes no sample to it: the
    corner is gated at `n = 0`, which is not a pass and not a fail."""
    path = _write_json(
        tmp_path / "s.json",
        {
            "measurements": [
                {
                    "name": "m",
                    "samples": _grid(2000, 0.0, 0.5),
                    "source_corners": [_CORNER_A, _CORNER_B],
                    "sample_corners": [_CORNER_A] * 2000,
                    "limits": _PER_CORNER,
                }
            ]
        },
    )
    st = run_yield(path)["measurements"][0]["sigma_target"]
    assert st["met"] is None and st["reason"] == "insufficient_samples"
    assert [(c["corner"], c["n"], c["met"]) for c in st["corners"]] == [
        (_CORNER_A, 2000, True),
        (_CORNER_B, 0, None),
    ]


@requires_native
def test_a_corner_only_the_attribution_names_is_gated_after_the_source_corners(
    tmp_path,
):
    """A hand-written sample set whose ``sample_corners`` names a corner
    ``source_corners`` does not (issue #9426): that corner is gated all the
    same, in a ``corners[]`` entry after the ``source_corners`` ones, and it
    counts toward the more-than-one-corner test -- so a failing one is not
    hidden behind a pool that passes."""
    path = _write_json(
        tmp_path / "s.json",
        {
            "measurements": [
                {
                    "name": "m",
                    "samples": _grid(2000, 0.0, 0.5) + _grid(2000, 0.0, 1.6),
                    "source_corners": [_CORNER_A],
                    "sample_corners": [_CORNER_A] * 2000 + [_CORNER_B] * 2000,
                    "limits": _PER_CORNER,
                }
            ]
        },
    )
    report = run_yield(path)
    m = report["measurements"][0]
    st = m["sigma_target"]
    assert [(c["corner"], c["n"], c["met"]) for c in st["corners"]] == [
        (_CORNER_A, 2000, True),
        (_CORNER_B, 2000, False),
    ]
    assert st["lower_bound"] >= 3.0
    assert st["met"] is False and report["status"] == "fail"
    assert any(f"corner '{_CORNER_B}'" in w for w in m["warnings"])


@requires_native
@pytest.mark.parametrize(("few", "n"), [([0.1], 1), ([None], 0)])
def test_a_corner_with_too_few_draws_is_never_a_pass(tmp_path, few, n):
    """One good corner plus a corner with fewer draws than `min_samples`
    (one draw, or only an errored draw) is not a pass and not a fail: the
    corner is `met: null` with a reason."""
    path = _mc_report(
        tmp_path, {_CORNER_A: _grid(2000, 0.0, 0.5), _CORNER_B: few}, _PER_CORNER
    )
    report = run_yield(path)
    st = report["measurements"][0]["sigma_target"]
    corner = st["corners"][1]
    assert corner == {
        "corner": _CORNER_B,
        "n": n,
        "sigma_to_spec": None,
        "lower_bound": None,
        "met": None,
        "reason": "insufficient_samples",
    }
    assert st["corners"][0]["met"] is True
    assert st["met"] is None
    assert st["reason"] == "insufficient_samples"
    assert report["status"] == "insufficient_evidence"
    assert main(["yield", path, "--format", "json"]) == 4


@requires_native
def test_min_samples_sets_the_per_corner_floor(tmp_path):
    """The floor is the request's own `min_samples`: raise it and a corner
    with plenty of draws by the default becomes insufficient evidence."""
    path = _mc_report(
        tmp_path,
        {_CORNER_A: _grid(500, 0.0, 0.5), _CORNER_B: _grid(60, 0.0, 0.5)},
        _PER_CORNER,
    )
    assert run_yield(path)["measurements"][0]["status"] == "pass"
    limits = _write_json(
        tmp_path / "limits.json",
        {"min_samples": 100, "measurements": {"vref": _PER_CORNER}},
    )
    report = run_yield(path, limits_path=limits)
    st = report["measurements"][0]["sigma_target"]
    assert st["met"] is None and st["reason"] == "insufficient_samples"
    assert [(c["corner"], c["n"], c["met"]) for c in st["corners"]] == [
        (_CORNER_A, 500, True),
        (_CORNER_B, 60, None),
    ]


@requires_native
def test_a_failing_corner_outranks_an_unevaluable_one(tmp_path):
    path = _mc_report(
        tmp_path,
        {
            _CORNER_A: _grid(2000, 0.0, 0.5),
            _CORNER_B: [0.1],
            "ff/1.950V/-40C": _grid(2000, 0.0, 1.6),
        },
        _PER_CORNER,
    )
    report = run_yield(path)
    st = report["measurements"][0]["sigma_target"]
    assert st["met"] is False and "reason" not in st
    assert [c["met"] for c in st["corners"]] == [True, None, False]
    assert report["status"] == "fail"


@requires_native
def test_per_corner_scope_without_attribution_is_not_evaluable(tmp_path):
    """A hand-written sample set that names several corners but cannot say
    which sample came from which: never a pass, and never a silent pooled
    verdict either."""
    path = _write_json(
        tmp_path / "s.json",
        {
            "measurements": [
                {
                    "name": "m",
                    "samples": _grid(1000, 0.0, 0.5),
                    "source_corners": [_CORNER_A, _CORNER_B],
                    "limits": _PER_CORNER,
                }
            ]
        },
    )
    report = run_yield(path)
    st = report["measurements"][0]["sigma_target"]
    assert st["met"] is None
    assert st["reason"] == "attribution_missing"
    assert "corners" not in st
    assert report["status"] == "insufficient_evidence"
    assert any("sample_corners" in w for w in report["measurements"][0]["warnings"])


@requires_native
def test_a_single_corner_draw_is_judged_once_and_emits_no_corner_entries(tmp_path):
    path = _mc_report(tmp_path, {_CORNER_A: _grid(2000, 0.0, 0.5)}, _PER_CORNER)
    m = run_yield(path)["measurements"][0]
    assert m["status"] == "pass"
    assert "corners" not in m["sigma_target"]
    assert m["limits"]["target_sigma_scope"] == "per_corner"


@requires_native
def test_a_scope_with_no_target_sigma_is_an_error(tmp_path):
    path = _write_json(
        tmp_path / "s.json",
        {
            "measurements": [
                {
                    "name": "m",
                    "samples": _grid(50),
                    "limits": {
                        "min": -4.0,
                        "max": 4.0,
                        "target_sigma_scope": "per_corner",
                    },
                }
            ]
        },
    )
    with pytest.raises(
        YieldError, match="target_sigma_scope .* no limits.target_sigma"
    ):
        run_yield(path)


@requires_native
def test_derived_sample_set_feeds_the_per_corner_gate_end_to_end(tmp_path):
    """`klt yield-samples` (and `klt yield-campaign` with a negative control)
    hand `klt yield` a derived document: the gate must survive that hop."""
    nominal = _hiding_report(tmp_path)
    control = _mc_report(
        tmp_path,
        {_CORNER_A: _grid(40, 0.5, 0.5)},
        {"min": -4.0, "max": 4.0},
        filename="control.json",
    )
    derived = _write_json(
        tmp_path / "derived.json", derive_sample_set(nominal, control, description="d")
    )
    report = run_yield(derived)
    st = report["measurements"][0]["sigma_target"]
    assert report["status"] == "fail"
    assert [(c["corner"], c["met"]) for c in st["corners"]] == [
        (_CORNER_A, True),
        (_CORNER_B, False),
    ]
