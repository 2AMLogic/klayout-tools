"""`klt sta` `path_group_stages` (issue #11855): the
`constraints.report_path_group_stages` request field, the Tcl it adds to a
session, the response block it produces and its text rendering. The feature
lives in `klayout_tools/post_route_sta_group_stages.py`. The real-engine
checks are in `test_post_route_sta_group_stages_run.py`.

`tests/fixtures/sta_path_group_stages/capture.json` is real engine output on a
design with four path groups: two clocks (`clk`, `clk_b`), the two-word
`gated clock` and `asynchronous`.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import post_route_sta
from klayout_tools.cli import main
from klayout_tools.cli.sta_group_stages_text import print_path_group_stages
from klayout_tools.post_route_sta import PostRouteStaError, run_sta
from klayout_tools.post_route_sta_group_stages import (
    GROUP_STAGES_BEGIN,
    GROUP_STAGES_END,
    _group_stages_corner_field,
    _path_group_stages,
    _validate_report_path_group_stages,
    group_stage_lines,
)
from test_post_route_sta import (
    _setup_multi_corner_env,
    _setup_verilog_success_env,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_CAPTURE = json.loads(
    (
        Path(__file__).parent / "fixtures" / "sta_path_group_stages" / "capture.json"
    ).read_text(encoding="utf-8")
)
_STDOUT = _CAPTURE["stdout"]

_SESSION = {
    "tech_lef": "/pdk/tech.tlef",
    "cell_lef": "/pdk/cells.lef",
    "liberty_path": "/pdk/cells.lib",
    "clock_port": "clk",
    "clock_period_ns": 2.0,
}

#: `(path_group, check_type, startpoint, endpoint)` per side, worst first.
_EXPECTED = {
    "setup": [
        ("clk_b", "setup", "ff0/Q", "fb0/D"),
        ("clk", "output_setup", "fb1/Q", "q_b"),
        ("gated clock", "clock_gating_setup", "ff_en/Q", "u_gate/B"),
        ("asynchronous", "recovery", "rst_n", "ff0/RESET_B"),
    ],
    "hold": [
        ("gated clock", "clock_gating_hold", "ff_en/Q", "u_gate/B"),
        ("asynchronous", "removal", "rst_n", "ff0/RESET_B"),
        ("clk", "output_hold", "fb1/Q", "q_b"),
        ("clk_b", "hold", "ff0/Q", "fb0/D"),
    ],
}


def _identity(row: dict) -> tuple:
    return row["path_group"], row["check_type"], row["startpoint"], row["endpoint"]


def _block(*lines: str) -> str:
    return "\n".join([GROUP_STAGES_BEGIN, *lines, GROUP_STAGES_END, ""])


def _captured_lines() -> list[str]:
    start = _STDOUT.index(GROUP_STAGES_BEGIN) + len(GROUP_STAGES_BEGIN) + 1
    return _STDOUT[start : _STDOUT.index(GROUP_STAGES_END)].splitlines()


def _region(k: int) -> tuple[list[str], int, int]:
    """The captured lines, with the positions of row `k`'s two markers."""
    lines = _captured_lines()
    begin = lines.index(f"GSTAGE\t{k}\tBEGIN")
    return lines, begin, lines.index(f"GSTAGE\t{k}\tEND")


def _row_of(k: int, block: dict) -> dict:
    """The response row of the `k`th captured `GPATH` row."""
    line = next(ln for ln in _captured_lines() if ln.startswith(f"GPATH\t{k}\t")).split(
        "\t"
    )
    side = "setup" if line[2] == "max" else "hold"
    return next(row for row in block[side] if row["path_group"] == line[7])


# -- request field ------------------------------------------------------------ #


@pytest.mark.parametrize(
    ("constraints", "expected"),
    [
        ({}, False),
        ({"report_path_group_stages": False}, False),
        ({"report_path_group_stages": True}, True),
    ],
)
def test_report_path_group_stages_values(constraints, expected):
    assert _validate_report_path_group_stages(constraints) is expected


@pytest.mark.parametrize("value", [None, 1, 0, "true", []])
def test_report_path_group_stages_rejects_every_non_boolean(value):
    with pytest.raises(PostRouteStaError, match="must be a boolean"):
        _validate_report_path_group_stages({"report_path_group_stages": value})


# -- Tcl generation ----------------------------------------------------------- #


@pytest.mark.parametrize(
    ("build", "kwargs"),
    [
        (post_route_sta._sta_script_lines, {"def_path": "/design/top.def"}),
        (
            post_route_sta._sta_netlist_script_lines,
            {"verilog_path": "/design/top.v", "hdl_toplevel": "top"},
        ),
    ],
)
def test_flag_adds_one_block_and_nothing_else(build, kwargs):
    base = build(**_SESSION, **kwargs)

    assert base == build(**_SESSION, **kwargs, group_stages=False)
    assert not any("GROUP_STAGES" in line or "klt_gs" in line for line in base)
    on = build(**_SESSION, **kwargs, group_stages=True)
    at = on.index(f'puts "{GROUP_STAGES_BEGIN}"')
    block = group_stage_lines(True)
    assert on == base[:at] + block + base[at:]


def test_engine_queries_grow_with_path_groups_and_sides_only():
    """One path query inside the (side, path group) loop, and each table printed
    from a path end of that query, with no second search: nothing walks cells,
    pins or registers, and nothing narrows a search by startpoint."""
    assert group_stage_lines(False) == []
    script = "\n".join(group_stage_lines(True))

    assert script.count("find_timing_paths") == 1
    assert script.count("sta::report_path_ends [list $klt_pe]") == 1
    options = script.index("sta::parse_report_path_options report_checks")
    side_loop = script.index("foreach klt_stage_side {max min}")
    group_loop = script.index("foreach klt_gs_group [sta::path_group_names]")
    query = script.index("find_timing_paths")
    report = script.index("sta::report_path_ends")
    assert options < side_loop < group_loop < query < report
    assert "-path_group [list $klt_gs_group] -group_path_count 1" in script
    for design_sized in (
        "report_checks -",
        "-from",
        "-to",
        "-through",
        "get_cells",
        "get_pins",
        "all_registers",
        "all_inputs",
        "all_outputs",
    ):
        assert design_sized not in script, design_sized


def test_block_runs_after_the_spef_and_the_exceptions():
    lines = post_route_sta._sta_script_lines(
        def_path="/design/top.def",
        spef_path="/design/top.spef",
        multicycle_lines=["set_multicycle_path -setup 2 -from a -to b"],
        group_stages=True,
        **_SESSION,
    )

    def at(needle: str) -> int:
        return next(i for i, line in enumerate(lines) if needle in line)

    assert (
        at("set_multicycle_path")
        < at("read_spef /design/top.spef")
        < at(GROUP_STAGES_BEGIN)
        < at("proc klt_register_net")
        < at(post_route_sta._COMPLETENESS_BEGIN)
    )
    assert at("proc klt_note_path_pins") < at(GROUP_STAGES_BEGIN)


# -- parser ------------------------------------------------------------------- #


def test_every_path_group_gets_its_worst_path_and_stage_table():
    block = _path_group_stages(_STDOUT)

    assert (block["status"], block["reason"]) == ("ok", None)
    for side, expected in _EXPECTED.items():
        assert [_identity(row) for row in block[side]] == expected
        slacks = [row["slack_ns"] for row in block[side]]
        assert slacks == sorted(slacks)
        for row in block[side]:
            stages = row["stages"]
            assert (stages["status"], stages["reason"]) == ("ok", None)
            assert stages["stages"][0]["pin"] == row["startpoint"]
            assert stages["stages"][-1]["pin"] == row["endpoint"]
    # A group that is not the overall worst has its own table, with fields.
    gate = block["setup"][2]["stages"]["stages"]
    assert [stage["pin"] for stage in gate] == ["ff_en/Q", "u_gate/B"]
    assert gate[0]["fanout"] is not None and gate[0]["cap_pf"] is not None


def test_stray_engine_chatter_between_rows_is_ignored():
    lines = ["[WARNING STA-0000] noise.", *_captured_lines()]

    assert _path_group_stages(_block(*lines)) == _path_group_stages(_STDOUT)


def test_no_path_in_any_group_is_ok_and_empty():
    assert _path_group_stages(_block("UNITS\t1e-12\t1e-9")) == {
        "status": "ok",
        "reason": None,
        "setup": [],
        "hold": [],
    }


@pytest.mark.parametrize(
    ("stdout", "reason"),
    [
        ("no markers here", "path-group stage records absent from engine output"),
        (_block("ERROR\tSTA-9999"), "path-group introspection failed: STA-9999"),
        (
            _block("GPATH\t0\tmax\tsetup\tsoon\ta\tb\tclk"),
            "malformed path-group slack",
        ),
        (
            _block("GPATH\t0\tmax\tsetup\t1e-9\ta\tb"),
            "malformed path-group record",
        ),
        (
            _block("GPATH\t0\tsideways\tsetup\t1e-9\ta\tb\tclk"),
            "malformed path-group record",
        ),
    ],
)
def test_unusable_block_is_unavailable_and_never_partial(stdout, reason):
    block = _path_group_stages(stdout)

    assert block["status"] == "unavailable"
    assert reason in block["reason"]
    assert block["setup"] == [] and block["hold"] == []


def test_another_paths_table_is_never_attached():
    """Row 0 handed row 1's table: the pin gate rejects it."""
    lines, begin0, end0 = _region(0)
    _, begin1, end1 = _region(1)
    lines[begin0 + 1 : end0] = lines[begin1 + 1 : end1]

    block = _path_group_stages(_block(*lines))

    stages = _row_of(0, block)["stages"]
    assert stages["status"] == "unavailable" and stages["stages"] is None
    assert "row" in stages["reason"]
    assert _row_of(1, block)["stages"]["status"] == "ok"


def test_table_that_does_not_reproduce_the_slack_is_unavailable():
    lines, begin, end = _region(0)
    at = next(i for i in range(begin, end) if lines[i].endswith("data required time"))
    value = float(lines[at].split()[0])
    lines[at] = lines[at].replace(f"{value:.6f}", f"{value + 0.5:.6f}")

    stages = _row_of(0, _path_group_stages(_block(*lines)))["stages"]

    assert stages["status"] == "unavailable" and stages["stages"] is None
    assert "disagrees with the worst path slack" in stages["reason"]


def test_failed_report_is_that_rows_own_reason():
    lines, begin, end = _region(0)
    lines[end] = "GSTAGE\t0\tERROR\tSTA-1234 report failed"

    block = _path_group_stages(_block(*lines))

    assert block["status"] == "ok"
    assert _row_of(0, block)["stages"] == {
        "status": "unavailable",
        "reason": "engine stage report failed: STA-1234 report failed",
        "stages": None,
    }
    assert _row_of(1, block)["stages"]["status"] == "ok"


def test_row_without_a_region_is_unavailable():
    lines, begin, end = _region(0)
    del lines[begin : end + 1]

    block = _path_group_stages(_block(*lines))

    assert _row_of(0, block)["stages"]["reason"] == "no stage report for this path"
    assert _row_of(1, block)["stages"]["status"] == "ok"


@pytest.mark.parametrize(
    ("dropped", "added", "reason"),
    [
        # A lost terminator must not swallow the next row (`clk_b`, the worst).
        ("GSTAGE\t0\tEND", None, "stage report 0 is not terminated"),
        ("GSTAGE\t7\tEND", None, "stage report 7 is not terminated"),
        ("GSTAGE\t1\tBEGIN", None, "malformed path-group stage marker"),
        ("GPATH\t1\t", None, "malformed path-group stage marker"),
        (None, "GSTAGE\t7\tBEGIN", "malformed path-group stage marker"),
        (None, "GSTAGE\t7", "malformed path-group stage marker"),
    ],
)
def test_incomplete_region_makes_the_block_unavailable(dropped, added, reason):
    lines = _captured_lines()
    if dropped is not None:
        del lines[next(i for i, ln in enumerate(lines) if ln.startswith(dropped))]
    if added is not None:
        lines.append(added)

    block = _path_group_stages(_block(*lines))

    assert block["status"] == "unavailable"
    assert reason in block["reason"]
    assert block["setup"] == [] and block["hold"] == []


def test_corner_field_is_absent_unless_requested():
    assert _group_stages_corner_field(_STDOUT, False) == {}
    assert list(_group_stages_corner_field(_STDOUT, True)) == ["path_group_stages"]


# -- end-to-end through run_sta (stubbed engine) ------------------------------ #


def _stub(monkeypatch) -> list[str]:
    """Replay the captured session; returns the generated scripts, one per
    engine session."""
    scripts: list[str] = []

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["openroad", "-version"]:
            return fake_completed(stdout="26Q3-1510-g6cb3f2b704 \n")
        metrics_path, script_path = cmd[4], cmd[5]
        scripts.append(Path(script_path).read_text(encoding="utf-8"))
        Path(metrics_path).write_text(json.dumps(_CAPTURE["metrics"]), encoding="utf-8")
        return fake_completed(returncode=0, stdout=_STDOUT)

    patch_openroad_run(monkeypatch, fake_run)
    return scripts


def _constraints(**extra) -> dict:
    return {"clock_port": "clk", "clock_period_ns": 4.0, **extra}


def test_run_sta_adds_the_block_in_the_one_session(tmp_path, monkeypatch):
    request_path = _setup_verilog_success_env(
        tmp_path,
        monkeypatch,
        constraints=_constraints(report_path_group_stages=True),
    )
    scripts = _stub(monkeypatch)

    report = run_sta(request_path)

    assert len(scripts) == 1 and GROUP_STAGES_BEGIN in scripts[0]
    block = report["path_group_stages"]
    assert [_identity(row) for row in block["setup"]] == _EXPECTED["setup"]
    assert report["worst_setup_path"]["endpoint"] == block["setup"][0]["endpoint"]
    # Register nets are filled like on every other path record.
    assert block["setup"][0]["startpoint_register_net"] == "n0"


def test_run_sta_without_the_field_emits_nothing(tmp_path, monkeypatch):
    request_path = _setup_verilog_success_env(
        tmp_path, monkeypatch, constraints=_constraints()
    )
    scripts = _stub(monkeypatch)

    report = run_sta(request_path)

    assert "path_group_stages" not in report
    assert GROUP_STAGES_BEGIN not in scripts[0]


def test_run_sta_reports_the_block_per_corner(tmp_path, monkeypatch):
    request_path = _setup_multi_corner_env(
        tmp_path,
        monkeypatch,
        constraints=_constraints(report_path_group_stages=True),
    )
    scripts = _stub(monkeypatch)

    report = run_sta(request_path)

    assert len(scripts) == len(report["corners"]) == 2
    assert "path_group_stages" not in report
    for corner in report["corners"]:
        assert corner["path_group_stages"]["status"] == "ok"
        assert len(corner["path_group_stages"]["hold"]) == 4


# -- text output -------------------------------------------------------------- #


def test_print_text_renders_one_line_per_group_row(capsys):
    block = _path_group_stages(_STDOUT)
    block["setup"] = block["setup"][2:3]
    block["hold"] = [
        block["hold"][0]
        | {"stages": {"status": "unavailable", "reason": "why", "stages": None}}
    ]

    print_path_group_stages(block, indent="  ")

    gate = "path_group=gated clock"
    setup, hold = block["setup"][0], block["hold"][0]
    assert capsys.readouterr().out == (
        f"  path_group_stages.setup[0]: {gate} clock_gating_setup "
        f"ff_en/Q -> u_gate/B slack_ns={setup['slack_ns']}\n"
        f"  path_group_stages.hold[0]: {gate} clock_gating_hold "
        f"ff_en/Q -> u_gate/B slack_ns={hold['slack_ns']} "
        "stages=unavailable (why)\n"
    )


def test_print_text_renders_the_reason_when_no_row_was_read(capsys):
    print_path_group_stages(_path_group_stages("no markers here"), indent="")
    print_path_group_stages(None, indent="")

    assert capsys.readouterr().out == (
        "path_group_stages: unavailable "
        "(path-group stage records absent from engine output)\n"
    )


def test_cli_text_output_renders_the_block(tmp_path, monkeypatch, capsys):
    request_path = _setup_verilog_success_env(
        tmp_path,
        monkeypatch,
        constraints=_constraints(report_path_group_stages=True),
    )
    _stub(monkeypatch)

    assert main(["sta", request_path]) == 0

    out = capsys.readouterr().out
    assert out.count("path_group_stages.setup[") == 4
    assert out.count("path_group_stages.hold[") == 4
