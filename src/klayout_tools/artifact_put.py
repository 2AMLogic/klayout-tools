"""The upload step of ``klt artifact put``: sending one object to the store
through the URL the broker presigned for it (issue #10001).

:func:`.artifact_objects.put_file` calls :func:`presign_put` for the first
URL and :func:`upload` to send the file. A failed presign identifies the
input by its entry name, path and digest even before a key is available.

A 403 on the first wire PUT triggers one fresh presign. A 403 after a retry
or on the fresh URL ends the upload. The fresh PUT rewinds and reuses the
handle from the first PUT, so replacing the path between requests does not
change the bytes sent.

A 500 or a 503 (:data:`RETRY_STATUSES`) is the store asking for the same PUT
again, so :func:`_put` sends it again on the same URL. Those retries and the
transport retries of :func:`.artifact_verify._transfer` share one budget of
attempts and one backoff schedule per presigned URL (issue #12530). Any other
status ends the upload at once.

The invariants of ``artifact_objects`` and ``artifact_verify`` hold here. A
presigned URL is a bearer credential and is never named in an error, which
names the *object* instead (entry name, key and sha256); and every PUT sends
the file whole, from its first byte.
"""

from __future__ import annotations

import base64
from typing import IO

from . import artifact_verify as _verify  # the backoff, read when it is used
from .artifact_verify import (
    ArtifactError,
    BrokerClient,
    Presigned,
    _check_key,
    _transfer,
    _TransferRejected,
)

#: Store answers to a PUT that are retried on the same URL: S3's
#: ``InternalError`` (500) and its ``SlowDown`` and ``ServiceUnavailable``
#: (503). The status alone decides, because the error body that carries the
#: store's code may not arrive.
RETRY_STATUSES = (500, 503)


def presign_put(
    client: BrokerClient,
    kind: str,
    repo: str,
    sha256: str,
    size: int,
    *,
    name: str,
    path: str,
) -> Presigned:
    """Request the initial or fresh PUT URL, naming the input on failure."""
    try:
        return client.presign("put", kind, repo, sha256, size)
    except ArtifactError as exc:
        raise ArtifactError(
            f"{name or path} (sha256 {sha256}): {exc}",
            exc.code,
            {**exc.details, "name": name, "path": path, "sha256": sha256},
        ) from exc


def _checksum_header(sha256: str) -> str:
    return base64.b64encode(bytes.fromhex(sha256)).decode("ascii")


def _check_checksum_header(headers: dict[str, str], sha256: str) -> None:
    """If the broker bound the upload to a checksum, it must be ours."""
    for name, value in headers.items():
        if name.lower() == "x-amz-checksum-sha256" and value != _checksum_header(
            sha256
        ):
            raise ArtifactError(
                "the artifact broker bound the upload to a different checksum",
                "key_mismatch",
            )


def rejection(exc: ArtifactError, name: str, key: str, sha256: str) -> ArtifactError:
    """The store's rejection of an upload, as an error that names the object.
    One ``put`` sends many files, and which one was rejected, under which
    key, is what tells the caller whether sending it again can help. The
    store's status, code and request id are kept, and so is its message,
    which never names the URL (:class:`.artifact_verify._TransferRejected`)."""
    return ArtifactError(
        f"{name} (key {key}, sha256 {sha256}): {exc}",
        exc.code,
        {**exc.details, "name": name, "key": key, "sha256": sha256},
    )


def _put(answer: Presigned, handle: IO[bytes], size: int) -> None:
    """PUT the open file to one presigned URL, within that URL's attempts.

    ``_transfer`` retries a PUT that fails in transit. A store answer in
    :data:`RETRY_STATUSES` spends an attempt of the same budget: the next one
    starts where that answer left off, after the same jittered backoff, and
    sends the file whole. When the attempts run out, the last rejection is
    raised with ``attempts`` in its details. Any other rejection is raised as
    it is, so a rejection carries ``attempts`` only when retries ran out."""
    caps = _verify.TRANSFER_BACKOFF_S
    attempt = 1
    while True:
        try:
            _transfer(answer, "PUT", handle, size, None, attempt)
            return
        except _TransferRejected as exc:
            attempt = exc.wire_attempt
            if exc.details["http_status"] not in RETRY_STATUSES:
                raise
            if attempt > len(caps):  # that was the last attempt
                exc.details["attempts"] = attempt
                raise
        handle.seek(0)  # the next attempt sends it whole again
        _verify._sleep(_verify._jitter(caps[attempt - 1]))
        attempt += 1


def upload(
    client: BrokerClient,
    answer: Presigned,
    path: str,
    *,
    kind: str,
    repo: str,
    sha256: str,
    size: int,
    name: str,
) -> bool:
    """Upload ``path`` and report whether a PUT succeeded.

    An initial or fresh presign can report the object already present. A
    fresh answer must identify the original key used by the manifest. Each
    presigned URL gets its own attempts (:func:`_put`). A final store
    rejection includes the entry name, key and digest."""
    if answer.exists:
        return False
    key = answer.key
    _check_checksum_header(answer.headers, sha256)
    with open(path, "rb") as handle:
        try:
            _put(answer, handle, size)
        except _TransferRejected as exc:
            if exc.wire_attempt != 1 or exc.details["http_status"] != 403:
                raise rejection(exc, name, key, sha256) from exc
        else:
            return True

        answer = presign_put(client, kind, repo, sha256, size, name=name, path=path)
        _check_key(answer.key, sha256, key)
        if answer.exists:
            return False
        _check_checksum_header(answer.headers, sha256)
        handle.seek(0)
        try:
            _put(answer, handle, size)
        except _TransferRejected as exc:
            raise rejection(exc, name, key, sha256) from exc
    return True
