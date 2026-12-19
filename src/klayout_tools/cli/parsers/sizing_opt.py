"""Argument registration for the sizing / optimization-output ``klt`` CLI verbs.

Covers ``size``, ``report``, ``trajectory``, and ``design-centering``.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any

from .. import design_centering_cmd, report_cmd, size_cmd, trajectory_cmd


def add_size_parser(
    subparsers: argparse._SubParsersAction,
    _add_format_arg: Callable[..., Any],
) -> None:
    """Register the ``size`` verb for single-device gm/Id operating-point sizing.

    Solves a single device's channel width from a gm/Id target and current
    budget, scoring every candidate against the real PDK models with
    ngspice (Phase 0 of the analog-sizing epic #705). See docs/cli/size.md.
    """
    size_parser = subparsers.add_parser(
        "size",
        help="solve a single device's operating point from a gm/Id target (ngspice)",
        description=(
            "Solve a single device's channel width from a gm/Id target and "
            "a current budget declared by a request JSON file, scoring "
            "every candidate against the real PDK models with ngspice -- "
            "never a closed-form surrogate as the final word. Phase 0 of "
            "the analog-sizing epic (#705); see docs/cli/size.md for the "
            "request/response contract."
        ),
    )
    size_parser.add_argument("request", help="path to a klt size request JSON file")
    size_parser.add_argument(
        "-o",
        "--outdir",
        default=None,
        help=(
            "override where the generated decks/logs are written when the "
            "request sets options.keep_artifacts "
            "(default: a `.klt/size/` directory next to the request file)"
        ),
    )
    size_parser.add_argument(
        "--timeout-s",
        dest="timeout_s",
        type=float,
        default=None,
        help=(
            "wall-clock budget in seconds for each ngspice invocation "
            "(default: 180, or the request's `options.timeout_s`); "
            "overrides the request field when given. See docs/cli/size.md."
        ),
    )
    _add_format_arg(size_parser)
    size_parser.set_defaults(func=size_cmd.run)


def add_report_parser(
    subparsers: argparse._SubParsersAction,
    _add_format_arg: Callable[..., Any],
) -> None:
    """Register the ``report`` verb for rendering klt JSON envelopes as reports.

    Reads one or more `klt` JSON envelope files (or stdin) and renders
    them into a single combined report, auto-detecting each envelope's
    kind from its own JSON structure. See docs/cli/report.md.
    """
    report_parser = subparsers.add_parser(
        "report",
        help="render one or more klt JSON envelopes into a text/markdown report",
        description=(
            "Read one or more `klt` JSON envelope files (or '-' for stdin) "
            "and render them into a single combined report. Each envelope's "
            "kind (a klt drc/lvs-style report, a klt sim/yield-style "
            "measurements rollup, a klt layout-metrics-style report, or a "
            "captured error envelope) is detected from its own JSON structure, per "
            "docs/json-contract.md -- not hardcoded per verb. "
            "`--format github-summary` emits GitHub Flavored Markdown "
            "suitable for `$GITHUB_STEP_SUMMARY`. See docs/cli/report.md."
        ),
    )
    report_parser.add_argument(
        "files",
        nargs="+",
        help="path(s) to klt JSON envelope files, or '-' to read one from stdin",
    )
    _add_format_arg(
        report_parser,
        choices=("text", "json", "github-summary"),
        help=(
            "output format (default: text). github-summary emits GitHub "
            "Flavored Markdown; json emits this command's own JSON envelope "
            "(including the rendered markdown), per docs/json-contract.md."
        ),
    )
    report_parser.set_defaults(func=report_cmd.run)


def add_trajectory_parser(
    subparsers: argparse._SubParsersAction,
    _add_format_arg: Callable[..., Any],
) -> None:
    """Register the ``trajectory`` verb for rendering optimization trajectory logs.

    Reads an append-only JSONL optimization trajectory log and renders a
    markdown milestone table plus a self-contained objective-vs-turn SVG
    plot. See docs/cli/trajectory.md.
    """
    trajectory_parser = subparsers.add_parser(
        "trajectory",
        help="render an optimization trajectory JSONL log to a milestone table + plot",
        description=(
            "Read an append-only JSONL optimization trajectory log (one "
            "record per evaluation: turn, candidate_ref, objective, "
            "gate_results, wall_clock_s) and render (a) a markdown milestone "
            "table -- the turns where the objective improved past a "
            "threshold -- and (b) a self-contained objective-vs-turn SVG plot "
            "for a block repo's README. The record schema mirrors the "
            "`klt eval` envelope's objective/gate_results shape (#387). "
            "Operates purely on the JSONL file: no live optimizer required, "
            "so a hand-written or human-curated log renders identically. See "
            "docs/cli/trajectory.md."
        ),
    )
    trajectory_parser.add_argument(
        "log", help="path to a JSONL trajectory log (one record per line)"
    )
    trajectory_parser.add_argument(
        "--threshold",
        type=float,
        default=0.0,
        help=(
            "objective-unit improvement a record must beat the best-prior "
            "record by (strictly) to count as a milestone (default: 0.0, so "
            "any strict improvement is a milestone)"
        ),
    )
    trajectory_parser.add_argument(
        "--plot",
        default=None,
        help=(
            "also write the objective-vs-turn plot as a standalone SVG file to "
            "this path (for embedding in a README); omit to only emit it "
            "inline in the --format json payload"
        ),
    )
    _add_format_arg(trajectory_parser)
    trajectory_parser.set_defaults(func=trajectory_cmd.run)


def add_design_centering_parser(
    subparsers: argparse._SubParsersAction,
    _add_format_arg: Callable[..., Any],
) -> None:
    """Register the ``design-centering`` verb for yield-sensitivity-driven re-centering.

    Turns a `klt yield-sensitivity` parameter ranking into re-centering
    candidates against a `klt size` sized device's own geometry via
    Pelgrom's mismatch-scaling law (issue #924, Phase 3 of epic #710). See
    docs/cli/design-centering.md.
    """
    design_centering_parser = subparsers.add_parser(
        "design-centering",
        help=("yield-sensitivity ranking + sized device -> re-centering candidates"),
        description=(
            "Turn a `klt yield-sensitivity` parameter ranking into "
            "re-centering candidates against a `klt size` sized device's "
            "own geometry -- issue #924, Phase 3 of the statistical/yield "
            "epic #710, closing the loop with the analog-sizing engine "
            "(#705). Reads a request JSON file declaring 'sensitivity' (a "
            "klt yield-sensitivity JSON payload, or one of its "
            "'measurements' entries), 'sized_device' (a klt size JSON "
            "payload), and 'parameter_map' ({mismatch_parameter: "
            "instance_name}) bridging the two commands' different naming "
            "conventions. Each mapped, ranked parameter gets a suggested "
            "area-growth multiplier via Pelgrom's mismatch-scaling law -- "
            "a first-pass heuristic, not a rigorous re-optimization. "
            "Producer-side reference consumer: #705 has no design-"
            "centering stage of its own yet, so this exercises the "
            "contract `klt yield-sensitivity` already reserves for it "
            "(docs/cli/yield-sensitivity.md's 'Downstream consumers' "
            "section) rather than requiring #705 to exist first -- see "
            "docs/cli/design-centering.md."
        ),
    )
    design_centering_parser.add_argument(
        "request",
        help="path to a klt design-centering request JSON file",
    )
    design_centering_parser.add_argument(
        "--measurement",
        default=None,
        help=(
            "select which measurement's ranking to use when "
            "request.sensitivity has more than one; overrides "
            "request.measurement when given"
        ),
    )
    _add_format_arg(design_centering_parser)
    design_centering_parser.set_defaults(func=design_centering_cmd.run)
