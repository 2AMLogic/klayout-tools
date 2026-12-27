"""``klt polygons`` command: report a layer's merged polygons as vertex lists,
serialised as text or JSON.

Output goes through the shared envelope helpers in :mod:`.output`, as with
every other ``klt`` subcommand -- see ``docs/json-contract.md``.

Exit codes (see ``docs/cli/polygons.md`` for the full table):
    0 - the report was written
    1 - failed to run (bad file, unknown --top/--layer, a malformed/degenerate
        --region, a negative --max-polygons/--max-vertices) -- returned by
        ``emit_error`` as ``output.ERROR_EXIT_CODE``
    (2 is reserved for argparse usage errors, as with every other ``klt``
    subcommand.)
"""

from __future__ import annotations

import argparse

from .._layer_spec import parse_layer_spec
from ..polygons import PolygonsError, polygons_report
from ._parsing import load_region
from .output import emit_error, emit_success, render_table


def run(args: argparse.Namespace) -> int:
    try:
        report = polygons_report(
            args.file,
            layers=_load_layers(args.layer),
            top=args.top,
            region_um=_load_region(args.region),
            max_polygons=args.max_polygons,
            max_vertices=args.max_vertices,
        )
    except PolygonsError as exc:
        return emit_error("polygons", str(exc), args.format)

    emit_success(report, args.format, _print_text)
    return 0


def _load_layers(specs: list[str] | None) -> list[tuple[int, int]] | None:
    return [
        parse_layer_spec(spec, "--layer", PolygonsError) for spec in specs or []
    ] or None


def _load_region(value: str | None) -> tuple[float, float, float, float] | None:
    """Resolve ``--region`` through the shared ``--region`` validator.

    Takes the inline JSON ``[left, bottom, right, top]`` array every
    ``--region`` flag accepts, and the comma-separated ``x0,y0,x1,y1``
    spelling ``klt inspect --window`` reads.
    """
    if value is None:
        return None
    if value.lstrip().startswith("["):
        return load_region(value, PolygonsError)
    return load_region("[" + value + "]", PolygonsError)


def _print_text(report: dict) -> None:
    print(f"file: {report['file']}")
    print(f"top: {report['top_cell']}")
    print(f"dbu_um: {report['dbu_um']}")
    if report["region_um"] is not None:
        left, bottom, right, top = report["region_um"]
        print(f"region_um: ({left},{bottom})-({right},{top})")
    layers = report["layers"]
    render_table(
        ("layer", "datatype", "merged_area_um2", "polygons", "vertices", "returned"),
        [
            (
                str(entry["layer"]),
                str(entry["datatype"]),
                str(entry["merged_area_um2"]),
                str(entry["polygon_count"]),
                str(entry["vertex_count"]),
                str(len(entry["polygons"])),
            )
            for entry in layers
        ],
        left_aligned=set(),
    )
    if report["truncated"]:
        print(
            "(output truncated at --max-polygons "
            f"{report['max_polygons']} / --max-vertices {report['max_vertices']}; "
            "see JSON counts)"
        )
