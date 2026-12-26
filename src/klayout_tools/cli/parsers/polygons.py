"""``klt polygons`` argument parser (issue #11108).

Parser registration lives here; ``run()`` stays in ``polygons_cmd``. Shared
helpers are passed in as callables, following ``parsers/inspect.py``.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any

from ...polygons import DEFAULT_MAX_POLYGONS, DEFAULT_MAX_VERTICES
from .. import polygons_cmd


def add_polygons_parser(
    subparsers: argparse._SubParsersAction, add_format_arg: Callable[..., Any]
) -> None:
    """Register the ``polygons`` verb: report a layer's merged polygons as
    vertex lists."""
    parser = subparsers.add_parser(
        "polygons",
        help=(
            "report the merged polygons of a layer of a GDSII/OASIS stream "
            "as hull plus holes"
        ),
        description=(
            "Report the flattened, boolean-merged polygons of a GDSII or "
            "OASIS layout -- the geometry behind `klt stats`' "
            "merged_area_um2 -- for one or more layers of one top cell, each "
            "polygon as a hull plus holes in micrometres. Read-only. An "
            "optional --region cuts the geometry to a window. See "
            "docs/cli/polygons.md."
        ),
    )
    parser.add_argument("file", help="path to a GDSII or OASIS layout file")
    parser.add_argument(
        "--top",
        default=None,
        metavar="CELL",
        help=(
            "top cell to report when the stream has more than one; omit to "
            "require exactly one top cell"
        ),
    )
    parser.add_argument(
        "--layer",
        action="append",
        default=None,
        metavar="L/D",
        help=(
            "report only this layer/datatype, e.g. 68/20 (repeatable); "
            "default: every layer with merged geometry. A layer the stream "
            "does not carry exits 1; one it carries without geometry is "
            "reported empty"
        ),
    )
    parser.add_argument(
        "--region",
        default=None,
        metavar="X0,Y0,X1,Y1",
        help=(
            "cut the geometry to this micrometre window, e.g. 0,0,10,10 (or "
            "'[0, 0, 10, 10]'), in the top cell's frame; a polygon crossing "
            "an edge is cut at the edge"
        ),
    )
    parser.add_argument(
        "--max-polygons",
        type=int,
        default=DEFAULT_MAX_POLYGONS,
        metavar="N",
        help=(
            "cap on the polygons returned per layer, the smallest in sort "
            "order, counts staying exact; "
            f"default {DEFAULT_MAX_POLYGONS}, 0 for no cap"
        ),
    )
    parser.add_argument(
        "--max-vertices",
        type=int,
        default=DEFAULT_MAX_VERTICES,
        metavar="N",
        help=(
            "leave out any polygon with more than this many vertices (hull "
            "plus holes), counts and area staying exact; "
            f"default {DEFAULT_MAX_VERTICES}, 0 for no cap"
        ),
    )
    add_format_arg(parser)
    parser.set_defaults(func=polygons_cmd.run)
