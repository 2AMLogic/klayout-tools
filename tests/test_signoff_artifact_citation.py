"""``klt signoff --artifact-manifest``: grading ``artifact:<key>`` citations
(issue #5882) against a fake artifact broker -- no network, no credential."""

from __future__ import annotations

import gzip
import hashlib
import json
import tempfile
from pathlib import Path

import pytest

from klayout_tools import artifact_objects as store
from klayout_tools.signoff import artifact_resolution, build_tier_report
from test_artifact_store import REPO, _key, _sha
from test_artifact_store import broker as broker
from test_signoff import LVS_MATCH_ENVELOPE, _manifest, _write
from test_signoff_input_index_basis import _git, _git_checkout

INPUT_BYTES = b"design source\n"
INPUT_HASH = "sha256:" + hashlib.sha256(INPUT_BYTES).hexdigest()
PRODUCER = {"tool": "klt", "version": "0", "loom.repo": REPO, "commit": "c" * 40}


def _envelope(input_path: object) -> dict:
    return {
        "schema_version": 1,
        "kind": "generic",
        "status": "pass",
        "summary": "audited artifact for T1 item 1",
        "source": "design",
        "t1_item": 1,
        "provenance": {
            "klt_version": "0.5.0",
            "klayout_version": "0.30.10",
            "pdk": None,
            "deck": None,
            "input": {"path": input_path, "content_hash": INPUT_HASH},
        },
    }


def _store(fake, data: bytes) -> tuple[str, dict]:
    sha = _sha(data)
    key = _key(REPO, sha)
    fake.objects[key] = data
    entry = store.build_entry(
        sha256=sha,
        size=len(data),
        kind="evidence",
        producer=PRODUCER,
        uri=f"artifact:{key}",
    )
    return f"artifact:{key}", entry


def _write_manifest(tmp_path: Path, *entries: dict, name="artifacts.json") -> str:
    path = tmp_path / name
    path.write_text(
        json.dumps(
            {"schema_version": store.MANIFEST_SCHEMA_VERSION, "entries": list(entries)}
        )
    )
    return str(path)


def _grade(evidence, tmp_path, *manifests):
    manifest = {"block": "demo", "kind": "analog", "evidence": {"1": evidence}}
    with artifact_resolution(list(manifests)):
        report = build_tier_report(manifest, repo_root=str(tmp_path))
    return next(i for i in report["items"] if i["id"] == 1)


@pytest.fixture
def real_input(tmp_path):
    (tmp_path / "design.txt").write_bytes(INPUT_BYTES)
    return {"path": "design.txt", "scope": "repo"}


def test_stored_envelope_cited_by_uri_is_met(broker, tmp_path, real_input):
    uri, entry = _store(broker, json.dumps(_envelope(real_input)).encode())
    manifest = _write_manifest(tmp_path, entry)

    item = _grade({"file": uri, "content_hash": INPUT_HASH}, tmp_path, manifest)

    assert item["status"] == "met", item
    assert item["citation"]["file"] == uri
    assert item["citation"]["input_verified"] is True


def test_bare_string_uri_is_resolved_and_read(broker, tmp_path, real_input):
    """Item 1 requires a pinned `content_hash`, so the bare form cannot be
    `met` -- but it must be fetched and classified (`unanchored_evidence`),
    not refused as an unreadable literal path."""
    uri, entry = _store(broker, json.dumps(_envelope(real_input)).encode())

    item = _grade(uri, tmp_path, _write_manifest(tmp_path, entry))

    assert item["reason"] == "unanchored_evidence"


def test_gzip_stored_envelope_is_read(broker, tmp_path, real_input):
    uri, entry = _store(
        broker, gzip.compress(json.dumps(_envelope(real_input)).encode())
    )
    item = _grade(
        {"file": uri, "content_hash": INPUT_HASH},
        tmp_path,
        _write_manifest(tmp_path, entry),
    )
    assert item["status"] == "met", item


def test_artifact_input_path_is_rehashed_from_the_store(broker, tmp_path):
    in_uri, in_entry = _store(broker, INPUT_BYTES)
    env_path = tmp_path / "envelope.json"
    env_path.write_text(json.dumps(_envelope({"path": in_uri, "scope": "repo"})))

    item = _grade(
        {"file": str(env_path), "content_hash": INPUT_HASH},
        tmp_path,
        _write_manifest(tmp_path, in_entry),
    )

    assert item["status"] == "met", item
    assert item["citation"]["input_verified"] is True


def test_artifact_input_with_wrong_bytes_is_stale(broker, tmp_path):
    in_uri, in_entry = _store(broker, b"someone edited this\n")
    env_path = tmp_path / "envelope.json"
    env_path.write_text(json.dumps(_envelope({"path": in_uri, "scope": "repo"})))

    item = _grade(
        {"file": str(env_path), "content_hash": INPUT_HASH},
        tmp_path,
        _write_manifest(tmp_path, in_entry),
    )

    assert item["status"] == "unmet"
    assert item["reason"] == "stale_evidence"


def test_real_path_control_is_unchanged(tmp_path, real_input):
    env_path = tmp_path / "envelope.json"
    env_path.write_text(json.dumps(_envelope(real_input)))
    item = _grade({"file": str(env_path), "content_hash": INPUT_HASH}, tmp_path)
    assert item["status"] == "met"
    assert item["citation"]["input_verified"] is True


def _assert_artifact_unmet(item, uri, cause):
    assert item["status"] == "unmet"
    assert item["reason"] == "artifact_unavailable"
    assert item["citation"] is None
    assert item["detail"]["artifact"] == uri
    assert cause in item["detail"]["problem"]
    assert "artifact:" not in item["detail"].get("path", "")


def test_no_manifest_flag_is_artifact_unavailable(tmp_path):
    uri = f"artifact:{_key(REPO, 'a' * 64)}"
    item = _grade({"file": uri, "content_hash": INPUT_HASH}, tmp_path)
    _assert_artifact_unmet(item, uri, "no_manifest")


@pytest.mark.parametrize(
    "problem", ["broker_unconfigured", "no_manifest", "no_entry", None]
)
def test_check_detects_repin_of_stored_evidence(
    broker, tmp_path, real_input, capsys, monkeypatch, problem
):
    from klayout_tools.cli import main

    envelope = {**_envelope(real_input), "status": "fail"}
    uri, entry = _store(broker, json.dumps(envelope).encode())
    args = ["signoff", "--repo-root", str(tmp_path), "--format", "json"]
    if problem:
        monkeypatch.delenv(store.ENV_BROKER)
    if problem != "no_manifest":
        entries = [] if problem == "no_entry" else [entry]
        args.extend(["--artifact-manifest", _write_manifest(tmp_path, *entries)])

    def run(pin, *options):
        evidence = {"1": {"file": uri, "content_hash": pin}}
        block = _write(tmp_path, "block.json", _manifest(evidence=evidence))
        code = main([*args, "--manifest", block, *options])
        return code, json.loads(capsys.readouterr().out)

    code, report = run(INPUT_HASH)
    assert code == 3
    check = ("--check", _write(tmp_path, "report.json", report))
    code, same = run(INPUT_HASH, *check)
    assert (code, same["status"], same["drift"]) == (0, "match", [])

    changed = INPUT_HASH[:-1] + "2"
    code, result = run(changed, *check)
    assert (code, result["status"]) == (3, "drifted")
    original, fresh = report["items"][0], result["fresh"]["items"][0]
    if problem:
        for item, pin in ((original, INPUT_HASH), (fresh, changed)):
            _assert_artifact_unmet(item, uri, problem)
            assert item["detail"]["expected_content_hash"] == pin
            assert item["detail"]["content_hash_pin"] == "unverifiable"
        assert result["drift"] == [
            {
                "field": "items.0.detail.expected_content_hash",
                "committed": INPUT_HASH,
                "fresh": changed,
            }
        ]
    else:
        assert original["reason"] == fresh["reason"] == "check_failed"
        assert original["detail"]["content_hash_pin"] == "verified"
        assert fresh["detail"]["content_hash_pin"] == "stale"
        assert "items.0.detail.content_hash_pin" in [
            d["field"] for d in result["drift"]
        ]

    code, restored = run(INPUT_HASH, *check)
    assert (code, restored["status"], restored["drift"]) == (0, "match", [])


def test_cached_failure_keeps_pins_separate_across_items_and_parts(tmp_path):
    uri = f"artifact:{_key(REPO, 'a' * 64)}"
    first = {"file": uri, "pointer": "/first", "content_hash": INPUT_HASH}
    second = {"file": uri, "content_hash": "sha256:" + "b" * 64}
    lvs = _write(tmp_path, "lvs.json", LVS_MATCH_ENVELOPE)
    evidence = {"1": first, "8": uri, "11": [lvs, second, first]}
    with artifact_resolution([_write_manifest(tmp_path)]):
        report = build_tier_report(_manifest(evidence=evidence))
    items = {item["id"]: item for item in report["items"]}
    for item_id in (1, 8, 11):
        _assert_artifact_unmet(items[item_id], uri, "no_entry")
    assert items[1]["detail"]["expected_content_hash"] == INPUT_HASH
    assert items[1]["detail"]["pointer"] == "/first"
    assert set(items[8]["detail"]) == {"artifact", "problem"}
    assert items[11]["detail"]["expected_content_hash"] == second["content_hash"]
    assert "pointer" not in items[11]["detail"]
    claims = items[11]["detail"]["unverifiable_pins"]
    assert [
        (claim["part_index"], claim.get("pointer"), claim["expected_content_hash"])
        for claim in claims
    ] == [
        (1, None, second["content_hash"]),
        (2, "/first", INPUT_HASH),
    ]


@pytest.mark.parametrize("item_id", [3, 11])
def test_unavailable_list_members_keep_their_own_claims(item_id):
    uri = "artifact:missing"
    members = [uri, {"file": uri, "content_hash": INPUT_HASH}]
    entry = [[member] for member in members] if item_id == 11 else members
    report = build_tier_report(_manifest(evidence={str(item_id): entry}))
    item = next(i for i in report["items"] if i["id"] == item_id)
    _assert_artifact_unmet(item, uri, "no_manifest")
    assert "expected_content_hash" not in item["detail"]
    unpinned, pinned = item["citations_graded"]
    assert "detail" not in unpinned
    assert pinned["content_hash"] is pinned["input_verified"] is None
    assert pinned["detail"]["expected_content_hash"] == INPUT_HASH
    assert pinned["detail"]["content_hash_pin"] == "unverifiable"


def test_unavailable_input_does_not_inherit_the_envelope_pin(tmp_path):
    uri = "artifact:missing"
    path = _write(tmp_path, "envelope.json", _envelope(uri))
    item = _grade({"file": path, "content_hash": INPUT_HASH}, tmp_path)
    _assert_artifact_unmet(item, uri, "no_manifest")
    assert set(item["detail"]) == {"artifact", "problem"}


def test_unavailable_citation_with_spec_rows_does_not_escape(tmp_path):
    """The #5691 spec-row projection re-resolves the citation grading just
    refused. It must read that as "did not resolve" (the row is
    `no_evidence`; the item axis carries the cause), not let
    `ArtifactUnavailable` escape `build_tier_report` as a raw traceback."""
    uri = f"artifact:{_key(REPO, 'a' * 64)}"
    manifest = {
        "block": "demo",
        "kind": "analog",
        "evidence": {"5": {"file": uri, "rows": ["t_dec"]}},
        "spec_rows": {"5": [{"id": "t_dec"}]},
    }

    with artifact_resolution([]):  # no --artifact-manifest given
        report = build_tier_report(manifest, repo_root=str(tmp_path))

    item = next(i for i in report["items"] if i["id"] == 5)
    assert item["status"] == "unmet"
    assert item["reason"] == "artifact_unavailable"
    (row,) = report["spec_rows"]
    assert (row["id"], row["item"], row["state"]) == ("t_dec", 5, "no_evidence")


def test_uri_missing_from_manifest(broker, tmp_path):
    _, other = _store(broker, b"other\n")
    uri = f"artifact:{_key(REPO, 'a' * 64)}"
    item = _grade(uri, tmp_path, _write_manifest(tmp_path, other))
    _assert_artifact_unmet(item, uri, "no_entry")


def test_broker_corruption_is_never_met(broker, tmp_path, real_input):
    uri, entry = _store(broker, json.dumps(_envelope(real_input)).encode())
    broker.corrupt = True
    item = _grade(uri, tmp_path, _write_manifest(tmp_path, entry))
    assert item["status"] == "unmet"
    assert item["reason"] == "artifact_unavailable"


def test_broker_unreachable_is_unmet(monkeypatch, tmp_path, real_input):
    monkeypatch.delenv(store.ENV_BROKER, raising=False)
    data = json.dumps(_envelope(real_input)).encode()
    sha = _sha(data)
    uri = f"artifact:{_key(REPO, sha)}"
    entry = store.build_entry(
        sha256=sha, size=len(data), kind="evidence", producer=PRODUCER, uri=uri
    )
    item = _grade(uri, tmp_path, _write_manifest(tmp_path, entry))
    _assert_artifact_unmet(item, uri, "broker_unconfigured")


def test_key_in_two_manifests_resolves(broker, tmp_path, real_input):
    uri, entry = _store(broker, json.dumps(_envelope(real_input)).encode())
    first = _write_manifest(tmp_path, entry, name="a.json")
    second = _write_manifest(tmp_path, entry, name="b.json")
    assert (
        _grade({"file": uri, "content_hash": INPUT_HASH}, tmp_path, first, second)[
            "status"
        ]
        == "met"
    )


def test_cli_flag_resolves(broker, tmp_path, real_input, capsys):
    from klayout_tools.cli import main

    uri, entry = _store(broker, json.dumps(_envelope(real_input)).encode())
    manifest = tmp_path / "block.json"
    manifest.write_text(
        json.dumps(
            {
                "block": "demo",
                "kind": "analog",
                "evidence": {"1": {"file": uri, "content_hash": INPUT_HASH}},
            }
        )
    )
    main(
        [
            "signoff",
            "--manifest",
            str(manifest),
            "--repo-root",
            str(tmp_path),
            "--artifact-manifest",
            _write_manifest(tmp_path, entry),
            "--format",
            "json",
        ]
    )
    report = json.loads(capsys.readouterr().out)
    item = next(i for i in report["items"] if i["id"] == 1)
    assert item["status"] == "met"


def test_unavailable_compound_citation_identifies_its_own_uri(tmp_path):
    uris = [f"artifact:{_key(REPO, digit * 64)}" for digit in ("a", "b")]
    report = build_tier_report(
        {"block": "demo", "kind": "analog", "evidence": {"1": uris[0], "11": uris[1]}},
        repo_root=str(tmp_path),
    )
    for item_id, uri in zip((1, 11), uris, strict=True):
        item = next(row for row in report["items"] if row["id"] == item_id)
        _assert_artifact_unmet(item, uri, "no_manifest")


def test_unreadable_stored_envelope_reports_its_uri(broker, tmp_path):
    uri, entry = _store(broker, b"invalid JSON")
    item = _grade(uri, tmp_path, _write_manifest(tmp_path, entry))
    assert (item["reason"], item["detail"]) == (
        "unreadable_evidence",
        {"artifact": uri},
    )


def test_fleet_reuses_one_manifest_for_envelope_and_input(
    broker,
    tmp_path,
    capsys,
    monkeypatch,
):
    from klayout_tools import signoff_artifact
    from klayout_tools.cli import main

    input_uri, input_entry = _store(broker, INPUT_BYTES)
    env_uri, env_entry = _store(broker, json.dumps(_envelope(input_uri)).encode())
    manifest = _write_manifest(tmp_path, env_entry, input_entry)
    loads = []
    load_manifest = signoff_artifact.load_manifest

    def counted_load(path):
        loads.append(path)
        return load_manifest(path)

    monkeypatch.setattr(signoff_artifact, "load_manifest", counted_load)
    fleet = tmp_path / "fleet.json"
    fleet.write_text(
        json.dumps(
            {
                "blocks": [
                    {
                        "block": block,
                        "kind": "analog",
                        "evidence": {
                            "1": {"file": env_uri, "content_hash": INPUT_HASH}
                        },
                    }
                    for block in ("one", "two")
                ]
            }
        )
    )
    main(
        [
            "signoff",
            "--fleet",
            str(fleet),
            "--artifact-manifest",
            manifest,
            "--repo-root",
            str(tmp_path),
            "--format",
            "json",
        ]
    )
    blocks = json.loads(capsys.readouterr().out)["blocks"]
    assert [(row["block"], row["t1_met_count"]) for row in blocks] == [
        ("one", 1),
        ("two", 1),
    ]
    assert loads == [manifest]


def test_uri_cited_refusal_reasons_against_the_materialized_evidence_dir(
    broker, tmp_path, monkeypatch
):
    """Issue #9471's refusal `reason`/`hint` are derived from the evidence
    directory *grading* used -- the materialized file's -- not the URI label's:
    `abspath("artifact:...")` lands under the process cwd, so a grader sitting
    in some checkout would resolve a repo root the evidence never implied.

    Graded from inside a checkout that holds an uncommitted `inv.json`, with no
    `--repo-root`, the materialized envelope has no checkout around it: the
    repo-scoped input is `unresolvable_scope` and the remedy is `--repo-root`.
    Following the `git add` hint a mis-derived `untracked` would give changes
    nothing; the root is what turns the citation `met`.
    """
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    # Materialized files go where no checkout surrounds them, whatever TMPDIR is.
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    repo = _git_checkout(tmp_path)
    (repo / "inv.json").write_bytes(INPUT_BYTES)
    uri, entry = _store(
        broker, json.dumps(_envelope({"path": "inv.json", "scope": "repo"})).encode()
    )
    artifacts = _write_manifest(tmp_path, entry)
    manifest = {
        "block": "demo",
        "kind": "analog",
        "evidence": {"1": {"file": uri, "content_hash": INPUT_HASH}},
    }
    monkeypatch.chdir(repo)  # the grader sits in a checkout that does hold inv.json

    def grade(repo_root=None):
        with artifact_resolution([artifacts]):
            report = build_tier_report(manifest, repo_root=repo_root)
        return next(i for i in report["items"] if i["id"] == 1)

    item = grade()
    assert item["reason"] == "unverifiable_provenance"
    (member,) = item["detail"]["artifact_binding"]["members"]
    assert member["reason"] == "unresolvable_scope"
    assert "--repo-root" in item["detail"]["hint"]

    _git(repo, "add", "inv.json")
    _git(repo, "commit", "-qm", "inv")
    (member,) = grade()["detail"]["artifact_binding"]["members"]
    assert member["reason"] == "unresolvable_scope"

    assert grade(repo_root=str(repo))["status"] == "met"
