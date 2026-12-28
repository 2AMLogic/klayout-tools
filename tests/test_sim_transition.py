"""Measured-level transient transition times, from request through grading."""

from __future__ import annotations

import json
import math

import pytest

from helpers.tool_probes import requires_ngspice
from klayout_tools import sim
from klayout_tools.cli import main

BODY = {
    "signal": "v(out)",
    "edge": "rise",
    "from": "9u",
    "to": "40u",
    "start_level": {"from": "5u", "to": "9u"},
    "end_level": {"from": "40u", "to": "45u"},
}


def _request(tmp_path, swing=1.7, **changes):
    (tmp_path / "rc.sp").write_text(
        f".param vhi={swing}\nVin in 0 PULSE(0 {{vhi}} 10u 1n 1n 40u 100u)\n"
        "R1 in out 1k\nC1 out 0 1n\n"
    )
    document = {
        "netlist": "rc.sp",
        "analysis": {"kind": "tran", "args": "10n 45u"},
        "measurements": [
            {"name": "tr", "unit": "s", "limits": {"max": 3e-6}, "transition": BODY}
        ],
        **changes,
    }
    request = tmp_path / "request.json"
    request.write_text(json.dumps(document))
    return str(request)


def test_dry_run(tmp_path):
    report = sim.run_sim(_request(tmp_path), backend="local", dry_run=True)
    assert report["status"] == "valid"


@requires_ngspice(min_major=39)
@pytest.mark.parametrize("swing", [1.2, 1.7])
def test_rc_transition_is_independent_of_swing(tmp_path, swing):
    report = sim.run_sim(_request(tmp_path, swing), backend="local")
    (corner,) = report["corners"]
    (result,) = corner["measurements"]
    assert result["status"] == "pass", corner.get("diagnostics")
    assert result["value"] == pytest.approx(1e-6 * math.log(9), rel=0.005)
    assert result["unit"] == "s"
    detail = result["transition"]
    assert detail["start_level"] == pytest.approx(0)
    assert detail["end_level"] == pytest.approx(swing)
    assert detail["thresholds"] == pytest.approx([0.1 * swing, 0.9 * swing])
    first, second = detail["crossing_times"]
    assert result["value"] == second - first


def _sampled_result(tmp_path, scale, values, **changes):
    from klayout_tools import sim_transition
    from klayout_tools.sim_measurement_grading import _transition_measurement_result

    body = {
        "signal": "v(out)",
        "edge": "rise",
        "from": 2,
        "to": 8,
        "start_level": {"from": 0, "to": 2},
        "end_level": {"from": 8, "to": 10},
        **changes,
    }
    spec = {"name": "t", "unit": "s", "transition": body, "limits": {"max": 1e-3}}
    raw = tmp_path / "transition_0.raw"
    if values is not None:
        points = "".join(
            f"{i} {t!r}\n\t{v!r}\n"
            for i, (t, v) in enumerate(zip(scale, values, strict=True))
        )
        raw.write_text(
            "Plotname: Transient Analysis\nFlags: real\nNo. Variables: 2\n"
            f"No. Points: {len(scale)}\n"
            "Variables:\n0 time time\n1 out voltage\nValues:\n" + points
        )
    outcomes = sim_transition.extract_corner_transitions([spec], str(tmp_path))
    return _transition_measurement_result(spec, outcomes[0], save_mode="all")


@pytest.mark.parametrize("swing", [1.2, 1.7])
@pytest.mark.parametrize("edge", ["rise", "fall"])
def test_uneven_exponential(tmp_path, swing, edge):
    tau = 0.2
    scale = [0, 2] + [2 + tau * (i / 300) ** 1.4 for i in range(1, 3001)] + [8, 10]
    rising = [-math.expm1(-max(0, t - 2) / tau) for t in scale]
    values = [swing * (v if edge == "rise" else 1 - v) for v in rising]
    result, diagnostics = _sampled_result(tmp_path, scale, values, edge=edge)
    assert diagnostics == []
    assert result["status"] == "fail"  # valid duration, over the grading limit
    assert result["value"] == pytest.approx(tau * math.log(9), rel=1e-3)


def test_level_mean_and_excursion_use_interpolated_window_endpoints(tmp_path):
    scale = [0, 0.1, 0.2, 0.3, 2, 3, 7, 8, 10]
    values = [0, 0.1, 0.2, 0.3, 2, 2, 10, 10, 10]
    result, _ = _sampled_result(
        tmp_path,
        scale,
        values,
        start_level={"from": 0.1, "to": 1.9},
        fractions=[0.25, 0.75],
        level_tol=0.2,
    )
    detail = result["transition"]
    # Signal is y=t on [0.1,1.9]. The clustered samples average 0.2.
    assert detail["start_level"] == pytest.approx(1)
    assert detail["start_excursion"] == pytest.approx(1.8)
    assert detail["end_excursion"] == 0
    assert detail["thresholds"] == pytest.approx([3.25, 7.75])
    assert detail["crossing_times"] == pytest.approx([3.625, 5.875])


def test_nan_outside_windows_does_not_change_late_nanosecond_edge(tmp_path):
    start = 0.001
    step = 1.25e-9
    scale = [start + i * step for i in range(9)]
    result, _ = _sampled_result(
        tmp_path,
        scale,
        [math.nan, 0, 0, 0, 1, 1, 1, 1, math.nan],
        start_level={"from": scale[1], "to": scale[2]},
        end_level={"from": scale[6], "to": scale[7]},
        **{"from": scale[3], "to": scale[5]},
    )
    assert result["value"] == pytest.approx(1e-9, rel=0.01, abs=0)


_SCALE = list(range(11))
_RAMP = [0, 0, 0, 0, 0.25, 0.5, 0.75, 1, 1, 1, 1]


def test_identical_plateaus_on_different_grids_give_zero_swing(tmp_path):
    scale = [0, 0.03, 0.14, 1.9, 2, 6, 8, 9, 10]
    result, diagnostics = _sampled_result(tmp_path, scale, [1.7] * len(scale))
    assert result["value"] is None
    assert diagnostics[0]["message"].startswith("[transition_no_swing]")


def test_inclusive_edge_boundaries(tmp_path):
    # Both thresholds land exactly on saved samples at the two window bounds.
    result, _ = _sampled_result(
        tmp_path, _SCALE, _RAMP, fractions=[0.25, 0.75], **{"from": 4, "to": 6}
    )
    assert result["transition"]["crossing_times"] == [4, 6]


@pytest.mark.parametrize("bad_time", [math.nan, 2.0])
def test_invalid_time_sample(tmp_path, bad_time):
    result, diagnostics = _sampled_result(
        tmp_path, [0, 1, 2, bad_time, *_SCALE[4:]], _RAMP
    )
    assert result["status"] == "error" and result["value"] is None
    assert diagnostics[0]["message"].startswith("[transition_vector_missing]")


@pytest.mark.parametrize(
    "values,changes,token",
    [
        (None, {}, "vector_missing"),
        ([*_RAMP[:4], math.nan, *_RAMP[5:]], {}, "vector_missing"),
        ([0, math.inf, *_RAMP[2:]], {}, "vector_missing"),
        (_RAMP, {"end_level": {"from": 9, "to": 11}}, "window_outside"),
        (_RAMP, {"start_level": {"from": -1, "to": 1}}, "window_outside"),
        ([0, 0.1, *_RAMP[2:]], {}, "level_unsettled"),
        ([0] * 11, {}, "no_swing"),
        (_RAMP, {"edge": "fall"}, "no_swing"),
        (_RAMP, {"to": 6}, "threshold_not_reached"),
        ([0, 0, 0, 1, 0, 1, 1, 1, 1, 1, 1], {}, "threshold_ambiguous"),
        (
            [0, 0, 1, 1, 0, 0, 1, 1, 1, 1, 1],
            {"from": 3, "to": 5, "start_level": {"from": 0, "to": 1}},
            "threshold_ambiguous",
        ),
        # Both fractional thresholds round to the same representable level.
        ([1e16] * 4 + [1e16 + 2] * 7, {"fractions": [0.8, 0.9]}, "threshold_ambiguous"),
    ],
)
def test_failed_reduction_has_no_number(tmp_path, values, changes, token):
    result, diagnostics = _sampled_result(tmp_path, _SCALE, values, **changes)
    assert result["status"] == "error" and result["value"] is None
    (diagnostic,) = diagnostics
    assert diagnostic["code"] == "measurement"
    assert diagnostic["message"].startswith(f"[transition_{token}]")


def _refused(
    tmp_path, capsys, body, *, spec_fields=None, analysis=None, steps=False, **fields
):
    spec = {"name": "tr", "transition": body, **(spec_fields or {})}
    overrides = {
        "analysis": analysis or {"kind": "tran", "args": "10n 45u"},
        "measurements": [spec],
    }
    if steps:
        overrides = {
            "analysis": None,
            "measurements": [],
            "analysis_steps": [{"name": "s", **overrides}],
        }
    request = _request(tmp_path, **overrides, **fields)
    assert (
        main(["sim", request, "--dry-run", "--backend", "local", "--format", "json"])
        == 1
    )
    assert "transition" in json.loads(capsys.readouterr().err)["error"]["message"]


@pytest.mark.parametrize("key", BODY)
def test_dry_run_refuses_missing_key(tmp_path, capsys, key):
    body = dict(BODY)
    del body[key]
    _refused(tmp_path, capsys, body)


@pytest.mark.parametrize(
    "change",
    [
        {"bad": 1},
        {"start_level": {"from": 0}},
        {"end_level": {"from": 0, "to": 1, "bad": 2}},
        {"start_level": []},
        {"from": "bad"},
        {"to": "9u"},
        {"start_level": {"from": 0, "to": "10u"}},
        {"signal": "v(out)\nprint"},
        {"edge": "either"},
        {"fractions": [0, 0.9]},
        {"fractions": [0.9, 0.1]},
        {"fractions": [0.1, 1]},
        {"fractions": [0.1]},
        {"fractions": [False, 0.9]},
        {"level_tol": -1},
        {"level_tol": True},
    ],
)
def test_dry_run_refuses_malformed_transition(tmp_path, capsys, change):
    _refused(tmp_path, capsys, {**BODY, **change})


@pytest.mark.parametrize(
    "context",
    [
        {"spec_fields": {"optional": True}},
        {"spec_fields": {"expr": "v(out)"}},
        {"analysis": {"kind": "dc", "args": "Vin 0 1 0.1"}},
        {"engine": "xyce"},
        {"steps": True},
    ],
)
def test_dry_run_refuses_unsupported_context(tmp_path, capsys, context):
    _refused(tmp_path, capsys, BODY, **context)


def test_batch_floor_and_prelaunch_refusal(tmp_path, monkeypatch):
    from klayout_tools import sim_batch as sb
    from test_sim_batch import _config, _image, _pin_client_version, _publish_manifest

    request = {"measurements": [{"name": "tr", "transition": BODY}]}
    assert sb._request_features(request) == ["transition"]
    assert sb._request_features({}) == []
    assert "transition" in sb._MANDATORY_RUNNER_FEATURES
    assert sb._missing_runner_features(["transition"], "0.10.10") == ["transition"]
    assert sb._missing_runner_features(["transition"], "0.10.11") == []
    _pin_client_version(monkeypatch, "0.10.11.dev1")
    _publish_manifest(tmp_path, monkeypatch, [_image(klt_version="0.10.10")])
    for policy in ("enforce", "warn"):
        assessment = sb._assess_published_runner(
            request, _config(tmp_path, runner_version_check=policy)
        )
        with pytest.raises(sim.SimError, match="transition") as caught:
            sb._enforce_published_runner_features(request, assessment)
        assert caught.value.code == sb.BATCH_RUNNER_FEATURE_CODE
        assert "no instance was launched" in str(caught.value)
