"""Keep the KLayout engine and the native objects used by its report in a worker."""

from __future__ import annotations

import faulthandler
import multiprocessing
import os
import signal
import threading
import traceback
from collections.abc import Callable
from functools import partial
from multiprocessing.connection import Connection
from typing import Any, NamedTuple

from . import _warn, lvs_interrupt
from ._deck_refusal import RegistryRefusal
from .lvs_base import LvsError
from .lvs_crash_diagnostics import INPUT_PREPARATION, report_stages
from .lvs_timeout import CompareProcessExited

_Report = tuple[dict[str, Any], list[str]]


class _WorkerError(NamedTuple):
    message: str
    traceback: str


def _worker_report(
    request: dict[str, Any],
    request_dir: str,
    progress: bool | str,
    omit_mismatches: bool,
    omit_net_correspondence: bool,
    stages: Connection,
    defer_warnings: bool,
) -> _Report:
    from .lvs import _run_loaded_lvs

    warnings = _warn.arm() if defer_warnings else []
    send = partial(lvs_interrupt.publish, stages)
    with report_stages(send), lvs_interrupt.forwarding(send):
        report = _run_loaded_lvs(
            request,
            request_dir,
            progress=progress,
            omit_mismatches=omit_mismatches,
            omit_net_correspondence=omit_net_correspondence,
            on_stage=send,
        )
    return report, warnings


def _send_report(compute: Callable[[], _Report], channel: Connection) -> None:
    try:
        result = compute()
    except CompareProcessExited:
        return  # EOF uses the last stage sent before the preflight died.
    except BaseException as exc:
        # Pickle drops exception causes. Preserve the worker traceback (including
        # chained KLayout errors), as the CLI's previous executor did, and the
        # registry refusal an LvsError's cause chain holds (issue #10875).
        lvs_interrupt.publish(
            channel,
            _WorkerError(f"{type(exc).__name__}: {exc}", traceback.format_exc()),
        )
        _carry_refusal(exc)
        try:
            channel.send(exc)
        except Exception:
            # The diagnostic above also covers exceptions that cannot be pickled.
            return
    else:
        lvs_interrupt.publish(channel, result)


def _carry_refusal(exc: BaseException) -> None:
    """Keep the registry refusal ``exc``'s cause chain holds on ``exc`` itself.

    The pickle that sends ``exc`` to the CLI process drops the chain, and the
    ``klt lvs`` ``--format text`` line reads the refusal the inline
    extraction's deck lookup raised -- a rejected deck option, an unknown
    label-layer role (issues #10859, #10875) -- off ``LvsError.refusal`` to
    escape the caller's fields in it.
    """
    if not isinstance(exc, LvsError):
        return
    refusal = exc.__cause__
    while refusal is not None and not isinstance(refusal, RegistryRefusal):
        refusal = refusal.__cause__
    exc.refusal = refusal


def _kill_on_disconnect(channel: Connection) -> None:
    # Only the caller owns the other end and it never writes to us. EOF
    # therefore covers signals to the CLI PID, including uncatchable SIGKILL.
    channel.poll(None)
    os.killpg(0, signal.SIGKILL)


def _supervise_worker(
    compute: Callable[[], _Report], channel: Connection, caller: Connection
) -> None:
    # Keep native tracebacks off the CLI's JSON diagnostic stream.
    faulthandler.disable()
    caller.close()  # Drop the fork's copy before creating any descendants.
    if os.name != "posix":
        _send_report(compute, channel)
        return

    # A separate process can observe the caller even while the native worker
    # holds its GIL. Its private group also owns the optional deadline child.
    os.setsid()
    worker = multiprocessing.Process(target=_send_report, args=(compute, channel))
    worker.start()
    threading.Thread(target=_kill_on_disconnect, args=(channel,), daemon=True).start()
    worker.join()
    if worker.exitcode:
        # A worker that died in the middle of preflight cannot reap its child.
        os.killpg(0, signal.SIGKILL)


def _receive_report(channel: Connection) -> _Report | BaseException:
    stage = INPUT_PREPARATION
    try:
        while True:
            message = lvs_interrupt.receive(channel)
            if isinstance(message, str):
                stage = message
            elif isinstance(message, _WorkerError):
                break
            elif not lvs_interrupt.record(message):
                return message
    except (EOFError, OSError):
        raise LvsError(
            f"KLayout exited without a result during {stage}; "
            "no LVS verdict was reached"
        ) from None

    try:
        error = channel.recv()
    except Exception:
        # Some exceptions need constructor arguments missing from their .args.
        error = LvsError(message.message)
    error.__cause__ = RuntimeError(message.traceback)
    return error


def supervised_report(
    request: dict[str, Any],
    request_dir: str,
    progress: bool | str,
    omit_mismatches: bool,
    omit_net_correspondence: bool = False,
) -> dict[str, Any]:
    """Receive a single worker's report or diagnose the last stage it entered."""
    ctx = (
        multiprocessing.get_context("fork")
        if "fork" in multiprocessing.get_all_start_methods()
        else multiprocessing.get_context("spawn")
    )
    caller, child = ctx.Pipe()
    with caller, child:
        compute = partial(
            _worker_report,
            request,
            request_dir,
            progress,
            omit_mismatches,
            omit_net_correspondence,
            child,
            _warn.is_armed(),
        )
        process = ctx.Process(target=_supervise_worker, args=(compute, child, caller))
        process.start()
        child.close()
        try:
            with lvs_interrupt.signals():
                result = _receive_report(caller)
            process.join()  # Let the worker finish flushing its output.
        finally:
            # Also how a signal ends the worker (issue #12536): its supervisor
            # sees this end close and kills its own process group.
            caller.close()
            if os.name != "posix" and process.is_alive():
                process.kill()
            process.join()
            process.close()
    if isinstance(result, BaseException):
        raise result
    report, warnings = result
    for warning in warnings:
        _warn.warn(warning)
    return report
