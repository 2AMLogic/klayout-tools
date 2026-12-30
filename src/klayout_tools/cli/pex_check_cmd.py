"""``klt pex --check <report>`` dispatch (issue #10806).

Kept out of :mod:`klayout_tools.cli.pex_cmd` (at its size ceiling), the way
``klt sim`` keeps ``--check`` in :mod:`klayout_tools.cli.sim_check_cmd`: the
parser points ``func`` here, which handles ``--check`` and defers everything
else to the run path unchanged.

``--check`` reads what a finished report already recorded, so it refuses by
name every argument that would run, collect or write one: the positionals,
the files a run writes, and the async and validation modes. It writes
nothing itself -- the report goes to stdout, and ``--envelope-out`` is
refused rather than silently left unwritten.
"""

from __future__ import annotations

import argparse

from ..pex_errors import PexError
from ..pex_report_check import check_pex_report
from . import pex_cmd
from ._stdout_encoding import escaped
from .output import (
    EXIT_USAGE_ERROR,
    emit_error,
    emit_success,
    render_check_text,
)

EXIT_MATCH = 0
EXIT_DRIFTED = 3

#: ``(label, dest)`` of the arguments ``--check`` cannot be combined with,
#: in the order they are refused.
_NOT_WITH_CHECK = (
    ("<layout>", "layout"),
    ("<testbench>", "testbenches"),
    ("-o/--output", "output"),
    ("--envelope-out", "envelope_out"),
    ("--attach", "attach_manifest"),
    ("--submit-only", "submit_only"),
    ("--resume", "resume"),
    ("--dry-run", "dry_run"),
    ("--unmapped-net-resistance", "unmapped_net_resistance"),
)


def _misuse(args: argparse.Namespace) -> tuple[str, list[str]] | None:
    """The usage error for the first argument a ``--check`` invocation
    cannot honour, with the caller's strings it quotes, or ``None`` when
    there is none."""
    for label, dest in _NOT_WITH_CHECK:
        value = getattr(args, dest, None)
        if not value:
            continue
        given = [] if value is True else value
        given = given if isinstance(given, list) else [str(given)]
        named = f" ({', '.join(given)})" if given else ""
        return (
            "--check takes its report as its own argument and cannot be "
            f"combined with {label}{named}: it reads what a finished report "
            "already recorded"
        ), given
    return None


def _render(result: dict) -> None:
    render_check_text(result)
    for check in result["checks"]:
        if check.get("error"):
            print(f"      error: {check['field']}: {escaped(check['error'])}")
    for code in result.get("not_checked", ()):
        print(f"  not checked: {escaped(code)}")


def run(args: argparse.Namespace) -> int:
    report = getattr(args, "check", None)
    if report is None:
        return pex_cmd.run(args)
    if (misuse := _misuse(args)) is not None:
        message, given = misuse
        return emit_error(
            "pex", message, args.format, exit_code=EXIT_USAGE_ERROR, carried=given
        )
    try:
        result = check_pex_report(report)
    except PexError as exc:
        return emit_error("pex", str(exc), args.format, carried=[report])
    emit_success(result, args.format, _render)
    return EXIT_MATCH if result["status"] == "match" else EXIT_DRIFTED
