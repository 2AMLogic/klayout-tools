"""Real OpenROAD sessions on a block that forwards its clock (issue
#10193), replayed from
`tests/fixtures/sta_generated_clocks/forwarded_openroad_26Q3-1510.json`:
the generated clock on `clk_out`, the data paths that end at `q` and
capture on it, the completeness record, and the propagated comparison
with the source-clock reference.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import pytest

from klayout_tools.post_route_sta import PostRouteStaError, run_sta
from test_post_route_sta import _setup_success_env, _setup_verilog_success_env
from test_sta_forwarded_clock import (
    _CAPTURE,
    _FIXTURE,
    _SESSIONS,
    _constraints,
    _replay,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_VERILOG = ("undeclared", "forwarded", "source-reference", "named", "missing-target")
_DEFS = ("def-ideal", "propagated-forwarded", "propagated-source")


def _path_rows(probe: list[str], side: str) -> list[str]:
    """The ``q`` output's ``report_checks`` rows of one side (``min`` or
    ``max``): from that ``Path Type`` row up to the next path's first row."""
    start = next(i for i, line in enumerate(probe) if line == f"Path Type: {side}")
    end = next(
        (
            i
            for i in range(start + 1, len(probe))
            if probe[i].startswith(("Startpoint:", "Path Type:"))
        ),
        len(probe),
    )
    return probe[start:end]


def _run(tmp_path, monkeypatch, name):
    tmp_path.mkdir(parents=True, exist_ok=True)
    design = _SESSIONS[name]["design"]
    shutil.copy(_FIXTURE / design, tmp_path / design)
    if name in _VERILOG:
        request_path = _setup_verilog_success_env(
            tmp_path,
            monkeypatch,
            constraints=_constraints(name),
            verilog="forwarded.v",
            hdl_toplevel="forwarded",
        )
    else:
        assert name in _DEFS
        request_path = _setup_success_env(
            tmp_path, monkeypatch, constraints=_constraints(name)
        )
        request = json.loads(Path(request_path).read_text())
        request["def"] = "forwarded.def"
        Path(request_path).write_text(json.dumps(request))
    _replay(monkeypatch, name)
    return run_sta(request_path)


def test_capture_is_the_shipped_engine_and_design():
    assert _CAPTURE["engine_version"] == "26Q3-1510-g6cb3f2b704"
    assert _SESSIONS.keys() == set(_VERILOG + _DEFS)
    for session in _SESSIONS.values():
        design = (_FIXTURE / session["design"]).read_bytes()
        assert hashlib.sha256(design).hexdigest() == session["design_sha256"]
        assert "<sky130A>" in session["stdout"] and "/home/" not in session["stdout"]


def test_without_the_declaration_the_clock_port_is_an_unconstrained_endpoint(
    tmp_path, monkeypatch
):
    """The issue's own symptom: `clk_out` is a wire to `clk`, yet it is
    counted with the ordinary output left without a delay."""
    report = _run(tmp_path, monkeypatch, "undeclared")
    assert report["constraint_completeness"]["unconstrained_endpoints"] == {
        "status": "ok",
        "count": 2,
        "sample": ["clk_out", "u"],
        "truncated": False,
        "reason": None,
    }
    assert "generated_clocks" not in report


def test_forwarded_clock_period_name_and_completeness(tmp_path, monkeypatch):
    report = _run(tmp_path, monkeypatch, "forwarded")
    assert report["clock_mode"] == "ideal"
    assert report["generated_clocks"] == [
        {
            "index": 0,
            "name": "klt_gen_clk_0",
            "source": "clk",
            "port": "clk_out",
            "divide_by": 1,
            "period_ns": 10.0,
            "clocked_registers": 0,
            "warnings": [],
        }
    ]
    completeness = report["constraint_completeness"]
    assert completeness["unconstrained_endpoints"] == {
        "status": "ok",
        "count": 1,
        "sample": ["u"],
        "truncated": False,
        "reason": None,
        "clock_ports": ["clk_out"],
    }
    # The ordinary output is the control: it keeps the design incomplete.
    assert completeness["status"] == "incomplete"


def test_data_paths_end_at_the_output_and_capture_on_the_forwarded_clock(
    tmp_path, monkeypatch
):
    report = _run(tmp_path, monkeypatch, "forwarded")
    setup = report["worst_setup_path"]
    assert (setup["status"], setup["check_type"], setup["endpoint"]) == (
        "ok",
        "output_setup",
        "q",
    )
    assert setup["startpoint"] == "ff/Q" and setup["consistent_with_aggregate"] is True
    assert setup["slack_ns"] == pytest.approx(7.73848)
    assert report["worst_hold_path"]["check_type"] == "output_hold"
    assert report["worst_hold_path"]["endpoint"] == "q"
    assert report["worst_hold_path"]["slack_ns"] == pytest.approx(0.2 + 0.25846)
    probe = _SESSIONS["forwarded"]["probe"]
    assert probe.count("Endpoint: q (output port clocked by klt_gen_clk_0)") == 2
    assert probe.count("Startpoint: fb (input port clocked by klt_gen_clk_0)") == 2
    assert "Startpoint: d (input port clocked by clk)" in probe
    setup = _path_rows(probe, "max")
    # the engine prints min and max columns: the capture edge is one period out
    assert "0.00000 10.00000 10.00000 clock klt_gen_clk_0 (rise edge)" in setup
    assert "0.00000 10.00000 clock network delay (ideal)" in setup
    assert "CLOCK klt_gen_clk_0 period=10.000000 generated=1 pins=clk_out" in probe


def test_ideal_source_and_forwarded_references_agree(tmp_path, monkeypatch):
    """Under ideal clocks the forwarded capture clock sits at the source
    edge, so the source-clock reference gives the same numbers -- the
    difference only appears with propagation."""
    forwarded = _run(tmp_path, monkeypatch, "forwarded")
    source = _run(tmp_path / "source", monkeypatch, "source-reference")
    assert source["worst_setup_path"] == forwarded["worst_setup_path"]
    assert source["worst_hold_path"] == forwarded["worst_hold_path"]
    probe = _SESSIONS["source-reference"]["probe"]
    assert probe.count("Endpoint: q (output port clocked by clk)") == 2
    assert "Startpoint: fb (input port clocked by clk)" in probe


def test_named_clock_is_what_the_delay_entries_reference(tmp_path, monkeypatch):
    report = _run(tmp_path, monkeypatch, "named")
    assert report["generated_clocks"][0]["name"] == "fwd"
    assert (
        report["worst_setup_path"]
        == _run(tmp_path / "f", monkeypatch, "forwarded")["worst_setup_path"]
    )
    probe = _SESSIONS["named"]["probe"]
    assert probe.count("Endpoint: q (output port clocked by fwd)") == 2
    assert "Startpoint: fb (input port clocked by fwd)" in probe
    assert "CLOCK fwd period=10.000000 generated=1 pins=clk_out" in probe


def test_missing_target_is_a_request_error_naming_the_declaration(
    tmp_path, monkeypatch
):
    with pytest.raises(
        PostRouteStaError,
        match=r"^constraints.generated_clocks\[0\].port: nope matches 0 linked ports",
    ):
        _run(tmp_path, monkeypatch, "missing-target")


def test_propagated_capture_clock_carries_the_forward_insertion_delay(
    tmp_path, monkeypatch
):
    """`fwd_buf` puts 0.49050 ns between `clk` and `clk_out` (ff_buf's
    0.07274 ns launches the register). Against the forwarded clock that
    insertion is in the check: the capture edge moves by exactly it, setup
    slack up and hold slack down. Against the source clock it is outside the
    check -- pessimistic for setup, optimistic for hold, the issue's own
    complaint."""
    forwarded = _run(tmp_path, monkeypatch, "propagated-forwarded")
    source = _run(tmp_path / "source", monkeypatch, "propagated-source")
    assert forwarded["clock_mode"] == source["clock_mode"] == "propagated"
    insertion = 0.49050
    assert forwarded["worst_setup_path"]["endpoint"] == "q"
    assert forwarded["worst_hold_path"]["endpoint"] == "q"
    assert source["worst_setup_path"]["endpoint"] == "q"
    assert forwarded["worst_setup_path"]["slack_ns"] == pytest.approx(
        source["worst_setup_path"]["slack_ns"] + insertion, abs=1e-5
    )
    assert forwarded["worst_hold_path"]["slack_ns"] == pytest.approx(0.35180 - 0.29050)
    probe = _SESSIONS["propagated-forwarded"]["probe"]
    setup = _path_rows(probe, "max")
    assert "10.00000 10.00000 clock klt_gen_clk_0 (rise edge)" in setup
    assert "0.49050 10.49050 clock network delay (propagated)" in setup
    assert "8.49050 data required time" in setup
    assert "8.13565 slack (MET)" in setup
    source_probe = _SESSIONS["propagated-source"]["probe"]
    source_setup = _path_rows(source_probe, "max")
    assert "10.00000 10.00000 clock clk (rise edge)" in source_setup
    assert "0.00000 10.00000 clock network delay (propagated)" in source_setup
    assert "8.00000 data required time" in source_setup
    assert "7.64516 slack (MET)" in source_setup
    hold = _path_rows(probe, "min")
    assert "0.00000 0.00000 clock klt_gen_clk_0 (rise edge)" in hold
    assert "0.49050 0.49050 clock network delay (propagated)" in hold
    assert "0.29050 data required time" in hold
    assert "0.06130 slack (MET)" in hold
    source_hold = _path_rows(source_probe, "min")
    assert "0.00000 0.00000 clock clk (rise edge)" in source_hold
    assert "-0.20000 data required time" in source_hold
    assert "0.55180 slack (MET)" in source_hold


def test_def_mode_ideal_session_matches_the_verilog_one(tmp_path, monkeypatch):
    report = _run(tmp_path, monkeypatch, "def-ideal")
    assert report["worst_setup_path"]["slack_ns"] == pytest.approx(7.73848)
    assert report["constraint_completeness"]["unconstrained_endpoints"][
        "clock_ports"
    ] == ["clk_out"]
