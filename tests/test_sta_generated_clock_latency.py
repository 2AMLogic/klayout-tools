"""Generated-clock source latency and missing-master-path diagnostics."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import _sta_generated_clocks as generated
from klayout_tools import post_route_sta as sta
from test_post_route_sta import (
    _MULTI_CORNER_METRICS,
    _STA_METRICS,
    _setup_multi_corner_env,
    _setup_success_env,
    _stub_openroad_success,
)

_ENTRY = {"source": "clk", "pin": "div_ff/Q", "divide_by": 2}
_SECOND = {"source": "clk", "pin": "div/Q", "divide_by": 4}
_FIXTURE = Path(__file__).parent / "fixtures" / "sta_generated_clocks"
_STA_1062 = (
    "[WARNING STA-1062] generated clock {} source pin div_ff/Q "
    "missing paths from master clock clk."
)


def _extras(entries):
    return sta._validate_clock_extras(
        {"clock_port": "clk", "generated_clocks": entries}
    )


@pytest.mark.parametrize("ratio", [{"divide_by": 2}, {"edges": [1, 3, 5]}])
@pytest.mark.parametrize("latency", [0, 0.0, 1.5, -0.25, 12])
def test_source_latency_accepts_any_finite_number(latency, ratio):
    entry = {"source": "clk", "pin": "div_ff/Q", **ratio, "source_latency_ns": latency}
    row = _extras([entry])["generated_clocks"][0]
    assert row["source_latency_ns"] == latency
    assert type(row["source_latency_ns"]) is float


@pytest.mark.parametrize(
    "latency",
    [None, True, False, "1.5", float("nan"), float("inf"), -float("inf"), 10**400],
)
def test_source_latency_rejects_non_finite_and_non_numbers(latency):
    with pytest.raises(
        sta.PostRouteStaError,
        match=r"generated_clocks\[0\].source_latency_ns must be a finite number",
    ):
        _extras([_ENTRY | {"source_latency_ns": latency}])


@pytest.mark.usefixtures("real_build_identity_git")
@pytest.mark.parametrize("latency", [None, True, "1.5", float("nan"), float("inf")])
def test_source_latency_refusal_precedes_the_engine(tmp_path, monkeypatch, latency):
    path = Path(_setup_success_env(tmp_path, monkeypatch))
    request = json.loads(path.read_text())
    request["constraints"]["generated_clocks"] = [
        _ENTRY | {"source_latency_ns": latency}
    ]
    path.write_text(json.dumps(request))
    _stub_openroad_success(monkeypatch)
    with pytest.raises(
        sta.PostRouteStaError, match=r"generated_clocks\[0\].source_latency_ns"
    ):
        sta.run_sta(str(path))
    assert not list(tmp_path.rglob("sta_*.tcl"))


def _constraint_lines(rows):
    return generated.constraint_lines(
        rows, sta._PORT_CHECK_BEGIN, sta._PORT_CHECK_END, sta._PORT_CHECK_EXIT_CODE
    )


def test_source_latency_emits_one_set_clock_latency_after_its_clock():
    assert not [
        line
        for line in _constraint_lines(_extras([_ENTRY])["generated_clocks"])
        if "set_clock_latency" in line
    ]
    rows = _extras(
        [_ENTRY | {"source_latency_ns": 1.5}, _SECOND | {"source_latency_ns": 0}]
    )["generated_clocks"]
    lines = _constraint_lines(rows)
    placed = [i for i, line in enumerate(lines) if line.startswith("set_clock_latency")]
    assert [lines[i] for i in placed] == [
        "set_clock_latency -source 1.5 [get_clocks klt_gen_clk_0]",
        "set_clock_latency -source 0.0 [get_clocks klt_gen_clk_1]",
    ]
    for index, position in enumerate(placed):
        assert (
            f"create_generated_clock -name klt_gen_clk_{index} " in lines[position - 1]
        )


def test_set_clock_latency_is_applied_to_the_created_clock_in_tcl():
    tcl = shutil.which("tclsh")
    if not tcl:
        pytest.skip("tclsh unavailable")
    rows = _extras([_ENTRY | {"source_latency_ns": 1.5}])["generated_clocks"]
    prelude = [
        "proc get_ports {args} {return {clk}}",
        "proc get_pins {args} {return {pin}}",
        "proc create_generated_clock {args} {puts [list CREATED {*}$args]}",
        "proc set_clock_latency {args} {puts [list LATENCY {*}$args]}",
        "proc get_clocks {name} {return clk:$name}",
    ]
    result = subprocess.run(
        [tcl],
        input="\n".join(prelude + _constraint_lines(rows)),
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "CREATED -name klt_gen_clk_0 -source clk -divide_by 2 pin",
        "LATENCY -source 1.5 clk:klt_gen_clk_0",
    ]


@pytest.mark.usefixtures("real_build_identity_git")
def test_source_latency_reaches_the_session_script_and_flat_response(
    tmp_path, monkeypatch
):
    path = Path(_setup_success_env(tmp_path, monkeypatch))
    request = json.loads(path.read_text())
    request["constraints"]["generated_clocks"] = [
        _ENTRY | {"source_latency_ns": 1.5},
        _SECOND,
    ]
    path.write_text(json.dumps(request))
    _stub_openroad_success(monkeypatch)
    report = sta.run_sta(str(path))
    script = next(tmp_path.rglob("sta_*.tcl")).read_text()
    assert [line for line in script.splitlines() if "set_clock_latency" in line] == [
        "set_clock_latency -source 1.5 [get_clocks klt_gen_clk_0]"
    ]
    first, second = report["generated_clocks"]
    assert first["source_latency_ns"] == 1.5
    assert "source_latency_ns" not in second
    assert first["warnings"] == [] and second["warnings"] == []


def _stub_openroad_with_streams(monkeypatch, metrics_for, streams_for):
    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["openroad", "-version"]:
            return fake_completed(stdout="26Q3-771-gdeadbeef \n")
        assert cmd[0] == "openroad"
        script_text = Path(cmd[5]).read_text(encoding="utf-8")
        with open(cmd[4], "w", encoding="utf-8") as handle:
            json.dump(metrics_for(script_text), handle)
        out, err = streams_for(script_text)
        return fake_completed(
            returncode=0,
            stdout="\n".join(
                [
                    sta._SETUP_VIOLATIONS_BEGIN,
                    sta._SETUP_VIOLATIONS_END,
                    sta._HOLD_VIOLATIONS_BEGIN,
                    sta._HOLD_VIOLATIONS_END,
                    out,
                ]
            ),
            stderr=err,
        )

    patch_openroad_run(monkeypatch, fake_run)


@pytest.mark.usefixtures("real_build_identity_git")
@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_missing_path_diagnostic_reaches_the_flat_response(
    tmp_path, monkeypatch, stream
):
    path = Path(_setup_success_env(tmp_path, monkeypatch))
    request = json.loads(path.read_text())
    request["constraints"]["generated_clocks"] = [_ENTRY, _SECOND]
    path.write_text(json.dumps(request))
    line = _STA_1062.format("klt_gen_clk_1")
    _stub_openroad_with_streams(
        monkeypatch,
        lambda script: _STA_METRICS,
        lambda script: (line, "") if stream == "stdout" else ("", f"{line}\n{line}"),
    )
    report = sta.run_sta(str(path))
    first, second = report["generated_clocks"]
    assert first["warnings"] == []
    assert second["warnings"] == [
        {"code": "STA-1062", "message": line.split("] ", 1)[1]}
    ]
    assert report["liberty_warnings"]["count"] == 0


@pytest.mark.usefixtures("real_build_identity_git")
def test_missing_path_diagnostic_stays_with_its_corner(tmp_path, monkeypatch):
    path = Path(
        _setup_multi_corner_env(
            tmp_path,
            monkeypatch,
            constraints={
                "clock_port": "clk",
                "clock_period_ns": 1.1,
                "generated_clocks": [_ENTRY],
            },
        )
    )
    _stub_openroad_with_streams(
        monkeypatch,
        lambda script: next(
            metrics
            for corner, metrics in _MULTI_CORNER_METRICS.items()
            if f"__{corner}.lib" in script
        ),
        lambda script: (
            "" if "__tt_025C_1v80.lib" in script else _STA_1062.format("klt_gen_clk_0"),
            "",
        ),
    )
    report = sta.run_sta(str(path))
    tt, ss = report["corners"]
    assert tt["generated_clocks"][0]["warnings"] == []
    assert ss["generated_clocks"][0]["warnings"] == [
        {
            "code": "STA-1062",
            "message": _STA_1062.format("klt_gen_clk_0").split("] ", 1)[1],
        }
    ]


def test_missing_path_diagnostic_is_deduplicated_across_both_streams():
    line = _STA_1062.format("klt_gen_clk_0")
    rows = generated.response(
        _extras([_ENTRY, _SECOND]), f"{line}\n{line}", f"  {line}  \n"
    )["generated_clocks"]
    assert rows[0]["warnings"] == [
        {"code": "STA-1062", "message": line.split("] ", 1)[1]}
    ]
    assert rows[1]["warnings"] == []


def test_missing_path_diagnostic_is_scoped_to_the_clock_it_names():
    stream = "\n".join(
        [
            _STA_1062.format("klt_gen_clk_1"),
            _STA_1062.format("klt_gen_clk_10"),
            "[WARNING STA-0428] generated clock klt_gen_clk_0 is unconstrained",
        ]
    )
    rows = generated.response(_extras([_ENTRY, _SECOND]), stream)["generated_clocks"]
    assert rows[0]["warnings"] == []
    assert [w["message"] for w in rows[1]["warnings"]] == [
        _STA_1062.format("klt_gen_clk_1").split("] ", 1)[1]
    ]


def test_missing_path_diagnostic_without_the_engine_sentence_names_its_clock():
    stream = "\n".join(
        [
            "[WARNING STA-1062] no arrival at klt_gen_clk_1 (klt_gen_clk_10 unchecked)",
            "[WARNING STA-1062] no clock named",
        ]
    )
    rows = generated.response(_extras([_ENTRY, _SECOND]), stream)["generated_clocks"]
    assert rows[0]["warnings"] == []
    assert [w["message"] for w in rows[1]["warnings"]] == [
        "no arrival at klt_gen_clk_1 (klt_gen_clk_10 unchecked)"
    ]


def _captured(name):
    capture = json.loads((_FIXTURE / "openroad_26Q3-1510.json").read_text())
    return next(case for case in capture["sessions"] if case["name"] == name)


def _capture_clock_path(case):
    """``(source latency, {pin: (delay, time)}, required)`` for the generated
    clock's capture side of the captured ``source_ff/Q -> sink_ff/D`` path."""
    source = required = None
    pins = {}
    for line in case["probe_stdout"].split("data arrival time", 1)[1].splitlines():
        words = line.split()
        if len(words) > 3 and words[2] in {"^", "v"}:
            pins[words[3]] = (float(words[0]), float(words[1]))
        elif words[2:4] == ["clock", "source"]:
            source = float(words[0])
        elif words[1:] == ["data", "required", "time"] and required is None:
            required = float(words[0])
    return source, pins, required


def test_paired_capture_replaces_the_traced_insertion():
    source, pins, required = _capture_clock_path(_captured("latency-omitted"))
    tree, divider, network = (
        pins["div_ff/CLK"][0],
        pins["div_ff/Q"][0],
        pins["sink_ff/CLK"][0],
    )
    assert source == 0.0 and tree > 0 and divider > 0 and network > 0
    traced = pins["div_ff/Q"][1] - pins["clk"][1]
    assert traced == pytest.approx(tree + divider, abs=2e-5)
    source, pins, explicit_required = _capture_clock_path(_captured("latency-explicit"))
    assert source == 1.5
    assert set(pins) == {"div_ff/Q", "sink_ff/CLK"}
    assert pins["div_ff/Q"] == (0.0, 21.5)
    assert pins["sink_ff/CLK"][0] == network
    assert pins["sink_ff/CLK"][1] == pytest.approx(20 + 1.5 + network)
    assert explicit_required - required == pytest.approx(1.5 - traced, abs=2e-5)


def test_paired_capture_fills_in_where_the_master_path_is_missing():
    source, pins, required = _capture_clock_path(_captured("latency-missing-path"))
    assert source == 0.0 and pins["div_ff/Q"] == (0.0, 20.0)
    assert "div_ff/CLK" not in pins
    source, pins, explicit_required = _capture_clock_path(
        _captured("latency-missing-path-explicit")
    )
    assert source == 1.5 and pins["div_ff/Q"] == (0.0, 21.5)
    assert explicit_required - required == pytest.approx(1.5)


@pytest.mark.parametrize(
    "name,explicit",
    [
        ("latency-omitted", False),
        ("latency-explicit", True),
        ("latency-missing-path", False),
        ("latency-missing-path-explicit", True),
    ],
)
def test_captured_missing_path_diagnostics_reach_the_row(name, explicit):
    case = _captured(name)
    rows = generated.response(
        _extras(case["generated_clocks"]), case["stdout"], case["stderr"]
    )["generated_clocks"]
    row = rows[0]
    assert ("source_latency_ns" in row) is explicit
    assert row["period_ns"] == 20 and row["clocked_registers"] == 1
    expected = (
        [_STA_1062.format("klt_gen_clk_0").split("] ", 1)[1]]
        if "missing" in name
        else []
    )
    assert [w["message"] for w in row["warnings"]] == expected
    assert all(w["code"] == "STA-1062" for w in row["warnings"])
