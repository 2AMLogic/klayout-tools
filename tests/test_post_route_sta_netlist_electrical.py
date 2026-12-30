"""`klt sta` electrical limit checks on a Verilog netlist (issue #9740).

A `verilog` request used to answer `electrical_checks: null`, because only a
DEF session ran the `report_check_types` block (issue #3005), while OpenSTA
reported Liberty max-capacitance violators on the same netlist. The same
block is now emitted and parsed for both input modes. These tests pin its
place in the session script, the per-class coverage states, the per-corner
block, and -- against a live OpenROAD -- agreement with a direct OpenSTA
report on a hierarchical netlist with an overloaded driver.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import post_route_sta as sta
from klayout_tools import post_route_sta_electrical as electrical
from klayout_tools.post_route_sta import PostRouteStaError, run_sta
from klayout_tools.post_route_sta_limit_census import _empty_census
from test_post_route_sta import (
    _LIVE_ONLY,
    _STA_METRICS,
    _make_pdk_install,
    _setup_verilog_success_env,
    _write_request,
)
from test_post_route_sta_limit_census import _census_block

_PINNED = "26Q3-1510-g6cb3f2b704"
_CLASSES = {
    "max_transition": (electrical._MAX_SLEW_BEGIN, electrical._MAX_SLEW_END),
    "max_capacitance": (electrical._MAX_CAP_BEGIN, electrical._MAX_CAP_END),
    "min_pulse_width": (electrical._MIN_PULSE_BEGIN, electrical._MIN_PULSE_END),
    "min_period": (electrical._MIN_PERIOD_BEGIN, electrical._MIN_PERIOD_END),
}
_CLEAN = "KLT_ELECTRICAL_OK"
_UNSUPPORTED = "KLT_ELECTRICAL_UNSUPPORTED"
#: One max-capacitance violator and the net the emitted Tcl maps it to.
_CAP_VIOLATING = "\n".join(
    [
        "u_drv/Y 0.18128 0.61478 -0.43350 (VIOLATED)",
        "KLT_ELECTRICAL_NET u_drv/Y ctl",
        _CLEAN,
    ]
)
_STATE_BODY = {"clean": _CLEAN, "unsupported": _UNSUPPORTED, "missing": None}
_STATE_COVERAGE = {
    "clean": "checked",
    "unsupported": "unsupported",
    "missing": "not_run",
}
_CONSTRAINTS = {"clock_port": "clk", "clock_period_ns": 2.0, "input_delay_ns": 0.0}


def _session_stdout(**bodies: str | None) -> str:
    """The electrical region of one stubbed session: every class in report
    order, its markers around ``bodies[class]`` (a clean ``KLT_ELECTRICAL_OK``
    by default) or absent when that body is ``None``."""
    lines: list[str] = []
    for name, (begin, end) in _CLASSES.items():
        body = bodies.get(name, _CLEAN)
        if body is not None:
            lines += [begin, body, end]
    lines.append(f"KLT_WIRE_LOAD_SESSION {_PINNED}")
    return "\n".join(lines)


def _stub_engine(monkeypatch, *sessions: str) -> None:
    """Stand in for `openroad`: the pinned build, `_STA_METRICS`, and one
    given stdout per corner session."""
    stdout = iter(sessions)

    def run(argv, **kwargs):
        if argv[1] == "-version":
            return fake_completed(stdout=_PINNED)
        Path(argv[4]).write_text(json.dumps(_STA_METRICS), encoding="utf-8")
        return fake_completed(stdout=next(stdout))

    patch_openroad_run(monkeypatch, run)


def test_electrical_block_is_the_last_report_of_either_input_mode():
    """The identical marker block follows each session's own parasitics setup
    -- `read_spef` for a DEF, the wire-load setters for a netlist -- and only
    the constraint-completeness query comes after it, as before #9740."""
    block_lines = sta._electrical_check_lines()
    first_marker = block_lines[1]
    kwargs = dict(
        tech_lef="/pdk/tech.lef",
        cell_lef="/pdk/cells.lef",
        liberty_path="/pdk/lib.lib",
        clock_port="clk",
        clock_period_ns=2.5,
    )
    sessions = {
        "read_def /d/top.def": sta._sta_script_lines(def_path="/d/top.def", **kwargs),
        "read_spef /d/top.spef": sta._sta_script_lines(
            def_path="/d/top.def", spef_path="/d/top.spef", **kwargs
        ),
        "set_wire_load_model -name {Small}": sta._sta_netlist_script_lines(
            verilog_path="/d/top.v",
            hdl_toplevel="top",
            wire_load_model="Small",
            wire_load_mode="top",
            **kwargs,
        ),
    }
    for setup, lines in sessions.items():
        assert lines.count(first_marker) == 1, setup
        start = lines.index(first_marker) - 1
        assert lines.index(setup) < start, setup
        assert lines[start : start + len(block_lines)] == block_lines, setup
        trailing = lines[start + len(block_lines) :]
        assert trailing == sta._constraint_completeness_lines(), setup


@pytest.mark.parametrize("state", list(_STATE_BODY))
@pytest.mark.parametrize("cls", list(_CLASSES))
def test_netlist_class_coverage_follows_its_own_marker_block(
    tmp_path, monkeypatch, cls, state
):
    """A clean block is `checked` with a real zero, a fired Tcl `catch` is
    `unsupported`, and an absent block is `not_run` -- each for its own class
    only, and never for the session's other classes."""
    _stub_engine(monkeypatch, _session_stdout(**{cls: _STATE_BODY[state]}))

    report = run_sta(_setup_verilog_success_env(tmp_path, monkeypatch))

    assert report["geometry_source"] == "netlist_estimate"
    block = report["electrical_checks"]
    assert block["parasitics_source"] == "none"
    assert set(block) == {"parasitics_source", *_CLASSES}
    for name in _CLASSES:
        other_class = name != cls or state == "clean"
        assert block[name]["coverage"] == (
            "checked" if other_class else _STATE_COVERAGE[state]
        ), name
        assert block[name]["violation_count"] == (0 if other_class else None), name
        assert block[name]["worst_pin"] is None, name


def test_netlist_run_reports_violators_and_the_wire_load_in_effect(
    tmp_path, monkeypatch
):
    """A netlist session's violators reach the response with their nets, next
    to the `wire_load` block that says which estimate model produced them."""
    session = _session_stdout(max_capacitance=_CAP_VIOLATING, min_period=None)
    _stub_engine(
        monkeypatch,
        session
        + "\n"
        + _census_block("min_pulse_width", (4, 4, 0, 0), margin=(0.321, "ff1/CLK")),
    )
    request_path = _setup_verilog_success_env(
        tmp_path,
        monkeypatch,
        constraints={
            "clock_port": "clk",
            "clock_period_ns": 1.1,
            "wire_load_model": "Medium",
            "wire_load_mode": "top",
        },
    )

    report = run_sta(request_path)

    block = report["electrical_checks"]
    assert block["parasitics_source"] == "none"
    assert block["max_capacitance"] == {
        "coverage": "checked",
        "limit_source": "liberty",
        "unit": "pF",
        "violation_count": 1,
        "net_count": 1,
        "worst_excess": 0.4335,
        "worst_pin": "u_drv/Y",
        "limit_census": _empty_census("pins"),
    }
    for name in ("max_transition", "min_pulse_width"):
        assert block[name]["coverage"] == "checked", name
        assert block[name]["violation_count"] == 0, name
    pulse = block["min_pulse_width"]
    assert (pulse["min_slack_ns"], pulse["min_slack_pin"]) == (0.321, "ff1/CLK")
    assert block["min_period"]["coverage"] == "not_run"
    assert report["wire_load"] == {
        "model": "Medium",
        "model_source": "request",
        "mode": "top",
        "mode_source": "request",
    }
    assert (report["wire_load_model"], report["wire_load_mode"]) == ("Medium", "top")


def test_netlist_multi_corner_reports_electrical_checks_per_corner(
    tmp_path, monkeypatch
):
    """Each `corners[]` entry carries its own session's block: the violation
    and the unsupported class land on the corner whose session printed them."""
    request_path = Path(_setup_verilog_success_env(tmp_path, monkeypatch))
    second = "ss_100C_1v60"
    _make_pdk_install(tmp_path / "install", "sky130A", corner=second)
    request = json.loads(request_path.read_text(encoding="utf-8"))
    request["pdk"]["corners"] = [request["pdk"].pop("corner"), second]
    request_path.write_text(json.dumps(request), encoding="utf-8")
    _stub_engine(
        monkeypatch,
        _session_stdout(),
        _session_stdout(max_capacitance=_CAP_VIOLATING, max_transition=_UNSUPPORTED),
    )

    report = run_sta(request_path)

    assert "electrical_checks" not in report
    assert [entry["corner"] for entry in report["corners"]] == [
        "tt_025C_1v80",
        second,
    ]
    clean, violating = (entry["electrical_checks"] for entry in report["corners"])
    for block in (clean, violating):
        assert block["parasitics_source"] == "none"
    assert clean["max_capacitance"]["violation_count"] == 0
    assert clean["max_transition"]["coverage"] == "checked"
    assert violating["max_capacitance"]["worst_pin"] == "u_drv/Y"
    assert violating["max_transition"]["coverage"] == "unsupported"


def _netlist(top_sinks: int, ctrl_sinks: int, *, clock_fed: bool = False) -> str:
    """A hierarchical netlist with two drivers: `u_top_drv` at the top level
    feeds `top_sinks` one-pin `leaf_a` instances through sub-module ports,
    and `u_ctrl/u_drv`, inside a sub-module, feeds `ctrl_sinks` two-pin
    `leaf_b` instances. `clock_fed` makes the top driver an `and2_1` gate the
    clock feeds directly."""
    width = top_sinks + ctrl_sinks
    driver = (
        "  sky130_fd_sc_hd__and2_1 u_top_drv(.A(a), .B(clk), .X(en));"
        if clock_fed
        else "  sky130_fd_sc_hd__inv_1 u_top_drv(.A(a), .Y(en));"
    )
    return "\n".join(
        [
            "module leaf_a(input a, output y);",
            "  sky130_fd_sc_hd__inv_1 u_inv(.A(a), .Y(y));",
            "endmodule",
            "module leaf_b(input a, output y);",
            "  sky130_fd_sc_hd__nand2_1 u_nand(.A(a), .B(a), .Y(y));",
            "endmodule",
            "module ctrl(input a, output z);",
            "  sky130_fd_sc_hd__inv_1 u_drv(.A(a), .Y(z));",
            "endmodule",
            f"module top(input clk, input a, output [{width - 1}:0] y);",
            "  wire en;",
            "  wire ctl;",
            driver,
            "  ctrl u_ctrl(.a(a), .z(ctl));",
            *(f"  leaf_a u_a{i}(.a(en), .y(y[{i}]));" for i in range(top_sinks)),
            *(
                f"  leaf_b u_b{i}(.a(ctl), .y(y[{top_sinks + i}]));"
                for i in range(ctrl_sinks)
            ),
            "endmodule",
            "",
        ]
    )


def _live_request(tmp_path, netlist: str, name: str, **extra) -> str:
    (tmp_path / f"{name}.v").write_text(netlist, encoding="utf-8")
    request = {
        "verilog": f"{name}.v",
        "hdl_toplevel": "top",
        "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
        "constraints": _CONSTRAINTS,
    }
    request.update(extra)
    return _write_request(tmp_path / f"{name}.json", request)


def _direct_violators(script: Path) -> dict[str, list[tuple[str, float]]]:
    """``{class: [(pin, value - limit), ...]}`` from a hand-run of OpenSTA's
    own ``report_check_types -violators`` over the setup lines of the session
    script ``script`` -- everything before its first report -- so the
    reference reads the same Liberty and constraints the `klt sta` session
    did."""
    prefix: list[str] = []
    for line in script.read_text(encoding="utf-8").splitlines():
        if line.startswith("report_"):
            break
        prefix.append(line)
    direct = script.with_name(f"direct_{script.name}")
    direct.write_text(
        "\n".join(
            [
                *prefix,
                "report_check_types -max_slew -max_capacitance -violators -digits 5",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    completed = sta.run_openroad(
        str(direct), str(direct.with_suffix(".json")), error_cls=PostRouteStaError
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    rows = {"max_transition": [], "max_capacitance": []}
    current = None
    for line in completed.stdout.splitlines():
        stripped = line.strip()
        if stripped in ("max slew", "max capacitance"):
            current = "max_transition" if stripped == "max slew" else "max_capacitance"
        elif "(VIOLATED)" in stripped:
            pin, limit, value, _slack, _violated = stripped.split()
            rows[current].append((pin, float(value) - float(limit)))
    return rows


def _assert_matches_direct(
    block: dict, direct: dict[str, list[tuple[str, float]]], net_count: int
) -> None:
    """The engine's report is worst-first, so its first row is the pin `klt
    sta` names; every violator sits on one of `net_count` nets."""
    for name, rows in direct.items():
        result = block[name]
        assert result["coverage"] == "checked", name
        assert result["violation_count"] == len(rows), name
        assert result["net_count"] == net_count, name
        if rows:
            assert result["worst_pin"] == rows[0][0], name
            assert result["worst_excess"] == round(
                max(excess for _pin, excess in rows), 5
            ), name


@_LIVE_ONLY
@pytest.mark.parametrize(
    ("sinks", "clock_fed", "capacitance_pins"),
    [
        ((96, 128), False, ["u_ctrl/u_drv/Y", "u_top_drv/Y"]),
        ((128, 128), True, ["u_ctrl/u_drv/Y"]),
        ((2, 2), False, []),
    ],
    ids=["overloaded", "clock-fed driver", "clean"],
)
def test_live_engine_netlist_electrical_checks_match_direct_report(
    tmp_path, sinks, clock_fed, capacitance_pins
):
    """Engine integration (issue #9740): the pins `klt sta` reports for a
    hierarchical netlist are the ones OpenSTA's own
    `report_check_types -max_slew -max_capacitance -violators` lists under
    the same Liberty and constraints, worst first. A driver the ideal clock
    feeds is left out by OpenSTA itself -- and `verilog` mode is always
    ideal-clock."""
    report = run_sta(
        _live_request(tmp_path, _netlist(*sinks, clock_fed=clock_fed), "netlist"),
        pdk_variant="sky130A",
    )

    block = report["electrical_checks"]
    assert report["geometry_source"] == "netlist_estimate"
    assert block["parasitics_source"] == "none"
    direct = _direct_violators(tmp_path / ".klt" / "sta" / "sta_netlist.tcl")
    assert [pin for pin, _excess in direct["max_capacitance"]] == capacitance_pins
    _assert_matches_direct(block, direct, net_count=len(capacitance_pins))
    for name in ("min_pulse_width", "min_period"):
        assert block[name]["coverage"] == "checked", name
        assert block[name]["violation_count"] == 0, name


@_LIVE_ONLY
def test_live_engine_netlist_electrical_checks_follow_the_wire_load_model(tmp_path):
    """The numbers are against the session's wire-load estimate: selecting a
    model raises the same netlist's excess above its pin-capacitance-only
    value, each run agrees with its own direct report, `parasitics_source`
    stays `"none"`, and `wire_load` names the model in effect."""
    excess: dict[str, float] = {}
    for name, constraints in (
        ("pin_only", {}),
        ("wire_load", {"wire_load_model": "Huge"}),
    ):
        report = run_sta(
            _live_request(
                tmp_path,
                _netlist(96, 128),
                name,
                constraints={**_CONSTRAINTS, **constraints},
            ),
            pdk_variant="sky130A",
        )
        block = report["electrical_checks"]
        assert block["parasitics_source"] == "none"
        direct = _direct_violators(tmp_path / ".klt" / "sta" / f"sta_{name}.tcl")
        _assert_matches_direct(block, direct, net_count=2)
        excess[name] = block["max_capacitance"]["worst_excess"]
        assert report["wire_load"]["model"] == constraints.get("wire_load_model")

    assert excess["wire_load"] > excess["pin_only"]


@_LIVE_ONLY
def test_live_engine_netlist_multi_corner_reports_electrical_checks_per_corner(
    tmp_path,
):
    """Every `corners[]` entry carries its own corner's checks, each equal to
    that corner's own direct report."""
    corners = ["tt_025C_1v80", "ss_100C_1v60"]
    report = run_sta(
        _live_request(
            tmp_path,
            _netlist(96, 128),
            "netlist",
            pdk={"cell_library": "sky130_fd_sc_hd", "corners": corners},
            constraints={**_CONSTRAINTS, "wire_load_model": "Huge"},
        ),
        pdk_variant="sky130A",
    )

    assert "electrical_checks" not in report
    assert [entry["corner"] for entry in report["corners"]] == corners
    for entry in report["corners"]:
        assert entry["electrical_checks"]["parasitics_source"] == "none"
        assert entry["wire_load"]["model"] == "Huge"
        assert entry["wire_load"]["model_source"] == "request"
        direct = _direct_violators(
            tmp_path / ".klt" / "sta" / f"sta_netlist__{entry['corner']}.tcl"
        )
        _assert_matches_direct(entry["electrical_checks"], direct, net_count=2)
