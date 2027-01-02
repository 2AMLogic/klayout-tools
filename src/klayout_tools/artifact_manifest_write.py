"""The manifest write of ``klt artifact put --manifest``: the merged manifest
moved into place whole, or not at all (issue #10432), with the access of a
file written there directly (issue #12598).

:func:`write_manifest` is what :func:`.artifact_objects.add_entries` calls
once it has merged its entries. It lives in a module of its own because
``artifact_objects`` -- put, get and delete -- sits at the per-file size
ratchet's hard limit, as the upload step in :mod:`.artifact_put` does.
"""

from __future__ import annotations

import json
import os
import stat
import uuid
from typing import Any

from .artifact_verify import ArtifactError


def _replaced_mode(path: str) -> int | None:
    """Permission bits of the manifest at ``path``, or ``None`` when there is
    no regular file there to replace."""
    try:
        found = os.stat(path).st_mode
    except FileNotFoundError:
        return None
    return found & 0o777 if stat.S_ISREG(found) else None


def write_manifest(path: str, manifest: dict[str, Any]) -> None:
    """Write ``manifest`` to ``path`` atomically, through a temporary file
    beside it. A manifest it replaces keeps its permission bits; a new one gets
    those of any file created in that directory (the caller's umask), because
    a manifest is the public half of a stored artifact and a private temporary
    file's ``0600`` would shut out everyone else who reads the working tree.
    A write the OS refuses is ``write_failed``, ``path`` left as it was, as a
    manifest that cannot be read is ``unreadable_input``."""
    directory = os.path.dirname(os.path.abspath(path))
    tmp = os.path.join(directory, f".manifest-{uuid.uuid4().hex}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    try:
        mode = _replaced_mode(path)
        # Created with the mode it ends with, so never broader than that.
        fd = os.open(tmp, flags, 0o666 if mode is None else mode)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
                if mode is not None:
                    os.chmod(tmp, mode)  # the umask may have cleared bits
                json.dump(manifest, handle, indent=2)
                handle.write("\n")
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
    except OSError as exc:
        raise ArtifactError(
            f"cannot write manifest {path}: {exc.strerror or exc}", "write_failed"
        ) from None
