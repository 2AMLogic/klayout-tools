"""Report the active LVS preparation stage to the KLayout worker's caller."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar

INPUT_PREPARATION = "LVS input preparation"

_active_stage: ContextVar[tuple[Callable[[str], None], str] | None] = ContextVar(
    "_active_stage", default=None
)


@contextmanager
def report_stages(send: Callable[[str], None]) -> Iterator[None]:
    """Use the worker's existing status channel for preparation stages."""
    token = _active_stage.set((send, INPUT_PREPARATION))
    try:
        yield
    finally:
        _active_stage.reset(token)


@contextmanager
def crash_stage(name: str) -> Iterator[None]:
    """Send a stage before entering native code and restore its parent on exit."""
    active = _active_stage.get()
    if active is None:
        yield
        return

    send, previous = active
    send(name)
    token = _active_stage.set((send, name))
    try:
        yield
    finally:
        _active_stage.reset(token)
        send(previous)
