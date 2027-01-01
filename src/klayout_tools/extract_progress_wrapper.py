"""The ``run_extract`` timer wrapper, and how a verb that runs extractions of
its own turns their heartbeat on (issues #3181, #11175).

:mod:`klayout_tools.extract_progress` holds the timer itself.
"""

from __future__ import annotations

import contextlib
import functools
import sys
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from typing import Any

from . import extract_progress

# `(progress, label)` for a `run_extract` whose caller does not choose
# `progress` itself; set by `nested_heartbeat` (issue #11175).
_nested: ContextVar[tuple[bool | str, str]] = ContextVar(
    "klt_extract_nested_progress", default=(False, "klt extract")
)


def _timed(func: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
    """Wrap :func:`~klayout_tools.extract.run_extract` with the stage timer.

    Adds the additive ``timing`` object to the report and, when the caller
    passes ``progress=True``, narrates stage starts/finishes and a heartbeat
    to stderr (never stdout); ``progress="heartbeat"`` emits the heartbeat
    alone. A call that asks for neither takes :func:`nested_heartbeat`'s
    setting, if it runs inside one. ``progress`` is consumed here, so the
    wrapped function's own signature is unchanged.
    """

    @functools.wraps(func)
    def wrapper(
        *args: Any, progress: bool | str = False, **kwargs: Any
    ) -> dict[str, Any]:
        label = "klt extract"
        if not progress:
            progress, label = _nested.get()
        timer = extract_progress.StageTimer(progress=progress, label=label)
        with extract_progress.active_timer(timer):
            result = func(*args, **kwargs)
        result["timing"] = timer.report()
        return result

    return wrapper


@contextlib.contextmanager
def nested_heartbeat(label: str, *, enabled: bool) -> Iterator[None]:
    """Give the extractions a verb runs inside the block the heartbeat
    ``klt extract`` shows by default, prefixed ``label`` (issue #11175).

    Lines appear only when stderr is not a TTY and a run is long enough to
    reach the first one. ``enabled=False`` leaves the block silent.
    """
    if not enabled or sys.stderr.isatty():
        yield
        return
    token = _nested.set(("heartbeat", label))
    try:
        yield
    finally:
        _nested.reset(token)


def _staged(name: str, func: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
    """Call ``func`` as timed stage ``name`` (issue #3181)."""
    with extract_progress.stage(name):
        return func(*args, **kwargs)
