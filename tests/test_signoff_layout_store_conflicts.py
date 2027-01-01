"""Conflicting evidence for a layout must withhold item 2 across citation forms."""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools import artifact_objects as store
from klayout_tools import signoff_artifact
from klayout_tools.artifact_test_store import StoreServer
from klayout_tools.signoff import input_set_digest
from test_artifact_store import _put, _sha
from test_artifact_store import broker as broker
from test_artifact_verify import _entry
from test_signoff import DRC_CLEAN_ENVELOPE
from test_signoff_attest_item2 import _write_gds
from test_signoff_input_index_basis import _git, _git_checkout
from test_signoff_layout_store import (
    ATTEST,
    BLOCK,
    ENV,
    GRADE,
    LIVE,
    MANIFEST,
    REPORT,
    STREAM,
    VERIFY,
    _block,
    _cli,
    _commit,
    _forbid_store,
    _item,
    _read,
    _refused,
    _write,
)
from test_signoff_layout_store import layout as layout
from test_signoff_layout_stream import _on_stream, _row


def test_signoff_rejects_a_test_store_report_even_with_store_mode(
    tmp_path, monkeypatch, capsys, broker
):
    repo = _git_checkout(tmp_path)
    monkeypatch.chdir(repo)
    STREAM.parent.mkdir()
    _write_gds(STREAM)
    _cli(capsys, [*ATTEST, "-o", str(ENV)])
    with StoreServer(str(tmp_path / "store")) as server:
        args = ["--name", str(STREAM), "--broker", server.broker_url]
        code, put = _put(STREAM, MANIFEST, capsys, *args)
        assert code == 0
        marked = _cli(capsys, [*VERIFY, "--broker", server.broker_url])

    # The ordinary broker verifies the very same layout and manifest.
    broker.objects[put["objects"][0]["key"]] = STREAM.read_bytes()
    ordinary = _cli(capsys, VERIFY)
    assert ordinary["mode"] == "store" and "test_store" not in ordinary
    assert marked == {**ordinary, "mode": "test_store", "test_store": True}
    _write(BLOCK, _block())
    _write(REPORT, marked)
    _commit(repo)
    STREAM.unlink()
    _forbid_store(monkeypatch)

    _refused(_item())
    _write(REPORT, {**marked, "mode": "store"})
    _refused(_item())
    _write(REPORT, ordinary)
    item = _item()
    assert item["status"] == "met"
    assert item["citation"]["content_hash_basis"] == "artifact_verification"


def test_prior_layout_verification_cannot_replace_an_unavailable_attestation(layout):
    STREAM.unlink()
    block = _block()
    assert _item(block)["citation"]["content_hash_basis"] == "artifact_verification"

    # The committed report verifies the layout. The grader still needs the
    # attestation itself to compare the block's pin with the attested digest.
    spec = block["evidence"]["2"]
    data = ENV.read_bytes()
    spec["file"] = _entry(_sha(data), len(data))["uri"]
    item = _item(block)
    _refused(item)
    assert item["reason"] == "artifact_unavailable"
    assert item["detail"]["artifact"] == spec["file"]
    assert item["detail"]["expected_content_hash"] == spec["content_hash"]
    assert item["detail"]["content_hash_pin"] == "unverifiable"


def test_selected_verification_binds_only_the_named_layout(layout, monkeypatch, capsys):
    """Two names share the same bytes and store key. Only one is attested."""
    STREAM.unlink()
    manifest = _read(MANIFEST)
    entry = manifest["entries"][0]
    manifest["entries"].append({**entry, "name": "copy.gds"})
    _write(MANIFEST, manifest)
    monkeypatch.setattr(store, "resolve_broker", lambda _: layout)

    def grade(name):
        report = _cli(capsys, ["artifact", "verify", f"{MANIFEST}#{name}"])
        _write(REPORT, report)
        return _item()

    _refused(grade("copy.gds"))
    item = grade(STREAM)
    assert item["status"] == "met", item
    assert item["citation"]["input_verified"] is None


@pytest.mark.parametrize("name", ["layout/top.gds", "./layout//top.gds"])
def test_offline_binding_checks_every_supplied_manifest(layout, name):
    STREAM.unlink()
    other = Path("other.json")
    entry = _read(MANIFEST)["entries"][0]
    _write(other, {"schema_version": 1, "entries": [{**entry, "name": name}]})
    # Supplying just the other manifest must neither request a fetch nor
    # invalidate an agreeing observation. The fixture forbids broker calls.
    assert _item(None, str(other))["citation"]["input_verified"] is None
    conflict = {**_entry("0" * 64, 1), "name": name}
    _write(other, {"schema_version": 1, "entries": [conflict]})
    item = _item(None, str(other))
    _refused(item)
    assert "conflicting layout entries" in item["detail"]["problem"]
    # Check all manifests before a requested live fetch as well.
    _refused(_item(None, str(other), str(MANIFEST)))


def _input_block(shape):
    entry = _read(MANIFEST)["entries"][0]
    uri, digest = entry["uri"], "sha256:" + entry["sha256"]
    envelope = _read(ENV)
    binding = envelope["provenance"]["input"]
    if shape == "drc":
        envelope = {**_on_stream(DRC_CLEAN_ENVELOPE, digest), "file": uri}
    elif shape == "scalar":
        binding["path"]["path"] = uri
    else:
        path = str(STREAM) if shape == "local_member" else uri
        member = {"path": {"path": path, "scope": "repo"}, "content_hash": digest}
        if shape == "tagged":
            member["role"] = "stream"
        del binding["path"]
        binding.update(paths=[member], content_hash=input_set_digest([(path, digest)]))
    _write(ENV, envelope)
    block = _block()
    spec = block["evidence"]["2"]
    del spec["artifact_manifest"], spec["artifact_verification"]
    return block


def test_explicit_uri_also_checks_the_block_manifest(layout, monkeypatch):
    monkeypatch.setattr(signoff_artifact, "resolve_broker", lambda _: layout)
    block = _input_block("scalar")
    block["evidence"]["2"]["artifact_manifest"] = "other.json"
    conflict = {**_entry("0" * 64, 1), "name": str(STREAM)}
    _write(Path("other.json"), {"schema_version": 1, "entries": [conflict]})
    item = _item(block, str(MANIFEST))
    _refused(item)
    assert "conflicting layout entries" in item["detail"]["problem"]


def _watch_stream(monkeypatch, *, deny=False):
    """Observe or fail open after isfile succeeds, even under a root test runner."""
    original = open
    reads = []

    def counted(path, *args, **kwargs):
        if isinstance(path, (str, Path)) and Path(path).absolute() == STREAM.absolute():
            reads.append(path)
            if deny:
                raise PermissionError("cannot read layout")
        return original(path, *args, **kwargs)

    monkeypatch.setattr("builtins.open", counted)
    return reads


def test_named_tracked_layout_is_hashed_only_once(layout, monkeypatch):
    _git(".", "add", str(STREAM))
    reads = _watch_stream(monkeypatch)
    assert _item()["citation"]["input_verified"] is True
    assert len(reads) == 1


@pytest.mark.parametrize("role", ["stream", "input"])
def test_only_stream_members_participate_in_layout_conflicts(layout, monkeypatch, role):
    monkeypatch.setattr(signoff_artifact, "resolve_broker", lambda _: layout)
    block = _input_block("tagged")
    manifest = _read(MANIFEST)
    data = b"another stored member"
    digest = _sha(data)
    layout.objects[digest] = data
    other = {**_entry(digest, len(data)), "name": "second.gds"}
    manifest["entries"].append(other)
    _write(MANIFEST, manifest)
    envelope = _read(ENV)
    binding = envelope["provenance"]["input"]
    binding["paths"].append(
        {"role": role, "path": other["uri"], "content_hash": "sha256:" + digest}
    )
    pin = input_set_digest((e["uri"], e["sha256"]) for e in manifest["entries"])
    binding["content_hash"] = block["evidence"]["2"]["content_hash"] = pin
    _write(ENV, envelope)
    Path("second.gds").write_bytes(b"different")
    _git(".", "add", "second.gds")
    item = _item(block, str(MANIFEST))
    if role == "stream":
        _refused(item)
        assert item["detail"]["artifact"] == other["uri"]
    else:
        assert item["status"] == "met"


@pytest.mark.parametrize("shape", ["scalar", "drc", "set", "tagged"])
@pytest.mark.parametrize("name", ["layout/top.gds", "./layout/top.gds"])
def test_live_layout_conflict_independent_of_shape_and_spelling(
    layout, monkeypatch, shape, name
):
    monkeypatch.setattr(signoff_artifact, "resolve_broker", lambda _: layout)
    manifest = _read(MANIFEST)
    manifest["entries"][0]["name"] = name
    _write(MANIFEST, manifest)
    block = _input_block(shape)
    _git(".", "add", str(STREAM))
    assert _item(block, str(MANIFEST))["citation"]["input_verified"] is True
    STREAM.write_bytes(b"conflicting layout")
    item = _item(block, str(MANIFEST))
    _refused(item)
    assert "conflicting tracked layout" in item["detail"]["problem"]


@pytest.mark.parametrize("shape", ["scalar", "named", "local_member"])
def test_unreadable_tracked_layout_preserves_cli_report(
    layout, monkeypatch, capsys, shape
):
    monkeypatch.setattr(signoff_artifact, "resolve_broker", lambda _: layout)
    if shape != "named":
        _write(BLOCK, _input_block(shape))
    _git(".", "add", str(STREAM))
    _watch_stream(monkeypatch, deny=True)
    report = _cli(capsys, [*GRADE, *LIVE], code=3)
    item = _row(report, 2)
    _refused(item)
    if shape == "local_member":
        assert item["reason"] == "unverifiable_provenance"
        assert (
            item["detail"]["artifact_binding"]["members"][0]["reason"] == "unreadable"
        )
    else:
        assert item["reason"] == "artifact_unavailable"
        assert "cannot read layout" in item["detail"]["problem"]
    assert _row(report, 3)["reason"] == "no_evidence"


@pytest.mark.parametrize("uri_input", [False, True])
def test_live_rehash_and_integrity_failure_override_history(
    layout, monkeypatch, capsys, uri_input
):
    if uri_input:
        envelope = _read(ENV)
        envelope["provenance"]["input"]["path"]["path"] = _read(MANIFEST)["entries"][0][
            "uri"
        ]
        _write(ENV, envelope)
    STREAM.unlink()
    monkeypatch.setattr(signoff_artifact, "resolve_broker", lambda _: layout)
    citation = _row(_cli(capsys, [*GRADE, *LIVE], code=3), 2)["citation"]
    assert citation["input_verified"] is True
    assert citation["artifact_binding"]["input_verified"] is True
    assert "artifact_verification" not in citation
    layout.objects[next(iter(layout.objects))] = b"corrupt"
    item = _row(_cli(capsys, [*GRADE, *LIVE], code=3), 2)
    assert item["reason"] == "artifact_unavailable"
    assert "hash_mismatch" in item["detail"]["problem"]
    assert "expected_content_hash" not in item["detail"]
    assert "content_hash_pin" not in item["detail"]


@pytest.mark.parametrize("fault", ["duplicate", "across_manifests"])
def test_existing_live_uri_refuses_conflicts(layout, monkeypatch, fault):
    manifest = _read(MANIFEST)
    block = _input_block("scalar")
    monkeypatch.setattr(signoff_artifact, "resolve_broker", lambda _: layout)
    manifests = [str(MANIFEST)]
    assert _item(block, *manifests)["status"] == "met"
    other = {**_entry("0" * 64, 1), "name": str(STREAM)}
    if fault == "duplicate":
        manifest["entries"].append(other)
        _write(MANIFEST, manifest)
    else:
        _write(Path("other.json"), {"schema_version": 1, "entries": [other]})
        manifests.append("other.json")
    assert _item(block, *manifests)["reason"] == "artifact_unavailable"
