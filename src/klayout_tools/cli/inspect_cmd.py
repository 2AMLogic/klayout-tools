"""``klt inspect`` command: list a stream's shapes, text labels and instance
placements, serialised as text or JSON.

Output goes through the shared envelope helpers in :mod:`.output`, as with
every other ``klt`` subcommand -- see ``docs/json-contract.md``.

Exit codes (see ``docs/cli/inspect.md`` for the full table):
    0 - the report was written
    1 - failed to run (bad file, unknown --top/--cell, a --layer the stream
        does not carry, a malformed/degenerate --window, a negative
        --max-items) -- returned by ``emit_error`` as ``output.ERROR_EXIT_CODE``
    (2 is reserved for argparse usage errors, including giving both of
    --top/--cell -- as with every other ``klt`` subcommand.)
"""

from __future__ import annotations

import argparse

from .._layer_spec import parse_layer_spec
from .._region_box import load_region
from ..stream_inspect import InspectError, inspect_report
from .output import emit_error, emit_success, render_table

_KINDS = ("shapes", "labels", "instances")


def run(args: argparse.Namespace) -> int:
    try:
        report = inspect_report(
            args.file,
            top=args.top,
            cell=args.cell,
            layers=_load_layers(args.layer),
            window_um=_load_window(args.window),
            flattened=args.flattened,
            max_items=args.max_items,
            **_selected_kinds(args),
        )
    except InspectError as exc:
        return emit_error("inspect", str(exc), args.format)

    emit_success(report, args.format, _print_text)
    return 0


def _selected_kinds(args: argparse.Namespace) -> dict[str, bool]:
    """``--shapes``/``--labels``/``--instances`` as booleans; when none is
    given all three arrays are reported."""
    wanted = {kind: bool(getattr(args, kind)) for kind in _KINDS}
    return wanted if any(wanted.values()) else dict.fromkeys(_KINDS, True)


def _load_layers(specs: list[str] | None) -> list[tuple[int, int]] | None:
    return [
        parse_layer_spec(spec, "--layer", InspectError) for spec in specs or []
    ] or None


def _load_window(value: str | None) -> tuple[float, float, float, float] | None:
    """Resolve ``--window`` through the shared ``--region`` validator.

    Takes the documented ``x0,y0,x1,y1`` spelling and the inline JSON
    ``[left, bottom, right, top]`` array every ``--region`` flag already
    accepts -- the same two spellings ``klt fill --extent`` reads.
    """
    if value is None:
        return None
    if value.lstrip().startswith("["):
        return load_region(value, InspectError, "--window")
    return load_region("[" + value + "]", InspectError, "--window")


def _print_text(report: dict) -> None:
    print(f"file: {report['file']}")
    print(f"cell: {report['cell']}")
    print(f"flattened: {'yes' if report['flattened'] else 'no'}")
    print(f"dbu_um: {report['dbu_um']}")
    if report["layers"] is not None:
        pairs = ", ".join(f"{layer}/{datatype}" for layer, datatype in report["layers"])
        print(f"layers: {pairs}")
    if report["window_um"] is not None:
        print(f"window_um: {_fmt_pair(report['window_um'])}")
    for kind, count in (
        ("shapes", "shape_count"),
        ("labels", "label_count"),
        ("instances", "instance_count"),
    ):
        if count in report:
            print(f"{kind}: {report[count]}")
    if report["truncated"]:
        print(
            f"(output truncated at --max-items {report['max_items']}; see JSON counts)"
        )
    _print_shapes(report.get("shapes"))
    _print_labels(report.get("labels"))
    _print_instances(report.get("instances"))


def _print_shapes(shapes: list[dict] | None) -> None:
    if not shapes:
        return
    render_table(
        ("layer", "datatype", "bbox_um"),
        [
            (
                str(entry["layer"]),
                str(entry["datatype"]),
                _fmt_pair(
                    [
                        entry["bbox_um"]["left"],
                        entry["bbox_um"]["bottom"],
                        entry["bbox_um"]["right"],
                        entry["bbox_um"]["top"],
                    ]
                ),
            )
            for entry in shapes
        ],
        left_aligned={2},
    )


def _print_labels(labels: list[dict] | None) -> None:
    if not labels:
        return
    render_table(
        ("layer", "datatype", "text", "x_um", "y_um"),
        [
            (
                str(entry["layer"]),
                str(entry["datatype"]),
                entry["text"],
                f"{entry['x_um']:g}",
                f"{entry['y_um']:g}",
            )
            for entry in labels
        ],
        left_aligned={2},
    )


def _print_instances(instances: list[dict] | None) -> None:
    if not instances:
        return
    headers = ["cell", "origin_um", "magnification", "angle", "reflect_x", "mirror_y"]
    left_aligned = {0, 1}
    if any("columns" in entry for entry in instances):
        headers += ["columns", "column_pitch_um", "rows", "row_pitch_um"]
        left_aligned |= {7, 9}
    rows = []
    for entry in instances:
        row = [
            entry["cell"],
            _fmt_pair(entry["origin_um"]),
            f"{entry['magnification']:g}",
            f"{entry['angle']:g}",
            "yes" if entry["reflect_x"] else "no",
            "yes" if entry["mirror_y"] else "no",
        ]
        if len(headers) > 6:
            row += _array_cells(entry)
        rows.append(tuple(row))
    render_table(tuple(headers), rows, left_aligned=left_aligned)


def _array_cells(entry: dict) -> list[str]:
    """An instance row's four array columns; ``-`` for a plain SREF."""
    if "columns" not in entry:
        return ["-"] * 4
    return [
        str(entry["columns"]),
        _fmt_pair(entry["column_pitch_um"]),
        str(entry["rows"]),
        _fmt_pair(entry["row_pitch_um"]),
    ]


def _fmt_pair(values: list[float]) -> str:
    return "(" + ", ".join(f"{value:g}" for value in values) + ")"
