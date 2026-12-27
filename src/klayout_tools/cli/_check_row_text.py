"""Text pieces of a ``--check`` render under ``--format text``: the heading
of one cheap-mode row, and the committed report's own verdict lines.

Used by :func:`klayout_tools.cli.output.render_check_text` and
:func:`klayout_tools.cli.output.render_rerun_drift`.
"""

from __future__ import annotations

from ._stdout_encoding import encodable_on_stdout, escaped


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


def print_report_verdict(result: dict) -> None:
    """Print the ``report_status:``/``report_error_count:`` lines of a
    ``--check`` text render: the committed report's *own* verdict, which only
    ``klt lvs --check`` carries beside the check's ``status`` (issue #11112),
    so a reproducing ``mismatch`` report no longer reads as a clean compare.

    Each line prints only when its key is present, so every other verb's
    output is byte-identical. Both values come from a committed file, so
    each is escaped like every other report-derived string, and fitted to
    what stdout can encode: a value must not turn the check's exit code into
    a ``UnicodeEncodeError``.

    An unpaired surrogate, which a JSON string can hold, is always shown as
    its ``\\udcff`` escape: a ``surrogateescape`` stdout would otherwise write
    it as a raw byte that no UTF-8 reader can decode.
    """
    for key in ("report_status", "report_error_count"):
        if key in result:
            value = escaped(result[key]).encode("utf-8", "backslashreplace")
            print(f"{key}: {encodable_on_stdout(value.decode('utf-8'))}")
