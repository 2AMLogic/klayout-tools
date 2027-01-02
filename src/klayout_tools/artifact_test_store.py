"""A loopback test store for ``klt artifact``: ``klt artifact test-store`` (issue
#12467).

A repo whose scripts call ``klt artifact put``, ``get`` and ``verify`` needs to
test how they handle a refusal, a missing object or corrupt bytes, and the
shared store can produce none of those on demand. This module is a stand-in
for it that ships in the wheel: one process that plays both the artifact
broker (``POST .../v1/{put,get,stat,delete,list}``, the wire contract in
``docs/cli/artifact.md``) and the object store behind its presigned URLs, over
a directory. The real client talks to it over HTTP, so every report, error
code and exit code a test sees is made by the code that talks to the real
store. Nothing here builds a report.

**It is not evidence storage.** Its URL ends in
:data:`~.artifact_verify.TEST_STORE_PATH`; a client that sees that path sends
:data:`~.artifact_verify.TEST_STORE_HEADER` and marks every report it makes
(``test_store: true``), and this server refuses a broker call without the
header. So a client that would not mark its reports -- an older ``klt``, an
older vendored ``artifact_verify.py`` -- cannot make one against it.

Layout of the directory:

- ``objects/<key>`` -- one file per stored object, at the broker's key
  (``evidence/<owner>__<name>/<aa>/<sha256>``). A test removes the file to
  make the object missing, or rewrites it to corrupt it.
- ``faults.json`` -- optional, read on every request: the failures the store
  is to produce (:func:`fault_problems` is its schema). A file that is not
  valid fails every request, so a misspelt fault never reads as a healthy
  store.

It listens on the loopback interface only, logs no request (a request line
holds a presigned URL), and signs its URLs with a value made per run.
"""

from __future__ import annotations

import base64
import errno
import hashlib
import json
import os
import secrets
import tempfile
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

from .artifact_test_store_files import (
    FAULTS_FILE,
    KEY_RE,
    OBJECTS_DIR,
    StoreFiles,
    object_parts,
)
from .artifact_verify import (
    _CHUNK,
    _SHA256_RE,
    CLIENT_KINDS,
    TEST_STORE_HEADER,
    TEST_STORE_PATH,
    ArtifactError,
    _is_int,
    check_repo,
    key_digest,
)

#: The only interface the store listens on.
HOST = "127.0.0.1"
MAX_PORT = 65535
#: The query parameter that signs a presigned URL. Its value is made per run.
SIGNATURE_PARAM = "X-Klt-Test-Signature"
BROKER_OPS = ("put", "get", "stat", "delete", "list")
#: Objects a ``list`` names with no ``limit``, and the most it may ask for.
DEFAULT_LIST_LIMIT = 100
MAX_LIST_LIMIT = 1000
#: The digest ``wrong_key`` answers with: a well-formed key for another object.
WRONG_DIGEST = "0" * 64
_MAX_REQUEST_BODY = 1 << 20
#: Every fault ``faults.json`` may name.
FAULTS = (
    "refuse",
    "stat_size",
    "wrong_key",
    "download_status",
    "download_short",
    "upload_status",
)
_REFUSE_FIELDS = ("status", "error", "message", "ops")


def _is_error_status(value: Any) -> bool:
    return _is_int(value) and 400 <= value <= 599


def _refuse_problems(refuse: Any) -> list[str]:
    if not isinstance(refuse, dict):
        return ["refuse must be an object"]
    problems = []
    if unknown := sorted(set(refuse) - set(_REFUSE_FIELDS)):
        problems.append(f"refuse has unknown field(s) {', '.join(unknown)}")
    if not _is_error_status(refuse.get("status")):
        problems.append("refuse.status must be an HTTP status from 400 to 599")
    for name in ("error", "message"):
        if name in refuse and not isinstance(refuse[name], str):
            problems.append(f"refuse.{name} must be a string")
    ops = refuse.get("ops", list(BROKER_OPS))
    # Membership by equality: an item of any JSON type, hashable or not, is judged.
    if not isinstance(ops, list) or not ops or any(o not in BROKER_OPS for o in ops):
        problems.append(f"refuse.ops must list one or more of {', '.join(BROKER_OPS)}")
    return problems


def fault_problems(faults: Any) -> list[str]:
    """Every way ``faults`` departs from the ``faults.json`` schema
    (``docs/cli/artifact.md``, "Forcing a failure"): an object whose fields
    are any of ``refuse`` (``{status, error?, message?, ops?}``: the broker
    refuses the listed calls, or all of them), ``stat_size`` (the size
    ``stat`` and ``list`` report), ``wrong_key`` (the broker answers another
    object's key), ``download_status`` and ``upload_status`` (the store's answer to a
    presigned GET or PUT) and ``download_short`` (the download stops halfway
    through)."""
    if not isinstance(faults, dict):
        return [f"{FAULTS_FILE} must hold a JSON object"]
    problems = []
    if unknown := sorted(set(faults) - set(FAULTS)):
        problems.append(f"unknown fault(s) {', '.join(unknown)}")
    if "refuse" in faults:
        problems += _refuse_problems(faults["refuse"])
    size = faults.get("stat_size", 0)
    if not _is_int(size) or size < 0:
        problems.append("stat_size must be a non-negative integer")
    for name in ("download_status", "upload_status"):
        if name in faults and not _is_error_status(faults[name]):
            problems.append(f"{name} must be an HTTP status from 400 to 599")
    for name in ("wrong_key", "download_short"):
        if not isinstance(faults.get(name, False), bool):
            problems.append(f"{name} must be true or false")
    return problems


def object_key(repo: str, sha256: str) -> str:
    """The key an object is stored under, spelt as the fleet broker spells it."""
    return f"evidence/{repo.replace('/', '__')}/{sha256[:2]}/{sha256}"


class _Refused(Exception):
    """A broker answer that is a refusal: ``{"error", "message"}`` and a status."""

    def __init__(self, status: int, error: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.payload = {"error": error, "message": message}


class StoreServer:
    """The test store over ``directory``, bound to the loopback interface.

    ``port`` 0 takes a free port. :attr:`broker_url` is what a client is given
    as ``--broker``. Use it as a context manager to serve from a background
    thread, or call :meth:`serve_forever` to serve from this one. A directory
    that cannot be made, or a port that cannot be bound, raises ``OSError``; a
    port outside 0 to :data:`MAX_PORT` does so before anything is created."""

    def __init__(self, directory: str, port: int = 0) -> None:
        if not 0 <= port <= MAX_PORT:
            # bind() raises OverflowError for these, which is no OSError.
            raise OSError(errno.EINVAL, f"port {port} is not from 0 to {MAX_PORT}")
        self.directory = os.path.abspath(directory)
        self.files = StoreFiles(self.directory)
        self._signature = f"{SIGNATURE_PARAM}={secrets.token_hex(16)}"
        self._thread: threading.Thread | None = None
        self._http = _HttpServer((HOST, port), _Handler)
        self._http.store = self
        self.port: int = self._http.server_address[1]
        self.broker_url = f"http://{HOST}:{self.port}{TEST_STORE_PATH}"

    def serve_forever(self) -> None:
        self._http.serve_forever()

    def close(self) -> None:
        """Stop serving and free the port. Safe to call twice."""
        if self._thread is not None:
            self._http.shutdown()
            self._thread.join()
            self._thread = None
        self._http.server_close()

    def __enter__(self) -> StoreServer:
        self._thread = threading.Thread(target=self.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def object_path(self, key: str) -> str:
        """Path for the test fixture. The server accesses files through StoreFiles."""
        return os.path.join(self.directory, OBJECTS_DIR, *object_parts(key))

    def faults(self) -> dict[str, Any]:
        """The faults in force: ``faults.json`` as it is now, ``{}`` without
        one. A file that cannot be read, or is not valid, refuses the request."""
        try:
            with self.files.open_read() as handle:
                faults = json.load(handle)
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, RecursionError) as exc:
            faults = None
            problems = [f"{FAULTS_FILE} cannot be read as JSON: {exc}"]
        else:
            problems = fault_problems(faults)
        if problems:
            raise _Refused(500, "test_store_bad_faults", "; ".join(problems))
        return faults

    def _url(self, key: str) -> str:
        return f"{self.broker_url}/{OBJECTS_DIR}/{key}?{self._signature}"

    def signed_key(self, request_path: str) -> str | None:
        """The key a presigned request names, or ``None`` when the request is
        not one this run signed."""
        parts = urlsplit(request_path)
        prefix = f"{TEST_STORE_PATH}/{OBJECTS_DIR}/"
        key = parts.path.removeprefix(prefix)
        if (
            not parts.path.startswith(prefix)
            or parts.query != self._signature
            or not KEY_RE.fullmatch(key)
        ):
            return None
        return key

    def answer(self, op: str, body: Any) -> dict[str, Any]:
        """The broker's success answer to ``op``; a refusal raises."""
        faults = self.faults()
        refuse = faults.get("refuse")
        if refuse is not None and op in refuse.get("ops", BROKER_OPS):
            raise _Refused(
                refuse["status"],
                refuse.get("error", "test_store_fault"),
                refuse.get("message", f"refused by the test store's {FAULTS_FILE}"),
            )
        repo, sha256 = _requested_object(op, body)
        if op == "list":
            return self._listing(repo, body, faults)
        key = object_key(repo, sha256)
        try:
            info = self.files.lookup(key, delete=op == "delete")
        except OSError as exc:
            raise _Refused(500, "test_store_bad_object", str(exc)) from exc
        present = info is not None
        named = object_key(repo, WRONG_DIGEST) if faults.get("wrong_key") else key
        if op == "stat":
            size = faults.get("stat_size", info.st_size) if info is not None else None
            return {"key": named, "exists": present, "size": size}
        if op == "delete":
            return {"key": named, "deleted": present}
        if op == "put":
            if present:
                return {"key": named, "exists": True}
            checksum = base64.b64encode(bytes.fromhex(sha256)).decode("ascii")
            return {
                "key": named,
                "url": self._url(key),
                "method": "PUT",
                "headers": {"x-amz-checksum-sha256": checksum},
                "exists": False,
            }
        if info is None:
            raise _Refused(404, "not_found", "no such object")
        return {
            "key": named,
            "url": self._url(key),
            "method": "GET",
            "exists": True,
            "size": info.st_size,
        }

    def _listing(self, repo: str, body: Any, faults: dict[str, Any]) -> dict[str, Any]:
        """The ``list`` answer: the repo's objects in key order, ``limit`` of
        them after the ``cursor``, and ``next`` when more follow."""
        try:
            stored = self.files.listing(repo.replace("/", "__"))
        except OSError as exc:
            raise _Refused(500, "test_store_bad_object", str(exc)) from exc
        later = [(key, size) for key, size in stored if key > body.get("cursor", "")]
        page = later[: body.get("limit") or DEFAULT_LIST_LIMIT]
        wrong = object_key(repo, WRONG_DIGEST) if faults.get("wrong_key") else None
        objects = [
            {"key": wrong or key, "size": faults.get("stat_size", size)}
            for key, size in page
        ]
        more = {"next": page[-1][0]} if len(later) > len(page) else {}
        return {"objects": objects, **more}


def _list_problem(body: dict[str, Any]) -> str | None:
    limit = body.get("limit", 0)
    if not _is_int(limit) or not 0 <= limit <= MAX_LIST_LIMIT:
        return f"limit must be 1 to {MAX_LIST_LIMIT}"
    return (
        None if isinstance(body.get("cursor", ""), str) else "cursor must be a string"
    )


def _requested_object(op: str, body: Any) -> tuple[str, str]:
    """``(repo, sha256)`` of a broker call's body, which must be the one the
    wire contract gives: anything else is a 400, as from the fleet broker.
    A ``list`` names no object: its ``sha256`` is ``""``."""
    problem = None
    if not isinstance(body, dict):
        problem = "the body is not a JSON object"
    elif body.get("kind") not in CLIENT_KINDS:
        problem = f"kind must be one of {', '.join(CLIENT_KINDS)}"
    elif op == "list":
        problem = _list_problem(body)
    elif not isinstance(body.get("sha256"), str) or not _SHA256_RE.fullmatch(
        body["sha256"]
    ):
        problem = "sha256 must be 64 lowercase hex digits"
    elif op == "put" and not (_is_int(body.get("size")) and body["size"] >= 1):
        problem = "size must be a positive integer"
    if problem is None:
        try:
            check_repo(body["repo"] if isinstance(body.get("repo"), str) else "")
        except ArtifactError as exc:
            problem = str(exc)
    if problem is not None:
        raise _Refused(400, "bad_request", problem)
    return body["repo"], "" if op == "list" else body["sha256"]


class _HttpServer(ThreadingHTTPServer):
    store: StoreServer

    def handle_error(self, request: Any, client_address: Any) -> None:
        """Say nothing of a request that failed: the default prints a
        traceback, and a client that hung up mid-answer is not news. The
        client sees the dropped connection and reports it."""


class _Handler(BaseHTTPRequestHandler):
    """One request. HTTP/1.0, so each answer ends with the connection and a
    download that stops short is a clean close."""

    server: _HttpServer
    server_version = "klt-test-store"

    def log_message(self, format: str, *args: Any) -> None:
        """Log nothing: a request line holds a presigned URL."""

    def _send(
        self,
        status: int,
        body: bytes,
        content_type: str = "application/json",
        headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _send_refusal(self, refused: _Refused) -> None:
        # A throttled client is told to retry at once, so its retries cost no time.
        headers = {"Retry-After": "0"} if refused.status == 429 else None
        self._send(
            refused.status, json.dumps(refused.payload).encode(), headers=headers
        )

    def _send_store_error(self, status: int, code: str) -> None:
        body = f"<Error><Code>{code}</Code></Error>".encode()
        self._send(status, body, "application/xml")

    def _content_length(self) -> int:
        value = self.headers.get("Content-Length", "")
        return int(value) if value.isdigit() else 0

    def _receive(self, sink: Callable[[bytes], object]) -> bool:
        """Feed the request body to ``sink``; whether every announced byte
        came. Each request is read to its end before it is answered: an answer
        sent over an unread body resets the connection, and the client then
        sees no answer at all."""
        left = self._content_length()
        while left > 0 and (chunk := self.rfile.read(min(left, _CHUNK))):
            sink(chunk)
            left -= len(chunk)
        return not left

    def do_POST(self) -> None:
        oversized = self._content_length() > _MAX_REQUEST_BODY
        chunks: list[bytes] = []
        self._receive((lambda chunk: None) if oversized else chunks.append)
        try:
            if self.headers.get(TEST_STORE_HEADER) != "1":
                raise _Refused(
                    400,
                    "test_store_undeclared",
                    "this is a klt test store: reach it at the broker URL it "
                    f"reported (ending in {TEST_STORE_PATH}) with a klt or "
                    "artifact_verify.py that marks test store reports",
                )
            prefix = f"{TEST_STORE_PATH}/v1/"
            op = self.path.removeprefix(prefix)
            if not self.path.startswith(prefix) or op not in BROKER_OPS:
                raise _Refused(404, "not_found", "the test store has no such route")
            if oversized:
                raise _Refused(400, "bad_request", "the body is too large")
            try:
                body = json.loads(b"".join(chunks))
            except ValueError:
                body = None
            payload = self.server.store.answer(op, body)
        except _Refused as refused:
            self._send_refusal(refused)
            return
        self._send(200, json.dumps(payload).encode())

    def _signed_object(self) -> tuple[str, dict[str, Any]] | None:
        """The key this presigned request names and the faults
        in force, or ``None`` once a request that is not to be served has been
        answered: 403 for one this run did not sign, 500 for an invalid
        ``faults.json``."""
        store = self.server.store
        key = store.signed_key(self.path)
        if key is None:
            self._send_store_error(403, "AccessDenied")
            return None
        try:
            return key, store.faults()
        except _Refused:
            self._send_store_error(500, "TestStoreBadFaults")
            return None

    def do_PUT(self) -> None:
        hasher = hashlib.sha256()
        with tempfile.TemporaryFile() as body:

            def keep(chunk: bytes) -> None:
                hasher.update(chunk)
                body.write(chunk)

            complete = self._receive(keep)
            served = self._signed_object()
            if served is None:
                return
            key, faults = served
            if "upload_status" in faults:
                self._send_store_error(faults["upload_status"], "TestStoreFault")
                return
            if not complete or hasher.hexdigest() != key_digest(key):
                # An object is named by its digest: other bytes are not stored.
                self._send_store_error(400, "BadDigest")
                return
            try:
                self.server.store.files.upload(key, body)
            except OSError:
                self._send_store_error(500, "TestStoreBadObject")
                return
        self._send(200, b"")

    def do_GET(self) -> None:
        served = self._signed_object()
        if served is None:
            return
        key, faults = served
        if "download_status" in faults:
            self._send_store_error(faults["download_status"], "TestStoreFault")
            return
        try:
            handle = self.server.store.files.open_read(key)
        except FileNotFoundError:
            self._send_store_error(404, "NoSuchKey")
            return
        except OSError:
            self._send_store_error(500, "TestStoreBadObject")
            return
        with handle:
            size = os.fstat(handle.fileno()).st_size
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(size))
            self.end_headers()
            # Half the announced bytes, then the close: a download cut short.
            left = size // 2 if faults.get("download_short") else size
            while left > 0 and (chunk := handle.read(min(left, _CHUNK))):
                self.wfile.write(chunk)
                left -= len(chunk)
