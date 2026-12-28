"""``klt sim``'s error for a request that could not be run (issues #10741, #10770).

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

An error raised deep in a request's validation names the request's values
without carrying them, and there are hundreds of such raise sites: each
names a measurement's name, an option's key, a library path. Rather than
teach every one, the text line is also given every string of the requests
the invocation reads -- kept by the loader as it reads each one
(:func:`~klayout_tools.sim_errors.note_request`), never by opening the file
again -- and a value the invocation passes itself, the request's own path. A
string is only ever rewritten where the message holds it: one the message
does not name changes nothing, and one with no control character replaces
itself. What this cannot cover is a value the message names in a form the
request does not spell it, a path with ``$VAR`` expanded; an error naming
such a value carries it itself.

The envelope is also a run's report when the run ends in it (issue #11288):
:func:`sim_error_envelope` is the document :func:`emit_sim_error` writes to
stderr under ``--format json``, for ``klt sim`` to save to ``--report-out``
and ``<outdir>/report.json`` as it saves a completed run's report. A save
that fails is named in the emitted message, which no file then holds.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ..output_lock import OutputLockError
from ..pdk import PdkNotFoundError
from ..sim_errors import SimError, kept_request_strings
from ._error_envelope import error_envelope
from ._stdout_encoding import escaped
from .output import emit_error


def sim_error_envelope(
    exc: SimError | OutputLockError,
    *,
    details: dict[str, Any] | None = None,
    recovery: str = "",
) -> dict[str, Any]:
    """The error envelope ``klt sim`` emits for ``exc`` (issue #11288).

    ``details`` and ``recovery`` are as :func:`emit_sim_error` takes them.
    The dict is what that function renders to stderr under ``--format json``,
    so a file written from it is byte-identical to the emitted document."""
    return error_envelope(
        "sim", f"{exc}{recovery}", exc.code, _merged_details(exc, details)
    )


def _merged_details(
    exc: SimError | OutputLockError | PdkNotFoundError,
    details: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """``details`` over the error's own (issue #10314: the ``diagnostics`` a
    selected pre-flight code emitted); an explicit key wins."""
    own = getattr(exc, "details", None)
    return {**own, **(details or {})} if own else details


def emit_sim_error(
    exc: SimError | OutputLockError | PdkNotFoundError,
    format: str,
    *,
    details: dict[str, Any] | None = None,
    requests: Sequence[str] = (),
    unsaved: tuple[str, str] | None = None,
    recovery: str = "",
    command: str = "sim",
) -> int:
    """Emit ``exc`` under the invoking ``command`` and return the exit code.

    ``details`` are the further ``error`` fields of the JSON envelope, as
    :func:`~klayout_tools.cli.output.emit_error` takes them. An error's own
    ``details`` (issue #10314: the ``diagnostics`` a selected pre-flight code
    emitted) are merged with them; an explicit key wins. ``requests`` are
    the request files the invocation names: under ``--format text`` each such
    path, and each string read from a request, that the message holds is
    shown with its control characters as escapes, as the strings in
    ``exc.carried`` are. The ``recovery`` suffix can quote other paths
    supplied by the caller, so it is also escaped in text.

    ``unsaved`` is ``(path, reason)`` when the report destination could not
    be written (issue #11288); the message then names both after the rest,
    so a caller does not read what is still at ``path`` as this run's."""
    message = f"{exc}{recovery}"
    details = _merged_details(exc, details)
    carried = _carried(exc, format, requests)
    if recovery:
        carried = (*carried, recovery)
    if unsaved is not None:
        path, reason = unsaved
        message += f"; could not write report to '{path}': {reason}"
        carried = (*carried, *unsaved)
    return emit_error(
        command,
        message,
        format,
        code=getattr(exc, "code", None),
        details=details,
        carried=carried,
    )


def _carried(
    exc: SimError | OutputLockError | PdkNotFoundError,
    format: str,
    requests: Sequence[str],
) -> tuple[str, ...]:
    """What ``exc`` carries, and under text the paths in ``requests`` and the
    strings read from a request that the text line may have to fit."""
    carried = tuple(getattr(exc, "carried", ()))
    if format == "json":
        return carried
    named = (*requests, *kept_request_strings())
    return (*carried, *filter(_needs_fitting, named))


def _needs_fitting(value: str) -> bool:
    """Whether the text line changes ``value``.

    A string with no control character is left out: fitted, it would only
    replace itself. One made of whitespace alone is left out too: it cannot
    spell a forged row, and it is also what the ``--batch-set`` refusal
    holds between its rows, which must stay the line breaks ``klt`` wrote."""
    return bool(value.strip()) and escaped(value) != value
