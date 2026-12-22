"""``run_sta`` end-to-end for the port- and edge-qualified ``klt sta`` timing
exceptions (issue #10036): the stubbed-engine integration (generated-script
shape and seam, response echo on both response shapes, request-error
surfacing, the ``_comment`` request annotation) and the pinned-engine
regression the issue asked for -- a clock-as-data sampler whose capture edge
coincides with one edge of the sampled clock: the coincident pair reports a
hold violation, ``false_path_edges`` removes it, and the opposite-edge setup
and hold checks stay timed. An edge-qualified multicycle measures exactly
the paths its edge selects. The offline validator/emitter/parse tests live
in ``test_sta_edge_exceptions.py``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import post_route_sta
from klayout_tools.post_route_sta import PostRouteStaError, run_sta
from test_post_route_sta import (
    _LIVE_ONLY,
    _boundary_constraints,
    _setup_multi_corner_env,
    _setup_verilog_success_env,
    _stub_openroad_capture,
    _write,
    _write_request,
)
from test_sta_edge_exceptions import _PORT_ENTRY
from test_sta_multicycle_run import (
    _mcp_stdout,
    _multicycle_constraints,
    _stub_openroad_multicycle,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_CUTS = [{"port": "a_in", "edge": "rise"}, {"port": "b_in", "edge": "fall"}]


# -- run_sta integration (stubbed engine, no engine needed) ----------------- #


def test_run_sta_false_path_edges_single_corner(tmp_path, monkeypatch):
    request_path = _setup_verilog_success_env(
        tmp_path, monkeypatch, constraints=_boundary_constraints(false_path_edges=_CUTS)
    )
    scripts = _stub_openroad_capture(monkeypatch, {None: "boundary_tt_025C_1v80"})

    report = run_sta(request_path)

    script = scripts[0]
    assert "set_false_path -rise_from [dict get $klt_ports_by_name a_in]" in script
    assert "set_false_path -fall_from [dict get $klt_ports_by_name b_in]" in script
    assert "set_false_path -from" not in script
    # after the I/O delays, before every report -- the #2968 seam
    assert script.index("set_input_delay") < script.index("set_false_path -rise_from")
    assert script.index("set_false_path -fall_from") < script.index(
        "report_worst_slack_metric -setup"
    )
    assert "false_path_edge a_in {input inout bidirect}" in script
    assert report["false_path_edges"] == _CUTS
    assert "false_path_from" not in report


def test_run_sta_without_false_path_edges_has_no_echo_or_cuts(tmp_path, monkeypatch):
    for extra in ({}, {"false_path_edges": []}, {"false_path_from": ["a_in"]}):
        request_path = _setup_verilog_success_env(
            tmp_path, monkeypatch, constraints=_boundary_constraints(**extra)
        )
        scripts = _stub_openroad_capture(monkeypatch, {None: "boundary_tt_025C_1v80"})
        report = run_sta(request_path)
        assert "false_path_edges" not in report
        assert "-rise_from" not in scripts[0] and "-fall_from" not in scripts[0]


def test_run_sta_false_path_edges_multi_corner_every_session(tmp_path, monkeypatch):
    request_path = _setup_multi_corner_env(
        tmp_path, monkeypatch, constraints=_boundary_constraints(false_path_edges=_CUTS)
    )
    scripts = _stub_openroad_capture(
        monkeypatch,
        {
            "tt_025C_1v80": "boundary_tt_025C_1v80",
            "ss_100C_1v60": "boundary_ss_100C_1v60",
        },
    )

    report = run_sta(request_path)

    assert len(scripts) == 2
    assert all(
        "set_false_path -rise_from [dict get $klt_ports_by_name a_in]" in s
        for s in scripts
    )
    # corner-invariant: hoisted once, never repeated per corner
    assert report["false_path_edges"] == _CUTS
    assert all("false_path_edges" not in entry for entry in report["corners"])


def test_run_sta_false_path_edges_rejected_by_engine_check(tmp_path, monkeypatch):
    request_path = _setup_verilog_success_env(
        tmp_path,
        monkeypatch,
        constraints=_boundary_constraints(false_path_edges=[_CUTS[0]]),
    )
    block = (
        f"{post_route_sta._PORT_CHECK_BEGIN}\n"
        "false_path_edge\ta_in\tdirection_output\n"
        f"{post_route_sta._PORT_CHECK_END}\n"
    )

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["openroad", "-version"]:
            return fake_completed(stdout="unknown \n")
        return fake_completed(returncode=3, stdout=block)

    patch_openroad_run(monkeypatch, fake_run)
    with pytest.raises(PostRouteStaError) as excinfo:
        run_sta(request_path)
    message = str(excinfo.value)
    assert message.startswith("constraints.false_path_edges rejected")
    assert "constraints.false_path_edges['a_in']: port direction is 'output'" in message


def test_run_sta_false_path_edges_validation_runs_before_engine(tmp_path, monkeypatch):
    request_path = _setup_verilog_success_env(
        tmp_path,
        monkeypatch,
        constraints=_boundary_constraints(false_path_edges=[_CUTS[0], _CUTS[0]]),
    )

    def fail_run(*args, **kwargs):
        raise AssertionError("engine must not run for an invalid request")

    patch_openroad_run(monkeypatch, fail_run)
    with pytest.raises(PostRouteStaError, match="repeats the port and edge pair"):
        run_sta(request_path)


def test_run_sta_edge_qualified_multicycle_in_with_and_without_sessions(
    tmp_path, monkeypatch
):
    entry = {**_PORT_ENTRY, "to": "ff_fb"}
    request_path = _setup_verilog_success_env(
        tmp_path,
        monkeypatch,
        constraints=_multicycle_constraints(multicycle_paths=[entry]),
    )
    scripts = _stub_openroad_multicycle(
        monkeypatch, _mcp_stdout(2.89875, 0.89875, 0.84491)
    )

    report = run_sta(request_path)

    assert report["multicycle_engine_sessions"] == len(scripts) == 2
    for script in scripts:
        # the with- and the without-session measure the same qualified selection
        assert (
            "find_timing_paths -fall_from $klt_mcp_from(0) -rise_to $klt_mcp_to(0) "
            "-path_delay max" in script
        )
        assert "klt_mcp_end_objs $klt_from $klt_fkind" in script
    assert (
        "set_multicycle_path 2 -setup -fall_from $klt_mcp_from(0) "
        "-rise_to $klt_mcp_to(0) ;# klt mcp 0" in scripts[0]
    )
    assert scripts[1].count("set_multicycle_path") == 0  # the without-run
    (record,) = report["multicycle_paths"]
    assert record == {
        "index": 0,
        "from_port": "clk_in",
        "from_edge": "fall",
        "through": None,
        "to": "ff_fb",
        "to_edge": "rise",
        "setup": 2,
        "hold": 1,
        "matched_endpoints": 1,
        "setup_slack_ns": {"with": 2.89875, "without": 0.89875},
        "hold_slack_ns": {"with": 0.84491, "without": 0.84491},
    }


def test_run_sta_port_selector_matching_nothing_names_the_port(tmp_path, monkeypatch):
    request_path = _setup_verilog_success_env(
        tmp_path,
        monkeypatch,
        constraints=_multicycle_constraints(multicycle_paths=[_PORT_ENTRY]),
    )
    scripts = _stub_openroad_multicycle(
        monkeypatch,
        {
            "with": (
                "===KLT_STA_MCPERR_BEGIN===\nMCPERR\t0\tfrom_port matched_nothing\n"
                "===KLT_STA_MCPERR_END===\n"
            )
        },
    )
    with pytest.raises(PostRouteStaError) as excinfo:
        run_sta(request_path)
    assert "constraints.multicycle_paths[0].from_port matches no port" in str(
        excinfo.value
    )
    assert "get_ports -quiet $klt_sel" in scripts[0]


# -- `_comment`: the inert request annotation ------------------------------- #


def _annotated(tmp_path, monkeypatch, value, **request_overrides) -> str:
    request_path = _setup_verilog_success_env(
        tmp_path, monkeypatch, **request_overrides
    )
    path = Path(request_path)
    request = json.loads(path.read_text())
    request["_comment"] = value
    path.write_text(json.dumps(request))
    return request_path


@pytest.mark.parametrize(
    "value", ["why this period", ["a", 1], {"owner": "timing"}, 3.5, True, None]
)
def test_run_sta_accepts_a_comment_annotation(tmp_path, monkeypatch, value):
    # the field check passes; the run stops on the deliberately incomplete pdk
    request_path = _annotated(
        tmp_path, monkeypatch, value, pdk={"corner": "tt_025C_1v80"}
    )
    with pytest.raises(PostRouteStaError, match="pdk.cell_library is required"):
        run_sta(request_path)


def test_run_sta_comment_is_never_echoed_and_a_typo_beside_it_still_fails(
    tmp_path, monkeypatch
):
    request_path = _annotated(tmp_path, monkeypatch, {"note": "see review"})
    _stub_openroad_capture(monkeypatch, {None: "boundary_tt_025C_1v80"})
    report = run_sta(request_path)
    assert "_comment" not in report

    path = Path(request_path)
    request = json.loads(path.read_text())
    request["commment"] = "misspelt"
    path.write_text(json.dumps(request))
    with pytest.raises(PostRouteStaError, match="unknown field.*commment"):
        run_sta(request_path)


def test_run_sta_comment_belongs_to_the_hashed_request(tmp_path, monkeypatch):
    digests = []
    for note in ("first", "second"):
        (tmp_path / note).mkdir()
        request_path = _annotated(
            tmp_path / note,
            monkeypatch,
            note,
            constraints=_multicycle_constraints(),
        )
        _stub_openroad_multicycle(monkeypatch, _mcp_stdout(5.46515, -0.53485, 2.29215))
        digests.append(run_sta(request_path)["provenance"]["request_sha256"])
    assert len(set(digests)) == 2


# -- live engine (openroad on PATH + PDK_ROOT with sky130A) ------------------ #


def _sampler_netlist() -> str:
    """A clock-as-data sampler: ``clk_in`` clocks ``ff_a``/``ff_samp`` *and*
    feeds ``ff_cap``'s data pin, so ``ff_cap`` samples the clock itself on
    ``clk_cap``. The two clocks are declared in phase, so the rising edge of
    ``clk_in`` puts a data transition at ``ff_cap/D`` exactly on the capture
    edge (the coincident pair, a functional don't-care); the falling edge one
    half period away is the real check. ``ff_a -> ff_b`` is an ordinary
    register-to-register path."""
    return """module top (clk_cap, clk_in, d_in, q_b, q_samp, q_cap);
  input clk_cap, clk_in, d_in;
  output q_b, q_samp, q_cap;
  wire q_a, w;
  sky130_fd_sc_hd__dfxtp_1 ff_a (.CLK(clk_in), .D(d_in), .Q(q_a));
  sky130_fd_sc_hd__inv_1 u_inv (.A(q_a), .Y(w));
  sky130_fd_sc_hd__dfxtp_1 ff_b (.CLK(clk_in), .D(w), .Q(q_b));
  sky130_fd_sc_hd__dfxtp_1 ff_cap (.CLK(clk_cap), .D(clk_in), .Q(q_cap));
endmodule
"""


#: ``clk_cap`` is the primary clock. Its hold uncertainty (clock jitter) is
#: what makes the zero-delay coincident pair violate by construction: the
#: data transition lands inside the widened capture window at every corner,
#: while the opposite-edge check keeps ~0.84 ns of margin.
_LIVE_CONSTRAINTS = {
    "clocks": [
        {"port": "clk_cap", "period_ns": 2.0},
        {"port": "clk_in", "period_ns": 2.0},
    ],
    "clock_uncertainty_ns": {"hold_ns": 0.2},
    "report_instances": ["ff_cap", "ff_b"],
}


def _sampler_request(tmp_path: Path, **constraints) -> str:
    tmp_path.mkdir(exist_ok=True)
    _write(tmp_path / "sampler.v", _sampler_netlist())
    return _write_request(
        tmp_path / "request.json",
        {
            "verilog": "sampler.v",
            "hdl_toplevel": "top",
            "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
            "constraints": {**_LIVE_CONSTRAINTS, **constraints},
        },
    )


def _into(report, instance):
    return report["instance_paths"][instance]["into"]


@_LIVE_ONLY
def test_live_engine_false_path_edges_cut_one_edge_and_keep_the_other_timed(
    tmp_path,
):
    """The #10036 regression on the pinned engine. Uncut, the coincident
    rising-edge pair violates hold. ``false_path_edges`` on that edge removes
    the violation and leaves the opposite-edge setup and hold checks timed
    with their uncut slack; the same cut on the *other* edge leaves the
    coincident pair violating (the exception is edge-specific)."""
    plain = run_sta(_sampler_request(tmp_path), pdk_variant="sky130A")
    assert plain["hold_violation_count"] >= 1
    assert _into(plain, "ff_cap")["hold"]["slack_ns"] < 0

    cut_dir = tmp_path / "cut"
    cut = run_sta(
        _sampler_request(
            cut_dir, false_path_edges=[{"port": "clk_in", "edge": "rise"}]
        ),
        pdk_variant="sky130A",
    )
    script = (cut_dir / ".klt" / "sta" / "sta_sampler.tcl").read_text()
    assert "set_false_path -rise_from [dict get $klt_ports_by_name clk_in]" in script
    assert "-fall_from" not in script
    assert cut["false_path_edges"] == [{"port": "clk_in", "edge": "rise"}]
    assert cut["worst_hold_slack_ns"] >= 0 and cut["hold_violation_count"] == 0
    into = _into(cut, "ff_cap")
    for side in ("setup", "hold"):
        assert into[side]["status"] == "ok"
        assert into[side]["endpoint"] == "ff_cap/D"
    assert into["hold"]["slack_ns"] > 0
    # the opposite-edge setup check is the same timed path as before the cut
    assert into["setup"]["slack_ns"] == pytest.approx(
        _into(plain, "ff_cap")["setup"]["slack_ns"], abs=1e-9
    )

    other_dir = tmp_path / "other"
    other = run_sta(
        _sampler_request(
            other_dir, false_path_edges=[{"port": "clk_in", "edge": "fall"}]
        ),
        pdk_variant="sky130A",
    )
    assert other["worst_hold_slack_ns"] == pytest.approx(
        plain["worst_hold_slack_ns"], abs=1e-9
    )
    assert (
        _into(other, "ff_cap")["setup"]["slack_ns"]
        > _into(plain, "ff_cap")["setup"]["slack_ns"]
    )


@_LIVE_ONLY
def test_live_engine_edge_qualified_multicycle_measures_the_qualified_paths(
    tmp_path,
):
    """An edge-qualified entry is applied to, and measured on, exactly the
    paths its edge selects: the falling-edge ``clk_in -> ff_cap`` setup check
    gains one period while the rising-edge hold check (not selected) keeps
    its single-cycle violation; a ``to_edge`` on a register path likewise
    buys its selected transition one period."""
    request_path = _sampler_request(
        tmp_path,
        multicycle_paths=[
            {
                "from_port": "clk_in",
                "from_edge": "fall",
                "to": "ff_cap",
                "setup": 2,
                "hold": 1,
            },
            {"from": "ff_a", "to": "ff_b", "to_edge": "rise", "setup": 2, "hold": 1},
        ],
    )
    report = run_sta(request_path, pdk_variant="sky130A")
    script = (tmp_path / ".klt" / "sta" / "sta_sampler.tcl").read_text()
    assert (
        "set_multicycle_path 2 -setup -fall_from $klt_mcp_from(0) "
        "-to $klt_mcp_to(0) ;# klt mcp 0" in script
    )
    assert (
        "set_multicycle_path 1 -hold -from $klt_mcp_from(1) -rise_to "
        "$klt_mcp_to(1) ;# klt mcp 1" in script
    )
    port_entry, reg_entry = report["multicycle_paths"]
    assert port_entry["from_port"] == "clk_in" and port_entry["from_edge"] == "fall"
    assert reg_entry["to_edge"] == "rise" and "from_edge" not in reg_entry
    for record in (port_entry, reg_entry):
        assert record["matched_endpoints"] == 1
        gain = record["setup_slack_ns"]["with"] - record["setup_slack_ns"]["without"]
        assert gain == pytest.approx(2.0, abs=1e-4)  # one extra 2 ns period
        assert record["hold_slack_ns"]["with"] == pytest.approx(
            record["hold_slack_ns"]["without"], abs=1e-6
        )
    # the rising-edge hold check is not the entry's selection: still timed,
    # still the coincident pair's violation
    assert _into(report, "ff_cap")["hold"]["slack_ns"] < 0
