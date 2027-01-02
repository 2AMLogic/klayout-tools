"""The test store's own rules (issue #12467), beneath what
``test_artifact_test_store.py`` shows a consumer:

- it listens on the loopback interface only, on a free port when asked, and
  ``klt artifact test-store`` reports where in machine-readable form;
- a client that would not mark its reports is refused, so no unmarked report
  can be made against it;
- ``faults.json`` is checked against a schema, and a file that is not valid
  fails every request: a misspelt fault never reads as a healthy store;
- nothing it is sent can be written outside its directory or stored under a
  key the bytes do not hash to, and it logs no request.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import logging
import signal
import threading
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

from klayout_tools import artifact_test_store as ts
from klayout_tools import artifact_verify as av
from klayout_tools.cli import artifact_test_store_cmd, main

REPO = "acme/widgets"
PAYLOAD = b'{"status": "clean"}\n'
SHA = hashlib.sha256(PAYLOAD).hexdigest()
KEY = ts.object_key(REPO, SHA)
DECLARED = {av.TEST_STORE_HEADER: "1"}


@pytest.fixture
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    for name in (av.ENV_BROKER, "LOOM_SWEEP_ID", "LOOM_REPO"):
        monkeypatch.delenv(name, raising=False)
    with ts.StoreServer(str(tmp_path / "store")) as running:
        yield running


@pytest.fixture(autouse=True)
def nothing_logged(caplog: pytest.LogCaptureFixture, capsys):
    """The store logs no request and prints nothing, a failed one included."""
    caplog.set_level(logging.DEBUG)
    yield
    assert ts.SIGNATURE_PARAM not in caplog.text
    out, err = capsys.readouterr()
    assert ts.SIGNATURE_PARAM not in out + err


def _request(
    server: ts.StoreServer,
    method: str,
    path: str,
    body: bytes = b"",
    headers: dict[str, str] | None = None,
) -> tuple[int, bytes]:
    conn = http.client.HTTPConnection(ts.HOST, server.port, timeout=10)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


def _call(
    server: ts.StoreServer, op: str, body: Any, headers: dict[str, str] = DECLARED
) -> tuple[int, dict[str, Any]]:
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    status, answer = _request(
        server, "POST", f"{av.TEST_STORE_PATH}/v1/{op}", raw, headers
    )
    return status, json.loads(answer)


def _body(**overrides: Any) -> dict[str, Any]:
    return {"kind": "evidence", "repo": REPO, "sha256": SHA, **overrides}


def _signed(server: ts.StoreServer, key: str = KEY) -> str:
    parts = urlsplit(server._url(key))
    return f"{parts.path}?{parts.query}"


def _put_object(server: ts.StoreServer) -> Path:
    status, _ = _request(server, "PUT", _signed(server), PAYLOAD)
    assert status == 200
    return Path(server.object_path(KEY))


def test_it_listens_on_loopback_only_and_takes_a_free_port(server, tmp_path):
    assert server._http.server_address[0] == "127.0.0.1"
    assert server.port > 0
    assert server.broker_url == f"http://127.0.0.1:{server.port}/klt-test-store"
    # The URL alone tells the client what it is talking to.
    assert av.BrokerClient(server.broker_url).test_store is True
    assert av.BrokerClient(server.broker_url + "/").test_store is True
    assert av.BrokerClient(f"http://127.0.0.1:{server.port}").test_store is False
    assert av.BrokerClient("http://127.0.0.1:1/not-klt-test-store").test_store is False

    with ts.StoreServer(str(tmp_path / "other")) as other:
        assert other.port not in (0, server.port)
    with pytest.raises(OSError):
        ts.StoreServer(str(tmp_path / "third"), port=server.port)


def test_a_client_that_would_not_mark_its_reports_is_refused(server):
    """An older ``klt`` or vendored verifier sends no test-store header, and a
    client given the address without the marked path sends none either."""
    for headers in ({}, {av.TEST_STORE_HEADER: "0"}):
        status, answer = _call(server, "stat", _body(), headers)
        assert (status, answer["error"]) == (400, "test_store_undeclared")

    old = av.BrokerClient(server.broker_url)
    del old._run_headers[av.TEST_STORE_HEADER]
    plain = av.BrokerClient(f"http://127.0.0.1:{server.port}")
    for client in (old, plain):
        with pytest.raises(av.ArtifactError) as refused:
            client.presign("stat", "evidence", REPO, SHA)
        assert refused.value.code == "broker_refused"
        assert refused.value.details["broker_error"] == "test_store_undeclared"


def test_the_broker_side_answers_the_wire_contract(server):
    assert _call(server, "stat", _body()) == (
        200,
        {"key": KEY, "exists": False, "size": None},
    )
    assert _call(server, "get", _body())[0] == 404
    status, put = _call(server, "put", _body(size=len(PAYLOAD)))
    assert status == 200
    assert set(put) == {"key", "url", "method", "headers", "exists"}
    assert (put["method"], put["exists"]) == ("PUT", False)
    assert put["url"].startswith(f"{server.broker_url}/objects/{KEY}?")

    stored = _put_object(server)
    assert stored.read_bytes() == PAYLOAD
    assert not list(stored.parent.glob(".upload-*"))
    assert _call(server, "put", _body(size=len(PAYLOAD))) == (
        200,
        {"key": KEY, "exists": True},
    )
    assert _call(server, "stat", _body())[1]["size"] == len(PAYLOAD)
    status, get = _call(server, "get", _body())
    assert (get["method"], get["size"]) == ("GET", len(PAYLOAD))
    path = urlsplit(get["url"])
    assert _request(server, "GET", f"{path.path}?{path.query}") == (200, PAYLOAD)

    assert _call(server, "delete", _body()) == (200, {"key": KEY, "deleted": True})
    assert _call(server, "delete", _body()) == (200, {"key": KEY, "deleted": False})
    assert not stored.exists()


@pytest.mark.parametrize(
    ("op", "body"),
    [
        ("stat", b"{not json"),
        ("stat", ["a", "list"]),
        ("stat", _body(kind="transcript")),
        ("stat", _body(sha256="ABC")),
        ("stat", _body(sha256=SHA + "\n")),
        ("stat", _body(sha256=7)),
        ("stat", _body(repo="../widgets")),
        ("stat", _body(repo=None)),
        ("put", _body()),
        ("put", _body(size=0)),
        ("put", _body(size=True)),
        ("stat", b" " * ((1 << 20) + 1)),
    ],
)
def test_a_malformed_broker_call_is_a_bad_request(server, op, body):
    status, answer = _call(server, op, body)

    assert (status, answer["error"]) == (400, "bad_request")


@pytest.mark.parametrize("path", ["/v1/stat", "/klt-test-store/v1/rename", "/"])
def test_an_unknown_route_is_not_found(server, path):
    status, answer = _request(server, "POST", path, b"{}", DECLARED)

    assert status == 404
    assert json.loads(answer)["error"] == "not_found"


def test_only_a_request_this_run_signed_reaches_an_object(server, tmp_path):
    stored = _put_object(server)
    signed = _signed(server)
    secret = tmp_path / "outside.txt"
    secret.write_text("not the store's to serve")
    forged = [
        signed.split("?")[0],
        signed.split("?")[0] + f"?{ts.SIGNATURE_PARAM}=guess",
        f"/objects/{KEY}?{signed.split('?')[1]}",
        _signed(server, "evidence/acme__widgets/../../../outside.txt"),
        _signed(server, f"evidence/acme__widgets/{SHA[:2]}/{SHA}/extra"),
        _signed(server, "faults.json"),
    ]
    for path in forged:
        for method in ("GET", "PUT"):
            status, answer = _request(server, method, path, PAYLOAD)
            assert (status, answer) == (
                403,
                b"<Error><Code>AccessDenied</Code></Error>",
            )
    assert stored.read_bytes() == PAYLOAD
    assert sorted(p.name for p in tmp_path.iterdir()) == ["outside.txt", "store"]


def test_bytes_that_do_not_hash_to_the_key_are_not_stored(server):
    status, answer = _request(server, "PUT", _signed(server), b"other bytes")

    assert (status, answer) == (400, b"<Error><Code>BadDigest</Code></Error>")
    assert not Path(server.object_path(KEY)).exists()
    # A key whose object is not there is a store-level 404.
    assert _request(server, "GET", _signed(server))[0] == 404


FULL = {
    "refuse": {"status": 503, "error": "e", "message": "m", "ops": ["put", "stat"]},
    "stat_size": 0,
    "wrong_key": False,
    "download_status": 500,
    "download_short": True,
    "upload_status": 403,
}


@pytest.mark.parametrize(
    ("faults", "problem"),
    [
        ([], "faults.json must hold a JSON object"),
        ({"refuse_all": True, "zzz": 1}, "unknown fault(s) refuse_all, zzz"),
        ({"refuse": 403}, "refuse must be an object"),
        ({"refuse": {}}, "refuse.status must be an HTTP status from 400 to 599"),
        ({"refuse": {"status": 200}}, "refuse.status must be an HTTP status"),
        ({"refuse": {"status": True}}, "refuse.status must be an HTTP status"),
        ({"refuse": {"status": 403, "code": "x"}}, "refuse has unknown field(s) code"),
        ({"refuse": {"status": 403, "error": 1}}, "refuse.error must be a string"),
        ({"refuse": {"status": 403, "message": 1}}, "refuse.message must be a string"),
        ({"refuse": {"status": 403, "ops": []}}, "refuse.ops must list one or more"),
        ({"refuse": {"status": 403, "ops": "put"}}, "refuse.ops must list one or more"),
        ({"refuse": {"status": 403, "ops": ["rename"]}}, "refuse.ops must list one"),
        ({"refuse": {"status": 403, "ops": [{}]}}, "refuse.ops must list one"),
        ({"refuse": {"status": 403, "ops": ["put", []]}}, "refuse.ops must list"),
        ({"refuse": {"status": 403, "ops": [None]}}, "refuse.ops must list one"),
        ({"stat_size": -1}, "stat_size must be a non-negative integer"),
        ({"stat_size": "7"}, "stat_size must be a non-negative integer"),
        ({"wrong_key": "yes"}, "wrong_key must be true or false"),
        ({"download_short": 1}, "download_short must be true or false"),
        ({"download_status": 200}, "download_status must be an HTTP status"),
        ({"upload_status": "403"}, "upload_status must be an HTTP status"),
    ],
)
def test_fault_problems_names_what_is_wrong(faults, problem):
    assert ts.fault_problems(FULL) == []
    assert ts.fault_problems({}) == []
    assert any(problem in found for found in ts.fault_problems(faults))


@pytest.mark.parametrize(
    "text",
    [
        '{"refuse_all": true}',
        "{not json",
        '{"refuse": {"status": 200}}',
        "[]",
        '{"refuse": {"status": 403, "ops": [{}]}}',
        '{"refuse": {"status": 403, "ops": [["put"]]}}',
        pytest.param("[" * 200_000, id="nested-too-deeply"),
    ],
)
def test_an_invalid_faults_file_fails_every_request(server, text):
    """Fail closed: a fault the store does not understand is never a healthy
    store, on the broker's side or the object store's. Nor is it a dropped
    connection, which the client would report as ``broker_unreachable``."""
    stored = _put_object(server)
    Path(server.directory, "faults.json").write_text(text)

    for op in ts.BROKER_OPS:
        status, answer = _call(server, op, _body(size=len(PAYLOAD)))
        assert (status, answer["error"]) == (500, "test_store_bad_faults")
        assert answer["message"]
    for method in ("GET", "PUT"):
        status, answer = _request(server, method, _signed(server), PAYLOAD)
        assert status == 500
        assert answer == b"<Error><Code>TestStoreBadFaults</Code></Error>"
    assert stored.exists()  # the refused delete deleted nothing


def test_a_fault_is_read_on_every_request(server):
    _put_object(server)
    faults = Path(server.directory, "faults.json")

    faults.write_text(json.dumps({"refuse": {"status": 429}}))
    conn = http.client.HTTPConnection(ts.HOST, server.port, timeout=10)
    conn.request("POST", f"{av.TEST_STORE_PATH}/v1/stat", b"{}", DECLARED)
    throttled = conn.getresponse()
    assert (throttled.status, throttled.getheader("Retry-After")) == (429, "0")
    conn.close()

    faults.write_text(json.dumps({"download_short": True}))
    conn = http.client.HTTPConnection(ts.HOST, server.port, timeout=10)
    conn.request("GET", _signed(server))
    short = conn.getresponse()
    assert short.getheader("Content-Length") == str(len(PAYLOAD))
    with pytest.raises(http.client.IncompleteRead) as cut:
        short.read()
    assert cut.value.partial == PAYLOAD[: len(PAYLOAD) // 2]
    conn.close()

    faults.unlink()
    assert _call(server, "stat", _body())[0] == 200
    assert _request(server, "GET", _signed(server)) == (200, PAYLOAD)


def test_a_request_that_fails_in_the_store_prints_nothing(server, monkeypatch, capsys):
    def broken(self, op, body):
        raise RuntimeError(f"boom {server._signature}")

    monkeypatch.setattr(ts.StoreServer, "answer", broken)

    with pytest.raises(av.ArtifactError) as dropped:
        av.BrokerClient(server.broker_url).presign("stat", "evidence", REPO, SHA)

    assert dropped.value.code == "broker_unreachable"
    assert capsys.readouterr() == ("", "")


def _serve(monkeypatch, capsys, *argv: str) -> tuple[int, str, str]:
    """Run ``klt artifact test-store`` with a Ctrl-C the moment it serves."""

    def interrupted(self):
        raise KeyboardInterrupt

    monkeypatch.setattr(ts.StoreServer, "serve_forever", interrupted)
    code = main(["artifact", "test-store", *argv])
    out, err = capsys.readouterr()
    return code, out, err


def test_the_command_reports_its_broker_url_on_one_json_line(
    tmp_path, monkeypatch, capsys
):
    directory = tmp_path / "made" / "store"
    handler = signal.getsignal(signal.SIGTERM)

    code, out, err = _serve(
        monkeypatch, capsys, "--dir", str(directory), "--format", "json"
    )

    assert (code, err) == (0, "")
    assert out.count("\n") == 1  # a reader needs one readline(), not the end of file
    report = json.loads(out)
    assert set(report) == {
        "schema_version",
        "status",
        "test_store",
        "broker",
        "dir",
        "port",
        "pid",
    }
    assert (report["schema_version"], report["status"]) == (1, "serving")
    assert report["test_store"] is True
    assert report["broker"] == f"http://127.0.0.1:{report['port']}/klt-test-store"
    assert report["dir"] == str(directory)
    assert (directory / "objects").is_dir()
    assert signal.getsignal(signal.SIGTERM) is handler  # put back on the way out


def test_the_command_in_text_prints_the_url_alone_on_the_first_line(
    tmp_path, monkeypatch, capsys
):
    code, out, err = _serve(monkeypatch, capsys, "--dir", str(tmp_path / "store"))

    assert (code, err) == (0, "")
    url, notice = out.splitlines()
    assert url.startswith("http://127.0.0.1:") and url.endswith("/klt-test-store")
    assert notice.startswith("test store: not evidence storage; serving ")


def test_the_command_fails_when_it_cannot_start(server, tmp_path, monkeypatch, capsys):
    in_use = ["--dir", str(tmp_path / "s"), "--port", str(server.port)]
    code, out, err = _serve(monkeypatch, capsys, *in_use, "--format", "json")
    assert (code, out) == (1, "")
    error = json.loads(err)["error"]
    assert (error["command"], error["code"]) == (
        "artifact test-store",
        "test_store_failed",
    )

    blocker = tmp_path / "file"
    blocker.write_text("not a directory")
    code, out, err = _serve(monkeypatch, capsys, "--dir", str(blocker / "store"))
    assert (code, out) == (1, "")
    assert err.startswith("klt artifact test-store: cannot start the test store: ")


@pytest.mark.parametrize("port", ["-1", "65536"])
def test_a_port_out_of_range_is_a_store_that_cannot_start(
    tmp_path, monkeypatch, capsys, port
):
    directory = tmp_path / "store"
    argv = ["--dir", str(directory), "--port", port]

    code, out, err = _serve(monkeypatch, capsys, *argv, "--format", "json")

    assert (code, out) == (1, "")
    error = json.loads(err)["error"]
    assert error["code"] == "test_store_failed"
    assert error["message"].endswith(f"port {port} is not from 0 to 65535")
    assert not directory.exists()  # refused before anything is made


@pytest.mark.parametrize("port", [0, 65535])
def test_a_port_at_either_end_of_the_range_is_bound(tmp_path, monkeypatch, port):
    """Seen at the bind, not by taking port 65535, which the host may be using."""
    bound = []

    def bind(address, handler):
        bound.append(address)
        raise OSError("not taken by this test")

    monkeypatch.setattr(ts, "_HttpServer", bind)
    with pytest.raises(OSError, match="not taken by this test"):
        ts.StoreServer(str(tmp_path / "store"), port=port)
    assert bound == [("127.0.0.1", port)]


def test_a_store_stopped_as_soon_as_it_reports_exits_cleanly(
    tmp_path, monkeypatch, capsys
):
    """A harness may send SIGTERM the moment it has read the report, before the
    serve loop runs: the handler is there by then, and the port is freed."""
    before = signal.getsignal(signal.SIGTERM)
    emit = artifact_test_store_cmd.emit_success

    def emit_then_terminate(*args):
        emit(*args)
        # Checked first: without a handler the signal would end this test run.
        assert signal.getsignal(signal.SIGTERM) is not before
        signal.raise_signal(signal.SIGTERM)

    def never(self):
        raise AssertionError("served after SIGTERM")

    monkeypatch.setattr(artifact_test_store_cmd, "emit_success", emit_then_terminate)
    monkeypatch.setattr(ts.StoreServer, "serve_forever", never)

    argv = ["--dir", str(tmp_path / "store"), "--format", "json"]
    assert main(["artifact", "test-store", *argv]) == 0

    out, err = capsys.readouterr()
    assert err == ""
    assert signal.getsignal(signal.SIGTERM) is before
    ts.StoreServer(str(tmp_path / "next"), port=json.loads(out)["port"]).close()


def test_sigterm_ends_the_serve_loop_only_from_the_main_thread():
    handler = signal.getsignal(signal.SIGTERM)

    with pytest.raises(KeyboardInterrupt):
        with artifact_test_store_cmd._sigterm_interrupts():
            signal.raise_signal(signal.SIGTERM)
    assert signal.getsignal(signal.SIGTERM) is handler

    ran = []

    def elsewhere():
        with artifact_test_store_cmd._sigterm_interrupts():
            ran.append(signal.getsignal(signal.SIGTERM) is handler)

    thread = threading.Thread(target=elsewhere)
    thread.start()
    thread.join()
    assert ran == [True]
