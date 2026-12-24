"""Deadline and heartbeat for the ``klayout`` engine's netlist compare
(issues #4165, #9163).

``NetlistComparer.compare()`` is one blocking native call: on a large flat
design it can run for tens of minutes without output, indistinguishable from
a hang, and it cannot be interrupted from Python in-process. This module
bounds it two ways, both stderr/exit-code only (JSON stdout stays the
contract):

* ``options.compare_timeout_s`` -- the compare runs in a forked child that is
  killed at the deadline; the caller reports ``status: "inconclusive"``
  (never ``match``/``mismatch``).
* a heartbeat line on stderr every :data:`HEARTBEAT_INTERVAL_S` while the
  compare phase runs. It is the one periodic line for that stretch: the
  ``compare`` stage a ``klt lvs`` run has open around it
  (:mod:`klayout_tools.lvs_progress`, issue #10074) keeps its own heartbeat
  quiet meanwhile. A line nobody can read right now is dropped, never
  waited for: one that a full stderr pipe cannot take is skipped, and one
  whose reader has gone is discarded (issue #10747).

The budget is one per compare pass and covers the pass's
``options.derive_net_anchors`` refinement too: that runs in-process before
the guarded compare, so it observes the same deadline between its phases
(:class:`CompareBudget`) and the compare gets what is left.

The deadline preflight returns only a boolean. Because the logger retains
native KLayout objects, a successful preflight is followed by a second
compare to populate the logger in the process building the report. For a
CLI request that process is the supervised worker.
"""

from __future__ import annotations

import contextlib
import multiprocessing
import os
import signal
import sys
import threading
import time
from collections.abc import Callable, Mapping
from multiprocessing.connection import wait as wait_any
from typing import Any

from ._broken_pipe import accepts_line, print_best_effort
from ._jsonnum import is_finite_number
from .extract_progress import heartbeat_paused
from .lvs_base import LvsError

#: Seconds between stderr heartbeat lines.
HEARTBEAT_INTERVAL_S = 30.0

#: Maximum time to wait for a heartbeat still writing to stderr on context exit.
_HEARTBEAT_JOIN_TIMEOUT_S = 0.25

#: How long a child told to stop gets before it is killed itself.
_TERMINATE_GRACE_S = 5.0

COMPARE_TIMEOUT_CODE = "compare_timeout"


class CompareProcessExited(LvsError):
    """The native compare process exited without sending a result."""


class CompareTimeout(Exception):
    """The compare did not finish inside ``options.compare_timeout_s``."""

    def __init__(self, timeout_s: float, elapsed_s: float) -> None:
        super().__init__(f"netlist compare exceeded {timeout_s:g}s")
        self.timeout_s = timeout_s
        self.elapsed_s = elapsed_s


class CompareBudget:
    """One compare pass's wall-clock budget under ``options.compare_timeout_s``
    (issue #9163); unbounded when the option is not set.

    A pass is the ``options.derive_net_anchors`` refinement, when it is on,
    followed by the guarded compare, and both are paid from one budget whose
    clock starts when the derivation starts. The refinement is plain Python
    over the two in-memory circuits, so it is bounded in-process: it calls
    :meth:`check` between its phases, and the compare that follows runs on
    what is left (:meth:`guarded_compare`). The check is not preemptive -- a
    phase that outlives the budget is left to finish and the next checkpoint
    reports the expiry -- so a pass overruns by at most one phase.
    """

    def __init__(self, timeout_s: float | None) -> None:
        self.timeout_s = timeout_s
        self._started = time.monotonic() if timeout_s is not None else 0.0
        self._derivation_s = 0.0
        #: Set by the checkpoint that found the budget spent: what the pass's
        #: compare reports instead of running.
        self.spent: CompareTimeout | None = None

    def check(self) -> None:
        """Record elapsed derivation time and raise if it exhausted the budget.

        The final check runs as derivation returns. Its elapsed time is all
        that is deducted, even if other setup runs before the compare.
        """
        if self.timeout_s is None:
            return
        if self.spent is not None:
            raise self.spent
        self._derivation_s = time.monotonic() - self._started
        if self._derivation_s >= self.timeout_s:
            self.spent = CompareTimeout(self.timeout_s, self._derivation_s)
            raise self.spent

    def guarded_compare(
        self,
        comparer: Any,
        layout_netlist: Any,
        reference_netlist: Any,
        context: Mapping[str, Any],
    ) -> tuple[bool, CompareTimeout | None]:
        """``lvs._guarded_compare`` on what is left of the budget.

        The final derivation checkpoint sets the time deducted from the
        compare's allowance. A timeout reports the original option and the
        combined derivation and compare time. If derivation exhausted the
        budget, return its recorded timeout immediately.
        """
        from .lvs import _guarded_compare

        if self.spent is not None:
            return False, self.spent
        remaining = self.timeout_s
        if remaining is not None:
            remaining -= self._derivation_s
        result, timeout = _guarded_compare(
            comparer, layout_netlist, reference_netlist, remaining, context
        )
        if timeout is None or self.timeout_s is None:
            return result, timeout
        return result, CompareTimeout(
            self.timeout_s, self._derivation_s + timeout.elapsed_s
        )


def parse_compare_timeout(options: Mapping[str, Any], engine: str) -> float | None:
    """Resolve ``options.compare_timeout_s``; ``None`` when omitted.

    Must be a positive, finite JSON number (not a boolean) and is only
    meaningful for the ``klayout`` engine (netgen has ``netgen_timeout_s``).
    """
    if "compare_timeout_s" not in options or options["compare_timeout_s"] is None:
        return None
    value = options["compare_timeout_s"]
    if not is_finite_number(value) or value <= 0:
        raise LvsError("options.compare_timeout_s must be a positive number of seconds")
    if engine != "klayout":
        raise LvsError(
            "options.compare_timeout_s is only supported for engine "
            "'klayout' -- use options.netgen_timeout_s for engine 'netgen'"
        )
    return float(value)


def _describe(context: Mapping[str, Any]) -> str:
    return ", ".join(f"{key}={value}" for key, value in context.items())


def _beat(started: float, context: Mapping[str, Any]) -> None:
    if accepts_line(sys.stderr):
        print_best_effort(
            f"klt lvs: comparing netlists, {time.monotonic() - started:.0f}s elapsed "
            f"({_describe(context)})"
        )


class heartbeat:
    """Context manager: a daemon thread writing a stderr line every
    :data:`HEARTBEAT_INTERVAL_S` while the block runs. Best effort -- it
    relies on the native compare releasing the GIL; the timeout path below
    does not (the parent waits in its own process)."""

    def __init__(self, context: Mapping[str, Any]) -> None:
        self._context = context
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._started = time.monotonic()
        # Issue #10074: the open stage's heartbeat, paused for the block.
        self._stage_heartbeat = contextlib.ExitStack()

    def _run(self) -> None:
        while not self._stop.wait(HEARTBEAT_INTERVAL_S):
            _beat(self._started, self._context)

    def __enter__(self) -> heartbeat:
        self._thread.start()
        self._stage_heartbeat.enter_context(heartbeat_paused())
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        self._thread.join(timeout=_HEARTBEAT_JOIN_TIMEOUT_S)
        self._stage_heartbeat.close()


def _send_result(conn: Any, run: Callable[[], bool]) -> None:
    try:
        conn.send(("ok", run()))
    except BaseException as exc:  # - relayed to the parent
        conn.send(("error", f"{type(exc).__name__}: {exc}"))
    finally:
        conn.close()


def _child(conn: Any, caller: Any, caller_pid: int, run: Callable[[], bool]) -> None:
    """Run ``run`` in a process of its own and kill that process as soon as
    the caller says so or is gone, however it died (issue #10604).

    The comparer holds the GIL for the whole call, so no thread or Python
    signal handler of the comparing process could do this. ``caller`` is this
    process's copy of the caller's end of the pipe. A sibling may inherit that
    end too, so also check for reparenting while waiting for a stop or exit.
    """
    caller.close()
    # Ctrl-C reaches the whole process group; the caller decides what it means.
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    worker = multiprocessing.get_context("fork").Process(
        target=_send_result, args=(conn, run)
    )
    worker.start()
    try:
        while os.getppid() == caller_pid:
            if wait_any([conn, worker.sentinel], timeout=0.25):
                break
    finally:
        worker.kill()
        worker.join()


def run_with_deadline(
    run: Callable[[], bool],
    timeout_s: float,
    context: Mapping[str, Any],
) -> None:
    """Run ``run`` (the blocking compare) in a forked child and wait at most
    ``timeout_s``, emitting heartbeats. Returns ``None`` if the child
    finished; raises :class:`CompareTimeout` at the deadline (child killed
    and reaped) or the library ``LvsError`` if the child failed.

    The child's verdict is discarded -- see the module docstring.
    """
    try:
        mp = multiprocessing.get_context("fork")
    except ValueError as exc:
        raise LvsError(
            "options.compare_timeout_s needs the 'fork' start method, which "
            "this platform does not provide"
        ) from exc
    if multiprocessing.current_process().daemon:
        raise LvsError(
            "a netlist compare with a time limit needs a child process, which "
            "a daemonic multiprocessing worker may not start"
        )
    # Issue #10074: the wait writes the compare's heartbeat itself, so the
    # open stage's own is stopped until the child is reaped (and its thread
    # is not running when the child is forked).
    with heartbeat_paused():
        _wait_for_child(mp, run, timeout_s, context)


def _wait_for_child(
    mp: Any, run: Callable[[], bool], timeout_s: float, context: Mapping[str, Any]
) -> None:
    """The forked child and the parent's wait of :func:`run_with_deadline`."""
    parent_conn, child_conn = mp.Pipe()
    proc = mp.Process(target=_child, args=(child_conn, parent_conn, os.getpid(), run))
    started = time.monotonic()
    proc.start()
    try:
        child_conn.close()
        deadline = started + timeout_s
        next_beat = started + HEARTBEAT_INTERVAL_S
        while True:
            now = time.monotonic()
            if now >= deadline:
                raise CompareTimeout(timeout_s, now - started)
            wait = min(deadline, next_beat) - now
            if parent_conn.poll(wait):
                try:
                    kind, payload = parent_conn.recv()
                except EOFError:
                    raise CompareProcessExited(
                        "the netlist compare process exited without a result; "
                        "no LVS verdict was reached"
                    ) from None
                if kind == "error":
                    raise LvsError(
                        "KLayout's netlist comparer failed internally "
                        f"({payload}); no LVS verdict was reached"
                    )
                return None
            if time.monotonic() >= next_beat:
                _beat(started, context)
                next_beat += HEARTBEAT_INTERVAL_S
    finally:
        # Said, not only implied by the close: another thread's fork may hold
        # a copy of this end. Fails when the child has already finished.
        with contextlib.suppress(OSError):
            parent_conn.send("stop")
        parent_conn.close()
        proc.join(_TERMINATE_GRACE_S)
        if proc.is_alive():
            proc.kill()
        proc.join()


def _compare_netlists(
    comparer: Any,
    layout_netlist: Any,
    reference_netlist: Any,
    *,
    timeout_s: float | None = None,
    context: Mapping[str, Any] | None = None,
) -> bool:
    """Run ``NetlistComparer.compare`` and turn an engine-internal failure
    into :class:`LvsError` (issue #4134).

    KLayout's comparer can trip an internal assertion (e.g. ``bt_count !=
    failed_match``) that surfaces as ``RuntimeError``. That is a tool failure,
    not a verdict, so it must not be reported as ``status: "mismatch"``; the
    CLI maps ``LvsError`` to the standard error envelope and exit code 1.

    Issue #4165: ``timeout_s`` (``options.compare_timeout_s``) first proves
    the compare terminates inside the budget in a killable child, raising
    :class:`~klayout_tools.lvs_timeout.CompareTimeout` otherwise; either way
    a stderr heartbeat reports progress (see ``lvs_timeout``).
    """
    try:
        if timeout_s is not None:
            run_with_deadline(
                lambda: comparer.compare(layout_netlist, reference_netlist),
                timeout_s,
                context or {},
            )
        with heartbeat(context or {}):
            return comparer.compare(layout_netlist, reference_netlist)
    except RuntimeError as exc:
        raise LvsError(
            "KLayout's netlist comparer failed internally and could not "
            f"reconcile the layout and reference netlists ({exc}); no LVS "
            "verdict was reached"
        ) from exc
