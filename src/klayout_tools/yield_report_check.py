"""Re-check a finished ``klt yield`` report's input digests (issue #10807).

``klt yield`` records a ``sha256:`` digest of the exact bytes of each input
it parsed -- ``samples_sha256`` always, ``limits_sha256`` with ``--limits``.
:func:`check_yield_report` is the reader half behind ``klt yield --check``:
no statistics run, so no ``klt_yield_native`` extension, PDK or network --
only hashing over the files the report already names, built on the shared
``--check`` core in :mod:`klayout_tools._report_verify` (as ``klt drc
--check`` is). It is the freshness command an item-8 ``envelope_checks``
entry runs over a cited yield report (``docs/cli/signoff.md``).

Each recorded input is located as ``klt drc --check`` locates its own: a
relative path anchors to the current working directory
(:func:`~klayout_tools._report_verify.resolve_committed_path`). A report
written before the digests existed records none, which is a non-match that
says so (``status: "not_recorded"``) -- never an assumed ``match``.

Not re-hashed, by design: the netlist behind a sim-report input (``klt sim
--check`` re-hashes its closure), and the campaigns a derived sample set's
``derivation`` block names (``klt yield-samples``).
"""

from __future__ import annotations

from typing import Any

from ._digest import content_hash
from ._report_verify import build_check_result, hash_check, load_committed_report
from ._report_verify_hints import input_hash_check
from .yield_base import YieldError

#: ``checks[]`` ``status`` of an input the report names but recorded no
#: digest for -- every report written before #10807. Still a non-match: a
#: disclosed gap rather than a drift row.
NOT_RECORDED = "not_recorded"

_NOT_RECORDED_NOTE = (
    "the report records no input digest: it was written before `klt yield` "
    "recorded them, so nothing was compared -- re-run `klt yield` on the same "
    "inputs and --check the new report"
)


def _input_check(what: str, path: Any, digest: Any, report_path: str) -> dict[str, Any]:
    """One ``checks[]`` row: the ``<what>_sha256`` the report recorded against
    the file it names, re-hashed now."""
    field = f"{what}_sha256"
    try:
        check = input_hash_check(
            field, digest, path, report_path, hasher=content_hash, override_hint=None
        )
    except OSError as exc:
        check = hash_check(field, digest, None)
        check["error"] = f"could not read {what} file '{path}': {exc}"
    if isinstance(path, str):
        check = {"field": field, "file": path, **check}
    if path is None:
        check["error"] = f"report records no {what} path to re-hash"
    elif digest is None:
        check["status"] = NOT_RECORDED
        check["error"] = (
            f"report records no {field} -- written before `klt yield` recorded "
            "its inputs' digests; re-run `klt yield` to record one"
        )
    elif check["actual"] is None and not (
        check.get("error") or check.get("input_not_found")
    ):
        check["error"] = (
            f"report names a {what} path that resolves to no file here: {path!r}"
        )
    return check


def check_yield_report(report_path: str) -> dict[str, Any]:
    """``klt yield --check``: re-hash the inputs a committed report names and
    compare each with the digest it recorded. ``status`` is ``"match"`` only
    when every recorded input re-hashes to its digest. Raises
    :class:`YieldError` for a missing or unparseable report."""
    report = load_committed_report(report_path, YieldError)
    checks = [
        _input_check(
            "samples", report.get("samples"), report.get("samples_sha256"), report_path
        )
    ]
    limits, limits_digest = report.get("limits"), report.get("limits_sha256")
    if limits is not None or limits_digest is not None:
        checks.append(_input_check("limits", limits, limits_digest, report_path))
    result = build_check_result(report_path=report_path, checks=checks)
    if any(check.get("status") == NOT_RECORDED for check in checks):
        result["note"] = _NOT_RECORDED_NOTE
    return result
