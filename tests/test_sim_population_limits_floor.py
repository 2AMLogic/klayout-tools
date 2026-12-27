"""Monte Carlo dispersion floor: ``population_limits.min_k_sigma`` (#11153)."""

import json

import pytest

from klayout_tools import sim, sim_population_limits
from klayout_tools.cli import main
from test_sim import (
    _VOUT_MEAS,
    _mc_request,
    _sampled_corner,
    _stub_subprocess_values,
)
from test_sim_population_limits import _population_rollup

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)


# --------------------------------------------------------------------------- #
# `min_k_sigma` -- a floor the dispersion must exceed (#11153)
# --------------------------------------------------------------------------- #


# "flat" never varied; "wide" has k*sigma = 3*sqrt(2) ~ 4.243.
_POP_ONE_FLAT = {"wide": [4.0, 6.0], "flat": [5.0, 5.0]}


def _statuses(pop):
    return {c["corner_id"]: (c["status"], c["failed_bound"]) for c in pop["by_corner"]}


def test_min_k_sigma_passes_populations_that_varied():
    entry = _population_rollup({"a": [4.0, 6.0]}, {"min_k_sigma": 0.0})

    pop = entry["monte_carlo"]["population_limits"]
    assert pop["min"] == 0.0
    assert pop["max"] is None
    assert pop["status"] == "pass"
    assert pop["margin"] == pytest.approx(3.0 * (2.0**0.5))
    assert _statuses(pop) == {"a": ("pass", None)}
    assert entry["status"] == "pass"


def test_min_k_sigma_one_flat_corner_fails_the_measurement():
    entry = _population_rollup(_POP_ONE_FLAT, {"min_k_sigma": 0.0})

    pop = entry["monte_carlo"]["population_limits"]
    assert _statuses(pop) == {"wide": ("pass", None), "flat": ("fail", "min")}
    assert pop["status"] == "fail"
    assert pop["worst_corner"] == "flat"
    assert pop["margin"] == 0.0  # the floor is strict: a margin of 0 fails it
    assert entry["status"] == "fail"


def test_min_k_sigma_value_equal_to_the_floor_fails():
    # Samples [4, 5, 6] have sigma exactly 1, so k*sigma is exactly 3.
    per_corner = {"a": [4.0, 5.0, 6.0]}

    at = _population_rollup(per_corner, {"min_k_sigma": 3.0})
    below = _population_rollup(per_corner, {"min_k_sigma": 2.999})

    assert at["monte_carlo"]["population_limits"]["status"] == "fail"
    assert below["monte_carlo"]["population_limits"]["status"] == "pass"


def test_min_k_sigma_does_not_grade_the_pooled_population():
    # Every corner is flat; only the corner-to-corner spread is nonzero.
    entry = _population_rollup({"a": [1.0, 1.0], "b": [9.0, 9.0]}, {"min_k_sigma": 0})

    assert entry["monte_carlo"]["stddev"] > 0
    assert entry["monte_carlo"]["population_limits"]["status"] == "fail"
    assert entry["status"] == "fail"


def test_min_and_max_k_sigma_say_which_bound_each_corner_failed():
    per_corner = {"ok": [4.5, 5.5], "wide": [3.0, 7.0], "flat": [5.0, 5.0]}
    entry = _population_rollup(per_corner, {"min_k_sigma": 1.0, "max_k_sigma": 5.0})

    pop = entry["monte_carlo"]["population_limits"]
    assert (pop["min"], pop["max"]) == (1.0, 5.0)
    assert _statuses(pop) == {
        "ok": ("pass", None),
        "wide": ("fail", "max"),
        "flat": ("fail", "min"),
    }
    by = {c["corner_id"]: c for c in pop["by_corner"]}
    # The distance to the nearest declared bound.
    assert by["ok"]["margin"] == pytest.approx(3.0 * (0.5**0.5) - 1.0)
    assert by["wide"]["margin"] == pytest.approx(5.0 - 3.0 * (8.0**0.5))
    assert by["flat"]["margin"] == pytest.approx(-1.0)
    assert pop["worst_corner"] == "wide"
    assert entry["status"] == "fail"


def test_min_k_sigma_failing_corner_is_worst_over_a_tied_passing_one():
    # "edge" sits exactly on the ceiling (margin 0, pass); "flat" sits exactly
    # on the floor (margin 0, fail) and comes second in corner order.
    entry = _population_rollup(
        {"edge": [4.0, 5.0, 6.0], "flat": [5.0, 5.0, 5.0]},
        {"min_k_sigma": 0.0, "max_k_sigma": 3.0},
    )

    pop = entry["monte_carlo"]["population_limits"]
    assert pop["margin"] == 0.0
    assert pop["worst_corner"] == "flat"


@pytest.mark.parametrize("variance", [2.0, 9.0])
def test_min_k_sigma_spread_within_quantization_variance_fails(variance):
    # sigma^2 of [4, 6] is 2, but the rounded `stddev` squares to 2 + 4e-16.
    entry = _population_rollup(
        {"a": [4.0, 6.0]}, {"min_k_sigma": 0.0, "quantization_variance": variance}
    )

    pop = entry["monte_carlo"]["population_limits"]
    assert pop["by_corner"][0]["value"] == 0.0
    assert pop["status"] == "fail"
    assert entry["status"] == "fail"


def test_min_k_sigma_applies_to_the_spread_above_quantization_variance():
    entry = _population_rollup(
        {"a": [4.0, 6.0]}, {"min_k_sigma": 0.0, "quantization_variance": 1.0}
    )

    pop = entry["monte_carlo"]["population_limits"]
    assert pop["by_corner"][0]["value"] == pytest.approx(3.0)
    assert pop["status"] == "pass"


@pytest.mark.parametrize(
    "per_corner",
    [
        {"a": [4.0, 6.0], "b": [5.0]},  # one corner short of samples
        {"a": [5.0], "b": [7.0]},  # none gradable
    ],
)
def test_min_k_sigma_ungraded_corner_is_not_a_pass(per_corner):
    entry = _population_rollup(per_corner, {"min_k_sigma": 0.0})

    pop = entry["monte_carlo"]["population_limits"]
    assert pop["status"] is None
    assert _statuses(pop)["b"] == (None, None)
    assert entry["status"] == "inconclusive"


def test_min_k_sigma_graded_failure_outranks_an_ungraded_corner():
    entry = _population_rollup({"a": [5.0, 5.0], "b": [5.0]}, {"min_k_sigma": 0.0})

    assert entry["monte_carlo"]["population_limits"]["status"] == "fail"
    assert entry["status"] == "fail"


def test_min_k_sigma_window_failure_outranks_an_ungraded_corner():
    entry = _population_rollup(
        {"a": [4.0, 6.0], "b": [5.0]},
        {"min_k_sigma": 0.0},
        limits={"min": 4.5, "max": 5.5},
    )

    assert entry["monte_carlo"]["sigma_window"]["status"] == "fail"
    assert entry["status"] == "fail"


@pytest.mark.parametrize(
    ("samples", "status"), [([5.0, 5.0, None], "error"), ([5.0, None], "error")]
)
def test_min_k_sigma_error_outranks_the_floor(samples, status):
    entry = _population_rollup({"a": samples}, {"min_k_sigma": 0.0})

    assert entry["status"] == status


def test_min_k_sigma_inconclusive_outranks_the_floor_failure():
    corners = [_sampled_corner("a", i, 5.0) for i in range(3)]
    corners[1]["measurements"][0]["status"] = "inconclusive"
    (entry,) = sim._rollup_measurements(
        [{"name": "vref", "population_limits": {"min_k_sigma": 0.0}}],
        corners,
        {
            "quantiles": sim.DEFAULT_MC_QUANTILES,
            "k_sigma": 3.0,
            "window_scope": "pooled",
        },
    )

    assert entry["monte_carlo"]["population_limits"]["status"] == "fail"
    assert entry["status"] == "inconclusive"


def test_max_k_sigma_alone_keeps_its_output_shape():
    entry = _population_rollup({"a": [5.0, 5.0], "b": [5.0]}, {"max_k_sigma": 1.0})

    assert entry["monte_carlo"]["population_limits"] == {
        "statistic": "k_sigma",
        "k": 3.0,
        "max": 1.0,
        "status": "pass",
        "margin": 1.0,
        "worst_corner": "a",
        "by_corner": [
            {"corner_id": "a", "value": 0.0, "margin": 1.0, "status": "pass"},
            {"corner_id": "b", "value": None, "margin": None, "status": None},
        ],
    }
    assert entry["status"] == "pass"


@pytest.mark.parametrize(
    ("samples", "status"),
    [([0.1] * 7, "pass"), ([0.1] * 6 + [0.1000001], "fail")],
)
def test_max_k_sigma_zero_with_k_one_requires_exact_repetition(samples, status):
    entry = _population_rollup({"a": samples}, {"max_k_sigma": 0.0}, k_sigma=1.0)

    assert entry["monte_carlo"]["population_limits"]["status"] == status


@pytest.mark.parametrize(
    ("declared", "normalised"),
    [
        (
            {"max_k_sigma": 1},
            {"max_k_sigma": 1.0, "quantization_variance": None},
        ),
        (
            {"min_k_sigma": 0, "max_k_sigma": None},
            {"min_k_sigma": 0.0, "quantization_variance": None},
        ),
    ],
)
def test_population_limits_normalised_form_revalidates(declared, normalised):
    # A remote worker validates the normalised form again, so an undeclared
    # bound gets no key.
    spec = {"name": "vref", "population_limits": declared}
    mc_spec = {"k_sigma": 3.0}

    sim_population_limits.validate_spec(spec, mc_spec)
    assert spec["population_limits"] == normalised
    sim_population_limits.validate_spec(spec, mc_spec)
    assert spec["population_limits"] == normalised


@pytest.mark.parametrize(("run_wide", "override"), [(0.0, None), (3.0, 0.0)])
def test_run_sim_min_k_sigma_with_resolved_k_zero_raises(tmp_path, run_wide, override):
    measurement = {**_VOUT_MEAS, "population_limits": {"min_k_sigma": 0.0}}
    if override is not None:
        measurement["k_sigma"] = override
    request = _mc_request(
        tmp_path,
        {"n": 2, "seed": 1, "vary": "mismatch", "k_sigma": run_wide},
        measurements=[measurement],
    )

    with pytest.raises(sim.SimError, match="min_k_sigma needs a k_sigma above 0"):
        sim.run_sim(str(request))


def test_run_sim_min_k_sigma_accepts_an_override_above_run_wide_zero(
    tmp_path, monkeypatch
):
    request = _mc_request(
        tmp_path,
        {"n": 2, "seed": 1, "vary": "mismatch", "k_sigma": 0},
        measurements=[
            {**_VOUT_MEAS, "k_sigma": 1, "population_limits": {"min_k_sigma": 0}}
        ],
    )
    _stub_subprocess_values(monkeypatch, "vout", [1.0, 3.0])

    report = sim.run_sim(str(request))

    assert report["status"] == "pass"


@pytest.mark.parametrize(
    ("population_limits", "line"),
    [
        ({"min_k_sigma": 0}, "population 3*sigma > 0.0 [fail]"),
        (
            {"min_k_sigma": 0.5, "max_k_sigma": 5},
            "population 0.5 < 3*sigma <= 5.0 [fail]",
        ),
        ({"max_k_sigma": 5}, "population 3*sigma <= 5.0 [pass]"),
    ],
)
def test_cli_sim_text_shows_the_declared_bounds(
    tmp_path, monkeypatch, capsys, population_limits, line
):
    request = _mc_request(
        tmp_path,
        {"n": 2, "seed": 1, "vary": "mismatch", "k_sigma": 3.0},
        measurements=[{**_VOUT_MEAS, "population_limits": population_limits}],
    )
    _stub_subprocess_values(monkeypatch, "vout", [1.0, 1.0])

    main(["sim", str(request), "--format", "text"])

    assert line in capsys.readouterr().out


def test_cli_sim_min_k_sigma_ungraded_exits_4(tmp_path, monkeypatch, capsys):
    request = _mc_request(
        tmp_path,
        {"n": 1, "seed": 1, "vary": "mismatch", "k_sigma": 3.0},
        measurements=[{**_VOUT_MEAS, "population_limits": {"min_k_sigma": 0}}],
    )
    _stub_subprocess_values(monkeypatch, "vout", [1.0])

    assert main(["sim", str(request), "--format", "json"]) == 4

    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "inconclusive"
    assert payload["measurements"][0]["status"] == "inconclusive"
