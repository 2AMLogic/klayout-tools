"""``klt place-and-route --resume`` (issue #4411): reuse committed stage
artifacts of an interrupted run. Reuses ``test_place_and_route``'s stubbed
OpenROAD; a wrapper records which stage scripts actually ran.
"""

from __future__ import annotations

import json
import os

import pytest

from helpers.subprocess_fakes import patch_openroad_run
from klayout_tools import _digest, place_and_route
from klayout_tools import place_and_route_resume as resume
from klayout_tools.cli import main
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.place_and_route_clock import ClockConstraints
from klayout_tools.place_and_route_rerun import drop_pin_audit_run_keys
from test_place_and_route import (
    _STAGE_METRICS,
    _setup_success_env,
    _stub_merge_with_pdk_layer_map,
    _stub_openroad_success,
    _write,
)
from test_place_and_route_fence_audit import (
    _MEASURED,
    _TILE_DEF,
    _design,
    _dump,
    write_fence_models,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

STAGES = list(place_and_route.STAGE_ORDER)


def _env(tmp_path, monkeypatch, **overrides):
    (tmp_path / ".git").mkdir(exist_ok=True)
    overrides.setdefault("outputs", {"dir": "artifacts"})
    request_path = _setup_success_env(tmp_path, monkeypatch, **overrides)
    _stub_openroad_success(monkeypatch)
    _stub_merge_with_pdk_layer_map(monkeypatch)
    return request_path


def _record_stage_runs(monkeypatch) -> list[str]:
    ran: list[str] = []
    base = place_and_route.subprocess.run

    def fake_run(cmd, **kwargs):
        if cmd[:2] != ["openroad", "-version"]:
            name = os.path.basename(cmd[-1])
            for stage in STAGES:
                if name.endswith(f"_{stage}.tcl"):
                    ran.append(stage)
        return base(cmd, **kwargs)

    patch_openroad_run(monkeypatch, fake_run)
    return ran


def _strip(report):
    report = dict(report)
    report.pop("resume", None)
    report.pop("engine_logs", None)
    for node in (report, *report["stages"]):
        drop_pin_audit_run_keys(node)  # the audit's wall time (#11743)
    return report


def _fenced_env(tmp_path, monkeypatch) -> str:
    """A hard-fence request whose stubbed engine writes the audit models
    (issue #11303) alongside the usual stubbed stages."""
    (tmp_path / ".git").mkdir(exist_ok=True)
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        outputs={"dir": "artifacts"},
        instance_groups=[{**_MEASURED, "enforce_region": True}],
    )
    _stub_openroad_success(monkeypatch, def_text=_TILE_DEF)
    write_fence_models(monkeypatch, _dump(_design()))
    _stub_merge_with_pdk_layer_map(monkeypatch)
    return request_path


def test_resume_reports_the_fence_audit_of_the_reused_stages(tmp_path, monkeypatch):
    request_path = _fenced_env(tmp_path, monkeypatch)
    first = run_place_and_route(request_path)
    assert [len(s["escaped"]) for s in first["fence_audit"][0]["stages"]] == [6, 6, 6]

    ran = _record_stage_runs(monkeypatch)
    resumed = run_place_and_route(request_path, resume=True)
    assert ran == []
    assert resumed["resume"]["resumed_stages"] == STAGES
    assert resumed["fence_audit"] == first["fence_audit"]
    assert _strip(resumed) == _strip(first)

    # A stage's model is evidence a resumed run depends on: without it the
    # stage and every later one run again, with the same findings.
    os.unlink(tmp_path / "artifacts" / "gcd_cts_fence_audit.txt")
    replay = run_place_and_route(request_path, resume=True)
    assert replay["resume"]["resumed_stages"] == STAGES[:2]
    assert ran == ["cts", "route"]
    assert replay["fence_audit"] == first["fence_audit"]

    # A model cut short is no evidence either, not a clean stage.
    ran.clear()
    (tmp_path / "artifacts" / "gcd_cts_fence_audit.txt").write_text("units 1000\n")
    replay = run_place_and_route(request_path, resume=True)
    assert replay["resume"]["resumed_stages"] == STAGES[:2]
    assert ran == ["cts", "route"]
    assert replay["fence_audit"] == first["fence_audit"]


def test_full_reuse_only_merges(tmp_path, monkeypatch):
    request_path = _env(tmp_path, monkeypatch)
    first = run_place_and_route(request_path)
    os.unlink(tmp_path / "artifacts" / "gcd.gds")

    ran = _record_stage_runs(monkeypatch)
    resumed = run_place_and_route(request_path, resume=True)

    assert [s for s in ran if s in STAGES] == []
    assert resumed["resume"] == {"resumed_stages": STAGES}
    assert _strip(resumed) == _strip(first)
    assert "resume" not in first


def test_legacy_route_record_replays_only_route_once(tmp_path, monkeypatch):
    request_path = _env(tmp_path, monkeypatch)
    run_place_and_route(request_path)
    path = tmp_path / "artifacts" / "gcd_route.commit.json"
    record = json.loads(path.read_text())
    original_report_path = record["stage_entry"].pop("library_limit_report_path")
    path.write_text(json.dumps(record))

    ran = _record_stage_runs(monkeypatch)
    replay = run_place_and_route(request_path, resume=True)
    assert replay["resume"]["resumed_stages"] == STAGES[:-1]
    assert ran == ["route"]
    assert (
        json.loads(path.read_text())["stage_entry"]["library_limit_report_path"]
        == original_report_path
    )

    ran.clear()
    reused = run_place_and_route(request_path, resume=True)
    assert reused["resume"]["resumed_stages"] == STAGES
    assert ran == []


def test_resume_remeasures_base_version_unconstrained_records(tmp_path, monkeypatch):
    request_path = _env(tmp_path, monkeypatch, constraints={})
    # Before generated clocks, a clockless stage had neither coverage Tcl
    # in its input hash nor coverage fields in its saved response.
    with monkeypatch.context() as old:
        old.setattr(ClockConstraints, "coverage_lines", lambda self: [])
        old.setattr(
            ClockConstraints,
            "stage_inventory",
            lambda self, metrics, stdout="": {"clock_roots": []},
        )
        legacy = run_place_and_route(request_path)
    assert all("unclocked_registers" not in stage for stage in legacy["stages"])

    metrics = {
        s: {**m, "timing__unclocked__registers": 3} for s, m in _STAGE_METRICS.items()
    }
    _stub_openroad_success(monkeypatch, stage_metrics=metrics)
    ran = _record_stage_runs(monkeypatch)
    replay = run_place_and_route(request_path, resume=True)
    assert replay["resume"]["resumed_stages"] == []
    assert ran == STAGES
    ran.clear()
    reused = run_place_and_route(request_path, resume=True)
    assert reused["resume"]["resumed_stages"] == STAGES
    assert ran == []
    for report in (replay, reused):
        for stage in report["stages"]:
            assert stage["generated_clocks"] == []
            assert stage["unclocked_registers"] == 3
        assert (
            report["timing_coverage"]["corner_sweep_excludes_unclocked_registers"]
            is True
        )


@pytest.mark.parametrize("legacy_stage", ["place", "cts"])
def test_resume_rechecks_legacy_placement_and_its_successors(
    tmp_path, monkeypatch, legacy_stage
):
    request_path = _env(tmp_path, monkeypatch)
    with monkeypatch.context() as old:
        # Produce the input hashes from before this stage checked DPL-0701.
        old.setattr(
            resume, "DETAILED_PLACEMENT_STAGES", {"place", "cts"} - {legacy_stage}
        )
        run_place_and_route(request_path)

    ran = _record_stage_runs(monkeypatch)
    replay = run_place_and_route(request_path, resume=True)
    index = STAGES.index(legacy_stage)
    assert replay["resume"]["resumed_stages"] == STAGES[:index]
    assert ran == STAGES[index:]

    ran.clear()
    reused = run_place_and_route(request_path, resume=True)
    assert reused["resume"]["resumed_stages"] == STAGES
    assert ran == []


def test_changed_input_invalidates_stage_and_later(tmp_path, monkeypatch):
    request_path = _env(tmp_path, monkeypatch)
    run_place_and_route(request_path)

    request = json.loads((tmp_path / "request.json").read_text())
    request["seed"] = request["seed"] + 1
    (tmp_path / "request.json").write_text(json.dumps(request))

    ran = _record_stage_runs(monkeypatch)
    report = run_place_and_route(request_path, resume=True)

    assert report["resume"]["resumed_stages"] == []
    assert ran[:1] == ["floorplan"]


@pytest.mark.parametrize(
    "field,initial,changed",
    [
        ("route_clock_layers", "met2-met5", "met3-met5"),
        ("route_layer_adjustments", {"met1-met5": 0.1}, {"met1-met5": 0.2}),
    ],
)
def test_route_layer_change_invalidates_checkpoint(
    tmp_path, monkeypatch, field, initial, changed
):
    path = _env(tmp_path, monkeypatch, **{field: initial})
    run_place_and_route(path)
    ran = _record_stage_runs(monkeypatch)
    assert run_place_and_route(path, resume=True)["resume"]["resumed_stages"] == STAGES
    assert not ran

    request_path = tmp_path / "request.json"
    request = json.loads(request_path.read_text())
    request[field] = changed
    request_path.write_text(json.dumps(request))
    report = run_place_and_route(path, resume=True)
    assert "route" not in report["resume"]["resumed_stages"]
    assert "route" in ran
    assert report["applied"][field] == changed


def test_changed_netlist_reruns_everything(tmp_path, monkeypatch):
    request_path = _env(tmp_path, monkeypatch)
    run_place_and_route(request_path)
    (tmp_path / "gcd_synth.v").write_text("// edited netlist\n")

    report = run_place_and_route(request_path, resume=True)

    assert report["resume"]["resumed_stages"] == []


def test_missing_commit_record_reruns_that_stage_and_later(tmp_path, monkeypatch):
    request_path = _env(tmp_path, monkeypatch)
    run_place_and_route(request_path)
    os.unlink(tmp_path / "artifacts" / "gcd_cts.commit.json")

    ran = _record_stage_runs(monkeypatch)
    report = run_place_and_route(request_path, resume=True)

    assert report["resume"]["resumed_stages"] == ["floorplan", "place"]
    assert [s for s in ran if s in STAGES][:2] == ["cts", "route"]


def test_missing_artifact_is_not_reused(tmp_path, monkeypatch):
    request_path = _env(tmp_path, monkeypatch)
    run_place_and_route(request_path)
    os.unlink(tmp_path / "artifacts" / "gcd_route.odb")

    report = run_place_and_route(request_path, resume=True)

    assert report["resume"]["resumed_stages"] == ["floorplan", "place", "cts"]


def test_corrupt_commit_record_is_not_reused(tmp_path, monkeypatch):
    request_path = _env(tmp_path, monkeypatch)
    run_place_and_route(request_path)
    (tmp_path / "artifacts" / "gcd_place.commit.json").write_text("{not json")

    report = run_place_and_route(request_path, resume=True)

    assert report["resume"]["resumed_stages"] == ["floorplan"]


def test_resume_on_empty_dir_is_a_normal_run(tmp_path, monkeypatch):
    request_path = _env(tmp_path, monkeypatch)

    report = run_place_and_route(request_path, resume=True)

    assert report["status"] == "ok"
    assert report["resume"] == {"resumed_stages": []}


def test_without_resume_populated_dir_still_refused(tmp_path, monkeypatch):
    request_path = _env(tmp_path, monkeypatch)
    run_place_and_route(request_path)

    with pytest.raises(PlaceAndRouteError, match="outputs.dir"):
        run_place_and_route(request_path)


def test_resume_refused_with_rebuild_corners(tmp_path, monkeypatch):
    request_path = _env(
        tmp_path,
        monkeypatch,
        pdk={
            "cell_library": "sky130_fd_sc_hd",
            "rebuild_corners": ["tt_025C_1v80"],
        },
    )

    with pytest.raises(PlaceAndRouteError, match="rebuild_corners"):
        run_place_and_route(request_path, resume=True)


# --------------------------------------------------------------------------- #
# A `def`-method floorplan's DEF is a hashed stage input (issue #10279).
# --------------------------------------------------------------------------- #

#: The issue's own reproduction in miniature: the die widens while the
#: request and the DEF's pathname stay identical. Each DEF pairs with the
#: `design__die__area` the engine's `-metrics` dump reports for it.
_NARROW_DEF = (
    "VERSION 5.8 ;\nDESIGN gcd ;\nDIEAREA ( 0 0 ) ( 1747200 1747200 ) ;\nEND DESIGN\n"
)
_WIDE_DEF = (
    "VERSION 5.8 ;\nDESIGN gcd ;\nDIEAREA ( 0 0 ) ( 1780800 1747200 ) ;\nEND DESIGN\n"
)
_NARROW_DIE_AREA = 3052710.0
_WIDE_DIE_AREA = 3111410.0


def _def_request(root, monkeypatch, *, relative):
    """A full-flow ``floorplan: {"method": "def"}`` request in ``root``,
    naming ``inverter.def`` beside it request-relatively or absolutely.
    Returns the request path and that DEF's path."""
    root.mkdir(exist_ok=True)
    def_path = "inverter.def" if relative else str(root / "inverter.def")
    request_path = _env(
        root, monkeypatch, floorplan={"method": "def", "def_path": def_path}
    )
    return request_path, root / "inverter.def"


def _stub_die_area(monkeypatch, area):
    """The engine's per-stage metrics once the DEF with this die is the
    floorplan's input, for every stage a run of it reaches."""
    _stub_openroad_success(
        monkeypatch,
        stage_metrics={
            stage: {**metrics, "design__die__area": area}
            for stage, metrics in _STAGE_METRICS.items()
        },
    )


def _die_areas(report):
    return [stage["die_area_um2"] for stage in report["stages"]]


def test_input_files_take_the_floorplan_def_only_when_one_is_read():
    """A stage that reads no DEF keeps its pre-#10279 list exactly: an empty
    slot would re-key every `utilization`/`explicit` checkpoint on upgrade."""
    base = ["gcd.v", "tech.lef", "cells.lef", "sky130.lib"]
    macros = [{"lef": "macro.lef"}]

    assert resume.input_files(base, ["macro.lib"], macros) == [
        *base,
        "macro.lib",
        "macro.lef",
    ]
    assert resume.input_files(base, [], [], floorplan_def_path="floorplan.def") == [
        *base,
        "floorplan.def",
    ]


def test_floorplan_def_path_is_only_the_def_method_floorplan_stage():
    read = {"method": "def", "def_path": "/req/floorplan.def"}

    assert resume.floorplan_def_path("floorplan", read) == "/req/floorplan.def"
    assert resume.floorplan_def_path("place", read) is None
    assert resume.floorplan_def_path("floorplan", {"method": "utilization"}) is None
    assert (
        resume.floorplan_def_path("floorplan", {"method": "def", "def_path": 7}) is None
    )


@pytest.mark.parametrize(
    "relative", [True, False], ids=["request-relative", "absolute"]
)
def test_same_path_def_edit_invalidates_floorplan_and_later_stages(
    tmp_path, monkeypatch, relative
):
    """Issue #10279: the floorplan key carried the DEF's pathname (through the
    request and the Tcl) but never its bytes, so ``--resume`` after a same-path
    edit handed back the stale floorplan and every stage chained to it."""
    request_path, def_path = _def_request(tmp_path, monkeypatch, relative=relative)
    _write(def_path, _NARROW_DEF)
    _stub_die_area(monkeypatch, _NARROW_DIE_AREA)
    first = run_place_and_route(request_path)
    assert _die_areas(first) == [_NARROW_DIE_AREA] * len(STAGES)
    commit = tmp_path / "artifacts" / "gcd_floorplan.commit.json"
    key = json.loads(commit.read_text())["input_hash"]

    ran = _record_stage_runs(monkeypatch)
    unchanged = run_place_and_route(request_path, resume=True)
    assert unchanged["resume"] == {"resumed_stages": STAGES}
    assert not ran
    assert json.loads(commit.read_text())["input_hash"] == key

    _write(def_path, _WIDE_DEF)
    _stub_die_area(monkeypatch, _WIDE_DIE_AREA)
    ran = _record_stage_runs(monkeypatch)
    resumed = run_place_and_route(request_path, resume=True)

    assert resumed["resume"]["resumed_stages"] == []
    assert ran == STAGES
    assert json.loads(commit.read_text())["input_hash"] != key

    fresh_request, fresh_def = _def_request(
        tmp_path / "fresh", monkeypatch, relative=relative
    )
    _write(fresh_def, _WIDE_DEF)
    _stub_die_area(monkeypatch, _WIDE_DIE_AREA)
    fresh = run_place_and_route(fresh_request)
    assert _die_areas(resumed) == _die_areas(fresh) == [_WIDE_DIE_AREA] * len(STAGES)


def test_request_relative_def_is_tracked_from_the_request_directory(
    tmp_path, monkeypatch
):
    """Invoked from elsewhere, the key follows the DEF the floorplan Tcl
    reads -- the one beside the request -- never a same-named DEF in the cwd."""
    request_path, def_path = _def_request(tmp_path / "req", monkeypatch, relative=True)
    _write(def_path, _NARROW_DEF)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    _write(elsewhere / "inverter.def", _NARROW_DEF)
    monkeypatch.chdir(elsewhere)
    run_place_and_route(request_path)

    _write(elsewhere / "inverter.def", _WIDE_DEF)
    ran = _record_stage_runs(monkeypatch)
    cwd_edit = run_place_and_route(request_path, resume=True)
    assert cwd_edit["resume"] == {"resumed_stages": STAGES}
    assert not ran

    _write(def_path, _WIDE_DEF)
    request_edit = run_place_and_route(request_path, resume=True)
    assert request_edit["resume"]["resumed_stages"] == []
    assert ran == STAGES


@pytest.mark.parametrize("resume_run", [False, True], ids=["fresh", "resume"])
def test_unreadable_floorplan_def_reports_cli_json_error(
    tmp_path, monkeypatch, capsys, resume_run
):
    request_path, def_path = _def_request(tmp_path, monkeypatch, relative=True)
    _write(def_path, _NARROW_DEF)
    if resume_run:
        run_place_and_route(request_path)
        assert (tmp_path / "artifacts" / "gcd_floorplan.commit.json").is_file()
    capsys.readouterr()

    # Simulate a failed binary read even when pytest runs as root.
    def unreadable_def(path, *args, **kwargs):
        if path == str(def_path):
            raise PermissionError("Permission denied")
        return open(path, *args, **kwargs)

    monkeypatch.setattr(_digest, "open", unreadable_def, raising=False)
    ran = _record_stage_runs(monkeypatch)
    args = ["place-and-route", request_path, "--backend", "local", "--format", "json"]
    if resume_run:
        args.append("--resume")

    assert main(args) == 1
    captured = capsys.readouterr()
    assert not captured.out
    error = json.loads(captured.err)["error"]
    assert error["command"] == "place-and-route"
    assert str(def_path) in error["message"]
    assert "Permission denied" in error["message"]
    assert not ran
