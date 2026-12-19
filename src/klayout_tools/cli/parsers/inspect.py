"""``klt inspect`` argument parser (split out of ``parser.py``, issue #9529).

Parser registration lives here; ``run()`` stays in ``inspect_cmd``. Shared
helpers are passed in as callables, following ``parsers/components.py``.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any

from ...stream_inspect import DEFAULT_MAX_ITEMS
from .. import inspect_cmd


def add_inspect_parser(
    subparsers: argparse._SubParsersAction, add_format_arg: Callable[..., Any]
) -> None:
    """Register the ``inspect`` verb: list a stream's shapes, text labels and
    instance placements."""
    parser = subparsers.add_parser(
        "inspect",
        help=(
            "list the shapes, text labels and instance placements of a "
            "GDSII/OASIS stream"
        ),
        description=(
            "List the individual records of a GDSII or OASIS layout: every "
            "shape with its bounding box, every text label with its position "
            "and every instance with its transform, for one cell -- the "
            "cell's own records, or its whole subtree flattened into the "
            "cell's frame with --flattened. Read-only. Coordinates are "
            "micrometres in the described cell's frame. See docs/cli/inspect.md."
        ),
    )
    parser.add_argument("file", help="path to a GDSII or OASIS layout file")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument(
        "--top",
        default=None,
        metavar="CELL",
        help=(
            "top cell to describe when the stream has more than one; omit to "
            "require exactly one top cell. Mutually exclusive with --cell"
        ),
    )
    scope.add_argument(
        "--cell",
        default=None,
        metavar="CELL",
        help=(
            "describe this cell, anywhere in the stream, in its own frame "
            "instead of the top cell; mutually exclusive with --top"
        ),
    )
    parser.add_argument(
        "--layer",
        action="append",
        default=None,
        metavar="L/D",
        help=(
            "restrict shapes and labels to this layer/datatype, e.g. 68/20 "
            "(repeatable); instances are never filtered by layer. A layer "
            "the stream does not carry exits 1"
        ),
    )
    parser.add_argument(
        "--window",
        default=None,
        metavar="x0,y0,x1,y1",
        help=(
            "keep only records whose bounding box touches this micrometre "
            "window, e.g. 0,0,10,10 (or '[0, 0, 10, 10]'), in the described "
            "cell's frame; nothing is clipped geometrically"
        ),
    )
    parser.add_argument(
        "--shapes",
        action="store_true",
        help=(
            "report shapes[] as {layer, datatype, bbox_um}; with none of "
            "--shapes/--labels/--instances given, all three are reported"
        ),
    )
    parser.add_argument(
        "--labels",
        action="store_true",
        help=(
            "report labels[] as {layer, datatype, text, x_um, y_um}, a "
            "label's position being its anchor point"
        ),
    )
    parser.add_argument(
        "--instances",
        action="store_true",
        help=(
            "report instances[] as {cell, origin_um, magnification, angle, "
            "reflect_x, mirror_y}; an array is one record plus its "
            "columns/rows and pitches unless --flattened expands it"
        ),
    )
    parser.add_argument(
        "--flattened",
        action="store_true",
        help=(
            "report the described cell's whole subtree in the described "
            "cell's frame: instance transforms composed down the hierarchy "
            "and every array expanded to one entry per element, instead of "
            "the cell's own records only"
        ),
    )
    parser.add_argument(
        "--max-items",
        type=int,
        default=DEFAULT_MAX_ITEMS,
        metavar="N",
        help=(
            "cap on the entries returned per array, counts staying exact; "
            f"default {DEFAULT_MAX_ITEMS}, 0 for no cap"
        ),
    )
    add_format_arg(parser)
    parser.set_defaults(func=inspect_cmd.run)
