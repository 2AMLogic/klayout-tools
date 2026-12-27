"""``klt rescale`` command: rewrite a GDSII/OASIS stream at a chosen, coarser
database unit, exactly, and serialise the report as text or JSON.

Output goes through the shared envelope helpers in :mod:`.output`, as with
every other ``klt`` subcommand -- see ``docs/json-contract.md``.

Exit codes (see ``docs/cli/rescale.md`` for the full table):
    0 - the rescaled stream was written
    1 - failed to run (bad file, a Magic input, a --dbu that is not a
        positive number or that the output format cannot carry, an --output
        whose name selects Magic output, a target unit the stream's own does
        not divide a whole number of times, a stored value the factor does
        not divide, a rescaled cell too wide for OASIS output, an --output
        that is the input, or an unwritable output path) -- returned by
        ``emit_error`` as ``output.ERROR_EXIT_CODE``
    (2 is reserved for argparse usage errors, as with every other ``klt``
    subcommand.)
"""

from __future__ import annotations

import argparse
import math

from ..rescale import RescaleError, run_rescale
from .output import emit_error, emit_success


def run(args: argparse.Namespace) -> int:
    try:
        report = run_rescale(args.file, args.output, target_dbu=_load_dbu(args.dbu))
    except RescaleError as exc:
        return emit_error("rescale", str(exc), args.format)

    emit_success(report, args.format, _print_text)
    return 0


def _load_dbu(value: str) -> float:
    """``--dbu`` as a finite positive number of micrometres.

    A value that is not one -- unparseable, zero or negative, NaN or
    infinite -- is refused here so it answers with the error envelope (exit
    ``1``) like every other bad value a verb's ``run()`` can see, rather than
    argparse's usage error.
    """
    try:
        dbu = float(value)
    except ValueError:
        dbu = math.nan
    if not math.isfinite(dbu) or dbu <= 0:
        raise RescaleError(
            "--dbu must be a positive number of micrometres, e.g. 0.001 "
            f"(got {value!r})"
        )
    return dbu


def _print_text(report: dict) -> None:
    print(f"file: {report['file']}")
    print(f"output: {report['output']}")
    print(f"source_dbu_um: {report['source_dbu_um']}")
    print(f"target_dbu_um: {report['target_dbu_um']}")
    print(f"factor: {report['factor']}")
    print(f"cell_count: {report['cell_count']}")
