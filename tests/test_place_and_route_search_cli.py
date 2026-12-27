"""``request.utilization_search`` (issue #11291): the CLI surface of the
density-frontier search -- JSON and text envelopes, exit codes, the refused
flag combinations, ``--check`` against a search report and ``portable_paths``.
"""

from __future__ import annotations

import json

import pytest

from helpers.place_and_route_search_fakes import _setup, _stub_search_openroad
from klayout_tools.cli import main
from klayout_tools.place_and_route import (
    PlaceAndRouteError,
    check_place_and_route_report,
    run_place_and_route,
)
from test_place_and_route import _write

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def test_cli_emits_json(tmp_path, monkeypatch, capsys):
    request_path = _setup(
        tmp_path, monkeypatch, {"min_pct": 30, "max_pct": 50, "step_pct": 10}
    )
    _stub_search_openroad(monkeypatch, route_fail_at=frozenset({50.0}))

    assert main(["place-and-route", request_path, "--format", "json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "ok"
    assert payload["utilization_search"]["winner"]["trial"] == "ar0_u40"


def test_cli_text_rendering(tmp_path, monkeypatch, capsys):
    request_path = _setup(
        tmp_path, monkeypatch, {"min_pct": 30, "max_pct": 50, "step_pct": 10}
    )
    _stub_search_openroad(monkeypatch, route_fail_at=frozenset({50.0}))

    assert main(["place-and-route", request_path, "--format", "text"]) == 0
    text = capsys.readouterr().out

    assert "status: ok" in text
    assert "utilization_search: 30..50% step 10" in text
    assert "[2] ar=1 50%: fail" in text
    assert "winner: ar0_u40 (aspect ratio 1, requested 40%" in text
    assert (
        "next denser grid point: evaluated at 50%, first failed gate: route_completed"
        in text
    )
    assert "stopped: grid_exhausted" in text


def test_no_winner_exit_code_is_one(tmp_path, monkeypatch, capsys):
    request_path = _setup(
        tmp_path, monkeypatch, {"min_pct": 30, "max_pct": 50, "step_pct": 10}
    )
    _stub_search_openroad(monkeypatch, route_fail_at=frozenset({30.0, 40.0, 50.0}))

    assert main(["place-and-route", request_path, "--format", "text"]) == 1
    text = capsys.readouterr().out
    assert "status: failed" in text
    assert "winner: none" in text


def test_resume_rerun_and_batch_are_refused(tmp_path, monkeypatch):
    request_path = _setup(
        tmp_path, monkeypatch, {"min_pct": 30, "max_pct": 40, "step_pct": 10}
    )
    _stub_search_openroad(monkeypatch)

    with pytest.raises(
        PlaceAndRouteError, match="--resume and --rerun are not supported"
    ):
        run_place_and_route(request_path, resume=True)
    with pytest.raises(
        PlaceAndRouteError, match="--resume and --rerun are not supported"
    ):
        run_place_and_route(request_path, reuse_outputs_dir=True)
    with pytest.raises(
        PlaceAndRouteError, match="not supported with the batch backend"
    ):
        run_place_and_route(request_path, backend="batch")


def test_cheap_check_reads_the_winner_provenance(tmp_path, monkeypatch):
    request_path = _setup(
        tmp_path, monkeypatch, {"min_pct": 30, "max_pct": 50, "step_pct": 10}
    )
    _stub_search_openroad(monkeypatch)

    report = run_place_and_route(request_path)
    report_path = _write(tmp_path / "report.json", json.dumps(report))

    result = check_place_and_route_report(report_path, request_path)

    assert result["status"] == "match"


def test_portable_paths_rewrite_trial_directories(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    request_path = _setup(
        tmp_path,
        monkeypatch,
        {"min_pct": 30, "max_pct": 50, "step_pct": 10},
        portable_paths=True,
    )
    _stub_search_openroad(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["utilization_search"]["report_dir"] == {
        "path": ".klt/place-and-route",
        "scope": "repo",
    }
    assert report["utilization_search"]["trials"][0]["output_dir"]["path"].endswith(
        ".klt/place-and-route/trials/ar0_u30"
    )
    assert str(tmp_path) not in json.dumps(report)
