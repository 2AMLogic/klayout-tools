"""Argument parser for the abut-check command."""

import argparse
from collections.abc import Callable
from typing import Any

from .. import abut_check_cmd


def add_abut_check_parser(
    subparsers: argparse._SubParsersAction,
    add_pdk_args: Callable[..., Any],
    add_format_arg: Callable[..., Any],
) -> None:
    """Register the ``abut-check`` verb: the pairwise abutment DRC matrix."""
    p = subparsers.add_parser(
        "abut-check",
        help="DRC every ordered pair of cells abutted side by side and stacked",
        description=(
            "Abut every ordered pair of the given cells (a cell with itself "
            "included) side by side, mirrored and stacked, run one curated DRC "
            "deck, and report violations keyed by (cell A, cell B, "
            "orientation). At most 2000 cases per run. See "
            "docs/cli/abut-check.md."
        ),
    )
    p.add_argument(
        "files",
        nargs="+",
        metavar="file",
        help="GDSII or OASIS cell stream(s); each top cell is a cell under test",
    )
    p.add_argument("--deck", default=None, help="curated DRC deck to run (required)")
    p.add_argument(
        "--cell",
        action="append",
        default=None,
        help="test only this cell (repeatable; need not be a top cell)",
    )
    p.add_argument(
        "--orientations",
        default=None,
        help=(
            "comma-separated subset of side, mirror-right, mirror-left, "
            "stack-top, stack-bottom (default: all five)"
        ),
    )
    p.add_argument(
        "--rules",
        default=None,
        metavar="ID[,ID...]",
        help="run only these deck rules (ids or quoted globs), as `klt drc --rules`",
    )
    p.add_argument(
        "--engine",
        default="curated",
        help="only 'curated' is supported; 'klayout' and 'both' are refused",
    )
    add_pdk_args(
        p,
        pdk_help=(
            "PDK variant (e.g. sky130A), recorded in provenance.pdk and used "
            "to bind the deck. Overrides $PDK"
        ),
    )
    add_format_arg(p)
    p.set_defaults(func=abut_check_cmd.run)
