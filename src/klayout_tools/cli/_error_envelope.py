"""Deliver the error envelope to stderr for ``cli.output.emit_error``.

``output`` owns the envelope's shape and the exit code; this module owns the
write, including its failure. Whatever reads stderr may have closed its end
of the pipe ahead of the error (``klt pex ... 2>&1 | head -1``, a supervisor
that stopped reading). The envelope is then undeliverable, and that is all it
is: the stream is pointed at the null device and the caller's exit code
stands. Left alone, the write raises ``BrokenPipeError`` out of the command
and the interpreter's shutdown flush of stderr fails in its turn, which
CPython reports as exit ``120`` -- an unknown status in place of the
documented one (issue #10317).
"""

from __future__ import annotations

import json
import sys
from collections.abc import Sequence
from typing import Any

from .. import _warn
from .._broken_pipe import ignore_closed_stderr
from ._stdout_encoding import escaped_within


def write_error(
    command: str,
    message: str,
    format: str,
    code: str | None,
    details: dict[str, Any] | None,
    carried: Sequence[str] = (),
) -> None:
    """Write ``klt <command>: <message>`` to stderr: the documented envelope
    under ``json``, the plain line under ``text``. This is the write of
    :func:`~klayout_tools.cli.output.emit_error`, whose arguments these are.

    ``code`` is an optional machine-readable classification (issue #2721),
    emitted as ``error.code`` **only when set** -- the envelope of every
    error without one is byte-for-byte unchanged. It does not appear in the
    ``--format text`` line, which stays the plain message.

    ``details`` is an optional mapping of extra structured fields merged into
    ``error`` (after the standard keys, which it cannot override); like
    ``code`` it appears only in the JSON envelope and only when set.

    ``carried`` names the caller-supplied strings ``message`` interpolates
    verbatim, such as a path a failed write names (issue #10481). Under
    ``--format text`` each of their control characters is shown as an escape
    -- the line stays one line -- and the rest of the message, its own line
    breaks included, is untouched; the JSON envelope is handed ``message`` as
    composed. Empty by default, so every other error renders as before.

    A stderr whose reader has gone (:data:`errno.EPIPE`) makes the envelope
    undeliverable, nothing more: the write is silenced rather than raised
    from, and the caller's exit code stands (issue #10317)."""
    with ignore_closed_stderr():
        if format == "json":
            # Issue #6935: stderr belongs to this one document -- warnings
            # deferred for the invocation are dropped, never prefixed to it.
            _warn.discard()
            error: dict[str, Any] = {"command": command, "message": message}
            if code is not None:
                error["code"] = code
            for key, value in (details or {}).items():
                error.setdefault(key, value)
            error_payload = {"schema_version": 1, "error": error}
            json.dump(error_payload, sys.stderr, indent=2)
            print(file=sys.stderr)
        else:
            # Text is not the contract, but the advisory stays visible ahead of
            # the plain-text error line (issue #6935).
            _warn.flush()
            shown = escaped_within(message, carried)
            print(f"klt {command}: {shown}", file=sys.stderr)
        # The line-buffered stderr of a CLI run has written every newline
        # already; a block-buffered stream leaves its reader's absence to here.
        sys.stderr.flush()
