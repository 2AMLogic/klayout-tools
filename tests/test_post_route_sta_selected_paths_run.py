"""``run_sta`` end to end for ``constraints.report_paths`` -> ``selected_paths``
(issue #10679): where the blocks land in the session, both response shapes, the
read-only guarantee, request errors, the text renderer, and the pinned engine.
The validator, emitter and parser tests are in
``test_post_route_sta_selected_paths.py``."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools.cli import sta_cmd
from klayout_tools.post_route_sta import PostRouteStaError, run_sta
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
    assert {k: v for k, v in d_in.items() if k in ("setup", "hold")} == {
        k: v for k, v in plain["port_paths"]["d_in"].items() if k != "direction"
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


# -- issue #11198: worst-N paths through run_sta (stubbed engine) ------------ #

from klayout_tools.post_route_sta_selected_paths import (  # noqa: E402
    WORST_PATHS_BEGIN,
    worst_path_lines,
)

_BOUNDED = {**_LOOP, "max_paths": 2}
_REGS = {"from_registers": True, "to_registers": True, "max_paths": 1}
#: The one-record rows, for the entry at index 2 of the three-entry request.
_STDOUT_2 = _spath_block(f"SPATH\t2\t{_SETUP_ROW}", f"SPATH\t2\t{_HOLD_ROW}")
_FIELDS_HEADER = "Fanout         Cap        Slew       Delay        Time   Description"


def _fields_row(
    fanout: str, cap: str, slew: str, incr: str, path: str, desc: str
) -> str:
    return f"{fanout:>6}{cap:>12}{slew:>12}{incr:>12}{path:>12} {desc}"


#: One `report_checks -fields` table, laid out as the engine prints it: the
#: first row's slack is 1.857333 - 0.268646 = 1.588687 ns.
_TABLE = "\n".join(
    [
        "Path Group: clk",
        "Path Type: max",
        _FIELDS_HEADER,
        "-" * 90,
        _fields_row(
            "", "", "0.000000", "0.000000", "0.000000", "clock clk (rise edge)"
        ),
        _fields_row(
            "", "", "0.000000", "0.000000", "0.000000", "^ ff_fb/CLK (dfxtp_1)"
        ),
        _fields_row(
            "1", "0.002074", "0.089590", "0.268646", "0.268646", "v ff_fb/Q (dfxtp_1)"
        ),
        _fields_row("", "", "0.089590", "0.000000", "0.268646", "v ff_fb/D (dfxtp_1)"),
        "                                              0.268646   data arrival time",
        "                                 -0.142667    1.857333   library setup time",
        "                                              1.857333   data required time",
    ]
)


def _worst_stdout(*rows: str) -> str:
    """A session stdout carrying only the worst-N block with `rows` (each a
    ``WPATH`` row followed by its stage region)."""
    lines = [WORST_PATHS_BEGIN, "UNITS\t9.999999960041972e-13\t1e-09"]
    for row in rows:
        _, _, k, side, *_ = row.split("\t")
        lines += [
            row,
            f"WSTAGE\t0\t{k}\t{side}\tBEGIN",
            _TABLE,
            f"WSTAGE\t0\t{k}\t{side}\tEND",
        ]
    lines.append("===KLT_STA_SELECTED_WORST_PATHS_END===")
    return "\n".join(lines) + "\n"


def test_worst_paths_only_adds_its_own_lines_and_field(tmp_path, monkeypatch):
    runs = {}
    for name, entry in (("plain", _LOOP), ("bounded", _BOUNDED)):
        request = _setup_verilog_success_env(
            tmp_path,
            monkeypatch,
            constraints=_constraints(report_paths=[entry]),
        )
        scripts = _stub_openroad_multicycle(monkeypatch, {"with": _STDOUT})
        runs[name] = (scripts, run_sta(request))
    (plain_script,), plain = runs["plain"]
    (bounded_script,), bounded = runs["bounded"]
    assert _comparable(bounded) == _comparable(plain)
    # the bounded entry leaves the one-record query, and its block is the
    # only other addition
    assert "SPATH\\t0" not in bounded_script and "SPATH\\t0" in plain_script
    assert _QUERY not in bounded_script and _QUERY in plain_script
    (block,) = re.findall(
        re.escape(f'puts "{WORST_PATHS_BEGIN}"')
        + r"\n(.*?)\n"
        + 'puts "===KLT_STA_SELECTED_WORST_PATHS_END==="',
        bounded_script,
        re.S,
    )
    assert worst_path_lines(validate_report_paths({"report_paths": [_BOUNDED]}))[
        1:-1
    ] == (block.splitlines())


def test_run_sta_reports_bounded_entries_from_the_worst_block(tmp_path, monkeypatch):
    unbounded_regs = {"from_registers": True, "to_registers": True}
    request = _setup_verilog_success_env(
        tmp_path,
        monkeypatch,
        constraints=_constraints(report_paths=[_BOUNDED, unbounded_regs, _LOOP]),
    )
    # the first row's table reproduces its slack (0.268646 - 1.857333 =
    # -1.588687); the second names another endpoint; the hold row gets a
    # max table, which the sign gate refuses
    stdout = _worst_stdout(
        "WPATH\t0\t0\tmax\tsetup\t1.588687e-9\tff_fb/Q\tff_fb/D",
        "WPATH\t0\t1\tmax\tsetup\t1.9e-9\tff_fb/Q\tff_adj/D",
        "WPATH\t0\t0\tmin\thold\t1.3e-9\tff_fb/Q\tff_fb/D",
        "WPATH\t1\t0\tmax\tsetup\t1.588687e-9\tff_fb/Q\tff_fb/D",
    )
    scripts = _stub_openroad_multicycle(monkeypatch, {"with": _STDOUT_2 + stdout})
    report = run_sta(request)
    (script,) = scripts
    assert "set klt_spath_macros [list ]" in script and "proc klt_spath_regs" in script
    # the block follows the one-record query and precedes the register nets
    lines = script.splitlines()
    assert (
        lines.index('puts "===KLT_STA_SELECTED_PATHS_END==="')
        < lines.index(f'puts "{WORST_PATHS_BEGIN}"')
        < lines.index('puts "===KLT_STA_REGISTER_NETS_BEGIN==="')
    )
    bounded, regs, plain = report["selected_paths"]

    def row(**overrides) -> dict:
        record = {
            "status": "ok",
            "check_type": "setup",
            "engine_check_role": "setup",
            "startpoint": "ff_fb/Q",
            "endpoint": "ff_fb/D",
            "startpoint_register_net": None,
            "endpoint_register_net": None,
            "slack_ns": 1.58869,
            "consistent_with_aggregate": None,
            "reason": None,
        }
        record.update(overrides)
        return record

    assert bounded == {
        "index": 0,
        "from": "ff_fb",
        "through": None,
        "to": "ff_fb",
        "max_paths": 2,
        "setup": row(),
        "hold": row(check_type="hold", engine_check_role="hold", slack_ns=1.3),
        "worst_paths": {
            "status": "ok",
            "reason": None,
            "setup": [
                {
                    **row(),
                    "stages": {
                        "status": "ok",
                        "reason": None,
                        "stages": [
                            {
                                "pin": "ff_fb/Q",
                                "cell": "dfxtp_1",
                                "incr_ns": 0.268646,
                                "path_ns": 0.268646,
                                "fanout": 1,
                                "cap_pf": 0.002074,
                                "slew_ns": 0.08959,
                            },
                            {
                                "pin": "ff_fb/D",
                                "cell": "dfxtp_1",
                                "incr_ns": 0.0,
                                "path_ns": 0.268646,
                                "fanout": None,
                                "cap_pf": None,
                                "slew_ns": 0.08959,
                            },
                        ],
                    },
                },
                {
                    **row(endpoint="ff_adj/D", slack_ns=1.9),
                    "stages": {
                        "status": "unavailable",
                        "reason": "stage report has no 'ff_adj/D' endpoint row",
                        "stages": None,
                    },
                },
            ],
            "hold": [
                {
                    **row(check_type="hold", engine_check_role="hold", slack_ns=1.3),
                    "stages": {
                        "status": "unavailable",
                        "reason": "stage report arrival 0.268646 ns minus required "
                        "1.857333 ns (-1.588687 ns) disagrees with the worst path "
                        "slack 1.3 ns",
                        "stages": None,
                    },
                }
            ],
        },
    }
    # a *_registers entry without a bound: the data-path records only
    assert regs == {
        "index": 1,
        "from_registers": True,
        "through": None,
        "to_registers": True,
        "setup": row(),
        "hold": {
            "status": "no_paths",
            "check_type": None,
            "engine_check_role": None,
            "startpoint": None,
            "endpoint": None,
            "startpoint_register_net": None,
            "endpoint_register_net": None,
            "slack_ns": None,
            "consistent_with_aggregate": None,
            "reason": None,
        },
    }
    # the unbounded pattern entry is the one-record query's, as before
    assert plain == {
        "index": 2,
        "from": "ff_fb",
        "through": None,
        "to": "ff_fb",
        "setup": {**plain["setup"], "slack_ns": -0.53485},
        "hold": {**plain["hold"], "slack_ns": 2.29215},
    }


def test_worst_paths_macro_cells_reach_the_resolution_block(tmp_path, monkeypatch):
    fixtures = Path(__file__).parent / "fixtures" / "sta_reg_to_reg"
    request = _setup_verilog_success_env(
        tmp_path,
        monkeypatch,
        macros=[
            {
                "cell": "toy_reg",
                "lef": str(fixtures / "toy_reg.lef"),
                "lib": {"tt_025C_1v80": str(fixtures / "toy_reg.lib")},
            }
        ],
        constraints=_constraints(report_paths=[_REGS]),
    )
    scripts = _stub_openroad_multicycle(monkeypatch, {"with": _worst_stdout()})
    run_sta(request)
    (script,) = scripts
    assert "set klt_spath_macros [list toy_reg]" in script


def test_worst_paths_unavailable_when_the_block_is_absent(tmp_path, monkeypatch):
    request = _setup_verilog_success_env(
        tmp_path, monkeypatch, constraints=_constraints(report_paths=[_BOUNDED])
    )
    _stub_openroad_multicycle(monkeypatch, {"with": _STDOUT})
    (record,) = run_sta(request)["selected_paths"]
    assert record["setup"]["status"] == record["hold"]["status"] == "unavailable"
    assert record["worst_paths"]["status"] == "unavailable"
    assert (
        "worst-path records absent from engine output"
        in record["worst_paths"]["reason"]
    )


def test_worst_paths_multi_corner(tmp_path, monkeypatch):
    request = _setup_multi_corner_env(
        tmp_path, monkeypatch, constraints=_constraints(report_paths=[_BOUNDED])
    )
    scripts = _stub_openroad_multicycle(
        monkeypatch,
        {"with": _worst_stdout("WPATH\t0\t0\tmax\tsetup\t1e-9\tff_fb/Q\tff_fb/D")},
    )
    report = run_sta(request)
    assert len(scripts) == 2
    for corner in report["corners"]:
        (record,) = corner["selected_paths"]
        assert record["max_paths"] == 2
        assert [row["endpoint"] for row in record["worst_paths"]["setup"]] == [
            "ff_fb/D"
        ]
        assert record["worst_paths"]["hold"] == []


def test_text_output_prints_the_bound_and_the_worst_rows(tmp_path, monkeypatch, capsys):
    request = _setup_multi_corner_env(
        tmp_path,
        monkeypatch,
        constraints=_constraints(report_paths=[_BOUNDED, _REGS]),
    )
    _stub_openroad_multicycle(
        monkeypatch,
        {"with": _worst_stdout("WPATH\t0\t0\tmax\tsetup\t1e-9\tff_fb/Q\tff_fb/D")},
    )
    sta_cmd._print_text(run_sta(request))
    out = capsys.readouterr().out
    expected = """\
  selected_paths[0]: from=ff_fb to=ff_fb max_paths=2
  selected_paths[0].setup: setup ff_fb/Q -> ff_fb/D slack_ns=1.0 (ok)
  selected_paths[0].hold: no_paths
  selected_paths[0].worst_paths.setup[0]: setup ff_fb/Q -> ff_fb/D slack_ns=1.0
  selected_paths[1]: from_registers=True to_registers=True max_paths=1
  selected_paths[1].setup: no_paths
  selected_paths[1].hold: no_paths
"""
    assert out.count(expected) == 2


# -- live engine: issue #11198 ------------------------------------------------- #

#: A register with an asynchronous reset driven by a register (`ff_r`), a
#: six-fanout net (`ff0/Q`), and four register data endpoints.
_WN_NETLIST = """module top (input clk, input rst_n, input d_in, output q3, output q_r);
  wire n0, nb;
  sky130_fd_sc_hd__dfrtp_1 ff0 (.CLK(clk), .D(d_in), .RESET_B(rst_n), .Q(n0));
  sky130_fd_sc_hd__inv_1 u_inv (.A(n0), .Y(nb));
  sky130_fd_sc_hd__dfrtp_1 ff1 (.CLK(clk), .D(n0), .RESET_B(rst_n), .Q());
  sky130_fd_sc_hd__dfrtp_1 ff2 (.CLK(clk), .D(n0), .RESET_B(rst_n), .Q());
  sky130_fd_sc_hd__dfrtp_1 ff3 (.CLK(clk), .D(nb), .RESET_B(rst_n), .Q(q3));
  sky130_fd_sc_hd__dfrtp_1 ff_r (.CLK(clk), .D(n0), .RESET_B(n0), .Q(q_r));
{extra}endmodule
"""

_MACROS = [
    {
        "cell": "toy_reg",
        "lef": str(
            Path(__file__).parent / "fixtures" / "sta_reg_to_reg" / "toy_reg.lef"
        ),
        "lib": {
            "tt_025C_1v80": str(
                Path(__file__).parent / "fixtures" / "sta_reg_to_reg" / "toy_reg.lib"
            )
        },
    }
]


def _wn_request(folder: Path, report_paths, *, extra: str = "", macros=(), **more):
    """A netlist-mode request over :data:`_WN_NETLIST`; every input port but
    the reset is timed, so `d_in` launches paths."""
    folder.mkdir(parents=True)
    _write(folder / "top.v", _WN_NETLIST.format(extra=extra))
    constraints = {
        "clock_port": "clk",
        "clock_period_ns": 4.0,
        "input_delay_ns": 0.5,
        "output_delay_ns": 0.0,
        "report_ports": ["q3"],
        **more,
    }
    if report_paths is not None:
        constraints["report_paths"] = report_paths
    return _write_request(
        folder / "request.json",
        {
            "verilog": "top.v",
            "hdl_toplevel": "top",
            "macros": list(macros),
            "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
            "constraints": constraints,
        },
    )


def _wn_report(tmp_path, name: str, **kwargs) -> dict:
    return run_sta(_wn_request(tmp_path / name, **kwargs), pdk_variant="sky130A")


def _identities(block: dict, side: str) -> list[tuple]:
    return [
        (row["check_type"], row["startpoint"], row["endpoint"]) for row in block[side]
    ]


def _assert_ranked(block: dict, side: str, bound: int) -> None:
    rows = block[side]
    assert 0 < len(rows) <= bound
    slacks = [row["slack_ns"] for row in rows]
    assert slacks == sorted(slacks)  # worst first
    assert len({row["endpoint"] for row in rows}) == len(rows)  # one per endpoint
    assert all(
        row["check_type"] not in ("recovery", "removal") for row in rows
    )  # data pins only


@_LIVE_ONLY
def test_live_engine_worst_n_paths_are_ranked_data_paths_with_stage_fields(tmp_path):
    """The issue's case on the pinned engine: N worst paths per side, worst
    first, one per endpoint, each with its own stage table carrying fanout,
    cap and slew; register ends are data pins, so the async reset a register
    launches is not among them while the unbounded entry still reports it;
    the rest of the report is the plain request's own."""
    selections = [
        {"from_registers": True, "to_registers": True, "max_paths": 2},
        {"from": "ff0", "to": "ff_r", "max_paths": 3},
        {"from_port": "d_in", "to_registers": True, "max_paths": 4},
        {"from": "ff0", "to": "ff_r"},
    ]
    plain = _wn_report(tmp_path, "plain", report_paths=None, report_path_stages=True)
    query = _wn_report(
        tmp_path, "query", report_paths=selections, report_path_stages=True
    )
    assert _comparable(query) == _comparable(plain)
    regs, ff_r, d_in, unbounded = query["selected_paths"]

    for record, bound in ((regs, 2), (ff_r, 3), (d_in, 4)):
        block = record["worst_paths"]
        assert block["status"] == "ok" and block["reason"] is None
        for side in ("setup", "hold"):
            _assert_ranked(block, side, bound)
            assert (
                record[side]["endpoint"],
                record[side]["slack_ns"],
            ) == (block[side][0]["endpoint"], block[side][0]["slack_ns"])
            for row in block[side]:
                assert row["stages"]["status"] == "ok", row["stages"]["reason"]
                (launch, *_, capture) = row["stages"]["stages"]
                assert launch["pin"] == row["startpoint"]
                assert capture["pin"] == row["endpoint"]
                assert capture["fanout"] is None and capture["cap_pf"] is None
                assert launch["slew_ns"] is not None and capture["slew_ns"] is not None

    # every non-hard-macro register: ff0/Q launches into four data endpoints
    # (ff_r/RESET_B is not one), one of them through the inverter
    setup = {(r["startpoint"], r["endpoint"]) for r in regs["worst_paths"]["setup"]}
    assert setup <= {
        ("ff0/Q", "ff1/D"),
        ("ff0/Q", "ff2/D"),
        ("ff0/Q", "ff3/D"),
        ("ff0/Q", "ff_r/D"),
    }
    assert regs["worst_paths"]["setup"][0]["startpoint"] == "ff0/Q"
    driver = regs["worst_paths"]["setup"][0]["stages"]["stages"][0]
    # ff0/Q drives ff1/D, ff2/D, ff_r/D, ff_r/RESET_B and the inverter: an
    # unbuffered net shows its fanout and its load
    assert driver["fanout"] == 5 and driver["cap_pf"] > 0
    assert all(r["check_type"] == "setup" for r in regs["worst_paths"]["setup"])
    assert all(r["check_type"] == "hold" for r in regs["worst_paths"]["hold"])
    assert regs["hold"]["endpoint"] in {"ff1/D", "ff2/D", "ff_r/D"}

    # a bounded pattern over a register: data pins, so no removal row; the
    # same entry unbounded still reports the reset's removal check
    assert _identities(ff_r["worst_paths"], "setup") == [("setup", "ff0/Q", "ff_r/D")]
    assert _identities(ff_r["worst_paths"], "hold") == [("hold", "ff0/Q", "ff_r/D")]
    assert (
        ff_r["setup"]["check_type"] == "hold"
        if False
        else ff_r["hold"]["check_type"] == "hold"
    )
    assert _identity(unbounded["hold"]) == ("removal", "ff0/Q", "ff_r/RESET_B")
    assert unbounded["setup"]["check_type"] == "setup"

    # a port launches into the registers' data pins
    assert _identities(d_in["worst_paths"], "setup") == [("setup", "d_in", "ff0/D")]

    # report_path_stages: the three fields on the global worst paths too
    launch = query["worst_setup_path"]["stages"]["stages"][0]
    assert {"fanout", "cap_pf", "slew_ns"} <= launch.keys()
    assert (
        "stages"
        not in _wn_report(tmp_path, "bare", report_paths=None)["worst_setup_path"]
    )


def _identity(record: dict) -> tuple:
    return record["check_type"], record["startpoint"], record["endpoint"]


@_LIVE_ONLY
def test_live_engine_register_ends_leave_hard_macros_out(tmp_path):
    """`*_registers` is the engine's register list without the hard macros:
    `u_mac`, a `request.macros` cell with a clocked output arc, is not an
    endpoint of `to_registers` while the same request names it explicitly."""
    extra = "  toy_reg u_mac (.CLK(clk), .D(n0), .Q(mac_q));\n"
    report = _wn_report(
        tmp_path,
        "macro",
        extra=extra,
        macros=_MACROS,
        report_paths=[
            {"from": "ff0", "to_registers": True, "max_paths": 10},
            {"from": "ff0", "to": "u_mac", "max_paths": 1},
        ],
    )
    registers, explicit = report["selected_paths"]
    endpoints = {row["endpoint"] for row in registers["worst_paths"]["setup"]}
    assert {"ff1/D", "ff2/D", "ff_r/D"} <= endpoints and "u_mac/D" not in endpoints
    assert _identities(explicit["worst_paths"], "setup") == [
        ("setup", "ff0/Q", "u_mac/D")
    ]
    assert explicit["setup"]["endpoint"] == "u_mac/D"
