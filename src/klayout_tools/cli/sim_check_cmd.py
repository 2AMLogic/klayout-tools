"""``klt sim --check <report>`` dispatch (issue #5821).

Kept out of :mod:`klayout_tools.cli.sim_cmd` (at its size ceiling): the parser
points ``func`` here, which handles ``--check`` and defers everything else.
"""

from __future__ import annotations

import argparse
import re

from ..sim_errors import SimError
from ..sim_report_check import SimCheckUsageError, check_sim_report
from . import sim_cmd, sim_regrade_cmd
from .output import EXIT_USAGE_ERROR, emit_error, emit_success, render_check_text

EXIT_MATCH = 0
EXIT_DRIFTED = 3

_NETLIST_AT_ONLY_WITH_CHECK = "--netlist-at only applies with --check"
_INDEX = re.compile(r"[0-9]+")


def parse_netlist_at(raw: list[str] | None) -> dict[int, str] | None:
    """The repeatable ``--netlist-at`` flag (issue #8865) as ``{closure
    index: file}``, or ``None`` when it was not given.

    Each value is ``INDEX=PATH``: the zero-based ``environment.netlist_closure``
    index ``checks[].field`` prints, and the file to hash in that entry's
    place. A value that is not ``INDEX=PATH``, or that names one index twice,
    is a :class:`SimCheckUsageError` -- a likely typo, not a check outcome.
    The path is kept as given (relative anchors to the cwd); whether the
    report has that index is checked once the report is loaded."""
    if raw is None:
        return None
    mappings: dict[int, str] = {}
    for entry in raw:
        index_text, sep, path = entry.partition("=")
        index_text = index_text.strip()
        if not sep or not path.strip() or not _INDEX.fullmatch(index_text):
            raise SimCheckUsageError(
                f"--netlist-at entry {entry!r} is not INDEX=PATH -- e.g. "
                "--netlist-at 0=evidence/netlist.spice, where INDEX is the "
                "zero-based environment.netlist_closure index checks[].field prints"
            )
        try:
            index = int(index_text)
        except ValueError as exc:
            raise SimCheckUsageError("--netlist-at index has too many digits") from exc
        if index in mappings:
            raise SimCheckUsageError(
                f"--netlist-at names closure entry {index} twice "
                f"({mappings[index]!r} and {path!r}); name one file per entry"
            )
        mappings[index] = path
    return mappings


def _render(result: dict) -> None:
    render_check_text(result)
    for check in result["checks"]:
        if check.get("error"):
            print(f"      error: {check['error']}")
    print(f"diagnosis: {result['diagnosis']}")
    if result.get("note"):
        print(f"note: {result['note']}")


def run(args: argparse.Namespace) -> int:
    if (misuse := _mode_misuse(args)) is not None:
        return misuse
    if getattr(args, "regrade", None) is not None:
        return sim_regrade_cmd.run(args)
    if args.check is None:
        return sim_cmd.run(args)
    try:
        result = check_sim_report(
            args.check,
            root=args.root,
            netlist_at=parse_netlist_at(getattr(args, "netlist_at", None)),
        )
    except SimCheckUsageError as exc:
        return emit_error("sim", str(exc), args.format, exit_code=EXIT_USAGE_ERROR)
    except SimError as exc:
        return emit_error("sim", str(exc), args.format)
    emit_success(result, args.format, _render)
    return EXIT_MATCH if result["status"] == "match" else EXIT_DRIFTED


def _mode_misuse(args: argparse.Namespace) -> int | None:
    """The usage error of a flag that does not belong to the selected mode
    (``None`` = the arguments are fine), in the order ``run`` reaches them."""
    if getattr(args, "regrade", None) is not None:
        return _regrade_misuse(args, args.check, getattr(args, "check_models", None))
    if args.check is None:
        return _no_check_misuse(args)
    return _check_misuse(args, getattr(args, "check_models", None))


def _emit_usage(message: str, args: argparse.Namespace) -> int:
    return emit_error("sim", message, args.format, exit_code=EXIT_USAGE_ERROR)


def _regrade_misuse(
    args: argparse.Namespace, check: str | None, check_models: str | None
) -> int | None:
    if check_models is not None:
        return _emit_usage("--check-models cannot be combined with --regrade", args)
    if check is not None:
        return _emit_usage("--check cannot be combined with --regrade", args)
    if getattr(args, "netlist_at", None) is not None:
        return _emit_usage(_NETLIST_AT_ONLY_WITH_CHECK, args)
    return None


def _no_check_misuse(args: argparse.Namespace) -> int | None:
    if args.root is not None:
        return _emit_usage("--root only applies with --check", args)
    if getattr(args, "netlist_at", None) is not None:
        return _emit_usage(_NETLIST_AT_ONLY_WITH_CHECK, args)
    return None


def _check_misuse(args: argparse.Namespace, check_models: str | None) -> int | None:
    if args.request is not None or getattr(args, "batch_set", None) is not None:
        return _emit_usage(
            "--check takes its report as its own argument and "
            "cannot be combined with a request or --batch-set",
            args,
        )
    if check_models is not None:
        return _emit_usage("--check-models cannot be combined with --check", args)
    return None
