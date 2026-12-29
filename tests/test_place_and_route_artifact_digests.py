"""Output-artifact digests on ``klt place-and-route`` reports (issue #11872):
the routed ODB a flow run ends on, the files ``--eco`` writes, and the binding
of an ECO input to the run that produced it. Stubbed OpenROAD throughout.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import pytest

from klayout_tools.place_and_route import (
    rerun_place_and_route_report,
    run_place_and_route,
)
from klayout_tools.place_and_route_eco import run_eco
from test_place_and_route import (
    _setup_success_env,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
)
from test_place_and_route_eco_run import _eco_env, _stub_engine
from test_place_and_route_resume import _record_stage_runs

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def _sha256(path: str | Path) -> str:
    return "sha256:" + hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _route_env(tmp_path, monkeypatch, **overrides) -> str:
    (tmp_path / ".git").mkdir(parents=True, exist_ok=True)
    request_path = _setup_success_env(tmp_path, monkeypatch, **overrides)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    return request_path


def test_route_report_names_and_hashes_the_routed_odb(tmp_path, monkeypatch):
    report = run_place_and_route(_route_env(tmp_path, monkeypatch))

    odb = tmp_path / ".klt" / "place-and-route" / "gcd_route.odb"
    assert report["odb_path"] == str(odb)
    assert report["odb_content_hash"] == _sha256(odb)


@pytest.mark.parametrize("target_stage", ["floorplan", "place", "cts"])
def test_run_stopping_before_route_reports_no_routed_odb(
    tmp_path, monkeypatch, target_stage
):
    request_path = _route_env(tmp_path, monkeypatch, target_stage=target_stage)
    # A routed database left by an earlier run is not this run's output.
    stale = tmp_path / ".klt" / "place-and-route" / "gcd_route.odb"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"stale")

    report = run_place_and_route(request_path)

    assert report["odb_path"] is None
    assert report["odb_content_hash"] is None


def test_resume_hashes_the_retained_route_checkpoint(tmp_path, monkeypatch):
    request_path = _route_env(tmp_path, monkeypatch, outputs={"dir": "artifacts"})
    run_place_and_route(request_path)
    odb = tmp_path / "artifacts" / "gcd_route.odb"
    # Bytes no stage would write, so the digest can only come from this file.
    odb.write_bytes(b"retained checkpoint")

    ran = _record_stage_runs(monkeypatch)
    resumed = run_place_and_route(request_path, resume=True)

    assert ran == []
    assert "route" in resumed["resume"]["resumed_stages"]
    assert resumed["odb_path"] == str(odb)
    assert resumed["odb_content_hash"] == _sha256(odb)


def test_eco_input_hash_matches_the_producing_route_report(tmp_path, monkeypatch):
    producer_dir = tmp_path / "producer"
    producer_dir.mkdir()
    producer = run_place_and_route(_route_env(producer_dir, monkeypatch))

    request, eco = _eco_env(tmp_path, monkeypatch)
    # A byte-identical copy of the produced database is the ECO input.
    shutil.copyfile(producer["odb_path"], tmp_path / "top_route.odb")
    _stub_engine(monkeypatch, tmp_path)
    consumer = run_eco(request, eco)

    assert consumer["eco"]["input"]["content_hash"] == producer["odb_content_hash"]


def test_eco_report_hashes_the_files_it_wrote(tmp_path, monkeypatch):
    request, eco = _eco_env(tmp_path, monkeypatch)
    _stub_engine(monkeypatch, tmp_path)
    report = run_eco(request, eco)

    assert report["def_content_hash"] == _sha256(report["def_path"])
    assert report["odb_content_hash"] == _sha256(report["odb_path"])
    assert report["def_content_hash"] != report["odb_content_hash"]


def test_portable_route_report_keeps_the_same_digest(tmp_path, monkeypatch):
    plain = run_place_and_route(_route_env(tmp_path, monkeypatch))
    portable = run_place_and_route(
        _route_env(tmp_path, monkeypatch, portable_paths=True)
    )

    assert portable["odb_path"] == {
        "path": ".klt/place-and-route/gcd_route.odb",
        "scope": "repo",
    }
    assert portable["odb_content_hash"] == plain["odb_content_hash"]


def test_portable_eco_report_keeps_the_same_digests(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    request, eco = _eco_env(tmp_path, monkeypatch)
    _stub_engine(monkeypatch, tmp_path)
    plain = run_eco(request, eco)
    document = json.loads(Path(request).read_text(encoding="utf-8"))
    Path(request).write_text(
        json.dumps({**document, "portable_paths": True}), encoding="utf-8"
    )
    portable = run_eco(request, eco)

    assert portable["def_path"] == {
        "path": ".klt/place-and-route/top_eco.def",
        "scope": "repo",
    }
    for key in ("odb_content_hash", "def_content_hash"):
        assert portable[key] == plain[key]


def test_rerun_does_not_drift_on_the_odb_digest_or_directory(tmp_path, monkeypatch):
    """The database is compared by file name, like every output artifact: a
    scrubbed directory or another run's bytes are not drift, a different or
    missing database is."""
    request_path = _route_env(tmp_path, monkeypatch)
    committed = run_place_and_route(request_path)
    committed["odb_path"] = "elsewhere/gcd_route.odb"
    committed["odb_content_hash"] = "sha256:" + "0" * 64
    report_path = tmp_path / "committed.json"
    report_path.write_text(json.dumps(committed), encoding="utf-8")

    assert rerun_place_and_route_report(str(report_path), request_path)["drift"] == []

    committed["odb_path"] = None
    report_path.write_text(json.dumps(committed), encoding="utf-8")
    result = rerun_place_and_route_report(str(report_path), request_path)
    assert [entry["field"] for entry in result["drift"]] == ["odb_path"]
