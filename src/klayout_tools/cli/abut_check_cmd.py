"""``klt abut-check`` command: run the pairwise abutment DRC matrix and
serialise it as text or JSON.

Output goes through the shared envelope helpers in :mod:`.output`, as with
every other ``klt`` subcommand -- see ``docs/json-contract.md``.

Exit codes mirror ``klt drc`` (see ``docs/cli/abut-check.md``):
    0 - no violations (``clean`` / ``clean_partial``)
    1 - failed to run (bad file, unknown deck/cell/orientation, unsupported
        engine, too many cases) -- returned by ``emit_error``
    3 - ran successfully, at least one violation
    4 - no rule ran (``not_checked``)
(2 is reserved for argparse usage errors, as with every other ``klt`` subcommand.)
"""

from __future__ import annotations

import argparse

from ..abut_check import run_abut_check
from ..drc import DrcError, drc_exit_code, parse_rule_selectors
from .output import emit_error, emit_success, render_table


def run(args: argparse.Namespace) -> int:
    try:
        if args.engine != "curated":
            raise DrcError(
                f"abut-check supports only --engine curated, not {args.engine!r}: "
                "a PDK-native deck checks one top cell per run"
            )
        if args.deck is None:
            raise DrcError("abut-check requires --deck")
        report = run_abut_check(
            args.files,
            args.deck,
            cells=args.cell,
            orientations=args.orientations,
            pdk_variant=args.pdk,
            pdk_root=args.pdk_root,
            rules=parse_rule_selectors(args.rules),
        )
    except DrcError as exc:
        return emit_error("abut-check", str(exc), args.format)

    emit_success(report, args.format, _print_text)
    return drc_exit_code(report)


def _print_text(report: dict) -> None:
    print(
        f"abut-check ({report['deck']}): {report['status']} -- "
        f"{report['violating_case_count']} of {report['case_count']} cases violate, "
        f"{report['violation_count']} violations"
    )
    rows = [
        (
            case["cell_a"],
            case["cell_b"],
            case["orientation"],
            str(case["violation_count"]),
            ", ".join(sorted({v["rule"] for v in case["violations"]})),
        )
        for case in report["cases"]
        if case["violations"]
    ]
    if rows:
        render_table(
            ("cell A", "cell B", "orientation", "violations", "rules"),
            rows,
            {0, 1, 2, 4},
        )
