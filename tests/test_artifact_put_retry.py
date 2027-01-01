"""``klt artifact put``: a presigned PUT that fails at the transport level is
retried on a fresh connection (issue #9047), and only a 403 earns more.

A stalled upload used to wait out the whole transfer timeout and then fail
with ``transfer_failed`` and exit ``1``, on an object that was not wrong: the
same bytes went in on the next run. ``_transfer`` now tries a PUT up to
``TRANSFER_ATTEMPTS`` times, rewinding the file before each retry and sleeping
a jittered backoff first.

Nothing else is retried at the transport level: a non-200 answer from the
store is raised at once, and a GET is still attempted once. Two kinds of
answer to an upload earn more from ``artifact_put`` and have their own files:
a 403 on the first attempt is presigned again once
(``test_artifact_put_presign``), and a 500 or a 503 spends one of the same
three attempts (issue #12530, ``test_artifact_put_store_retry``).

The failures are real: the fake store's handler reads the whole request and
then stalls past the client's (shortened) transfer timeout, closes the
connection without an answer, or answers it with an S3-style error. The
broker fixtures come from ``test_artifact_store``, which sits at its
file-size ceiling and so cannot take these cases itself.
"""

from __future__ import annotations

import io
import json
import time
from typing import Any

import pytest

from klayout_tools import artifact_objects as store
from klayout_tools import artifact_verify as av
from test_artifact_store import REPO, SECRET, Handler, _key, _put, _run, _sha

# Fixtures pytest must find in *this* module's namespace: `broker` and
# `report` are requested by name below, `sleeps` stubs the retry backoff, and
# `no_url_leak` is autouse (the secret-leak guard every artifact test is under).
from test_artifact_store import broker as broker
from test_artifact_store import no_url_leak as no_url_leak
from test_artifact_store import report as report
from test_artifact_store import sleeps as sleeps

#: Short enough that a stalled attempt costs the test half a second.
_CLIENT_TIMEOUT_S = 0.5
#: Longer than that, so the store's answer never arrives in time.
_STALL_S = 1.5
#: How a failing upload fails: its connection is dropped (``stall_s`` is 0), or
#: left unanswered past the client's timeout. The third field is the exception
#: the error then names: ``RemoteDisconnected`` is the ``ConnectionResetError``.
FAILURES = [
    (0.0, "dropped", "RemoteDisconnected"),
    (_STALL_S, "stalled", "TimeoutError"),
]
_DENIED = b"<Error><Code>AccessDenied</Code><Message>Access Denied</Message></Error>"


def _fail_uploads(
    monkeypatch: pytest.MonkeyPatch, stall_s: float = 0.0, times: int | None = None
) -> list[tuple[str | None, bytes]]:
    """Make the next ``times`` uploads (every one when ``None``) reach the
    store's socket whole and fail there: a stalled one (``stall_s`` > 0) is
    never answered until the client has given up, a dropped one has its
    connection closed without an answer. Returns what each attempt sent, as
    ``(Content-Length, body)``."""
    sent: list[tuple[str | None, bytes]] = []
    left = [times]
    real = Handler.do_PUT

    def do_PUT(self: Handler) -> None:
        data = self._body()
        sent.append((self.headers.get("Content-Length"), data))
        if left[0] is None or left[0]:
            if left[0]:
                left[0] -= 1
            time.sleep(stall_s)
            return  # no answer is ever sent
        self._body = lambda: data  # type: ignore[method-assign]
        real(self)

    monkeypatch.setattr(Handler, "do_PUT", do_PUT)
    return sent


def _reject_uploads(
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    times: int | None = None,
    body: bytes = _DENIED,
    *,
    stall_body_on: int | None = None,
) -> list[int]:
    """Make the next ``times`` uploads (every one when ``None``) reach the
    store's socket whole and be answered with ``status`` and ``body``, an
    S3-style error. On ``stall_body_on``, send only the headers before the
    client timeout. Uploads after the rejections are stored as usual. Returns the
    status every upload was answered with, recorded before the answer is sent
    (the client does not wait for this handler to return)."""
    seen: list[int] = []
    real = Handler.do_PUT
    if stall_body_on is not None:
        monkeypatch.setattr(av, "TRANSFER_TIMEOUT_S", _CLIENT_TIMEOUT_S)

    def do_PUT(self: Handler) -> None:
        if times is None or len(seen) < times:
            self._body()
            seen.append(status)
            if len(seen) == stall_body_on:
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                time.sleep(_STALL_S)
                return
            self._send(status, body, "application/xml")
            return
        seen.append(200)
        real(self)

    monkeypatch.setattr(Handler, "do_PUT", do_PUT)
    return seen


def _drop_downloads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Make the store close every download's connection without an answer;
    the object paths asked for (never the signed query)."""
    seen: list[str] = []

    def do_GET(self: Handler) -> None:
        seen.append(self.path.partition("?")[0])
        self.close_connection = True

    monkeypatch.setattr(Handler, "do_GET", do_GET)
    return seen


def _refuse_downloads(monkeypatch: pytest.MonkeyPatch, status: int) -> list[str]:
    """Make the store answer every download with ``status`` and an S3-style
    error, the broker having presigned it as usual; the object paths asked
    for (never the signed query)."""
    seen: list[str] = []

    def do_GET(self: Handler) -> None:
        seen.append(self.path.partition("?")[0])
        self._send(status, _DENIED, "application/xml")

    monkeypatch.setattr(Handler, "do_GET", do_GET)
    return seen


def _presigns(broker, op: str = "put") -> list[dict[str, Any]]:
    """The bodies of the broker's ``op`` presign calls, in order."""
    return [body for method, called, body in broker.requests if called == op]


@pytest.mark.parametrize(("stall_s", "how", "_"), FAILURES, ids=["dropped", "stalled"])
def test_a_put_that_fails_at_the_transport_level_is_retried_from_byte_zero(
    broker, tmp_path, capsys, monkeypatch, sleeps, stall_s, how, _
):
    """The store drops the first upload's connection, or never answers it:
    the second attempt sends the whole file again and the run succeeds."""
    monkeypatch.setattr(av, "TRANSFER_TIMEOUT_S", _CLIENT_TIMEOUT_S)
    sent = _fail_uploads(monkeypatch, stall_s=stall_s, times=1)
    data = bytes(range(256)) * 800  # 200 KB: many a send buffer's worth
    report = tmp_path / f"{how}.log"
    report.write_bytes(data)
    manifest = tmp_path / "m.json"

    code, payload = _put(report, manifest, capsys)

    assert code == 0, payload
    assert sent == [(str(len(data)), data)] * 2  # both attempts, the whole file
    assert broker.objects == {_key(REPO, _sha(data)): data}
    assert payload["objects"] == [
        {"sha256": _sha(data), "key": _key(REPO, _sha(data)), "uploaded": True}
    ]
    assert json.loads(manifest.read_text()) == {
        "schema_version": 1,
        "entries": payload["entries"],
    }
    assert len(sleeps) == 1 and 0 <= sleeps[0] <= av.TRANSFER_BACKOFF_S[0]


@pytest.mark.parametrize(
    ("stall_s", "_", "exception"), FAILURES, ids=["dropped", "stalled"]
)
def test_three_transport_failures_end_in_transfer_failed_after_three_attempts(
    broker, report, tmp_path, capsys, monkeypatch, sleeps, stall_s, _, exception
):
    monkeypatch.setattr(av, "TRANSFER_TIMEOUT_S", _CLIENT_TIMEOUT_S)
    sent = _fail_uploads(monkeypatch, stall_s=stall_s)
    manifest = tmp_path / "m.json"

    code, payload = _put(report, manifest, capsys)

    assert code == 1
    error = payload["error"]
    assert error["code"] == "transfer_failed"
    assert error["message"] == f"presigned PUT transfer failed: {exception}"
    assert error["attempts"] == av.TRANSFER_ATTEMPTS == 3
    assert "http_status" not in error  # the store never answered
    assert len(sent) == 3
    assert len(sleeps) == 2
    assert all(
        0 <= slept <= cap
        for slept, cap in zip(sleeps, av.TRANSFER_BACKOFF_S, strict=True)
    )
    assert broker.objects == {} and not manifest.exists()  # nothing stored or written


@pytest.mark.parametrize(
    ("status", "store_code", "puts"),
    [(400, "BadDigest", 1), (501, "NotImplemented", 1), (500, "InternalError", 3)],
)
def test_a_rejection_the_store_repeats_ends_the_put_and_names_the_object(
    broker, report, tmp_path, capsys, monkeypatch, sleeps, status, store_code, puts
):
    """A 400 or a 501 will not improve: one attempt and no attempt count. A
    500 asks for the PUT again and is final after three, which the error
    then says. One presign either way, and the error names the object."""
    body = f"<Error><Code>{store_code}</Code></Error>".encode()
    seen = _reject_uploads(monkeypatch, status, body=body)
    manifest = tmp_path / "m.json"

    code, payload = _put(report, manifest, capsys)

    assert code == 1
    error = payload["error"]
    assert error["code"] == "transfer_failed"
    assert (error["http_status"], error["store_code"]) == (status, store_code)
    assert error["name"] == "report.json" and error["key"] == _key(
        REPO, error["sha256"]
    )
    if puts == 1:
        assert "attempts" not in error
    else:
        assert error["attempts"] == puts
    assert seen == [status] * puts and len(_presigns(broker)) == 1
    assert len(sleeps) == puts - 1
    assert broker.objects == {} and not manifest.exists()


def test_a_get_is_attempted_once(broker, report, tmp_path, capsys, monkeypatch, sleeps):
    """A sink that has already received bytes cannot be fed them twice."""
    manifest = tmp_path / "m.json"
    assert _put(report, manifest, capsys)[0] == 0
    asked = _drop_downloads(monkeypatch)

    code, _, err = _run(
        [
            "artifact",
            "get",
            str(manifest),
            "-o",
            str(tmp_path / "o"),
            "--format",
            "json",
        ],
        capsys,
    )

    assert code == 1
    error = json.loads(err)["error"]
    assert error["code"] == "transfer_failed" and error["attempts"] == 1
    assert len(asked) == 1 and sleeps == []
    assert not (tmp_path / "o").exists()


def test_a_get_the_store_refuses_is_raised_at_once(
    broker, report, tmp_path, capsys, monkeypatch, sleeps
):
    """A refused GET is not presigned again either: one GET, one presign, the
    error as before and naming no object, since ``get`` stores nothing."""
    manifest = tmp_path / "m.json"
    assert _put(report, manifest, capsys)[0] == 0
    asked = _refuse_downloads(monkeypatch, 403)

    code, _, err = _run(
        [
            "artifact",
            "get",
            str(manifest),
            "-o",
            str(tmp_path / "o"),
            "--format",
            "json",
        ],
        capsys,
    )

    assert code == 1
    error = json.loads(err)["error"]
    assert error["code"] == "transfer_failed" and error["http_status"] == 403
    assert error["message"] == "presigned GET was rejected: HTTP 403 (AccessDenied)"
    assert error["store_request_id"] is None
    assert "name" not in error and "attempts" not in error
    assert len(asked) == 1 and len(_presigns(broker, "get")) == 1 and sleeps == []
    assert not (tmp_path / "o").exists()


@pytest.mark.parametrize("failure", [TimeoutError, ConnectionResetError])
def test_transfer_rewinds_the_body_and_opens_a_new_connection_per_attempt(
    monkeypatch, failure
):
    """At the ``_transfer`` level, with the connection stubbed: every attempt
    starts at byte 0 on a connection of its own, which is closed before the
    backoff that precedes the next one."""
    events: list[str | float] = []

    class Conn:
        def request(self, method, target, body, headers):
            events.append(body.tell())
            body.read()  # http.client drains the file to send it

        def getresponse(self):
            raise failure("the connection stalled")

        def close(self):
            events.append("closed")

    monkeypatch.setattr(av, "_connection", lambda parts, timeout: Conn())
    monkeypatch.setattr(av, "_jitter", lambda cap: cap)  # the whole cap, so it shows
    monkeypatch.setattr(av, "_sleep", events.append)
    sha256 = _sha(b"payload")
    answer = store.Presigned(
        key=_key(REPO, sha256),
        exists=False,
        method="PUT",
        url=f"http://x/s3/k?{SECRET}",
    )

    with pytest.raises(store.ArtifactError) as excinfo:
        av._transfer(answer, "PUT", io.BytesIO(b"payload"), 7, None)

    assert excinfo.value.code == "transfer_failed"
    assert excinfo.value.details == {"attempts": 3}
    assert "fake0secret" not in str(excinfo.value)
    assert events == [0, "closed", 1.0, 0, "closed", 4.0, 0, "closed"]


def test_the_attempt_count_and_the_backoff_caps_agree():
    assert av.TRANSFER_ATTEMPTS == len(av.TRANSFER_BACKOFF_S) + 1
