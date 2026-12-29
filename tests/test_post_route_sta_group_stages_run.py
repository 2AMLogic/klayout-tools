"""`klt sta` `path_group_stages` (issue #11855) against the real engine:
every path group's worst path with its own stage table, in verilog and def
mode, per corner, with the rest of the report unchanged. Offline coverage is
in `test_post_route_sta_group_stages.py`.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools.post_route_sta import run_sta
from test_post_route_sta import _LIVE_ONLY, _write, _write_request

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_FIXTURES = Path(__file__).parent / "fixtures"

#: The verilog design of the offline capture: two clocks, an asynchronous
#: reset and a gated clock, so four path groups.
_NETLIST = json.loads(
    (_FIXTURES / "sta_path_group_stages" / "capture.json").read_text(encoding="utf-8")
)["netlist"]

#: Two one-flop-per-clock def texts behind buffered clock trees.
_TWO_CLOCK = json.loads(
    (_FIXTURES / "sta_clock_propagation" / "two_clock_captures.json").read_text(
        encoding="utf-8"
    )
)


def _report(folder: Path, design: dict, clocks: list[dict], **constraints) -> dict:
    request = _write_request(
        folder / "request.json",
        {
            **design,
            "pdk": {
                "cell_library": "sky130_fd_sc_hd",
                "corners": ["tt_025C_1v80", "ss_100C_1v60"],
            },
            "constraints": {"clocks": clocks, **constraints},
        },
    )
    return run_sta(request, pdk_variant="sky130A")


def _netlist_report(tmp_path: Path, name: str, second: str = "clk_b", **more) -> dict:
    folder = tmp_path / name
    folder.mkdir()
    netlist = _NETLIST.replace("clk_b", second)
    _write(folder / "top.v", netlist)
    return _report(
        folder,
        {"verilog": "top.v", "hdl_toplevel": "top"},
        [{"port": "clk", "period_ns": 4.0}, {"port": second, "period_ns": 1.0}],
        input_delay_ns=0.5,
        output_delay_ns=0.0,
        **more,
    )


def _without_block(report: dict) -> dict:
    """``report`` without what may differ: the field under test, the engine
    log, the separately probed version and the request digest."""
    kept = {
        key: value
        for key, value in report.items()
        if key not in ("engine_log", "engine_version", "path_group_stages")
    }
    if "corners" in kept:
        kept["corners"] = [_without_block(corner) for corner in kept["corners"]]
    if "provenance" in kept:
        kept["provenance"] = {
            key: value
            for key, value in kept["provenance"].items()
            if key != "request_sha256"
        }
    return kept


def _assert_block_matches_report(corner: dict) -> None:
    """Every table passes the gates, and each row is the same path, with the
    same slack, as the `worst_paths_by_group` row."""
    block = corner["path_group_stages"]
    assert (block["status"], block["reason"]) == ("ok", None)
    for side in ("setup", "hold"):
        rows = block[side]
        assert [(row["endpoint"], row["slack_ns"]) for row in rows] == [
            (row["endpoint"], row["slack_ns"])
            for row in corner["worst_paths_by_group"][side]
        ]
        for row in rows:
            stages = row["stages"]
            assert (stages["status"], stages["reason"]) == ("ok", None), row
            assert stages["stages"][0]["pin"] == row["startpoint"]
            assert stages["stages"][-1]["pin"] == row["endpoint"]


@_LIVE_ONLY
def test_live_engine_stages_every_path_group_per_corner(tmp_path):
    plain = _netlist_report(tmp_path, "plain")
    query = _netlist_report(tmp_path, "query", report_path_group_stages=True)

    assert _without_block(query) == _without_block(plain)
    assert [corner["corner"] for corner in query["corners"]] == [
        "tt_025C_1v80",
        "ss_100C_1v60",
    ]
    for corner in query["corners"]:
        _assert_block_matches_report(corner)
        block = corner["path_group_stages"]
        for side in ("setup", "hold"):
            assert sorted(row["path_group"] for row in block[side]) == [
                "asynchronous",
                "clk",
                "clk_b",
                "gated clock",
            ]
        assert block["setup"][0]["slack_ns"] == corner["worst_slack_ns"]


@_LIVE_ONLY
def test_live_engine_clock_named_like_a_built_in_group_loses_no_path(tmp_path):
    """The engine lists `asynchronous` twice; one query by that name returns
    both groups' worst paths, and each keeps its own table."""
    report = _netlist_report(
        tmp_path, "clash", second="asynchronous", report_path_group_stages=True
    )

    for corner in report["corners"]:
        _assert_block_matches_report(corner)
        rows = corner["path_group_stages"]["setup"]
        assert sorted(
            row["check_type"] for row in rows if row["path_group"] == "asynchronous"
        ) == ["recovery", "setup"]


def _setup_and_recovery_macro(folder: Path) -> dict:
    """``toy_reg`` with a recovery arc beside the setup arc on ``D``, so one
    pin ends a path of two checks. The constraints put the two slacks closer
    than the gates' tolerance while the two paths take different edges (rise
    and fall), hence different delays."""
    toy = _FIXTURES / "sta_reg_to_reg"
    text = (toy / "toy_reg.lib").read_text(encoding="utf-8")
    flat = 'values ("0.2, 0.2");'
    assert text.count(flat) == 2  # the setup arc: rise, then fall
    text = text.replace(flat, 'values ("0.211205, 0.211205");', 1)
    text = text.replace(flat, 'values ("0.05, 0.05");', 1)
    recovery = """timing () {
        related_pin : "CLK";
        timing_type : recovery_rising;
        rise_constraint (constraint) { values ("0.01, 0.01"); }
        fall_constraint (constraint) { values ("0.20005, 0.20005"); }
      }
      """
    before = "timing () {"
    text = text.replace(before, recovery + before, 1)  # the first arc is D's
    _write(folder / "toy.lib", text)
    return {
        "cell": "toy_reg",
        "lef": str(toy / "toy_reg.lef"),
        "lib": {
            corner: str(folder / "toy.lib")
            for corner in ("tt_025C_1v80", "ss_100C_1v60")
        },
    }


@_LIVE_ONLY
def test_live_engine_two_checks_on_one_pin_keep_their_own_tables(tmp_path):
    """Both rows share the group name, the endpoint pin and (within the gates'
    tolerance) the slack; only the path itself tells their tables apart."""
    _write(
        tmp_path / "top.v",
        "module top (input asynchronous, input din, output q);\n"
        "  wire d;\n"
        "  sky130_fd_sc_hd__buf_1 u_buf (.A(din), .X(d));\n"
        "  toy_reg capture (.CLK(asynchronous), .D(d), .Q(q));\n"
        "endmodule\n",
    )
    design = {
        "verilog": "top.v",
        "hdl_toplevel": "top",
        "macros": [_setup_and_recovery_macro(tmp_path)],
    }

    report = _report(
        tmp_path,
        design,
        [{"port": "asynchronous", "period_ns": 4.0}],
        input_delay_ns=0.3,
        output_delay_ns=0.0,
        report_path_group_stages=True,
    )

    corner = report["corners"][0]
    rows = {
        row["check_type"]: row
        for row in corner["path_group_stages"]["setup"]
        if row["endpoint"] == "capture/D"
    }
    assert sorted(rows) == ["recovery", "setup"]
    assert abs(rows["setup"]["slack_ns"] - rows["recovery"]["slack_ns"]) < 1e-4
    incr = {}
    for check, row in rows.items():
        stages = row["stages"]
        assert (stages["status"], stages["reason"]) == ("ok", None), row
        incr[check] = next(
            stage["incr_ns"] for stage in stages["stages"] if stage["pin"] == "u_buf/X"
        )
    assert incr["recovery"] != incr["setup"]


@_LIVE_ONLY
def test_live_engine_def_mode_stages_both_clock_groups(tmp_path):
    folder = tmp_path / "def"
    folder.mkdir()
    _write(folder / "two.def", _TWO_CLOCK["defs"]["uneven"])
    periods = _TWO_CLOCK["clock_periods_ns"]

    report = _report(
        folder,
        {"def": "two.def"},
        [{"port": port, "period_ns": period} for port, period in periods.items()],
        propagated_clock=True,
        input_delay_ns=0.2,
        report_path_group_stages=True,
    )

    for corner in report["corners"]:
        _assert_block_matches_report(corner)
        groups = {row["path_group"] for row in corner["path_group_stages"]["setup"]}
        assert set(periods) <= groups
