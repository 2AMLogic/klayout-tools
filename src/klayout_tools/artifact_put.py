"""The upload step of ``klt artifact put``: sending one object to the store
through the URL the broker presigned for it (issue #10001).

:func:`upload` is what :func:`.artifact_objects.put_file` calls once the
broker has presigned a put. It lives in a module of its own because
``artifact_objects`` -- put, get and delete -- sits at the per-file size
ratchet's hard limit, and because the retry on a refused URL and the error
that names the object are one concern: what to do when the store says no.

A 403 on the first wire PUT triggers one fresh presign. A refusal after a
transport retry (:func:`.artifact_verify._transfer`) or on the fresh URL
ends the upload. The fresh PUT rewinds and reuses the handle from the first
PUT, so replacing the path between requests does not change the bytes sent.

The invariants of ``artifact_objects`` and ``artifact_verify`` hold here. A
presigned URL is a bearer credential and is never named in an error, which
names the *object* instead (entry name, key and sha256); and every PUT sends
the file whole, from its first byte.
"""

from __future__ import annotations

import base64

from .artifact_verify import (
    ArtifactError,
    BrokerClient,
    Presigned,
    _check_key,
    _transfer,
    _TransferRejected,
)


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
    fresh answer must identify the original key used by the manifest. A final
    store rejection includes the entry name, key and digest."""
    if answer.exists:
        return False
    key = answer.key
    _check_checksum_header(answer.headers, sha256)
    with open(path, "rb") as handle:
        try:
            _transfer(answer, "PUT", handle, size, None)
        except _TransferRejected as exc:
            if exc.wire_attempt != 1 or exc.details["http_status"] != 403:
                raise rejection(exc, name, key, sha256) from exc
        else:
            return True

        answer = client.presign("put", kind, repo, sha256, size)
        _check_key(answer.key, sha256, key)
        if answer.exists:
            return False
        _check_checksum_header(answer.headers, sha256)
        handle.seek(0)
        try:
            _transfer(answer, "PUT", handle, size, None)
        except _TransferRejected as exc:
            raise rejection(exc, name, key, sha256) from exc
    return True
