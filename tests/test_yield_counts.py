"""`klt yield`'s count-input grading (issue #9989): per-operating-point binary
counts, each criterion compared at full precision against its literal
threshold.

A sample-array measurement can only grade what ``limits.target_yield``
expresses -- the lower confidence bound, inclusively -- so a count entry
instead names the statistic it compares (the observed fraction, or an endpoint
of the two-sided exact binomial interval) with a strict or inclusive
comparator. The sample-array comparison it complements is pinned here too.
The reader is ``tests/test_yield_count_reader.py``; both files live beside
``tests/test_yield.py`` only because that file is at its file-size ratchet
ceiling. The grading tier skips itself, never silently passes, without
``klt_yield_native``.
"""

from __future__ import annotations

import importlib.util
import json
import math
import os
from statistics import NormalDist

import pytest

from _yield_count_support import (
    CONTROL,
    DELIVERY_HIGH,
    DELIVERY_LOW,
    POINT,
    count_doc,
    criterion,
    loss,
    sample_set,
    two_criterion_point,
)
from klayout_tools.cli import main
from klayout_tools.yield_analysis import YieldError, run_yield

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXAMPLES = os.path.join(REPO_ROOT, "examples", "yield")

requires_native = pytest.mark.skipif(
    importlib.util.find_spec("klt_yield_native") is None,
    reason=(
        "klt_yield_native is not built -- run `maturin develop --release` in "
        "native/yield/ (or `uv sync --group yield`); see "
        "docs/cli/yield.md#building-the-native-extension"
    ),
)

_CONTROL_HIGH = 0.3084971078187605


def _run_json(tmp_path, capsys, criteria, extra=None, filename="counts.json"):
    code = main(
        [
            "yield",
            count_doc(tmp_path, criteria, extra, filename=filename),
            "--format",
            "json",
        ]
    )
    return code, json.loads(capsys.readouterr().out)


def _estimate(fraction, low, high, n):
    return {
        "method": "clopper-pearson",
        "estimate": fraction,
        "confidence": 0.95,
        "confidence_interval": {"low": low, "high": high},
        "n": n,
    }


@requires_native
def test_two_count_criteria_grade_through_the_cli_on_their_own_denominators(
    tmp_path, capsys
):
    """The documented two-criterion example: 39/40 packets delivered cannot
    claim 0.975 at 95% confidence, while 2 losses in 100 attempted transactions
    meet an observed ceiling of 0.02 on equality."""
    code, payload = _run_json(
        tmp_path,
        capsys,
        two_criterion_point(),
        {
            "seed": 20261219,
            "stop": {"outcome": "capped", "cap": 1000},
            "negative_control": {**CONTROL, "description": "ack gated off"},
        },
    )
    assert code == 3
    assert payload["status"] == "fail"
    assert payload["measurements"] == []
    assert payload["measurement_count"] == 0
    assert payload["source"]["sample_count"] == 140
    assert not any(
        "no measurement declared a target_yield" in w for w in payload["warnings"]
    )
    assert not any(
        "no measurement declared a negative_control" in w for w in payload["warnings"]
    )

    (point,) = payload["operating_points"]
    assert point["name"] == POINT
    assert point["status"] == "fail"
    assert point["seed"] == 20261219
    assert point["stop"] == {"outcome": "capped", "cap": 1000}
    assert point["negative_control"] == {
        **CONTROL,
        "description": "ack gated off",
        "estimate": _estimate(0.0, 0.0, _CONTROL_HIGH, 10),
    }

    delivery, transaction_loss = point["criteria"]
    assert delivery == {
        "name": "delivery",
        "unit": "packet",
        "numerator": 39,
        "denominator": 40,
        "statistic": "lower_bound",
        "value": DELIVERY_LOW,
        "comparator": ">=",
        "threshold": 0.975,
        "verdict": "fail",
        "estimate": _estimate(0.975, DELIVERY_LOW, DELIVERY_HIGH, 40),
        "sample_size": {
            "n": 40,
            "observed_ci_halfwidth": 0.06547655677535802,
            "target_ci_halfwidth": 0.01,
            "required_n": 937,
            "required_n_for_target": None,
            "verdict": "insufficient",
            "method": "normal-approximation",
            "variance_reduced": None,
        },
    }
    assert transaction_loss == {
        "name": "transaction_loss",
        "unit": "transaction",
        "numerator": 2,
        "denominator": 100,
        "statistic": "observed",
        "value": 0.02,
        "comparator": "<=",
        "threshold": 0.02,
        "verdict": "pass",
        "estimate": _estimate(0.02, 0.0024313368239426165, 0.07038393247106961, 100),
        "sample_size": {
            "n": 100,
            "observed_ci_halfwidth": 0.0339762978235635,
            "target_ci_halfwidth": 0.01,
            "required_n": 753,
            "required_n_for_target": None,
            "verdict": "insufficient",
            "method": "normal-approximation",
            "variance_reduced": None,
        },
    }


@requires_native
def test_a_strict_upper_endpoint_fails_on_equality_and_passes_above_it(
    tmp_path, capsys
):
    """1 error in 40 trials: `upper_bound < limit` fails when the limit is the
    endpoint the calculation emits, and passes once the limit is above it --
    compared at full precision, with no tolerance in either direction."""

    def error_rate(threshold, filename):
        criterion_ = criterion(
            "error_rate",
            "trial",
            1,
            40,
            statistic="upper_bound",
            comparator="<",
            threshold=threshold,
        )
        return _run_json(tmp_path, capsys, [criterion_], filename=filename)

    code, payload = error_rate(1, "loose.json")
    assert code == 0
    criterion_ = payload["operating_points"][0]["criteria"][0]
    endpoint = criterion_["estimate"]["confidence_interval"]["high"]
    assert criterion_["value"] == endpoint

    code, payload = error_rate(endpoint, "equal.json")
    criterion_ = payload["operating_points"][0]["criteria"][0]
    assert (criterion_["value"], criterion_["threshold"]) == (endpoint, endpoint)
    assert criterion_["verdict"] == "fail"
    assert payload["status"] == "fail"
    assert code == 3

    # One representable step above the endpoint is enough to pass.
    code, payload = error_rate(math.nextafter(endpoint, 1.0), "loose.json")
    criterion_ = payload["operating_points"][0]["criteria"][0]
    assert criterion_["threshold"] > endpoint
    assert criterion_["verdict"] == "pass"
    assert payload["status"] == "pass"
    assert code == 0


@requires_native
def test_an_observed_loss_ceiling_passes_on_equality_and_fails_below_it(
    tmp_path, capsys
):
    """2 losses in 100 attempted transactions: `observed <= 0.02` passes on
    equality; a ceiling of 0.019 fails, and so does the same ceiling strict."""

    def grade(ceiling, comparator):
        code, payload = _run_json(
            tmp_path, capsys, [loss(threshold=ceiling, comparator=comparator)]
        )
        return (
            code,
            payload["status"],
            payload["operating_points"][0]["criteria"][0]["verdict"],
        )

    assert grade(0.02, "<=") == (0, "pass", "pass")
    assert grade(0.019, "<=") == (3, "fail", "fail")
    assert grade(0.02, "<") == (3, "fail", "fail")


@requires_native
def test_count_interval_equals_the_expanded_binary_sample_interval(tmp_path):
    """39 successes in 40 trials grade to the same exact interval as the 40
    binary samples `[1] * 39 + [0]` against `min: 1` -- the count input is the
    same Clopper-Pearson calculation, not a second estimator."""
    count = run_yield(count_doc(tmp_path, [criterion()]))
    expanded = run_yield(
        sample_set(tmp_path, [1] * 39 + [0], {"min": 1, "target_yield": 0.975})
    )
    graded = count["operating_points"][0]["criteria"][0]
    empirical = expanded["measurements"][0]["yield"]["empirical"]
    assert graded["estimate"] == empirical
    # And the verdict agrees with the sample-array claim it stands beside.
    assert graded["verdict"] == expanded["measurements"][0]["status"] == "fail"


@requires_native
def test_sample_array_target_yield_passes_on_equality(tmp_path):
    """The sample-array `limits.target_yield` lower-bound comparison is
    unchanged: inclusive, so a target equal to the emitted lower bound passes
    and one representable step above it fails."""
    samples = [1] * 39 + [0]
    first = run_yield(sample_set(tmp_path, samples, {"min": 1}, "first.json"))
    low = first["measurements"][0]["yield"]["empirical"]["confidence_interval"]["low"]
    assert low == DELIVERY_LOW

    equal = run_yield(
        sample_set(tmp_path, samples, {"min": 1, "target_yield": low}, "eq.json")
    )
    assert equal["measurements"][0]["status"] == equal["status"] == "pass"
    above = run_yield(
        sample_set(
            tmp_path, samples, {"min": 1, "target_yield": math.nextafter(low, 1.0)}
        )
    )
    assert above["measurements"][0]["status"] == above["status"] == "fail"


@requires_native
def test_every_count_criterion_passing_passes_the_run(tmp_path, capsys):
    code, payload = _run_json(
        tmp_path,
        capsys,
        [
            criterion(threshold=0.86),
            criterion(
                "error_rate",
                "trial",
                1,
                40,
                statistic="upper_bound",
                comparator="<",
                threshold=0.2,
            ),
            criterion(
                "perfect",
                "trial",
                40,
                40,
                statistic="upper_bound",
                comparator="<=",
                threshold=1.0,
            ),
        ],
    )
    assert code == 0
    assert payload["status"] == "pass"
    verdicts = [c["verdict"] for c in payload["operating_points"][0]["criteria"]]
    assert verdicts == ["pass", "pass", "pass"]


@pytest.mark.parametrize(
    ("numerator", "denominator", "message"),
    [
        (39, 0, "criterion 'delivery' has a zero denominator"),
        (41, 40, "has numerator 41 greater than its denominator 40"),
    ],
)
@requires_native
def test_an_invalid_count_pair_fails_the_run_through_the_cli(
    tmp_path, capsys, numerator, denominator, message
):
    """A count pair must be a positive denominator with a numerator in range;
    the violation is a clean exit-1 error envelope, never a graded verdict."""
    path = count_doc(
        tmp_path, [criterion(numerator=numerator, denominator=denominator)]
    )
    assert main(["yield", path, "--format", "json"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err)
    assert error["error"]["command"] == "yield"
    assert message in error["error"]["message"]


@pytest.mark.parametrize(
    ("criteria", "message"),
    [
        ([criterion(threshold=1.5)], "threshold 1.5, which must be a fraction"),
        ([criterion(threshold=-0.1)], "which must be a fraction in"),
        ([criterion(), criterion(unit="frame")], "two criteria named 'delivery'"),
    ],
)
@requires_native
def test_an_invalid_criterion_is_rejected_by_the_native_core(
    tmp_path, criteria, message
):
    with pytest.raises(YieldError, match=message):
        run_yield(count_doc(tmp_path, criteria))


@requires_native
def test_a_count_entry_with_a_not_applicable_control_keeps_the_verdict(
    tmp_path, capsys
):
    """A ``not_applicable`` control keeps its verdict and reason, but supplies
    no counted control population, so the run still warns that no measurement
    declared a negative_control -- as the sample-array path does."""
    code, payload = _run_json(
        tmp_path,
        capsys,
        [criterion(threshold=0.86)],
        {"negative_control": {"not_applicable": True, "reason": "by design"}},
    )
    assert code == 0
    (point,) = payload["operating_points"]
    assert point["negative_control"] == {
        "verdict": "not_applicable",
        "reason": "by design",
    }
    assert any(
        "no measurement declared a negative_control" in w for w in payload["warnings"]
    )


@requires_native
def test_count_entries_and_sample_entries_grade_in_one_run(tmp_path, capsys):
    path = tmp_path / "mixed.json"
    path.write_text(
        json.dumps(
            {
                "measurements": [
                    {
                        "name": "vref",
                        "samples": [
                            NormalDist().inv_cdf((i - 0.5) / 400) for i in range(1, 401)
                        ],
                        "limits": {"min": -10.0, "max": 10.0, "target_yield": 0.98},
                    },
                    {"name": "link", "criteria": [criterion()]},
                ]
            }
        )
    )
    assert main(["yield", str(path), "--format", "json"]) == 3
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "fail"
    assert [m["status"] for m in payload["measurements"]] == ["pass"]
    assert [p["status"] for p in payload["operating_points"]] == ["fail"]
    assert payload["measurement_count"] == 1
    assert payload["source"]["sample_count"] == 440
    assert any(
        "no measurement declared a negative_control" in w for w in payload["warnings"]
    )

    # --measurement selects an operating point by name like any other entry.
    assert main(["yield", str(path), "--measurement", "link", "--format", "json"]) == 3
    payload = json.loads(capsys.readouterr().out)
    assert payload["measurements"] == []
    assert [p["name"] for p in payload["operating_points"]] == ["link"]
    assert payload["source"]["sample_count"] == 40


@requires_native
def test_a_sample_array_report_carries_no_operating_points(tmp_path):
    report = run_yield(
        sample_set(
            tmp_path,
            [NormalDist().inv_cdf((i - 0.5) / 50) for i in range(1, 51)],
            {"min": -3.0, "max": 3.0, "target_yield": 0.9},
        )
    )
    assert "operating_points" not in report


@requires_native
def test_cli_text_output_shows_each_count_criterion(tmp_path, capsys):
    path = count_doc(
        tmp_path,
        two_criterion_point(),
        {"seed": 20261219, "stop": {"outcome": "capped", "cap": 1000}},
    )
    assert main(["yield", path]) == 3
    out = capsys.readouterr().out
    assert "status: fail  measurements: 0  operating_points: 1" in out
    assert "tt_1p80V_27C  status: fail  criteria: 2" in out
    assert "seed: 20261219" in out
    assert "stop: capped (cap 1000)" in out
    assert (
        "criterion delivery [packet]: 39/40 lower_bound=0.868414 >= 0.975 -> NOT met"
        in out
    )
    assert "interval [0.868414, 0.999367] at 95%, N=40" in out
    met = "criterion transaction_loss [transaction]: 2/100 observed=0.020000 <= 0.02"
    assert f"{met} -> met" in out
    assert "negative control: none declared" in out


@requires_native
@pytest.mark.parametrize("seed", [17486152220014074650, 18446744073709551615])
def test_an_unsigned_64_bit_seed_is_graded_and_echoed_as_that_integer(
    tmp_path, capsys, seed
):
    """Issue #11110: a hash-derived seed above the signed 64-bit range is
    graded, and comes back as that same JSON integer -- not a string, not a
    rounded float -- in the JSON payload and the text report alike."""
    path = count_doc(tmp_path, [loss()], {"seed": seed})

    assert main(["yield", path, "--format", "json"]) == 0
    out = capsys.readouterr().out
    assert f'"seed": {seed}' in out
    (point,) = json.loads(out)["operating_points"]
    assert type(point["seed"]) is int and point["seed"] == seed

    assert main(["yield", path]) == 0
    assert f"seed: {seed}" in capsys.readouterr().out


@requires_native
def test_count_example_matches_the_documented_numbers():
    """The exact figures docs/cli/yield.md's count example quotes."""
    import klt_yield_native

    report = run_yield(os.path.join(EXAMPLES, "count-criteria.json"))
    assert report["source"]["native"]["version"] == klt_yield_native.__version__
    assert report["status"] == "fail"
    (point,) = report["operating_points"]
    assert point["seed"] == 20261219
    assert point["stop"] == {"outcome": "capped", "cap": 1000}
    delivery, transaction_loss = point["criteria"]
    assert (delivery["verdict"], transaction_loss["verdict"]) == ("fail", "pass")
    assert delivery["value"] == pytest.approx(0.868414, abs=1e-6)
    assert delivery["sample_size"]["verdict"] == "insufficient"
    assert transaction_loss["value"] == 0.02
    control = point["negative_control"]
    assert (control["numerator"], control["denominator"]) == (0, 10)
    assert control["estimate"]["confidence_interval"]["high"] == pytest.approx(
        0.308497, abs=1e-6
    )
