"""Report and row headings for ``--check --format text``.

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


def print_report_heading(result: dict) -> None:
    """Print the report path, check status and any committed LVS verdict fields.

    Only LVS carries ``report_status`` and ``report_error_count`` (#11112).
    Both values come from a committed file, so
    each is escaped like every other report-derived string, and fitted to
    what stdout can encode: a value must not turn the check's exit code into
    a ``UnicodeEncodeError``.

    An unpaired surrogate, which a JSON string can hold, is always shown as
    its ``\\udcff`` escape: a ``surrogateescape`` stdout would otherwise write
    it as a raw byte that no UTF-8 reader can decode.
    """
    print(f"report: {escaped(result['report'])}")
    print(f"status: {escaped(result['status'])}")
    for key in ("report_status", "report_error_count"):
        if key in result:
            value = escaped(result[key]).encode("utf-8", "backslashreplace")
            print(f"{key}: {encodable_on_stdout(value.decode('utf-8'))}")
