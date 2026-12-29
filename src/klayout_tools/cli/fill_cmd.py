"""``klt fill`` command: insert density fill on a PDK's fill layers, or on
the layers a rules file maps, and serialise the result as text or JSON
(shared envelope, ``docs/json-contract.md``).

Exit codes (see ``docs/cli/fill.md``):
    0 - fill written (``target_reached`` may still be false; see the report)
    1 - failed to run (bad file/pdk/layers/boundary, unmapped layer, a
        malformed or incomplete --rules file, --pdk flags mixed with
        --rules, an --output whose name selects Magic output, ...)
(2 is reserved for argparse usage errors.)
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable

from ..fill import DEFAULT_FILL_SIZE_UM, FillError, run_fill
from ..fill_rules import run_fill_rules
from ._parsing import load_json_path_or_inline, load_region, parse_layer_pairs
from .output import emit_error, emit_success, render_table

EXIT_OK = 0

#: What the rules file replaces. With ``--rules`` each of these would apply
#: to every layer, where the file gives each layer its own.
_PDK_ONLY = {
    "--pdk": "pdk",
    "--spacing": "spacing",
    "--fill-size": "fill_size",
    "--fill-gap": "fill_gap",
    "--target-density": "target_density",
}


def run(args: argparse.Namespace) -> int:
    try:
        report = _run_rules(args) if args.rules is not None else _run_pdk(args)
    except FillError as exc:
        return emit_error("fill", str(exc), args.format, carried=(args.output,))

    emit_success(report, args.format, _print_text)
    return EXIT_OK


def _run_pdk(args: argparse.Namespace) -> dict:
    """The built-in path: ``--pdk`` with its layer table and global values."""
    if args.pdk is None:
        raise FillError(
            "--pdk is required without --rules (supported: sky130, gf180mcu)"
        )
    if args.layers is None:
        raise FillError("--layers is required with --pdk")
    return run_fill(
        args.file,
        args.pdk,
        _load_layers(args.layers),
        args.output,
        boundary=args.boundary,
        extent_um=_load_extent(args.extent),
        exclude_um=_load_exclude(args.exclude),
        spacing_um=args.spacing,
        target_density=args.target_density,
        window_um=args.window,
        fill_size_um=DEFAULT_FILL_SIZE_UM if args.fill_size is None else args.fill_size,
        fill_gap_um=args.fill_gap,
        top=args.top,
    )


def _run_rules(args: argparse.Namespace) -> dict:
    """The any-process path: ``--rules`` carries the layer map and each
    layer's own values."""
    mixed = [
        flag for flag, attr in _PDK_ONLY.items() if getattr(args, attr) is not None
    ]
    if mixed:
        raise FillError(
            f"--rules does not take {', '.join(mixed)}: the rules file carries "
            "the layer map and each layer's spacing, fill size, gap and "
            "density limits"
        )
    layers = None if args.layers is None else _load_layers(args.layers)
    return run_fill_rules(
        args.file,
        args.rules,
        args.output,
        layers,
        boundary=args.boundary,
        extent_um=_load_extent(args.extent),
        exclude_um=_load_exclude(args.exclude),
        window_um=args.window,
        top=args.top,
    )


def _load_layers(value: str) -> list[tuple[int, int]]:
    return parse_layer_pairs(
        load_json_path_or_inline(
            value,
            "--layers",
            FillError,
            inline_hint="an inline JSON array of [layer, datatype] pairs",
        ),
        "--layers",
        FillError,
    )


def _load_extent(value: str | None):
    if value is None:
        return None
    if value.lstrip().startswith("["):
        return load_region(value, FillError, "--extent")
    return load_region("[" + value + "]", FillError, "--extent")


def _load_exclude(value: str | None):
    if value is None:
        return None
    data = load_json_path_or_inline(
        value, "--exclude", FillError, inline_hint="an inline JSON array of boxes"
    )
    return [load_region(json.dumps(box), FillError, "--exclude entry") for box in data]


def _print_text(report: dict) -> None:
    print(f"file: {report['file']}")
    print(f"output: {report['output']}")
    if report["pdk"] is None:
        print(f"rules: {report['rules']}")
    else:
        print(f"pdk: {report['pdk']}")
        print(f"spacing_um: {report['spacing_um']}")
    print(f"top_cell: {report['top_cell']}")
    print(f"window_um: {report['window_um']}")
    _print_levels(report["layers"])
    for index, pattern in enumerate(report.get("patterns", ())):
        pitch = ", ".join(str(value) for value in pattern["pitch_um"])
        print(
            f"pattern {index}: pitch_um=[{pitch}] "
            f"placements={pattern['placement_count']}"
        )
        _print_levels(pattern["levels"], f"pattern {index} ")


def _print_levels(entries: list[dict], prefix: str = "") -> None:
    """The per-layer table, then one ``miss`` line per window missed."""
    rows: list[tuple[str, ...]] = [
        (
            str(e["layer"]),
            *_fill_columns(e),
            f"{e['density_before']['mean']:.4f}",
            f"{e['density_after']['mean']:.4f}",
            str(e["target_reached"]),
        )
        for e in entries
    ]
    render_table(
        ("Layer", "Fill", "Shapes", "Mean before", "Mean after", "Target reached"),
        rows,
        left_aligned={0, 1, 5},
    )
    for e in entries:
        for miss in e.get("misses", ()):
            window = miss["window_um"]
            # A ``layers`` entry's miss names the window and step it was
            # judged in; a pattern level is always judged over --window.
            applied = (
                f" window={miss['applied_window_um']} step={miss['applied_step_um']}"
                if "applied_window_um" in miss
                else ""
            )
            print(
                f"miss: {prefix}{e['layer']} [{window['left']}, {window['bottom']}, "
                f"{window['right']}, {window['top']}] {miss['missed']} "
                f"density_after={miss['density_after']}{applied}"
            )


def _fill_columns(entry: dict) -> tuple[str, str]:
    """PDK and single-destination rules show the total. Split rules also
    show the count for each destination in the order the rule lists them."""
    destinations = entry["fill_layer"]
    total = str(entry["fill_shape_count"])
    if isinstance(destinations, str):
        return destinations, total
    counts = ", ".join(str(entry["fill_counts"][layer]) for layer in destinations)
    return ", ".join(destinations), f"{total} ({counts})"


def add_parser(
    subparsers: argparse._SubParsersAction,
    add_format_arg: Callable[[argparse.ArgumentParser], None],
) -> None:
    """Register the ``fill`` verb: density fill on a PDK's fill layers."""
    p = subparsers.add_parser(
        "fill",
        help="insert density fill shapes on a PDK's fill layers",
        description=(
            "Add fill squares on the PDK fill layer that maps to each named "
            "drawing layer, inside a prBoundary or --extent, keeping --spacing "
            "from drawn shapes and out of --exclude boxes; or, with --rules, "
            "add fill rectangles on the layers a rules file maps. Writes a new "
            "layout (-o); the input is never modified. NOT a sign-off density "
            "check: sign-off is the PDK's own density deck. See "
            "docs/cli/fill.md."
        ),
    )
    p.add_argument("file", help="path to a GDSII or OASIS layout file")
    p.add_argument(
        "--pdk",
        default=None,
        choices=("sky130", "gf180mcu"),
        help="PDK whose fill layer table to use (required unless --rules is given)",
    )
    p.add_argument(
        "--layers",
        default=None,
        help=(
            "drawing layers to fill: JSON file or inline [[layer, datatype], ...] "
            "(required with --pdk; with --rules, a subset of its layers)"
        ),
    )
    p.add_argument(
        "--rules",
        default=None,
        help=(
            "fill rules JSON file for any process, in place of --pdk: per "
            "drawing layer one or two fill destinations, spacing, fill size and "
            "gap, alignment grid, keep-out layers and density limits with their "
            "own windows, exempt layers and a summed minimum, and patterns of "
            "shapes on several fill layers placed as one tile "
            "(docs/cli/fill.md)"
        ),
    )
    p.add_argument(
        "--boundary",
        default=None,
        choices=("prBoundary",),
        help="fill inside the drawn prBoundary (235/4) of the top cell",
    )
    p.add_argument(
        "--extent",
        default=None,
        help="explicit fill extent 'x0,y0,x1,y1' (or JSON array) in micrometres",
    )
    p.add_argument(
        "--exclude",
        default=None,
        help="exclusion boxes: JSON file or inline [[x0,y0,x1,y1], ...] (um)",
    )
    p.add_argument(
        "--spacing",
        type=float,
        default=None,
        help="fill-to-drawing spacing in um (required; no cited PDK default)",
    )
    p.add_argument(
        "--target-density",
        type=float,
        default=None,
        help="stop filling each window at this density (0-1); default fill all",
    )
    p.add_argument(
        "--window",
        type=float,
        default=100.0,
        help=(
            "density window in um (default 100); with --rules, the window of "
            "every limit the file does not give its own"
        ),
    )
    p.add_argument(
        "--fill-size",
        type=float,
        default=None,
        help="fill square edge in um (default 1)",
    )
    p.add_argument(
        "--fill-gap",
        type=float,
        default=None,
        help="gap between fill squares in um (default: --spacing)",
    )
    p.add_argument("--top", default=None, help="top cell when the stream has several")
    p.add_argument("-o", "--output", required=True, help="output layout path")
    add_format_arg(p)
    p.set_defaults(func=run)
