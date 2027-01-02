"""Report destination state scoped to one single-request CLI invocation.

The execution paths reserve their recovery files before touching them and
enable error reports at the boundary between preflight and execution.
Library calls and batch-set members have no single-request destination.

It also says when a run's report was **delivered**: written out by the CLI, or
returned to a library caller. What a run must keep until then, because it is
the only way back to a result already paid for, waits for :func:`on_delivery`.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from .output_lock import canonical_dir
from .sim_errors import SimError


@dataclass
class _ReportDestination:
    path: str
    ready: bool = False
    recovery_files: list[str] = field(default_factory=list)

    def validate(self, resolved: str) -> None:
        for path in self.recovery_files:
            if resolved == canonical_dir(path):
                raise SimError(
                    f"report destination {self.path!r} conflicts with "
                    f"simulation recovery file {path!r}; choose another report path",
                    code="sim_report_out_collision",
                    carried=(self.path, path),
                )


_destination: ContextVar[_ReportDestination | None] = ContextVar(
    "sim_report_destination", default=None
)


@contextmanager
def track_report_destination(path: str | None) -> Iterator[None]:
    token = _destination.set(_ReportDestination(path) if path else None)
    try:
        yield
    finally:
        _destination.reset(token)


def protect_recovery_files(*paths: str) -> None:
    """Reserve the paths this run creates or consumes before doing any work."""
    if (destination := _destination.get()) is not None:
        destination.recovery_files.extend(paths)
        destination.validate(canonical_dir(os.path.realpath(destination.path)))


def protect_service_record(*artifacts_dirs: str) -> None:
    """Every mode can share these directories, even a local dry run. A
    destination with the record's name is refused wherever it is: another
    run, regrade or set member may keep its own there."""
    from .sim_batch_service_record import OPEN_REQUESTS_FILENAME

    records = [os.path.join(base, OPEN_REQUESTS_FILENAME) for base in artifacts_dirs]
    if (destination := _destination.get()) is not None:
        named = os.path.realpath(destination.path)
        if os.path.basename(named) == OPEN_REQUESTS_FILENAME:
            records.append(named)
    protect_recovery_files(*records)


def check_set_destination(aggregate_path: str | None, dirs: list[str]) -> None:
    """Refuse a ``--batch-set`` aggregate that would replace the service record
    of a member, or of the directory the members' own are in."""
    with track_report_destination(aggregate_path):
        protect_service_record(*dirs, *map(os.path.dirname, dirs))


def protect_corner_recovery(
    artifacts_dir: str,
    checkpoint_path: str,
    backend: str,
    resume: bool | None,
    dry_run: bool,
    attach_job_id: str | None,
) -> None:
    if _destination.get() is None:
        return
    protect_service_record(artifacts_dir)
    if dry_run:
        return
    if resume:
        protect_recovery_files(checkpoint_path)
    if backend == "batch":
        from . import sim_batch_complete, sim_batch_history

        names = (*sim_batch_complete._RETAINED_BATCH_FILES, sim_batch_history._FILENAME)
        protect_recovery_files(*(os.path.join(artifacts_dir, name) for name in names))
        if attach_job_id and attach_job_id.endswith(".json"):
            protect_recovery_files(attach_job_id)


def enable_error_report() -> None:
    """The run has passed preflight and can publish a terminal error."""
    if (destination := _destination.get()) is not None:
        destination.ready = True


def error_report_enabled() -> bool:
    destination = _destination.get()
    return destination is not None and destination.ready


def validate_report_path(resolved: str) -> None:
    """Check the locked destination again in case an alias changed during the run."""
    if (destination := _destination.get()) is not None:
        destination.validate(resolved)


_awaiting_delivery: ContextVar[list[Callable[[bool], None]] | None] = ContextVar(
    "sim_awaiting_delivery", default=None
)


@contextmanager
def delivery_scope(*, returning_delivers: bool = True) -> Iterator[None]:
    """Bound one run's delivery. The outermost scope decides it: returning
    from a library call hands the report over, while the CLI has still to
    write it and says so with :func:`report_delivered`. Leaving any other way
    delivers nothing."""
    if _awaiting_delivery.get() is not None:
        yield
        return
    token = _awaiting_delivery.set([])
    try:
        yield
        if returning_delivers:
            report_delivered()
    finally:
        try:
            _settle(False)
        finally:
            _awaiting_delivery.reset(token)


def on_delivery(settle: Callable[[bool], None]) -> None:
    """Call ``settle`` once it is known whether the run's report was delivered.
    Outside any scope the caller is handed the result itself."""
    waiting = _awaiting_delivery.get()
    if waiting is None:
        settle(True)
    else:
        waiting.append(settle)


def report_delivered() -> None:
    """The run's report is where the caller asked for it."""
    _settle(True)


def _settle(delivered: bool) -> None:
    waiting = _awaiting_delivery.get()
    while waiting:
        waiting.pop(0)(delivered)
