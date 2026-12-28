"""``klt economy`` argument parser (split out of ``parser.py`` for the size ratchet)."""

import argparse
from collections.abc import Callable
from typing import Any

from . import economy_cmd


def add_economy_parser(
    subparsers: argparse._SubParsersAction,
    _add_format_arg: Callable[..., Any],
) -> None:
    """Register the ``economy`` verb: quantitative layout-density report (#1012)."""
    economy_parser = subparsers.add_parser(
        "economy",
        help="quantitative layout-density report (issue #1012)",
        description=(
            "Report utilization (per cell and for the top), a whitespace "
            "map (grid + largest exact empty regions), bounding-box "
            "tightness/aspect-ratio/dead-margins, and optional "
            "area-budget/reference-area and AREA-EFF (issue #1086) bounds "
            "checks for one top cell of a GDSII or OASIS layout stream."
        ),
    )
    economy_parser.add_argument("file", help="path to a GDSII or OASIS layout file")
    economy_parser.add_argument(
        "--top",
        default=None,
        help=(
            "top cell to report on when the stream has more than one "
            "(required in that case; optional otherwise)"
        ),
    )
    economy_parser.add_argument(
        "--grid-cols",
        type=int,
        default=4,
        dest="grid_cols",
        help="whitespace-grid column count (default: 4)",
    )
    economy_parser.add_argument(
        "--grid-rows",
        type=int,
        default=4,
        dest="grid_rows",
        help="whitespace-grid row count (default: 4)",
    )
    economy_parser.add_argument(
        "--max-empty-regions",
        type=int,
        default=10,
        dest="max_empty_regions",
        help="cap on how many largest empty regions to report (default: 10)",
    )
    economy_parser.add_argument(
        "--content-layers",
        default=None,
        dest="content_layers",
        metavar="L/D[,L/D...]",
        help=(
            "layer set for the top-level drawn area, utilization, tightness, "
            "dead margins, whitespace and AREA-EFF figures: comma-separated "
            "layer/datatype pairs (e.g. 68/20,69/20), so a boundary or blanket "
            "well layer covering the whole bbox no longer saturates them; the "
            "full top-cell bbox stays the measurement frame and the selection "
            "is echoed in 'content_layers' (default: every non-annotation "
            "layer; issue #9940)"
        ),
    )
    economy_parser.add_argument(
        "--budget-um2",
        type=float,
        default=None,
        dest="budget_um2",
        help=(
            "area budget in square micrometres; when given, reports a "
            "PASS/FAIL 'budget' block against the top cell's bbox area"
        ),
    )
    economy_parser.add_argument(
        "--reference-area-um2",
        type=float,
        default=None,
        dest="reference_area_um2",
        help=(
            "a comparable hand-designed reference's area in square "
            "micrometres; when given, reports a 'reference' block with the "
            "ratio to the top cell's bbox area"
        ),
    )
    economy_parser.add_argument(
        "--area-eff-max-dead-margin-um",
        type=float,
        default=None,
        dest="area_eff_max_dead_margin_um",
        help=(
            "AREA-EFF hard bound (issue #1086): cap in micrometres on any "
            "single edge of dead_margins_um; when given, adds an 'area_eff' "
            "block with a 'dead_margins' PASS/FAIL check"
        ),
    )
    economy_parser.add_argument(
        "--area-eff-min-utilization",
        type=float,
        default=None,
        dest="area_eff_min_utilization",
        help=(
            "AREA-EFF calibrated bound (issue #1086): per-block-kind "
            "utilization floor (see the economy-review skill's rubric "
            "table); when given, adds an 'area_eff' block with a "
            "'utilization' PASS/FAIL check"
        ),
    )
    economy_parser.add_argument(
        "--area-eff-max-empty-region-fraction",
        type=float,
        default=None,
        dest="area_eff_max_empty_region_fraction",
        help=(
            "AREA-EFF hard bound (issue #1086): cap on the largest single "
            "empty region's area as a fraction of the top cell's bbox "
            "area; when given, adds an 'area_eff' block with a "
            "'largest_empty_region_fraction' PASS/FAIL check"
        ),
    )
    economy_parser.add_argument(
        "--area-eff-require-bbox-tightness",
        action="store_true",
        dest="area_eff_require_bbox_tightness",
        help=(
            "AREA-EFF hard bound (issue #1086): require bbox_tightness == "
            "1.0; when given, adds an 'area_eff' block with a "
            "'bbox_tightness' PASS/FAIL check"
        ),
    )
    economy_parser.add_argument(
        "--what-if",
        default=None,
        dest="what_if",
        metavar="MOVES_JSON",
        help=(
            "what-if floorplan estimate (issue #4661): apply instance moves "
            "and cell reshapes from MOVES_JSON to an in-memory copy and "
            "report the same figures plus a 'what_if' block (overlaps, "
            "broken contacts); writes nothing, runs no DRC, legality is "
            "never checked"
        ),
    )
    economy_parser.add_argument(
        "--attribute",
        action="store_true",
        help=(
            "add an 'attribution' block partitioning the top cell's bbox "
            "into direct child instance bboxes and labelled gap components "
            "(issue #4660)"
        ),
    )
    economy_parser.add_argument(
        "--flatten-wrappers",
        action="store_true",
        help=(
            "with --attribute, expand wrapper children (cells holding two or "
            "more instances) into leaf placements named by hierarchical path "
            "(issue #5179)"
        ),
    )
    economy_parser.add_argument(
        "--critical-paths",
        action="store_true",
        dest="critical_paths",
        help=(
            "add a 'critical_paths' block attributing tight_bbox_um's width "
            "and height to ordered chains of child footprints (one per array "
            "member, on the content layers), the top cell's own drawn pieces "
            "and the gaps between them, with per-contributor slack_x_um/"
            "slack_y_um; null when tight_bbox_um is (issue #11305)"
        ),
    )
    economy_parser.add_argument(
        "--footprint-boundary",
        default=None,
        dest="footprint_boundary",
        metavar="X0,Y0,X1,Y1",
        help=(
            "placement boundary for a 'footprint_utilization' block: "
            "x0,y0,x1,y1 (or a JSON array [left, bottom, right, top]) in "
            "micrometres and top-cell coordinates, with positive area; needs "
            "--footprint-select. For a negative first coordinate use "
            "--footprint-boundary=-1,0,1,1 (issue #10496)"
        ),
    )
    economy_parser.add_argument(
        "--footprint-select",
        action="append",
        default=None,
        dest="footprint_select",
        metavar="SELECTOR",
        help=(
            "placement to measure inside the --footprint-boundary (repeatable): "
            "a placement name such as LEAF[1] or WRAP[0]/LEAF[2] (every array "
            "member and nesting level is named), or an fnmatch glob selecting "
            "every match; adds 'footprint_utilization' with the merged bbox "
            "area inside and outside the boundary (issue #10496)"
        ),
    )
    economy_parser.add_argument(
        "--device-classes",
        action="store_true",
        dest="device_classes",
        help=(
            "add a 'device_classes' block partitioning the top cell's bbox "
            "into MOS, resistor, capacitor, tap, routing and spacing area, "
            "read off an extraction deck or a caller-supplied class map "
            "(issue #8990); needs exactly one of --deck or "
            "--device-class-map"
        ),
    )
    economy_parser.add_argument(
        "--deck",
        default=None,
        metavar="NAME",
        help=(
            "extraction deck supplying the recognition layers for "
            "--device-classes (the names klt extract --deck takes)"
        ),
    )
    economy_parser.add_argument(
        "--device-class-map",
        default=None,
        dest="device_class_map",
        metavar="FILE",
        help=(
            "JSON device-class map for --device-classes, for a PDK with no "
            "curated deck: the deck's own field names (active, poly, tap, "
            "conductors, resistors[], capacitors[]) with layers as 'L/D'"
        ),
    )
    economy_parser.add_argument(
        "--leases",
        default=None,
        dest="leases",
        metavar="LEASES_JSON",
        help=(
            "named-clearance check (issue #8991): judge each lease in "
            "LEASES_JSON ({'leases': [{name, between: [<selector>, "
            "<selector>], min_um?, max_um?}]}) against the layout and add a "
            "'leases' block with per-lease measured_um and "
            "pass/below_min/above_max; a failing lease is a recorded verdict. "
            "A selector is <instance>.<edge>, bbox.<edge>, or "
            "ring:<layer>/<datatype>.inner.<edge> (issue #8992: an edge of "
            "the hole in the top cell's single-polygon geometry on that layer)"
        ),
    )
    _add_format_arg(economy_parser)
    economy_cmd.register(economy_parser)
