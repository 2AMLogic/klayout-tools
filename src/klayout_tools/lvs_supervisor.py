"""Keep the KLayout engine and the native objects used by its report in a worker."""

from __future__ import annotations

import faulthandler
import multiprocessing
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from multiprocessing.connection import Connection
from typing import Any

from . import _warn
from .lvs_base import LvsError
from .lvs_timeout import CompareProcessExited


def _worker_report(
    request: dict[str, Any],
    request_dir: str,
    progress: bool | str,
    omit_mismatches: bool,
    stages: Connection,
    defer_warnings: bool,
) -> tuple[dict[str, Any], list[str]]:
    from .lvs import _run_loaded_lvs

    warnings = _warn.arm() if defer_warnings else []
    report = _run_loaded_lvs(
        request, request_dir, progress, omit_mismatches, stages.send
    )
    return report, warnings


def supervised_report(
    request: dict[str, Any],
    request_dir: str,
    progress: bool | str,
    omit_mismatches: bool,
) -> dict[str, Any]:
    """Receive the worker's report or diagnose the last stage it entered."""
    # Keep the request's execution context on POSIX, as the timeout preflight
    # does. Only ordinary request data crosses the boundary, so spawn works too.
    ctx = (
        multiprocessing.get_context("fork")
        if "fork" in multiprocessing.get_all_start_methods()
        else multiprocessing.get_context("spawn")
    )
    reader, writer = ctx.Pipe(duplex=False)
    # A fatal-signal Python traceback on inherited stderr would corrupt the
    # CLI's JSON error envelope. Disable it only in the worker.
    with (
        reader,
        writer,
        ProcessPoolExecutor(
            max_workers=1, mp_context=ctx, initializer=faulthandler.disable
        ) as pool,
    ):
        try:
            report, warnings = pool.submit(
                _worker_report,
                request,
                request_dir,
                progress,
                omit_mismatches,
                writer,
                _warn.is_armed(),
            ).result()
        except (BrokenProcessPool, CompareProcessExited):
            # The worker synchronously sends at most two short stage names.
            # Keep our writer open while draining so poll() cannot report EOF.
            stage = "LVS input preparation"
            while reader.poll():
                stage = reader.recv()
            raise LvsError(
                f"KLayout exited without a result during {stage}; "
                "no LVS verdict was reached"
            ) from None
    for warning in warnings:
        _warn.warn(warning)
    return report
