"""Report a ``klt lvs`` run that a signal ended (issue #12536).

A run stopped by its caller's ``timeout`` used to leave nothing: no line on
stderr, and at ``-o PATH`` either no file or the report of an earlier run. The
run now writes the error envelope first (``error.code`` ``"interrupted"``),
naming the stage that was open, how long it had been, and the last object
counts the extraction reported, and the same envelope replaces whatever
``-o PATH`` held. It has no ``status`` and no ``mismatches``, so nothing reads
it as a verdict. The signal then takes its effect: the process ends by it, as
it always did.
"""

from __future__ import annotations

import argparse

from ..lvs_interrupt import Interrupted, pass_on
from ._error_envelope import error_envelope
from .output import emit_error, write_json_file

#: ``error.code`` of a run ended by ``SIGTERM`` or ``SIGINT``.
CODE = "interrupted"


def emit_interrupted(exc: Interrupted, args: argparse.Namespace) -> int:
    """Write the interrupted run's envelope to stderr and to ``-o PATH``,
    then pass the signal on. Returns the exit code for a caller whose own
    handler survives the signal; the ``klt`` process ends by it instead."""
    state = exc.details
    stage = state["stage"]
    where = (
        f" during {stage} ({state['stage_seconds']:.1f}s in that stage)"
        if stage is not None
        else ""
    )
    message = (
        f"interrupted by {state['signal']}{where} after "
        f"{state['elapsed_seconds']:.1f}s; no LVS verdict was reached"
    )
    details = {"interrupted": state}
    if args.output:
        envelope = error_envelope("lvs", message, CODE, details)
        try:
            write_json_file(envelope, args.output)
        except OSError as failure:
            message += (
                f"; the partial report could not be written to "
                f"'{args.output}': {failure}"
            )
    code = emit_error("lvs", message, args.format, code=CODE, details=details)
    pass_on(exc.signum)
    return code
