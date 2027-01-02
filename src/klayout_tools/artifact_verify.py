"""Standalone, dependency-free verifier for artifact manifests (issue #5958).

This stdlib-only module is shared with the CLI. A chip repo can vendor it and
run ``python artifact_verify.py MANIFEST --broker URL [--format text|json]`` with
no ``klt`` installed. ``tests/test_artifact_verify.py`` runs a copy under
``python -I`` and compares reports and exit codes with ``klt artifact verify``.

As in ``artifact_objects``, two invariants hold. (1) **A presigned URL is a bearer
credential for five minutes**: held in memory, handed to :mod:`http.client` in-process
and never logged, printed, put in an error or passed in argv; ``Presigned`` omits
it from its ``repr``. (2) **Bytes are trusted only after re-hashing**: ``ok`` needs the
fetched bytes to match the manifest digest, the broker key's digest and the entry size.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import http.client
import json
import math
import os
import random
import re
import signal
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import IO, Any, TypeGuard
from urllib.parse import SplitResult, urlsplit

ENV_BROKER = "KLT_ARTIFACT_BROKER"  #: names the broker's base URL, http(s)://host:port
TEST_STORE_PATH = "/klt-test-store"  #: ends a ``klt artifact test-store`` URL (#12467)
TEST_STORE_HEADER = "X-Klt-Test-Store"
TEST_STORE_NOTICE = "test store: not evidence storage"
MANIFEST_SCHEMA_VERSION = 1
KINDS = ("evidence", "transcript", "log", "pdk")  #: a manifest entry may name any
CLIENT_KINDS = ("evidence",)  #: what this client fetches and verifies: repo-scoped
ENTRY_REQUIRED_FIELDS = ("sha256", "size", "kind", "producer", "uri")
ENTRY_OPTIONAL_FIELDS = ("name", "media_type")
PRODUCER_FIELDS = ("tool", "version", "loom.repo", "commit")
BROKER_TIMEOUT_S = 60
TRANSFER_TIMEOUT_S = 600
PROGRESS_INTERVAL_S = 30.0
_CHUNK = 1 << 20
_MAX_BROKER_BODY = 1 << 20
_MAX_ERROR_BODY = 64 << 10
RATE_LIMIT_ATTEMPTS = 8  #: attempts in all of a throttled (HTTP 429) broker call
RATE_LIMIT_MAX_SLEEP_S = 30.0  #: the longest single sleep
RATE_LIMIT_TOTAL_WAIT_S = 180.0  #: the most time spent sleeping across one call
_RATE_LIMIT_BASE_S = 1.0
TRANSFER_ATTEMPTS = 3  #: wire attempts in all for one presigned PUT URL
TRANSFER_BACKOFF_S = (1.0, 4.0)  #: each retry's sleep cap
_sleep: Callable[[float], None] = time.sleep
_clock: Callable[[], float] = time.monotonic


def _jitter(cap: float) -> float:
    return random.uniform(0, cap)


_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_REPO_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
_SWEEP_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
_RUN_REPO_RE = re.compile(r"[A-Za-z0-9._-]{1,128}/[A-Za-z0-9._-]{1,128}")
URI_SCHEME = "artifact"  #: the manifest ``uri``'s: a name only the broker resolves
_URI_RE = re.compile(r"^artifact:([^/\s]\S*)$")
_S3_CODE_RE = re.compile(r"<Code>([A-Za-z0-9_.-]{1,64})</Code>")
_S3_REQUEST_ID_RE = re.compile(r"<RequestId>([A-Za-z0-9._-]{1,128})</RequestId>")


class ArtifactError(Exception):
    """A coded failure. Never include a presigned URL in the message or details."""

    def __init__(
        self, message: str, code: str, details: dict[str, Any] | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.details = details or {}


@dataclass(frozen=True)
class Presigned:
    """A broker answer. Omit the URL and headers from ``repr`` to prevent leaks."""

    key: str
    exists: bool
    size: int | None = None
    method: str | None = None
    url: str | None = field(default=None, repr=False)
    headers: dict[str, str] = field(default_factory=dict, repr=False)

    def transfer_url(self, method: str) -> SplitResult:
        """Validate the presign for a transfer or a preflight without connecting."""
        if self.url is None or (self.method or method).upper() != method:
            message = f"the artifact broker returned no presigned {method} URL"
            raise ArtifactError(message, "broker_bad_response")
        return _split_http_url(self.url, "the presigned URL")


# --- HTTP plumbing (stdlib http.client: exact headers, no implicit Content-Type) ---
def _split_http_url(url: str, what: str) -> SplitResult:
    """Reject malformed URLs before connecting. Parser errors can quote the URL."""
    if re.search(r"[\x00-\x20\x7f-\x9f]", url):
        raise ArtifactError(f"{what} contains spaces or control characters", "bad_url")
    try:
        parts = urlsplit(url)
        _ = parts.port  # urlsplit defers port validation until this property is read.
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ArtifactError(f"{what} is not an http(s) URL", "bad_url")
        parts.hostname.encode("idna")
    except ValueError:  # Includes UnicodeError from the resolver's IDNA codec.
        raise ArtifactError(f"{what} is malformed", "bad_url") from None
    if not parts.path.isascii() or not parts.query.isascii():
        raise ArtifactError(f"{what} needs an ASCII path and query", "bad_url")
    if parts.username is not None or parts.password is not None:
        raise ArtifactError(f"{what} must not carry credentials", "bad_url")
    return parts


def _connection(parts: SplitResult, timeout: float) -> http.client.HTTPConnection:
    if parts.scheme == "https":
        return http.client.HTTPSConnection(parts.netloc, timeout=timeout)
    return http.client.HTTPConnection(parts.netloc, timeout=timeout)


def _run_headers() -> dict[str, str]:
    """Build run headers once, omitting unset or malformed values (2am#9177)."""
    headers = {"X-Loom-Artifact-Kind": CLIENT_KINDS[0]}
    sweep_id = os.environ.get("LOOM_SWEEP_ID", "")
    repo = os.environ.get("LOOM_REPO", "")
    if _SWEEP_ID_RE.fullmatch(sweep_id):
        headers["X-Loom-Sweep-Id"] = sweep_id
        if _RUN_REPO_RE.fullmatch(repo) and not {".", ".."} & set(repo.split("/")):
            headers["X-Loom-Run-Repo"] = repo
    return headers


class BrokerClient:
    """``POST /v1/<op>`` against one broker. Holds no credential."""

    def __init__(self, base_url: str, timeout: float = BROKER_TIMEOUT_S) -> None:
        parts = _split_http_url(base_url, "the artifact broker URL")
        if parts.query or parts.fragment:
            message = "the artifact broker URL must not carry a query or fragment"
            raise ArtifactError(message, "bad_url")
        self._parts = parts
        self._timeout = timeout
        self.test_store = parts.path.rstrip("/").endswith(TEST_STORE_PATH)
        declared = {TEST_STORE_HEADER: "1"} if self.test_store else {}
        self._run_headers = {**_run_headers(), **declared}

    def call(self, op: str, body: dict[str, Any]) -> dict[str, Any]:
        """One broker call; returns the parsed success body or raises. Only HTTP
        429 is retried (``Retry-After`` seconds when the broker sends them, else
        exponential backoff with full jitter), within :data:`RATE_LIMIT_ATTEMPTS`
        and :data:`RATE_LIMIT_TOTAL_WAIT_S`; then it is ``broker_rate_limited``."""
        waited = 0.0
        for attempt in range(1, RATE_LIMIT_ATTEMPTS + 1):
            status, raw, retry_after = self._once(op, body)
            if status != 429:
                break
            delay = retry_after
            if delay is None:
                # Full jitter so concurrent clients do not retry in lockstep.
                delay = _jitter(_RATE_LIMIT_BASE_S * (2 ** (attempt - 1)))
            delay = min(delay, RATE_LIMIT_MAX_SLEEP_S)
            waited += delay
            if attempt == RATE_LIMIT_ATTEMPTS or waited > RATE_LIMIT_TOTAL_WAIT_S:
                raise _rate_limited(op, raw, attempt, retry_after)
            _sleep(delay)
        if status != 200:
            raise _refusal(op, status, raw)
        try:
            payload = json.loads(raw)
        except ValueError:
            payload = None
        if not isinstance(payload, dict):
            message = f"the artifact broker's {op} answer is not a JSON object"
            raise ArtifactError(message, "broker_bad_response")
        return payload

    def _once(self, op: str, body: dict[str, Any]) -> tuple[int, bytes, float | None]:
        """One POST: ``(status, body, Retry-After seconds or None)``."""
        conn = _connection(self._parts, self._timeout)
        try:
            conn.request(
                "POST",
                self._parts.path.rstrip("/") + "/v1/" + op,
                body=json.dumps(body).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    **self._run_headers,
                },
            )
            response = conn.getresponse()
            status = response.status
            raw = response.read(_MAX_BROKER_BODY)
            retry_after = _parse_retry_after(response.getheader("Retry-After"))
        except (OSError, http.client.HTTPException) as exc:
            message = f"cannot reach the artifact broker: {type(exc).__name__}"
            raise ArtifactError(message, "broker_unreachable") from None
        finally:
            conn.close()
        return status, raw, retry_after

    def presign(
        self, op: str, kind: str, repo: str, sha256: str, size: int | None = None
    ) -> Presigned:
        body: dict[str, Any] = {"kind": kind, "repo": repo, "sha256": sha256}
        if size is not None:
            body["size"] = size
        return _parse_presigned(self.call(op, body), op)

    def fetch_into(
        self, target: FetchTarget, sink: Callable[[bytes], object] | None
    ) -> dict[str, Any]:
        """Stream into ``sink`` and return the observed key, SHA-256 and size.
        A broker refusal, including HTTP 404, raises ``ArtifactError``."""
        answer = self.presign("get", target.kind, target.repo, target.sha256)
        _check_key(answer.key, target.sha256, target.key)
        hasher = hashlib.sha256()
        count = 0

        def _consume(chunk: bytes) -> None:
            nonlocal count
            hasher.update(chunk)
            count += len(chunk)
            if sink is not None:
                sink(chunk)

        _transfer(answer, "GET", None, None, _consume)
        return {"key": answer.key, "sha256": hasher.hexdigest(), "size": count}


def _parse_retry_after(value: str | None) -> float | None:
    """Accept only finite delta-seconds, safe for both sleep and JSON."""
    value = (value or "").strip()
    if not value.isdecimal():
        return None
    seconds = float(value)
    return seconds if math.isfinite(seconds) else None


def _rate_limited(
    op: str, raw: bytes, attempts: int, retry_after: float | None
) -> ArtifactError:
    """The exhausted-429 error: the refusal's text and the attempts made."""
    refusal = _refusal(op, 429, raw)
    details = {**refusal.details, "attempts": attempts}
    if retry_after is not None:
        details["retry_after_s"] = retry_after
    message = f"{refusal} (gave up after {attempts} attempts)"
    return ArtifactError(message, "broker_rate_limited", details)


def _refusal(op: str, status: int, raw: bytes) -> ArtifactError:
    """The broker's refusal: it carries no URL, so its text is surfaced verbatim."""
    error: str = f"http_{status}"
    message = ""
    try:
        payload = json.loads(raw)
    except ValueError:
        payload = None
    if isinstance(payload, dict):
        error = payload["error"] if isinstance(payload.get("error"), str) else error
        message = payload["message"] if isinstance(payload.get("message"), str) else ""
    else:
        message = raw[:200].decode("utf-8", "replace").strip()
    text = f"artifact broker refused {op} (HTTP {status}): {error}: {message}"
    details = {"broker_status": status, "broker_error": error}
    return ArtifactError(text, "broker_refused", {**details, "broker_message": message})


def _optional_str(payload: dict[str, Any], name: str) -> str | None:
    value = payload.get(name)
    return value if isinstance(value, str) and value else None


def _parse_headers(raw: Any, op: str) -> dict[str, str]:
    if raw is None:
        return {}
    # HTTP field names are tokens. http.client encodes values as Latin-1.
    if not isinstance(raw, dict) or not all(
        isinstance(k, str)
        and re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", k)
        and isinstance(v, str)
        and re.fullmatch(r"[\t\x20-\x7e\x80-\xff]*", v)
        for k, v in raw.items()
    ):
        message = f"the artifact broker's {op} answer has malformed headers"
        raise ArtifactError(message, "broker_bad_response")
    return dict(raw)


def _is_int(value: Any) -> TypeGuard[int]:
    """A JSON integer, not a ``bool``: ``_jsonnum.is_int``, inlined to run alone."""
    return not isinstance(value, bool) and isinstance(value, int)


def _parse_presigned(payload: dict[str, Any], op: str) -> Presigned:
    key = _optional_str(payload, "key")
    if key is None:
        message = f"the artifact broker's {op} answer names no key"
        raise ArtifactError(message, "broker_bad_response")
    size = payload.get("size")
    return Presigned(
        key=key,
        exists=payload.get("exists") is True,
        size=size if _is_int(size) else None,
        method=_optional_str(payload, "method"),
        url=_optional_str(payload, "url"),
        headers=_parse_headers(payload.get("headers"), op),
    )


def _transfer(
    presigned: Presigned,
    method: str,
    body: IO[bytes] | None,
    size: int | None,
    sink: Callable[[bytes], object] | None,
    first: int = 1,  # the wire attempt to start at, when the caller has spent some
) -> None:
    """Stream with the broker's headers. Rewind the body before retrying a PUT."""
    parts = presigned.transfer_url(method)
    target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    headers = {k: v for k, v in presigned.headers.items() if k.lower() != "host"}
    if body is not None and not any(k.lower() == "content-length" for k in headers):
        headers["Content-Length"] = str(size)
    schedule = (*TRANSFER_BACKOFF_S, None) if method == "PUT" else (None,)
    consume = sink if sink is not None else (lambda chunk: None)  # an upload has none
    for attempt, cap in enumerate(schedule[first - 1 :], start=first):
        conn = _connection(parts, TRANSFER_TIMEOUT_S)
        try:
            conn.request(method, target, body=body, headers=headers)
            response = conn.getresponse()
            if response.status != 200:
                raw = b""  # A failed diagnostic read cannot undo the HTTP rejection.
                with contextlib.suppress(OSError, http.client.HTTPException):
                    raw = response.read(_MAX_ERROR_BODY)
                raise _TransferRejected(method, response.status, raw, attempt)
            total = response.length  # counted down per read; a short body is no error
            while chunk := response.read(_CHUNK):
                consume(chunk)
            if method == "PUT" or not total or not response.length:
                return  # complete; an upload's answer is not checked, nothing reads it
            why = f"short read, got {total - response.length} of {total} bytes"
        except (OSError, http.client.HTTPException) as exc:
            why = type(exc).__name__
        finally:
            conn.close()
        if cap is None:  # the last attempt's failure is the error
            message = f"presigned {method} transfer failed: {why}"
            raise ArtifactError(message, "transfer_failed", {"attempts": attempt})
        assert body is not None  # only a PUT is retried, and it carries the file
        body.seek(0)  # the next attempt sends it whole again
        _sleep(_jitter(cap))


class _TransferRejected(ArtifactError):
    """A store rejection with the wire attempt kept out of public details."""

    def __init__(self, method: str, status: int, raw: bytes, wire_attempt: int) -> None:
        self.wire_attempt = wire_attempt
        # Extract bounded tokens only. S3 may echo the signed request in the body.
        body = raw.decode("utf-8", "replace")
        matches = [p.search(body) for p in (_S3_CODE_RE, _S3_REQUEST_ID_RE)]
        code, request_id = [m.group(1) if m else None for m in matches]
        suffix = f" ({code})" if code else ""
        if request_id:
            suffix += f", request {request_id}"
        super().__init__(
            f"presigned {method} was rejected: HTTP {status}{suffix}",
            "transfer_failed",
            {"http_status": status, "store_code": code, "store_request_id": request_id},
        )


# --- Keys, URIs, repo names, configuration ---
def key_digest(key: str) -> str:
    """The digest an object key names: its last path segment."""
    return key.rsplit("/", 1)[-1]


def repo_from_key(key: str) -> str | None:
    """``owner/name`` from an ``evidence/<owner>__<name>/...`` key."""
    parts = key.split("/")
    if len(parts) < 3 or parts[0] != "evidence" or parts[1].count("__") != 1:
        return None
    return parts[1].replace("__", "/")


def uri_key(uri: str) -> str:
    """The broker key of an ``artifact:<key>`` manifest URI. Any other
    scheme (``s3://`` included) is refused as ``invalid_manifest``."""
    match = _URI_RE.fullmatch(uri)
    if match is None:
        message = f"uri {uri!r} is not {URI_SCHEME}:<key>"
        raise ArtifactError(message, "invalid_manifest")
    return match.group(1)


def _check_key(key: str, sha256: str, expected_key: str | None = None) -> None:
    if key_digest(key) != sha256:
        message = "the artifact broker's key does not name the requested digest"
        raise ArtifactError(message, "key_mismatch", {"key": key, "sha256": sha256})
    if expected_key is not None and key != expected_key:
        message = "the artifact broker's key differs from the key in the requested URI"
        details = {"key": key, "manifest_key": expected_key}
        raise ArtifactError(message, "key_mismatch", details)


def check_repo(repo: str) -> str:
    """Validate ``owner/name`` the way the broker spells it into a key."""
    if not _REPO_RE.match(repo) or any(
        part in (".", "..") or "__" in part for part in repo.split("/")
    ):
        raise ArtifactError(f"repo {repo!r} is not a storable owner/name", "bad_repo")
    return repo


def resolve_broker(explicit: str | None) -> BrokerClient:
    url = explicit or os.environ.get(ENV_BROKER)
    if not url:
        message = f"no artifact broker configured: pass --broker or set ${ENV_BROKER}"
        raise ArtifactError(message, "broker_unconfigured")
    return BrokerClient(url)


def store_marker(client: Any, **fields: Any) -> dict[str, Any]:
    """The report fields that mark a test store's client; ``{}`` for any other."""
    return {"test_store": True, **fields} if getattr(client, "test_store", 0) else {}


# --- Manifest ---
def _producer_problems(producer: Any) -> list[str]:
    if not isinstance(producer, dict):
        return ["producer is not an object"]
    problems = []
    if set(producer) != set(PRODUCER_FIELDS):
        problems.append(f"producer must carry exactly {', '.join(PRODUCER_FIELDS)}")
    for name in ("tool", "version", "loom.repo"):
        if not isinstance(producer.get(name), str) or not producer.get(name):
            problems.append(f"producer.{name} must be a non-empty string")
    if producer.get("commit") is not None and not isinstance(
        producer.get("commit"), str
    ):
        problems.append("producer.commit must be a string or null")
    return problems


def object_identity_problems(entry: dict[str, Any]) -> list[str]:
    """Check the digest, size and key shared by manifest and store report rows."""
    problems = []
    sha256, size, uri = entry.get("sha256"), entry.get("size"), entry.get("uri")
    if not isinstance(sha256, str) or not _SHA256_RE.fullmatch(sha256):
        problems.append("sha256 must be 64 lowercase hex digits")
    if not _is_int(size) or size < 1:
        problems.append("size must be a positive integer")
    if not isinstance(uri, str):
        return [*problems, "uri must be a string"]
    try:
        if key_digest(uri_key(uri)) != sha256:
            problems.append("uri key does not end in the entry's sha256")
    except ArtifactError as exc:
        if "signal" in exc.details:  # a stop (`stoppable`), no fault of the entry
            raise
        problems.append(str(exc))
    return problems


def entry_problems(entry: Any) -> list[str]:
    """Every way ``entry`` departs from the manifest entry shape."""
    if not isinstance(entry, dict):
        return ["entry is not an object"]
    problems = []
    missing = [f for f in ENTRY_REQUIRED_FIELDS if f not in entry]
    extra = sorted(set(entry) - set(ENTRY_REQUIRED_FIELDS) - set(ENTRY_OPTIONAL_FIELDS))
    if missing:
        problems.append(f"missing {', '.join(missing)}")
    if extra:
        problems.append(f"unknown field(s) {', '.join(extra)}")
    problems += object_identity_problems(entry)
    if entry.get("kind") not in KINDS:
        problems.append(f"kind must be one of {', '.join(KINDS)}")
    problems += _producer_problems(entry.get("producer"))
    for name in ENTRY_OPTIONAL_FIELDS:
        if name in entry and not isinstance(entry[name], str):
            problems.append(f"{name} must be a string")
    return problems


def load_manifest(path: str) -> dict[str, Any]:
    """Read and validate a manifest; any malformed entry fails the whole file."""
    try:
        with open(path, encoding="utf-8") as handle:
            manifest = json.load(handle)
    except OSError as exc:
        message = f"cannot read manifest {path}: {exc.strerror}"
        raise ArtifactError(message, "unreadable_input") from None
    except (ValueError, RecursionError) as exc:
        message = f"manifest {path} is not JSON: {exc}"
        raise ArtifactError(message, "invalid_manifest") from None
    if (
        not isinstance(manifest, dict)
        or not _is_int(manifest.get("schema_version"))
        or manifest["schema_version"] != MANIFEST_SCHEMA_VERSION
        or not isinstance(manifest.get("entries"), list)
    ):
        shape = f"{{schema_version: {MANIFEST_SCHEMA_VERSION}, entries: [...]}}"
        raise ArtifactError(f"manifest {path} is not {shape}", "invalid_manifest")
    for index, entry in enumerate(manifest["entries"]):
        problems = entry_problems(entry)
        if problems:
            message = f"manifest {path} entry {index}: {'; '.join(problems)}"
            details = {"entry": index, "problems": problems}
            raise ArtifactError(message, "invalid_manifest", details)
    return manifest


# --- Verification ---
@dataclass(frozen=True)
class FetchTarget:
    """What to fetch and what the fetched bytes must hash to."""

    kind: str
    repo: str
    sha256: str
    size: int | None = None
    key: str | None = None  # the manifest uri's key, when fetching an entry


def target_for_entry(entry: dict[str, Any]) -> FetchTarget:
    """A manifest entry's fetch target; the repo comes from the stored key."""
    if entry["kind"] not in CLIENT_KINDS:
        message = f"klt artifact fetches kind evidence only, not {entry['kind']!r}"
        raise ArtifactError(message, "bad_kind")
    key = uri_key(entry["uri"])
    repo = check_repo(repo_from_key(key) or entry["producer"]["loom.repo"])
    return FetchTarget(entry["kind"], repo, entry["sha256"], entry["size"], key)


def _integrity_problem(target: FetchTarget, observed: dict[str, Any]) -> str | None:
    if observed["sha256"] != target.sha256:
        return "hash_mismatch"
    key = observed["key"]
    if key_digest(key) != target.sha256 or (target.key and key != target.key):
        return "key_mismatch"
    if target.size is not None and observed["size"] != target.size:
        return "size_mismatch"
    return None


def verification_identity(entry: dict[str, Any]) -> dict[str, Any]:
    """The store entry identified by a verification result, including its full key."""
    return {k: entry.get(k) for k in ("sha256", "name", "size", "uri")}


def _verify_entry(client: Any, entry: dict[str, Any]) -> dict[str, Any]:
    target = target_for_entry(entry)
    result = verification_identity(entry)
    stat = client.presign("stat", target.kind, target.repo, target.sha256)
    if not stat.exists:
        return {**result, "status": "missing"}
    if stat.size is not None and stat.size != entry["size"]:
        return {**result, "status": "size_mismatch", "stored_size": stat.size}
    try:
        observed = client.fetch_into(target, None)
    except ArtifactError as exc:
        if exc.code == "key_mismatch":
            return {**result, "status": "key_mismatch"}
        if exc.details.get("broker_status") == 404:
            return {**result, "status": "missing"}
        raise
    problem = _integrity_problem(target, observed)
    if problem is not None:
        return {
            **result,
            "status": problem,
            "observed_sha256": observed["sha256"],
            "observed_size": observed["size"],
        }
    return {**result, "status": "ok"}


def _check_entries(
    client: Any, entries: list[dict[str, Any]], progress: Callable[[str], None] | None
) -> dict[str, Any]:
    """:func:`verify_manifest` for ``entries``: the report and the heartbeat
    count exactly these. What stops a run that has checked an entry is raised
    with ``details["partial"]``: its results, marked incomplete (#12599)."""
    last_line, total = _clock(), len(entries)
    results: list[dict[str, Any]] = []
    try:
        for done, entry in enumerate(entries, start=1):
            results.append(_verify_entry(client, entry))
            if progress is not None and _clock() - last_line >= PROGRESS_INTERVAL_S:
                progress(f"klt artifact verify: {done} of {total} entries checked")
                last_line = _clock()
    except ArtifactError as exc:
        failed_count = sum(r["status"] != "ok" for r in results)
        seen = {"checked_count": len(results), "failed_count": failed_count}
        partial = {"incomplete": True, "entry_count": total, **seen, "entries": results}
        if results:
            exc.details = {**exc.details, "partial": partial}
        raise
    failed = [r for r in results if r["status"] != "ok"]
    return {
        "status": "ok" if not failed else "failed",
        "mode": "store",
        "entry_count": len(results),
        "failed_count": len(failed),
        "entries": results,
        **store_marker(client, mode="test_store"),  # last: overrides any mode
    }


def verify_manifest(
    client: Any, path: str, progress: Callable[[str], None] | None = None
) -> dict[str, Any]:
    """Check every entry of the manifest at ``path`` with ``stat`` then a hashed
    ``get``. A broker refusal other than a missing object aborts. ``client`` is
    a :class:`BrokerClient` or any object with its ``presign`` and ``fetch_into``
    methods (the offline CI seam). ``progress``, if given, gets one line per
    :data:`PROGRESS_INTERVAL_S` of run time, after an entry completes (#8985)."""
    return _check_entries(client, load_manifest(path)["entries"], progress)


@contextlib.contextmanager
def stoppable() -> Iterator[None]:
    """Within the block SIGINT and SIGTERM raise ``interrupted``, so a check they
    stop still reports what it had checked. An ignored signal stays ignored."""

    def stop(signum: int, frame: Any) -> None:
        name = signal.Signals(signum).name
        raise ArtifactError(f"stopped by {name}", "interrupted", {"signal": name})

    restore = contextlib.ExitStack()
    with contextlib.suppress(ValueError):  # only the main thread sets handlers
        for signum in (signal.SIGINT, signal.SIGTERM):
            if (previous := signal.getsignal(signum)) != signal.SIG_IGN:
                signal.signal(signum, stop)
                restore.callback(signal.signal, signum, previous or signal.SIG_DFL)
    with restore:
        yield


def error_text(exc: ArtifactError) -> str:
    """The text of ``exc``; a stopped run's adds how many entries it had checked."""
    if (partial := exc.details.get("partial")) is None:
        return str(exc)
    counts = "{checked_count} of {entry_count} entries checked, {failed_count} failed"
    return f"{exc}\nincomplete: {counts.format(**partial)} (--format json lists them)"


def exit_code(exc: ArtifactError) -> int:
    """``1``, or ``128 + N`` for a run that signal ``N`` stopped."""
    return 128 + signal.Signals[name] if (name := exc.details.get("signal")) else 1


def _stderr_line(line: str) -> None:
    """``line`` on stderr, flushed; silenced once its reader has gone (#10414)."""
    try:
        if sys.stderr is not None:  # print(file=None) would use stdout
            print(line, file=sys.stderr, flush=True)
    except BrokenPipeError:  # left buffered, the line fails the exit flush too
        with contextlib.suppress(AttributeError, OSError, ValueError):
            with open(os.devnull, "wb") as devnull:
                os.dup2(devnull.fileno(), sys.stderr.fileno())


def progress_to_stderr(line: str) -> None:
    """One progress line on stderr, flushed; a broken stderr is dropped (#8985)."""
    with contextlib.suppress(OSError, ValueError):
        _stderr_line(line)


# --- Standalone entry point (same report and exit codes as `klt artifact verify`) ---
EXIT_VERIFY_FAILED = 3  #: verify ran and found a missing or mismatched entry


def _print_verify_text(payload: dict[str, Any]) -> None:
    for result in payload["entries"]:
        print(f"{result['status']:<14} {result['sha256']}  {result.get('name') or ''}")
    summary = "{manifest}: {status} ({failed_count} of {entry_count} failed)"
    print(summary.format(**payload))
    if payload.get("test_store"):
        print(TEST_STORE_NOTICE)


def _emit_error(exc: ArtifactError, fmt: str, marker: dict[str, Any]) -> int:
    """The ``docs/json-contract.md`` error envelope, inlined; tests pin it to klt's."""
    text = f"artifact verify: {error_text(exc)}"
    text += f"\n{TEST_STORE_NOTICE}" if marker else ""
    if fmt == "json":
        own = {"command": "artifact verify", "message": str(exc), "code": exc.code}
        error = {**own, **exc.details, **marker, **own}  # its own keys win, in place
        text = json.dumps({"schema_version": 1, "error": error}, indent=2)
    _stderr_line(text)
    return exit_code(exc)


def main(argv: list[str] | None = None) -> int:
    """The standalone ``python artifact_verify.py MANIFEST`` run (module docstring)."""
    parser = argparse.ArgumentParser(
        prog="artifact_verify.py",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Verify an artifact manifest against the store through a broker.\n"
        "https://github.com/2AMLogic/klayout-tools/blob/main/docs/cli/artifact.md",
    )
    parser.add_argument("manifest", metavar="MANIFEST")
    parser.add_argument("--broker", metavar="URL", help=f"else ${ENV_BROKER}")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    args = parser.parse_args(argv)
    client = None
    try:
        client = resolve_broker(args.broker)
        with stoppable():
            report = verify_manifest(client, args.manifest, progress_to_stderr)
    except ArtifactError as exc:
        return _emit_error(exc, args.format, store_marker(client))
    payload = {"schema_version": 1, "manifest": args.manifest, **report}
    if args.format == "json":
        print(json.dumps(payload, indent=2))
    else:
        _print_verify_text(payload)
    return 0 if report["status"] == "ok" else EXIT_VERIFY_FAILED


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
