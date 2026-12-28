"""Argument parser for the array-check command."""

import argparse
from collections.abc import Callable
from typing import Any

from .. import array_check_cmd


def add_array_check_parser(
    subparsers: argparse._SubParsersAction, add_format_arg: Callable[..., Any]
) -> None:
    """Register the ``array-check`` verb: symmetry, abutment and mixed-cell rows."""
    p = subparsers.add_parser(
        "array-check",
        help="assert mirror/translation symmetry and pitch abutment of a cell array",
        description=(
            "Check layer symmetry, single-cell abutment or the order, pitch "
            "and orientation of an ordered row of unit cells. "
            "See docs/cli/array-check.md."
        ),
    )
    p.add_argument("file", help="path to a GDSII or OASIS layout file")
    p.add_argument(
        "--cell",
        default=None,
        help=(
            "symmetry: root cell to flatten (default: every top cell); "
            "abutment: the unit cell whose placements are checked"
        ),
    )
    p.add_argument(
        "--cells",
        action="append",
        help="ordered row of cells, comma-separated or repeatable (requires --pitch)",
    )
    p.add_argument(
        "--orientation",
        choices=("r0", "same"),
        help="row orientation: identity (r0, default) or one shared orientation (same)",
    )
    p.add_argument(
        "--layers",
        default=None,
        help=(
            "symmetry layer set: a path to a JSON file or an inline JSON array "
            "of [layer, datatype] pairs. Required with --mirror-axis/--translate."
        ),
    )
    p.add_argument(
        "--mirror-axis",
        choices=("x", "y"),
        default=None,
        help="mirror about the line x = AT ('x') or y = AT ('y'); needs --at",
    )
    p.add_argument("--at", default=None, help="mirror line coordinate in um")
    p.add_argument(
        "--translate",
        default=None,
        help="translation symmetry vector 'dx,dy' in um (exclusive with --mirror-axis)",
    )
    p.add_argument(
        "--tolerance",
        default=None,
        help="ignore deviations below this many um (default 0)",
    )
    p.add_argument("--pitch", default=None, help="abutment or row pitch in um (> 0)")
    p.add_argument("--count", default=None, help="expected placements per lane")
    p.add_argument(
        "--direction",
        choices=("x", "y"),
        default="x",
        help="placement direction for abutment or row checks (default x)",
    )
    p.add_argument(
        "--top",
        default=None,
        help="top cell to check when the stream has more than one; omit for all",
    )
    add_format_arg(p)
    p.set_defaults(func=array_check_cmd.run)
