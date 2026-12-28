"""`klt sta` `reg_to_reg` (issue #10955): the `constraints.report_reg_to_reg`
request field, the Tcl it adds to a session, the response block it produces
and its text rendering. The feature lives in
`klayout_tools/post_route_sta_reg_to_reg.py`. The real-engine checks are in
`test_post_route_sta_reg_to_reg_run.py`.

The stubbed-engine rows below are OpenROAD 26Q3-1510 output for a
`report_reg_to_reg` request on
`tests/fixtures/sta_reg_to_reg/reg_to_reg.v` at `tt_025C_1v80`, replayed
behind the boundary capture `test_post_route_sta.py` uses.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import patch_openroad_run
from klayout_tools import post_route_sta, post_route_sta_reg_to_reg
from klayout_tools._digest import canonical_json_sha256
from klayout_tools.cli import main, sta_cmd
from klayout_tools.post_route_sta import PostRouteStaError, run_sta
from klayout_tools.post_route_sta_derived_input_delay import DERIVED_BEGIN, DERIVED_END
from klayout_tools.post_route_sta_path_groups import _worst_paths_by_group
from klayout_tools.post_route_sta_reg_to_reg import (
    _REG_TO_REG_BEGIN,
    _REG_TO_REG_END,
)
from klayout_tools.post_route_sta_register_nets import (
    REGISTER_NET_FIELDS,
    note_path_pins,
)
from test_post_route_sta import (
    _WORST_PATH_CAPTURES,
    _boundary_constraints,
    _setup_multi_corner_env,
    _setup_verilog_success_env,
    _stub_openroad_capture,
)
from test_post_route_sta_register_nets_run import _net_block

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_BEGIN, _END = f'puts "{_REG_TO_REG_BEGIN}"', f'puts "{_REG_TO_REG_END}"'

#: Engine order: one path group per row, neither side sorted.
_ROWS = (
    "PATH\tmax\trecovery\t1.9264094763826733e-9\tff5/Q\tff_rst/RESET_B",
    "PATH\tmax\tsetup\t1.5226534477719156e-9\tff2/Q\tu_mac/D",
    "PATH\tmin\tremoval\t-2.0141943668505746e-11\tff5/Q\tff_rst/RESET_B",
    "PATH\tmin\thold\t2.2019944201367991e-10\tff2/Q\tu_mac/D",
)


def _block(*lines: str) -> str:
    return "\n".join([_REG_TO_REG_BEGIN, *lines, _REG_TO_REG_END, ""])


def _row(check_type: str, startpoint: str, endpoint: str, slack_ns: float) -> dict:
    return {
        "check_type": check_type,
        "engine_check_role": check_type,
        "startpoint": startpoint,
        "endpoint": endpoint,
        **REGISTER_NET_FIELDS,
        "slack_ns": slack_ns,
    }


def _identity(row: dict) -> tuple:
    return row["check_type"], row["startpoint"], row["endpoint"]


#: The response `_ROWS` parses into: each side sorted worst first.
_EXPECTED = {
    "status": "ok",
    "reason": None,
    "setup": [
        _row("setup", "ff2/Q", "u_mac/D", 1.52265),
        _row("recovery", "ff5/Q", "ff_rst/RESET_B", 1.92641),
    ],
    "hold": [
        _row("removal", "ff5/Q", "ff_rst/RESET_B", -0.02014),
        _row("hold", "ff2/Q", "u_mac/D", 0.2202),
    ],
}


# -- request field ----------------------------------------------------------- #


@pytest.mark.parametrize(
    ("constraints", "expected"),
    [
        ({}, False),
        ({"report_reg_to_reg": False}, False),
        ({"report_reg_to_reg": True}, True),
    ],
)
def test_report_reg_to_reg_defaults_to_false(constraints, expected):
    valid = post_route_sta._validate_report_reg_to_reg(constraints)

    assert valid is expected


@pytest.mark.parametrize("value", [None, "true", "false", 1, 0, 0.0, [], {}, [True]])
def test_report_reg_to_reg_rejects_every_non_boolean(value):
    with pytest.raises(PostRouteStaError, match="report_reg_to_reg must be a boolean"):
        post_route_sta._validate_report_reg_to_reg({"report_reg_to_reg": value})


@pytest.mark.parametrize("value", ["yes", None])
def test_run_sta_report_reg_to_reg_non_boolean_is_a_request_error(
    tmp_path, monkeypatch, value
):
    request_path = _setup_verilog_success_env(
        tmp_path,
        monkeypatch,
        constraints={
            "clock_port": "clk",
            "clock_period_ns": 1.1,
            "report_reg_to_reg": value,
        },
    )

    with pytest.raises(PostRouteStaError, match="report_reg_to_reg must be a boolean"):
        run_sta(request_path)


# -- Tcl --------------------------------------------------------------------- #


def test_reg_to_reg_lines_emit_nothing_unless_requested():
    assert post_route_sta._reg_to_reg_lines(False) == []


def test_reg_to_reg_lines_query_the_worst_path_of_every_register_group():
    lines = post_route_sta._reg_to_reg_lines(True)
    script = "\n".join(lines)

    assert lines[0] == _BEGIN and lines[-1] == _END
    assert lines[1] == "if {[catch {"
    assert lines[-4:] == [
        "} klt_reg_to_reg_error]} {",
        '    puts "ERROR\\t[string map [list \\n { } \\t { }] $klt_reg_to_reg_error]"',
        "}",
        _END,
    ]
    assert "    set klt_rr_registers [all_registers]" in lines
    # An empty register list makes the engine refuse the query, so a design
    # without a register asks nothing and reports two empty lists.
    assert "    if {[llength $klt_rr_registers] > 0} {" in lines
    assert "        foreach klt_rr_side {max min} {" in lines
    assert (
        "            foreach klt_pe [find_timing_paths -from $klt_rr_registers "
        "-to $klt_rr_registers -path_delay $klt_rr_side -group_path_count 1 "
        "-endpoint_path_count 1] {"
    ) in lines
    # One row per path end, in the worst-path row's own columns, and the
    # path's pins noted so the two register-net fields resolve.
    assert script.count('puts "PATH\\t$klt_rr_side\\t[$klt_pe check_role]\\t') == 1
    assert script.count(note_path_pins("klt_pe")) == 1
    assert "get_ports" not in script and "all_inputs" not in script


_SESSION = {
    "tech_lef": "/pdk/tech.lef",
    "cell_lef": "/pdk/cells.lef",
    "liberty_path": "/pdk/lib.lib",
    "clock_port": "clk",
    "clock_period_ns": 2.5,
}


def test_reg_to_reg_query_runs_after_the_spef_and_the_exceptions():
    lines = post_route_sta._sta_script_lines(
        def_path="/design/top.def",
        spef_path="/design/top.spef",
        multicycle_lines=["set_multicycle_path -setup 2 -from a -to b"],
        report_reg_to_reg=True,
        **_SESSION,
    )

    def at(needle: str) -> int:
        return next(i for i, line in enumerate(lines) if needle in line)

    assert (
        at("set_multicycle_path")
        < at("read_spef /design/top.spef")
        < at(_REG_TO_REG_BEGIN)
        < at(post_route_sta._COMPLETENESS_BEGIN)
    )
    # After the definition of the proc that notes the pins, before the query
    # that resolves them into register nets.
    assert (
        at("proc klt_note_path_pins")
        < at(_REG_TO_REG_BEGIN)
        < at("proc klt_register_net")
    )
    netlist = post_route_sta._sta_netlist_script_lines(
        verilog_path="/design/top.v",
        hdl_toplevel="top",
        report_reg_to_reg=True,
        **_SESSION,
    )
    assert _BEGIN in netlist and _END in netlist


def test_session_without_report_reg_to_reg_has_no_reg_to_reg_tcl():
    lines = post_route_sta._sta_script_lines(def_path="/design/top.def", **_SESSION)

    assert not any("KLT_STA_REG_TO_REG" in line or "klt_rr" in line for line in lines)


# -- parser ------------------------------------------------------------------ #


def test_reg_to_reg_block_sorts_each_side_worst_first():
    block = post_route_sta_reg_to_reg._reg_to_reg_block(_block(*_ROWS))

    assert block == _EXPECTED
    # The row is the `worst_paths_by_group` row: the same keys in the same
    # order, under the same check-type spelling.
    captured = _WORST_PATH_CAPTURES["scenarios"]["boundary_tt_025C_1v80"]["stdout"]
    by_group = _worst_paths_by_group(captured)
    assert [list(row) for row in block["setup"]] == [list(by_group["setup"][0])] * 2
    assert by_group["hold"][0]["check_type"] == "removal"


def test_reg_to_reg_block_ignores_engine_chatter_between_rows():
    block = post_route_sta_reg_to_reg._reg_to_reg_block(
        _block("[WARNING STA-0471] no valid objects specified for -from.", _ROWS[1])
    )

    assert block["status"] == "ok"
    assert _identity(block["setup"][0]) == ("setup", "ff2/Q", "u_mac/D")
    assert block["hold"] == []


@pytest.mark.parametrize("stdout", [_block(), _block("NREGS\t0")])
def test_reg_to_reg_block_without_a_path_is_ok_and_empty(stdout):
    assert post_route_sta_reg_to_reg._reg_to_reg_block(stdout) == _EXPECTED | {
        "setup": [],
        "hold": [],
    }


@pytest.mark.parametrize(
    ("stdout", "reason"),
    [
        ("no markers here", "register-to-register records absent from engine output"),
        (_block("ERROR\tSTA-0511"), "engine path introspection failed: STA-0511"),
        (
            _block(_ROWS[1], "PATH\tmax\tsetup\tsoon\tff2/Q\tu_mac/D"),
            "malformed register-to-register slack: ",
        ),
        (
            _block(_ROWS[1], "PATH\tsideways\tsetup\t1e-9\tff2/Q\tu_mac/D"),
            "malformed register-to-register record: ",
        ),
        (
            _block(_ROWS[1], "PATH\tmax\tsetup\t1e-9\tff2/Q"),
            "malformed register-to-register record: ",
        ),
    ],
)
def test_reg_to_reg_block_is_unavailable_and_never_partial(stdout, reason):
    block = post_route_sta_reg_to_reg._reg_to_reg_block(stdout)

    assert block["status"] == "unavailable"
    assert block["reason"] is not None and block["reason"].startswith(reason)
    assert block["setup"] == [] and block["hold"] == []


# -- response ---------------------------------------------------------------- #


def _append_stdout(monkeypatch, blocks: dict) -> None:
    """Make each stubbed engine run also print its own corner's text."""
    inner = post_route_sta.subprocess.run

    def run(cmd, **kwargs):
        completed = inner(cmd, **kwargs)
        if completed.stdout and post_route_sta._WORST_PATHS_BEGIN in completed.stdout:
            script = Path(cmd[5]).read_text(encoding="utf-8")
            corner = next(c for c in blocks if c is None or f"__{c}.lib" in script)
            completed.stdout += blocks[corner]
        return completed

    patch_openroad_run(monkeypatch, run)


def _setup(tmp_path, monkeypatch, stdout: str, **constraints) -> tuple[str, list]:
    """A single-corner boundary request whose engine run also prints
    ``stdout``; returns the request path and the generated scripts."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    request_path = _setup_verilog_success_env(
        tmp_path, monkeypatch, constraints=_boundary_constraints(**constraints)
    )
    scripts = _stub_openroad_capture(monkeypatch, {None: "boundary_tt_025C_1v80"})
    _append_stdout(monkeypatch, {None: stdout})
    return request_path, scripts


def _comparable_report(request_path: str, report: dict) -> dict:
    """Check the digest of each request (#11143) before comparing the results.

    The digest includes the flag even when it is false. The engine log also
    varies by invocation.
    """
    request = json.loads(Path(request_path).read_text(encoding="utf-8"))
    provenance = report["provenance"].copy()
    assert provenance.pop("request_sha256") == canonical_json_sha256(request)
    comparable = {**report, "provenance": provenance}
    del comparable["engine_log"]
    return comparable


def test_run_sta_report_reg_to_reg_adds_the_block_and_leaves_the_rest(
    tmp_path, monkeypatch
):
    request_path, scripts = _setup(
        tmp_path, monkeypatch, _block(*_ROWS), report_reg_to_reg=True
    )

    report = run_sta(request_path)

    assert _BEGIN in scripts[0]
    assert report.pop("reg_to_reg") == _EXPECTED
    (tmp_path / "plain").mkdir()
    plain_request = _setup_verilog_success_env(
        tmp_path / "plain", monkeypatch, constraints=_boundary_constraints()
    )
    plain = run_sta(plain_request)

    assert "reg_to_reg" not in plain
    assert _comparable_report(request_path, report) == _comparable_report(
        plain_request, plain
    )


def test_run_sta_without_report_reg_to_reg_emits_nothing(tmp_path, monkeypatch):
    """Omitted and `false` give the same timing results: no query, no block, no key,
    even when the engine prints one."""
    seen = {}
    for name, extra in (("omitted", {}), ("false", {"report_reg_to_reg": False})):
        request_path, scripts = _setup(
            tmp_path / name, monkeypatch, _block(*_ROWS), **extra
        )

        report = run_sta(request_path)

        script = scripts[0].replace(str(tmp_path / name), "<dir>")
        assert "KLT_STA_REG_TO_REG" not in script and "klt_rr" not in script
        assert "reg_to_reg" not in report
        comparable = _comparable_report(request_path, report)
        seen[name] = (script, json.dumps(comparable, sort_keys=True))
    assert seen["omitted"] == seen["false"]


def test_run_sta_reports_reg_to_reg_and_derived_delays_per_corner(
    tmp_path, monkeypatch
):
    request_path = _setup_multi_corner_env(
        tmp_path,
        monkeypatch,
        constraints=_boundary_constraints(
            report_reg_to_reg=True,
            input_delays={"d_in": {"after_port": "q", "delay_ns": 0.25}},
        ),
    )
    scripts = _stub_openroad_capture(
        monkeypatch,
        {
            "tt_025C_1v80": "boundary_tt_025C_1v80",
            "ss_100C_1v60": "boundary_ss_100C_1v60",
        },
    )
    _append_stdout(
        monkeypatch,
        {
            "tt_025C_1v80": (
                f"{DERIVED_BEGIN}\nDERIVED\td_in\tq\t0.25\tclk\t0.4\t0.6\n"
                f"{DERIVED_END}\n" + _block(*_ROWS)
            ),
            "ss_100C_1v60": (
                f"{DERIVED_BEGIN}\nDERIVED\td_in\tq\t0.25\tclk\t0.5\t0.8\n"
                f"{DERIVED_END}\n" + _block("PATH\tmax\tsetup\t-5e-10\tff2/Q\tu_mac/D")
            ),
        },
    )

    report = run_sta(request_path)

    assert "reg_to_reg" not in report and "derived_input_delays" not in report
    assert len(scripts) == 2
    for script in scripts:
        assert script.rindex(f'puts "{DERIVED_END}"') < script.index(_BEGIN)
    assert [
        [(delay["min_ns"], delay["max_ns"]) for delay in entry["derived_input_delays"]]
        for entry in report["corners"]
    ] == [[(0.4, 0.6)], [(0.5, 0.8)]]
    tt, ss = (entry["reg_to_reg"] for entry in report["corners"])
    assert tt == _EXPECTED
    assert ss == _EXPECTED | {
        "setup": [_row("setup", "ff2/Q", "u_mac/D", -0.5)],
        "hold": [],
    }


def test_run_sta_report_reg_to_reg_rows_name_their_register_nets(tmp_path, monkeypatch):
    request_path, _ = _setup(
        tmp_path, monkeypatch, _block(*_ROWS), report_reg_to_reg=True
    )
    _append_stdout(
        monkeypatch,
        {
            None: _net_block(
                {
                    "ff2/Q": "n2",
                    "u_mac/D": "mac_q",
                    "ff5/Q": "rst_q",
                    "ff_rst/RESET_B": "q_rst",
                }
            )
        },
    )

    report = run_sta(request_path)

    rows = report["reg_to_reg"]["setup"] + report["reg_to_reg"]["hold"]
    assert [
        (row["startpoint_register_net"], row["endpoint_register_net"]) for row in rows
    ] == [("n2", "mac_q"), ("rst_q", "q_rst"), ("rst_q", "q_rst"), ("n2", "mac_q")]


# -- text -------------------------------------------------------------------- #


def test_print_text_renders_one_line_per_reg_to_reg_row(capsys):
    sta_cmd._print_reg_to_reg(
        post_route_sta_reg_to_reg._reg_to_reg_block(_block(*_ROWS)), indent="  "
    )

    assert capsys.readouterr().out == (
        "  reg_to_reg.setup[0]: setup ff2/Q -> u_mac/D slack_ns=1.52265\n"
        "  reg_to_reg.setup[1]: recovery ff5/Q -> ff_rst/RESET_B slack_ns=1.92641\n"
        "  reg_to_reg.hold[0]: removal ff5/Q -> ff_rst/RESET_B slack_ns=-0.02014\n"
        "  reg_to_reg.hold[1]: hold ff2/Q -> u_mac/D slack_ns=0.2202\n"
    )


def test_print_text_renders_the_reason_when_no_row_was_read(capsys):
    sta_cmd._print_reg_to_reg(
        post_route_sta_reg_to_reg._reg_to_reg_block("no markers here"), indent=""
    )

    assert capsys.readouterr().out == (
        "reg_to_reg: unavailable (register-to-register records absent from "
        "engine output)\n"
    )
    # An unrequested report, and a side with no row, print nothing.
    sta_cmd._print_reg_to_reg(None, indent="")
    sta_cmd._print_reg_to_reg(_EXPECTED | {"setup": [], "hold": []}, indent="")
    assert capsys.readouterr().out == ""


def test_cli_text_output_renders_reg_to_reg(tmp_path, monkeypatch, capsys):
    request_path, _ = _setup(
        tmp_path, monkeypatch, _block(*_ROWS), report_reg_to_reg=True
    )

    assert main(["sta", request_path]) == 0

    out = capsys.readouterr().out
    assert "reg_to_reg.setup[0]: setup ff2/Q -> u_mac/D slack_ns=1.52265\n" in out
    assert "reg_to_reg.hold[1]: hold ff2/Q -> u_mac/D slack_ns=0.2202\n" in out
