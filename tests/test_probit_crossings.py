"""Tests for the distribution-free crossings and ``link_consistent`` flag of
``klt yield-threshold`` (issue #10231)."""

from __future__ import annotations

import json
import math
import random
import re
from fractions import Fraction

import pytest

from klayout_tools import probit, probit_empirical
from klayout_tools.cli import main

#: The latch-offset corner from the issue: a sharper step than a normal CDF,
#: with one non-monotone adjacent pair (0.30 V -> 0.35 V).
ISSUE_LEVELS = [
    (0.30, 40, 6),
    (0.35, 40, 3),
    (0.40, 40, 29),
    (0.45, 40, 30),
    (0.50, 40, 40),
]


def _records(levels):
    out = []
    for s, n, k in levels:
        out += [{"stimulus": s, "outcome": True}] * k
        out += [{"stimulus": s, "outcome": False}] * (n - k)
    return out


def _corner(levels, confidence=0.95):
    records = [(f"records[{i}]", r) for i, r in enumerate(_records(levels))]
    return probit.fit_corner(
        "c",
        records,
        confidence=confidence,
        target_error_rate=None,
        threshold=None,
        outcome_when="above",
    )


def _sample(mu, sigma, levels, n, seed):
    rng = random.Random(seed)
    return [(float(s), rng.gauss(mu, sigma) < s) for s in levels for _ in range(n)]


def _well_fit_levels(seed=7):
    return probit.group_levels(
        _sample(0.4, 2.0, [0.5 * x for x in range(-12, 13)], 60, seed)
    )


def _interp(stimuli, curve, p):
    """Solve the bracketing line equation using exact rational arithmetic."""
    if not curve or curve[0] >= p:
        return None
    for j in range(1, len(curve)):
        if curve[j] >= p:
            x0, x1 = map(Fraction, stimuli[j - 1 : j + 1])
            y0, y1 = map(Fraction, curve[j - 1 : j + 1])
            slope = (y1 - y0) / (x1 - x0)
            intercept = y1 - slope * x1
            return float((Fraction(p) - intercept) / slope)
    return None


def _cp_oracle(k, n, alpha=0.05):
    """Clopper-Pearson bounds from the exact binomial tails: an independent
    route to the interval the implementation gets from the incomplete-beta
    continued fraction.

    ``P(X >= k | p) = alpha/2`` at the lower bound and ``P(X <= k | p) =
    alpha/2`` at the upper bound; each tail is monotone in ``p``.
    """

    def cdf(p, x):
        return sum(math.comb(n, i) * p**i * (1 - p) ** (n - i) for i in range(x + 1))

    def bisect(fn):
        """Root of a predicate that is ``True`` below it and ``False`` above."""
        lo, hi = 0.0, 1.0
        for _ in range(200):
            mid = 0.5 * (lo + hi)
            lo, hi = (mid, hi) if fn(mid) else (lo, mid)
        return 0.5 * (lo + hi)

    lower = 0.0 if k == 0 else bisect(lambda p: 1 - cdf(p, k - 1) < alpha / 2)
    upper = 1.0 if k == n else bisect(lambda p: cdf(p, k) > alpha / 2)
    return lower, upper


def _assert_bound(actual, expected, *, rel=None):
    if expected is None:
        assert actual is None
    else:
        assert actual == pytest.approx(expected, abs=1e-9, rel=rel)


def _crossings(levels):
    return probit_empirical.empirical_crossings(
        [
            {
                "stimulus": s,
                "proportion": k / n,
                "ci": probit.clopper_pearson(k, n, 0.95),
            }
            for s, n, k in levels
        ]
    )


def test_issue_corner_crossings_match_the_hand_computed_values():
    crossings = _crossings(ISSUE_LEVELS)
    assert set(crossings) == {"p16", "p50", "p84"}
    assert crossings["p16"]["stimulus"] == pytest.approx(0.3565, abs=1e-3)
    assert crossings["p50"]["stimulus"] == pytest.approx(0.3827, abs=1e-3)
    assert crossings["p84"]["stimulus"] == pytest.approx(0.468, abs=1e-3)


def test_crossing_ci_runs_the_same_rule_on_the_clopper_pearson_curves():
    """The CP upper curve reaches the target first and bounds the stimulus
    from below; the CP lower curve reaches it last and bounds from above."""
    crossings = _crossings(ISSUE_LEVELS)
    stimuli = [s for s, _, _ in ISSUE_LEVELS]
    oracle = [_cp_oracle(k, n) for _, n, k in ISSUE_LEVELS]
    upper_curve = [hi for _, hi in oracle]
    lower_curve = [lo for lo, _ in oracle]
    for name, p in (("p16", 0.16), ("p50", 0.5), ("p84", 0.84)):
        ci = crossings[name]["ci"]
        assert len(ci) == 2
        _assert_bound(ci[0], _interp(stimuli, upper_curve, p))
        _assert_bound(ci[1], _interp(stimuli, lower_curve, p))
    p50 = crossings["p50"]
    assert p50["ci"][0] < p50["stimulus"] < p50["ci"][1]


def test_a_bound_is_null_when_its_curve_does_not_straddle_the_target():
    """Every level's CP upper bound is already >= 0.16, so the upper curve has
    no bracketing level below the target: the lower stimulus bound is open."""
    crossings = _crossings(ISSUE_LEVELS)
    assert crossings["p16"]["ci"][0] is None
    assert crossings["p16"]["ci"][1] is not None


def test_the_first_crossing_defines_a_non_monotone_pair():
    """0.4 -> 0.2 -> 0.6: the first pair straddling 0.5 is (0.2, 0.6)."""
    crossings = _crossings([(0.0, 10, 4), (1.0, 10, 2), (2.0, 10, 6)])
    assert crossings["p50"]["stimulus"] == pytest.approx(1.75)


def test_flat_proportions_equal_to_the_target_cross_at_that_level():
    crossings = _crossings([(0.0, 10, 2), (1.0, 10, 5), (2.0, 10, 5)])
    assert crossings["p50"]["stimulus"] == pytest.approx(1.0)


@pytest.mark.parametrize(
    ("levels", "null_keys"),
    [
        pytest.param(
            [(0.0, 10, 6), (1.0, 10, 7)],
            {"p16", "p50", "p84"},
            id="first-level-already-above",
        ),
        pytest.param(
            [(0.0, 10, 1), (1.0, 10, 3), (2.0, 10, 5)], {"p84"}, id="never-reached"
        ),
        pytest.param([(0.0, 10, 5)], {"p16", "p50", "p84"}, id="single-level"),
        pytest.param([], {"p16", "p50", "p84"}, id="no-samples"),
    ],
)
def test_crossings_are_null_when_the_curve_never_straddles(levels, null_keys):
    crossings = _crossings(levels)
    assert set(crossings) == {"p16", "p50", "p84"}
    assert {k for k, v in crossings.items() if v is None} == null_keys
    assert all(set(v) == {"stimulus", "ci"} for v in crossings.values() if v)


def test_crossing_ci_brackets_the_estimate_and_quantiles_stay_ordered():
    """Random (so non-monotone) counts: a bound that exists brackets the
    estimate, and p16 <= p50 <= p84 whenever they are all defined."""
    rng = random.Random(10231)
    seen = 0
    for _ in range(200):
        levels = [(float(s), 40, rng.randint(0, 40)) for s in range(6)]
        crossings = _crossings(levels)
        stimuli = []
        for entry in crossings.values():
            if entry is None:
                continue
            seen += 1
            lo, hi = entry["ci"]
            assert lo is None or lo <= entry["stimulus"]
            assert hi is None or entry["stimulus"] <= hi
            stimuli.append(entry["stimulus"])
        assert stimuli == sorted(stimuli)
    assert seen > 200


def test_issue_corner_converges_but_rejects_the_link():
    corner = _corner(ISSUE_LEVELS)
    assert corner["fit"]["status"] == "ok"
    gof = corner["goodness_of_fit"]
    assert gof["p_value"] < 0.05
    assert gof["link_consistent"] is False
    assert gof["reliable"] is False
    assert corner["crossings"]["p50"]["stimulus"] == pytest.approx(0.383, abs=1e-3)
    assert set(corner) == {
        "name",
        "n_samples",
        "excluded",
        "levels",
        "fit",
        "goodness_of_fit",
        "crossings",
        "target",
    }


def test_well_fit_corner_is_link_consistent_and_its_p50_lies_in_the_mu_interval():
    corner = _corner(_well_fit_levels())
    assert corner["fit"]["status"] == "ok"
    assert corner["goodness_of_fit"]["link_consistent"] is True
    p50 = corner["crossings"]["p50"]["stimulus"]
    mu_ci = corner["fit"]["mu_ci"]
    assert mu_ci["lower"] <= p50 <= mu_ci["upper"]


def test_link_consistent_tests_the_p_value_against_one_minus_confidence():
    """A mild misfit (0.05 < p < 0.5): the verdict follows the confidence."""
    levels = probit.group_levels(_sample(0.0, 1.5, range(-4, 5), 40, seed=3))
    fit = probit.fit_probit(levels)
    gof = probit.goodness_of_fit(levels, fit["mu"], fit["sigma"], 0.95)
    p = gof["p_value"]
    assert 0.05 < p < 0.5
    assert gof["link_consistent"] is True
    rejected = probit.goodness_of_fit(levels, fit["mu"], fit["sigma"], 0.5)
    assert rejected["link_consistent"] is False
    assert rejected["p_value"] == p


@pytest.mark.parametrize("confidence", [0.9, 0.95, 0.99])
def test_link_consistent_holds_at_a_p_value_exactly_one_minus_confidence(
    monkeypatch, confidence
):
    """Equality is not a rejection: the verdict is ``p_value >= 1 - confidence``.

    ``chi2_sf`` is stubbed to the *computed* boundary because the decimal does
    not round-trip: at ``confidence = 0.95`` the verdict compares against
    ``0.050000000000000044``, so a literal ``0.05`` is below it and rejects.
    """
    fit = probit.fit_probit(ISSUE_LEVELS)
    assert fit["status"] == "ok"
    boundary = 1.0 - confidence
    monkeypatch.setattr(probit, "chi2_sf", lambda pearson, dof: boundary)
    gof = probit.goodness_of_fit(ISSUE_LEVELS, fit["mu"], fit["sigma"], confidence)
    assert gof["dof"] > 0
    assert gof["p_value"] == boundary
    assert gof["link_consistent"] is True


def test_link_consistent_is_null_when_there_is_no_p_value():
    levels = [(0.0, 50, 10), (1.0, 50, 40)]
    fit = probit.fit_probit(levels)
    gof = probit.goodness_of_fit(levels, fit["mu"], fit["sigma"], 0.95)
    assert gof["dof"] == 0 and gof["p_value"] is None
    assert gof["link_consistent"] is None


@pytest.mark.parametrize(
    ("levels", "status"),
    [
        pytest.param(
            [(0.0, 10, 0), (1.0, 10, 0), (2.0, 10, 10)], probit.STATUS_SEPARATED
        ),
        pytest.param([(0.0, 10, 0), (1.0, 10, 0)], probit.STATUS_ALL_ONE_OUTCOME),
        pytest.param(
            [(0.0, 10, 8), (1.0, 10, 5), (2.0, 10, 2), (3.0, 10, 9), (4.0, 10, 1)],
            probit.STATUS_NON_INCREASING,
        ),
        pytest.param([], probit.STATUS_NO_SAMPLES),
    ],
)
def test_crossings_need_no_fit(levels, status):
    corner = _corner(levels)
    assert corner["fit"]["status"] == status
    assert corner["goodness_of_fit"] is None
    assert set(corner["crossings"]) == {"p16", "p50", "p84"}


def test_separated_data_still_gets_the_midpoint_of_its_transition():
    corner = _corner([(0.0, 10, 0), (1.0, 10, 0), (2.0, 10, 10)])
    assert corner["crossings"]["p50"]["stimulus"] == pytest.approx(1.5)


def test_fit_corner_computes_each_level_interval_once(monkeypatch):
    calls = []
    original = probit.clopper_pearson

    def counted(k, n, confidence):
        calls.append((k, n, confidence))
        return original(k, n, confidence)

    monkeypatch.setattr(probit, "clopper_pearson", counted)
    monkeypatch.setattr(probit_empirical, "clopper_pearson", counted)
    _corner(ISSUE_LEVELS)
    assert calls == [(k, n, 0.95) for _, n, k in ISSUE_LEVELS]


def test_clopper_pearson_family_is_reachable_from_probit_and_unchanged():
    assert probit.clopper_pearson is probit_empirical.clopper_pearson
    assert probit.resolvable_error_rate is probit_empirical.resolvable_error_rate
    for k in (3, 6, 29, 30, 40):
        oracle = _cp_oracle(k, 40)
        bounds = probit_empirical.clopper_pearson(k, 40, 0.95)
        _assert_bound(bounds[0], oracle[0])
        _assert_bound(bounds[1], oracle[1])


def _write(tmp_path, doc):
    path = tmp_path / "records.json"
    path.write_text(json.dumps(doc))
    return str(path)


@pytest.mark.parametrize("n", [1, 40])
def test_cli_crossings_are_finite_across_extreme_stimuli(tmp_path, capsys, n):
    levels = [(-1e308, n, 0), (1e308, n, n)]
    path = _write(tmp_path, {"records": _records(levels)})
    assert main(["yield-threshold", path, "--format", "json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    json.dumps(payload, allow_nan=False)
    crossings = payload["corners"][0]["crossings"]
    assert crossings["p16"]["stimulus"] == pytest.approx(-6.8e307)
    assert crossings["p50"]["stimulus"] == 0.0
    assert crossings["p84"]["stimulus"] == pytest.approx(6.8e307)
    bounds = [_cp_oracle(k, n) for _, n, k in levels]
    for name, p in (("p16", 0.16), ("p50", 0.5), ("p84", 0.84)):
        lower, upper = crossings[name]["ci"]
        stimuli = [-1e308, 1e308]
        _assert_bound(lower, _interp(stimuli, [hi for _, hi in bounds], p), rel=1e-12)
        _assert_bound(upper, _interp(stimuli, [lo for lo, _ in bounds], p), rel=1e-12)


def test_cli_crossing_preserves_exact_measured_stimulus(tmp_path, capsys):
    path = _write(tmp_path, {"records": _records([(-1.0, 1, 0), (1e-17, 2, 1)])})
    assert main(["yield-threshold", path, "--format", "json"]) == 0
    crossings = json.loads(capsys.readouterr().out)["corners"][0]["crossings"]
    assert crossings["p50"]["stimulus"] == 1e-17


def _corner_chunks(text):
    starts = list(re.finditer(r"^corner (\S+):", text, re.M))
    return {
        m.group(1): text[
            m.start() : starts[i + 1].start() if i + 1 < len(starts) else len(text)
        ]
        for i, m in enumerate(starts)
    }


def test_cli_json_and_text_report_crossings_and_the_link_verdict(tmp_path, capsys):
    path = _write(
        tmp_path,
        {
            "corners": [
                {"name": "ff", "records": _records(ISSUE_LEVELS)},
                {"name": "tt", "records": _records(_well_fit_levels())},
            ]
        },
    )
    assert main(["yield-threshold", path, "--format", "json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema_version"] == 1
    ff, tt = payload["corners"]
    assert ff["goodness_of_fit"]["link_consistent"] is False
    assert tt["goodness_of_fit"]["link_consistent"] is True
    assert ff["crossings"]["p50"]["stimulus"] == pytest.approx(0.383, abs=1e-3)

    assert main(["yield-threshold", path]) == 0
    chunks = _corner_chunks(capsys.readouterr().out)
    assert re.search(r"^ +gof: .*p=\S+ \(.*\) link rejected$", chunks["ff"], re.M)
    assert "link rejected" not in chunks["tt"]
    pattern = (
        r"^  crossings: p16 (\S+) \[([^\]]+)\]  p50 (\S+) \[([^\]]+)\]  "
        r"p84 (\S+) \[([^\]]+)\]$"
    )
    for name, corner in (("ff", ff), ("tt", tt)):
        match = re.search(pattern, chunks[name], re.M)
        assert match, chunks[name]
        cells = []
        for key in ("p16", "p50", "p84"):
            entry = corner["crossings"][key]
            if entry is None:
                cells += ["n/a", "n/a, n/a"]
            else:
                fmt = lambda v: "n/a" if v is None else f"{v:.6g}"  # noqa: E731
                cells += [
                    fmt(entry["stimulus"]),
                    ", ".join(fmt(v) for v in entry["ci"]),
                ]
        assert match.groups() == tuple(cells)


def test_cli_text_keeps_the_crossings_line_for_a_degenerate_corner(tmp_path, capsys):
    records = [
        {"stimulus": float(s), "outcome": False} for s in range(3) for _ in range(10)
    ]
    path = _write(tmp_path, {"records": records})
    assert main(["yield-threshold", path]) == 0
    out = capsys.readouterr().out
    assert "fit: all_one_outcome" in out
    assert (
        "  crossings: p16 n/a [n/a, n/a]  p50 n/a [n/a, n/a]  p84 n/a [n/a, n/a]" in out
    )
    assert main(["yield-threshold", path, "--format", "json"]) == 0
    corner = json.loads(capsys.readouterr().out)["corners"][0]
    assert corner["crossings"] == {"p16": None, "p50": None, "p84": None}
