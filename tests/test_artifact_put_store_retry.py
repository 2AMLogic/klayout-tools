"""``klt artifact put``: a store answer that asks for the PUT again is retried
on the same presigned URL (issue #12530).

One ``503 SlowDown``, the store's own rate-limit answer, used to end a whole
put with no second attempt. ``artifact_put._put`` now sends a PUT answered
with a 500 (``InternalError``) or a 503 (``SlowDown``, ``ServiceUnavailable``)
again: the same file from its first byte, to the same URL, after the backoff
a transport failure gets. The two kinds of failure share the three attempts a
presigned URL has. Every other status is final as before
(``test_artifact_put_retry``), and only a 403 on the first wire PUT is
presigned again (``test_artifact_put_presign``).

The failures are real: the fake store's handler reads the whole request and
answers it from a script, with an S3-style error or by closing the connection
unanswered. The broker fixtures come from ``test_artifact_store``, and two
helpers from ``test_artifact_put_retry``.
"""

from __future__ import annotations

import io
import json
from typing import NamedTuple

import pytest

from klayout_tools import artifact_objects as store
from klayout_tools import artifact_put
from klayout_tools import artifact_verify as av
from test_artifact_put_retry import _presigns, _refuse_downloads, _reject_uploads
from test_artifact_store import REPO, SECRET, Handler, _key, _put, _run, _sha

# Fixtures pytest must find in *this* module's namespace (see test_artifact_put_retry).
from test_artifact_store import broker as broker
from test_artifact_store import no_url_leak as no_url_leak
from test_artifact_store import report as report
from test_artifact_store import sleeps as sleeps

#: A scripted upload whose connection is closed without an answer.
DROP = "dropped"
#: The answers that ask for the same PUT again, as ``(status, store code)``.
RETRYABLE = [(503, "SlowDown"), (503, "ServiceUnavailable"), (500, "InternalError")]
_RETRYABLE_IDS = [f"{status}-{code}" for status, code in RETRYABLE]
_CODES = {403: "AccessDenied", 500: "InternalError", 503: "SlowDown"}
_REQUEST_ID = "4442587FB7D0A2F9"
#: The fields by which a rejection from ``put`` names its object.
_OBJECT = ("name", "key", "sha256")


def _s3_error(code: str) -> bytes:
    """An S3-style error body that, like a real one can, echoes the signed
    request: nothing of it but the code and the request id may be shown."""
    return (
        f"<Error><Code>{code}</Code><Message>Please reduce your request rate "
        f"for /k?{SECRET}</Message><RequestId>{_REQUEST_ID}</RequestId></Error>"
    ).encode()


class Sent(NamedTuple):
    """One upload as the store saw it. ``answer`` is the status it was given
    (200 when stored) or :data:`DROP`; ``request`` is everything the client
    sent: the signed target, the headers and the body."""

    answer: int | str
    key: str | None
    request: tuple[str, dict[str, str], bytes]


def _script_uploads(
    monkeypatch: pytest.MonkeyPatch,
    script: list[int | str],
    *,
    body: bytes | None = None,
    only: str | None = None,
) -> list[Sent]:
    """Answer the uploads from ``script``, in order, and store every upload
    after it as usual. An entry is a status, answered with ``body`` (by
    default the S3 error of that status), or :data:`DROP`. ``only`` keeps the
    script for one object key. Each upload reaches the store's socket whole
    and is recorded before it is answered (the client does not wait)."""
    left = list(script)
    sent: list[Sent] = []
    real = Handler.do_PUT

    def do_PUT(self: Handler) -> None:
        key = self._object_key()
        data = self._body()
        step = left.pop(0) if left and only in (None, key) else 200
        sent.append(Sent(step, key, (self.path, dict(self.headers.items()), data)))
        if step == 200:
            self._body = lambda: data  # type: ignore[method-assign]
            real(self)
        elif step == DROP:
            self.close_connection = True  # no answer is ever sent
        else:
            assert isinstance(step, int)
            error = body if body is not None else _s3_error(_CODES[step])
            self._send(step, error, "application/xml")

    monkeypatch.setattr(Handler, "do_PUT", do_PUT)
    return sent


def _answers(sent: list[Sent]) -> list[int | str]:
    return [put.answer for put in sent]


def _within_the_caps(sleeps: list[float]) -> bool:
    """Every backoff is at most its cap, in schedule order from the first."""
    caps = av.TRANSFER_BACKOFF_S
    return all(0 <= slept <= cap for slept, cap in zip(sleeps, caps, strict=False))


def _put_many(files, manifest, capsys) -> tuple[int, dict]:
    argv = ["artifact", "put", *map(str, files), "--manifest", str(manifest)]
    argv += ["--repo", REPO, "--commit", "c0ffee", "--format", "json"]
    code, out, err = _run(argv, capsys)
    return code, json.loads(out) if code == 0 else json.loads(err)


# --- Recovery ---
@pytest.mark.parametrize(("status", "store_code"), RETRYABLE, ids=_RETRYABLE_IDS)
def test_a_put_the_store_asks_to_send_again_succeeds_on_the_next_attempt(
    broker, tmp_path, capsys, monkeypatch, sleeps, status, store_code
):
    """The store answers the first upload 503 or 500 and takes the second:
    one presign, one backoff, and the second PUT is the first one again --
    the same signed target, the same headers and every byte of the file."""
    sent = _script_uploads(monkeypatch, [status], body=_s3_error(store_code))
    data = bytes(range(256)) * 800  # 200 KB: many a send buffer's worth
    path = tmp_path / "sim.log"
    path.write_bytes(data)
    manifest = tmp_path / "m.json"

    code, payload = _put(path, manifest, capsys)

    assert code == 0, payload
    key = _key(REPO, _sha(data))
    assert _answers(sent) == [status, 200]
    assert sent[0].request == sent[1].request
    target, headers, body = sent[1].request
    assert target.endswith(f"/{key}?{SECRET}") and body == data
    assert headers["Content-Length"] == str(len(data))
    assert len(_presigns(broker)) == 1
    assert len(sleeps) == 1 and 0 <= sleeps[0] <= av.TRANSFER_BACKOFF_S[0]
    assert broker.objects == {key: data}
    assert payload["objects"] == [{"sha256": _sha(data), "key": key, "uploaded": True}]
    written = json.loads(manifest.read_text())
    assert written == {"schema_version": 1, "entries": payload["entries"]}


def test_a_503_whose_error_body_cannot_be_read_is_still_retried(
    broker, report, tmp_path, capsys, monkeypatch, sleeps
):
    """The status arrives and the body stalls past the client's timeout: the
    status alone says the store is busy, so the PUT is sent again."""
    seen = _reject_uploads(
        monkeypatch, 503, times=1, body=_s3_error("SlowDown"), stall_body_on=1
    )
    manifest = tmp_path / "m.json"

    code, payload = _put(report, manifest, capsys)

    assert code == 0, payload
    assert seen == [503, 200] and len(_presigns(broker)) == 1
    assert len(sleeps) == 1 and _within_the_caps(sleeps)
    sha256 = _sha(report.read_bytes())
    assert broker.objects == {_key(REPO, sha256): report.read_bytes()}
    assert json.loads(manifest.read_text())["entries"] == payload["entries"]


def test_a_throttled_file_does_not_stop_a_put_of_several(
    broker, tmp_path, capsys, monkeypatch, sleeps
):
    """Three files, the second throttled once: the put goes on to the third
    and the manifest holds one entry per file."""
    files = [tmp_path / name for name in ("request.json", "run.log", "sim.log")]
    for path in files:
        path.write_bytes(f"contents of {path.name}\n".encode())
    keys = [_key(REPO, _sha(path.read_bytes())) for path in files]
    sent = _script_uploads(monkeypatch, [503], only=keys[1])
    manifest = tmp_path / "m.json"

    code, payload = _put_many(files, manifest, capsys)

    assert code == 0, payload
    stored = [(keys[0], 200), (keys[1], 503), (keys[1], 200), (keys[2], 200)]
    assert [(put.key, put.answer) for put in sent] == stored
    assert len(_presigns(broker)) == 3 and len(sleeps) == 1
    assert [entry["name"] for entry in payload["entries"]] == [p.name for p in files]
    assert payload["objects"] == [
        {"sha256": _sha(path.read_bytes()), "key": key, "uploaded": True}
        for path, key in zip(files, keys, strict=True)
    ]
    assert json.loads(manifest.read_text())["entries"] == payload["entries"]
    assert broker.objects == {
        key: path.read_bytes() for path, key in zip(files, keys, strict=True)
    }


# --- Exhaustion ---
@pytest.mark.parametrize(("status", "store_code"), RETRYABLE, ids=_RETRYABLE_IDS)
def test_a_put_still_refused_on_the_last_attempt_fails_with_the_attempt_count(
    broker, report, tmp_path, capsys, monkeypatch, sleeps, status, store_code
):
    """Three attempts, two backoffs, one presign, then exit 1: the rejection
    names the object, carries the store's last answer as bounded tokens and
    says how many attempts were made. Nothing is stored or written, and the
    signed request the error body echoes is not printed (``_put`` fails on
    it in the output, ``no_url_leak`` in a log record)."""
    sent = _script_uploads(monkeypatch, [status] * 3, body=_s3_error(store_code))
    manifest = tmp_path / "m.json"

    code, payload = _put(report, manifest, capsys)

    assert code == 1
    sha256 = _sha(report.read_bytes())
    key = _key(REPO, sha256)
    error = payload["error"]
    assert error["code"] == "transfer_failed"
    assert error["attempts"] == av.TRANSFER_ATTEMPTS == 3
    assert (error["http_status"], error["store_code"]) == (status, store_code)
    assert error["store_request_id"] == _REQUEST_ID
    assert [error[field] for field in _OBJECT] == ["report.json", key, sha256]
    assert error["message"] == (
        f"report.json (key {key}, sha256 {sha256}): presigned PUT was rejected: "
        f"HTTP {status} ({store_code}), request {_REQUEST_ID}"
    )
    assert _answers(sent) == [status] * 3 and len(_presigns(broker)) == 1
    assert len(sleeps) == 2 and _within_the_caps(sleeps)  # none after the last
    assert broker.objects == {} and not manifest.exists()


def test_the_last_answer_is_the_one_reported(
    broker, report, tmp_path, capsys, monkeypatch, sleeps
):
    sent = _script_uploads(monkeypatch, [503, 503, 500])

    code, payload = _put(report, tmp_path / "m.json", capsys)

    assert code == 1 and _answers(sent) == [503, 503, 500]
    error = payload["error"]
    assert (error["http_status"], error["store_code"]) == (500, "InternalError")
    assert error["attempts"] == 3


def test_an_exhausted_503_whose_last_body_cannot_be_read_reports_null_tokens(
    broker, report, tmp_path, capsys, monkeypatch, sleeps
):
    seen = _reject_uploads(
        monkeypatch, 503, body=_s3_error("SlowDown"), stall_body_on=3
    )
    manifest = tmp_path / "m.json"

    code, payload = _put(report, manifest, capsys)

    assert code == 1 and seen == [503] * 3
    error = payload["error"]
    assert (error["code"], error["http_status"]) == ("transfer_failed", 503)
    assert error["store_code"] is None and error["store_request_id"] is None
    assert error["attempts"] == 3 and error["name"] == "report.json"
    assert error["message"].endswith("presigned PUT was rejected: HTTP 503")
    assert broker.objects == {} and not manifest.exists()


def test_exhausted_retries_stop_at_that_file_and_leave_the_manifest_untouched(
    broker, tmp_path, capsys, monkeypatch, sleeps
):
    """A manifest from an earlier put, then three files of which the second
    is throttled for good: the first stays stored, the third is never
    presigned or sent, and the manifest keeps its bytes."""
    earlier = tmp_path / "earlier.log"
    earlier.write_bytes(b"published by an earlier run\n")
    manifest = tmp_path / "m.json"
    assert _put(earlier, manifest, capsys)[0] == 0
    before = manifest.read_bytes()
    files = [tmp_path / name for name in ("request.json", "run.log", "sim.log")]
    for path in files:
        path.write_bytes(f"contents of {path.name}\n".encode())
    digests = [_sha(path.read_bytes()) for path in files]
    keys = [_key(REPO, digest) for digest in digests]
    sent = _script_uploads(monkeypatch, [503] * 3, only=keys[1])

    code, payload = _put_many(files, manifest, capsys)

    assert code == 1
    error = payload["error"]
    assert [error[field] for field in _OBJECT] == ["run.log", keys[1], digests[1]]
    assert (error["http_status"], error["attempts"]) == (503, 3)
    throttled = [(keys[1], 503)] * 3
    assert [(put.key, put.answer) for put in sent] == [(keys[0], 200), *throttled]
    assert [body["sha256"] for body in _presigns(broker)[1:]] == digests[:2]
    assert manifest.read_bytes() == before
    assert broker.objects == {
        _key(REPO, _sha(earlier.read_bytes())): earlier.read_bytes(),
        keys[0]: files[0].read_bytes(),
    }


# --- Mixed failures: one budget of attempts per presigned URL ---
def test_a_dropped_connection_and_two_503s_are_the_three_attempts(
    broker, report, tmp_path, capsys, monkeypatch, sleeps
):
    sent = _script_uploads(monkeypatch, [DROP, 503, 503])
    manifest = tmp_path / "m.json"

    code, payload = _put(report, manifest, capsys)

    assert code == 1
    assert _answers(sent) == [DROP, 503, 503] and len(_presigns(broker)) == 1
    assert len(sleeps) == 2 and _within_the_caps(sleeps)
    error = payload["error"]
    assert (error["http_status"], error["store_code"]) == (503, "SlowDown")
    assert error["attempts"] == 3 and error["name"] == "report.json"
    assert broker.objects == {} and not manifest.exists()


def test_a_503_and_a_dropped_connection_leave_one_attempt_that_can_succeed(
    broker, report, tmp_path, capsys, monkeypatch, sleeps
):
    sent = _script_uploads(monkeypatch, [503, DROP])
    manifest = tmp_path / "m.json"

    code, payload = _put(report, manifest, capsys)

    assert code == 0, payload
    assert _answers(sent) == [503, DROP, 200] and len(_presigns(broker)) == 1
    assert sent[0].request == sent[1].request == sent[2].request
    assert len(sleeps) == 2 and _within_the_caps(sleeps)
    assert list(broker.objects.values()) == [report.read_bytes()]
    assert json.loads(manifest.read_text())["entries"] == payload["entries"]


def test_two_503s_then_a_dropped_connection_end_as_a_transport_failure(
    broker, report, tmp_path, capsys, monkeypatch, sleeps
):
    """The last attempt's failure is the error: the store never answered it,
    so the error carries the attempt count and no store answer."""
    sent = _script_uploads(monkeypatch, [503, 503, DROP])
    manifest = tmp_path / "m.json"

    code, payload = _put(report, manifest, capsys)

    assert code == 1
    assert _answers(sent) == [503, 503, DROP] and len(_presigns(broker)) == 1
    assert len(sleeps) == 2 and _within_the_caps(sleeps)
    error = payload["error"]
    assert error["code"] == "transfer_failed" and error["attempts"] == 3
    assert error["message"] == "presigned PUT transfer failed: RemoteDisconnected"
    assert "http_status" not in error
    assert broker.objects == {} and not manifest.exists()


def test_a_503_then_a_403_is_final_with_no_fresh_presign(
    broker, report, tmp_path, capsys, monkeypatch, sleeps
):
    """Only a 403 on the first wire PUT is presigned again. After a retry it
    ends the upload: two PUTs, one presign, and no attempt count, since the
    attempts did not run out."""
    sent = _script_uploads(monkeypatch, [503, 403])
    manifest = tmp_path / "m.json"

    code, payload = _put(report, manifest, capsys)

    assert code == 1
    assert _answers(sent) == [503, 403] and len(_presigns(broker)) == 1
    assert len(sleeps) == 1 and _within_the_caps(sleeps)
    error = payload["error"]
    assert (error["http_status"], error["store_code"]) == (403, "AccessDenied")
    assert "attempts" not in error and error["name"] == "report.json"
    assert broker.objects == {} and not manifest.exists()


@pytest.mark.parametrize("stored", [True, False], ids=["recovers", "exhausted"])
def test_a_fresh_presign_has_three_attempts_of_its_own(
    broker, report, tmp_path, capsys, monkeypatch, sleeps, stored
):
    """A 403 on the first wire PUT earns a fresh URL with no backoff, and the
    budget is per URL: the fresh one can be throttled twice and still take
    the file, and fails only after three attempts of its own."""
    script: list[int | str] = [403, 503, 503] + ([] if stored else [503])
    sent = _script_uploads(monkeypatch, script)
    manifest = tmp_path / "m.json"

    code, payload = _put(report, manifest, capsys)

    assert _answers(sent) == script + ([200] if stored else [])
    assert len(_presigns(broker)) == 2
    assert len(sleeps) == 2 and _within_the_caps(sleeps)  # from the first cap again
    if stored:
        assert code == 0, payload
        assert list(broker.objects.values()) == [report.read_bytes()]
        assert manifest.exists()
    else:
        assert code == 1
        error = payload["error"]
        assert (error["http_status"], error["attempts"]) == (503, 3)
        assert broker.objects == {} and not manifest.exists()


# --- What is not retried ---
def test_a_get_answered_503_is_attempted_once(
    broker, report, tmp_path, capsys, monkeypatch, sleeps
):
    """A download is never sent again, whatever the store answers: one GET,
    one presign, no backoff and no attempt count."""
    manifest = tmp_path / "m.json"
    assert _put(report, manifest, capsys)[0] == 0
    asked = _refuse_downloads(monkeypatch, 503)

    out = tmp_path / "o"
    argv = ["artifact", "get", str(manifest), "-o", str(out), "--format", "json"]
    code, _, err = _run(argv, capsys)

    assert code == 1
    error = json.loads(err)["error"]
    assert error["code"] == "transfer_failed" and error["http_status"] == 503
    assert "attempts" not in error and "name" not in error
    assert len(asked) == 1 and len(_presigns(broker, "get")) == 1 and sleeps == []
    assert not out.exists()


# --- The mechanics, with the connection stubbed ---
def _stub_connection(monkeypatch, events: list, answer) -> store.Presigned:
    """Stub the connection so every attempt records where the body stood
    when it was sent and when its connection was closed, with the backoff
    recorded at its whole cap. ``answer`` makes each attempt's response."""

    class Conn:
        def request(self, method, target, body, headers):
            events.append(body.tell())
            body.read()  # http.client drains the file to send it

        def getresponse(self):
            return answer()

        def close(self):
            events.append("closed")

    monkeypatch.setattr(av, "_connection", lambda parts, timeout: Conn())
    monkeypatch.setattr(av, "_jitter", lambda cap: cap)  # the whole cap, so it shows
    monkeypatch.setattr(av, "_sleep", events.append)
    key = _key(REPO, _sha(b"payload"))
    return store.Presigned(key, False, method="PUT", url=f"http://x/s3/k?{SECRET}")


def test_each_retry_rewinds_the_file_and_backs_off_on_a_closed_connection(monkeypatch):
    """Every attempt starts at byte 0 on a connection of its own, which is
    closed before the backoff that precedes the next one; the caps are the
    transport retry's, and nothing is slept after the last attempt."""
    events: list[str | float] = []

    class Busy:
        status = 503

        def read(self, amount):
            return _s3_error("SlowDown")

    answer = _stub_connection(monkeypatch, events, Busy)

    with pytest.raises(store.ArtifactError) as excinfo:
        artifact_put._put(answer, io.BytesIO(b"payload"), 7)

    assert excinfo.value.code == "transfer_failed"
    assert excinfo.value.details == {
        "http_status": 503,
        "store_code": "SlowDown",
        "store_request_id": _REQUEST_ID,
        "attempts": 3,
    }
    assert "fake0secret" not in str(excinfo.value)
    assert events == [0, "closed", 1.0, 0, "closed", 4.0, 0, "closed"]


@pytest.mark.parametrize(
    ("first", "expected"),
    [(2, [0, "closed", 4.0, 0, "closed"]), (3, [0, "closed"])],
    ids=["second", "last"],
)
def test_transfer_resumes_the_schedule_at_the_attempt_it_is_given(
    monkeypatch, first, expected
):
    """A caller that has spent attempts passes where to resume: the remaining
    attempts keep their place in the backoff schedule and the error counts
    every attempt, not only the ones this call made."""
    events: list[str | float] = []

    def stalled():
        raise TimeoutError("the connection stalled")

    answer = _stub_connection(monkeypatch, events, stalled)

    with pytest.raises(store.ArtifactError) as excinfo:
        av._transfer(answer, "PUT", io.BytesIO(b"payload"), 7, None, first)

    assert excinfo.value.details == {"attempts": 3}
    assert events == expected
