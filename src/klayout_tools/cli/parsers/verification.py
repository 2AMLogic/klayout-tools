"""Argument registration for ``equiv``, ``formal``, ``clip``, and ``render``."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any

from ...equiv import SUPPORTED_SIM_BACKENDS
from ...render import DEFAULT_HEIGHT, DEFAULT_WIDTH
from .. import clip_cmd, equiv_cmd, formal_cmd, render_cmd


def add_equiv_parser(
    subparsers: argparse._SubParsersAction,
    _add_format_arg: Callable[..., Any],
) -> None:
    """Register the ``equiv`` verb for proving combinational equivalence.

    Prove or refute combinational equivalence between two netlists via Yosys.
    See docs/cli/equiv.md for full details.
    """
    equiv_parser = subparsers.add_parser(
        "equiv",
        help="prove/refute combinational equivalence of two RTL/gate netlists (Yosys)",
        description=(
            "Prove or refute combinational equivalence between two RTL/"
            "gate-level netlists ('gold' and 'gate') via Yosys's built-in "
            "miter/SAT equivalence-checking flow -- Phase 0 of the formal-"
            "equivalence epic #707, the correctness loop-closer #704 (RTL "
            "synthesis) and #700 (place-and-route) both depend on. On a "
            "refutation, the concrete counterexample vector is independently "
            "re-run through both netlists via iverilog/vvp to confirm the "
            "divergence, not just trusted from the solver. A solver/process "
            "timeout is reported `inconclusive`, never `equivalent`. "
            "Combinational designs only in this MVP -- a design containing "
            "flip-flops, latches, or memories is a clear scope error (exit "
            "1), not a silently-wrong verdict. Takes a request-document "
            "path (like `klt lvs`/`klt sim`/`klt synthesize`), not "
            "positional RTL file args -- see docs/cli/equiv.md."
        ),
    )
    equiv_parser.add_argument(
        "request",
        help=(
            "klt equiv request: a path to a JSON file, '-' to read the "
            "request from stdin, or an inline JSON object string"
        ),
    )
    equiv_parser.add_argument(
        "--timeout-s",
        dest="timeout_s",
        type=float,
        default=None,
        help=(
            "overall wall-clock timeout in seconds for the Yosys proof "
            "(default: 60, or the request's own `timeout_s` field); "
            "overrides the request field when given. A run that does not "
            "finish within this budget is reported `inconclusive`, never "
            "`equivalent` -- see docs/cli/equiv.md."
        ),
    )
    equiv_parser.add_argument(
        "--sim-backend",
        dest="sim_backend",
        choices=SUPPORTED_SIM_BACKENDS,
        default=None,
        help=(
            "simulator used to replay a counterexample vector/trace "
            "(default: iverilog, or the request's own `sim_backend` field); "
            "overrides the request field when given. `verilator` compiles "
            "the replay via `verilator --binary` instead of interpreting it "
            "-- much faster on long vectors, but `iverilog` stays the "
            "canonical backend for evidence. `both` runs both and requires "
            "them to agree: a disagreement is reported as an error-severity "
            "`sim_backend_disagreement` diagnostic and `inconclusive`, never "
            "silently resolved in favour of one backend. See "
            "docs/cli/equiv.md."
        ),
    )
    equiv_parser.add_argument(
        "--resume",
        action="store_true",
        default=False,
        help=(
            "resume from committed stage artifacts under .klt/equiv/ (issue "
            "#2280): a completed stage 1 whose stage1.commit.json record "
            "fingerprint-matches this request and whose committed log "
            "corroborates it is reused instead of re-run (an `all_proven` "
            "record yields the final verdict without re-running Yosys; an "
            "`unproven_cells` record re-enters at stage 2); anything else "
            "re-runs from stage 1. The `yosys` (combinational) engine is a "
            "single stage, so the flag is accepted and re-runs its one "
            "stage -- kept uniform so an agent fleet can use one retry "
            "command regardless of engine. See docs/cli/equiv.md, "
            "'Resumable runs', and docs/guides/remote-evidence-runs.md."
        ),
    )
    # `request` (positional) stays required alongside --check, exactly as
    # the #2224 flow verbs' own --check does: an equiv report echoes outputs
    # and provenance hashes, not the request document, so the request
    # supplies the inputs to re-hash (cheap mode) or re-run (full mode)
    # against. Registered inline rather than via _add_flow_verify_args
    # because that shared helper's help text names a deck hash `klt equiv`
    # never records (`provenance.deck` is always null -- no deck exists).
    equiv_parser.add_argument(
        "--check",
        default=None,
        metavar="REPORT",
        help=(
            "verify a previously committed 'klt equiv --format json' "
            "report (REPORT) instead of running a fresh proof, against the "
            "request given positionally (issues #2224 + #2280). Cheap mode (default):"
            " re-hash the request's gold/gate sources and liberty/blackbox files"
            " and compare REPORT's recorded provenance.input.content_hash/"
            "aux_content_hash -- no Yosys run. Combine with --rerun for full mode."
            " Exits 0 if still consistent, 3 if drifted, 4 if the elaboration"
            " could not be redone -- see docs/cli/equiv.md, '--check / --rerun'"
        ),
    )
    equiv_parser.add_argument(
        "--rerun",
        action="store_true",
        help=(
            "full mode for --check (issues #2224 + #2280): re-run the proof "
            "the positional request declares and diff verdict-bearing "
            "fields against the committed report, excluding "
            "provenance.klt_version/klayout_version/pdk.version, "
            "engine_version, and run-scoped bookkeeping (elapsed_s, the "
            "resume block; see docs/cli/equiv.md, '--check / --rerun'). "
            "Requires --check; a clean error (exit 1) otherwise"
        ),
    )
    _add_format_arg(equiv_parser)
    equiv_parser.set_defaults(func=equiv_cmd.run)


def add_formal_parser(
    subparsers: argparse._SubParsersAction,
    _add_format_arg: Callable[..., Any],
) -> None:
    """Register the ``formal`` verb for bounded/inductive property checking.

    Check a design's assert/cover properties via SymbiYosys. See
    docs/cli/formal.md for full details.
    """
    formal_parser = subparsers.add_parser(
        "formal",
        help="check assert/cover properties of RTL or a mapped netlist (SymbiYosys)",
        description=(
            "Formal property checking via SymbiYosys: bounded model checking "
            "(`bmc`), k-induction (`prove`) or cover reachability (`cover`) "
            "of an RTL design or a `klt synthesize` netlist (`netlist_path`, "
            "with a `liberty` supplying cell models). Generates the .sby "
            "itself, copying inputs in so a WASI-sandboxed Yosys works. "
            "`fail` carries a VCD counterexample trace; a timeout is "
            "`unknown`, never `pass`. See docs/cli/formal.md."
        ),
    )
    formal_parser.add_argument(
        "request",
        help=(
            "klt formal request: a path to a JSON file, '-' to read the "
            "request from stdin, or an inline JSON object string"
        ),
    )
    formal_parser.add_argument(
        "--timeout-s",
        dest="timeout_s",
        type=float,
        default=None,
        help=(
            "overall wall-clock timeout in seconds (default: 120, or the "
            "request's own `timeout_s`); overrides the request field. A run "
            "that does not finish is `unknown`, never `pass`"
        ),
    )
    _add_format_arg(formal_parser)
    formal_parser.set_defaults(func=formal_cmd.run)


def add_clip_parser(
    subparsers: argparse._SubParsersAction,
    _add_format_arg: Callable[..., Any],
) -> None:
    """Register the ``clip`` verb: write a bbox region or a named cell's
    subtree out as its own stream.
    """
    clip_parser = subparsers.add_parser(
        "clip",
        help="write a bbox region or a named cell's subtree out as its own stream",
        description=(
            "Write a subset of a GDSII or OASIS layout file back out as its "
            "own top-cell stream: either a micrometre bounding-box region "
            "(--region, flattened per layer) or a named cell's full subtree "
            "(--cell, via kdb.Cell.copy_tree -- hierarchy preserved). Useful "
            "for handing a single device or region to an external tool (EM "
            "extraction, third-party meshing) or isolating it for review."
        ),
    )
    clip_parser.add_argument("file", help="path to a GDSII or OASIS layout file")
    clip_mode = clip_parser.add_mutually_exclusive_group(required=True)
    clip_mode.add_argument(
        "--region",
        default=None,
        help=(
            "bbox region to clip out, as an inline JSON array of four "
            "micrometre coordinates [left, bottom, right, top] (e.g. "
            "'[0, 0, 100, 100]') -- the same shape `klt ring-check`/`klt "
            "components` accept for their own --region. Every layer of the "
            "resolved top cell (see --top) is flattened and intersected "
            "with this window; mutually exclusive with --cell."
        ),
    )
    clip_mode.add_argument(
        "--cell",
        default=None,
        help=(
            "name of a cell anywhere in the stream (top-level or nested) "
            "whose full subtree is copied verbatim into the output's fresh "
            "top cell of the same name; mutually exclusive with --region"
        ),
    )
    clip_parser.add_argument(
        "--top",
        default=None,
        help=(
            "top cell to clip --region against when the stream has more "
            "than one; omit to require exactly one top cell. Ignored (and "
            "should be left unset) with --cell."
        ),
    )
    clip_parser.add_argument(
        "-o",
        "--output",
        required=True,
        help="output GDS/OASIS path for the clipped/extracted stream",
    )
    _add_format_arg(clip_parser)
    clip_parser.set_defaults(func=clip_cmd.run)


def add_render_parser(
    subparsers: argparse._SubParsersAction,
    _add_format_arg: Callable[..., Any],
) -> None:
    """Register the ``render`` verb: render per-layer PNG images from a
    GDSII/OASIS stream.
    """
    render_parser = subparsers.add_parser(
        "render",
        help="render per-layer PNG images from a GDSII/OASIS stream",
        description=(
            "Render one PNG per non-empty layer of a GDSII or OASIS layout "
            "file, built on the same layer enumeration as `klt layers`. "
            "Runs fully headless via KLayout's offscreen LayoutView -- no "
            "GUI, no Qt, no X server."
        ),
    )
    render_parser.add_argument("file", help="path to a GDSII or OASIS layout file")
    render_parser.add_argument(
        "-o",
        "--output",
        default=None,
        help=(
            "output directory for the rendered PNGs "
            "(default: a `renders/` subdirectory next to <file>, e.g. "
            "`<block>/output/renders/` for a file at `<block>/output/<name>.gds`)"
        ),
    )
    render_parser.add_argument(
        "--width",
        type=int,
        default=DEFAULT_WIDTH,
        help=f"image width in pixels (default: {DEFAULT_WIDTH})",
    )
    render_parser.add_argument(
        "--height",
        type=int,
        default=DEFAULT_HEIGHT,
        help=f"image height in pixels (default: {DEFAULT_HEIGHT})",
    )
    render_parser.add_argument(
        "--background",
        default="#ffffff",
        help="canvas color as #rrggbb/#rgb hex (default: #ffffff)",
    )
    render_parser.add_argument(
        "--top",
        default=None,
        help="top cell to render when the stream has more than one; omit to render all",
    )
    render_parser.add_argument(
        "--layers",
        default=None,
        help=(
            "layer set to restrict rendering to: a path to a JSON file, or "
            "an inline JSON array, of [layer, datatype] pairs (e.g. "
            "'[[67, 20], [66, 44]]'); omit to render every non-empty layer "
            "(today's default, unchanged). Not validated by argparse -- a "
            "malformed value exits 1 with a clean error rather than "
            "argparse's usage-error exit 2."
        ),
    )
    render_parser.add_argument(
        "--bbox",
        default=None,
        help=(
            "physical crop window as four comma-separated micrometre "
            "coordinates 'xmin,ymin,xmax,ymax' (e.g. '0,0,50,50'); omit to "
            "fit the whole layout (today's default, unchanged). The "
            "physical aspect ratio is preserved -- the viewport is padded, "
            "not stretched, to match --width/--height."
        ),
    )
    render_cmd.add_view_arguments(render_parser)
    _add_format_arg(render_parser)
    render_parser.set_defaults(func=render_cmd.run)
