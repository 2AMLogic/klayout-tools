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
    (aggregate_warning,) = report["warnings"]
    assert aggregate_warning == (
        "engine version unresolved: engine_version is null because the corner "
        f"units do not name one common OpenROAD build (unresolved: "
        f"{', '.join(CORNERS)}); this report does not name a single engine build"
    )
    lines = captured.err.splitlines()
    assert lines.count(f"klt place-and-route: warning: {aggregate_warning}") == 1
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


def _retained(root, invocation_id: str, script_name: str | None = None, **streams):
    """A record whose retained ``openroad-logs/<invocation_id>/`` holds
    ``streams`` (``str`` written as text, ``bytes`` raw)."""
    directory = root / "openroad-logs" / invocation_id
    directory.mkdir(parents=True)
    for stream, content in streams.items():
        path = directory / f"{stream}.log"
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content)
    record = {"invocation_id": invocation_id}
    if script_name is not None:
        record["script_name"] = script_name
    return record


def test_banner_lookup_skips_missing_and_unreadable_logs(tmp_path):
    """A transcript that was not retained or cannot be opened contributes
    nothing; the lookup moves on to the next invocation's log rather than
    failing the run, and accepts the splash on either stream."""
    (tmp_path / "openroad-logs" / "gone").mkdir(parents=True)  # nothing retained
    locked = _retained(tmp_path, "locked", stdout=f"{BANNER}\n")
    os.chmod(tmp_path / "openroad-logs" / "locked", 0o000)
    try:
        builds = pnr_warnings.engine_banner_builds(
            [
                {},
                {"invocation_id": "gone"},
                locked,
                _retained(
                    tmp_path, "quiet", stdout="[INFO ORD-0030] Using 16 thread(s).\n"
                ),
                _retained(tmp_path, "stderr", stdout="", stderr=f"{BANNER}\n"),
            ],
            str(tmp_path),
        )
    finally:
        os.chmod(tmp_path / "openroad-logs" / "locked", 0o700)

    assert builds == [("stderr", "26Q4-1310-g98c6045c72")]


def test_banner_lookup_rejects_an_undecodable_banner_line(tmp_path):
    """The log's head is read as bytes and the banner line decoded strictly,
    the way the ``openroad -version`` probe refuses undecodable output: a
    build string never carries replacement characters. Bytes that are not
    UTF-8 *after* a clean banner line do not hide it."""
    builds = pnr_warnings.engine_banner_builds(
        [
            _retained(tmp_path, "bad", stdout=b"OpenROAD 26Q3\xff\xfe-2056\n[INFO]\n"),
            _retained(
                tmp_path,
                "good",
                stdout=f"{BANNER}\n".encode() + b"[INFO] \xff\xfe binary tail\n",
            ),
        ],
        str(tmp_path),
    )

    assert builds == [("good", "26Q4-1310-g98c6045c72")]


#: Two real OpenROAD builds a resumed run can span (``openroad/orfs:latest``
#: moves between an interrupted run and its ``--resume``).
OLD_BUILD, NEW_BUILD = "26Q3-1510-g6cb3f2b704", "26Q3-2056-g41a28926b9"


@pytest.mark.parametrize(
    "order",
    [
        pytest.param((OLD_BUILD, NEW_BUILD), id="old-first"),
        pytest.param((NEW_BUILD, OLD_BUILD), id="new-first"),
    ],
)
def test_logs_naming_two_builds_report_null_and_name_both(tmp_path, monkeypatch, order):
    """Neither the first nor the last log wins: a run whose stage logs name
    two builds has no single engine, so ``engine_version`` is ``None`` and
    the warning names every build with the invocations it ran. The probe
    is not consulted -- it would only name a third claim."""
    monkeypatch.setattr(pnr_warnings, "openroad_version", _no_probe)
    first, second = order
    records = [
        _retained(
            tmp_path, "a", "pnr_gcd_floorplan.tcl", stdout=f"OpenROAD {first} \n"
        ),
        _retained(tmp_path, "b", "pnr_gcd_place.tcl", stdout=f"OpenROAD {second} \n"),
        _retained(tmp_path, "c", "pnr_gcd_cts.tcl", stdout=f"OpenROAD {second} \n"),
        _retained(tmp_path, "d", "pnr_gcd_route.tcl", stdout="no banner\n"),
    ]

    version, warnings = pnr_warnings.resolve_engine_version(records, str(tmp_path))

    assert version is None
    assert warnings == [
        "engine version mixed: engine_version is null because this run's retained "
        f"stage logs name more than one OpenROAD build ({first}: "
        f"pnr_gcd_floorplan.tcl; {second}: pnr_gcd_place.tcl, pnr_gcd_cts.tcl), "
        "as a --resume across an engine upgrade does; this report does not name "
        "a single engine build"
    ]


def test_logs_that_agree_name_their_build_without_a_probe(tmp_path, monkeypatch):
    monkeypatch.setattr(pnr_warnings, "openroad_version", _no_probe)
    records = [
        _retained(tmp_path, name, stdout=f"OpenROAD {NEW_BUILD} \n[INFO]\n")
        for name in ("a", "b", "c")
    ]

    assert pnr_warnings.resolve_engine_version(records, str(tmp_path)) == (
        NEW_BUILD,
        [],
    )


def _no_probe(*args, **kwargs):
    raise AssertionError("openroad -version must not be probed here")


def test_resume_across_an_engine_upgrade_reports_no_single_build(tmp_path, monkeypatch):
    """The Judge's reproduction (PR #10188): ``floorplan`` runs on one build,
    then a ``--resume`` to ``place`` runs on a newer one. The report must
    not name the interrupted run's build -- nor the newer one -- as the
    engine of a run that used both."""
    request_path = _resumable_request(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _patch(monkeypatch, banner=f"OpenROAD {OLD_BUILD}", probe=_timed_out_probe)
    assert run_place_and_route(request_path)["engine_version"] == OLD_BUILD

    request = json.loads(open(request_path, encoding="utf-8").read())
    request["target_stage"] = "place"
    with open(request_path, "w", encoding="utf-8") as handle:
        json.dump(request, handle)
    _stub_openroad_success(monkeypatch)
    probes = _patch(monkeypatch, banner=f"OpenROAD {NEW_BUILD}", probe=_timed_out_probe)
    resumed = run_place_and_route(request_path, resume=True)

    assert resumed["resume"] == {"resumed_stages": ["floorplan"]}
    assert resumed["stage_reached"] == "place"
    assert resumed["engine_version"] is None
    assert probes == []
    mixed = resumed["warnings"][-1]
    assert mixed.startswith("engine version mixed: ")
    assert f"({OLD_BUILD}: pnr_" in mixed and "_floorplan.tcl; " in mixed
    assert f"; {NEW_BUILD}: pnr_" in mixed and "_place.tcl" in mixed
    assert UNRESOLVED not in resumed["warnings"]


@pytest.mark.parametrize(
    ("versions", "expected"),
    [
        pytest.param([NEW_BUILD, NEW_BUILD], NEW_BUILD, id="agree"),
        pytest.param([OLD_BUILD, NEW_BUILD], None, id="disagree"),
        pytest.param([NEW_BUILD, OLD_BUILD], None, id="disagree-reversed"),
        pytest.param([NEW_BUILD, None], None, id="one-unit-unresolved"),
    ],
)
def test_aggregate_names_a_build_only_when_every_unit_names_it(
    monkeypatch, versions, expected
):
    """No corner's build stands in for the aggregate when the units differ:
    neither the first unit nor the last wins, and a unit left ``null``
    (unresolved or itself mixed) is not papered over by its siblings. A
    failed unit with no report has no say."""
    monkeypatch.setattr(pnr_warnings, "openroad_version", _no_probe)
    runs = [
        {"corner": f"c{index}", "engine_version": version}
        for index, version in enumerate(versions)
    ]
    runs.append({"corner": "broken", "status": "failed"})

    fields = pnr_warnings.aggregate_engine_version(runs)

    assert fields["engine_version"] == expected
    if expected is not None:
        assert "warnings" not in fields
    else:
        (warning,) = fields["warnings"]
        for index, version in enumerate(versions):
            assert f"c{index}" in warning and (version or "unresolved") in warning
        assert "broken" not in warning
