"""Name the post-route step a failure came out of (issue #9493), and its
passes as they run (issue #10927).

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

The same merge could also run for well over an hour on a large block without
a word, and a run ended by an external ``timeout`` left nothing that said
which pass it was in. A signal handler cannot say it afterwards: it runs only
between bytecodes, so inside one long native KLayout call it would wait for
the call to return, and SIGTERM would no longer end the process at once. The
merge installs none; :func:`narrated` gives it a log that writes ahead:

* :func:`post_route_pass` names one pass on the active log -- a ``started``
  line and a ``finished in <s>`` line on stderr, each flushed as it happens
  (:class:`~klayout_tools.extract_progress.StageTimer`, heartbeat included),
  and stdout untouched; inside a pass :func:`post_route_note` writes one
  further line (the M4 grid repair's target count) and
  :func:`post_route_count` puts a ``-- done/total`` count on its heartbeat
  and ``finished`` lines;
* ``<GDS stem>_post_route_progress.json``, beside the GDS the merge writes,
  is rewritten before each pass starts and after it ends. It holds the pass in
  progress, the passes finished with their seconds, and a ``status`` that
  stays ``in_progress`` until the merge returns: after a SIGTERM or SIGKILL
  it names the pass that was running, and never reads as success.

A repair pass has one name in all three places -- its error, its lines and
the record -- because :func:`post_route_step` opens a :func:`post_route_pass`.
"""

from __future__ import annotations

import contextlib
import functools
import json
import os
import time
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any, ParamSpec, TextIO, TypeVar, cast

from ._broken_pipe import ensure_stderr
from .extract_progress import HEARTBEAT_INTERVAL_S as _STAGE_HEARTBEAT_S
from .extract_progress import StageTimer
from .place_and_route_base import PlaceAndRouteError

#: ``step`` of the artifact post-condition (:func:`require_artifact`).
ROUTE_ARTIFACTS_STEP = "route_artifacts"

#: Prefix of every progress line a narrated merge writes.
PROGRESS_LABEL = "klt place-and-route post-route"

#: Seconds between a narrated merge's ``still running`` lines: the stage
#: timer's own interval.
HEARTBEAT_INTERVAL_S = _STAGE_HEARTBEAT_S

#: Appended to the stem of the GDS a merge writes: its record file.
RECORD_SUFFIX = "_post_route_progress.json"

_P = ParamSpec("_P")
_R = TypeVar("_R")

_active: ContextVar[_MergeProgress | None] = ContextVar(
    "klt_post_route_progress", default=None
)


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


class _MergeProgress:
    """One merge's pass log: the stderr lines, and the record file."""

    def __init__(
        self,
        record_path: str,
        *,
        hdl_toplevel: str,
        gds: str,
        stream: TextIO | None = None,
    ) -> None:
        self._path = record_path
        self._top = hdl_toplevel
        self._gds = os.path.basename(gds)
        self._clock = time.monotonic()
        self._started = time.time()
        self._passes: list[dict[str, Any]] = []
        self._current: str | None = None
        self._timer = StageTimer(
            progress=True,
            stream=stream,
            heartbeat_s=HEARTBEAT_INTERVAL_S,
            label=PROGRESS_LABEL,
        )

    def _write(self, status: str, **extra: Any) -> None:
        """Replace the record with the merge's state as of now. Progress is
        something a merge can do without: a record it cannot write is
        dropped, never raised (as for ``klt extract``, issue #10747)."""
        record = {
            "schema_version": 1,
            "step": "def_to_gds_merge",
            "status": status,
            "hdl_toplevel": self._top,
            "gds": self._gds,
            "pid": os.getpid(),
            "started_at": _iso(self._started),
            "updated_at": _iso(time.time()),
            "elapsed_s": round(time.monotonic() - self._clock, 1),
            "current_pass": self._current,
            "passes": list(self._passes),
            **extra,
        }
        # Write, then rename over the previous record: a process killed
        # mid-write leaves that one whole, never a truncated file.
        temporary = self._path + ".tmp"
        try:
            with open(temporary, "w", encoding="utf-8") as handle:
                json.dump(record, handle, indent=2)
                handle.write("\n")
                handle.flush()
                try:
                    os.fsync(handle.fileno())
                except OSError:
                    pass
            os.replace(temporary, self._path)
        except OSError:
            pass

    @contextlib.contextmanager
    def pass_(self, name: str, note: str | None = None) -> Iterator[None]:
        """Open pass ``name``: on disk and on stderr before it runs, timed
        and closed when it returns. A pass that raises stays the current one
        and is not among the finished."""
        self._current = name
        self._write("in_progress")
        started = time.monotonic()
        with self._timer.stage(name, note=note):
            yield
        self._passes.append(
            {"pass": name, "elapsed_s": round(time.monotonic() - started, 3)}
        )
        self._write("in_progress")

    def note(self, note: str) -> None:
        """One flushed line ``<pass> <note>`` about the open pass."""
        self._timer.note(note)

    def count(self, done: int, total: int, unit: str) -> None:
        """``-- done/total unit`` on the open pass's next heartbeat and
        ``finished`` lines."""
        self._timer.stage_count(done, total, unit=unit)

    def __enter__(self) -> None:
        self._timer.start()
        self._write("in_progress")

    def __exit__(self, exc_type, exc, tb) -> None:
        self._timer.close()
        if exc is None:
            self._current = None
            self._write("complete")
        else:
            self._write("failed", error=_describe(exc))


def _iso(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat()


def _describe(exc: BaseException) -> str:
    if isinstance(exc, PlaceAndRouteError):
        return str(exc)
    return f"{type(exc).__name__}: {exc}"


def record_path_for(out_path: str) -> str:
    """The record file of a merge that writes ``out_path``: beside it, on its
    stem, so ``--from-def`` never touches the full flow's record."""
    return os.path.splitext(out_path)[0] + RECORD_SUFFIX


@contextlib.contextmanager
def post_route_progress(
    out_path: str, *, hdl_toplevel: str, stream: TextIO | None = None
) -> Iterator[None]:
    """Log the passes of one merge that writes ``out_path``.

    The record is written at once, so it replaces what an earlier run left
    even if this merge stops before its first pass. A merge that raises
    leaves it ``failed``, with the message; one that is killed leaves
    ``in_progress``, naming the pass.
    """
    if stream is None:
        ensure_stderr()
    progress = _MergeProgress(
        record_path_for(out_path),
        hdl_toplevel=hdl_toplevel,
        gds=out_path,
        stream=stream,
    )
    token = _active.set(progress)
    try:
        with progress:
            yield
    finally:
        _active.reset(token)


@contextlib.contextmanager
def post_route_pass(name: str, *, note: str | None = None) -> Iterator[None]:
    """Name one pass of the merge on the active log; a no-op without one.

    ``note`` ends the ``started`` line, for a pass whose native calls hold
    the interpreter lock so the heartbeat stays silent until it returns.
    """
    progress = _active.get()
    if progress is None:
        yield
        return
    with progress.pass_(name, note):
        yield


@contextlib.contextmanager
def post_route_step(step: str) -> Iterator[None]:
    """Name the step's pass on the active log, then re-raise anything the
    block raises as :class:`PostRouteStepError`.

    Usable as a ``with`` block or as a decorator. The innermost step wins: an
    error already naming a step passes through untouched, so the DEF->GDS
    merge's own repair passes keep their names when the merge as a whole is
    wrapped. ``KeyboardInterrupt`` and the other ``BaseException`` that are
    not ``Exception`` are never converted.
    """
    try:
        with post_route_pass(step):
            yield
    except PostRouteStepError:
        raise
    except Exception as exc:
        raise PostRouteStepError(step, exc) from exc


def post_route_note(note: str) -> None:
    """Write one flushed line ``<open pass> <note>`` on the active log; a
    no-op without one or with no open pass.

    For a pass that learns the size of its job before doing it: the M4 grid
    repair names its target count once its scan is done, so a run ended
    inside the repairs still says how many there were (issue #11644).
    """
    progress = _active.get()
    if progress is not None:
        progress.note(note)


def post_route_count(done: int, total: int, unit: str) -> None:
    """Record ``done`` of ``total`` ``unit`` for the open pass: its next
    heartbeat lines and its ``finished`` line end with ``-- done/total unit``.
    A no-op without a log."""
    progress = _active.get()
    if progress is not None:
        progress.count(done, total, unit)


def narrated(merge: Callable[_P, _R]) -> Callable[_P, _R]:
    """Log the passes of every call of ``merge``, the DEF->GDS merge.

    The merge takes ``out_path`` and ``hdl_toplevel`` as keyword arguments,
    which name the record and its header. Both entry points -- the flow and
    ``--from-def`` -- call the same function, so both are logged the same,
    and a library caller needs nothing for it.
    """

    @functools.wraps(merge)
    def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        # The merge declares both as keyword-only strings; `cast` says so.
        out_path, hdl_toplevel = (
            cast(str, kwargs["out_path"]),
            cast(str, kwargs["hdl_toplevel"]),
        )
        with post_route_progress(out_path, hdl_toplevel=hdl_toplevel):
            return merge(*args, **kwargs)

    return wrapper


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
