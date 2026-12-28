"""The shared :class:`EquivError` of :mod:`klayout_tools.equiv`.

Defined here (not in ``equiv.py``) so the sibling modules ``equiv_replay`` and
``equiv_stage`` can raise it without importing ``equiv`` (#4032);
``klayout_tools.equiv.EquivError`` remains the public path.
"""

from __future__ import annotations

from typing import Any


class EquivError(Exception):
    """Raised when an equivalence check cannot even be attempted or
    completed to a verdict: a missing/malformed request, an unresolvable/
    unreadable RTL source, an unsupported engine, a design that contains
    sequential elements (out of this MVP's combinational-only scope), a
    Yosys elaboration/miter-construction error, or a missing ``yosys``
    binary.

    A run that *did* complete to a verdict -- ``"equivalent"``,
    ``"counterexample"``, or ``"inconclusive"`` (solver/process timeout) --
    is never an error; see :func:`run_equiv` and ``docs/cli/equiv.md``'s
    "Exit codes" section.

    ``code`` (issue #11349) is an optional stable machine-readable
    classification surfaced as ``error.code`` in the JSON error envelope
    (``docs/json-contract.md``), the same way ``DrcError``'s is: today only
    the output-directory ownership codes a refused run carries
    (``outdir_locked`` / ``outdir_lock_unavailable``); ``None`` otherwise.
    """

    def __init__(
        self,
        message: str = "",
        code: str | None = None,
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.details = details
