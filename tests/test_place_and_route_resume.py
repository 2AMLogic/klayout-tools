"""``klt place-and-route --resume`` (issue #4411): reuse committed stage
artifacts of an interrupted run. Reuses ``test_place_and_route``'s stubbed
OpenROAD; a wrapper records which stage scripts actually ran.
"""

from __future__ import annotations

import json
import os

import pytest

from helpers.subprocess_fakes import patch_openroad_run
from klayout_tools import place_and_route
from klayout_tools import place_and_route_resume as resume
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.place_and_route_clock import ClockConstraints
from test_place_and_route import (
    _STAGE_METRICS,
    _setup_success_env,
    _stub_merge_with_pdk_layer_map,
    _stub_openroad_success,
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
    return report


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
