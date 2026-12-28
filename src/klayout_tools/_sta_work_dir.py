"""Where one ``klt sta`` run writes its files (``--work-dir``, issue #10184)."""

from __future__ import annotations

import os
from contextlib import ExitStack

from .output_lock import hold_output_dir
from .post_route_sta_errors import PostRouteStaError


def resolve_work_dir(
    request_dir: str, work_dir: str | None, *, ownership: ExitStack | None = None
) -> str:
    """Create and return the directory for generated files.

    A relative ``work_dir`` resolves from the caller's cwd. Without one, the
    run writes to ``.klt/sta`` beside the request. Inputs resolve from
    ``request_dir`` in either case.

    With the run's ownership stack, lock the directory before creating it and
    hold the lock until the stack closes. A competing run then fails before
    it can overwrite the owning session's Tcl, metrics or SDF.
    """
    output_dir = (
        os.path.abspath(work_dir)
        if work_dir is not None
        else os.path.join(request_dir, ".klt", "sta")
    )
    if ownership is not None:
        ownership.enter_context(hold_output_dir(output_dir))
    try:
        os.makedirs(output_dir, exist_ok=True)
    except OSError as exc:
        raise PostRouteStaError(
            f"could not create output directory '{output_dir}': {exc}"
        ) from exc
    return output_dir
