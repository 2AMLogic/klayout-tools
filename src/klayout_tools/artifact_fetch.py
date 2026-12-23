"""The download step of ``klt artifact get``: fetching one object from the
store into a verified local file (issues #4063, #10465).

:func:`fetch_to` is what the single-object ``get``, each entry of ``get --all``
(:mod:`.artifact_restore`), ``klt sta`` and ``klt signoff`` call to bring an
object's bytes onto this machine. Importers reach it as
``artifact_objects.fetch_to``. It lives in a module of its own, like
:mod:`.artifact_put`, because ``artifact_objects`` -- put, get and delete --
sits at the per-file size ratchet's hard limit, and because the temporary file
and the error for a write to it that fails are one concern.

The bytes are streamed into a ``.part`` file, and the loop that reads them off
the wire (:func:`.artifact_verify._transfer`) calls the file's ``write`` inside
its own transport-error handler, where every ``OSError`` is a failed transfer.
A local write that fails there -- a full disk, a file-size limit -- is not one,
and transferring again cannot help. So the ``write`` handed to that loop raises
``write_failed`` itself, naming the file and the OS reason: an
:class:`~.artifact_verify.ArtifactError`, which the loop's handler lets through.

The second invariant of ``artifact_objects`` holds here: bytes are trusted only
after re-hashing, so nothing unverified is ever delivered.
"""

from __future__ import annotations

import contextlib
import os
import tempfile
from collections.abc import Callable
from typing import IO, Any

from .artifact_verify import (
    _CHUNK,
    ArtifactError,
    BrokerClient,
    FetchTarget,
    _integrity_problem,
)


def _write_to(handle: IO[bytes], where: str) -> Callable[[bytes], None]:
    """``handle.write`` as the sink of a fetch. An ``OSError`` from it is
    ``write_failed`` naming ``where``, the file the bytes were bound for."""

    def write(chunk: bytes) -> None:
        try:
            handle.write(chunk)
        except OSError as exc:
            raise ArtifactError(
                f"cannot write {where}: {exc.strerror or exc}", "write_failed"
            ) from None

    return write


def fetch_to(
    client: BrokerClient, target: FetchTarget, output: IO[bytes] | str
) -> dict[str, Any]:
    """Fetch ``target`` and deliver it to ``output`` (a path or a binary
    stream) **only** once its recomputed sha256 matches the requested digest
    and the key's. The bytes land in a temporary file first; a mismatch
    deletes it and raises, so nothing unverified is ever written out.

    A write to the temporary file that fails mid-download is ``write_failed``,
    not the ``transfer_failed`` of a connection that dropped. It names
    ``output`` when that is a path, and the temporary file otherwise."""
    directory = (
        os.path.dirname(os.path.abspath(output)) if isinstance(output, str) else None
    )
    if directory is not None:
        os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".klt-artifact-", suffix=".part", dir=directory)
    try:
        handle = os.fdopen(fd, "wb")
        try:
            sink = _write_to(handle, output if isinstance(output, str) else tmp)
            observed = client.fetch_into(target, sink)
        except BaseException:
            # The fetch's failure is the error. Closing flushes what the handle
            # still holds, and a full disk refuses that a second time.
            with contextlib.suppress(OSError):
                handle.close()
            raise
        handle.close()
        problem = _integrity_problem(target, observed)
        if problem is not None:
            raise ArtifactError(
                f"refusing to write {target.sha256}: fetched bytes fail "
                f"{problem.replace('_', ' ')} "
                f"(got sha256 {observed['sha256']}, {observed['size']} bytes)",
                problem,
                {
                    "expected_sha256": target.sha256,
                    "observed_sha256": observed["sha256"],
                },
            )
        if isinstance(output, str):
            os.replace(tmp, output)
        else:
            with open(tmp, "rb") as verified:
                while chunk := verified.read(_CHUNK):
                    output.write(chunk)
            output.flush()
        return observed
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
