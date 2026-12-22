"""``klt rescale`` argument parser (issue #10340).

Parser registration lives here; ``run()`` stays in ``rescale_cmd``. Shared
helpers are passed in as callables, following ``parsers/cut.py``.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any

from .. import rescale_cmd


def add_rescale_parser(
    subparsers: argparse._SubParsersAction, add_format_arg: Callable[..., Any]
) -> None:
    """Register the ``rescale`` verb: rewrite a stream at a chosen, coarser
    database unit, exactly."""
    parser = subparsers.add_parser(
        "rescale",
        help="rewrite a stream at a coarser database unit, exactly",
        description=(
            "Write a copy of a GDSII or OASIS layout with its database unit "
            "rewritten to --dbu while preserving the hierarchy and cell names. "
            "The target unit must be a whole multiple of the source unit. "
            "During coarsening, stored values and cell-local shape outlines "
            "must fit the target grid. The output is updated only after a "
            "successful write. See "
            "docs/cli/rescale.md."
        ),
    )
    parser.add_argument("file", help="path to a GDSII or OASIS layout file")
    parser.add_argument(
        "--dbu",
        required=True,
        metavar="UM",
        help=(
            "target database unit in micrometres, e.g. 0.001; a whole "
            "multiple of the stream's own unit, coarser or equal to it"
        ),
    )
    parser.add_argument(
        "-o",
        "--output",
        required=True,
        help="output path for the copy; must differ from the input",
    )
    add_format_arg(parser)
    parser.set_defaults(func=rescale_cmd.run)
