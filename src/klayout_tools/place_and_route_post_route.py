"""Name the post-route step a failure came out of (issue #9493).

A routed run ends with work that happens *after* the route stage has
committed: the DEF->GDS merge and the repair passes inside it, and the pin
connectivity audit. A large route costs about an hour, so a failure in one of
those steps must be (a) loud -- an error with a non-zero exit, never a report
a caller can mistake for success -- and (b) attributable to the step that
stopped. :func:`post_route_step` gives every failure in its block the shape
``post-route step '<step>' failed: <cause>`` plus an ``error.step`` field;
:func:`require_artifact` is the post-condition for a step that claims to have
written a file.

``post_route_step`` is applied where each step is *defined* (it is also a
decorator), so every caller gets it: ``klt place-and-route`` and
``--from-def`` alike. The stage commit records (``--resume``, issue #4411) are
written before any of this runs, so a failure here costs only the post-route
steps on resume, not a re-route.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Iterator

from .place_and_route_base import PlaceAndRouteError

#: ``step`` of the artifact post-condition (:func:`require_artifact`).
ROUTE_ARTIFACTS_STEP = "route_artifacts"


class PostRouteStepError(PlaceAndRouteError):
    """A :class:`PlaceAndRouteError` that names the post-route step.

    Everything that handles :class:`PlaceAndRouteError` (the CLI, the
    ``pdk.rebuild_corners`` per-corner recorder, the batch runner) handles
    this unchanged. ``details["step"]`` surfaces as ``error.step`` in the JSON
    envelope and as ``corner_runs[].step``; a wrapped
    :class:`PlaceAndRouteError` keeps its ``code``, ``job_id`` and other
    ``details``.
    """

    def __init__(self, step: str, cause: BaseException | str) -> None:
        code = job_id = None
        details: dict[str, object] = {}
        if isinstance(cause, PlaceAndRouteError):
            detail = str(cause)
            code, job_id = cause.code, cause.job_id
            details.update(cause.details or {})
        elif isinstance(cause, BaseException):
            detail = f"{type(cause).__name__}: {cause}"
        else:
            detail = cause
        details["step"] = step
        super().__init__(
            f"post-route step '{step}' failed: {detail}",
            code=code,
            job_id=job_id,
            details=details,
        )
        self.step = step


@contextlib.contextmanager
def post_route_step(step: str) -> Iterator[None]:
    """Re-raise anything the block raises as :class:`PostRouteStepError`.

    Usable as a ``with`` block or as a decorator. The innermost step wins: an
    error already naming a step passes through untouched, so the DEF->GDS
    merge's own repair passes keep their names when the merge as a whole is
    wrapped. ``KeyboardInterrupt`` and the other ``BaseException`` that are
    not ``Exception`` are never converted.
    """
    try:
        yield
    except PostRouteStepError:
        raise
    except Exception as exc:
        raise PostRouteStepError(step, exc) from exc


def require_artifact(label: str, path: str) -> None:
    """Fail unless ``path`` is a non-empty file.

    A step that reports success without having left its output must not look
    like a success: the pin connectivity audit deliberately downgrades an
    unreadable stream to ``status: "unchecked"``, so without this a missing
    GDS would reach the report as a run whose ``gds_path`` names nothing.
    """
    if not (os.path.isfile(path) and os.path.getsize(path) > 0):
        raise PostRouteStepError(
            ROUTE_ARTIFACTS_STEP,
            f"the {label} '{path}' is missing or empty after the step that "
            "writes it reported success",
        )
