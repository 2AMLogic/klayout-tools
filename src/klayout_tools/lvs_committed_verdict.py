"""Echo a committed LVS report's own verdict beside ``--check``'s (issue #11112).

Under ``klt lvs --check``, the top-level ``status`` is the *check's* verdict:
``"match"`` means the committed report still holds, whatever that report
said. That reuses the token a fresh compare uses for its **LVS** verdict, so a
committed ``mismatch`` report that still reproduces printed ``status: match``
(exit 0) and, in text mode, never showed its own verdict -- a reader took a
verified mismatch for a verified clean compare. Committed mismatch reports are
normal: negative controls and diagnosis probes are recorded precisely so that
``--check`` can attest they still reproduce.

:func:`with_committed_verdict` is the additive fix: the committed report's own
``status``/``error_count`` are copied into the check result as
``report_status``/``report_error_count``. The check's ``status`` and the exit
code are unchanged; a gate on the LVS verdict itself reads ``report_status``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

#: Each ``(echo key, committed report field)`` pair.
_COMMITTED_VERDICT_ECHO: tuple[tuple[str, str], ...] = (
    ("report_status", "status"),
    ("report_error_count", "error_count"),
)


def with_committed_verdict(
    result: dict[str, Any], committed: Mapping[str, Any]
) -> dict[str, Any]:
    """``result`` with the committed report's own LVS verdict echoed beside
    the check's (issue #11112).

    The committed ``status`` and ``error_count`` are copied as
    ``report_status`` and ``report_error_count``, placed directly after the
    check's own ``status`` so the two verdicts read side by side in the JSON.
    Each key is omitted when the committed report lacks its field, so a
    report predating either still verifies as before. ``result`` is returned
    as is when there is nothing to echo.
    """
    echoed = {
        echo: committed[field]
        for echo, field in _COMMITTED_VERDICT_ECHO
        if field in committed
    }
    if not echoed:
        return result
    items = list(result.items())
    # ``index`` raises on a result with no ``status``: never drop the echo quietly.
    after_status = list(result).index("status") + 1
    return dict([*items[:after_status], *echoed.items(), *items[after_status:]])
