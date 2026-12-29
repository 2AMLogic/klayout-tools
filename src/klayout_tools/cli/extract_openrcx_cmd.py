"""``klt extract``'s CLI half for ``"engine": "openrcx"`` (issue #12076): the
hand-off from :func:`~klayout_tools.cli.extract_cmd.run`, the batch-backend and
``--check`` refusals and the ``--format text`` rendering. The engine itself is
:mod:`klayout_tools.extract_openrcx`.
"""

from __future__ import annotations

import argparse
from typing import Any

from .._report_verify import load_committed_report
from ..env_provenance import render_path_field
from ..extract_base import ExtractError
from ..extract_openrcx import OPENRCX_ENGINE, run_openrcx_extract
from ..output_lock import OutputLockError
from ._stdout_encoding import escaped
from .output import emit_error, emit_success


def run(args: argparse.Namespace) -> int:
    """Run the request ``_apply_request`` stored on ``args``. An
    :class:`ExtractError` propagates to ``extract_cmd.run``'s own handler."""
    request, base_dir = args.openrcx_request
    try:
        report = run_openrcx_extract(request, base_dir)
    except OutputLockError as exc:
        return emit_error("extract", str(exc), args.format, code=exc.code)
    emit_success(report, args.format, _print_text)
    return 0


def refuse_batch(request: dict[str, Any]) -> None:
    """The OpenRCX engine has no batch runner; say so rather than report its
    fields as unknown ``klt extract`` request fields."""
    if request.get("engine") == OPENRCX_ENGINE:
        raise ExtractError(
            f"engine '{OPENRCX_ENGINE}' cannot be used with --backend batch: "
            "it runs OpenROAD on this host (--backend local)"
        )


def refuse_check(report_path: str) -> None:
    """``--check`` re-hashes a deck and a netlist, which an OpenRCX report has
    neither of, so it would call an unchanged report drifted."""
    report = load_committed_report(report_path, ExtractError)
    if report.get("engine") == OPENRCX_ENGINE:
        raise ExtractError(
            f"--check does not support engine '{OPENRCX_ENGINE}' reports; re-run "
            "the request and compare the input digests"
        )


def _print_text(report: dict[str, Any]) -> None:
    print(f"engine: {report['engine']} {report['engine_version'] or ''}".rstrip())
    print(f"design: {escaped(report['design'])}")
    for corner, entry in report["corners"].items():
        spef = entry["spef"]
        path = spef.get("request_dir_path") or render_path_field(spef)
        print(
            f"{corner}: spef={escaped(path)} nets={entry['net_count']} {spef['sha256']}"
        )
    for warning in report["warnings"]:
        print(f"warning: {escaped(warning)}")
