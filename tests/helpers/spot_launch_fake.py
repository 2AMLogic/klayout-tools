"""A launch service on a loopback port, for ``klt sim --backend batch-service``.

It answers the client-facing routes with documents shaped like the vendored
fixtures under ``tests/fixtures/spot_launch/``, and it also plays the object
store behind the presigned URLs it hands out, so a test exercises the whole
client: the JSON calls, the multipart uploads and the downloads.

The request moves on as the client reads it, the way the real one moves as
the fleet's launcher acts: ``staging`` (upload URLs after ``mint_after``
reads) -> ``queued`` once the inputs are marked ready -> ``active`` after
``queue_reads`` reads -> ``end_state`` after ``active_reads`` reads. The
attributes on :class:`FakeWorker` script the departures from that.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "spot_launch"
KEY = "test-key-0123456789abcdef"
URL_LIFETIME_S = 900


def fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / "fixtures" / f"{name}.json").read_text())


def schema(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / "schema" / f"{name}.json").read_text())


def job_status(state: str = "done", **overrides: Any) -> dict[str, Any]:
    """A ``status.json`` as the fleet's job harness writes it."""
    document: dict[str, Any] = {
        "state": state,
        "detail": "",
        "instance_type": "c7i.4xlarge",
        "lifecycle": "spot",
        "spot": True,
        "concurrency": "2",
        "physical_cores": "8",
        "vcpus": "16",
        "tool": "ngspice",
        "exit_code": "0",
        "started_at": "2027-01-06T12:01:30Z",
        "updated_at": "2027-01-06T12:13:55Z",
        "elapsed_seconds": 300,
    }
    document.update(overrides)
    return document


def sim_report(corner_ids: tuple[str, ...] = ("tt_1.800_27",)) -> str:
    """A minimal ``klt sim --format json`` report, as the job leaves it in
    its ``report.json`` output."""
    corners = [
        {
            "corner_id": corner_id,
            "process": "tt",
            "supply_v": {"vdd": 1.8},
            "temperature_c": 27,
            "status": "pass",
            "runtime_s": 1.0,
            "measurements": [],
            "diagnostics": [],
            "artifacts": {"log": None, "raw": None, "waveform": None, "deck": None},
            "monte_carlo": None,
        }
        for corner_id in corner_ids
    ]
    return json.dumps(
        {
            "schema_version": 2,
            "status": "pass",
            "corner_count": len(corners),
            "passed": len(corners),
            "failed": 0,
            "errored": 0,
            "environment": {"engine": "ngspice", "engine_version": "46"},
            "measurements": [],
            "corners": corners,
        }
    )


class _Request:
    """One stored request and where the script has taken it."""

    def __init__(self, body: dict[str, Any], document: dict[str, Any]) -> None:
        self.body = body
        self.document = document
        self.reads = 0
        self.generation = 0
        self.uploaded: dict[str, bytes] = {}
        self.outputs_asked = 0
        self.outputs_generation = 0


class FakeWorker:
    """The scripted service. Every call it received is in ``calls`` as
    ``(method, path, body)``; every header set it saw on a presigned URL is
    in ``transfer_headers``."""

    def __init__(self) -> None:
        self.config = fixture("config")
        self.now: Callable[[], datetime] = lambda: datetime.now(UTC)
        self.lock = threading.RLock()
        self.requests: dict[str, _Request] = {}
        self.calls: list[tuple[str, str, Any]] = []
        self.transfer_headers: list[dict[str, str]] = []
        # -- the script ---------------------------------------------------- #
        #: Answers given, in order, before a call is served normally:
        #: ``(status, body)`` per route key (``create``, ``read``, ``config``).
        self.scripted: dict[str, list[tuple[int, dict[str, Any]]]] = {}
        self.mint_after = 1
        self.queue_reads = 1
        self.active_reads = 1
        self.stay_queued = False
        self.last_refusal: dict[str, Any] | None = None
        self.end_state = "done"
        self.end_reason: str | None = "done"
        self.job_status: dict[str, Any] | None = job_status()
        self.outputs: dict[str, bytes] = {"report.json": sim_report().encode()}
        #: Per request id, when each job's outputs differ.
        self.outputs_by_units: dict[int, dict[str, bytes]] = {}
        #: Uploads of this path refused by the store, this many times.
        self.upload_refusals: dict[str, int] = {}
        #: Downloads of this path refused by the store, this many times.
        self.download_refusals: dict[str, int] = {}
        #: Seconds the first generation of upload URLs is valid for.
        self.first_upload_lifetime_s = URL_LIFETIME_S
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(self))
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    # -- lifecycle --------------------------------------------------------- #

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)

    # -- what tests read --------------------------------------------------- #

    def called(self, method: str, suffix: str = "") -> list[tuple[str, str, Any]]:
        return [c for c in self.calls if c[0] == method and c[1].endswith(suffix)]

    @property
    def creates(self) -> list[dict[str, Any]]:
        return [body for method, path, body in self.calls if path == "/v1/requests"]

    def script(self, route: str, status: int, body: dict[str, Any]) -> None:
        self.scripted.setdefault(route, []).append((status, body))

    # -- the service ------------------------------------------------------- #

    def _stamp(self, seconds: float) -> str:
        moment = self.now() + timedelta(seconds=seconds)
        return moment.strftime("%Y-%m-%dT%H:%M:%SZ")

    def _scripted(self, route: str) -> tuple[int, dict[str, Any]] | None:
        queued = self.scripted.get(route)
        return queued.pop(0) if queued else None

    def create(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if (answer := self._scripted("create")) is not None:
            return answer
        stored = self.requests.get(body["idempotency_key"])
        if stored is not None:
            if stored.body["request_digest"] != body["request_digest"]:
                return 409, fixture("error-idempotency-conflict")
            return 200, self._view(stored)
        document = fixture("request-accepted")
        document.update(
            id=body["job_id"],
            repo=body["repo"],
            issue=body["issue"],
            shape={
                key: body["shape"][key]
                for key in ("name", "capacity_class", "max_seconds")
            },
            hold_usd_micros=body["estimate_usd_micros"],
            estimate_usd_micros=body["estimate_usd_micros"],
        )
        stored = self.requests[body["job_id"]] = _Request(body, document)
        return 201, self._view(stored)

    def _view(self, stored: _Request) -> dict[str, Any]:
        document = copy.deepcopy(stored.document)
        document["observed_at"] = self._stamp(0)
        return document

    def _upload_entries(self, stored: _Request) -> list[dict[str, Any]]:
        job_id = stored.document["id"]
        first = stored.generation == 1
        lifetime = self.first_upload_lifetime_s if first else URL_LIFETIME_S
        return [
            {
                "path": item["path"],
                "url": f"{self.url}/store/upload/{job_id}/{stored.generation}",
                "fields": {
                    "key": f"jobs/{job_id}/inputs/{item['path']}",
                    "policy": "cG9saWN5",
                    "x-amz-signature": f"{stored.generation:064x}",
                },
                "expires_at": self._stamp(lifetime),
            }
            for item in stored.body["inputs"]
        ]

    def _advance(self, stored: _Request) -> None:
        document = stored.document
        state = document["state"]
        stored.reads += 1
        if state == "staging" and stored.reads >= self.mint_after:
            listed = document.get("uploads")
            stale = listed and listed[0]["expires_at"] <= self._stamp(0)
            if not listed or stale:
                stored.generation += 1
                document["uploads"] = self._upload_entries(stored)
        elif state == "queued":
            document["last_refusal"] = self.last_refusal
            if not self.stay_queued and stored.reads >= self.queue_reads:
                document.update(state="active", job_status=job_status("running"))
                stored.reads = 0
        elif state == "active" and stored.reads >= self.active_reads:
            document["state"] = self.end_state
            document["end_reason"] = self.end_reason
            if self.job_status is None:
                document.pop("job_status", None)
            else:
                document["job_status"] = dict(self.job_status)
        if stored.outputs_asked > stored.outputs_generation:
            stored.outputs_generation = stored.outputs_asked
            document["outputs"] = self._output_entries(stored)

    def outputs_of(self, stored: _Request) -> dict[str, bytes]:
        return self.outputs_by_units.get(stored.body["units"], self.outputs)

    def _output_entries(self, stored: _Request) -> list[dict[str, Any]]:
        job_id = stored.document["id"]
        return [
            {
                "path": path,
                "bytes": len(content),
                "url": (
                    f"{self.url}/store/download/{job_id}/"
                    f"{stored.outputs_generation}/{path}"
                ),
                "expires_at": self._stamp(URL_LIFETIME_S),
            }
            for path, content in sorted(self.outputs_of(stored).items())
        ]

    def read(self, job_id: str) -> tuple[int, dict[str, Any]]:
        if (answer := self._scripted("read")) is not None:
            return answer
        stored = self.requests.get(job_id)
        if stored is None:
            return 404, {"error": "not_found"}
        self._advance(stored)
        return 200, self._view(stored)

    def ready(self, job_id: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        stored = self.requests[job_id]
        declared = {item["path"]: item["sha256"] for item in stored.body["inputs"]}
        sent = {item["path"]: item["sha256"] for item in body["inputs"]}
        held = {
            path: hashlib.sha256(content).hexdigest()
            for path, content in stored.uploaded.items()
        }
        if not (declared == sent == held):
            return 409, {"error": "inputs_mismatch"}
        stored.document.update(state="queued", uploads=None)
        stored.reads = 0
        return 200, self._view(stored)

    def ask_outputs(self, job_id: str) -> tuple[int, dict[str, Any]]:
        stored = self.requests[job_id]
        stored.outputs_asked += 1
        return 200, self._view(stored)

    def cancel(self, job_id: str) -> tuple[int, dict[str, Any]]:
        stored = self.requests.get(job_id)
        if stored is None:
            return 404, {"error": "not_found"}
        stored.document["cancel_requested"] = True
        if stored.document["state"] in ("staging", "queued"):
            stored.document.update(state="cancelled", end_reason="cancelled")
        return 200, {**fixture("cancel-recorded"), "id": job_id}

    # -- the object store behind the presigned URLs ------------------------ #

    def store_upload(self, job_id: str, generation: int, raw: bytes, boundary: bytes):
        stored = self.requests[job_id]
        fields = _multipart(raw, boundary)
        key = fields["key"].decode()
        path = key.split("/inputs/", 1)[1]
        declared = {item["path"]: item["bytes"] for item in stored.body["inputs"]}
        listed = {e["path"]: e for e in stored.document.get("uploads") or []}
        entry = listed.get(path)
        if (
            generation != stored.generation
            or entry is None
            or entry["expires_at"] <= self._stamp(0)
        ):
            return 403, b"<Error><Code>AccessDenied</Code>policy expired</Error>"
        if self.upload_refusals.get(path, 0) > 0:
            self.upload_refusals[path] -= 1
            return 403, b"<Error><Code>AccessDenied</Code></Error>"
        if list(fields)[-1] != "file" or len(fields["file"]) != declared[path]:
            return 400, b"<Error><Code>EntityTooLarge</Code></Error>"
        stored.uploaded[path] = fields["file"]
        return 204, b""

    def store_download(self, job_id: str, generation: int, path: str):
        stored = self.requests[job_id]
        if generation != stored.outputs_generation:
            return 403, b"<Error><Code>AccessDenied</Code></Error>"
        if self.download_refusals.get(path, 0) > 0:
            self.download_refusals[path] -= 1
            # A refused URL stays refused: only a new one works.
            stored.outputs_generation = -1
            return 403, b"<Error><Code>AccessDenied</Code></Error>"
        return 200, self.outputs_of(stored)[path]


def _multipart(raw: bytes, boundary: bytes) -> dict[str, bytes]:
    fields: dict[str, bytes] = {}
    for part in raw.split(b"--" + boundary)[1:-1]:
        head, _, value = part.partition(b"\r\n\r\n")
        name = re.search(rb'name="([^"]+)"', head)
        assert name is not None
        fields[name.group(1).decode()] = value[:-2]
    return fields


_ROUTE = re.compile(r"/v1/requests/([A-Za-z0-9._-]+)(/ready|/outputs)?")
_STORE = re.compile(r"/store/(upload|download)/([A-Za-z0-9._-]+)/(-?\d+)/?(.*)")


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    worker: FakeWorker

    def log_message(self, *args: Any) -> None:  # quiet
        del args

    def _body(self) -> bytes:
        return self.rfile.read(int(self.headers.get("Content-Length") or 0))

    def _send(self, status: int, payload: bytes, kind: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _store(self, kind: str, job_id: str, generation: str, path: str) -> None:
        worker = self.worker
        raw = self._body()
        with worker.lock:
            worker.transfer_headers.append(dict(self.headers.items()))
            if kind == "upload":
                boundary = self.headers["Content-Type"].split("boundary=")[1]
                status, payload = worker.store_upload(
                    job_id, int(generation), raw, boundary.encode()
                )
            else:
                status, payload = worker.store_download(job_id, int(generation), path)
        self._send(status, payload, "application/octet-stream")

    def _serve(self, method: str) -> None:
        worker = self.worker
        if (store := _STORE.fullmatch(self.path)) is not None:
            self._store(*store.groups())
            return
        raw = self._body()
        body = json.loads(raw) if raw else None
        with worker.lock:
            worker.calls.append((method, self.path, body))
            if self.headers.get("Authorization") != f"Bearer {KEY}":
                status, payload = 401, {"error": "unauthorized"}
            else:
                status, payload = self._route(method, body)
        self._send(status, json.dumps(payload).encode(), "application/json")

    def _route(self, method: str, body: Any) -> tuple[int, Any]:
        worker = self.worker
        if (method, self.path) == ("GET", "/v1/config"):
            return worker._scripted("config") or (200, worker.config)
        if (method, self.path) == ("POST", "/v1/requests"):
            return worker.create(body)
        route = _ROUTE.fullmatch(self.path)
        if route is None:
            return 404, {"error": "not_found"}
        job_id, action = route.groups()
        served: dict[tuple[str, str | None], Callable[[], tuple[int, Any]]] = {
            ("GET", None): lambda: worker.read(job_id),
            ("DELETE", None): lambda: worker.cancel(job_id),
            ("POST", "/ready"): lambda: worker.ready(job_id, body),
            ("POST", "/outputs"): lambda: worker.ask_outputs(job_id),
        }
        answer = served.get((method, action))
        return answer() if answer else (404, {"error": "not_found"})

    def do_GET(self) -> None:
        self._serve("GET")

    def do_POST(self) -> None:
        self._serve("POST")

    def do_DELETE(self) -> None:
        self._serve("DELETE")


def _handler(worker: FakeWorker) -> type[BaseHTTPRequestHandler]:
    return type("Handler", (_Handler,), {"worker": worker})


@contextmanager
def running_worker() -> Iterator[FakeWorker]:
    worker = FakeWorker()
    worker.start()
    try:
        yield worker
    finally:
        worker.stop()


def write_key(directory: Path, key: str = KEY) -> Path:
    path = directory / "service.key"
    path.write_text(key + "\n")
    path.chmod(0o600)
    return path
