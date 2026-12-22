"""Where one ``klt sta`` run writes its files (``--work-dir``, issue #10184)."""

from __future__ import annotations

import os

from .post_route_sta_errors import PostRouteStaError


def work_dir_path(request_dir: str, work_dir: str | None) -> str:
    """The directory the run writes into, whether or not it exists yet.

    ``None`` keeps the default ``<request_dir>/.klt/sta``. A ``work_dir`` is
    used as given, with no ``.klt/sta`` beneath it, and a relative one resolves
    from the caller's cwd rather than the request's directory.
    """
    if work_dir is not None:
        return os.path.abspath(work_dir)
    return os.path.join(request_dir, ".klt", "sta")


def resolve_work_dir(request_dir: str, work_dir: str | None) -> str:
    """Create and return the directory the run writes into.

    The directory :func:`work_dir_path` names. Only what the run *writes*
    moves -- generated Tcl, OpenROAD metrics and retained logs, stub or bound
    macro LEFs, any SDF; the request's inputs resolve from ``request_dir``
    either way.

    Raises :class:`PostRouteStaError` when the directory cannot be created.
    """
    output_dir = work_dir_path(request_dir, work_dir)
    try:
        os.makedirs(output_dir, exist_ok=True)
    except OSError as exc:
        raise PostRouteStaError(
            f"could not create output directory '{output_dir}': {exc}"
        ) from exc
    return output_dir
