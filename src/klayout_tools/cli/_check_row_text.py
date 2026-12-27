"""The heading of one cheap-mode ``--check`` row under ``--format text``.

Used by :func:`klayout_tools.cli.output.render_check_text`.
"""

from __future__ import annotations

from ._stdout_encoding import escaped


def _hash_check_label(check: dict) -> str:
    if check.get("status") in ("unverifiable", "not_recorded", "not_checked"):
        return check["status"].replace("_", " ").upper()
    return "OK" if check["match"] else "DRIFTED"


def print_check_heading(check: dict) -> None:
    """Print a row's ``[MARK] field`` line, then its ``reason`` if due.

    A ``not_checked`` row always carries one. An ``unverifiable`` row's prints
    when it has one (issue #10946).
    """
    print(f"  [{_hash_check_label(check)}] {escaped(check['field'])}")
    status = check.get("status")
    if status == "not_checked" or (status == "unverifiable" and check.get("reason")):
        print(f"      reason:   {escaped(check['reason'])}")
