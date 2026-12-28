"""``run_sta`` end to end for the worst-*N* entries of
``constraints.report_paths`` (issue #11198) with a stubbed engine: the block's
place in the session, the merged records, the macro list reaching the
resolution block, the text renderer. The live engine is in
``test_post_route_sta_worst_paths_live.py``; the offline halves in
``test_post_route_sta_worst_paths.py`` and ``..._tcl.py``."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from klayout_tools.cli import sta_cmd
from klayout_tools.post_route_sta import run_sta
from klayout_tools.post_route_sta_selected_paths import (
    validate_report_paths,
)
from klayout_tools.post_route_sta_worst_paths import (
    WORST_PATHS_BEGIN,
    worst_path_lines,
)
from test_post_route_sta import (
    _setup_multi_corner_env,
    _setup_verilog_success_env,
)
from test_post_route_sta_selected_paths import _HOLD_ROW, _LOOP, _SETUP_ROW
from test_post_route_sta_selected_paths_run import (
    _QUERY,
    _STDOUT,
    _comparable,
    _constraints,
    _spath_block,
    _stub_openroad_multicycle,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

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
