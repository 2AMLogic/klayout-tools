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
            "rewritten from the stream's own to --dbu, and nothing else "
            "changed -- hierarchy, cell names and micrometre geometry "
            "preserved -- so a stream drawn at one unit can meet a deck that "
            "requires another (gf180mcu's runset rejects any unit but 0.001). "
            "Every stored value is divided by one whole factor, the target "
            "unit over the stream's own; a target the stream's unit does not "
            "divide a whole number of times, or any single value the factor "
            "does not divide, exits 1 without writing. See "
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
