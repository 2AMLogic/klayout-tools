"""``run_sta`` end to end for ``constraints.report_paths`` -> ``selected_paths``
(issue #10679): where the blocks land in the session, both response shapes, the
read-only guarantee, request errors, the text renderer, and the pinned engine.
The validator, emitter and parser tests are in
``test_post_route_sta_selected_paths.py``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools.cli import sta_cmd
from klayout_tools.post_route_sta import PostRouteStaError, run_sta
from klayout_tools.post_route_sta_port_paths import PORT_ARRIVAL_FIELDS
from klayout_tools.post_route_sta_selected_paths import (
    SELECTED_PATHS_BEGIN,
    selected_path_lines,
    selected_path_resolution_lines,
    validate_report_paths,
)
from test_post_route_sta import (
    _LIVE_ONLY,
    _setup_multi_corner_env,
    _setup_success_env,
    _setup_verilog_success_env,
    _write,
    _write_request,
)
from test_post_route_sta_selected_paths import (
    _HOLD_ROW,
    _LOOP,
    _SETUP_ROW,
    _spath_block,
    _spatherr_block,
)
from test_sta_multicycle import _ENTRY, _mcp_block
from test_sta_multicycle_run import _feedback_request, _stub_openroad_multicycle

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_STDOUT = _spath_block(f"SPATH\t0\t{_SETUP_ROW}", f"SPATH\t0\t{_HOLD_ROW}")
_RESOLUTION = "set klt_spath_errors {}"
_QUERY = f'puts "{SELECTED_PATHS_BEGIN}"'
_WORST_SLACK = "report_worst_slack_metric -setup"


def _constraints(**extra) -> dict:
    return {"clock_port": "clk", "clock_period_ns": 2.0, **extra}


def _comparable(report: dict) -> dict:
    """``report`` without what can differ between two runs of one request (the
    engine log's invocation id and paths; ``engine_version``, a separate probe
    that is ``null`` when it times out on a loaded host), without the field
    under test and without the request digest (#11143), which moves with any
    edit of the request document."""
    kept = {
        key: value
        for key, value in report.items()
        if key not in ("engine_log", "engine_version", "selected_paths")
    }
    if "corners" in kept:
        kept["corners"] = [_comparable(corner) for corner in kept["corners"]]
    if "provenance" in kept:
        kept["provenance"] = {
            key: value
            for key, value in kept["provenance"].items()
            if key != "request_sha256"
        }
    return kept


# -- script and response (stubbed engine) ------------------------------------ #


def test_selectors_resolve_first_and_paths_are_queried_after_read_spef(
    tmp_path, monkeypatch
):
    _write(tmp_path / "top.spef", "*D_NET clk 0.01\n*END\n")
    request = _setup_success_env(
        tmp_path,
        monkeypatch,
        spef="top.spef",
        constraints=_constraints(report_paths=[_LOOP], report_instances=["ff_fb"]),
    )
    scripts = _stub_openroad_multicycle(monkeypatch, {"with": _STDOUT})
    report = run_sta(request)
    (script,) = scripts
    lines = script.splitlines()
    (read_spef,) = [i for i, ln in enumerate(lines) if ln.startswith("read_spef ")]
    (clock,) = [i for i, ln in enumerate(lines) if ln.startswith("create_clock ")]
    assert clock < lines.index(_RESOLUTION) < read_spef
    assert read_spef < lines.index(_WORST_SLACK) < lines.index(_QUERY)
    (record,) = report["selected_paths"]
    assert record["setup"]["slack_ns"] == -0.53485
    assert record["hold"]["slack_ns"] == 2.29215


def test_multi_corner_reports_on_every_entry_and_is_not_hoisted(tmp_path, monkeypatch):
    request = _setup_multi_corner_env(
        tmp_path, monkeypatch, constraints=_constraints(report_paths=[_LOOP])
    )
    scripts = _stub_openroad_multicycle(monkeypatch, {"with": _STDOUT})
    report = run_sta(request)
    assert len(scripts) == len(report["corners"]) == 2  # one session per corner
    assert "selected_paths" not in report
    for corner in report["corners"]:
        (record,) = corner["selected_paths"]
        assert record["hold"]["endpoint"] == "ff_fb/D"


@pytest.mark.parametrize(
    "setup", [_setup_verilog_success_env, _setup_success_env, _setup_multi_corner_env]
)
def test_omitted_and_empty_leave_tcl_and_response_unchanged(
    tmp_path, monkeypatch, setup
):
    runs = []
    for extra in ({}, {"report_paths": None}, {"report_paths": []}):
        request = setup(tmp_path, monkeypatch, constraints=_constraints(**extra))
        scripts = _stub_openroad_multicycle(monkeypatch, {"with": ""})
        report = run_sta(request)
        assert "selected_paths" not in json.dumps(report)
        runs.append((scripts, _comparable(report)))
    assert runs[0] == runs[1] == runs[2]
    assert not any("klt_spath" in s or "SPATH" in s for s in runs[0][0])


def test_the_query_only_adds_its_own_lines_and_field(tmp_path, monkeypatch):
    """Read-only: one session, no exception, every other line of the script and
    every other response field -- ``sdc_drift`` included -- as without it."""
    _write(
        tmp_path / "constraints.sdc",
        "create_clock -period 1 [get_ports clk]\n"
        "set_multicycle_path 2 -setup -from ff_fb -to ff_fb\n",
    )
    runs = {}
    for name, extra in (("plain", {}), ("query", {"report_paths": [_LOOP]})):
        request = _setup_verilog_success_env(
            tmp_path,
            monkeypatch,
            sdc_check={"path": "constraints.sdc"},
            constraints=_constraints(**extra),
        )
        scripts = _stub_openroad_multicycle(monkeypatch, {"with": _STDOUT})
        runs[name] = (scripts, run_sta(request))
    (plain_script,), plain = runs["plain"]
    (query_script,), query = runs["query"]
    assert plain["sdc_drift"]["status"] == "drift"
    assert _comparable(query) == _comparable(plain)
    assert "set_multicycle_path" not in query_script
    entries = validate_report_paths({"report_paths": [_LOOP]})
    for block in (
        selected_path_resolution_lines(entries),
        selected_path_lines(entries),
    ):
        text = "\n".join(block) + "\n"
        assert query_script.count(text) == 1
        query_script = query_script.replace(text, "")
    assert query_script == plain_script


def test_report_paths_and_multicycle_paths_in_one_request(tmp_path, monkeypatch):
    request = _setup_verilog_success_env(
        tmp_path,
        monkeypatch,
        constraints=_constraints(
            report_paths=[{"from_port": "d_in", "to": "ff_fb"}],
            multicycle_paths=[_ENTRY],
        ),
    )
    stdout = _STDOUT + _mcp_block(
        "MCP\t0\tmax\t5.4\tff_fb/D", "MCP\t0\tmin\t2.2\tff_fb/D"
    )
    scripts = _stub_openroad_multicycle(
        monkeypatch, {"with": stdout, "without": stdout}
    )
    report = run_sta(request)
    # the with-run and one without-run for the exception; none for the query
    assert report["multicycle_engine_sessions"] == len(scripts) == 2
    assert report["multicycle_paths"][0]["from"] == "ff_fb"
    assert report["selected_paths"][0]["from_port"] == "d_in"
    # measured with the exception applied
    assert scripts[0].index("set_multicycle_path 4") < scripts[0].index(_QUERY)


def _reject(monkeypatch, stdout: str) -> None:
    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["openroad", "-version"]:
            return fake_completed(stdout="unknown \n")
        return fake_completed(returncode=3, stdout=stdout)

    patch_openroad_run(monkeypatch, fake_run)


def test_rejected_selector_is_a_request_error(tmp_path, monkeypatch):
    request = _setup_verilog_success_env(
        tmp_path, monkeypatch, constraints=_constraints(report_paths=[_LOOP, _LOOP])
    )
    _reject(
        monkeypatch,
        _spatherr_block(
            "SPATHERR\t0\tfrom unclocked_register ff_fb",
            "SPATHERR\t1\tto matched_nothing",
        ),
    )
    with pytest.raises(PostRouteStaError) as excinfo:
        run_sta(request)
    assert str(excinfo.value).startswith(
        "constraints.report_paths rejected: constraints.report_paths[0].from "
        "selects unclocked register 'ff_fb' -- a timed path needs a clocked launch "
        "and capture; constraints.report_paths[1].to matches no register or pin in "
        "the linked design"
    )


def test_malformed_entry_is_rejected_before_the_engine(tmp_path, monkeypatch):
    request = _setup_verilog_success_env(
        tmp_path,
        monkeypatch,
        constraints=_constraints(report_paths=[{**_LOOP, "setup": 1}]),
    )

    def fail_run(*args, **kwargs):
        raise AssertionError("engine must not run for an invalid request")

    patch_openroad_run(monkeypatch, fail_run)
    with pytest.raises(PostRouteStaError, match=r"report_paths\[0\] has unknown key"):
        run_sta(request)


# -- text output ------------------------------------------------------------- #


def test_text_output_prints_each_selection_and_record(tmp_path, monkeypatch, capsys):
    request = _setup_multi_corner_env(
        tmp_path,
        monkeypatch,
        constraints=_constraints(
            report_paths=[_LOOP, {"from_port": "d_in", "from_edge": "fall", "to": "q"}]
        ),
    )
    _stub_openroad_multicycle(monkeypatch, {"with": _STDOUT})
    sta_cmd._print_text(run_sta(request))
    out = capsys.readouterr().out
    expected = """\
  selected_paths[0]: from=ff_fb to=ff_fb
  selected_paths[0].setup: setup ff_fb/Q -> ff_fb/D slack_ns=-0.53485 (ok)
  selected_paths[0].hold: hold ff_fb/Q -> ff_fb/D slack_ns=2.29215 (ok)
  selected_paths[1]: from_port=d_in from_edge=fall to=q
  selected_paths[1].setup: no_paths
  selected_paths[1].hold: no_paths
"""
    assert out.count(expected) == 2


# -- live engine ------------------------------------------------------------- #

#: Delays that make the feedback loop's hold path the worst at neither end:
#: ``d_in`` is worse into ``ff_fb/D``, ``ff_adj/D`` is worse out of ``ff_fb/Q``.
_MASKING = {"input_delay_ns": 0.5, "output_delay_ns": 0.1, "report_ports": ["d_in"]}


def _records(node) -> list[dict]:
    """Every path record anywhere in a report."""
    if isinstance(node, list):
        return [r for item in node for r in _records(item)]
    if not isinstance(node, dict):
        return []
    found = [r for value in node.values() for r in _records(value)]
    return [node, *found] if "startpoint" in node else found


@_LIVE_ONLY
def test_live_engine_reports_the_doubly_masked_path(tmp_path):
    """The issue's case on the pinned engine: the loop's hold path is in no
    other field, ``selected_paths`` carries it, and it is the number the
    ``multicycle_paths`` workaround's ``without`` side gives."""

    def report(folder: str, **extra) -> dict:
        (tmp_path / folder).mkdir()
        multicycle = "multicycle_paths" in extra
        return run_sta(
            _feedback_request(
                tmp_path / folder, multicycle=multicycle, **{**_MASKING, **extra}
            ),
            pdk_variant="sky130A",
        )

    selections = [
        _LOOP,
        {"from_port": "d_in", "to": "ff_fb"},
        {"from": "ff_adj", "to": "ff_fb"},  # no such path
        {"from": "u_mux/X", "to": "ff_fb"},  # a real pin, not a startpoint
        {**_LOOP, "from_edge": "rise", "to_edge": "fall", "through": "u_mux/X"},
    ]
    plain = report("plain")
    query = report("query", report_paths=selections)
    loop, d_in, unconnected, not_a_startpoint, edge = query["selected_paths"]

    def is_loop_hold(record: dict) -> bool:
        ends = (record["startpoint"], record["endpoint"])
        return ends == ("ff_fb/Q", "ff_fb/D") and record["check_type"] == "hold"

    assert not any(is_loop_hold(record) for record in _records(plain))
    assert is_loop_hold(loop["hold"])
    assert loop["setup"]["slack_ns"] < 0 < loop["hold"]["slack_ns"]
    # Only `port_paths` carries arrival fields (issue #11786).
    assert {k: v for k, v in d_in.items() if k in ("setup", "hold")} == {
        side: {k: v for k, v in record.items() if k not in PORT_ARRIVAL_FIELDS}
        for side, record in plain["port_paths"]["d_in"].items()
        if side != "direction"
    }
    for record in (unconnected, not_a_startpoint):
        for side in ("setup", "hold"):
            assert record[side]["status"] == "no_paths"
            assert record[side]["slack_ns"] is record[side]["startpoint"] is None
    assert edge["hold"]["status"] == "ok"
    assert edge["hold"]["slack_ns"] >= loop["hold"]["slack_ns"]
    # read-only: every other field of the report is the plain request's own
    assert _comparable(query) == _comparable(plain)

    workaround = report(
        "workaround",
        multicycle_paths=[{**_LOOP, "setup": 1, "hold": 1}],
        report_paths=[_LOOP],
    )
    (measured,) = workaround["multicycle_paths"]
    (excepted,) = workaround["selected_paths"]
    for side in ("setup", "hold"):
        without = measured[f"{side}_slack_ns"]["without"]
        assert loop[side]["slack_ns"] == pytest.approx(without, abs=1e-5)
        # with the exception in the same request, the slack it leaves
        with_ = measured[f"{side}_slack_ns"]["with"]
        assert excepted[side]["slack_ns"] == pytest.approx(with_, abs=1e-5)
    assert excepted["hold"]["slack_ns"] != loop["hold"]["slack_ns"]


@_LIVE_ONLY
@pytest.mark.parametrize(
    ("selection", "message"),
    [
        ({"from": "ff_u"}, "[1].from selects unclocked register 'ff_u'"),
        ({"from": "no_such_*"}, "[1].from matches no register or pin"),
        ({"from_port": "no_such"}, "[1].from_port matches no port"),
        ({"from": "ff_fb", "through": "no/X"}, "[1].through matches no pin"),
    ],
)
def test_live_engine_rejects_unresolvable_selectors(tmp_path, selection, message):
    request = _feedback_request(
        tmp_path, multicycle=False, report_paths=[_LOOP, {**selection, "to": "ff_fb"}]
    )
    with pytest.raises(PostRouteStaError) as excinfo:
        run_sta(request, pdk_variant="sky130A")
    assert f"constraints.report_paths{message}" in str(excinfo.value)


@_LIVE_ONLY
def test_live_engine_applies_requested_false_paths(tmp_path):
    """A path the request cut is ``no_paths``; the other path into the same
    endpoint still reports."""
    request = _feedback_request(
        tmp_path,
        multicycle=False,
        input_delay_ns=0.5,
        false_path_from=["d_in"],
        report_paths=[{"from_port": "d_in", "to": "ff_fb"}, _LOOP],
    )
    cut, loop = run_sta(request, pdk_variant="sky130A")["selected_paths"]
    assert cut["setup"]["status"] == cut["hold"]["status"] == "no_paths"
    assert loop["setup"]["status"] == loop["hold"]["status"] == "ok"


@_LIVE_ONLY
def test_live_engine_def_session_measures_the_annotated_design(tmp_path):
    """DEF mode: the slack is the post-``read_spef`` one (``q1`` carries 6 pF in
    the SPEF, so the same path times differently without it), and the query
    leaves the rest of an annotated report alone."""
    fixture = Path(__file__).parent / "fixtures" / "sta_electrical_checks"

    def report(folder: str, *, spef: bool, **extra) -> dict:
        request = {
            "def": str(fixture / "top.def"),
            "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "ff_n40C_1v95"},
            "constraints": _constraints(
                input_delay_ns=0.0, output_delay_ns=0.0, report_ports=["q1"], **extra
            ),
        }
        if spef:
            request["spef"] = str(fixture / "top.spef")
        (tmp_path / folder).mkdir()
        return run_sta(
            _write_request(tmp_path / folder / "request.json", request),
            pdk_variant="sky130A",
        )

    selection = [{"from": "ff1", "to_port": "q1"}]
    plain = report("plain", spef=True)
    annotated = report("annotated", spef=True, report_paths=selection)
    unannotated = report("unannotated", spef=False, report_paths=selection)

    slacks = [
        run["selected_paths"][0]["setup"]["slack_ns"]
        for run in (annotated, unannotated)
    ]
    assert abs(slacks[0] - slacks[1]) > 0.1
    assert slacks[0] == plain["port_paths"]["q1"]["setup"]["slack_ns"]
    assert annotated["spef_annotation"]["delay_changed"] is True
    assert _comparable(annotated) == _comparable(plain)
