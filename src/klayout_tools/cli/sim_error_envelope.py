"""The ``SimError`` to error-envelope mapping every ``klt sim`` adapter shares.

``SimError`` carries two optional classifications -- ``code`` (issue #2721)
and, since issue #10314, ``details`` (the structured evidence a pre-flight
refusal emits, e.g. the ``diagnostics`` a selected ``fail_on_diagnostic``
code produced). One helper emits both, so no adapter forgets the newer one.
"""

from __future__ import annotations

import argparse

from .output import ERROR_EXIT_CODE, emit_error


def emit_sim_error(
    args: argparse.Namespace, exc: Exception, *, exit_code: int = ERROR_EXIT_CODE
) -> int:
    """``emit_error("sim", ...)`` for ``exc``, with its ``code`` and
    ``details`` (each omitted when the error carries none -- a
    ``PdkNotFoundError`` or ``OutputLockError`` reaches this like a
    :class:`SimError`, by the adapters' shared ``except`` clauses)."""
    return emit_error(
        "sim",
        str(exc),
        args.format,
        exit_code=exit_code,
        code=getattr(exc, "code", None),
        details=getattr(exc, "details", None),
    )
