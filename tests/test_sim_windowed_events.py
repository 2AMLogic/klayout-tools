"""Transient event windows, from request validation through corner grading."""

import json
import math
import os
import re
import subprocess
from pathlib import Path

import pytest

import test_sim_batch as tb
from helpers.tool_probes import SKIP_NO_NGSPICE
from klayout_tools import sim, sim_batch, sim_windowed
from klayout_tools.cli import main
from klayout_tools.sim_batch_contract_preflight import (
    remote_feature_preflight,
    runner_preflight_script,
)

_BODY = """* event window probe
Vx x 0 PWL(0 0 10n 0.9 12n 0.1 20n 0.1 25n -0.4 30n 0.1 50n 0.1 55n 1.5 80n 1.5)
Vy y 0 PWL(0 0 5n 1.2 8n 0 40n 0 44n 1.2 80n 1.2)
Rx x 0 1k
Ry y 0 1k
Vdd vdd 0 1.2
Rdd vdd 0 1k
"""
_RISE = {"when": "v(y)", "crosses": 0.6, "edge": "rise", "after": "15n"}


def _window(name="peak", start="15n", stop=_RISE, reduction="max", **extras):
    return {
        "name": name,
        "unit": "V",
        "windowed": {
            "of": "abs(v(x))",
            "reduce": reduction,
            "from": start,
            "to": stop,
        },
        **extras,
    }


def _request(tmp_path, *measurements, **overrides):
    (tmp_path / "body.spice").write_text(_BODY)
    path = tmp_path / "request.json"
    path.write_text(
        json.dumps(
            {
                "netlist": "body.spice",
                "analysis": {"kind": "tran", "args": "0.05n 80n"},
                "measurements": measurements,
                **overrides,
            }
        )
    )
    return str(path)


@SKIP_NO_NGSPICE
def test_event_reductions_agree_with_literal_windows_and_crossings(tmp_path):
    reductions = ["min", "max", "avg", "rms", "pp"]
    reference = {
        "name": "decision",
        "crossings": {"signal": "v(y)", "level": 0.6, "from": "15n", "edge": "rise"},
    }
    path = _request(
        tmp_path,
        reference,
        *[_window(f"lit_{r}", stop="42n", reduction=r) for r in reductions],
        *[_window(f"ev_{r}", reduction=r) for r in reductions],
        _window("late", start=_RISE, stop="60n"),
        _window("both", start={"when": "v(y)", "edge": "fall", "crosses": 0.6}),
        options={"waveforms": True, "keep_artifacts": True},
    )
    (corner,) = sim.run_sim(path, backend="local")["corners"]
    assert corner["status"] == "pass", corner["diagnostics"]
    rows = {m["name"]: m for m in corner["measurements"]}
    (decision,) = rows["decision"]["crossings"]["times"]
    assert decision == pytest.approx(42e-9)
    for reduction in reductions:
        literal, event = rows[f"lit_{reduction}"], rows[f"ev_{reduction}"]
        assert "windowed" not in literal
        assert event["windowed"]["from"] == pytest.approx(15e-9)
        assert event["windowed"]["to"] == decision
        tolerance = {"abs": 0.005} if reduction == "min" else {"rel": 0.01}
        assert event["value"] == pytest.approx(literal["value"], **tolerance)
    assert rows["ev_max"]["value"] == pytest.approx(0.4)
    assert rows["late"]["value"] == pytest.approx(1.5)
    assert rows["late"]["windowed"]["from"] == decision
    assert rows["both"]["windowed"] == pytest.approx({"from": 6.5e-9, "to": decision})
    assert rows["both"]["value"] == pytest.approx(0.9)
    waveform = Path(corner["artifacts"]["waveform"])
    assert waveform.is_file()
    assert not list(waveform.parent.glob("windowed_*.raw"))


@SKIP_NO_NGSPICE
def test_supply_relative_per_corner_and_scalar_grading(tmp_path):
    level = {"frac_of": "VDD", "fraction": 0.5}
    spec = _window(
        stop={**_RISE, "crosses": level},
        spec_row="disturbance",
        plausible_range={"min": 0, "max": 1},
        limits={"max": 0.5},
    )
    path = _request(
        tmp_path,
        spec,
        corners={"supply_v": {"vdd": [0.6, 1.2]}},
        monte_carlo={"n": 2, "seed": 1, "vary": "mismatch"},
    )
    report = sim.run_sim(path, backend="local")
    (summary,) = report["measurements"]
    assert summary["spec_row"] == "disturbance"
    assert summary["monte_carlo"]["n"] == 4
    assert summary["monte_carlo"]["mean"] == pytest.approx(0.4)
    for corner in report["corners"]:
        (result,) = corner["measurements"]
        assert result["status"] == "pass"
        assert result["margin"] == pytest.approx(0.1)
        expected = {0.6: 41e-9, 1.2: 42e-9}[corner["supply_v"]["vdd"]]
        assert result["windowed"]["to"] == pytest.approx(expected)


@SKIP_NO_NGSPICE
@pytest.mark.parametrize("opt_in", [False, True])
def test_unreached_cli_status_diagnostics_and_coverage(tmp_path, capsys, opt_in):
    miss = _window(stop={**_RISE, "crosses": 5}, limits={"max": 0.5})
    if opt_in:
        miss["on_unreached"] = "null"
    literal = _window("literal", stop="42n", limits={"max": 0.5})
    path = _request(tmp_path, miss, literal)
    code = main(["sim", path, "--backend", "local", "--format", "json"])
    assert code == (0 if opt_in else 4)
    report = json.loads(capsys.readouterr().out)
    (corner,) = report["corners"]
    event, other = corner["measurements"]
    assert event["value"] is event["margin"] is None
    assert "windowed" not in event
    assert other["status"] == "pass" and other["value"] == pytest.approx(0.4)
    diagnostic = next(d for d in corner["diagnostics"] if "windowed.to" in d["message"])
    if opt_in:
        assert event["status"] == report["measurements"][0]["status"] == "not_reached"
        assert report["not_reached"] == 1 and report["errored"] == 0
        assert report["status"] == "pass_partial"
        assert diagnostic["severity"] == "info"
        assert diagnostic["code"] == "measurement_not_reached"
        (skipped,) = report["coverage"]["skipped"]
        assert skipped["reason"] == "not_reached" and "peak" in skipped["id"]
    else:
        assert event["status"] == corner["status"] == "error"
        assert "not_reached" not in report
        assert diagnostic["severity"] == "error"
        assert diagnostic["code"] == "measurement"


@SKIP_NO_NGSPICE
def test_reversed_or_equal_window_names_both_times_and_missing_vector_is_error(
    tmp_path,
):
    path = _request(
        tmp_path,
        _window(stop={"when": "v(y)", "crosses": 0.6}, on_unreached="null"),
        _window("empty", start=_RISE, on_unreached="null"),
        _window("missing", stop={**_RISE, "when": "v(unknown)"}, on_unreached="null"),
    )
    report = sim.run_sim(path, backend="local")
    (corner,) = report["corners"]
    assert report["not_reached"] == 0
    for m in corner["measurements"]:
        assert m["status"] == "error" and m["value"] is None
    messages = [d["message"] for d in corner["diagnostics"]]
    for name, bounds in [("peak", (15e-9, 2.5e-9)), ("empty", (42e-9, 42e-9))]:
        message = next(m for m in messages if f"'{name}'" in m)
        times = re.search(r"window \[([^,]+), ([^\]]+)\] s is empty", message)
        assert times and tuple(map(float, times.groups())) == pytest.approx(bounds)


@pytest.mark.parametrize(
    "event,field",
    [
        ({"when": "v(y)"}, "crosses"),
        ({"crosses": 1}, "when"),
        ({**_RISE, "rise": 2}, "rise"),
        ({**_RISE, "when": "v(y)\nquit"}, "when"),
        ({**_RISE, "when": "v(y) > output"}, "when"),
        ({**_RISE, "when": " "}, "when"),
        ({**_RISE, "edge": "up"}, "edge"),
        ({**_RISE, "crosses": True}, "crosses"),
        ({**_RISE, "crosses": math.inf}, "crosses"),
        ({**_RISE, "crosses": {"frac_of": "vdd"}}, "fraction"),
        ({**_RISE, "crosses": {"frac_of": "other", "fraction": 0.5}}, "other"),
        ({**_RISE, "after": "81n"}, "after"),
        ({**_RISE, "after": "-1n"}, "after"),
        ({**_RISE, "after": "never"}, "after"),
        ({**_RISE, "after": None}, "after"),
    ],
)
@pytest.mark.parametrize("dry", [False, True])
def test_bad_events_rejected_before_dispatch(
    tmp_path, capsys, monkeypatch, event, field, dry
):
    monkeypatch.setattr(sim, "_run_corner", lambda **kw: pytest.fail("corner launched"))
    path = _request(tmp_path, _window(stop=event), corners={"supply_v": {"vdd": [1.2]}})
    args = ["sim", path, "--format", "json", "--backend", "local"]
    assert main(args + (["--dry-run"] if dry else [])) == 1
    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert "windowed.to" in message and field in message


@pytest.mark.parametrize(
    "overrides, match",
    [
        ({"engine": "xyce"}, "requires ngspice"),
        ({"analysis": {"kind": "dc", "args": "Vx 0 1 0.1"}}, "tran"),
        ({"analysis_steps": []}, "analysis_steps"),
        ({"options": {"save_vectors": ["v(x)"]}}, "options.save_vectors"),
        ({"options": {"save_mode": "netlist"}}, "options.save_mode"),
        ({"analysis": {"kind": "tran", "args": "1n 80n 20n"}}, "outside"),
        (
            {
                "analysis_overrides": [
                    {"match": {"temperature_c": 27}, "args": "1n 10n"}
                ]
            },
            "outside",
        ),
    ],
)
def test_event_context_refusals(tmp_path, overrides, match):
    with pytest.raises(sim.SimError, match=match):
        sim.run_sim(_request(tmp_path, _window(start=0), **overrides), dry_run=True)


@pytest.mark.parametrize("extra", [{"on_unreached": "zero"}, {"optional": True}])
def test_event_flags(tmp_path, extra):
    with pytest.raises(sim.SimError, match=next(iter(extra))):
        sim.run_sim(_request(tmp_path, _window(**extra)), dry_run=True)


@pytest.mark.parametrize(
    "code, log, expected",
    [
        ("timeout", "", "error"),
        ("engine_aborted", "", "error"),
        ("timestep_too_small", "", "error"),
        (None, "tran simulation(s) aborted", "error"),
        ("singular_matrix", "No. of Data Rows : 10", "not_reached"),
    ],
)
def test_only_a_completed_solver_can_opt_into_not_reached(code, log, expected):
    spec = _window(on_unreached="null")
    outcome = sim_windowed.WindowOutcome(unreached="missed")
    (result,), (diagnostic,), _ = sim._corner_measurement_results(
        {},
        [spec],
        analysis={"kind": "tran"},
        log_text=log,
        is_xyce=False,
        save_mode="all",
        windowed={0: outcome},
        engine_diagnostics=[{"severity": "error", "code": code}] if code else [],
    )
    assert result["status"] == expected
    assert diagnostic["code"] == (
        "measurement" if expected == "error" else "measurement_not_reached"
    )


@SKIP_NO_NGSPICE
def test_short_vector_padding_cannot_create_a_crossing_or_a_zero_minimum(tmp_path):
    scalar = _window("scalar", reduction="min")
    scalar["windowed"]["of"] = "v(x)[0]"
    short = {"when": "v(y)[100]", "edge": "fall", "crosses": 0.1}
    path = _request(tmp_path, scalar, _window(start=0, stop=short, on_unreached="null"))
    (corner,) = sim.run_sim(path, backend="local")["corners"]
    for result in corner["measurements"]:
        assert result["status"] == "error" and result["value"] is None
    assert (
        sum("full transient vector" in d["message"] for d in corner["diagnostics"]) == 2
    )


@pytest.mark.parametrize(
    "reduction,expected",
    [("min", 1), ("max", 4), ("avg", 2.5), ("rms", math.sqrt(7)), ("pp", 3)],
)
def test_interpolated_edges_and_unequal_time_steps(tmp_path, reduction, expected):
    # On y=t, start at the first crossing at *exactly* after, end between samples.
    raw = tmp_path / "windowed_0.raw"
    raw.write_text(
        "Plotname: Transient Analysis\nFlags: real\nNo. Variables: 3\nNo. Points: 4\n"
        "Variables:\n0 time time\n1 x voltage\n2 y voltage\nValues:\n"
        "0 0\n\t0\n\t0\n1 0.4\n\t0.4\n\t0.4\n2 1.1\n\t1.1\n\t1.1\n3 5\n\t5\n\t5\n"
    )
    start = {"when": "v(y)", "crosses": 1, "edge": "either", "after": 1}
    spec = _window(start=start, stop=4, reduction=reduction)
    outcome = sim_windowed.extract_corner([spec], str(tmp_path), {})[0]
    assert outcome.value == pytest.approx(expected)
    assert outcome.report() == {"from": 1, "to": 4}
    assert not raw.exists()


def test_stale_sidecar_cannot_mask_missing_vectors(tmp_path):
    raw = tmp_path / "windowed_0.raw"
    raw.write_text("previous run")
    entries = [_window()]
    sim_windowed.clear_stale(entries, str(tmp_path))
    assert not raw.exists()
    outcome = sim_windowed.extract_corner(entries, str(tmp_path), {})[0]
    assert outcome.error and not outcome.unreached


def test_batch_forwarding_preserves_only_the_event_window(tmp_path, monkeypatch):
    runner = tb._FakeRunner()
    runner.default = tb.fake_completed(tb._status("done"))
    runner.outputs = {"report.json": tb._sim_report()}
    tb._install_fake_batch_transport(monkeypatch, runner=runner)
    uploaded = tb._capture_uploads(monkeypatch, runner)
    tb._pin_client_version(monkeypatch, "0.10.19.dev200")
    path = Path(_request(tmp_path, _window(), _window("literal", stop="42n")))
    request = tb._batch_request(tmp_path, **json.loads(path.read_text()))
    path.write_text(json.dumps(request))
    sim.run_sim(str(path))
    forwarded = json.loads(uploaded["request.json"])
    event, literal = forwarded["measurements"]
    assert event == _window()
    assert "spice" in literal and "windowed" not in literal
    assert sim_batch._request_features(forwarded) == ["windowed_event"]


@pytest.mark.parametrize("backend", ["batch", "remote"])
@pytest.mark.parametrize("worker", ["0.10.18", "0.10.19.dev1"])
def test_older_worker_never_runs_the_deck(tmp_path, backend, worker):
    # A literal-only CLI of the same development series rejects the probe.
    cli = tmp_path / "klt"
    cli.write_text(
        "#!/bin/sh\n"
        f'if [ "$1" = "--version" ]; then echo "klt {worker}"; exit 0; fi\n'
        'test "$3 $4 $5" = "--backend local --dry-run" || exit 2\n'
        'grep -q "crosses" "$2" || exit 2\n'
        'touch "$EDA_OUTPUT_DIR/probed"\nexit 1\n'
    )
    cli.chmod(0o755)
    env = dict(
        os.environ,
        PATH=f"{tmp_path}:{os.environ['PATH']}",
        EDA_OUTPUT_DIR=str(tmp_path),
    )

    def preflight(spec):
        doc = {"measurements": [spec]}
        if backend == "remote":
            return remote_feature_preflight(doc)
        return runner_preflight_script(
            "0.10.19",
            enforce=False,
            required_features=tuple(sim_batch._request_features(doc)),
        )

    plain = preflight(_window(stop="42n"))
    assert "windowed_event" not in plain and "KLT_WINDOWED_PROBE" not in plain
    result = subprocess.run(
        ["bash", "-c", preflight(_window(start=_RISE, stop="60n")) + "touch launched"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    )
    assert (tmp_path / "probed").exists() == ("dev" in worker)
    assert result.returncode == 87 and "windowed_event" in result.stderr
    assert not (tmp_path / "launched").exists()


def test_partial_result_of_timed_out_run_cannot_pass():
    spec = _window(on_unreached="null")
    outcome = sim_windowed.WindowOutcome(value=0.4, start=15e-9, stop=42e-9)
    (result,), _, _ = sim._corner_measurement_results(
        {},
        [spec],
        analysis={"kind": "tran"},
        log_text="",
        is_xyce=False,
        save_mode="all",
        windowed={0: outcome},
        engine_diagnostics=[{"severity": "error", "code": "timeout"}],
    )
    assert result["status"] == "error" and result["value"] is None


@pytest.mark.parametrize(
    "limits,plausible,status",
    [
        ({"max": 0.3}, {"min": 0}, "fail"),
        ({"max": 0.5}, {"min": 1}, "inconclusive"),
    ],
)
def test_window_uses_the_scalar_grader(limits, plausible, status):
    spec = _window(limits=limits, plausible_range=plausible)
    outcome = sim_windowed.WindowOutcome(value=0.4, start=15e-9, stop=42e-9)
    (result,), _, _ = sim._corner_measurement_results(
        {},
        [spec],
        analysis={"kind": "tran"},
        log_text="",
        is_xyce=False,
        save_mode="all",
        windowed={0: outcome},
    )
    assert result["status"] == status
    assert result["value"] == 0.4
    assert result["windowed"] == {"from": 15e-9, "to": 42e-9}
