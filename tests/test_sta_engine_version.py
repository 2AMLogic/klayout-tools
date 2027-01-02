"""``klt sta``'s ``engine_version`` resolution (issue #12595).

Reuses ``test_post_route_sta``'s fake PDK install and stubbed OpenROAD,
layering the engine's ``OpenROAD <version>`` banner onto the stub's session
output, so no real engine runs. The one-shot ``openroad -version`` probe is
made to fail deterministically -- a raised ``TimeoutExpired``, never a loaded
host or a Docker install -- and a run that resolves nothing must say so in
``warnings`` instead of reporting a silently null version.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import post_route_sta
from klayout_tools import post_route_sta_engine_version as engine_version
from klayout_tools.cli import main
from klayout_tools.post_route_sta import run_sta
from test_post_route_sta import (
    _setup_matrix_env,
    _setup_multi_corner_env,
    _setup_success_env,
    _stub_openroad_matrix,
    _stub_openroad_multi_corner,
    _stub_openroad_success,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

#: The build of the report in the issue, and the banner its corner logs open
#: with.
BUILD = "26Q3-1510-g6cb3f2b704"
BANNER = f"OpenROAD {BUILD}"
OTHER_BUILD = "26Q4-1310-g98c6045c72"
OTHER_BANNER = f"OpenROAD {OTHER_BUILD}"

#: What the stubs' own ``openroad -version`` answers.
PROBED_BUILD = "26Q3-771-gdeadbeef"

UNRESOLVED = engine_version.UNRESOLVED_WARNING

SHAPES = ("single", "corners")


def _timed_out_probe(cmd, **kwargs):
    raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout", 5.0))


def _other_build_probe(cmd, **kwargs):
    return fake_completed(stdout=f"{OTHER_BUILD} \n")


def _setup(tmp_path, monkeypatch, shape: str) -> str:
    """A request of ``shape`` with its stubbed engine installed: no banner,
    and a probe answering :data:`PROBED_BUILD`."""
    if shape == "single":
        request_path = _setup_success_env(tmp_path, monkeypatch)
        _stub_openroad_success(monkeypatch)
    else:
        request_path = _setup_multi_corner_env(tmp_path, monkeypatch)
        _stub_openroad_multi_corner(monkeypatch)
    return request_path


def _patch(
    monkeypatch,
    *,
    banner: str | None | Callable[[str], str | None],
    probe: Callable | None = None,
) -> list[list[str]]:
    """Layer the engine's ``banner`` (``None`` for a banner-less session) onto
    the stubbed OpenROAD's session stdout, and route ``openroad -version`` to
    ``probe`` -- the stub's own answer when ``None``. A callable ``banner``
    is given the session's script name and answers for that session. Call
    after the stub is installed. Returns every argv the probe received."""
    base = post_route_sta.subprocess.run
    probes: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["openroad", "-version"]:
            probes.append(cmd)
            return probe(cmd, **kwargs) if probe is not None else base(cmd, **kwargs)
        completed = base(cmd, **kwargs)
        if not str(cmd[-1]).endswith(".tcl"):
            return completed
        line = banner(Path(cmd[-1]).name) if callable(banner) else banner
        if line is None:
            return completed
        return fake_completed(
            f"{line}\n{completed.stdout}", completed.returncode, completed.stderr
        )

    patch_openroad_run(monkeypatch, fake_run)
    return probes


def _by_corner(banners: dict[str, str | None]) -> Callable[[str], str | None]:
    """A per-session banner, keyed by a substring of the session's script
    name (``sta_<input>__<corner>[__<interconnect>].tcl``)."""

    def banner(script_name: str) -> str | None:
        (line,) = {
            banners[key]
            for key in banners
            if f"__{key}." in script_name or f"__{key}__" in script_name
        }
        return line

    return banner


@pytest.mark.parametrize("shape", SHAPES)
def test_session_banner_names_the_engine_when_the_probe_would_time_out(
    tmp_path, monkeypatch, shape
):
    request_path = _setup(tmp_path, monkeypatch, shape)
    probes = _patch(monkeypatch, banner=BANNER, probe=_timed_out_probe)

    report = run_sta(request_path)

    assert report["status"] == "ok"
    assert report["engine_version"] == BUILD
    # The banner is the engine's own claim about its build: once the
    # sessions carry it, the slow probe is not launched at all.
    assert probes == []
    assert "warnings" not in report
    assert report["schema_version"] == 2


@pytest.mark.parametrize("shape", SHAPES)
def test_session_banner_wins_over_a_probe_naming_another_build(
    tmp_path, monkeypatch, shape
):
    request_path = _setup(tmp_path, monkeypatch, shape)
    probes = _patch(monkeypatch, banner=BANNER, probe=_other_build_probe)

    report = run_sta(request_path)

    assert report["engine_version"] == BUILD
    assert probes == []
    assert "warnings" not in report


@pytest.mark.parametrize("shape", SHAPES)
def test_probe_still_resolves_a_banner_less_run_without_a_warning(
    tmp_path, monkeypatch, shape
):
    request_path = _setup(tmp_path, monkeypatch, shape)
    probes = _patch(monkeypatch, banner=None)

    report = run_sta(request_path)

    assert report["engine_version"] == PROBED_BUILD
    assert probes == [["openroad", "-version"]]
    assert "warnings" not in report


@pytest.mark.parametrize("shape", SHAPES)
def test_timed_out_probe_without_a_banner_warns_and_the_run_still_succeeds(
    tmp_path, monkeypatch, capsys, shape
):
    request_path = _setup(tmp_path, monkeypatch, shape)
    probes = _patch(monkeypatch, banner=None, probe=_timed_out_probe)

    assert main(["sta", request_path, "--format", "json"]) == 0

    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "ok"
    assert report["engine_version"] is None
    assert report["warnings"] == [UNRESOLVED]
    assert probes == [["openroad", "-version"]]
    assert report["schema_version"] == 2


def test_a_banner_below_the_first_line_is_not_the_sessions_build(tmp_path, monkeypatch):
    request_path = _setup(tmp_path, monkeypatch, "single")
    # An `OpenROAD <token>` line the script echoed, not the engine's splash.
    _patch(monkeypatch, banner=f"[INFO] reading\n{BANNER}", probe=_timed_out_probe)

    report = run_sta(request_path)

    assert report["engine_version"] is None
    assert report["warnings"] == [UNRESOLVED]


def test_corners_naming_different_builds_report_no_version(tmp_path, monkeypatch):
    request_path = _setup(tmp_path, monkeypatch, "corners")
    probes = _patch(
        monkeypatch,
        banner=_by_corner({"tt_025C_1v80": BANNER, "ss_100C_1v60": OTHER_BANNER}),
    )

    report = run_sta(request_path)

    assert report["status"] == "ok"
    assert report["engine_version"] is None
    # No single build is true of the run, and the probe cannot make one so.
    assert probes == []
    assert report["warnings"] == [
        "engine version mixed: engine_version is null because this run's "
        "corner sessions name more than one OpenROAD build "
        f"({BUILD}: tt_025C_1v80; {OTHER_BUILD}: ss_100C_1v60); this report "
        "does not name a single engine build"
    ]
    assert [entry["corner"] for entry in report["corners"]] == [
        "tt_025C_1v80",
        "ss_100C_1v60",
    ]


def test_one_corners_banner_resolves_a_run_whose_other_corner_printed_none(
    tmp_path, monkeypatch
):
    request_path = _setup(tmp_path, monkeypatch, "corners")
    probes = _patch(
        monkeypatch,
        banner=_by_corner({"tt_025C_1v80": None, "ss_100C_1v60": BANNER}),
        probe=_timed_out_probe,
    )

    report = run_sta(request_path)

    assert report["engine_version"] == BUILD
    assert probes == []
    assert "warnings" not in report


def test_mixed_builds_name_the_interconnect_corner_and_banner_less_sessions(
    tmp_path, monkeypatch
):
    request_path = _setup_matrix_env(
        tmp_path, monkeypatch, {"min": "min.spef", "max": "max.spef"}
    )
    _stub_openroad_matrix(monkeypatch)
    _patch(
        monkeypatch,
        banner=_by_corner(
            {
                "tt_025C_1v80__min": BANNER,
                "tt_025C_1v80__max": BANNER,
                "ss_100C_1v60__min": OTHER_BANNER,
                "ss_100C_1v60__max": None,
            }
        ),
        probe=_timed_out_probe,
    )

    report = run_sta(request_path)

    assert report["engine_version"] is None
    (warning,) = report["warnings"]
    # Each session is labelled as `--check` labels its `corners[]` entry.
    assert (
        f"({BUILD}: tt_025C_1v80,min, tt_025C_1v80,max; "
        f"{OTHER_BUILD}: ss_100C_1v60,min; no banner: ss_100C_1v60,max)"
    ) in warning


@pytest.mark.parametrize("shape", SHAPES)
def test_text_output_shows_the_warning(tmp_path, monkeypatch, capsys, shape):
    request_path = _setup(tmp_path, monkeypatch, shape)
    _patch(monkeypatch, banner=None, probe=_timed_out_probe)

    assert main(["sta", request_path, "--format", "text"]) == 0

    lines = capsys.readouterr().out.splitlines()
    assert lines[:3] == ["engine: openroad", "status: ok", f"warning: {UNRESOLVED}"]


@pytest.mark.parametrize("shape", SHAPES)
def test_text_output_of_a_resolved_run_has_no_warning(
    tmp_path, monkeypatch, capsys, shape
):
    request_path = _setup(tmp_path, monkeypatch, shape)
    _patch(monkeypatch, banner=BANNER, probe=_timed_out_probe)

    assert main(["sta", request_path, "--format", "text"]) == 0

    out = capsys.readouterr().out
    assert out.splitlines()[:3] == [f"engine: openroad {BUILD}", "status: ok", ""]
    assert "warning:" not in out


def _commit_report(tmp_path, capsys, request_path: str) -> str:
    assert main(["sta", request_path, "--format", "json"]) == 0
    path = tmp_path / "committed.json"
    path.write_text(capsys.readouterr().out, encoding="utf-8")
    return str(path)


def _rerun(capsys, request_path: str, report_path: str) -> tuple[int, dict]:
    code = main(
        ["sta", request_path, "--check", report_path, "--rerun", "--format", "json"]
    )
    return code, json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("shape", SHAPES)
def test_rerun_of_a_report_committed_before_the_field_existed_still_matches(
    tmp_path, monkeypatch, capsys, shape
):
    # A banner-less run with a working probe is a report as every build
    # before this change wrote it: the probe's version, and no `warnings`.
    request_path = _setup(tmp_path, monkeypatch, shape)
    report_path = _commit_report(tmp_path, capsys, request_path)
    committed = json.loads(Path(report_path).read_text(encoding="utf-8"))
    assert committed["engine_version"] == PROBED_BUILD
    assert "warnings" not in committed

    # The fresh run resolves its version from the banner instead.
    _patch(monkeypatch, banner=BANNER, probe=_timed_out_probe)
    code, out = _rerun(capsys, request_path, report_path)

    assert code == 0
    assert out["status"] == "match"
    assert out["drift"] == []
    assert out["fresh"]["engine_version"] == BUILD
    assert "warnings" not in out["fresh"]


def test_rerun_that_cannot_name_its_engine_reports_the_warning_as_drift(
    tmp_path, monkeypatch, capsys
):
    request_path = _setup(tmp_path, monkeypatch, "single")
    report_path = _commit_report(tmp_path, capsys, request_path)

    _patch(monkeypatch, banner=None, probe=_timed_out_probe)
    code, out = _rerun(capsys, request_path, report_path)

    assert code == 3
    assert out["status"] == "drifted"
    # `engine_version` itself is excluded from the diff; `warnings` is not.
    assert out["drift"] == [
        {"field": "warnings", "committed": None, "fresh": [UNRESOLVED]}
    ]


def test_resolve_with_no_sessions_falls_back_to_the_probe(monkeypatch):
    monkeypatch.setattr(engine_version, "openroad_version", lambda: PROBED_BUILD)

    assert engine_version.resolve([]) == (PROBED_BUILD, {})
