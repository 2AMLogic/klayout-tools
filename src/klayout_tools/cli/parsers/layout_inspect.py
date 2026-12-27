"""Argument registration for layout-inspection CLI verbs.

Covers ``layers``, ``stats``, ``cells``, ``layout-metrics``, and ``precheck``.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any

from .. import (
    cells_cmd,
    layers_cmd,
    layout_metrics_cmd,
    precheck_cmd,
    stats_cmd,
)


def add_layers_parser(
    subparsers: argparse._SubParsersAction,
    _add_format_arg: Callable[..., Any],
) -> None:
    """Register the ``layers`` verb: enumerate layers of a GDSII/OASIS stream."""
    layers_parser = subparsers.add_parser(
        "layers",
        help="enumerate layers of a GDSII/OASIS stream",
        description=(
            "Report the layer/datatype pairs, names, and per-cell-definition "
            "shape counts of a GDSII or OASIS layout file."
        ),
    )
    layers_parser.add_argument("file", help="path to a GDSII or OASIS layout file")
    layers_parser.add_argument(
        "--top",
        default=None,
        help=(
            "top cell to report on when the stream has more than one; omit "
            "to report shape counts summed across every top cell. Also "
            "selects the flattening root for --flattened"
        ),
    )
    layers_parser.add_argument(
        "--flattened",
        action="store_true",
        help=(
            "also report per-layer instantiated (hierarchy- and "
            "transform-flattened) shape counts, physical bounding boxes, "
            "and instance-weighted contributing cells"
        ),
    )
    layers_parser.add_argument(
        "--include-text",
        action="store_true",
        help=(
            "also report per-layer flattened text occurrence counts and "
            "unique text strings (requires --flattened)"
        ),
    )
    layers_parser.add_argument(
        "--deck",
        default=None,
        help=(
            "built-in deck whose layer-name table fills each entry's name "
            "when the stream carries none; the report also records the "
            "deck's content_hash"
        ),
    )
    layers_parser.add_argument(
        "--lyp",
        default=None,
        help=(
            "KLayout .lyp layer-properties file whose entries fill each "
            "entry's name when the stream carries none; the report also "
            "records the file's content_hash (cannot be combined with --deck)"
        ),
    )
    _add_format_arg(layers_parser)
    layers_parser.set_defaults(func=layers_cmd.run)


def add_stats_parser(
    subparsers: argparse._SubParsersAction,
    _add_format_arg: Callable[..., Any],
) -> None:
    """Register the ``stats`` verb: report area/density/polygon-vertex counts."""
    stats_parser = subparsers.add_parser(
        "stats",
        help="report area, density, and polygon/vertex counts of a GDSII/OASIS stream",
        description="Report bounding box, drawn area, density, and polygon/vertex "
        "counts of a GDSII or OASIS layout file, in total and optionally "
        "per layer. polygon_count/vertex_count are per cell definition "
        "(not instance-resolved); flattened_polygon_count/"
        "flattened_vertex_count are the instance-resolved counterparts, "
        "weighted by CellInstArray multiplicity like area_um2, matching "
        "'klt layers --flattened'. area_um2 is the raw sum of shape "
        "areas (overlaps double-counted); merged_area_um2 is the "
        "unioned area.",
    )
    stats_parser.add_argument("file", help="path to a GDSII or OASIS layout file")
    stats_parser.add_argument(
        "--per-layer",
        action="store_true",
        help="also report the same statistics broken down per layer",
    )
    stats_parser.add_argument(
        "--geometry-digest",
        action="store_true",
        help="also compute geometry_digest, a sha256 of the stream's decoded "
        "geometry (null otherwise; it re-reads the whole layout and "
        "roughly 2.5x the runtime on large flat layouts)",
    )
    stats_parser.add_argument(
        "--top",
        default=None,
        help="top cell to report on when the stream has more than one "
        "(required in that case; optional otherwise)",
    )
    stats_parser.add_argument(
        "--density-window",
        type=float,
        default=None,
        metavar="UM",
        help="also report per-layer drawn-area fraction (merged geometry) over "
        "square windows of this size in um tiled over the top-cell bbox; "
        "edge windows are clipped and judged against their clipped area",
    )
    stats_parser.add_argument(
        "--window-layer",
        action="append",
        default=None,
        metavar="L/D",
        help="restrict --density-window to this layer/datatype (repeatable); "
        "default: every non-annotation layer with geometry",
    )
    _add_format_arg(stats_parser)
    stats_parser.set_defaults(func=stats_cmd.run)


def add_cells_parser(
    subparsers: argparse._SubParsersAction,
    _add_format_arg: Callable[..., Any],
) -> None:
    """Register the ``cells`` verb: report the cell hierarchy of a GDSII/OASIS
    stream."""
    cells_parser = subparsers.add_parser(
        "cells",
        help="report the cell hierarchy of a GDSII/OASIS stream",
        description=(
            "Report the cell hierarchy of a GDSII or OASIS layout file: "
            "top-cell status, per-cell shape/instance counts, direct "
            "children/parents, and bounding box."
        ),
    )
    cells_parser.add_argument("file", help="path to a GDSII or OASIS layout file")
    cells_parser.add_argument(
        "--top",
        action="store_true",
        help="only report top cells (cells with no parent instances)",
    )
    _add_format_arg(cells_parser)
    cells_parser.set_defaults(func=cells_cmd.run)


def add_layout_metrics_parser(
    subparsers: argparse._SubParsersAction,
    _add_format_arg: Callable[..., Any],
    _drc_deck_names_str: Callable[[], str],
    _deck_names_str: Callable[[], str],
) -> None:
    """Register the ``layout-metrics`` verb: emit a normalized layout.json per block."""
    layout_metrics_parser = subparsers.add_parser(
        "layout-metrics",
        help="emit a normalized layout.json per block from existing klt output",
        description=(
            "Aggregate klt layers/cells/drc output for a block directory into "
            "a single normalized layout.json, the gallery site's data "
            "contract (epic #13). Never recomputes metrics ad hoc -- it "
            "calls the same library functions that back klt layers/klt cells/klt drc."
        ),
    )
    layout_metrics_parser.add_argument(
        "block", help="path to a block directory (e.g. blocks/example-block)"
    )
    layout_metrics_parser.add_argument(
        "--deck",
        default=None,
        help=(
            "DRC deck to run for the drc.violation_count field (currently: "
            f"{_drc_deck_names_str()}). Omit to skip DRC entirely."
        ),
    )
    layout_metrics_parser.add_argument(
        "--pdk",
        default=None,
        help=(
            "PDK family this block targets, recorded verbatim as the pdk "
            f"field (currently: {_deck_names_str()}). Omit to leave the "
            "field out -- nothing in a block directory identifies its PDK, "
            "so it is never inferred. Unlike --deck, an unknown name exits 1 "
            "rather than being silently dropped."
        ),
    )
    layout_metrics_parser.add_argument(
        "--output",
        "-o",
        default=None,
        help="override the output path (default: <block>/output/layout.json)",
    )
    layout_metrics_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print layout.json without writing any file",
    )
    _add_format_arg(layout_metrics_parser)
    layout_metrics_parser.set_defaults(func=layout_metrics_cmd.run)


def add_precheck_parser(
    subparsers: argparse._SubParsersAction,
    _add_format_arg: Callable[..., Any],
) -> None:
    """Register the ``precheck`` verb: a named battery of layout-hygiene checks."""
    precheck_parser = subparsers.add_parser(
        "precheck",
        help="run a named battery of layout-hygiene checks",
        description=(
            "Run an ordered battery of independently-named layout-hygiene "
            "checks (off-grid geometry, zero-area polygons, cell-name "
            "hygiene, an optional layer whitelist, and pin labels landing "
            "on drawn geometry) against a GDSII or OASIS layout file, and "
            "report each check's own pass/fail/skipped result -- distinct "
            "from `klt drc`'s width/space/enclosure design-rule deck. Runs "
            "fully headless via KLayout's native batch database API -- no GUI, no Qt."
        ),
    )
    precheck_parser.add_argument("file", help="path to a GDSII or OASIS layout file")
    precheck_parser.add_argument(
        "--grid-um",
        dest="grid_um",
        type=float,
        default=None,
        help=(
            "manufacturing grid in micrometres for the `offgrid` check "
            "(e.g. 0.005); omit to skip that check -- this repo curates no "
            "per-PDK grid table"
        ),
    )
    precheck_parser.add_argument(
        "--allowed-layers",
        dest="allowed_layers",
        default=None,
        help=(
            "layer whitelist for the `layer_whitelist` check: a path to a "
            "JSON file, or an inline JSON array, of [layer, datatype] pairs "
            "(e.g. '[[65, 20], [66, 20]]'); omit to skip that check"
        ),
    )
    precheck_parser.add_argument(
        "--deck",
        default=None,
        help=(
            "extraction deck to source label/drawing layer pairs from for "
            "the `pin_labels_over_drawing` check (currently: sky130, "
            "gf180mcu); omit to skip that check"
        ),
    )
    precheck_parser.add_argument(
        "--top",
        default=None,
        help=(
            "top cell to check when the stream has more than one; omit to "
            "check every top cell"
        ),
    )
    _add_format_arg(precheck_parser)
    precheck_parser.set_defaults(func=precheck_cmd.run)
