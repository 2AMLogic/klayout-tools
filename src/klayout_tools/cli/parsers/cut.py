"""``klt cut`` argument parser (issue #9567).

Parser registration lives here; ``run()`` stays in ``cut_cmd``. Shared
helpers are passed in as callables, following ``parsers/components.py``.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any

from .. import cut_cmd


def add_cut_parser(
    subparsers: argparse._SubParsersAction, add_format_arg: Callable[..., Any]
) -> None:
    """Register the ``cut`` verb: write a copy of a stream with selected
    shapes removed."""
    parser = subparsers.add_parser(
        "cut",
        help="write a copy of a stream with selected shapes removed",
        description=(
            "Write a copy of a GDSII or OASIS layout with selected shapes "
            "removed and nothing else changed -- hierarchy, cell names and "
            "database unit preserved -- so a flow can commit a layout-level "
            "negative control (a severed rail, a removed tap) beside the "
            "evidence it supports. The rules are the --remove-layer pairs, "
            "narrowed to one cell by --remove-cell and to a micrometre box "
            "by --remove-box; a shape the box touches is removed whole. "
            "Labels and instances are never removed, and a run that removes "
            "nothing exits 1 without writing. See docs/cli/cut.md."
        ),
    )
    parser.add_argument("file", help="path to a GDSII or OASIS layout file")
    parser.add_argument(
        "--remove-layer",
        action="append",
        default=None,
        metavar="L/D",
        help=(
            "remove the shapes on this layer/datatype, e.g. 68/20 "
            "(repeatable; at least one required). A layer the stream does "
            "not carry exits 1"
        ),
    )
    parser.add_argument(
        "--remove-cell",
        default=None,
        metavar="CELL",
        help=(
            "cell, anywhere in the stream, whose own shapes on the "
            "--remove-layer pairs are removed, so every placement of it "
            "changes; omit to edit the top cell (see --top)"
        ),
    )
    parser.add_argument(
        "--remove-box",
        default=None,
        metavar="x0,y0,x1,y1",
        help=(
            "remove only the shapes whose bounding box touches this "
            "micrometre box, e.g. 233.3,348.45,233.8,426.61 (or '[233.3, "
            "348.45, 233.8, 426.61]'), in the edited cell's own frame; omit "
            "to remove every shape on the layers. Nothing is trimmed"
        ),
    )
    parser.add_argument(
        "--top",
        default=None,
        metavar="CELL",
        help=(
            "top cell to edit when the stream has more than one and "
            "--remove-cell is omitted; omit to require exactly one top cell. "
            "Beside --remove-cell it is only checked to exist"
        ),
    )
    parser.add_argument(
        "-o",
        "--output",
        required=True,
        help="output path for the copy; must differ from the input",
    )
    add_format_arg(parser)
    parser.set_defaults(func=cut_cmd.run)
