"""Dispatch ``klt sim --check`` and ``--compare-decks`` (issues #5821, #12435).

Kept out of :mod:`klayout_tools.cli.sim_cmd` (at its size ceiling): the parser
points ``func`` here to handle offline comparisons before dispatching a run.

It also owns ``--closure-ignored-paths`` (issue #10246), the writer-side
opt-in ``--check`` reads back: the flag is bound around the run it defers
to (:func:`klayout_tools.sim_closure_paths.recording_ignored_paths`), and
refused by name in every mode that captures no closure to apply it to --
and the ``--corner`` misuse check (issue #12548): only a plain sweep,
``--regrade`` and ``--compare-decks`` read a selection, so any other mode
that receives one refuses it instead of dropping it.
"""

from __future__ import annotations

import argparse
import re

from .. import sim_closure_paths
from ..sim_compare_decks import compare_decks
from ..sim_errors import SimError
from ..sim_report_check import SimCheckUsageError, check_sim_report
from . import sim_cmd, sim_regrade_cmd
from ._stdout_encoding import escaped
from .output import EXIT_USAGE_ERROR, emit_error, emit_success, render_check_text
from .sim_check_models_cmd import reject_stray_pdk
from .sim_find_completed import reuse_matching_misuse
from .sim_slice_args import slice_misuse
from .sim_submit_args import submit_token_misuse

EXIT_MATCH = 0
EXIT_DRIFTED = 3

_NETLIST_AT_ONLY_WITH_CHECK = "--netlist-at only applies with --check"
_INDEX = re.compile(r"[0-9]+")

#: ``(flag, argparse dest)`` of the ``klt sim`` modes that write no report
#: with an ``environment.netlist_closure`` of this invocation's own capture.
#: A set (``--batch-set``) is here too: its members run on worker threads the
#: opt-in's binding does not reach, so it is refused rather than dropped.
_NO_CLOSURE_MODES = (
    ("--batch-set", "batch_set"),
    ("--op-lint", "op_lint"),
    ("--job-status", "job_status"),
    ("--cancel", "cancel"),
    ("--list-jobs", "list_jobs"),
    ("--find-completed", "find_completed"),
    ("--check-models", "check_models"),
)


def closure_ignored_paths_misuse(args: argparse.Namespace) -> str | None:
    """The usage error for ``--closure-ignored-paths`` (issue #10246) given
    where nothing would honour it, or ``None`` when it is absent or usable.

    The opt-in changes what a *run* records about its own closure, so it is
    refused with the two modes that only read a finished report (``--check``,
    ``--regrade``) and with every mode in :data:`_NO_CLOSURE_MODES` -- a named
    refusal, never an opt-in silently left off."""
    if not getattr(args, "closure_ignored_paths", False):
        return None
    flag = sim_closure_paths.FLAG
    for reader in ("check", "regrade"):
        if getattr(args, reader, None) is not None:
            return (
                f"{flag} applies to a run that writes a report; --{reader} "
                "reads what a finished report already recorded"
            )
    for mode, dest in _NO_CLOSURE_MODES:
        value = getattr(args, dest, None)
        if value is not None and value is not False:
            return f"{flag} cannot be combined with {mode}"
    return None


def _run_simulation(args: argparse.Namespace) -> int:
    """Everything that is not ``--check``/``--regrade``, with the
    ``--closure-ignored-paths`` opt-in bound for exactly that run."""
    try:
        binding = sim_closure_paths.recording_ignored_paths(
            getattr(args, "closure_ignored_paths", False)
        )
    except SimError as exc:
        return emit_error("sim", str(exc), args.format, exit_code=EXIT_USAGE_ERROR)
    with binding:
        return sim_cmd.run(args)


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
            print(f"      error: {escaped(check['error'])}")
    print(f"diagnosis: {escaped(result['diagnosis'])}")
    if result.get("note"):
        print(f"note: {escaped(result['note'])}")


def _compare_decks(args: argparse.Namespace) -> int:
    if args.request is not None:
        return _emit_usage("--compare-decks takes no positional request", args)
    for dest, (flag, default) in args.request_argv_flags.items():
        # The MCP bridge pins --backend local even for offline modes.
        if dest == "backend" and args.backend == "local":
            continue
        if getattr(args, dest, default) != default:
            return _emit_usage(f"--compare-decks cannot be combined with {flag}", args)
    if len(args.corners or []) != 1:
        return _emit_usage("--compare-decks requires exactly one --corner ID", args)
    try:
        result = compare_decks(*args.compare_decks, corner_id=args.corners[0])
    except SimError as exc:
        return emit_error("sim", str(exc), args.format)

    def render(row: dict) -> None:
        deck = {
            "identical": "identical deck bytes",
            "checkout_path_only": "only the checkout path differs",
            "different": "deck differs",
        }[row["deck"]]
        inputs = "match" if row["inputs_match"] else "differ"
        print(f"{row['status']} ({deck}, recorded inputs {inputs})")

    emit_success(result, args.format, render)
    return EXIT_MATCH if result["status"] == "match" else EXIT_DRIFTED


def run(args: argparse.Namespace) -> int:
    if getattr(args, "compare_decks", None) is not None:
        return _compare_decks(args)
    misuse = (
        closure_ignored_paths_misuse(args)
        or submit_token_misuse(args)
        or reuse_matching_misuse(args)
        or slice_misuse(args)
    )
    if misuse is not None:
        return _emit_usage(misuse, args)
    if (misuse_code := _mode_misuse(args)) is not None:
        return misuse_code
    if getattr(args, "regrade", None) is not None:
        return sim_regrade_cmd.run(args)
    if args.check is None:
        return _run_simulation(args)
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
    (``None`` = the arguments are fine), in the order ``run`` reaches them.

    ``--regrade`` and ``--check`` dispatch without reaching the sweep's own
    refusal of a stray ``--pdk`` (issue #10314), so it is applied here."""
    check_models = getattr(args, "check_models", None)
    if getattr(args, "regrade", None) is not None:
        return _regrade_misuse(args, args.check, check_models) or reject_stray_pdk(args)
    if args.check is None:
        return _no_check_misuse(args)
    return _check_misuse(args, check_models) or reject_stray_pdk(args)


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
    if (misuse := _corner_misuse(args)) is not None:
        return misuse
    if args.root is not None:
        return _emit_usage("--root only applies with --check", args)
    if getattr(args, "netlist_at", None) is not None:
        return _emit_usage(_NETLIST_AT_ONLY_WITH_CHECK, args)
    return None


#: ``(flag, dest)`` of the ``klt sim`` modes that never read a ``--corner``
#: selection. The plain sweep, ``--regrade`` and ``--compare-decks`` are the
#: only modes that do (issue #12548); in any other the flag used to be
#: silently dropped.
_CORNERLESS_MODES = (
    ("--shard/--units", "slice"),
    ("--check-models", "check_models"),
    ("--op-lint", "op_lint"),
    ("--job-status", "job_status"),
    ("--cancel", "cancel"),
    ("--list-jobs", "list_jobs"),
    ("--find-completed", "find_completed"),
)


def _corner_misuse(args: argparse.Namespace) -> int | None:
    """The usage error for a ``--corner`` given to a mode that cannot select
    units (``None`` when the flag is absent or the mode reads it)."""
    if not getattr(args, "corners", None):
        return None
    # A slice is taken of the whole expansion (#12425); it cannot narrow a
    # selection too, and `run_sim` refuses the same pair for API callers.
    args.slice = getattr(args, "shard", None) or getattr(args, "units", None)
    for mode, dest in _CORNERLESS_MODES:
        value = getattr(args, dest, None)
        if value is not None and value is not False and value != "":
            return _emit_usage(
                f"--corner selects sweep units and cannot be combined with {mode}",
                args,
            )
    return None


def _check_misuse(args: argparse.Namespace, check_models: str | None) -> int | None:
    if getattr(args, "corners", None):
        return _emit_usage("--corner cannot be combined with --check", args)
    if args.request is not None or getattr(args, "batch_set", None) is not None:
        return _emit_usage(
            "--check takes its report as its own argument and "
            "cannot be combined with a request or --batch-set",
            args,
        )
    if check_models is not None:
        return _emit_usage("--check-models cannot be combined with --check", args)
    if getattr(args, "find_completed", False):
        return _emit_usage("--find-completed cannot be combined with --check", args)
    return None
