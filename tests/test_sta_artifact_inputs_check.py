"""``klt sta --check`` / ``--rerun`` and ``klt signoff`` on a request whose
inputs are named by ``artifact:<key>`` URI (issue #10185).

Split from ``test_sta_artifact_inputs.py`` to keep both files under the
per-file size ratchet; the store and engine helpers are imported from it.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import signoff
from klayout_tools.post_route_sta import run_sta
from klayout_tools.signoff_artifact import ArtifactUnavailable
from test_artifact_store import _sha
from test_artifact_store import broker as broker
from test_post_route_sta import (
    _LIVE_ONLY,
    _propagated_constraints,
    _setup_success_env,
    _spef_text,
    _stub_openroad_success,
    _write_clock_fixtures,
    _write_request,
)
from test_signoff_artifact_citation import _store, _write_manifest
from test_sta_artifact_inputs import (
    DEF,
    SPEF,
    _cli_error,
    _fetches,
    _forbid_engine,
    _put,
    _stored,
    _uri,
)
from test_sta_check_rerun import _commit_report, _verify

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def _commit_stored_run(fake, tmp_path, monkeypatch, capsys) -> tuple[str, str]:
    request = _setup_success_env(
        tmp_path, monkeypatch, spef=_put(fake, SPEF), **{"def": _put(fake, DEF)}
    )
    _stub_openroad_success(monkeypatch, spef_check=(1, 1, 1, 1))
    return request, _commit_report(tmp_path, capsys, request)


def test_check_matches_and_keeps_nothing(broker, tmp_path, monkeypatch, capsys):
    request, report = _commit_stored_run(broker, tmp_path, monkeypatch, capsys)
    scratch = tmp_path / ".klt"
    before = sorted(str(path) for path in scratch.rglob("*"))
    copies = tmp_path / "check-tmp"
    copies.mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(copies))
    fetched = _fetches(broker)
    _forbid_engine(monkeypatch)

    code, out = _verify(capsys, request, report)

    assert code == 0 and out["status"] == "match"
    by_field = {check["field"]: check for check in out["checks"]}
    assert by_field["provenance.input.content_hash"]["actual"] == "sha256:" + _sha(DEF)
    assert by_field["spef_content_hash"]["actual"] == "sha256:" + _sha(SPEF)
    # Both objects were fetched again to be hashed, and the copies are gone.
    assert _fetches(broker) == fetched + 2
    assert list(copies.iterdir()) == []
    assert sorted(str(path) for path in scratch.rglob("*")) == before


def test_check_reports_a_request_repointed_at_other_bytes(
    broker, tmp_path, monkeypatch, capsys
):
    request, report = _commit_stored_run(broker, tmp_path, monkeypatch, capsys)
    document = json.loads(Path(request).read_text(encoding="utf-8"))
    document["spef"] = _put(broker, _spef_text("reset").encode())
    Path(request).write_text(json.dumps(document), encoding="utf-8")
    _forbid_engine(monkeypatch)

    code, out = _verify(capsys, request, report)

    assert code == 3 and out["status"] == "drifted"
    # The request itself was edited too, so its digest (#11143) moved as well.
    assert [c["field"] for c in out["checks"] if not c["match"]] == [
        "spef_content_hash",
        "provenance.request_sha256",
    ]


def test_check_fails_when_the_object_cannot_be_verified(
    broker, tmp_path, monkeypatch, capsys
):
    request, report = _commit_stored_run(broker, tmp_path, monkeypatch, capsys)
    broker.corrupt = True
    _forbid_engine(monkeypatch)

    message = _cli_error(capsys, request, "--check", report)

    assert message.startswith("request.def: cannot use artifact:")
    assert "(hash_mismatch)" in message


def test_rerun_matches(broker, tmp_path, monkeypatch, capsys):
    request, report = _commit_stored_run(broker, tmp_path, monkeypatch, capsys)

    code, out = _verify(capsys, request, report, "--rerun")

    assert code == 0 and out["status"] == "match", out.get("drift")
    assert out["fresh"]["def_path"] == _stored(_uri(DEF))
    assert out["fresh"]["spef_path"] == _stored(_uri(SPEF))


# --------------------------------------------------------------------------- #
# The report's URI identity is one `klt signoff` can re-hash
# --------------------------------------------------------------------------- #


def test_signoff_rehashes_the_stored_input_an_sta_report_names(
    broker, tmp_path, monkeypatch
):
    """``def_path`` of ``{"path": "artifact:<key>", "scope": "repo"}`` is the
    input-path shape ``klt signoff --artifact-manifest`` resolves: the object
    is fetched again and its digest compared with the report's own."""
    uri, entry = _store(broker, DEF)
    request = _setup_success_env(tmp_path, monkeypatch, **{"def": uri})
    _stub_openroad_success(monkeypatch)
    report = run_sta(request)
    recorded = report["provenance"]["input"]["content_hash"]
    evidence = tmp_path / "sta.json"
    evidence.write_text(json.dumps(report), encoding="utf-8")

    def verified() -> bool | None:
        with signoff.artifact_resolution([_write_manifest(tmp_path, entry)]):
            return signoff._verify_input_artifact(
                "sta", report, {"file": "sta.json"}, recorded, str(evidence)
            )

    assert report["def_path"] == _stored(uri)
    assert verified() is True
    # The verdict comes from the stored bytes, not from the report's own word.
    broker.corrupt = True
    with pytest.raises(ArtifactUnavailable):
        verified()


# --------------------------------------------------------------------------- #
# Live engine: OpenROAD reads the fetched copies
# --------------------------------------------------------------------------- #


@_LIVE_ONLY
def test_live_engine_times_stored_inputs_like_the_same_bytes_by_path(broker, tmp_path):
    """Engine integration: the real ``read_def`` / ``read_spef`` take the
    digest-named copies from the scratch directory, and the analysis is the
    one the same bytes give when the request names them by path."""

    def run(directory: Path, design: str, spef: str) -> dict:
        directory.mkdir()
        request = {
            "def": design,
            "spef": spef,
            "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
            "constraints": _propagated_constraints(propagated_clock=True),
        }
        return run_sta(
            _write_request(directory / "request.json", request), pdk_variant="sky130A"
        )

    paths = _write_clock_fixtures(tmp_path)
    design, spef = paths["buffered.def"], paths["buffered.spef"]
    by_path = run(tmp_path / "by-path", design, spef)
    def_uri = _put(broker, Path(design).read_bytes())
    spef_uri = _put(broker, Path(spef).read_bytes())

    by_uri = run(tmp_path / "by-uri", def_uri, spef_uri)

    assert by_uri["def_path"] == _stored(def_uri)
    assert by_uri["spef_path"] == _stored(spef_uri)
    assert by_uri["timing_status"] == "constrained"
    # The two request documents name their inputs differently, so their
    # digests differ (#11143); the rest of the provenance block does not.
    assert by_uri["provenance"].pop("request_sha256") != by_path["provenance"].pop(
        "request_sha256"
    )
    # Same bytes, same analysis: only the two input identities differ, plus
    # the per-invocation log record no two runs share.
    differing = {key for key in by_path if by_uri[key] != by_path[key]}
    assert differing == {"def_path", "spef_path", "engine_log"}
