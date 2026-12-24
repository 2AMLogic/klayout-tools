"""``clock_mode`` (issue #10681): after ``cts`` builds a clock tree, the
``route`` stage, its corner sweep and the ``post_route_spef`` session time the
design with propagated clocks, and the response says which mode each used."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools.place_and_route import (
    STAGE_ORDER,
    PlaceAndRouteError,
    run_place_and_route,
)
from klayout_tools.place_and_route_clock import CLOCK_MODE_LINE, ClockConstraints
from klayout_tools.place_and_route_feedback import parse_feedback_paths
from klayout_tools.post_route_sta import run_sta
from test_place_and_route import (
    _STAGE_METRICS,
    _base_request,
    _setup_success_env,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
    _stub_openroad_success_with_post_route_spef,
    _stub_run_extract_for_post_route_spef,
    _write_request,
)
from test_place_and_route_feedback import (
    EVENTS,
    FAKE_ENGINE,
    NO_PATH_EVENTS,
    _under_tclsh,
)
from test_place_and_route_feedback import PATH as FEEDBACK_PATH
from test_post_route_sta import _LIVE_ONLY

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

PROPAGATE = "set_propagated_clock [all_clocks]"
CORNERS = ["ss_100C_1v60", "tt_025C_1v80"]
#: Every session that re-declares the clocks after ``cts``.
POST_CTS = {"route", "route_corners", "route_spef"} | {
    f"route_corner_{corner}" for corner in CORNERS
}
ROOT = {"clock_port": "clk", "clock_period_ns": 1.1}
TWO_ROOTS = {
    "clocks": [{"port": "clk", "period_ns": 4}, {"port": "aux", "period_ns": 8}],
    "clock_groups": [["clk"], ["aux"]],
}
DIVIDED = {
    **ROOT,
    "generated_clocks": [{"source": "clk", "pin": "div_ff/Q", "divide_by": 2}],
}


def _measured(*names: str) -> dict[str, float]:
    keys = [name.encode().hex() for name in names]
    return {f"clock__period_ns__{key}": 4 for key in keys} | {
        f"clock__registers__{key}": 2 for key in keys
    }


def _stub_engine(monkeypatch, propagated: int | None, **sweep) -> None:
    """A stubbed engine whose ``cts`` session reports ``propagated``."""
    metrics = {
        stage: {**values, **_measured("aux", "klt_gen_clk_0")}
        for stage, values in _STAGE_METRICS.items()
    }
    metrics["cts"]["clock__propagated"] = propagated
    if sweep:
        _stub_openroad_success(monkeypatch, stage_metrics=metrics, **sweep)
    else:
        _stub_openroad_success_with_post_route_spef(monkeypatch, stage_metrics=metrics)
    _stub_run_extract_for_post_route_spef(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)


def _env(tmp_path, monkeypatch, propagated, constraints=ROOT, **overrides) -> str:
    (tmp_path / ".git").mkdir(parents=True, exist_ok=True)
    request = _setup_success_env(
        tmp_path,
        monkeypatch,
        constraints=constraints,
        post_route_spef=True,
        outputs={"dir": "out"},
        **overrides,
    )
    (lib,) = (tmp_path / "install").rglob("*__tt_025C_1v80.lib")
    slow = lib.with_name(lib.name.replace("tt_025C_1v80", "ss_100C_1v60"))
    slow.write_text(lib.read_text().replace("tt_025C_1v80", "ss_100C_1v60"))
    _stub_engine(monkeypatch, propagated)
    return request


def _scripts(tmp_path) -> dict[str, list[str]]:
    """``{session: Tcl lines}``, with the run's own directory normalized."""
    return {
        path.stem.removeprefix("pnr_gcd_"): path.read_text()
        .replace(str(tmp_path), "RUN")
        .splitlines()
        for path in (tmp_path / "out").glob("pnr_*.tcl")
    }


def _modes(report) -> dict[str, str]:
    return {stage["name"]: stage["clock_mode"] for stage in report["stages"]}


def _all(mode: str) -> dict[str, str]:
    return {"floorplan": "ideal", "place": "ideal", "cts": mode, "route": mode}


@pytest.mark.parametrize("constraints", [ROOT, TWO_ROOTS, DIVIDED])
def test_sessions_after_cts_use_the_mode_cts_measured(
    tmp_path, monkeypatch, constraints
):
    scripts = {}
    for propagated, mode in ((0, "ideal"), (1, "propagated")):
        run = tmp_path / mode
        run.mkdir()
        report = run_place_and_route(_env(run, monkeypatch, propagated, constraints))
        assert _modes(report) == _all(mode)
        assert report["clock_mode"] == report["spef_sta"]["clock_mode"] == mode
        # A corner shares its `route` entry's mode, as in `klt sta`.
        assert [corner["name"] for corner in report["corners"]] == CORNERS
        assert not any("clock_mode" in corner for corner in report["corners"])
        scripts[mode] = _scripts(run)

    ideal, propagated = scripts["ideal"], scripts["propagated"]
    assert set(ideal) == set(propagated) == {"floorplan", "place", "cts"} | POST_CTS
    assert CLOCK_MODE_LINE in ideal["cts"]
    # Only a generated clock's own `cts` script switches the mode before its
    # repair (issue #10707); root-clock scripts carry no such line.
    assert (PROPAGATE in ideal["cts"]) == bool(constraints.get("generated_clocks"))
    for session, lines in propagated.items():
        if session not in POST_CTS:
            # The mode is not known yet: identical scripts whatever it will be.
            assert lines == ideal[session]
            continue
        # One line, after every clock exists and before the I/O delays, the
        # parasitics and the reports. Without a tree it is simply not there.
        at = lines.index(PROPAGATE)
        assert lines[:at] + lines[at + 1 :] == ideal[session]
        declared = ("create_clock", "create_generated_clock", "set_clock_groups")
        timed = ("global_route", "estimate_parasitics", "read_spef", "report_")
        assert (
            max(i for i, x in enumerate(lines) if x.lstrip().startswith(declared)) < at
        )
        assert at < min(i for i, x in enumerate(lines) if x.startswith(timed))


def test_a_cts_stage_that_does_not_report_its_mode_is_an_error(tmp_path, monkeypatch):
    request = _env(tmp_path, monkeypatch, None)
    with pytest.raises(PlaceAndRouteError, match="'cts' stage's clocks are propagated"):
        run_place_and_route(request)


@pytest.mark.parametrize(
    ("constraints", "measures"), [({}, False), ({"clock_period_ns": 5}, True)]
)
def test_runs_without_a_clock_port_stay_ideal(
    tmp_path, monkeypatch, constraints, measures
):
    # No clock at all has nothing to measure. A virtual clock drives no
    # register, so `cts` builds no tree for it and measures 0.
    report = run_place_and_route(_env(tmp_path, monkeypatch, 0, constraints))
    assert _modes(report) == _all("ideal")
    assert report["clock_mode"] == report["spef_sta"]["clock_mode"] == "ideal"
    scripts = _scripts(tmp_path)
    assert (CLOCK_MODE_LINE in scripts["cts"]) == measures
    assert not any(PROPAGATE in lines for lines in scripts.values())


def _slacks(setup: float | None, hold: float | None) -> dict[str, float]:
    values = {"timing__setup__ws": setup, "timing__hold__ws": hold}
    return {key: value for key, value in values.items() if value is not None}


@pytest.mark.parametrize(
    ("fast_hold", "worst_hold"), [(0.20188, 0.20188), (None, None)]
)
def test_the_sweep_aggregates_are_the_worst_corners(
    tmp_path, monkeypatch, fast_hold, worst_hold
):
    """The session that loads every corner can pair one corner's divider delay
    with another's data path. Its slack, which no corner has, is not reported,
    and a corner that measured nothing leaves no worst value to state."""
    request = _env(tmp_path, monkeypatch, 1, DIVIDED)
    spec = json.loads(Path(request).read_text())
    del spec["post_route_spef"]
    slow, fast = CORNERS
    _stub_engine(
        monkeypatch,
        1,
        corner_sweep_metrics=_slacks(-3.42, -1.83686),
        per_corner_sweep_metrics={
            slow: _slacks(-2.56, 0.35962),
            fast: _slacks(1.5, fast_hold),
        },
    )
    report = run_place_and_route(_write_request(Path(request), spec))
    assert report["clock_mode"] == "propagated"
    assert [corner["name"] for corner in report["corners"]] == CORNERS
    for scope in (report, report["stages"][-1]):
        assert scope["worst_setup_slack_ns"] == -2.56
        assert scope.get("worst_hold_slack_ns") == worst_hold


def test_the_target_stage_decides_the_top_level_mode(tmp_path, monkeypatch):
    for target, mode in (("place", "ideal"), ("cts", "propagated")):
        run = tmp_path / target
        run.mkdir()
        request = _env(run, monkeypatch, 1, target_stage=target)
        report = run_place_and_route(request)
        assert (report["clock_mode"], report["spef_sta"]) == (mode, None)


def test_clocks_without_a_port_are_never_declared_propagated():
    virtual = ClockConstraints(period_ns=5.0, propagated=True)
    assert not any("propagated" in line for line in virtual.declaration_lines())


# --------------------------------------------------------------------------- #
# --resume
# --------------------------------------------------------------------------- #


def _age_records(tmp_path) -> None:
    """Strip the field from every record, as a klt before #10681 wrote them."""
    records = list((tmp_path / "out").glob("*.commit.json"))
    assert len(records) == len(STAGE_ORDER)
    for path in records:
        record = json.loads(path.read_text())
        del record["stage_entry"]["clock_mode"]
        path.write_text(json.dumps(record))


def test_resume_over_an_older_run_retimes_cts_and_route(tmp_path, monkeypatch):
    request = _env(tmp_path, monkeypatch, 1)
    with monkeypatch.context() as old:
        # The older `cts` script had no metric, and nothing followed its mode.
        module = "klayout_tools.place_and_route_unconstrained.CLOCK_MODE_LINE"
        old.setattr(module, "")
        old.setattr(ClockConstraints, "timed_after", lambda self, stages: self)
        run_place_and_route(request)
    assert not any(PROPAGATE in lines for lines in _scripts(tmp_path).values())
    _age_records(tmp_path)

    report = run_place_and_route(request, resume=True)
    assert report["resume"]["resumed_stages"] == ["floorplan", "place"]
    assert _modes(report) == _all("propagated")
    assert PROPAGATE in _scripts(tmp_path)["route"]


def test_resume_over_an_older_clockless_run_fills_the_field_in(tmp_path, monkeypatch):
    request = _env(tmp_path, monkeypatch, 0, {})
    run_place_and_route(request)
    _age_records(tmp_path)
    report = run_place_and_route(request, resume=True)
    assert report["resume"]["resumed_stages"] == list(STAGE_ORDER)
    assert _modes(report) == _all("ideal")
    assert report["clock_mode"] == report["spef_sta"]["clock_mode"] == "ideal"


@pytest.mark.parametrize("dropped", [[], ["route"]])
def test_a_resumed_cts_stage_carries_its_mode_forward(tmp_path, monkeypatch, dropped):
    request = _env(tmp_path, monkeypatch, 1)
    first = run_place_and_route(request)
    for stage in dropped:
        (tmp_path / "out" / f"gcd_{stage}.commit.json").unlink()
    (tmp_path / "out/pnr_gcd_route_spef.tcl").unlink()
    report = run_place_and_route(request, resume=True)
    expected = [stage for stage in STAGE_ORDER if stage not in dropped]
    assert report["resume"]["resumed_stages"] == expected
    assert _modes(report) == _modes(first) == _all("propagated")
    assert report["spef_sta"]["clock_mode"] == "propagated"
    scripts = _scripts(tmp_path)
    assert all(PROPAGATE in scripts[session] for session in POST_CTS)


# --------------------------------------------------------------------------- #
# A generated clock without a tree (issue #10707)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("feedback", [True, False], ids=["feedback", "no-feedback"])
def test_a_generated_clock_stays_propagated_when_cts_builds_no_tree(tmp_path, feedback):
    """A generated clock is late by its source flop's CLK->Q delay whether or
    not CTS built it a tree, so a treeless ``cts`` script now runs, measures
    and reports exactly like one that built a tree; before, it ended
    ``ideal|clock__propagated 0``."""
    engine = FAKE_ENGINE.replace("set tree 1", "set tree 0")
    if not feedback:
        engine = engine.replace("{return DETECTED}", "return {}")
    result = _under_tclsh(tmp_path, engine)
    assert result.returncode == 0, result.stderr
    assert result.stderr.splitlines() == (EVENTS if feedback else NO_PATH_EVENTS)
    paths = [FEEDBACK_PATH] if feedback else []
    assert parse_feedback_paths(result.stdout) == {"feedback_paths": paths}


# --------------------------------------------------------------------------- #
# Live OpenROAD
# --------------------------------------------------------------------------- #


def _live_request(
    tmp_path, body: str, constraints: dict, corners=("tt_025C_1v80",), **overrides
) -> str:
    (tmp_path / "ring.v").write_text(
        f"module ring(input clk, input d, output q);\n{body}endmodule\n"
    )
    request = _base_request(
        netlist="ring.v", hdl_toplevel="ring", constraints=constraints, **overrides
    )
    request["pdk"]["sweep_corners"] = list(corners)
    return _write_request(tmp_path / "ring.json", request)


def _flop(name: str, d: str, q: str) -> str:
    return f"  sky130_fd_sc_hd__dfxtp_1 {name} (.CLK(clk), .D({d}), .Q({q}));\n"


@_LIVE_ONLY
def test_live_spef_sta_agrees_with_propagated_klt_sta(tmp_path, monkeypatch):
    monkeypatch.setenv("PDK", "sky130A")
    monkeypatch.chdir(tmp_path)
    count = 120
    body = f"  wire [{count}:0] r;\n  assign q = r[{count}];\n" + _flop(
        "f", "d", "r[0]"
    )
    body += "".join(_flop(f"g{i}", f"r[{i}]", f"r[{i + 1}]") for i in range(count))
    constraints = {
        "clock_port": "clk",
        "clock_period_ns": 2,
        "input_delay_ns": 0.2,
        "output_delay_ns": 0.2,
    }
    report = run_place_and_route(
        _live_request(tmp_path, body, constraints, post_route_spef=True)
    )
    spef = report["spef_sta"]
    assert _modes(report) == _all("propagated")
    assert report["clock_mode"] == spef["clock_mode"] == "propagated"

    slack = {}
    for propagated in (False, True):
        sta = run_sta(
            _write_request(
                tmp_path / "sta.json",
                {
                    "def": report["def_path"],
                    "spef": spef["spef_path"],
                    "hdl_toplevel": "ring",
                    "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": CORNERS[1]},
                    "constraints": {**constraints, "propagated_clock": propagated},
                },
            )
        )
        slack[sta["clock_mode"]] = sta["worst_slack_ns"]
    assert spef["worst_slack_ns"] == slack["propagated"] != slack["ideal"]


@_LIVE_ONLY
def test_live_single_register_builds_no_tree_and_stays_ideal(tmp_path, monkeypatch):
    monkeypatch.setenv("PDK", "sky130A")
    monkeypatch.chdir(tmp_path)
    request = _live_request(tmp_path, _flop("f", "d", "q"), ROOT, target_stage="cts")
    floorplan = json.loads(Path(request).read_text())
    floorplan["floorplan"]["utilization_pct"] = 5
    report = run_place_and_route(_write_request(Path(request), floorplan))
    assert report["clock_roots"][0]["clocked_registers"] == 1
    assert _modes(report) == {"floorplan": "ideal", "place": "ideal", "cts": "ideal"}
    assert report["clock_mode"] == "ideal"


@_LIVE_ONLY
def test_live_sweep_reports_no_slack_that_no_corner_has(tmp_path, monkeypatch):
    """A divider clocking eight flops, over three corners. The session that
    loads all three reports a hold violation, and every corner on its own is
    clean."""
    monkeypatch.setenv("PDK", "sky130A")
    monkeypatch.chdir(tmp_path)
    body = "  wire dq, dn;\n  wire [8:0] r;\n  assign r[0] = d;\n  assign q = r[8];\n"
    body += "  sky130_fd_sc_hd__inv_1 inv(.A(dq), .Y(dn));\n"
    body += _flop("div_ff", "dn", "dq")
    body += "".join(
        _flop(f"f{i}", f"r[{i}]", f"r[{i + 1}]").replace("(clk)", "(dq)")
        for i in range(8)
    )
    delays = {"clock_period_ns": 10, "input_delay_ns": 0.2, "output_delay_ns": 0.2}
    request = Path(
        _live_request(
            tmp_path,
            body,
            {**DIVIDED, **delays},
            corners=("ff_n40C_1v95", "tt_025C_1v80", "ss_n40C_1v28"),
            outputs={"dir": "out"},
        )
    )
    spec = json.loads(request.read_text())
    spec["floorplan"]["utilization_pct"] = 10
    report = run_place_and_route(_write_request(request, spec))
    assert report["clock_mode"] == "propagated"
    combined = json.loads(
        (tmp_path / "out/ring_route_corners_metrics.json").read_text()
    )
    holds = [corner["hold_slack_ns"] for corner in report["corners"]]
    assert combined["timing__hold__ws"] < 0 < min(holds)
    assert report["worst_hold_slack_ns"] == min(holds)
    setups = [corner["setup_slack_ns"] for corner in report["corners"]]
    assert report["worst_setup_slack_ns"] == min(setups)


# --------------------------------------------------------------------------- #
# A generated clock without a tree, live (issue #10707)
# --------------------------------------------------------------------------- #


def _divider_request(tmp_path, feedback: bool, constraints: dict) -> str:
    """Two flops at 5% utilization: `div_ff` divides `clk` onto `dq`, which
    clocks `one`. With `feedback` the divider's D is its own Q through an
    inverter (the toggle flip-flop of issue #10098); without it, the port `e`."""
    d, body = "e", "  wire dq;\n"
    if feedback:
        d = "dn"
        body += "  wire dn;\n  sky130_fd_sc_hd__inv_1 inv(.A(dq), .Y(dn));\n"
    body += f"  sky130_fd_sc_hd__dfxtp_1 div_ff (.CLK(clk), .D({d}), .Q(dq));\n"
    body += "  sky130_fd_sc_hd__dfxtp_1 one (.CLK(dq), .D(d), .Q(q));\n"
    (tmp_path / "top.v").write_text(
        f"module top(input clk, input d, input e, output q);\n{body}endmodule\n"
    )
    request = _base_request(
        netlist="top.v",
        hdl_toplevel="top",
        constraints=constraints,
        post_route_spef=True,
        outputs={"dir": "out"},
    )
    request["pdk"]["sweep_corners"] = CORNERS
    request["floorplan"]["utilization_pct"] = 5
    return _write_request(tmp_path / "top.json", request)


@_LIVE_ONLY
@pytest.mark.parametrize(
    ("feedback", "period"), [(False, 2), (True, 0.5)], ids=["no-feedback", "feedback"]
)
def test_live_generated_clock_without_a_tree_reports_what_klt_sta_does(
    tmp_path, monkeypatch, feedback, period
):
    """Before the fix ``route`` timed both designs with ideal clocks, which
    leave out the divider's CLK->Q delay: the no-feedback design reported
    +0.22778 ns of hold and no violation where ``klt sta`` with propagated
    clocks gave -0.06215 ns and one, and the 0.5 ns feedback design reported
    neither of its setup and hold violations."""
    monkeypatch.setenv("PDK", "sky130A")
    monkeypatch.chdir(tmp_path)
    constraints = {
        **DIVIDED,
        "clock_period_ns": period,
        "input_delay_ns": 0.2,
        "output_delay_ns": 0.2,
    }
    report = run_place_and_route(_divider_request(tmp_path, feedback, constraints))
    assert _modes(report) == _all("propagated")
    spef = report["spef_sta"]
    assert spef["clock_mode"] == "propagated"
    sta = run_sta(
        _write_request(
            tmp_path / "sta.json",
            {
                "def": report["def_path"],
                "spef": spef["spef_path"],
                "hdl_toplevel": "top",
                "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": CORNERS[1]},
                "constraints": {**constraints, "propagated_clock": True},
            },
        )
    )
    route = report["stages"][-1]
    assert route["nominal_hold_slack_ns"] == pytest.approx(
        sta["worst_hold_slack_ns"], abs=0.01
    )
    assert route["hold_violation_count"] == sta["hold_violation_count"]
    assert spef["worst_slack_ns"] == sta["worst_slack_ns"]
    if feedback:
        # Hold repair will not worsen a setup path that is already violated,
        # so the hold violation stays, and is now reported.
        assert (route["hold_violation_count"], route["setup_violation_count"]) == (1, 1)
    else:
        # Hold repair saw the divider's delay and inserted a hold cell.
        assert route["hold_violation_count"] == 0
        assert "dlygate" in Path(report["verilog_path"]).read_text()
