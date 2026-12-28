"""Argument registration for the ``klt ring-check`` verb.

Split out of :mod:`.physical_checks` so that module stays under its per-file
size ceiling.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any

from .. import ring_check_cmd


def add_ring_check_parser(
    subparsers: argparse._SubParsersAction,
    _add_format_arg: Callable[..., Any],
) -> None:
    """Register the ``ring-check`` verb: assert a layer set forms a closed annulus."""
    ring_check_parser = subparsers.add_parser(
        "ring-check",
        help="assert a layer set forms a single closed annulus (guard/tap ring)",
        description=(
            "Assert that a caller-specified layer set forms a single closed "
            "annulus (guard ring, tap ring, seam moat) and report the break "
            "location when it does not: the shapes are merged and must form "
            "exactly one polygon with one hole (--holes changes the count; "
            "--enclose instead asserts that given boxes each lie inside a "
            "hole). Catches a gap that connectivity and width/spacing rules "
            "pass. No extraction needed; headless. See docs/cli/ring-check.md."
        ),
    )
    ring_check_parser.add_argument("file", help="path to a GDSII or OASIS layout file")
    ring_check_parser.add_argument(
        "--pdk",
        default=None,
        help=(
            "check against a PDK's seal-ring rules (sg13g2, sky130, gf180mcu); "
            "exclusive with --layers; no published rules -> 'not_checked' "
            "(exit 4). Unknown PDK exits 1. See docs/cli/ring-check.md."
        ),
    )
    ring_check_parser.add_argument(
        "--layers",
        default=None,
        help=(
            "ring layer set: a JSON file path, or an inline JSON array of "
            "[layer, datatype] pairs (e.g. '[[33, 0], [66, 44]]'); their "
            "union must form the annulus. Required unless --pdk is given. "
            "Not validated by argparse -- an empty/malformed value exits 1 "
            "(docs/cli/ring-check.md), not usage-error exit 2."
        ),
    )
    ring_check_parser.add_argument(
        "--region",
        default=None,
        help=(
            "optional clip window as an inline JSON array of four micrometre "
            "coordinates [left, bottom, right, top] (e.g. '[0, 0, 100, 100]') "
            "used to isolate one ring in a stream with other geometry on the "
            "same layers; omit to check every shape on the layer set"
        ),
    )
    ring_check_parser.add_argument(
        "--top",
        default=None,
        help=(
            "top cell to check when the stream has more than one; omit to "
            "check every top cell"
        ),
    )
    ring_check_parser.add_argument(
        "--ignore-enclosed",
        action="store_true",
        default=False,
        help=(
            "ignore polygons enclosed in the ring's own hole (e.g. a guard "
            "ring around a device), which otherwise trip a spurious "
            "'fragmented' violation; a real break in the perimeter still "
            "fails. "
            "Off by default (backward compatible)."
        ),
    )
    ring_check_parser.add_argument(
        "--cells",
        action="append",
        default=None,
        metavar="CELL",
        help=(
            "repeatable exact cell name; restrict the ring geometry to the "
            "subtrees of the named cells (every occurrence under each checked "
            "root, with placement transforms, plus all their descendants), "
            "excluding other shapes such as core routing on a shared layer. "
            "Unknown or empty names exit 1. Omit for no scope (backward "
            "compatible). Selection is coarse and does not imply electrical "
            "connectivity. See docs/cli/ring-check.md."
        ),
    )
    ring_check_parser.add_argument(
        "--holes",
        type=int,
        default=None,
        metavar="N",
        help=(
            "number of holes the one merged polygon must have (default 1), "
            "e.g. 2 for a ring with a tie bar. A hole count only: it does not "
            "check which edges are closed. A value below 1 exits 1. "
            "See docs/cli/ring-check.md."
        ),
    )
    ring_check_parser.add_argument(
        "--enclose",
        default=None,
        metavar="JSON",
        help=(
            "boxes that must each lie inside a hole of a closed ring: a JSON "
            "file path, or an inline JSON array of [left, bottom, right, top] "
            "boxes in micrometres. Replaces the one-polygon assertion, so other "
            "shapes on the layer set do not fail the check. Needs a single top "
            "cell (--top); exclusive with --holes, --ignore-enclosed and --pdk. "
            "See docs/cli/ring-check.md."
        ),
    )
    _add_format_arg(ring_check_parser)
    ring_check_parser.set_defaults(func=ring_check_cmd.run)
