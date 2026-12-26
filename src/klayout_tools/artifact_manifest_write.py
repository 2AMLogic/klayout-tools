"""The manifest write of ``klt artifact put --manifest``: the merged manifest
moved into place whole, or not at all (issue #10432).

:func:`write_manifest` is what :func:`.artifact_objects.add_entries` calls
once it has merged its entries. It lives in a module of its own because
``artifact_objects`` -- put, get and delete -- sits at the per-file size
ratchet's hard limit, as the upload step in :mod:`.artifact_put` does.
"""

from __future__ import annotations

import json
import os
import tempfile
from typing import Any

from .artifact_verify import ArtifactError


def write_manifest(path: str, manifest: dict[str, Any]) -> None:
    """Write ``manifest`` to ``path`` atomically, through a temporary file
    beside it. A write the OS refuses is ``write_failed``, ``path`` left as it
    was, as a manifest that cannot be read is ``unreadable_input``."""
    directory = os.path.dirname(os.path.abspath(path))
    try:
        fd, tmp = tempfile.mkstemp(prefix=".manifest-", suffix=".tmp", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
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
