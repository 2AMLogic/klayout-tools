"""``klt place-and-route``'s ``engine_version`` resolution (issue #10155).

Reuses ``test_place_and_route``'s fake PDK install and stubbed OpenROAD,
layering the engine's ``OpenROAD <version>`` splash onto the stub's stage
output, so no real engine runs. The one-shot ``openroad -version`` probe is
made to fail deterministically -- a raised ``TimeoutExpired``, never a
loaded host or a Docker install -- and a run that resolves nothing must say
so in ``warnings[]`` instead of reporting a silently null version.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections.abc import Callable

import pytest

from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import place_and_route
from klayout_tools import place_and_route_warnings as pnr_warnings
from klayout_tools.cli import main
from klayout_tools.place_and_route import run_place_and_route
from test_place_and_route import (
    _setup_success_env,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
)
from test_place_and_route_corners import CORNERS, _fail_corner
from test_place_and_route_corners import _setup as _setup_corners

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

#: The splash line of OpenROAD 26Q4-1310-g98c6045c72, exactly as a real
#: run's retained ``openroad-logs/<id>/stdout.log`` opens (trailing space
#: included; captured 2026-12-21).
BANNER = "OpenROAD 26Q4-1310-g98c6045c72 "

(UNRESOLVED,) = pnr_warnings.engine_version_warning(None)


def _timed_out_probe(cmd, **kwargs):
    raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout", 5.0))


def _floorplan_request(tmp_path, monkeypatch, **overrides) -> str:
    overrides.setdefault("target_stage", "floorplan")
    return _setup_success_env(tmp_path, monkeypatch, **overrides)


def _patch(
    monkeypatch, *, banner: str | None, probe: Callable | None = None
) -> list[list[str]]:
    """Layer the engine's ``banner`` (``None`` for a banner-less run) onto the
    stubbed OpenROAD's script stdout, and route ``openroad -version`` to
    ``probe`` -- the stub's own answer when ``None``. Call after the stub is
    installed. Returns every argv the probe received."""
    base = place_and_route.subprocess.run
    probes: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["openroad", "-version"]:
            probes.append(cmd)
            return probe(cmd, **kwargs) if probe is not None else base(cmd, **kwargs)
        completed = base(cmd, **kwargs)
        if banner is not None and str(cmd[-1]).endswith(".tcl"):
            return fake_completed(
                f"{banner}\n{completed.stdout}",
                completed.returncode,
                completed.stderr,
            )
        return completed

    patch_openroad_run(monkeypatch, fake_run)
    return probes


def test_stage_banner_names_the_engine_when_the_probe_would_time_out(
    tmp_path, monkeypatch
):
    request_path = _floorplan_request(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    probes = _patch(monkeypatch, banner=BANNER, probe=_timed_out_probe)

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    assert report["engine_version"] == "26Q4-1310-g98c6045c72"
    # The banner is the engine's own claim about its build: once a stage
    # log carries it, the slow probe is not launched at all.
    assert probes == []
    assert UNRESOLVED not in report["warnings"]


def test_route_banner_survives_a_probe_that_cannot_launch(tmp_path, monkeypatch):
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    def vanished(cmd, **kwargs):
        raise FileNotFoundError("no such file: openroad")

    _patch(monkeypatch, banner=BANNER, probe=vanished)

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    assert report["engine_version"] == "26Q4-1310-g98c6045c72"
    assert UNRESOLVED not in report["warnings"]


def test_timed_out_probe_without_a_banner_warns_and_the_route_still_succeeds(
    tmp_path, monkeypatch, capsys
):
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    probes = _patch(monkeypatch, banner=None, probe=_timed_out_probe)

    assert main(["place-and-route", request_path, "--format", "json"]) == 0

    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert report["status"] == "ok"
    assert report["engine_version"] is None
    # Appended after every other producer's entries, which are untouched.
    assert report["warnings"][-1] == UNRESOLVED
    assert probes == [["openroad", "-version"]]
    assert captured.err.splitlines()[-1] == (
        f"klt place-and-route: warning: {UNRESOLVED}"
    )


def test_probe_still_resolves_a_banner_less_run_without_a_warning(
    tmp_path, monkeypatch
):
    request_path = _floorplan_request(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch, version="27Q1-001-gfeedface")
    probes = _patch(monkeypatch, banner=None)

    report = run_place_and_route(request_path)

    assert report["engine_version"] == "27Q1-001-gfeedface"
    assert probes == [["openroad", "-version"]]
    assert UNRESOLVED not in report["warnings"]


def test_version_warning_follows_the_other_producers(tmp_path, monkeypatch):
    request_path = _floorplan_request(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    monkeypatch.setattr(
        place_and_route, "_response_warnings", lambda *a, **k: ["no tapcells placed"]
    )
    _patch(monkeypatch, banner=None, probe=_timed_out_probe)

    report = run_place_and_route(request_path)

    assert report["warnings"] == ["no tapcells placed", UNRESOLVED]


@pytest.mark.parametrize(
    "lead",
    [
        pytest.param("[INFO] wrapper: starting container\n", id="banner-not-first"),
        pytest.param("OpenROAD\n", id="banner-without-a-version-token"),
    ],
)
def test_only_the_engines_own_opening_line_names_its_build(tmp_path, monkeypatch, lead):
    """A banner-shaped line that is not the engine's own opening line -- one
    behind a wrapper's preamble, or an ``OpenROAD`` with no token -- is an
    echoed mention: it resolves nothing, so no version is invented."""
    request_path = _floorplan_request(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _patch(monkeypatch, banner=f"{lead}{BANNER}", probe=_timed_out_probe)

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    assert report["engine_version"] is None
    assert report["warnings"][-1] == UNRESOLVED


def _resumable_request(tmp_path, monkeypatch) -> str:
    (tmp_path / ".git").mkdir(exist_ok=True)
    return _floorplan_request(tmp_path, monkeypatch, outputs={"dir": "artifacts"})


def test_resume_recovers_the_version_from_the_retained_stage_logs(
    tmp_path, monkeypatch
):
    request_path = _resumable_request(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _patch(monkeypatch, banner=BANNER, probe=_timed_out_probe)
    first = run_place_and_route(request_path)

    # The resumed run launches no stage, so the only evidence is the log the
    # first run retained -- still enough, with the probe still timing out.
    _stub_openroad_success(monkeypatch)
    probes = _patch(monkeypatch, banner=BANNER, probe=_timed_out_probe)
    resumed = run_place_and_route(request_path, resume=True)

    assert resumed["resume"] == {"resumed_stages": ["floorplan"]}
    assert resumed["engine_version"] == first["engine_version"]
    assert resumed["engine_version"] == "26Q4-1310-g98c6045c72"
    assert probes == []


def test_resume_falls_back_to_the_probe_once_the_retained_logs_are_gone(
    tmp_path, monkeypatch
):
    request_path = _resumable_request(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _patch(monkeypatch, banner=BANNER, probe=_timed_out_probe)
    first = run_place_and_route(request_path)
    shutil.rmtree(tmp_path / "artifacts" / "openroad-logs")

    _stub_openroad_success(monkeypatch, version="27Q1-001-gfeedface")
    probes = _patch(monkeypatch, banner=BANNER)
    resumed = run_place_and_route(request_path, resume=True)

    assert resumed["resume"] == {"resumed_stages": ["floorplan"]}
    assert resumed["engine_version"] == "27Q1-001-gfeedface"
    assert probes == [["openroad", "-version"]]
    assert first["engine_version"] == "26Q4-1310-g98c6045c72"


def test_resume_with_neither_logs_nor_probe_warns_instead_of_guessing(
    tmp_path, monkeypatch
):
    request_path = _resumable_request(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _patch(monkeypatch, banner=BANNER, probe=_timed_out_probe)
    run_place_and_route(request_path)
    shutil.rmtree(tmp_path / "artifacts" / "openroad-logs")

    _stub_openroad_success(monkeypatch)
    _patch(monkeypatch, banner=BANNER, probe=_timed_out_probe)
    resumed = run_place_and_route(request_path, resume=True)

    assert resumed["engine_version"] is None
    assert resumed["warnings"][-1] == UNRESOLVED


def test_rebuild_corners_aggregate_takes_a_units_version_and_launches_no_probe(
    tmp_path, monkeypatch
):
    request_path = _setup_corners(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch, stages=("floorplan",))
    probes = _patch(monkeypatch, banner=BANNER, probe=_timed_out_probe)

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    assert report["engine_version"] == "26Q4-1310-g98c6045c72"
    assert "warnings" not in report
    assert [run["engine_version"] for run in report["corner_runs"]] == [
        "26Q4-1310-g98c6045c72"
    ] * len(CORNERS)
    assert probes == []


def test_rebuild_corners_aggregate_warns_when_no_unit_resolved_a_version(
    tmp_path, monkeypatch, capsys
):
    request_path = _setup_corners(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch, stages=("floorplan",))
    _patch(monkeypatch, banner=None, probe=_timed_out_probe)

    assert main(["place-and-route", request_path, "--format", "json"]) == 0

    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert report["status"] == "ok"
    assert report["engine_version"] is None
    assert report["warnings"] == [UNRESOLVED]
    lines = captured.err.splitlines()
    assert lines.count(f"klt place-and-route: warning: {UNRESOLVED}") == 1
    for run in report["corner_runs"]:
        assert run["engine_version"] is None
        assert run["warnings"][-1] == UNRESOLVED
        assert f"klt place-and-route: warning: [{run['corner']}] {UNRESOLVED}" in lines


def test_rebuild_corners_aggregate_probes_when_every_unit_failed(tmp_path, monkeypatch):
    request_path = _setup_corners(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch, stages=("floorplan",))
    for corner in CORNERS:
        _fail_corner(monkeypatch, corner)
    probes = _patch(monkeypatch, banner=None, probe=_timed_out_probe)

    report = run_place_and_route(request_path)

    assert report["status"] == "failed"
    assert report["failed_corners"] == list(CORNERS)
    assert report["engine_version"] is None
    assert report["warnings"] == [UNRESOLVED]
    assert probes == [["openroad", "-version"]]


def test_banner_lookup_skips_missing_and_unreadable_logs(tmp_path):
    """A transcript that was not retained or cannot be opened contributes
    nothing; the lookup moves on to the next invocation's log rather than
    failing the run, and accepts the splash on either stream."""

    def retained(invocation_id: str, **streams: str) -> dict:
        directory = tmp_path / "openroad-logs" / invocation_id
        directory.mkdir(parents=True)
        for stream, text in streams.items():
            (directory / f"{stream}.log").write_text(text)
        return {"invocation_id": invocation_id}

    (tmp_path / "openroad-logs" / "gone").mkdir(parents=True)  # nothing retained
    locked = retained("locked", stdout=BANNER)
    os.chmod(tmp_path / "openroad-logs" / "locked", 0o000)
    try:
        version = pnr_warnings.engine_banner_version(
            [
                {},
                {"invocation_id": "gone"},
                locked,
                retained("quiet", stdout="[INFO ORD-0030] Using 16 thread(s).\n"),
                retained("stderr", stdout="", stderr=BANNER),
            ],
            str(tmp_path),
        )
    finally:
        os.chmod(tmp_path / "openroad-logs" / "locked", 0o700)

    assert version == "26Q4-1310-g98c6045c72"
