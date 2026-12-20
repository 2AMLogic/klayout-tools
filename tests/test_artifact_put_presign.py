"""``klt artifact put``: a presigned URL the store refuses is presigned again
once, and a rejection that is final names the object (issue #10001).

One 403 on one presigned PUT used to end a whole put -- dozens of files --
with an error naming no object, so the caller could not tell a bad key from a
one-off bad presign. ``artifact_put.upload`` now asks the broker to presign a
403 on an upload's first attempt once more and sends the file again; the
object is named by its digest, so that stores the same bytes. A 403 the
second time and any other non-200 answer are final (``test_artifact_put_retry``
keeps the other statuses), and a final rejection names the entry, its key and
its digest, with the store's request id when its error body carries a plain
token.

The failures are real: the fake store's handler reads the whole request and
answers it with an S3-style error. The broker fixtures come from
``test_artifact_store`` and the helpers that fail an upload from
``test_artifact_put_retry``.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from klayout_tools import artifact_objects as store
from klayout_tools import artifact_verify as av
from test_artifact_put_retry import (
    _CLIENT_TIMEOUT_S,
    _DENIED,
    _presigns,
    _reject_uploads,
)
from test_artifact_store import REPO, SECRET, Handler, _key, _put, _run, _sha

# Fixtures pytest must find in *this* module's namespace (see test_artifact_put_retry).
from test_artifact_store import broker as broker
from test_artifact_store import no_url_leak as no_url_leak
from test_artifact_store import report as report
from test_artifact_store import sleeps as sleeps


def test_a_403_on_an_uploads_first_attempt_is_presigned_again_once_and_succeeds(
    broker, report, tmp_path, capsys, monkeypatch, sleeps
):
    """The store refuses the first URL and takes the second: the broker is
    asked to presign the same object once more, the file is sent whole again,
    and the run succeeds with no backoff before the fresh presign."""
    seen = _reject_uploads(monkeypatch, 403, times=1)
    manifest = tmp_path / "m.json"
    sha256, size = store.hash_file(str(report))

    code, payload = _put(report, manifest, capsys)

    assert code == 0, payload
    assert seen == [403, 200]
    assert (
        _presigns(broker)
        == [{"kind": "evidence", "repo": REPO, "sha256": sha256, "size": size}] * 2
    )
    assert broker.objects == {_key(REPO, sha256): report.read_bytes()}
    assert payload["objects"] == [
        {"sha256": sha256, "key": _key(REPO, sha256), "uploaded": True}
    ]
    assert json.loads(manifest.read_text())["entries"] == payload["entries"]
    assert sleeps == []  # a refused URL is not a stall: nothing to back off from


def test_a_403_again_after_the_fresh_presign_fails_naming_the_object(
    broker, report, tmp_path, capsys, monkeypatch, sleeps
):
    """Both URLs refused: the put fails after exactly one fresh presign, and
    the error names the entry, the key and the digest while keeping the
    store's status and code. Nothing is stored or written, and no URL is
    printed (``_put`` fails on one)."""
    seen = _reject_uploads(monkeypatch, 403)
    manifest = tmp_path / "m.json"

    code, payload = _put(report, manifest, capsys)

    assert code == 1
    sha256 = _sha(report.read_bytes())
    key = _key(REPO, sha256)
    error = payload["error"]
    assert error["code"] == "transfer_failed"
    assert error["message"] == (
        f"report.json (key {key}, sha256 {sha256}): "
        "presigned PUT was rejected: HTTP 403 (AccessDenied)"
    )
    assert (error["http_status"], error["store_code"]) == (403, "AccessDenied")
    assert error["store_request_id"] is None
    assert (error["name"], error["key"], error["sha256"]) == (
        "report.json",
        key,
        sha256,
    )
    assert "attempts" not in error
    assert seen == [403, 403] and len(_presigns(broker)) == 2 and sleeps == []
    assert broker.objects == {} and not manifest.exists()


def test_a_transport_failure_then_a_403_is_presigned_again(
    broker, report, tmp_path, capsys, monkeypatch, sleeps
):
    """The fresh presign is for the upload's first attempt as ``put_file``
    makes it. ``_transfer`` retries a connection dropped in transit itself;
    when the next try on that same URL is refused, the upload still gets its
    one fresh presign -- on the transport retry's own backoff, and no other."""
    monkeypatch.setattr(av, "TRANSFER_TIMEOUT_S", _CLIENT_TIMEOUT_S)
    seen = _reject_uploads(monkeypatch, 403, times=1)
    refused = Handler.do_PUT
    dropped = [False]

    def do_PUT(self: Handler) -> None:
        if dropped[0]:
            refused(self)
            return
        dropped[0] = True
        self._body()
        self.close_connection = True  # no answer is ever sent

    monkeypatch.setattr(Handler, "do_PUT", do_PUT)
    manifest = tmp_path / "m.json"

    code, payload = _put(report, manifest, capsys)

    assert code == 0, payload
    assert seen == [403, 200] and len(_presigns(broker)) == 2
    assert len(sleeps) == 1 and 0 <= sleeps[0] <= av.TRANSFER_BACKOFF_S[0]
    assert broker.objects == {
        _key(REPO, _sha(report.read_bytes())): report.read_bytes()
    }
    assert manifest.exists()


@pytest.mark.parametrize(
    "prefix", [None, "evidence/other__repo/zz"], ids=["digest", "key"]
)
def test_a_fresh_presign_that_answers_another_key_fails_before_a_second_put(
    broker, report, tmp_path, capsys, monkeypatch, sleeps, prefix
):
    """The second answer is checked like the first: a key naming another
    digest fails, and so does the right digest under another key, which is
    not the key the manifest was going to name."""
    seen = _reject_uploads(monkeypatch, 403, times=1)
    sha256 = _sha(report.read_bytes())
    fresh = _key(REPO, "0" * 64) if prefix is None else f"{prefix}/{sha256}"
    real = broker.answer
    presigns: list[dict[str, Any]] = []

    def answer(op: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        status, payload = real(op, body)
        if op == "put":
            presigns.append(body)
            if len(presigns) == 2:
                payload["key"] = fresh
        return status, payload

    monkeypatch.setattr(broker, "answer", answer)
    manifest = tmp_path / "m.json"

    code, payload = _put(report, manifest, capsys)

    assert code == 1
    assert payload["error"]["code"] == "key_mismatch"
    assert payload["error"]["key"] == fresh
    assert seen == [403] and len(presigns) == 2  # the second URL gets no byte
    assert broker.objects == {} and not manifest.exists()


def test_a_fresh_presign_that_finds_the_object_stored_is_success(
    broker, report, tmp_path, capsys, monkeypatch, sleeps
):
    """An upload can land while its 200 never arrives, and its URL can then
    expire before the transport retry. Refused, it is presigned again, and
    the broker's ``exists`` is the success it always was: nothing is re-sent."""
    seen = _reject_uploads(monkeypatch, 403)
    refused = Handler.do_PUT
    landed = [False]

    def do_PUT(self: Handler) -> None:
        if landed[0]:
            refused(self)
            return
        landed[0] = True
        self.fake.objects[self._object_key() or ""] = self._body()  # the bytes landed
        self.close_connection = True  # but the 200 never reached the client

    monkeypatch.setattr(Handler, "do_PUT", do_PUT)
    manifest = tmp_path / "m.json"
    sha256 = _sha(report.read_bytes())

    code, payload = _put(report, manifest, capsys)

    assert code == 0, payload
    assert seen == [403] and len(_presigns(broker)) == 2
    assert payload["objects"] == [
        {"sha256": sha256, "key": _key(REPO, sha256), "uploaded": True}
    ]
    assert broker.objects == {_key(REPO, sha256): report.read_bytes()}
    assert manifest.exists()


def test_a_rejection_stops_the_put_at_that_file_and_names_it(
    broker, report, tmp_path, capsys, monkeypatch
):
    """Several files: the ones before the rejected upload stay stored, the
    manifest is not written, and the error says which file was rejected."""
    first = tmp_path / "first.log"
    first.write_bytes(b"stored before the rejection\n")
    refused = _key(REPO, _sha(report.read_bytes()))
    real = Handler.do_PUT
    seen: list[int] = []

    def do_PUT(self: Handler) -> None:
        if self._object_key() != refused:
            seen.append(200)  # before the store answers; the client does not wait
            real(self)
            return
        self._body()
        seen.append(403)
        self._send(403, _DENIED, "application/xml")

    monkeypatch.setattr(Handler, "do_PUT", do_PUT)
    manifest = tmp_path / "m.json"

    code, _, err = _run(
        [
            "artifact",
            "put",
            str(first),
            str(report),
            "--manifest",
            str(manifest),
            "--repo",
            REPO,
            "--commit",
            "c0ffee",
            "--format",
            "json",
        ],
        capsys,
    )

    assert code == 1
    error = json.loads(err)["error"]
    assert error["name"] == "report.json"
    assert error["key"] == _key(REPO, _sha(report.read_bytes()))
    assert seen == [200, 403, 403]
    assert broker.objects == {_key(REPO, _sha(first.read_bytes())): first.read_bytes()}
    assert not manifest.exists()


_REQUEST_IDS = [
    ("4442587FB7D0A2F9", "4442587FB7D0A2F9"),
    (
        "tx0000000000000012ab34cd-0065a1b2c3d-7f8e9d0a-default",
        "tx0000000000000012ab34cd-0065a1b2c3d-7f8e9d0a-default",
    ),
    ("", None),
    (f"refused; see {SECRET}", None),
    ("x" * 129, None),
]


@pytest.mark.parametrize(
    ("request_id", "shown"),
    _REQUEST_IDS,
    ids=["s3", "ceph", "empty", "not-a-token", "too-long"],
)
def test_the_store_request_id_is_surfaced_only_as_a_bounded_plain_token(
    broker, report, tmp_path, capsys, monkeypatch, sleeps, request_id, shown
):
    """The store's ``RequestId`` is surfaced like its ``Code``, in the message
    and as ``store_request_id``, but only while it is a short run of letters,
    digits, dots, underscores and hyphens: an S3 error body can echo the
    signed request, so no other shape of it is ever shown."""
    body = (
        f"<Error><Code>InternalError</Code><RequestId>{request_id}</RequestId>"
        "<HostId>h</HostId></Error>"
    ).encode()
    seen = _reject_uploads(monkeypatch, 500, body=body)
    manifest = tmp_path / "m.json"

    code, payload = _put(report, manifest, capsys)

    assert code == 1
    error = payload["error"]
    assert seen == [500] and error["store_request_id"] == shown
    assert error["message"].endswith(
        "presigned PUT was rejected: HTTP 500 (InternalError)"
        + (f", request {shown}" if shown else "")
    )
    if request_id and not shown:
        assert request_id not in error["message"]
