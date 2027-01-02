"""The test store's ``list`` op, and ``klt artifact verify --presence`` against
it (issue #12599).

The presence check asks the broker which objects it holds, so the packaged
test store answers ``POST .../v1/list`` as the fleet broker does: a repo's
keys and sizes in key order, ``limit`` a page, a ``next`` cursor while more
follow. A consumer can then test its handling of a missing object, a changed
size and a broker without ``list`` with the real client. The server fixture
and request helpers are those of ``test_artifact_test_store_server``; the
consumer's view (``run``, ``stored``) is that of ``test_artifact_test_store``.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

import pytest

from klayout_tools import artifact_test_store as ts
from klayout_tools import artifact_verify as av
from test_artifact_test_store import NOTICE, _faults
from test_artifact_test_store import run as run
from test_artifact_test_store import server as server
from test_artifact_test_store import stored as stored
from test_artifact_test_store_server import DECLARED, _call, _request

REPO = "acme/widgets"
OTHER = "acme/gadgets"
NOT_REHASHED = "contents were not re-hashed"


def _place(server: ts.StoreServer, data: bytes, repo: str = REPO) -> str:
    """Write ``data`` into the store as a test does: a file at its key."""
    key = ts.object_key(repo, hashlib.sha256(data).hexdigest())
    path = Path(server.object_path(key))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return key


def _list(server: ts.StoreServer, **fields: Any) -> tuple[int, dict[str, Any]]:
    return _call(server, "list", {"kind": "evidence", "repo": REPO, **fields})


def _many(server: ts.StoreServer, count: int, repo: str = REPO) -> dict[str, int]:
    """``count`` objects of different sizes; their keys and sizes."""
    sizes = {}
    for index in range(count):
        data = b"x" * (index + 1) + str(index).encode()
        sizes[_place(server, data, repo)] = len(data)
    return sizes


def test_list_names_a_repos_objects_in_key_order(server):
    sizes = _many(server, 5)
    _many(server, 2, OTHER)

    status, answer = _list(server)

    assert status == 200
    assert set(answer) == {"objects"}, "no cursor on the last page"
    assert [obj["key"] for obj in answer["objects"]] == sorted(sizes)
    assert {obj["key"]: obj["size"] for obj in answer["objects"]} == sizes
    assert all(set(obj) == {"key", "size"} for obj in answer["objects"])


def test_list_pages_with_limit_and_cursor(server):
    sizes = _many(server, 7)
    seen: list[str] = []
    cursor: str | None = None
    pages = 0
    while True:
        fields = {"limit": 3, **({"cursor": cursor} if cursor else {})}
        status, answer = _list(server, **fields)
        assert status == 200
        assert len(answer["objects"]) <= 3
        seen += [obj["key"] for obj in answer["objects"]]
        pages += 1
        cursor = answer.get("next")
        if cursor is None:
            break

    assert pages == 3
    assert seen == sorted(sizes)


def test_list_defaults_to_a_hundred_and_allows_a_thousand(server):
    _many(server, ts.DEFAULT_LIST_LIMIT + 5)

    _, default = _list(server)
    _, zero = _list(server, limit=0)
    _, most = _list(server, limit=ts.MAX_LIST_LIMIT)

    assert len(default["objects"]) == ts.DEFAULT_LIST_LIMIT
    assert "next" in default
    assert zero == default, "a limit of 0 is no limit given, as for the fleet broker"
    assert len(most["objects"]) == ts.DEFAULT_LIST_LIMIT + 5
    assert "next" not in most


def test_list_of_a_repo_with_nothing_stored_is_empty(server):
    assert _list(server) == (200, {"objects": []})
    _many(server, 1, OTHER)
    assert _list(server) == (200, {"objects": []})


@pytest.mark.parametrize(
    "fields",
    [
        {"limit": -1},
        {"limit": ts.MAX_LIST_LIMIT + 1},
        {"limit": "10"},
        {"limit": True},
        {"limit": 1.5},
        {"cursor": 7},
        {"cursor": None},
        {"repo": "no-slash"},
        {"repo": None},
        {"kind": "log"},
    ],
)
def test_a_malformed_list_call_is_a_bad_request(server, fields):
    status, answer = _list(server, **fields)

    assert (status, answer["error"]) == (400, "bad_request")


def test_list_needs_no_sha256_and_must_be_declared(server):
    _many(server, 1)
    assert _list(server, sha256="not-a-digest")[0] == 200
    body = json.dumps({"kind": "evidence", "repo": REPO}).encode()
    path = f"{av.TEST_STORE_PATH}/v1/list"

    status, answer = _request(server, "POST", path, body, {})

    assert status == 400
    assert json.loads(answer)["error"] == "test_store_undeclared"
    assert _request(server, "POST", path, body, DECLARED)[0] == 200


def test_list_passes_over_what_is_not_an_object(server):
    """An upload in progress and a stray file are not objects. A name that a
    key could hold must be a regular file, as for ``stat``."""
    key = _place(server, b"kept")
    shard = Path(server.object_path(key)).parent
    (shard / ".upload-0123").write_bytes(b"half")
    (shard.parent / "notes.txt").write_text("a test's own file")
    (shard.parent / "zz").mkdir()
    (shard.parent / "ab").mkdir(exist_ok=True)

    assert _list(server) == (200, {"objects": [{"key": key, "size": 4}]})

    linked = "f" * 64
    os.symlink(server.object_path(key), shard.parent / "ab" / linked)
    status, answer = _list(server)
    assert (status, answer["error"]) == (500, "test_store_bad_object")


def test_faults_apply_to_list(server):
    sizes = _many(server, 2)

    _faults(server, stat_size=1)
    assert {obj["size"] for obj in _list(server)[1]["objects"]} == {1}

    _faults(server, wrong_key=True)
    wrong = ts.object_key(REPO, ts.WRONG_DIGEST)
    assert {obj["key"] for obj in _list(server)[1]["objects"]} == {wrong}
    assert wrong not in sizes

    _faults(server, refuse={"status": 404, "ops": ["list"]})
    status, answer = _list(server)
    assert (status, answer["error"]) == (404, "test_store_fault")
    assert (
        _call(server, "stat", {"kind": "evidence", "repo": REPO, "sha256": "0" * 64})[0]
        == 200
    )

    _faults(server, refuse={"status": 503})
    assert _list(server)[0] == 503
    assert ts.fault_problems({"refuse": {"status": 403, "ops": ["list"]}}) == []


def _put_three(run, tmp_path: Path) -> tuple[Path, list[Path]]:
    files = []
    for index in range(3):
        path = tmp_path / f"sample{index}.json"
        path.write_text(json.dumps({"sample": index, "pad": "x" * index}))
        files.append(path)
    manifest = tmp_path / "three.manifest.json"
    names = [str(path) for path in files]
    code, _ = run.json("put", *names, "--manifest", str(manifest), "--repo", REPO)
    assert code == 0
    return manifest, files


def test_presence_against_the_test_store_is_marked_and_ok(run, tmp_path):
    manifest, _ = _put_three(run, tmp_path)

    code, report = run.json("verify", str(manifest), "--presence")

    assert code == 0
    assert (report["status"], report["entry_count"]) == ("ok", 3)
    assert report["test_store"] is True
    assert report["mode"] == "test_store", "never store, and never presence alone"
    assert report["rehashed"] is False

    code, out, err = run("verify", str(manifest), "--presence")
    assert (code, err) == (0, "")
    assert NOT_REHASHED in out.splitlines()[-2]
    assert out.splitlines()[-1] == NOTICE


def test_presence_finds_a_removed_and_a_resized_object(server, run, tmp_path):
    manifest, _ = _put_three(run, tmp_path)
    entries = json.loads(manifest.read_text())["entries"]
    keys = [entry["uri"].removeprefix("artifact:") for entry in entries]
    Path(server.object_path(keys[0])).unlink()
    Path(server.object_path(keys[1])).write_bytes(b"resized")

    code, report = run.json("verify", str(manifest), "--presence")

    assert code == 3
    assert [row["status"] for row in report["entries"]] == [
        "missing",
        "size_mismatch",
        "ok",
    ]
    assert report["entries"][1]["stored_size"] == len(b"resized")
    assert report["entries"][1]["size"] != len(b"resized")


def test_presence_sees_the_faults_of_a_listing(server, run, tmp_path):
    """Three objects are decided by one listing, so the faults that change
    what ``list`` answers reach every entry."""
    manifest, _ = _put_three(run, tmp_path)

    _faults(server, stat_size=1)
    code, report = run.json("verify", str(manifest), "--presence")
    assert code == 3
    assert [row["status"] for row in report["entries"]] == ["size_mismatch"] * 3
    assert {row["stored_size"] for row in report["entries"]} == {1}

    _faults(server, wrong_key=True)
    code, report = run.json("verify", str(manifest), "--presence")
    assert code == 3
    assert [row["status"] for row in report["entries"]] == ["missing"] * 3


def test_presence_does_not_see_changed_bytes_of_the_same_size(server, run, stored):
    """What the check does not prove: the object is there and its size is
    right, and only a full verify re-hashes it."""
    stored.object.write_bytes(b'{"status": "dirty"}\n')

    code, report = run.json("verify", str(stored.manifest), "--presence")
    assert (code, report["entries"][0]["status"]) == (0, "ok")

    code, report = run.json("verify", str(stored.manifest))
    assert (code, report["entries"][0]["status"]) == (3, "hash_mismatch")


@pytest.mark.parametrize("status", [404, 405, 501])
def test_presence_falls_back_to_stat_when_list_is_not_there(
    server, run, tmp_path, status
):
    manifest, _ = _put_three(run, tmp_path)
    first = json.loads(manifest.read_text())["entries"][0]
    Path(server.object_path(first["uri"].removeprefix("artifact:"))).unlink()
    _faults(server, refuse={"status": status, "ops": ["list"]})

    code, report = run.json("verify", str(manifest), "--presence")

    assert code == 3
    assert [row["status"] for row in report["entries"]] == ["missing", "ok", "ok"]
    assert report["rehashed"] is False


def test_presence_stops_on_any_other_refusal(server, run, tmp_path):
    manifest, _ = _put_three(run, tmp_path)
    _faults(server, refuse={"status": 503, "error": "fleet_unavailable"})

    code, envelope = run.json("verify", str(manifest), "--presence")

    assert code == 1
    assert envelope["error"]["code"] == "broker_refused"
    assert envelope["error"]["test_store"] is True


def test_presence_with_stat_answers_the_faults_of_stat(server, run, stored):
    """One entry is asked for with ``stat``, so its faults reach the check."""
    _faults(server, stat_size=1)
    code, report = run.json("verify", str(stored.manifest), "--presence")
    assert (code, report["entries"][0]["status"]) == (3, "size_mismatch")
    assert report["entries"][0]["stored_size"] == 1

    _faults(server, wrong_key=True)
    code, report = run.json("verify", str(stored.manifest), "--presence")
    assert (code, report["entries"][0]["status"]) == (3, "key_mismatch")
