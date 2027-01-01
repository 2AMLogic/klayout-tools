"""Why a signal ended a deck unit's engine, and the memory the engine used
(issue #12541).

A corner whose engine is killed reports ``engine_killed`` and, on stated
evidence, ``corners[].memory_kill`` (:mod:`sim_memory_kill`). A deck unit
reported only ``ngspice exited with code -9``. :class:`Watch` brackets one
unit's engine run with that same classifier and puts what the run showed on
the unit's row:

``engine_killed`` (diagnostic)
    For any signal klt did not send: the signal, the pool width and the host
    memory. It follows ``engine_exit``, which is unchanged, as are
    ``exit_code`` and ``status``. A unit klt killed at its ``timeout_s`` has
    no exit code and gets none.
``memory_kill``
    The ``corners[].memory_kill`` object, same keys and ``basis`` values,
    only on ``SIGKILL`` and only when a basis applied. The counter is
    host-wide, so under a pool it says a kill occurred during the run, never
    that this unit was the victim.
``peak_rss_bytes``
    The engine's own peak resident memory
    (:func:`sim_decks_engine.engine_peak_rss_bytes`), of a killed or
    timed-out engine too. Unlike a pooled corner's (``RUSAGE_CHILDREN`` is
    process-wide, issue #8026) it is read per child, so concurrent units each
    report their own. Absent where it is not known to be the engine's own:
    off Linux, and for an engine that stayed below the peak it was launched
    at, whose kernel figure is the runner's.

Every field is additive and travels in ``unit.json`` with the rest of the row.
"""

from __future__ import annotations

from typing import Any

from . import sim_memory_kill
from .sim_memory_kill import Context as Context
from .sim_memory_kill import bind_context as bind_context

ENGINE_NAME = "ngspice"
PEAK_RSS_FIELD = "peak_rss_bytes"


def killed_by_signal(spawn: Any) -> str | None:
    """The name of the signal that ended the engine, when klt did not send
    it; ``None`` for an exit code, a unit timeout (klt's own kill, which
    leaves no exit code) and an engine that never launched."""
    from .sim import _split_returncode

    if spawn.timed_out or spawn.exit_code is None:
        return None
    return _split_returncode(spawn.exit_code)[1]


class Watch:
    """The host's ``oom_kill`` counter either side of one unit's engine run,
    and what the run left for the unit's row. Construct it right before the
    engine launches; ``context`` is the pool the unit runs in
    (:func:`bind_context`), ``None`` when the caller bound none -- the signal
    is still named, without pool or memory text and with no ``memory_kill``."""

    def __init__(self, context: Context | None) -> None:
        self._oom = sim_memory_kill.Watch(context)
        self._peak: int | None = None

    def engine_gone(self) -> None:
        """Take the second counter reading, right after the engine is reaped
        and before its streams are read back: a sibling killed during that
        read is not evidence about this run."""
        self._oom.engine_gone()

    def stop(self, spawn: Any) -> dict[str, str] | None:
        """Classify how the engine ended. Returns the ``engine_killed``
        diagnostic when a signal klt did not send ended it, else ``None``."""
        signal_name = killed_by_signal(spawn)
        self._oom.stop(signal_name)
        self._peak = spawn.peak_rss_bytes
        if signal_name is None:
            return None
        return self._oom.engine_killed(ENGINE_NAME, "")

    def fields(self) -> dict[str, Any]:
        """The row fields the run supports; empty when it supports none, so
        such a row is what it was before."""
        peak = {PEAK_RSS_FIELD: self._peak} if self._peak else {}
        return {**peak, **sim_memory_kill.corner_field(self._oom.report)}
