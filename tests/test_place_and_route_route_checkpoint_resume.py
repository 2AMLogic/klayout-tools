"""Resuming the route stage from a ``detailed_route`` checkpoint (issue
#11979), and the real-engine tier.

``--resume --route-checkpoint <pass>`` finishes the stage from the pass's
checkpoint without repeating the earlier passes; changed inputs refuse it.
The fake engine and request helpers come from
``test_place_and_route_route_checkpoints.py``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from klayout_tools.cli import main
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.place_and_route_resume import commit_path
from test_place_and_route import (
    _setup_success_env,
    _stub_merge_def_to_gds,
    _write_request,
)
from test_place_and_route_route_checkpoints import (
    _OP_BEGIN,
    _TOP,
    _counts,
    _failing_env,
    _listed,
    _odb,
    _out_dir,
    _record,
    _route_lines,
    _stub_engine,
)
from test_post_route_sta import _LIVE_ONLY

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


# --------------------------------------------------------------------------- #
# Resume from a checkpoint
# --------------------------------------------------------------------------- #


def test_resume_runs_the_repair_from_pass_zero_without_rerouting_it(
    tmp_path, monkeypatch
):
    path, state, _ = _failing_env(tmp_path, monkeypatch)
    state.update(fail_repair=None, read_dbs=[])
    _stub_merge_def_to_gds(monkeypatch)
    report = run_place_and_route(path, resume=True, route_checkpoint=0)
    lines = _route_lines(path)
    assert state["read_dbs"] == [str(_odb(path, 0))]
    assert not any(line.startswith("global_route") for line in lines)
    routes = [i for i, line in enumerate(lines) if line.startswith("detailed_route ")]
    (route,) = routes
    assert _OP_BEGIN.match(lines[route - 2])[2] == "1"
    assert lines[route + 3] == f"klt_route_checkpoint 1 {_odb(path, 1)}"
    for step in (
        "write_guides ",
        "check_antennas -report_file",
        "filler_placement",
        f"write_def {_out_dir(path) / 'gcd.def'}",
        f"write_db {_out_dir(path) / 'gcd_route.odb'}",
    ):
        assert any(line.startswith(step) for line in lines), step
    assert _listed(report) == [(0, 0), (1, 7)]
    assert report["stages"][-1]["route_checkpoints"][0]["odb_path"] == str(
        _odb(path, 0)
    )
    assert report["resume"] == {
        "resumed_stages": ["floorplan", "place", "cts"],
        "route_checkpoint": 0,
    }
    assert report["odb_path"] == str(_out_dir(path) / "gcd_route.odb")
    assert report["def_path"] == str(_out_dir(path) / "gcd.def")
    assert report["route_drc_violation_count"] == 7
    assert any(
        "resumed from the detailed_route pass 0 checkpoint" in warning
        for warning in report["warnings"]
    )
    detailed = report["congestion"]["detailed_route"]
    assert detailed["drc_violations_per_iteration"] is None
    assert (
        "detailed_route.drc_violations_per_iteration"
        in report["congestion"]["null_reasons"]
    )
    assert Path(commit_path(str(_out_dir(path)), _TOP, "route")).exists()
    record = _record(path)
    assert record["status"] == "complete" and _counts(record["checkpoints"]) == [
        (0, 0),
        (1, 7),
    ]


def test_finish_from_the_last_checkpoint_with_no_further_repair(tmp_path, monkeypatch):
    """The reporter's case: a clean pass 0, a repair that cannot converge.
    With ``max_antenna_repair_iterations: 0`` the request resumes from pass 0
    and runs no ``detailed_route`` at all; the normal outputs appear, the
    checkpoint's report is the final one, and the stage commits."""
    path, state, _ = _failing_env(tmp_path, monkeypatch)
    request = json.loads(Path(path).read_text())
    request["max_antenna_repair_iterations"] = 0
    Path(path).write_text(json.dumps(request))
    state.update(fail_repair=None, read_dbs=[])
    _stub_merge_def_to_gds(monkeypatch)
    report = run_place_and_route(path, resume=True, route_checkpoint=0)
    lines = _route_lines(path)
    assert state["read_dbs"] == [str(_odb(path, 0))]
    assert not any(
        line.startswith(("detailed_route ", "global_route", "repair_antennas"))
        for line in lines
    )
    assert any(line.startswith("filler_placement") for line in lines)
    assert _listed(report) == [(0, 0)]
    assert report["stage_reached"] == "route" and report["status"] == "ok"
    assert report["route_drc_violation_count"] == 0
    assert report["stages"][-1]["route_checkpoints"][0]["drc_report_path"] == str(
        _out_dir(path) / "gcd_route_drc.rpt"
    )
    assert Path(report["gds_path"]).exists()
    assert Path(commit_path(str(_out_dir(path)), _TOP, "route")).exists()
    assert not _odb(path, 1).exists()


@pytest.mark.parametrize(
    "mutate, message",
    [
        (
            lambda path, out: (Path(path).parent / "gcd_synth.v").write_text(
                "// edited\n"
            ),
            "were written for different inputs",
        ),
        (
            lambda path, out: (out / "gcd_route_checkpoints.json").unlink(),
            "no route checkpoint record",
        ),
        (lambda path, out: _odb(path, 0).unlink(), "was not completed"),
        (
            lambda path, out: (out / "gcd_route_checkpoints.json").write_text("{"),
            "no route checkpoint record",
        ),
    ],
)
def test_changed_inputs_or_a_missing_checkpoint_refuse_the_resume(
    tmp_path, monkeypatch, mutate, message
):
    path, state, _ = _failing_env(tmp_path, monkeypatch)
    state["fail_repair"] = None
    out = _out_dir(path)
    mutate(path, out)
    record = (
        (out / "gcd_route_checkpoints.json").read_text()
        if (out / "gcd_route_checkpoints.json").exists()
        else None
    )
    with pytest.raises(PlaceAndRouteError, match=message) as caught:
        run_place_and_route(path, resume=True, route_checkpoint=0)
    assert str(caught.value).startswith("--route-checkpoint 0: ")
    assert not Path(commit_path(str(out), _TOP, "route")).exists()
    after = (
        (out / "gcd_route_checkpoints.json").read_text()
        if (out / "gcd_route_checkpoints.json").exists()
        else None
    )
    assert after == record  # a refusal rewrites nothing


def test_a_pass_the_request_does_not_have_is_refused(tmp_path, monkeypatch):
    path = _setup_success_env(tmp_path, monkeypatch, max_antenna_repair_iterations=0)
    _stub_engine(monkeypatch, {"violations": {0: 1}})
    _stub_merge_def_to_gds(monkeypatch)
    assert run_place_and_route(path)["status"] == "ok"
    with pytest.raises(
        PlaceAndRouteError, match="has 1 detailed_route pass\\(es\\) \\(0\\.\\.0\\)"
    ):
        run_place_and_route(path, resume=True, route_checkpoint=1)


@pytest.mark.parametrize(
    "args, message",
    [
        (["--route-checkpoint", "0"], "--route-checkpoint requires --resume"),
        (
            ["--route-checkpoint", "0", "--check", "x.json"],
            "--route-checkpoint cannot be combined with --check",
        ),
        (
            ["--route-checkpoint", "0", "--from-def", "x.def"],
            "--route-checkpoint cannot be combined with --from-def",
        ),
        (
            ["--route-checkpoint", "0", "--eco", "eco.json"],
            "--eco cannot be combined with --route-checkpoint",
        ),
    ],
)
def test_cli_refuses_the_flag_without_resume_or_with_another_mode(
    tmp_path, capsys, args, message
):
    path = str(tmp_path / "request.json")
    Path(path).write_text("{}")
    assert main(["place-and-route", path, "--format", "json", *args]) == 1
    assert message in json.loads(capsys.readouterr().err)["error"]["message"]


def test_cli_resumes_from_the_checkpoint_with_both_flags(tmp_path, monkeypatch, capsys):
    """``--resume --route-checkpoint <pass>`` through the CLI: exit 0, the
    report names the pass, and ``--format text`` prints the stage's list."""
    path, state, _ = _failing_env(tmp_path, monkeypatch)
    state.update(fail_repair=None)
    _stub_merge_def_to_gds(monkeypatch)
    assert (
        main(
            [
                "place-and-route",
                path,
                "--format",
                "json",
                "--resume",
                "--route-checkpoint",
                "0",
            ]
        )
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    assert report["resume"]["route_checkpoint"] == 0
    assert _listed(report) == [(0, 0), (1, 7)]
    state["read_dbs"] = []
    assert (
        main(
            [
                "place-and-route",
                path,
                "--format",
                "text",
                "--resume",
                "--route-checkpoint",
                "0",
            ]
        )
        == 0
    )
    assert "route_checkpoints=" in capsys.readouterr().out


def test_api_refuses_a_negative_pass_a_short_target_and_the_batch_backend(
    tmp_path, monkeypatch
):
    path = _setup_success_env(tmp_path, monkeypatch, target_stage="cts")
    with pytest.raises(PlaceAndRouteError, match="requires --resume"):
        run_place_and_route(path, route_checkpoint=0)
    with pytest.raises(PlaceAndRouteError, match="pass index \\(0 or more\\)"):
        run_place_and_route(path, resume=True, route_checkpoint=-1)
    with pytest.raises(PlaceAndRouteError, match="needs target_stage route"):
        run_place_and_route(path, resume=True, route_checkpoint=0)
    (tmp_path / "route").mkdir()
    path = _setup_success_env(tmp_path / "route", monkeypatch)
    with pytest.raises(PlaceAndRouteError, match="not supported with --backend batch"):
        run_place_and_route(path, resume=True, route_checkpoint=0, backend="batch")


# --------------------------------------------------------------------------- #
# Real engine
# --------------------------------------------------------------------------- #


def _live_request(tmp_path: Path, **extra) -> str:
    (tmp_path / "top.v").write_text(
        "module top (output wire out);\n  wire n1;\n"
        "  blocked_gcell_macro u_blk (.L(n1), .R(n1));\n"
        "  sky130_fd_sc_hd__inv_1 u_t (.A(n1), .Y(out));\nendmodule\n"
    )
    (tmp_path / "blk.lef").write_bytes(
        (
            Path(__file__).resolve().parent
            / "fixtures"
            / "place_and_route"
            / "antenna_repair_macro_square.lef"
        ).read_bytes()
    )
    request = {
        "engine": "openroad",
        "netlist": "top.v",
        "hdl_toplevel": "top",
        "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
        "floorplan": {
            "method": "explicit",
            "die_area_um": [0, 0, 500, 500],
            "core_area_um": [10, 10, 490, 490],
            "site": "unithd",
        },
        "macros": [{"instance": "u_blk", "lef": "blk.lef", "x_um": 69.0, "y_um": 69.0}],
        "io": {"layer_h": "met3", "layer_v": "met2"},
        "seed": 1,
        "target_stage": "route",
    }
    request.update(extra)
    return _write_request(tmp_path / "request.json", request)


@_LIVE_ONLY
def test_live_failed_repair_keeps_a_clean_pass_zero_and_finishes_from_it(
    tmp_path, monkeypatch
):
    """The reported case on the committed fixture (issue #10015): the initial
    route is clean, ``repair_antennas`` fails on ``GRT-0232``. Pass 0's
    checkpoint survives, and the request with ``max_antenna_repair_iterations:
    0`` finishes from it -- no ``detailed_route`` runs -- with the clean
    route's outputs. Measured 2026-12-29 on OpenROAD
    ``26Q3-1510-g6cb3f2b704``, sky130A."""
    monkeypatch.setenv("PDK", "sky130A")
    path = _live_request(tmp_path)
    with pytest.raises(PlaceAndRouteError) as caught:
        run_place_and_route(path, pdk_variant="sky130A")
    repair = caught.value.details["antenna_repair"]
    assert repair["failed_step"] == "repair_antennas" and repair["candidate_nets"] == [
        "n1"
    ]
    (only,) = caught.value.details["route_checkpoints"]
    assert only["pass_index"] == 0 and only["drc_violation_count"] == 0
    odb = Path(only["odb_path"])
    assert odb.is_file() and odb.stat().st_size > 0
    request = json.loads(Path(path).read_text())
    request["max_antenna_repair_iterations"] = 0
    Path(path).write_text(json.dumps(request))
    report = run_place_and_route(
        path, pdk_variant="sky130A", resume=True, route_checkpoint=0
    )
    assert report["status"] == "ok"
    assert report["resume"] == {
        "resumed_stages": ["floorplan", "place", "cts"],
        "route_checkpoint": 0,
    }
    assert report["route_drc_violation_count"] == 0
    assert report["antenna_violation_count"] == 1
    assert report["congestion"]["completeness"]["unrouted_net_count"] == 0
    assert _listed(report) == [(0, 0)]
    lines = _route_lines(path, "top")
    assert not any(
        line.startswith(("detailed_route ", "global_route")) for line in lines
    )
    assert f"read_db {odb}" in lines
    assert any(line.startswith("filler_placement") for line in lines)
    assert Path(report["gds_path"]).is_file()


@_LIVE_ONLY
def test_live_repair_and_reroute_resume_from_pass_zero(tmp_path, monkeypatch):
    """With a 1 um halo the repair succeeds (issue #10015). A stage resumed
    from pass 0 runs ``repair_antennas`` and its reroute on the checkpoint's
    design -- guides and wiring carried by the ODB -- and ends as the full
    run does."""
    monkeypatch.setenv("PDK", "sky130A")
    macro = {
        "instance": "u_blk",
        "lef": "blk.lef",
        "x_um": 69.0,
        "y_um": 69.0,
        "halo": 1.0,
    }
    path = _live_request(tmp_path, macros=[macro], max_antenna_repair_iterations=5)
    full = run_place_and_route(path, pdk_variant="sky130A")
    assert full["status"] == "ok"
    assert full["antenna_violation_count"] == 0
    assert _listed(full) == [(0, 0), (1, 0)]
    Path(commit_path(str(_out_dir(path)), "top", "route")).unlink()
    resumed = run_place_and_route(
        path, pdk_variant="sky130A", resume=True, route_checkpoint=0
    )
    assert resumed["status"] == "ok"
    assert (
        resumed["route_drc_violation_count"] == full["route_drc_violation_count"] == 0
    )
    assert resumed["antenna_violation_count"] == full["antenna_violation_count"]
    assert _listed(resumed) == _listed(full)
    for report in (full, resumed):
        assert report["stages"][-1]["antenna_repair_early_exit"] == {
            "reason": "zero_antenna_violations",
            "last_pass": 1,
            "skipped_passes": 4,
        }
    logs = _out_dir(path) / "openroad-logs"
    operations = []
    for meta in logs.glob("*/invocation.json"):
        if json.loads(meta.read_text())["script_name"] == "pnr_top_route.tcl":
            stdout = meta.with_name("stdout.log").read_text()
            operations.append(re.findall(r"^KLT_ROUTE_OP_BEGIN (\S+) ", stdout, re.M))
    repair = ["repair_antennas:1", "detailed_route:1"]
    assert sorted(operations) == [["global_route", "detailed_route:0", *repair], repair]
