"""``klt gen``, ``klt gen-compose``, ``klt layout-plan`` and ``klt draw``
argument parsers (moved out of ``parser.py`` as a pure move under #3962).
Parser registration lives here; the ``run*`` handlers stay in
:mod:`.gen_cmd`, :mod:`.gen_compose_cmd`, :mod:`.layout_plan_cmd` and
:mod:`.draw_cmd`. Parser-wide helpers are callables the caller passes in, so
this module never imports :mod:`parser` back.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any

from .. import draw_cmd, gen_cmd, gen_compose_cmd, layout_plan_cmd


def add_gen_parser(
    subparsers: argparse._SubParsersAction,
    _add_pdk_args: Callable[..., Any],
    _add_format_arg: Callable[..., Any],
) -> None:
    """Register the ``gen`` verb for running a headless PCell layout generator.

    Run a named layout generator against a JSON params object and PDK
    reference, producing a GDS/OASIS stream. See docs/cli/gen.md for full
    details.
    """
    gen_parser = subparsers.add_parser(
        "gen",
        help="generate a parametrized layout cell (headless PCell harness)",
        description=(
            "Run a named layout generator against a JSON params object and "
            "PDK reference, producing a GDS/OASIS stream plus a structured "
            "report -- see docs/design/layout-generator-spike.md section 2 "
            "for the request/response contract. Runs fully headless via "
            "KLayout's native pya.PCellDeclarationHelper -- no GUI, no Qt. "
            "PDK resolution reuses `klt pdk find`'s resolver. Note: not "
            "every generator supports every PDK family -- resolving a "
            "family a given generator has not been wired up for is an "
            "application error -- see docs/cli/gen.md's 'PDK-family "
            "support' section for the current per-generator table, and "
            "`klt gen --list` for the full set of available generators. "
            "--list-pdk-pcells/--pdk-pcell reach the resolved PDK's *own* "
            "shipped PCell library instead of a klt built-in generator."
        ),
    )
    gen_parser.add_argument(
        "generator",
        nargs="?",
        default=None,
        help="generator to run (see --list for available generators)",
    )
    # `--list`, `--list-pdk-pcells` and `--pdk-pcell` each select a different
    # mode for this one verb, so argparse rejects any pair of them itself
    # (usage error, exit 2 -- see docs/cli/gen.md's exit-code table).
    gen_mode = gen_parser.add_mutually_exclusive_group()
    gen_mode.add_argument(
        "--list",
        action="store_true",
        help="list available generators and their params, then exit",
    )
    gen_mode.add_argument(
        "--list-pdk-pcells",
        dest="list_pdk_pcells",
        action="store_true",
        help=(
            "list the PCell libraries the resolved PDK itself ships under "
            "libs.tech/klayout/python/ (with each cell's params), then exit"
        ),
    )
    gen_mode.add_argument(
        "--pdk-pcell",
        dest="pdk_pcell",
        default=None,
        metavar="LIBRARY/CELL",
        help=(
            "instantiate a PCell the resolved PDK itself ships, named "
            "'<library>/<cell>' as reported by --list-pdk-pcells, instead of "
            "a klt built-in generator"
        ),
    )
    gen_parser.add_argument(
        "--params",
        default=None,
        help=(
            "generator params as a path to a JSON file, or an inline JSON "
            "object (e.g. '{\"num\": 8}'); omit to use every param's default"
        ),
    )
    _add_pdk_args(gen_parser)
    gen_parser.add_argument(
        "--cell-name",
        dest="cell_name",
        default=None,
        help="name for the generated top cell (default: <generator>_0)",
    )
    gen_parser.add_argument(
        "-o",
        "--output",
        default=None,
        help="output GDS/OASIS path (default: <cell_name>.gds)",
    )
    _add_format_arg(gen_parser)
    gen_parser.set_defaults(func=gen_cmd.run)


def add_gen_compose_parser(
    subparsers: argparse._SubParsersAction,
    _add_format_arg: Callable[..., Any],
) -> None:
    """Register the ``gen-compose`` verb for composing generated blocks.

    Place already-generated `klt gen` blocks and/or existing library cells
    into one composed GDS/OASIS stream. See docs/cli/gen-compose.md for full
    details.
    """
    gen_compose_parser = subparsers.add_parser(
        "gen-compose",
        help="place already-generated blocks and library cells into one composed cell",
        description=(
            "Place a set of already-generated `klt gen` blocks (each block's "
            "own JSON response, read from a file path or embedded inline) "
            "and/or existing library cells (blocks[].cell -- an existing cell "
            "in a stream, named by gds_path/cell_name, with its bbox read from "
            "the stream when not declared) into "
            "one composed GDS/OASIS stream, per a request document's "
            "blocks[]/placement/connectivity[]/routing/options shape -- see "
            "docs/design/gen-composition-spike.md section 2 for the contract "
            "and docs/cli/gen-compose.md for the CLI surface. Supports "
            'placement.strategy: "row" (single left-to-right strip), "explicit" '
            '(each block at its own declared origin), "array" (one block repeated '
            "on a regular rows x cols grid, emitted as a single hierarchical "
            'instance), and "compact" (mixed-size blocks stacked into columns at '
            "spacing_um); "
            "connectivity[] is always validated, and routed when `routing` "
            "is supplied (omitting/emptying `routing` is a declare-only "
            "validate-without-drawing request, #1188). Its own response is a "
            "valid blocks[].generator_report for a further run (generator: "
            "'gen-compose', plus a ports[] promoted from pins[]), so "
            "compositions nest. A distinct top-level verb (not a "
            "`gen` sub-subcommand) -- see docs/cli/gen-compose.md's "
            "'CLI shape' note for why. Runs fully headless via KLayout's "
            "native pya -- no GUI, no Qt. Takes a request-document path (like "
            "`klt sim`/`klt lvs`), not positional block file args. "
            "`nets[].legs[].routed: true` is NOT a DRC-clean guarantee -- "
            "it means this command's own routability heuristics found no "
            "problem, not that none exists; always re-run `klt drc` on the "
            "composed output before treating it as sign-off ready, see "
            "docs/cli/gen-compose.md's 'Geometry is advisory' note."
        ),
    )
    gen_compose_parser.add_argument(
        "request", help="path to a klt gen-compose request JSON file"
    )
    _add_format_arg(gen_compose_parser)
    gen_compose_parser.set_defaults(func=gen_compose_cmd.run)


def add_layout_plan_parser(
    subparsers: argparse._SubParsersAction,
    _no_subcommand_handler: Callable[..., Any],
    _add_format_arg: Callable[..., Any],
) -> None:
    """Register the ``layout-plan`` verb with a nested ``execute`` subcommand,
    mirroring ``wave``'s grouped-verb pattern (see ``_add_wave_parser``).

    A shell wrapper over ``layout_plan_execute.execute_layout_plan_document``;
    see docs/cli/layout-plan-execute.md.
    """
    layout_plan_parser = subparsers.add_parser(
        "layout-plan",
        help="execute a netlist-driven klt.layout_plan.request/1 document",
        description=(
            "Execute a validated `klt.layout_plan.request/1` document onto "
            "`klt gen` + `klt gen-compose`, producing a generated/placed/"
            "routed GDS. Takes a request-document path. See "
            "docs/cli/layout-plan-execute.md."
        ),
    )
    layout_plan_sub = layout_plan_parser.add_subparsers(
        dest="layout_plan_command", metavar="<subcommand>"
    )
    layout_plan_parser.set_defaults(func=_no_subcommand_handler(layout_plan_parser))

    execute_parser = layout_plan_sub.add_parser(
        "execute",
        help="execute a layout-plan request into a composed GDS",
        description=(
            "Run a klt.layout_plan.request/1 document: resolve per-group "
            "params from the netlist, place, route and write the GDS. Exit "
            "3 when placed but some nets are unrouted or unmapped."
        ),
    )
    execute_parser.add_argument(
        "request", help="path to a klt.layout_plan.request/1 JSON file"
    )
    _add_format_arg(execute_parser)
    execute_parser.set_defaults(func=layout_plan_cmd.run_execute)

    check_parser = layout_plan_sub.add_parser(
        "check",
        help="verify a finished layout against its layout-plan request",
        description=(
            "Read-only: compare a finished GDS against the plan's group "
            "presence, row order/stacking/spacing/align and abutment gaps. "
            "Exit 3 on any violation. The JSON output is a `kind: generic` "
            "evidence envelope `klt signoff` accepts. See "
            "docs/cli/layout-plan-check.md."
        ),
    )
    check_parser.add_argument(
        "request", help="path to a klt.layout_plan.request/1 JSON file"
    )
    check_parser.add_argument(
        "--layout", required=True, help="path to the finished GDS/OASIS layout"
    )
    check_parser.add_argument(
        "--cell", help="top cell name (default: the layout's only top cell)"
    )
    check_parser.add_argument(
        "--tolerance-um",
        type=float,
        default=0.01,
        help="compliance tolerance in um (default: 0.01)",
    )
    _add_format_arg(check_parser)
    check_parser.set_defaults(func=layout_plan_cmd.run_check)


def add_draw_parser(
    subparsers: argparse._SubParsersAction,
    _add_format_arg: Callable[..., Any],
) -> None:
    """Register the ``draw`` verb for writing a primitive GDSII/OASIS stream.

    Write a GDSII/OASIS stream verbatim from a JSON description of polygons
    and labels. See docs/cli/draw.md for full details.
    """
    draw_parser = subparsers.add_parser(
        "draw",
        help="write a primitive GDSII/OASIS stream from a JSON shape description",
        description=(
            "Write a GDSII/OASIS stream verbatim from a JSON description of "
            "polygons and labels on explicit (layer, datatype) pairs. The "
            "deliberately-dumb write-side counterpart to the read-side verbs: "
            "no PDK awareness and no rule checking -- so a DRC flow's negative "
            "case (a known-bad fixture that must come back flagged) can be "
            "produced with klt alone, along with minimal deck-bug reproducers "
            "and layer-map sanity checks. Unlike `klt gen`, it will happily "
            "emit rule-violating geometry; every response is stamped with a "
            "loud not-design-legal warning. See docs/cli/draw.md for the "
            "request/response contract. Runs fully headless via klayout.db -- "
            "no GUI, no Qt."
        ),
    )
    draw_parser.add_argument(
        "--params",
        default=None,
        help=(
            "shape/label description as a path to a JSON file, or an inline "
            'JSON object (e.g. \'{"shapes": [{"layer": [66, 20], '
            '"rect_um": [0, 0, 1, 0.15]}]}\'); required'
        ),
    )
    draw_parser.add_argument(
        "--cell-name",
        dest="cell_name",
        default=None,
        help="name for the written top cell (default: TOP)",
    )
    draw_parser.add_argument(
        "-o",
        "--output",
        default=None,
        help="output GDS/OASIS path (default: <cell_name>.gds)",
    )
    _add_format_arg(draw_parser)
    draw_parser.set_defaults(func=draw_cmd.run)
