"""Argument registration for the physical-check ``klt`` CLI verbs."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any

from .. import (
    corner_matrix_cmd,
    interface_check_cmd,
    power_intent_cmd,
    reset_coverage_cmd,
    ring_check_cmd,
    seam_check_cmd,
    socket_check_cmd,
    tap_distance_cmd,
)


def add_power_intent_parser(
    subparsers: argparse._SubParsersAction,
    _add_format_arg: Callable[..., Any],
) -> None:
    """Register the ``power-intent`` verb: power-gating checks on a netlist."""
    parser = subparsers.add_parser(
        "power-intent",
        help="check isolation, state and sequencing of a power-gated netlist",
        description=(
            "Check the power intent of a flat gate-level Verilog netlist with a "
            "power-gated domain against a JSON intent file: every gated-domain "
            "output passes a clamp cell with the declared value, every state "
            "element is retained or gated (and a retained one is not fed by the "
            "gated domain un-isolated), and the declared control-event sequence "
            "is correctly ordered. Any violation fails (exit 3). Read-only, "
            "headless. See docs/cli/power-intent.md."
        ),
    )
    parser.add_argument("netlist", help="path to a flat gate-level Verilog netlist")
    parser.add_argument(
        "--intent", required=True, metavar="FILE", help="JSON power-intent file"
    )
    parser.add_argument(
        "--cell-models",
        required=True,
        action="append",
        metavar="FILE",
        help="PDK functional Verilog cell-model file (repeatable)",
    )
    parser.add_argument(
        "--top", default=None, help="top module (required when the netlist has several)"
    )
    _add_format_arg(parser)
    parser.set_defaults(func=power_intent_cmd.run)


def add_reset_coverage_parser(
    subparsers: argparse._SubParsersAction,
    _add_format_arg: Callable[..., Any],
) -> None:
    """Register the ``reset-coverage`` verb: unreset state elements of a netlist."""
    reset_parser = subparsers.add_parser(
        "reset-coverage",
        help="list state elements of a gate-level netlist an async reset misses",
        description=(
            "Classify every sequential cell and hard macro of a flat "
            "gate-level Verilog netlist: reset/set from the named reset port "
            "through only buffers/inverters with the right polarity, or "
            "unreset with a machine-readable reason. A --waivers file "
            "justifies unreset elements; an unwaived element or a waiver "
            "naming no unreset element fails (exit 3). Read-only, headless. "
            "See docs/cli/reset-coverage.md."
        ),
    )
    reset_parser.add_argument(
        "netlist", help="path to a flat gate-level Verilog netlist"
    )
    reset_parser.add_argument(
        "--cell-models",
        required=True,
        action="append",
        metavar="FILE",
        help="PDK functional Verilog cell-model file (repeatable)",
    )
    reset_parser.add_argument(
        "--reset-port", required=True, help="name of the reset port of the top module"
    )
    reset_parser.add_argument(
        "--reset-polarity",
        choices=("low", "high"),
        default="low",
        help="level at which the reset port is asserted (default: low)",
    )
    reset_parser.add_argument(
        "--top", default=None, help="top module (required when the netlist has several)"
    )
    reset_parser.add_argument(
        "--waivers",
        default=None,
        metavar="FILE",
        help=(
            'JSON waiver file: {"waivers": [{"instance", "justification", "reason"?}]}'
        ),
    )
    _add_format_arg(reset_parser)
    reset_parser.set_defaults(func=reset_coverage_cmd.run)


def add_socket_check_parser(
    subparsers: argparse._SubParsersAction,
    _add_format_arg: Callable[..., Any],
) -> None:
    """Register the ``socket-check`` verb: check a layout against a socket contract."""
    socket_check_parser = subparsers.add_parser(
        "socket-check",
        help="check a GDSII/OASIS stream against a socket/template descriptor",
        description=(
            "Check a GDSII or OASIS layout file against a socket/template "
            "descriptor -- a JSON contract declaring the block's outline "
            "(bounding box), named pins (position, layer, informational "
            "size), reserved layers, and numeric interface budgets. Reports "
            "missing/misplaced/wrong-layer pins, geometry outside the "
            "outline, and reserved-layer usage as structured violations; "
            "budgets are reported back declared-but-unverified, since "
            "verifying an R/C/current budget needs simulation/extraction "
            "data this checker doesn't have. See "
            "docs/schemas/socket.schema.json for the descriptor shape and "
            "docs/cli/socket-check.md for the CLI surface. Runs fully "
            "headless via KLayout's native batch database API -- no GUI, "
            "no Qt."
        ),
    )
    socket_check_parser.add_argument(
        "file", help="path to a GDSII or OASIS layout file"
    )
    socket_check_parser.add_argument(
        "--socket",
        required=True,
        help=(
            "path to a socket descriptor JSON file (see "
            "docs/schemas/socket.schema.json). Not validated by argparse -- "
            "a missing/malformed descriptor exits 1 with a clean error, per "
            "docs/cli/socket-check.md's exit-code contract, rather than "
            "argparse's usage-error exit 2."
        ),
    )
    socket_check_parser.add_argument(
        "--top",
        default=None,
        help=(
            "top cell to check when the stream has more than one; omit to "
            "check every top cell"
        ),
    )
    socket_check_parser.add_argument(
        "--require-power-ports",
        action="store_true",
        help=(
            "run the power_ports check (issue #2839) even when the descriptor "
            "declares no 'power_ports' object: every POWER/GROUND pin name "
            "needs an edge-accessible port, and at least one POWER and one "
            "GROUND pin must be declared. See docs/cli/socket-check.md."
        ),
    )
    socket_check_parser.add_argument(
        "--edge-band-um",
        type=float,
        default=None,
        metavar="UM",
        help=(
            "power_ports edge band in micrometres, overriding the "
            "descriptor's power_ports.edge_band_um (default 0: the port must "
            "touch the outline; provisional, see docs/cli/socket-check.md)"
        ),
    )
    _add_format_arg(socket_check_parser)
    socket_check_parser.set_defaults(func=socket_check_cmd.run)


def add_interface_check_parser(
    subparsers: argparse._SubParsersAction,
    _add_format_arg: Callable[..., Any],
) -> None:
    """Register the ``interface-check`` verb: do two blocks' pins mate?"""
    parser = subparsers.add_parser(
        "interface-check",
        help="check that block A's labelled pins land on block B's pads at a placement",
        description=(
            "Check that two separately generated blocks mate: pair the text "
            "labels of A and B whose string fully matches --pins, translate "
            "B by --place into A's frame (in memory; no assembled layout is "
            "written), and report per pin the offset between A's and B's "
            "pad on the pin layer. A pin is ok when the pads overlap or are "
            "within --tol-um, misaligned otherwise, and no_partner when it "
            "exists in only one stream. See docs/cli/interface-check.md."
        ),
    )
    parser.add_argument("a", help="path to block A (GDSII or OASIS)")
    parser.add_argument("b", help="path to block B (GDSII or OASIS)")
    parser.add_argument(
        "--place",
        required=True,
        metavar="DX,DY",
        help="translation of B into A's frame in micrometres, e.g. '120.5,0'",
    )
    parser.add_argument(
        "--pins",
        required=True,
        metavar="REGEX",
        help="regex that must fully match a label string for it to be checked",
    )
    parser.add_argument(
        "--pin-layer-a",
        default=None,
        metavar="L/D",
        help="layer of A's pads (default: each label's own layer)",
    )
    parser.add_argument(
        "--pin-layer-b",
        default=None,
        metavar="L/D",
        help="layer of B's pads (default: each label's own layer)",
    )
    interface_check_cmd.add_matching_arguments(parser)
    parser.add_argument(
        "--top-a", default=None, help="top cell of A (required if several)"
    )
    parser.add_argument(
        "--top-b", default=None, help="top cell of B (required if several)"
    )
    _add_format_arg(parser)
    parser.set_defaults(func=interface_check_cmd.run)


def add_tap_distance_parser(
    subparsers: argparse._SubParsersAction,
    _add_format_arg: Callable[..., Any],
) -> None:
    """Register the ``tap-distance`` verb: latch-up / tie-spacing distance bound."""
    tap_parser = subparsers.add_parser(
        "tap-distance",
        help="assert every subject point is within a Euclidean distance of a tap",
        description=(
            "Assert that every point of a subject region (e.g. diffusion) lies "
            "within --max-distance-um (Euclidean) of a qualifying tap "
            "(e.g. a well/substrate tie), optionally per island (e.g. per well) "
            "and optionally counting only taps wired to named nets. The "
            "distance is measured with an inscribed-polygon Minkowski sum, so "
            "it errs on the safe side and reports an explicit error bound. A "
            "rule that cannot be evaluated reports status 'unsupported' "
            "(exit 4), never a pass. Runs fully headless via KLayout's native "
            "batch database API. See docs/cli/tap-distance.md."
        ),
    )
    tap_parser.add_argument("file", help="path to a GDSII or OASIS layout file")
    tap_parser.add_argument(
        "--subject",
        required=True,
        help=(
            "subject layer expression: '<layer>/<datatype>' terms joined by "
            "'+' (union), '&' (intersection), '-' (difference), left to right "
            "(e.g. '65/20 & 125/44')"
        ),
    )
    tap_parser.add_argument(
        "--taps", required=True, help="tap layer expression (same syntax as --subject)"
    )
    tap_parser.add_argument(
        "--max-distance-um",
        required=True,
        type=float,
        help=(
            "maximum allowed Euclidean subject-to-tap distance in micrometres. "
            "One limit covers the subject remaining after any --region and --island "
            "filters, including geometry in sky130 areaid.ld (81/14). "
            "No marker layer overrides it automatically"
        ),
    )
    tap_parser.add_argument(
        "--island",
        default=None,
        help=(
            "optional island-partition layer expression (e.g. a well layer): "
            "each merged polygon is checked on its own, counting only taps "
            "that touch it; an island with subject but no tap fails"
        ),
    )
    tap_parser.add_argument(
        "--tap-net",
        action="append",
        default=None,
        metavar="NET",
        help=(
            "repeatable net name; count only taps wired to one of these nets "
            "(needs --net-spec)"
        ),
    )
    tap_parser.add_argument(
        "--net-spec",
        default=None,
        help=(
            "path to a JSON connectivity spec for --tap-net: {'stackup': "
            "[{'name', 'layer', 'label_layer'}], 'vias': [{'name', 'layer', "
            "'between': [a, b]}], 'tap_connect_to': <stackup name>}"
        ),
    )
    tap_parser.add_argument(
        "--region",
        default=None,
        help=(
            "optional subject clip window as an inline JSON array of four "
            "micrometre coordinates [left, bottom, right, top]"
        ),
    )
    tap_parser.add_argument(
        "--top",
        default=None,
        help="top cell to check when the stream has more than one",
    )
    _add_format_arg(tap_parser)
    tap_parser.set_defaults(func=tap_distance_cmd.run)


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
            "exactly one polygon with one hole. Catches a gap that connectivity "
            "and width/spacing rules pass. No extraction needed; headless. "
            "See docs/cli/ring-check.md."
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
    _add_format_arg(ring_check_parser)
    ring_check_parser.set_defaults(func=ring_check_cmd.run)


def add_seam_check_parser(
    subparsers: argparse._SubParsersAction,
    _add_format_arg: Callable[..., Any],
) -> None:
    """Register the ``seam-check`` verb: tiling / rail continuity across seams."""
    seam_parser = subparsers.add_parser(
        "seam-check",
        help="check abutting-cell tiling and conductor continuity across seams",
        description=(
            "Check the seams of a layout assembled from abutting cells. "
            "--tiling asserts the named cells' placements tile with no gap "
            "or overlap; --layer with --band asserts the layer's merged "
            "shapes cover each band fully and form one connected piece. At "
            "least one assertion is required. Empty geometry is a violation, "
            "never a vacuous pass. Loop closure is `klt ring-check`'s job. "
            "Headless, purely geometric. See docs/cli/seam-check.md."
        ),
    )
    seam_parser.add_argument("file", help="path to a GDSII or OASIS layout file")
    seam_parser.add_argument(
        "--tiling",
        action="append",
        default=None,
        metavar="CELL",
        help=(
            "repeatable exact child-cell name whose placements must tile "
            "with no gap or overlap"
        ),
    )
    seam_parser.add_argument(
        "--layer",
        default=None,
        metavar="L/D",
        help="conductor layer/datatype to check inside each --band (e.g. 68/20)",
    )
    seam_parser.add_argument(
        "--band",
        action="append",
        default=None,
        metavar="x0,y0,x1,y1",
        help=(
            "repeatable band in micrometres that --layer must cover "
            "completely as one connected piece; requires --layer"
        ),
    )
    seam_parser.add_argument(
        "--top",
        default=None,
        help="top cell to check when the stream has more than one; omit for all",
    )
    _add_format_arg(seam_parser)
    seam_parser.set_defaults(func=seam_check_cmd.run)


def add_corner_matrix_parser(
    subparsers: argparse._SubParsersAction,
    _add_format_arg: Callable[..., Any],
) -> None:
    """Register the ``corner-matrix`` verb: declared-vs-observed corner grid check."""
    matrix_parser = subparsers.add_parser(
        "corner-matrix",
        help="check a klt sim request or report against a declared corner matrix",
        description=(
            "Mechanical check of a repo-committed corner matrix (process / "
            "supply_v / temperature_c / params axes plus exclude[]) against a "
            "klt sim request (conformance: missing/extra/duplicate tuples) or "
            "a klt sim report (completeness: every tuple once, simulated, "
            "finite, in limits). Reports, does not judge: the repo owns which "
            "matrix is full and any subset_reason policy. See "
            "docs/cli/corner-matrix.md."
        ),
    )
    matrix_sub = matrix_parser.add_subparsers(
        dest="corner_matrix_command", required=True
    )
    check_parser = matrix_sub.add_parser(
        "check",
        help="diff a declared matrix against a request or a report",
        description="Diff a declared corner matrix against a request or a report.",
    )
    check_parser.add_argument("matrix", help="path to the matrix JSON file")
    source = check_parser.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--request", help="klt sim request JSON to check for conformance"
    )
    source.add_argument(
        "--report", help="klt sim report JSON to check for completeness"
    )
    _add_format_arg(check_parser)
    check_parser.set_defaults(func=corner_matrix_cmd.run_check)
