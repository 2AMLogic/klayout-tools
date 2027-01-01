"""Broker-backed ``klt artifact verify MANIFEST#SELECTOR`` (issue #12452):
one entry of a manifest checked against the store -- ``stat``, then a hashed
``get`` -- with no request for any other entry, so confirming one layout out
of a manifest that lists many costs one download instead of all of them.

Kept out of :mod:`test_artifact_store`, which is at its per-file size ratchet
ceiling (issue #5464); the fake-broker fixture and helpers are that module's.
Every case stores ``b.gds`` before ``a.gds`` so the selected entry is never
the first one listed, and reads ``broker.requests`` to prove which objects
the broker was asked about.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from test_artifact_store import REPO, FakeBroker, _key, _put, _run, _sha
from test_artifact_store import broker as broker

A = b"a-gds-bytes"
B = b"b-gds-bytes"
SAME_SIZE_EDIT = b"A-gds-bytes"  # ``A`` with one byte flipped: same length


def _two_layouts(broker: FakeBroker, tmp_path: Path, capsys) -> Path:
    """Store ``b.gds`` then ``a.gds`` into one manifest (``b.gds`` is listed
    first) and clear the request log of the puts."""
    manifest = tmp_path / "layouts.json"
    for name, data in (("b.gds", B), ("a.gds", A)):
        path = tmp_path / name
        path.write_bytes(data)
        code, payload = _put(path, manifest, capsys, "--name", name)
        assert code == 0, payload
    broker.requests.clear()
    return manifest


def _requests_for(data: bytes) -> list[tuple[str, str, dict[str, Any]]]:
    """The whole exchange for one present, matching object: ``stat``, the
    ``get`` presign, and the download itself."""
    sha = _sha(data)
    body = {"kind": "evidence", "repo": REPO, "sha256": sha}
    return [("POST", "stat", body), ("POST", "get", body), ("GET", _key(REPO, sha), {})]


def _stat_of(data: bytes) -> tuple[str, str, dict[str, Any]]:
    return _requests_for(data)[0]


def _verify_json(ref: str, capsys) -> tuple[int, dict[str, Any], str]:
    code, out, err = _run(["artifact", "verify", ref, "--format", "json"], capsys)
    return code, json.loads(out if code in (0, 3) else err), err


# --------------------------------------------------------------------------
# The selected entry alone
# --------------------------------------------------------------------------


@pytest.mark.parametrize("b_present", [True, False])
@pytest.mark.parametrize("by", ["name", "sha256"])
def test_selected_entry_is_checked_alone(broker, tmp_path, capsys, by, b_present):
    """By name or by sha256, with the other layout present or missing: the
    broker sees ``stat``, ``get`` and one download for ``a.gds`` and nothing
    for ``b.gds``, and the report is about that one entry."""
    manifest = _two_layouts(broker, tmp_path, capsys)
    if not b_present:
        del broker.objects[_key(REPO, _sha(B))]
    selector = "a.gds" if by == "name" else _sha(A)

    code, payload, err = _verify_json(f"{manifest}#{selector}", capsys)

    assert code == 0, err
    assert payload["schema_version"] == 1
    assert payload["manifest"] == str(manifest)
    assert payload["mode"] == "store"
    assert payload["status"] == "ok"
    assert payload["entry_count"] == 1 and payload["failed_count"] == 0
    assert payload["entries"] == [
        {
            "sha256": _sha(A),
            "name": "a.gds",
            "size": len(A),
            "uri": f"artifact:{_key(REPO, _sha(A))}",
            "status": "ok",
        }
    ]
    assert broker.requests == _requests_for(A)


def test_selected_entry_text_counts_one(broker, tmp_path, capsys):
    manifest = _two_layouts(broker, tmp_path, capsys)

    code, out, _ = _run(["artifact", "verify", f"{manifest}#a.gds"], capsys)

    assert code == 0
    assert out == f"ok             {_sha(A)}  a.gds\n{manifest}: ok (0 of 1 failed)\n"


def test_selected_report_is_the_whole_manifest_report_of_one_entry(
    broker, tmp_path, capsys
):
    """Same shape as a plain verify: the selected run's payload equals a plain
    run on a manifest holding that entry alone."""
    manifest = _two_layouts(broker, tmp_path, capsys)
    single = tmp_path / "single.json"
    code, payload = _put(tmp_path / "a.gds", single, capsys, "--name", "a.gds")
    assert code == 0, payload

    _, selected, _ = _verify_json(f"{manifest}#a.gds", capsys)
    _, whole, _ = _verify_json(str(single), capsys)

    assert selected == {**whole, "manifest": str(manifest)}


# --------------------------------------------------------------------------
# Plain MANIFEST is unchanged
# --------------------------------------------------------------------------


def test_plain_manifest_still_checks_every_entry(broker, tmp_path, capsys):
    """The reported gap: ``b.gds`` missing fails the plain run (exit 3) after
    both entries are stat'ed, while selecting ``a.gds`` is exit 0 and never
    asks about ``b.gds``."""
    manifest = _two_layouts(broker, tmp_path, capsys)
    del broker.objects[_key(REPO, _sha(B))]

    code, payload, _ = _verify_json(str(manifest), capsys)

    assert code == 3
    assert payload["status"] == "failed"
    assert payload["entry_count"] == 2 and payload["failed_count"] == 1
    assert [e["status"] for e in payload["entries"]] == ["missing", "ok"]
    assert broker.requests == [_stat_of(B), *_requests_for(A)]

    broker.requests.clear()
    code, payload, _ = _verify_json(f"{manifest}#a.gds", capsys)
    assert code == 0
    assert payload["status"] == "ok"
    assert broker.requests == _requests_for(A)


def test_empty_selector_is_the_whole_manifest(broker, tmp_path, capsys):
    """``MANIFEST#`` selects nothing, as for ``get``: every entry is checked
    and ``manifest`` carries the path without the ``#``."""
    manifest = _two_layouts(broker, tmp_path, capsys)

    code, payload, err = _verify_json(f"{manifest}#", capsys)

    assert code == 0, err
    assert payload["manifest"] == str(manifest)
    assert payload["entry_count"] == 2 and payload["failed_count"] == 0


def test_root_still_requires_local_with_a_selector(broker, tmp_path, capsys):
    manifest = _two_layouts(broker, tmp_path, capsys)

    code, out, err = _run(
        ["artifact", "verify", f"{manifest}#a.gds", "--root", str(tmp_path)],
        capsys,
    )

    assert code == 2
    assert out == ""
    assert broker.requests == []


# --------------------------------------------------------------------------
# The selected entry's verdict is the run's
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("knob", "status"),
    [
        ("missing", "missing"),
        ("size_mismatch", "size_mismatch"),
        ("same_size_content", "hash_mismatch"),
        ("wrong_key", "key_mismatch"),
    ],
)
def test_selected_failure_is_its_own_verdict(broker, tmp_path, capsys, knob, status):
    """A selected entry that is missing or mismatched fails the run on its
    own: exit 3, ``failed``, ``failed_count: 1`` -- and the other entry is
    never consulted, so it cannot change the outcome either way."""
    manifest = _two_layouts(broker, tmp_path, capsys)
    key = _key(REPO, _sha(A))
    if knob == "missing":
        del broker.objects[key]
    elif knob == "size_mismatch":
        broker.objects[key] = A + b"x"
    elif knob == "same_size_content":
        broker.objects[key] = SAME_SIZE_EDIT
    else:
        broker.wrong_key = True

    code, payload, _ = _verify_json(f"{manifest}#a.gds", capsys)

    assert code == 3
    assert payload["mode"] == "store"
    assert payload["status"] == "failed"
    assert payload["entry_count"] == 1 and payload["failed_count"] == 1
    (result,) = payload["entries"]
    assert result["uri"] == f"artifact:{key}"
    assert result["status"] == status
    assert result["sha256"] == _sha(A) and result["name"] == "a.gds"
    downloaded = ("GET", key, {}) in broker.requests
    if knob == "size_mismatch":
        assert not downloaded  # stat's size already disagrees
        assert result["stored_size"] == len(A) + 1
    elif knob == "same_size_content":
        assert downloaded  # the size agreed: only re-hashing catches it
        assert result["observed_sha256"] == _sha(SAME_SIZE_EDIT)
        assert result["observed_size"] == len(A)
    elif knob == "missing":
        assert not downloaded


# --------------------------------------------------------------------------
# Selection semantics match ``get`` and ``verify --local``
# --------------------------------------------------------------------------


def test_repeated_entries_for_one_digest_count_once(broker, tmp_path, capsys):
    """One object stored under two names: every selector form names one
    digest, so one entry is checked and the run is ``ok``."""
    manifest = tmp_path / "copies.json"
    path = tmp_path / "same.bin"
    path.write_bytes(A)
    for name in ("a.gds", "a-copy.gds"):
        code, payload = _put(path, manifest, capsys, "--name", name)
        assert code == 0, payload
    assert len(json.loads(manifest.read_text())["entries"]) == 2

    for selector in ("a.gds", "a-copy.gds", _sha(A)):
        broker.requests.clear()
        code, payload, err = _verify_json(f"{manifest}#{selector}", capsys)
        assert code == 0, (selector, err)
        assert payload["entry_count"] == 1 and payload["status"] == "ok"
        assert payload["entries"][0]["sha256"] == _sha(A)
        assert broker.requests == _requests_for(A)


@pytest.mark.parametrize("selector", ["c.gds", "0" * 64, "a.gd"])
def test_no_match_is_entry_not_found_before_any_request(
    broker, tmp_path, capsys, selector
):
    """A selector naming no entry -- a name, a sha256, a prefix -- fails
    before the broker is asked anything."""
    manifest = _two_layouts(broker, tmp_path, capsys)

    code, out, err = _run(
        ["artifact", "verify", f"{manifest}#{selector}", "--format", "json"], capsys
    )

    assert code == 1
    assert out == ""
    error = json.loads(err)["error"]
    assert error["code"] == "entry_not_found"
    assert selector in error["message"]
    assert broker.requests == []


def test_selector_across_two_digests_is_entry_not_found(broker, tmp_path, capsys):
    """One selector matching entries of different digests -- here the name of
    ``a.gds`` is the sha256 of ``b.gds`` -- names no single object."""
    manifest = tmp_path / "cross.json"
    for name, data in (("b.gds", B), (_sha(B), A)):
        path = tmp_path / f"{name}.bin"
        path.write_bytes(data)
        code, payload = _put(path, manifest, capsys, "--name", name)
        assert code == 0, payload
    broker.requests.clear()

    code, out, err = _run(
        ["artifact", "verify", f"{manifest}#{_sha(B)}", "--format", "json"], capsys
    )

    assert code == 1
    assert out == ""
    error = json.loads(err)["error"]
    assert error["code"] == "entry_not_found"
    assert "2 entries" in error["message"]
    assert broker.requests == []


def test_malformed_entry_anywhere_is_invalid_manifest(broker, tmp_path, capsys):
    """The whole manifest is validated before the entry is selected: a bad
    entry that is not the selected one still refuses the run."""
    manifest = _two_layouts(broker, tmp_path, capsys)
    data = json.loads(manifest.read_text())
    assert data["entries"][0]["name"] == "b.gds"
    data["entries"][0]["size"] = "big"
    manifest.write_text(json.dumps(data))

    code, out, err = _run(
        ["artifact", "verify", f"{manifest}#a.gds", "--format", "json"], capsys
    )

    assert code == 1
    assert out == ""
    error = json.loads(err)["error"]
    assert error["code"] == "invalid_manifest"
    assert error["entry"] == 0
    assert broker.requests == []


def test_broker_refusal_on_the_selected_entry(broker, tmp_path, capsys):
    manifest = _two_layouts(broker, tmp_path, capsys)
    broker.refuse["stat"] = (403, "repo_firewalled", "this repo is firewalled")

    code, out, err = _run(
        ["artifact", "verify", f"{manifest}#a.gds", "--format", "json"], capsys
    )

    assert code == 1
    assert out == ""
    error = json.loads(err)["error"]
    assert error["code"] == "broker_refused"
    assert error["broker_status"] == 403
    assert error["broker_error"] == "repo_firewalled"
    assert broker.requests == [_stat_of(A)]


def test_selected_verify_needs_a_broker(monkeypatch, tmp_path, capsys):
    """As for a plain verify: no broker configured is ``broker_unconfigured``,
    before the manifest is read."""
    monkeypatch.delenv("KLT_ARTIFACT_BROKER", raising=False)

    code, out, err = _run(
        ["artifact", "verify", f"{tmp_path / 'absent.json'}#a.gds", "--format", "json"],
        capsys,
    )

    assert code == 1
    assert out == ""
    assert json.loads(err)["error"]["code"] == "broker_unconfigured"
