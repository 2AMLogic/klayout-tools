"""``klt render`` command: serialise the render report as text or JSON."""

import argparse
import re

from ..render import OVERSAMPLING_VALUES, RenderError, render_report
from ..render_preset import PRESET_DECKS, PRESETS
from ._parsing import load_json_path_or_inline, parse_layer_pairs
from .output import emit_error, emit_success


def run(args: argparse.Namespace) -> int:
    try:
        layers = _load_layers(args.layers)
        bbox = _load_bbox(args.bbox)
        exclude_cells = _load_exclude_cells(getattr(args, "exclude_cells", None))
        exclude_datatypes = _load_exclude_datatypes(
            getattr(args, "exclude_datatypes", None)
        )
        report = render_report(
            args.file,
            output_dir=args.output,
            width=args.width,
            height=args.height,
            background=args.background,
            top=args.top,
            layers=layers,
            bbox=bbox,
            labels=getattr(args, "labels", True),
            fit=getattr(args, "fit", "layout"),
            oversampling=getattr(args, "oversampling", 1),
            margin_um=getattr(args, "margin_um", 0.0),
            lyp=getattr(args, "lyp", None),
            overview_only=getattr(args, "overview_only", False),
            preset=getattr(args, "preset", None),
            pdk=getattr(args, "pdk", None),
            exclude_cells=exclude_cells,
            exclude_datatypes=exclude_datatypes,
        )
    except RenderError as exc:
        return emit_error("render", str(exc), args.format)

    emit_success(report, args.format, _print_text)
    return 0


def add_view_arguments(render_parser: argparse.ArgumentParser) -> None:
    """Register ``--labels``, ``--no-labels`` and ``--fit`` (issue #8729),
    ``--oversampling`` and ``--margin-um`` (issue #9382), ``--lyp`` and
    ``--overview-only`` (issue #9380), ``--preset`` and ``--pdk`` (issue
    #9383), and ``--exclude-cells`` and ``--exclude-datatypes`` (issue
    #9381)."""
    # Two plain flags rather than argparse.BooleanOptionalAction, whose help
    # rendering differs across Python versions (the CLI help snapshots).
    render_parser.add_argument(
        "--labels",
        dest="labels",
        action="store_true",
        default=True,
        help="draw text labels (the default, unchanged)",
    )
    render_parser.add_argument(
        "--no-labels",
        dest="labels",
        action="store_false",
        help=(
            "hide text labels so pad and cell names cannot overprint each "
            "other or spill past the die outline; display only, layer "
            "counts are unaffected"
        ),
    )
    render_parser.add_argument(
        "--fit",
        choices=("layout", "geometry"),
        default="layout",
        help=(
            "viewport when --bbox is omitted: 'layout' (default, unchanged) "
            "fits KLayout's whole-layout extent, which includes every text "
            "anchor; 'geometry' fits only the shapes that are not text, "
            "padded to --width/--height's aspect ratio. Ignored with --bbox"
        ),
    )
    render_parser.add_argument(
        "--oversampling",
        type=int,
        choices=OVERSAMPLING_VALUES,
        default=1,
        help=(
            "supersampling factor for each output pixel, 1-4 (default: 1, "
            "unchanged). The image stays --width x --height; higher values "
            "average more samples per pixel, so sub-micron routes and "
            "sealrings stay legible on a full-die render, at a run-time cost"
        ),
    )
    render_parser.add_argument(
        "--margin-um",
        type=float,
        default=0.0,
        help=(
            "micrometres of empty frame added on all four sides of the "
            "fitted or --bbox viewport before it is padded to "
            "--width/--height's aspect ratio (default: 0, unchanged; must "
            "be >= 0)"
        ),
    )
    render_parser.add_argument(
        "--lyp",
        default=None,
        help=(
            "KLayout .lyp layer-properties file whose fill/frame colors, draw "
            "order, stipple, transparency and visibility are applied to the "
            "render; layers it does not cover use KLayout defaults. A layer "
            "the file hides (itself or through a hidden group) is left out of "
            "the overview and gets no per-layer PNG, even when --layers "
            "selects it. Not validated by argparse -- a missing or malformed "
            "file exits 1 with a clean error and leaves earlier images alone"
        ),
    )
    render_parser.add_argument(
        "--overview-only",
        action="store_true",
        help=(
            "write only the composite overview.png and skip every per-layer "
            "PNG (default: off, unchanged); the report still lists every "
            "layer with rendered: false, and stale per-layer PNGs from an "
            "earlier render into the same directory are removed"
        ),
    )
    render_parser.add_argument(
        "--preset",
        dest="preset",
        default=None,
        choices=PRESETS,
        help=(
            "built-in layer-properties palette for the deck named by --pdk, "
            "loaded like --lyp from a file shipped with klt: 'showcase' "
            "gives a distinct I/O padring, core substrate and metal stack "
            "with the deck's marker layers hidden. Requires --pdk and cannot "
            "be combined with --lyp (either exits 1 with a clean error); an "
            "unknown value is a usage error"
        ),
    )
    render_parser.add_argument(
        "--pdk",
        dest="pdk",
        default=None,
        choices=PRESET_DECKS,
        help=(
            "open-PDK deck whose built-in --preset palette is drawn: sky130, "
            "gf180mcu or ihp-sg13g2. Display only (the stream is never "
            "checked against the deck), and only valid together with --preset"
        ),
    )
    render_parser.add_argument(
        "--exclude-cells",
        action="append",
        metavar="GLOB",
        default=None,
        help=(
            "cell-name glob (fnmatch, case-sensitive; repeatable) whose "
            "cells are dropped from the in-memory copy before rendering, "
            "with every instance of them and every cell reachable only "
            "through them. The file on disk is never written and layers[] "
            "keeps the on-disk shape counts. Omit to render every cell "
            "(default, unchanged). Not validated by argparse -- a blank "
            "glob, or one matching the --top cell or every top cell, exits "
            "1 with a clean error"
        ),
    )
    render_parser.add_argument(
        "--exclude-datatypes",
        action="append",
        metavar="INT[,INT...]",
        default=None,
        help=(
            "datatype whose shapes (any layer, all cells) are cleared from "
            "the in-memory copy before rendering; repeatable, and each "
            "value may be a comma-separated list (e.g. 4,5). The file on "
            "disk is never written and layers[] keeps the on-disk shape "
            "counts. Not validated by argparse -- a non-integer or negative "
            "value exits 1 with a clean error"
        ),
    )


def _load_layers(value: str | None) -> list[tuple[int, int]] | None:
    """Resolve an optional ``--layers`` value into ``(layer, datatype)`` pairs,
    or ``None`` when the flag was omitted (renders every layer, unchanged).

    ``value`` is a path to a JSON file or an inline JSON string, each holding
    a JSON array of two-element ``[layer, datatype]`` arrays, e.g.
    ``[[33, 0], [66, 44]]`` -- the same "path-or-inline-JSON array of
    [layer, datatype] pairs" convention ``klt ring-check --layers`` /
    ``klt precheck --allowed-layers`` use.
    """
    if value is None:
        return None

    data = load_json_path_or_inline(
        value,
        "--layers",
        RenderError,
        inline_hint="an inline JSON array of [layer, datatype] pairs",
    )
    return parse_layer_pairs(data, "--layers", RenderError)


def _load_bbox(value: str | None) -> tuple[float, float, float, float] | None:
    """Resolve an optional ``--bbox`` value into a micrometre
    ``(left, bottom, right, top)`` crop window, or ``None`` when omitted
    (renders the whole layout, unchanged).

    ``value`` is a comma-separated ``xmin,ymin,xmax,ymax`` string in
    micrometres (e.g. ``"0,0,10,10"``), matching the comma-separated
    convention ``klt extract --pins`` already uses for a flat list value.
    """
    if value is None:
        return None

    parts = value.split(",")
    if len(parts) != 4:
        raise RenderError(
            "--bbox must be four comma-separated numbers "
            f"'xmin,ymin,xmax,ymax' in micrometres, got {value!r}"
        )

    try:
        xmin, ymin, xmax, ymax = (float(part.strip()) for part in parts)
    except ValueError as exc:
        raise RenderError(
            "--bbox must be four comma-separated numbers "
            f"'xmin,ymin,xmax,ymax' in micrometres, got {value!r}: {exc}"
        ) from exc

    if xmax <= xmin or ymax <= ymin:
        raise RenderError(
            "--bbox must have xmax > xmin and ymax > ymin, got "
            f"({xmin}, {ymin}, {xmax}, {ymax})"
        )

    return (xmin, ymin, xmax, ymax)


def _load_exclude_cells(values: list[str] | None) -> list[str]:
    """Resolve the repeatable ``--exclude-cells`` values into cell-name
    globs, in the order given and without verbatim repeats; ``[]`` when the
    flag was omitted (renders every cell, unchanged)."""
    globs: list[str] = []
    for value in values or []:
        if not value.strip():
            raise RenderError(
                "--exclude-cells entries must be non-empty cell-name globs, "
                f"got {value!r}"
            )
        if value not in globs:
            globs.append(value)
    return globs


def _load_exclude_datatypes(values: list[str] | None) -> list[int]:
    """Resolve the repeatable ``--exclude-datatypes`` values into datatypes
    -- each value one non-negative integer or a comma-separated list of
    them -- in the order given and without repeats; ``[]`` when the flag
    was omitted (renders every datatype, unchanged)."""
    datatypes: list[int] = []
    for value in values or []:
        for token in value.split(","):
            token = token.strip()
            if not re.fullmatch(r"[0-9]+", token):
                raise RenderError(
                    "--exclude-datatypes entries must be non-negative integers, "
                    f"got {token!r} (e.g. --exclude-datatypes 4,5)"
                )
            if int(token) not in datatypes:
                datatypes.append(int(token))
    return datatypes


def _print_exclusions(report: dict) -> None:
    """The ``exclude_cells:`` and ``exclude_datatypes:`` lines, each only
    when its flag was given (comma-separated, in the order echoed)."""
    if report["exclude_cells"]:
        print(f"exclude_cells: {','.join(report['exclude_cells'])}")
    if report["exclude_datatypes"]:
        joined = ",".join(str(d) for d in report["exclude_datatypes"])
        print(f"exclude_datatypes: {joined}")


def _print_text(report: dict) -> None:
    print(f"file: {report['file']}")
    print(f"output_dir: {report['output_dir']}")
    print(f"size: {report['width']}x{report['height']}")
    print(f"background: {report['background']}")
    print(f"overview: {report['overview']}")
    print(f"layers: {report['layer_count']}")
    print(f"rendered: {report['rendered_count']}")
    if report["requested_layers"] is not None:
        requested = "+".join(
            f"{layer}/{datatype}" for layer, datatype in report["requested_layers"]
        )
        print(f"requested_layers: {requested}")
    if report["requested_bbox"] is not None:
        b = report["requested_bbox"]
        print(f"requested_bbox: ({b['left']},{b['bottom']})-({b['right']},{b['top']})")
    if report["preset"] is not None:
        print(f"preset: {report['preset']}")
        print(f"pdk: {report['pdk']}")
    if not report["labels"] or report["fit"] != "layout":
        print(f"labels: {'on' if report['labels'] else 'off'}")
        print(f"fit: {report['fit']}")
    if report["oversampling"] != 1:
        print(f"oversampling: {report['oversampling']}")
    if report["margin_um"] > 0:
        print(f"margin_um: {report['margin_um']}")
    _print_exclusions(report)
    extent = report["actual_extent"]
    print(
        f"actual_extent: ({extent['left']},{extent['bottom']})-"
        f"({extent['right']},{extent['top']})"
    )

    layers = report["layers"]
    if not layers:
        return

    rows = [
        (
            str(entry["layer"]),
            str(entry["datatype"]),
            entry["name"] if entry["name"] is not None else "-",
            str(entry["shapes"]),
            "yes" if entry["annotation"] else "-",
            entry["path"] if entry["path"] is not None else "-",
        )
        for entry in layers
    ]
    headers = ("layer", "datatype", "name", "shapes", "annotation", "path")
    widths = [
        max(len(headers[col]), max(len(row[col]) for row in rows))
        for col in range(len(headers))
    ]

    def fmt(row: tuple[str, ...]) -> str:
        # layer/datatype/shapes/annotation right-aligned (numeric-ish),
        # name/path left-aligned.
        return "  ".join(
            row[col].ljust(widths[col])
            if col in (2, 5)
            else row[col].rjust(widths[col])
            for col in range(len(headers))
        )

    print()
    print(fmt(headers))
    print("  ".join("-" * widths[col] for col in range(len(headers))))
    for row in rows:
        print(fmt(row))
