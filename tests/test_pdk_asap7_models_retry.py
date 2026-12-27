"""Retries of a transiently failed ASAP7 model fetch (issue #11414).

The failure half of ``test_pdk_asap7_models.py``, on the same hermetic fixture
upstream: here a localhost mirror answers scripted status codes or cuts a body
short, or a scripted ``fetch`` raises, and every backoff wait is recorded
rather than slept. No external network.
"""

from __future__ import annotations

import errno
import hashlib
import http.client
import threading
import urllib.error
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from itertools import pairwise
from pathlib import Path

import pytest

from klayout_tools import pdk_asap7_models as models
from klayout_tools.pdk_asap7_models import PinnedModel, acquire_asap7_models
from test_pdk_asap7_models import (
    INVBUF,
    _model_bytes,
    _run_json,
    _verilog,
    isolate,
    make_upstream,
    upstream_folder,
)

UNREACHABLE = "http://127.0.0.1:9/Verilog"


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    isolate(monkeypatch, tmp_path)


@pytest.fixture(autouse=True)
def sleeps(monkeypatch):
    """Every backoff wait, in order: recorded, never slept."""
    recorded: list[float] = []
    monkeypatch.setattr(models, "sleep", recorded.append)
    return recorded


@pytest.fixture
def upstream(tmp_path, monkeypatch):
    return make_upstream(tmp_path, monkeypatch)


#: The pin table of the fixture's bytes, for expectations fixed at import time.
FIXTURE_PINS = tuple(
    PinnedModel(model.name, hashlib.sha256(_model_bytes(model)).hexdigest())
    for model in models.PINNED_MODELS
)
OTHER_BYTES = b"module other; endmodule\n"


class _Cut(int):
    """A scripted answer: 200 and the full ``Content-Length``, but only this
    many bytes of the body before the connection closes."""


class _MirrorHandler(BaseHTTPRequestHandler):
    """One request: logged, then given the next scripted answer for that
    file or, once its script is used up, the file's bytes."""

    def do_GET(self):
        mirror: _Mirror = self.server
        name = self.path.rsplit("/", 1)[-1]
        mirror.requests.append(name)
        script = mirror.script.get(name)
        answer = script.pop(0) if script else 200
        code = 200 if isinstance(answer, _Cut) else answer
        path = mirror.folder / name
        body = path.read_bytes() if code == 200 and path.is_file() else b"mirror\n"
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body[:answer] if isinstance(answer, _Cut) else body)

    def log_message(self, *args):
        pass


class _Mirror(HTTPServer):
    """A localhost mirror of a ``Verilog/`` directory that logs every request
    and gives each scripted file its answers (status codes or cuts), in order."""

    def __init__(self, folder: Path, script: dict[str, list[int]] | None = None):
        # Set first: HTTPServer's own __init__ binds and listens at once.
        self.folder = folder
        self.script = {name: list(codes) for name, codes in (script or {}).items()}
        self.requests: list[str] = []
        super().__init__(("127.0.0.1", 0), _MirrorHandler)


@contextmanager
def mirror_of(folder: Path, script: dict[str, list[int]] | None = None):
    """Serve ``folder`` over HTTP on localhost; yields the running mirror."""
    server = _Mirror(folder, script)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def _mirror_url(mirror: _Mirror) -> str:
    return f"http://127.0.0.1:{mirror.server_port}"


class _Scripted:
    """A ``fetch`` of ``folder``'s files that answers the requests for
    ``model`` with ``answers`` in order -- bytes to return or an exception to
    raise -- before serving it; every request is logged."""

    def __init__(self, folder: Path, model: str, answers: list) -> None:
        self.folder, self.model, self.answers = folder, model, list(answers)
        self.requests: list[str] = []

    def __call__(self, url: str, timeout: float) -> bytes:
        name = url.rsplit("/", 1)[-1]
        self.requests.append(name)
        answer = self.answers.pop(0) if name == self.model and self.answers else None
        if isinstance(answer, BaseException):
            raise answer
        return (self.folder / name).read_bytes() if answer is None else answer


def _http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("http://mirror/x.v", code, "scripted", None, None)


# --- a transient upstream failure is retried within the invocation ------------


def test_retry_policy_is_finite_doubling_and_bounded():
    assert models.FETCH_ATTEMPTS == 5
    assert models.FETCH_RETRY_DELAYS == (1.0, 2.0, 4.0, 8.0)
    assert len(models.FETCH_RETRY_DELAYS) == models.FETCH_ATTEMPTS - 1
    assert models.FETCH_RETRY_DELAYS[-1] == models.FETCH_BACKOFF_MAX_S
    assert all(
        later == 2 * earlier for earlier, later in pairwise(models.FETCH_RETRY_DELAYS)
    )


def test_one_transient_http_error_is_retried_within_the_invocation(
    tmp_path, capsys, upstream, sleeps
):
    url, pins = upstream
    order = [model.name for model in pins]
    folder = upstream_folder(tmp_path)
    with mirror_of(folder, {INVBUF: [503]}) as mirror:
        code, report, _ = _run_json(
            capsys, tmp_path / "cache", "--from", _mirror_url(mirror)
        )
    assert code == 0 and (report["cached"], report["fetched"]) == (0, 5)
    # Only the failing model is requested again; every other one once.
    assert mirror.requests == [*order[:2], INVBUF, *order[2:]]
    assert sleeps == [1.0]
    assert models.verify_root(Path(report["root"]), pins) == []


@pytest.mark.parametrize("code", [429, 500, 503, 599])
def test_transient_http_status_is_retried(tmp_path, upstream, sleeps, code):
    url, pins = upstream
    scripted = _Scripted(upstream_folder(tmp_path), INVBUF, [_http_error(code)])
    report = acquire_asap7_models(
        cache_dir=tmp_path / "cache", url_base=url, pins=pins, fetch=scripted
    )
    assert (report["cached"], report["fetched"]) == (0, 5)
    assert scripted.requests.count(INVBUF) == 2 and sleeps == [1.0]
    assert models.verify_root(Path(report["root"]), pins) == []


@pytest.mark.parametrize("sent", [0, 8])
def test_body_shorter_than_its_content_length_is_retried(
    tmp_path, capsys, upstream, sleeps, sent
):
    _, pins = upstream
    order = [model.name for model in pins]
    with mirror_of(upstream_folder(tmp_path), {INVBUF: [_Cut(sent)]}) as mirror:
        code, report, _ = _run_json(
            capsys, tmp_path / "cache", "--from", _mirror_url(mirror)
        )
    assert code == 0 and (report["cached"], report["fetched"]) == (0, 5)
    assert mirror.requests == [*order[:2], INVBUF, *order[2:]]
    assert sleeps == [1.0]
    assert models.verify_root(Path(report["root"]), pins) == []


def test_body_cut_short_on_every_attempt_exhausts_the_retries(
    tmp_path, capsys, upstream, sleeps
):
    cuts = [_Cut(8)] * models.FETCH_ATTEMPTS
    with mirror_of(upstream_folder(tmp_path), {INVBUF: cuts}) as mirror:
        code, error, _ = _run_json(
            capsys, tmp_path / "cache", "--from", _mirror_url(mirror)
        )
    assert code == 1 and error["error"]["code"] == "asap7_model_fetch_failed"
    assert error["error"]["reason"] == "IncompleteRead"
    assert mirror.requests.count(INVBUF) == models.FETCH_ATTEMPTS
    assert sleeps == [1.0, 2.0, 4.0, 8.0]
    assert not models.model_root(tmp_path / "cache").exists()


@pytest.mark.parametrize(
    "limit, served, expected",
    [
        (None, OTHER_BYTES, "asap7_model_digest_mismatch"),
        # AO's fixture fits under the lowered limit; INVBUF's does not.
        (64, None, "asap7_model_fetch_failed"),
    ],
    ids=["digest mismatch", "over the read limit"],
)
def test_complete_bad_http_response_ends_at_the_first_attempt(
    tmp_path, capsys, monkeypatch, upstream, sleeps, limit, served, expected
):
    folder = upstream_folder(tmp_path)
    if limit is not None:
        monkeypatch.setattr(models, "MAX_MODEL_BYTES", limit)
    if served is not None:
        (folder / INVBUF).write_bytes(served)
    with mirror_of(folder) as mirror:
        code, error, _ = _run_json(
            capsys, tmp_path / "cache", "--from", _mirror_url(mirror)
        )
    assert code == 1 and error["error"]["code"] == expected
    assert error["error"]["file"] == INVBUF
    assert mirror.requests.count(INVBUF) == 1 and sleeps == []


TRANSIENT_TRANSPORT = [
    pytest.param(
        ConnectionResetError(errno.ECONNRESET, "Connection reset by peer"), "ECONNRESET"
    ),
    pytest.param(
        ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused"), "ECONNREFUSED"
    ),
    pytest.param(TimeoutError(errno.ETIMEDOUT, "Connection timed out"), "ETIMEDOUT"),
    pytest.param(TimeoutError("The read operation timed out"), "TimeoutError"),
    pytest.param(
        http.client.RemoteDisconnected("Remote end closed connection without response"),
        "RemoteDisconnected",
    ),
    pytest.param(http.client.IncompleteRead(b"module partial;", 64), "IncompleteRead"),
]


@pytest.mark.parametrize("wrapped", [False, True], ids=["direct", "URLError.reason"])
@pytest.mark.parametrize(
    "failure, reason",
    TRANSIENT_TRANSPORT,
    ids=[case.values[1] for case in TRANSIENT_TRANSPORT],
)
def test_transient_transport_failure_is_retried(
    tmp_path, upstream, sleeps, failure, reason, wrapped
):
    url, pins = upstream
    answer = urllib.error.URLError(failure) if wrapped else failure
    scripted = _Scripted(upstream_folder(tmp_path), INVBUF, [answer])
    report = acquire_asap7_models(
        cache_dir=tmp_path / "cache", url_base=url, pins=pins, fetch=scripted
    )
    assert (report["cached"], report["fetched"]) == (0, 5)
    assert scripted.requests.count(INVBUF) == 2 and sleeps == [1.0]
    assert models.verify_root(Path(report["root"]), pins) == []


def test_exhausted_retries_report_the_final_attempt_and_publish_nothing(
    tmp_path, capsys, upstream, sleeps
):
    url, _ = upstream
    folder = upstream_folder(tmp_path)
    # Every attempt fails, the last one differently: that is the one named.
    codes = [500] * (models.FETCH_ATTEMPTS - 1) + [599]
    with mirror_of(folder, {INVBUF: codes}) as mirror:
        code, error, captured = _run_json(
            capsys, tmp_path / "cache", "--from", _mirror_url(mirror)
        )
    assert code == 1 and captured.out == ""
    assert error["error"] == {
        "command": "pdk asap7-models",
        "message": f"cannot fetch {INVBUF}: HTTP 599",
        "code": "asap7_model_fetch_failed",
        "file": INVBUF,
        "reason": "HTTP 599",
    }
    assert mirror.requests.count(INVBUF) == models.FETCH_ATTEMPTS
    assert sleeps == [1.0, 2.0, 4.0, 8.0]
    # No published root and no leftover stage: the writer's lock alone.
    root = models.model_root(tmp_path / "cache")
    assert set(root.parent.iterdir()) == {root.with_name(f".{root.name}.lock")}


PERMANENT_FAILURES = [
    pytest.param(
        lambda: _http_error(404),
        "asap7_model_fetch_failed",
        {"file": INVBUF, "reason": "HTTP 404"},
        id="HTTP 404",
    ),
    pytest.param(
        lambda: _http_error(403),
        "asap7_model_fetch_failed",
        {"file": INVBUF, "reason": "HTTP 403"},
        id="HTTP 403",
    ),
    pytest.param(
        lambda: urllib.error.URLError(FileNotFoundError(errno.ENOENT, "gone", "x.v")),
        "asap7_model_fetch_failed",
        {"file": INVBUF, "reason": "ENOENT"},
        id="missing file",
    ),
    pytest.param(
        lambda: http.client.BadStatusLine("not an HTTP status line"),
        "asap7_model_fetch_failed",
        {"file": INVBUF, "reason": "BadStatusLine"},
        id="malformed response",
    ),
    pytest.param(
        lambda: b"\0" * (models.MAX_MODEL_BYTES + 1),
        "asap7_model_fetch_failed",
        {"file": INVBUF, "reason": "too_large"},
        id="oversized",
    ),
    pytest.param(
        lambda: OTHER_BYTES,
        "asap7_model_digest_mismatch",
        {
            "file": INVBUF,
            "expected": FIXTURE_PINS[1].sha256,
            "actual": hashlib.sha256(OTHER_BYTES).hexdigest(),
        },
        id="digest mismatch",
    ),
]


@pytest.mark.parametrize("answer, code, details", PERMANENT_FAILURES)
def test_permanent_failure_ends_at_the_first_attempt_without_backoff(
    tmp_path, upstream, sleeps, answer, code, details
):
    url, pins = upstream
    assert pins == FIXTURE_PINS
    # A second answer would be served to any retry and make it fail otherwise.
    scripted = _Scripted(upstream_folder(tmp_path), INVBUF, [answer(), OTHER_BYTES])
    with pytest.raises(models.Asap7ModelsError) as exc_info:
        acquire_asap7_models(
            cache_dir=tmp_path / "cache", url_base=url, pins=pins, fetch=scripted
        )
    assert exc_info.value.code == code and exc_info.value.details == details
    assert scripted.requests.count(INVBUF) == 1 and sleeps == []
    root = models.model_root(tmp_path / "cache")
    assert set(root.parent.iterdir()) == {root.with_name(f".{root.name}.lock")}


def test_repair_retries_only_the_damaged_model(tmp_path, capsys, upstream, sleeps):
    url, pins = upstream
    cache = tmp_path / "cache"
    _, first, _ = _run_json(capsys, cache, "--from", url)
    (_verilog(first["root"]) / INVBUF).unlink()
    folder = upstream_folder(tmp_path)
    with mirror_of(folder, {INVBUF: [503]}) as mirror:
        code, repaired, _ = _run_json(capsys, cache, "--from", _mirror_url(mirror))
    assert code == 0 and repaired["root"] == first["root"]
    assert (repaired["cached"], repaired["fetched"]) == (4, 1)
    assert mirror.requests == [INVBUF, INVBUF] and sleeps == [1.0]
    assert models.verify_root(Path(repaired["root"]), pins) == []


def test_repair_that_cannot_succeed_names_the_file_and_returns_no_root(
    tmp_path, capsys, upstream, sleeps
):
    url, _ = upstream
    cache = tmp_path / "cache"
    _, first, _ = _run_json(capsys, cache, "--from", url)
    tampered = b"module tampered; endmodule\n"
    invbuf = _verilog(first["root"]) / INVBUF
    invbuf.write_bytes(tampered)
    code, error, captured = _run_json(capsys, cache, "--from", UNREACHABLE)
    assert code == 1 and captured.out == ""
    # The refused connection is transient: retried to the limit, still no root.
    assert sleeps == [1.0, 2.0, 4.0, 8.0]
    assert error["error"] == {
        "command": "pdk asap7-models",
        "message": f"cannot fetch {INVBUF}: ECONNREFUSED",
        "code": "asap7_model_fetch_failed",
        "file": INVBUF,
        "reason": "ECONNREFUSED",
    }
    # The damaged root is left as found, never returned, never half-rewritten.
    assert invbuf.read_bytes() == tampered
    root = models.model_root(cache)
    assert not list(root.parent.glob(f".{root.name}.replaced-*"))
