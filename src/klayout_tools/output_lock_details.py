"""Error-envelope details for a refused output-directory lock (issue #4692)."""

from __future__ import annotations

from typing import Any

from .output_lock import OutputDirLockedError, OutputLockError


def lock_details(exc: OutputLockError) -> dict[str, Any] | None:
    """Structured owner of a refused output directory; ``None`` for lock errors
    that carry none. Unknown owner fields are ``null``."""
    if not isinstance(exc, OutputDirLockedError):
        return None
    return {
        "owner_pid": exc.owner_pid,
        "owner_acquired_at": exc.owner_acquired_at,
        "locked_directory": exc.locked_directory,
        "relation": exc.relation,
    }
