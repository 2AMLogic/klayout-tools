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
"""

from __future__ import annotations

from typing import Any

from ..output_lock import OutputLockError
from ..sim_errors import SimError
from .output import emit_error


def emit_sim_error(
    exc: SimError | OutputLockError,
    format: str,
    *,
    message: str | None = None,
    details: dict[str, Any] | None = None,
) -> int:
    """Emit ``exc`` as ``klt sim``'s error envelope and return the exit code.

    ``details`` are the further ``error`` fields of the JSON envelope, as
    :func:`~klayout_tools.cli.output.emit_error` takes them. ``message`` is
    ``str(exc)`` with recovery commands appended (issue #10665); they quote the
    caller's paths, so the text line escapes the appended part too."""
    carried = getattr(exc, "carried", ())
    if message is None:
        message = str(exc)
    else:
        carried = (*carried, message.removeprefix(str(exc)))
    return emit_error(
        "sim",
        message,
        format,
        code=exc.code,
        details=details,
        carried=carried,
    )
