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
teach every one, the text line is also given every string of the request
files the invocation names -- read back from disk here, since the CLI never
holds the document -- and a value the invocation passes itself, the
request's own path. A string is only ever rewritten where the message holds
it: one the message does not name changes nothing, and one with no control
character replaces itself. What this cannot cover is a value the message
names in a form the request does not spell it, a path with ``$VAR``
expanded; an error naming such a value carries it itself.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from typing import Any

from ..output_lock import OutputLockError
from ..sim_errors import SimError
from ._stdout_encoding import escaped
from .output import emit_error


def emit_sim_error(
    exc: SimError | OutputLockError,
    format: str,
    *,
    details: dict[str, Any] | None = None,
    requests: Sequence[str] = (),
) -> int:
    """Emit ``exc`` as ``klt sim``'s error envelope and return the exit code.

    ``details`` are the further ``error`` fields of the JSON envelope, as
    :func:`~klayout_tools.cli.output.emit_error` takes them. ``requests`` are
    the request files the invocation names: under ``--format text`` each
    string of theirs the message holds is shown with its control characters
    as escapes, as the strings in ``exc.carried`` are."""
    return emit_error(
        "sim",
        str(exc),
        format,
        code=exc.code,
        details=details,
        carried=_carried(exc, format, requests),
    )


def _carried(
    exc: SimError | OutputLockError, format: str, requests: Sequence[str]
) -> tuple[str, ...]:
    """What ``exc`` carries, and under text every string of ``requests`` the
    text line may have to fit."""
    carried = tuple(getattr(exc, "carried", ()))
    if format == "json":
        return carried
    fitted = (
        value
        for path in requests
        for value in _request_strings(path)
        if _needs_fitting(value)
    )
    return (*carried, *fitted)


def _request_strings(path: str) -> Iterator[str]:
    """``path``, and every string in the request file it names."""
    yield path
    try:
        with open(path, encoding="utf-8") as handle:
            document = json.load(handle)
    except (OSError, UnicodeDecodeError, ValueError, RecursionError):
        return  # missing, unreadable or not JSON: the error itself says so
    yield from _strings_in(document)


def _strings_in(node: object) -> Iterator[str]:
    """Every key and every string value in ``node``, at every depth."""
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for key, value in node.items():
            yield key
            yield from _strings_in(value)
    elif isinstance(node, list):
        for item in node:
            yield from _strings_in(item)


def _needs_fitting(value: str) -> bool:
    """Whether the text line changes ``value``.

    A string with no control character is left out: fitted, it would only
    replace itself. One made of whitespace alone is left out too: it cannot
    spell a forged row, and it is also what the ``--batch-set`` refusal
    holds between its rows, which must stay the line breaks ``klt`` wrote."""
    return bool(value.strip()) and escaped(value) != value
