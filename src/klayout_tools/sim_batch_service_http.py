"""HTTP transport of ``klt sim``'s ``batch-service`` backend.

Two kinds of request leave this module, both through :mod:`http.client` as
:class:`klayout_tools.artifact_verify.BrokerClient` sends its own:

* JSON calls to the launch service, authenticated with the seat's key; and
* presigned transfers to the job store, which carry no key at all.

Three things never reach a log line, an exception message, ``repr`` or argv:

* **the key.** It is read from the ``0600`` file ``$KLT_BATCH_SERVICE_KEY_FILE``
  names, held in memory and sent in one header;
* **a presigned URL.** It is a bearer credential for its lifetime. Errors name
  the HTTP status and the store's error code, never the request;
* **the service URL.** It comes only from ``$KLT_BATCH_SERVICE_URL``; no host
  name is written in this repository.

Nothing is read from the network until both settings resolve, so a host that
is not configured fails with a message naming the variable.
"""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import random
import re
import stat
import tempfile
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import SplitResult, urlsplit

from ._jsonnum import is_finite_number
from .sim_batch_interrupt import RunStop
from .sim_batch_service_errors import (
    BAD_RESPONSE_CODE,
    DOWNLOAD_FAILED_CODE,
    SERVICE_REFUSED_CODE,
    SERVICE_UNAVAILABLE_CODE,
    SERVICE_UNCONFIGURED_CODE,
    SERVICE_UNREACHABLE_CODE,
    UPLOAD_FAILED_CODE,
    ServiceError,
    TransferRejected,
    refusal,
)
from .sim_errors import SimError

ENV_URL = "KLT_BATCH_SERVICE_URL"
ENV_KEY_FILE = "KLT_BATCH_SERVICE_KEY_FILE"

#: Service answers that say "not now": the same request, sent again with the
#: same idempotency key, may succeed. Each is HTTP 503.
RETRYABLE_ERRORS = frozenset(
    {"request_unknown", "binding_unverified", "budget_unavailable", "repo_unverified"}
)
#: Gateway statuses retried like a lost response.
_RETRYABLE_STATUSES = frozenset({429, 502, 504})
#: One call is sent at most this many times, sleeping at most this long in all.
RETRY_ATTEMPTS = 8
RETRY_TOTAL_WAIT_S = 180.0
RETRY_MAX_SLEEP_S = 30.0
_RETRY_BASE_S = 1.0

CALL_TIMEOUT_S = 60.0
TRANSFER_TIMEOUT_S = 600.0
#: A request document lists one signed URL per input or output. The contract
#: stores at most 8 KiB for each and admits 500 inputs, 4 MiB in all; a job's
#: outputs have no stated count, so the ceiling leaves room for 2000 of them.
_MAX_BODY = 16 << 20
_MAX_ERROR_BODY = 64 << 10
_CHUNK = 1 << 20

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
_KEY_RE = re.compile(r"[\x21-\x7e]{8,4096}")
_STORE_CODE_RE = re.compile(r"<Code>([A-Za-z0-9_.-]{1,64})</Code>")
#: Statuses a presigned POST answers on success, by its success action.
_UPLOAD_OK = frozenset({200, 201, 204})


@dataclass(frozen=True)
class ServiceSettings:
    """Where the service is and the key to send it. Neither is shown by
    ``repr``, so a logged or traced object discloses nothing."""

    parts: SplitResult = field(repr=False)
    key: str = field(repr=False)


def _unconfigured(message: str) -> SimError:
    return SimError(
        f"backend 'batch-service' is not configured: {message}",
        code=SERVICE_UNCONFIGURED_CODE,
    )


def split_url(url: str, what: str) -> SplitResult:
    """Parse an ``https`` URL (``http`` only to this host), refusing anything
    else. The message names ``what``, never the value."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"{what} is not an http(s) URL")
    if parts.username is not None or parts.password is not None:
        raise ValueError(f"{what} must not carry credentials")
    if parts.scheme == "http" and parts.hostname not in _LOOPBACK_HOSTS:
        raise ValueError(f"{what} must use https")
    return parts


def _read_key(path: str) -> str:
    try:
        info = os.stat(path)
        if not stat.S_ISREG(info.st_mode):
            raise _unconfigured(f"${ENV_KEY_FILE} does not name a regular file")
        if info.st_mode & 0o077:
            raise _unconfigured(
                f"the key file ${ENV_KEY_FILE} names is readable by other users; "
                "restrict it to its owner (chmod 600)"
            )
        with open(path, encoding="utf-8") as handle:
            key = handle.read(8192).strip()
    except (OSError, UnicodeDecodeError) as exc:
        reason = exc.strerror if isinstance(exc, OSError) else "it is not text"
        raise _unconfigured(
            f"the key file ${ENV_KEY_FILE} names cannot be read ({reason})"
        ) from None
    if not _KEY_RE.fullmatch(key):
        raise _unconfigured(f"the key file ${ENV_KEY_FILE} names holds no usable key")
    return key


def load_settings(environ: Mapping[str, str] | None = None) -> ServiceSettings:
    """Resolve the two settings, or raise :class:`SimError` before any
    network call. The key file's content never appears in the message."""
    env = os.environ if environ is None else environ
    url = env.get(ENV_URL, "").strip()
    if not url:
        raise _unconfigured(f"set ${ENV_URL} to the launch service's URL")
    try:
        parts = split_url(url, f"${ENV_URL}")
    except ValueError as exc:
        raise _unconfigured(str(exc)) from None
    if parts.query or parts.fragment:
        raise _unconfigured(f"${ENV_URL} must not carry a query or fragment")
    key_file = env.get(ENV_KEY_FILE, "").strip()
    if not key_file:
        raise _unconfigured(f"set ${ENV_KEY_FILE} to the seat's key file")
    return ServiceSettings(parts=parts, key=_read_key(os.path.expanduser(key_file)))


def _connection(parts: SplitResult, timeout: float) -> http.client.HTTPConnection:
    if parts.scheme == "https":
        return http.client.HTTPSConnection(parts.netloc, timeout=timeout)
    return http.client.HTTPConnection(parts.netloc, timeout=timeout)


def _retry_after(payload: Any, header: str | None) -> float | None:
    seconds = payload.get("retry_after_s") if isinstance(payload, dict) else None
    if is_finite_number(seconds):
        return max(0.0, float(seconds))
    if header is not None and header.strip().isdigit():
        return float(int(header.strip()))
    return None


class ServiceClient:
    """JSON calls against one launch service.

    Every route this client uses is safe to repeat: reads, and writes the
    service makes idempotent on the request id and admission. Lost responses,
    gateway errors and the service's own "retry" answers are retried a bounded
    number of times, with the same body and precondition. Once :attr:`stop` is
    set nothing more is sent, not even a retry."""

    def __init__(
        self, settings: ServiceSettings, *, timeout: float = CALL_TIMEOUT_S
    ) -> None:
        self._parts = settings.parts
        self._headers = {
            "Authorization": f"Bearer {settings.key}",
            "Accept": "application/json",
        }
        self._timeout = timeout
        self.stop = RunStop()

    def __repr__(self) -> str:
        return "ServiceClient(<launch service>)"

    def _once(
        self, method: str, path: str, body: dict[str, Any] | None, admission: int | None
    ) -> tuple[int, Any, str | None]:
        headers = dict(self._headers)
        if admission is not None:
            headers["If-Match"] = f'"{admission}"'
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        conn = _connection(self._parts, self._timeout)
        try:
            conn.request(
                method, self._parts.path.rstrip("/") + path, body=data, headers=headers
            )
            response = conn.getresponse()
            raw = response.read(_MAX_BODY + 1)
            header = response.getheader("Retry-After")
            status = response.status
        finally:
            conn.close()
        if len(raw) > _MAX_BODY:
            raise ServiceError(
                f"the launch service's answer is over {_MAX_BODY >> 20} MiB, the "
                "most this client reads",
                code=BAD_RESPONSE_CODE,
                status=status,
            )
        try:
            payload = json.loads(raw) if raw else None
        except ValueError:
            payload = None
        return status, payload, header

    def call(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        what: str,
        admission: int | None = None,
    ) -> tuple[int, dict[str, Any]]:
        """One service call: ``(status, body)`` of a 2xx answer, else
        :class:`ServiceError`. ``what`` names the call in messages."""
        waited = 0.0
        attempt = 0
        unsettled = False
        while True:
            attempt += 1
            failure: ServiceError
            hint: float | None = None
            self.stop.check()
            try:
                status, payload, header = self._once(method, path, body, admission)
            except (OSError, http.client.HTTPException) as exc:
                failure = ServiceError(
                    f"cannot reach the launch service to {what}: {type(exc).__name__}",
                    code=SERVICE_UNREACHABLE_CODE,
                )
            else:
                if 200 <= status < 300:
                    if not isinstance(payload, dict):
                        raise ServiceError(
                            f"the launch service's answer to {what} is not a "
                            "JSON object",
                            code=BAD_RESPONSE_CODE,
                            status=status,
                        )
                    return status, payload
                failure = refusal(status, payload, what)
                failure.unsettled = unsettled
                if not _retryable(status, failure.error):
                    raise failure
                hint = _retry_after(payload, header)
            unsettled = True
            delay = min(
                _backoff_s(attempt) if hint is None else hint, RETRY_MAX_SLEEP_S
            )
            if attempt >= RETRY_ATTEMPTS or waited + delay > RETRY_TOTAL_WAIT_S:
                raise _gave_up(failure, attempt)
            # `time.sleep` is looked up per call, so a test can replace it.
            self.stop.sleep(delay, time.sleep)
            waited += delay


def _backoff_s(attempt: int) -> float:
    """Doubling with jitter, so concurrent clients do not retry in step."""
    return float(_RETRY_BASE_S * (2 ** (attempt - 1)) * (0.5 + random.random()))


def _retryable(status: int, error: str | None) -> bool:
    # The request may have closed before its final outputs became available.
    if status == 409:
        return error == "outputs_unavailable"
    return status in _RETRYABLE_STATUSES or (
        status == 503 and error in RETRYABLE_ERRORS
    )


def _gave_up(failure: ServiceError, attempts: int) -> ServiceError:
    code = failure.code
    if code is None or code == SERVICE_REFUSED_CODE:
        code = SERVICE_UNAVAILABLE_CODE
    gave_up = ServiceError(
        f"{failure.detail} (gave up after {attempts} attempts)",
        code=code,
        status=failure.status,
        error=failure.error,
        details={**(failure.details or {}), "attempts": attempts},
    )
    gave_up.unsettled = True
    return gave_up


# --- presigned transfers: no key, and the URL stays out of every message ---
def _transfer_parts(url: Any, what: str) -> SplitResult:
    try:
        if not isinstance(url, str):
            raise ValueError(f"{what} is missing")
        return split_url(url, what)
    except ValueError as exc:
        raise ServiceError(str(exc), code=BAD_RESPONSE_CODE) from None


def _target(parts: SplitResult) -> str:
    return (parts.path or "/") + (f"?{parts.query}" if parts.query else "")


def _rejected(verb: str, status: int, raw: bytes, code: str) -> TransferRejected:
    found = _STORE_CODE_RE.search(raw.decode("utf-8", "replace"))
    suffix = f" ({found.group(1)})" if found else ""
    return TransferRejected(
        f"the job store rejected the presigned {verb}: HTTP {status}{suffix}",
        code=code,
        status=status,
        error=found.group(1) if found else None,
    )


def _form_head(boundary: str, fields: Mapping[str, str], name: str) -> bytes:
    lines: list[str] = []
    for key, value in fields.items():
        if '"' in key or "\r" in key or "\n" in key or "\r" in value or "\n" in value:
            raise ServiceError(
                "the upload form the launch service relayed is malformed",
                code=BAD_RESPONSE_CODE,
            )
        lines += [
            f"--{boundary}",
            f'Content-Disposition: form-data; name="{key}"',
            "",
            value,
        ]
    lines += [
        f"--{boundary}",
        f'Content-Disposition: form-data; name="file"; filename="{name}"',
        "Content-Type: application/octet-stream",
        "",
        "",
    ]
    return "\r\n".join(lines).encode("utf-8")


def post_file(
    url: Any,
    fields: Mapping[str, str],
    source: str,
    size: int,
    *,
    timeout: float = TRANSFER_TIMEOUT_S,
    check: Callable[[], None] | None = None,
) -> None:
    """Send ``source`` as the ``file`` part of one presigned POST, streaming
    it. The store's policy fixes the object key and the exact size, so the
    form fields are sent exactly as relayed, before the file. ``check`` is
    called before each chunk and ends the transfer by raising."""
    parts = _transfer_parts(url, "the upload URL")
    boundary = uuid.uuid4().hex
    head = _form_head(boundary, fields, "input")
    tail = f"\r\n--{boundary}--\r\n".encode()
    conn = _connection(parts, timeout)
    try:
        conn.putrequest("POST", _target(parts))
        conn.putheader("Content-Type", f"multipart/form-data; boundary={boundary}")
        conn.putheader("Content-Length", str(len(head) + size + len(tail)))
        conn.endheaders(head)
        with open(source, "rb") as handle:
            while chunk := handle.read(_CHUNK):
                if check is not None:
                    check()
                conn.send(chunk)
        conn.send(tail)
        response = conn.getresponse()
        raw = b""
        with contextlib.suppress(OSError, http.client.HTTPException):
            raw = response.read(_MAX_ERROR_BODY)
        status = response.status
    except (OSError, http.client.HTTPException) as exc:
        raise ServiceError(
            f"the presigned upload failed in transit: {type(exc).__name__}",
            code=UPLOAD_FAILED_CODE,
        ) from None
    finally:
        conn.close()
    if status not in _UPLOAD_OK:
        raise _rejected("upload", status, raw, UPLOAD_FAILED_CODE)


def get_file(
    url: Any,
    destination: str,
    size: int,
    *,
    timeout: float = TRANSFER_TIMEOUT_S,
    check: Callable[[], None] | None = None,
) -> None:
    """Fetch one presigned GET into ``destination``, through a temporary
    file beside it, and require the announced byte count. ``check`` is called
    before each chunk and ends the transfer by raising."""
    parts = _transfer_parts(url, "the output URL")
    partial = None
    conn = _connection(parts, timeout)
    count = 0
    try:
        conn.request("GET", _target(parts))
        response = conn.getresponse()
        if response.status != 200:
            raw = b""
            with contextlib.suppress(OSError, http.client.HTTPException):
                raw = response.read(_MAX_ERROR_BODY)
            raise _rejected("download", response.status, raw, DOWNLOAD_FAILED_CODE)
        with tempfile.NamedTemporaryFile(
            dir=os.path.dirname(destination), delete=False
        ) as handle:
            partial = handle.name
            while chunk := response.read(_CHUNK):
                if check is not None:
                    check()
                handle.write(chunk)
                count += len(chunk)
        if count != size:
            raise ServiceError(
                f"a downloaded output has {count} bytes where the launch service "
                f"announced {size}",
                code=DOWNLOAD_FAILED_CODE,
            )
        os.replace(partial, destination)
        partial = None
    except (OSError, http.client.HTTPException) as exc:
        raise ServiceError(
            f"the presigned download failed in transit: {type(exc).__name__}",
            code=DOWNLOAD_FAILED_CODE,
        ) from None
    finally:
        if partial is not None:
            with contextlib.suppress(OSError):
                os.unlink(partial)
        conn.close()
