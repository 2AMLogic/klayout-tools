"""``klt drc --check`` / ``--check --rerun`` CLI handler (issue #1106).

The full-mode dispatch forwards the rerun invocation's own PDK selection
(``--pdk``/``--pdk-root``, issue #6986) so the fresh run resolves
``provenance.pdk`` instead of always drifting ``fresh: null`` against a
PDK-resolved committed report. Kept out of :mod:`.drc_cmd` so that module
stays under its size ceiling -- the same split as
:mod:`._drc_list_categories`.

The engine side -- hash checks, the rerun itself, replay of a committed
report's recorded choices -- is :mod:`klayout_tools.drc_report_check` and
:func:`klayout_tools.drc.rerun_drc_report`.
"""

from __future__ import annotations

import argparse

from .. import pdk as pdk_module
from ..drc import DrcError, check_drc_report, rerun_drc_report
from ..pdk_root_token import place_pdk_root_token
from .output import (
    emit_error,
    emit_success,
    render_check_text,
    render_rerun_drift,
)

#: The ``--check``/``--rerun`` 0/3 outcome split -- same numeric values as
#: a normal run's clean/violations split, named for the ``match``/
#: ``drifted`` vocabulary these modes report under.
EXIT_MATCH = 0
EXIT_DRIFTED = 3


# (argparse destination, boolean switch, error message), in diagnostic order.
_CHECK_CONFLICTS = (
    (
        "keep_deck_artifacts",
        False,
        "--keep-deck-artifacts cannot be combined with --check",
    ),
    (
        "omit_deck_output",
        True,
        "--omit-deck-output cannot be combined with --check: --check emits "
        "no run report, and verifies a committed report with or without "
        "deck_output",
    ),
    (
        "max_violations",
        False,
        "--max-violations cannot be combined with --check: --check --rerun "
        "replays the committed report's own recorded violation cap",
    ),
    (
        "max_violations_per_rule",
        False,
        "--max-violations-per-rule cannot be combined with --check: --check "
        "--rerun replays the committed report's own recorded violation cap",
    ),
    (
        "output",
        False,
        "-o/--output cannot be combined with --check: --check emits no "
        "run report to write",
    ),
    (
        "portable_paths",
        True,
        "--portable-paths cannot be combined with --check: --check emits "
        "no run report to rewrite, and verifies a committed report as "
        "recorded",
    ),
    (
        "waivers",
        False,
        "--waivers cannot be combined with --check: --check --rerun "
        "replays the committed report's own recorded waivers file",
    ),
    (
        "tile",
        False,
        "--tile cannot be combined with --check: --check --rerun replays "
        "the committed report's own recorded tile",
    ),
    (
        "expect_deck_hash",
        False,
        "--expect-deck-hash cannot be combined with --check: --check "
        "verifies the committed report's own recorded deck hash",
    ),
    (
        "rules",
        False,
        "--rules cannot be combined with --check: --check --rerun replays "
        "the committed report's own recorded rule selection",
    ),
    (
        "deck_define",
        False,
        "--deck-define cannot be combined with --check: --check --rerun "
        "replays the committed report's own recorded overrides "
        "(provenance.deck.defines)",
    ),
)


def _reject_conflicting_args(args: argparse.Namespace) -> int | None:
    """Reject fresh-run options that conflict with verifying a saved report."""
    for dest, is_switch, message in _CHECK_CONFLICTS:
        value = getattr(args, dest, None)
        if value is not None and (not is_switch or value):
            return emit_error("drc", message, args.format)
    return None


def _deck_override(args: argparse.Namespace) -> str | None:
    """``--deck-file`` as the deck to verify against: a ``$PDK_ROOT/`` token
    is placed as it is for a run -- against ``--pdk-root`` alone when given,
    else the host's own roots (issue #11018)."""
    if args.deck_file is None:
        return None
    return place_pdk_root_token(args.deck_file, args.pdk_root)


def run_check(args: argparse.Namespace) -> int:
    error = _reject_conflicting_args(args)
    if error is not None:
        return error
    try:
        if args.rerun:
            # Issue #6986: forward the rerun invocation's own PDK selection
            # so the fresh run resolves `provenance.pdk` the way a fresh run
            # would, instead of always drifting `fresh: null` against a
            # PDK-resolved committed report. Cheap mode below stays
            # hash-only: it resolves no PDK, so `--pdk` is neither consumed
            # nor rejected there; `--pdk-root` only places a `$PDK_ROOT/`
            # deck token (issue #8493).
            result = rerun_drc_report(
                args.check,
                input_path=args.file,
                deck_path=_deck_override(args),
                pdk_variant=args.pdk,
                pdk_root=args.pdk_root,
            )
        else:
            result = check_drc_report(
                args.check,
                input_path=args.file,
                deck_path=_deck_override(args),
                pdk_root=args.pdk_root,
            )
    except DrcError as exc:
        return emit_error("drc", str(exc), args.format, **vars(exc))
    except pdk_module.PdkNotFoundError as exc:
        return emit_error("drc", str(exc), args.format)

    text_renderer = render_rerun_drift if args.rerun else render_check_text
    emit_success(result, args.format, text_renderer)

    return EXIT_MATCH if result["status"] == "match" else EXIT_DRIFTED
