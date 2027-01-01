"""Filesystem changes while the loopback test store is serving (#12467)."""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from klayout_tools.artifact_test_store import StoreServer
from test_artifact_test_store_server import (
    KEY,
    PAYLOAD,
    SHA,
    _body,
    _call,
    _put_object,
    _request,
    _signed,
)
from test_artifact_test_store_server import nothing_logged as nothing_logged
from test_artifact_test_store_server import server as server


def test_objects_must_be_a_directory_in_the_store(tmp_path):
    root = tmp_path / "store"
    root.mkdir()
    sibling = tmp_path / "sibling"
    sibling.mkdir()
    (root / "objects").symlink_to(sibling, target_is_directory=True)
    with pytest.raises(OSError):
        StoreServer(str(root)).close()
    assert not list(sibling.iterdir())


def test_faults_cannot_be_loaded_through_a_link(server, tmp_path):
    outside = tmp_path / "outside.json"
    outside.write_text('{"refuse": {"status": 403}}')
    Path(server.directory, "faults.json").symlink_to(outside)
    status, refusal = _call(server, "stat", _body())
    assert (status, refusal["error"]) == (500, "test_store_bad_faults")


@pytest.mark.parametrize("component", ["objects", "evidence", "repo", "prefix", "file"])
def test_broker_and_presigned_requests_refuse_links(server, tmp_path, component):
    # Both URLs predate the change. Neither can be trusted to name a safe file.
    _, put = _call(server, "put", _body(size=len(PAYLOAD)))
    stored = _put_object(server)
    _, get = _call(server, "get", _body())
    objects = Path(server.directory, "objects")
    link = {
        "objects": objects,
        "evidence": objects / "evidence",
        "repo": stored.parent.parent,
        "prefix": stored.parent,
        "file": stored,
    }[component]
    sibling = tmp_path / "sibling"
    link.rename(sibling)
    link.symlink_to(sibling, target_is_directory=component != "file")
    outside = sibling / stored.relative_to(link)
    before = outside.stat()

    for op in ("stat", "get", "put", "delete"):
        status, refusal = _call(server, op, _body(size=len(PAYLOAD)))
        assert (status, refusal["error"]) == (500, "test_store_bad_object")
    for answer in (get, put):
        url = urlsplit(answer["url"])
        status, body = _request(
            server, answer["method"], f"{url.path}?{url.query}", PAYLOAD
        )
        assert (status, body) == (
            500,
            b"<Error><Code>TestStoreBadObject</Code></Error>",
        )
    assert link.is_symlink()
    assert os.path.samestat(before, outside.stat())
    assert outside.read_bytes() == PAYLOAD
    assert not list(tmp_path.rglob(".upload-*"))


def test_upload_cannot_create_files_in_a_linked_parent(server, tmp_path):
    _, put = _call(server, "put", _body(size=len(PAYLOAD)))
    sibling = tmp_path / "sibling"
    sibling.mkdir()
    Path(server.directory, "objects", "evidence").symlink_to(
        sibling, target_is_directory=True
    )
    url = urlsplit(put["url"])
    status, _ = _request(server, "PUT", f"{url.path}?{url.query}", PAYLOAD)
    assert status == 500
    assert not list(sibling.iterdir())


def test_disappearing_object_is_missing_at_lookup_or_unlink(server, monkeypatch):
    stored = _put_object(server)
    unlink = os.unlink

    def disappear(path, **kwargs):
        if os.path.basename(path) == SHA:
            unlink(stored)  # Another process gets there just before delete.
        unlink(path, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "unlink", disappear)
        assert _call(server, "delete", _body()) == (200, {"key": KEY, "deleted": False})
    assert not stored.exists()
    assert _call(server, "stat", _body()) == (
        200,
        {"key": KEY, "exists": False, "size": None},
    )
    assert _call(server, "get", _body())[0] == 404
    assert _request(server, "GET", _signed(server))[0] == 404


@pytest.mark.parametrize("op", ["stat", "get"])
def test_presence_and_size_come_from_one_snapshot(server, monkeypatch, op):
    stored = _put_object(server)
    real_stat = os.stat

    def disappear_after_stat(path, **kwargs):
        result = real_stat(path, **kwargs)
        if not isinstance(path, int) and os.path.basename(path) == SHA:
            stored.unlink()
        return result

    with monkeypatch.context() as patch:
        patch.setattr(os, "stat", disappear_after_stat)
        status, result = _call(server, op, _body())
    assert not stored.exists()
    assert (status, result["exists"], result["size"]) == (200, True, len(PAYLOAD))
    assert _call(server, "stat", _body())[1] == {
        "key": KEY,
        "exists": False,
        "size": None,
    }
    assert _call(server, "get", _body())[0] == 404


def test_invalid_key_cannot_name_a_fixture(server):
    with pytest.raises(OSError, match="invalid test store object key"):
        server.object_path("../outside")


def test_store_root_cannot_be_redirected_while_serving(server, tmp_path):
    root = Path(server.directory)
    root.rename(tmp_path / "original")
    sibling = tmp_path / "sibling"
    sibling.mkdir()
    root.symlink_to(sibling, target_is_directory=True)
    status, _ = _request(server, "PUT", _signed(server), PAYLOAD)
    assert status == 500
    assert not list(sibling.iterdir())


@pytest.mark.skipif(os.unlink not in os.supports_dir_fd, reason="requires dir_fd")
def test_delete_stays_in_the_open_directory_during_a_swap(
    server, tmp_path, monkeypatch
):
    stored = _put_object(server)
    sibling = tmp_path / "sibling"
    sibling.mkdir()
    outside = sibling / SHA
    outside.write_bytes(b"outside")
    original = stored.parent.with_name("original")
    unlink = os.unlink

    def swap_then_unlink(path, **kwargs):
        if os.path.basename(path) == SHA:
            stored.parent.rename(original)
            stored.parent.symlink_to(sibling, target_is_directory=True)
        unlink(path, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "unlink", swap_then_unlink)
        assert _call(server, "delete", _body()) == (200, {"key": KEY, "deleted": True})
    assert stored.parent.is_symlink()
    assert outside.read_bytes() == b"outside"
    assert not (original / SHA).exists()


@pytest.mark.parametrize("replacement", ["link", "file"])
def test_download_rechecks_the_open_file(server, tmp_path, monkeypatch, replacement):
    stored = _put_object(server)
    other = tmp_path / "other"
    other.write_bytes(b"other bytes")
    real_open = os.open

    def swap_then_open(path, *args, **kwargs):
        if os.path.basename(path) == SHA:
            if replacement == "link":
                stored.unlink()
                stored.symlink_to(other)
            else:
                other.replace(stored)
        return real_open(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "open", swap_then_open)
        status, answer = _request(server, "GET", _signed(server))
    assert status == 500
    assert b"other bytes" not in answer
