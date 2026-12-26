"""``klt sim``'s error for a request that could not be run (issue #10741).

A :class:`~klayout_tools.sim_errors.SimError` names the caller's strings its
message interpolates verbatim -- a ``--batch-set`` member's file name, a
request's ``netlist`` or ``engine`` -- in ``carried``. Those strings come
from request files ``klt`` does not control, and printed raw on the
``--format text`` line an ESC in one drove the terminal and a line break in
one added a line a reader takes for ``klt``'s own. This hands them to
:func:`~klayout_tools.cli.output.emit_error`, which shows each of their
control characters as an escape on the text line and leaves the rest of the
message -- a line break ``klt`` wrote included -- and the JSON envelope as
composed.

The envelope is also a run's report when the run ends in it (issue #11288):
:func:`sim_error_envelope` is the document :func:`emit_sim_error` writes to
stderr under ``--format json``, for ``klt sim`` to save to ``--report-out``
and ``<outdir>/report.json`` as it saves a completed run's report.
"""

from __future__ import annotations

from typing import Any

from ..output_lock import OutputLockError
from ..sim_errors import SimError
from ._error_envelope import error_envelope
from .output import emit_error


def sim_error_envelope(
    exc: SimError | OutputLockError,
    *,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The error envelope ``klt sim`` emits for ``exc`` (issue #11288).

    ``details`` are as :func:`emit_sim_error` takes them. The dict is what
    that function renders to stderr under ``--format json``, so a file
    written from it is byte-identical to the emitted document."""
    return error_envelope("sim", str(exc), exc.code, details)


def emit_sim_error(
    exc: SimError | OutputLockError,
    format: str,
    *,
    details: dict[str, Any] | None = None,
) -> int:
    """Emit ``exc`` as ``klt sim``'s error envelope and return the exit code.

    ``details`` are the further ``error`` fields of the JSON envelope, as
    :func:`~klayout_tools.cli.output.emit_error` takes them."""
    return emit_error(
        "sim",
        str(exc),
        format,
        code=exc.code,
        details=details,
        carried=getattr(exc, "carried", ()),
    )
