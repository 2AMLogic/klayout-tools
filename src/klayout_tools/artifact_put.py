"""The upload step of ``klt artifact put``: sending one object to the store
through the URL the broker presigned for it (issue #10001).

:func:`upload` is what :func:`.artifact_objects.put_file` calls once the
broker has presigned a put. It lives in a module of its own because
``artifact_objects`` -- put, get and delete -- sits at the per-file size
ratchet's hard limit, and because the retry on a refused URL and the error
that names the object are one concern: what to do when the store says no.

Why a 403 is presigned again, and nothing else is. A presigned PUT that
fails in transit is already retried on a fresh connection
(:func:`.artifact_verify._transfer`). A URL the store *refused* was raised
at once, and one refusal ended a whole put of many files with no object
named. But the store can refuse a URL once with nothing wrong with the
object: what it refused is the URL's signature, not bytes it has seen. An
object is named by its digest, so the same bytes sent to a freshly presigned
URL store the same object. A 403 on an upload's first attempt therefore
earns exactly one fresh presign and one more PUT; a 403 the second time, any
other status and a transport failure after its attempts are final.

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
    which never names the URL (:func:`.artifact_verify._transfer_failure`)."""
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
) -> None:
    """PUT ``path`` to the URL ``answer`` presigned for it (the module
    docstring: a 403 on this first try earns one fresh presign and one more
    PUT).

    ``kind``, ``repo``, ``sha256`` and ``size`` are the presign request, sent
    again for the fresh URL. That answer is checked like the first one, and
    its key must also be the first key, the one the manifest is going to
    name; an answer reporting the object already stored is success. A
    rejection that is final is raised naming ``name``. A transfer failure, a
    malformed answer and a bad key are raised as their raisers made them."""
    key = answer.key
    for attempt in (1, 2):
        if answer.exists:
            return
        _check_checksum_header(answer.headers, sha256)
        try:
            with open(path, "rb") as handle:
                _transfer(answer, "PUT", handle, size, None)
            return
        except ArtifactError as exc:
            if "http_status" not in exc.details:
                raise  # failed in transit, or a malformed answer: not a refusal
            if attempt == 2 or exc.details["http_status"] != 403:
                raise rejection(exc, name, key, sha256) from exc
        answer = client.presign("put", kind, repo, sha256, size)
        _check_key(answer.key, sha256, key)
