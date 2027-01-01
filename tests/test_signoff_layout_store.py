"""Store-backed item 2, from real stream checks through a fresh Git clone (#12439)."""

from __future__ import annotations

import json
import socket
from pathlib import Path

import pytest

from klayout_tools import artifact_objects as store
from klayout_tools import signoff_artifact
from klayout_tools.cli import main
from klayout_tools.signoff import artifact_resolution, build_tier_report
from klayout_tools.signoff_attest_stream import build_stream_attestation
from test_artifact_store import _key, _put, _sha
from test_artifact_store import broker as broker
from test_artifact_verify import FakeClient, _entry
from test_signoff_attest_item2 import _PASS, _hash, _write_gds
from test_signoff_attest_item2_inputs import _inv
from test_signoff_input_index_basis import _git, _git_checkout
from test_signoff_layout_stream import _physical, _row

STREAM = Path("layout/top.gds")
ENV = Path("item2.json")
MANIFEST = Path("storage.json")
REPORT = Path("verify.json")
BLOCK = Path("block.json")
ATTEST = ["signoff", "--attest", "2", "--input", str(STREAM)]
VERIFY = ["artifact", "verify", str(MANIFEST)]
GRADE = ["signoff", "--manifest", str(BLOCK)]
LIVE = ["--artifact-manifest", str(MANIFEST)]


def _read(path):
    return json.loads(path.read_text())


def _write(path, data):
    path.write_text(json.dumps(data))


def _cli(capsys, args, code=0):
    result = main([*args, "--format", "json"])
    out, err = capsys.readouterr()
    assert result == code, (out, err)
    return json.loads(out)


def _block():
    return {
        "block": "demo",
        "kind": "analog",
        "evidence": {
            "2": {
                "file": str(ENV),
                "content_hash": _hash(_read(ENV)),
                "artifact_manifest": str(MANIFEST),
                "artifact_verification": str(REPORT),
            }
        },
    }


def _commit(root):
    _git(root, "add", str(ENV), str(MANIFEST), str(REPORT), str(BLOCK))
    _git(root, "commit", "-qm", "layout evidence")


def _forbid_store(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("offline grading attempted a broker or network call")

    monkeypatch.delenv(store.ENV_BROKER, raising=False)
    monkeypatch.setattr(signoff_artifact, "resolve_broker", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)


def test_cli_round_trip_in_clean_checkout(tmp_path, monkeypatch, capsys, broker):
    repo = _git_checkout(tmp_path)
    monkeypatch.chdir(repo)
    STREAM.parent.mkdir()
    _write_gds(STREAM)
    assert _put(STREAM, MANIFEST, capsys, "--name", str(STREAM))[0] == 0
    report = _cli(capsys, VERIFY)
    entry = _read(MANIFEST)["entries"][0]
    assert report["mode"] == "store"
    assert report["entries"][0]["uri"] == entry["uri"]
    _write(REPORT, report)
    _cli(capsys, [*ATTEST, "-o", str(ENV)])
    check = [*ATTEST, "--check", str(ENV)]
    assert _cli(capsys, check)["status"] == "match"
    _write(BLOCK, _block())
    _commit(repo)
    _write_gds(STREAM, empty=True)
    drift = _cli(capsys, check, code=3)
    assert drift["status"] == "drifted"
    assert drift["fresh"]["status"] == "fail"

    clone = tmp_path / "clean"
    _git(tmp_path, "clone", "-q", str(repo), str(clone))
    monkeypatch.chdir(clone)
    assert not STREAM.exists()
    _forbid_store(monkeypatch)
    # The other ten items have no evidence, so the whole tier exits 3.
    first = _cli(capsys, GRADE, code=3)
    assert _cli(capsys, GRADE, code=3) == first
    item = _row(first, 2)
    assert item["status"] == "met", item
    citation = item["citation"]
    assert citation["input_verified"] is None
    assert citation["artifact_binding"]["input_verified"] is None
    assert citation["content_hash_basis"] == "artifact_verification"
    assert citation["artifact_verification"] == {
        "mode": "store",
        "manifest": str(MANIFEST),
        "report": str(REPORT),
        "name": str(STREAM),
        "uri": entry["uri"],
        "size": entry["size"],
        "sha256": entry["sha256"],
        "status": "ok",
        "layout_read": False,
    }
    assert main([*GRADE, "--format", "text"]) == 3
    text = capsys.readouterr().out
    assert "prior store verification verify.json recorded ok" in text
    assert entry["uri"] in text and "did not read the layout" in text


@pytest.fixture
def layout(tmp_path, monkeypatch):
    """Tracked evidence, untracked stream, and the fake store that verified it."""
    repo = _git_checkout(tmp_path)
    monkeypatch.chdir(repo)
    STREAM.parent.mkdir()
    _write_gds(STREAM)
    _write(ENV, build_stream_attestation(str(STREAM)))
    data = STREAM.read_bytes()
    digest = _sha(data)
    entry = {**_entry(digest, len(data)), "name": str(STREAM)}
    _write(MANIFEST, {"schema_version": 1, "entries": [entry]})
    client = FakeClient({digest: data})
    _write(
        REPORT,
        {
            "schema_version": 1,
            "manifest": str(MANIFEST),
            **store.verify_manifest(client, str(MANIFEST)),
        },
    )
    _write(BLOCK, _block())
    _commit(repo)
    _forbid_store(monkeypatch)
    return client


def _item(block=None, *manifests):
    with artifact_resolution(manifests):
        return _row(build_tier_report(block or _read(BLOCK)), 2)


def _refused(item):
    assert item["status"] == "unmet", item
    assert item["citation"] is None


@pytest.mark.parametrize("file", [ENV, MANIFEST, REPORT])
@pytest.mark.parametrize("fault", ["missing", "malformed", "untracked", "unreadable"])
def test_requires_readable_tracked_evidence(layout, file, fault):
    if fault == "missing":
        file.unlink()
    elif fault == "malformed":
        file.write_text("{")
    elif fault == "untracked":
        _git(".", "rm", "--cached", str(file))
    else:
        file.unlink()
        file.mkdir()
    _refused(_item())


@pytest.mark.parametrize(
    "fault",
    [
        "missing_pin",
        "wrong_pin",
        "manifest_only",
        "no_manifest",
        "command",
        "claim",
        "member",
    ],
)
def test_block_cannot_supply_its_own_proof(layout, fault):
    block = _block()
    spec = block["evidence"]["2"]
    if fault == "missing_pin":
        del spec["content_hash"]
    elif fault == "wrong_pin":
        spec["content_hash"] = "sha256:" + "0" * 64
    elif fault == "manifest_only":
        del spec["artifact_verification"]
    elif fault == "no_manifest":
        del spec["artifact_manifest"]
    elif fault == "command":
        spec["command"] = ["cat", str(ENV)]
    elif fault == "claim":
        spec["artifact_verification"] = {"mode": "store", "status": "ok"}
    else:
        spec["artifact_member"] = "other.gds"
    _refused(_item(block))


@pytest.mark.parametrize(
    "fault",
    [
        "fail",
        "no_checks",
        "failed_check",
        "missing_check",
        "wrong_digest",
        "wrong_path",
        "wrong_role",
        "wrong_item",
        "bare_pass",
    ],
)
def test_store_report_never_supplies_attestation(layout, fault):
    envelope = _read(ENV)
    checks = envelope["attestation"]["checks"]
    block = envelope["provenance"]["input"]
    if fault == "fail":
        envelope["status"] = "fail"
    elif fault == "no_checks":
        del envelope["attestation"]
    elif fault == "failed_check":
        checks[1]["passed"] = False
    elif fault == "missing_check":
        checks.pop()
    elif fault == "wrong_digest":
        checks[0]["content_hash"] = "sha256:" + "0" * 64
    elif fault == "wrong_path":
        block["path"]["path"] = "other/top.gds"
    elif fault == "wrong_role":
        block["role"] = "netlist"
    elif fault == "wrong_item":
        envelope["t1_item"] = 1
    else:
        envelope = {"kind": "generic", "status": "pass", "schema_version": 1}
    _write(ENV, envelope)
    _refused(_item())


@pytest.mark.parametrize("index", [0, 1, 2])
def test_one_set_of_builtin_stream_checks(layout, index):
    envelope = _read(ENV)
    attestation = envelope["attestation"]
    checks = attestation["checks"]
    duplicate = dict(checks[index])
    if index == 0:
        duplicate["content_hash"] = "sha256:" + "0" * 64
    checks.append(duplicate)
    attestation.update(check_count=len(checks), passed_count=len(checks))
    _write(ENV, envelope)
    _refused(_item())


@pytest.mark.parametrize("dbu", [0.003, 0, True, 5e-324, 1e30])
def test_passed_flag_cannot_override_grid_check(layout, dbu):
    envelope = _read(ENV)
    envelope["attestation"]["checks"][2]["dbu"] = dbu
    _write(ENV, envelope)
    _refused(_item())


def test_declared_audit_after_stream_checks_is_allowed(layout):
    Path("evidence").mkdir()
    inventory = _inv(Path.cwd(), checks=[_PASS])
    _git(".", "add", inventory)
    envelope = build_stream_attestation(str(STREAM), inventory_path=inventory)
    assert envelope["attestation"]["checks"][3]["role"] == "audit"
    _write(ENV, envelope)
    STREAM.unlink()
    assert _item()["status"] == "met"


@pytest.mark.parametrize(
    "status", ["missing", "hash_mismatch", "size_mismatch", "key_mismatch"]
)
def test_each_non_ok_verification_fails(layout, status):
    report = _read(REPORT)
    report.update(status="failed", failed_count=1)
    report["entries"][0]["status"] = status
    _write(REPORT, report)
    _refused(_item())


@pytest.mark.parametrize(
    "fault",
    [
        "old_report",
        "validation",
        "empty",
        "malformed",
        "wrong_manifest",
        "duplicate",
        "bad_count",
        "bad_summary",
        "missing_uri",
    ],
)
def test_only_exact_completed_store_result_counts(layout, fault):
    report = _read(REPORT)
    row = report["entries"][0]
    if fault == "old_report":
        del report["mode"]
    elif fault == "validation":
        report = _read(MANIFEST)
    elif fault == "empty":
        report.update(entries=[], entry_count=0)
    elif fault == "malformed":
        report["entries"] = ["ok"]
    elif fault == "wrong_manifest":
        report["manifest"] = "other.json"
    elif fault == "duplicate":
        report["entries"].append(row)
        report["entry_count"] += 1
    elif fault == "bad_count":
        report["entry_count"] = True
    elif fault == "bad_summary":
        report["failed_count"] = 1
    else:
        del row["uri"]
    _write(REPORT, report)
    _refused(_item())


@pytest.mark.parametrize(
    "change",
    [
        {"size": 1},
        {"sha256": "0" * 64},
        {"name": "other/top.gds"},
        {"name": "./layout/top.gds"},
        {"uri": "other"},
    ],
)
def test_verification_must_name_this_entry(layout, change):
    report = _read(REPORT)
    row = report["entries"][0]
    if "uri" in change:
        change = {"uri": "artifact:" + _key("other/repo", row["sha256"])}
    row.update(change)
    _write(REPORT, report)
    _refused(_item())


@pytest.mark.parametrize(
    "fault", ["new_key", "new_hash", "new_size", "new_name", "duplicate", "kind"]
)
def test_manifest_changes_at_same_path(layout, fault):
    manifest = _read(MANIFEST)
    entry = manifest["entries"][0]
    if fault == "new_key":
        entry["uri"] = "artifact:" + _key("another/repo", entry["sha256"])
    elif fault == "new_hash":
        entry.update(_entry("0" * 64, entry["size"]), name=str(STREAM))
    elif fault == "new_size":
        entry["size"] += 1
    elif fault == "new_name":
        entry["name"] = "other/top.gds"
    elif fault == "duplicate":
        manifest["entries"].append({**_entry("0" * 64, 1), "name": str(STREAM)})
    else:
        entry["kind"] = "log"
    _write(MANIFEST, manifest)
    _refused(_item())


def test_broker_refusal_before_layout_produces_no_result(layout, monkeypatch, capsys):
    def refused(*args):
        raise store.ArtifactError("refused", "broker_refused")

    monkeypatch.setattr(layout, "presign", refused)
    monkeypatch.setattr(store, "resolve_broker", lambda _: layout)
    assert main([*VERIFY, "--format", "json"]) == 1
    out, err = capsys.readouterr()
    assert not out and json.loads(err)["error"]["code"] == "broker_refused"
    REPORT.write_text(err)
    _refused(_item())


@pytest.mark.parametrize(
    "change",
    [
        None,
        {"size": -1},
        {"size": 0},
        {"size": True},
        {"name": 42},
        {"uri": "local"},
        {"sha256": "a" * 64},
        {"sha256": "invalid"},
    ],
)
def test_invalid_identity_on_unrelated_row_invalidates_report(layout, change):
    report = _read(REPORT)
    row = {"status": "ok", "size": -1}
    if change:
        row = {**report["entries"][0], "name": "another.gds", **change}
    report["entries"].append(row)
    report["entry_count"] += 1
    _write(REPORT, report)
    _refused(_item())


@pytest.mark.parametrize("named", [False, True])
def test_unrelated_missing_entry_does_not_hide_layout_ok(
    layout, monkeypatch, capsys, named
):
    manifest = _read(MANIFEST)
    unrelated = _entry("0" * 64, 1)
    if not named:
        del unrelated["name"]
    manifest["entries"].append(unrelated)
    _write(MANIFEST, manifest)
    monkeypatch.setattr(store, "resolve_broker", lambda _: layout)
    report = _cli(capsys, VERIFY, code=3)
    assert [r["status"] for r in report["entries"]] == ["ok", "missing"]
    _write(REPORT, report)
    assert _item()["status"] == "met"


@pytest.mark.parametrize("present", [False, True])
def test_local_verification_is_not_store_verification(layout, capsys, present):
    manifest = _read(MANIFEST)
    data = ENV.read_bytes()
    manifest["entries"].append({**_entry(_sha(data), len(data)), "name": str(ENV)})
    _write(MANIFEST, manifest)
    if not present:
        STREAM.unlink()
    local = _cli(capsys, [*VERIFY, "--local"])
    assert local["status"] == "ok"
    assert local["entries"][0]["status"] == ("ok" if present else "absent")
    _write(REPORT, local)
    _refused(_item())


def test_no_credit_for_regeneration_rebuild_or_release_asset(layout, capsys):
    digest = _hash(_read(ENV))
    _cli(
        capsys,
        [
            *ATTEST,
            "--generator",
            "make layout",
            "--regenerated-hash",
            digest,
            "-o",
            str(ENV),
        ],
    )
    assert _item()["status"] == "met"
    REPORT.unlink()
    _refused(_item())
    STREAM.rename("release.gds")
    _git(".", "add", "release.gds")
    _refused(_item())


def test_tracked_stream_takes_precedence(layout):
    _git(".", "add", str(STREAM))
    citation = _item()["citation"]
    assert citation["input_verified"] is True
    assert citation["artifact_binding"]["input_verified"] is True
    assert "artifact_verification" not in citation
    STREAM.write_bytes(b"changed")
    assert _item()["reason"] == "stale_evidence"
    STREAM.unlink()
    _refused(_item())


@pytest.mark.parametrize("item", ["3", "4", "11"])
def test_physical_report_must_match(layout, item):
    block = _block()
    for digest, expected in [
        (_hash(_read(ENV)), "met"),
        ("sha256:" + "0" * 64, "unmet"),
    ]:
        block["evidence"][item] = _physical(Path.cwd(), digest, item)
        row = _item(block)
        assert row["status"] == expected, row
        if expected == "unmet":
            assert row["reason"] == "layout_stream_mismatch"
