"""``klt diff`` command: compare two layout streams for equal geometry.

Output goes through the shared envelope helpers in :mod:`.output`, as with
every other ``klt`` subcommand -- see ``docs/json-contract.md``. Exit ``0``
means equivalent, ``3`` means the run succeeded and the layouts differ, ``1``
means an unreadable file or unknown ``--top``.
"""

import argparse

from ..layout_diff import LayoutDiffError, diff_report
from ..layout_diff_flat import XOR_SKIP_BOOLEAN_RANGE, XOR_SKIP_NON_INTEGER_RATIO
from .output import emit_error, emit_success

#: Exit code for "ran fine, layouts differ" (matches ``klt drc`` violations).
EXIT_DIFFERENT = 3

#: Text for each ``xor_skip_reason`` token of the flattened report.
_XOR_SKIP_TEXT = {
    XOR_SKIP_NON_INTEGER_RATIO: (
        "a database unit is not a positive finite number, so there is no "
        "common grid; labels are compared in microns"
    ),
    XOR_SKIP_BOOLEAN_RANGE: (
        "the flattened geometry lies outside the coordinate range KLayout's "
        "boolean engine supports; drawn layers, labels and the bounding box "
        "are still compared"
    ),
}


def run(args: argparse.Namespace) -> int:
    try:
        report = diff_report(
            args.file_a,
            args.file_b,
            top=args.top,
            max_items=args.max_items,
            flattened=args.flattened,
        )
    except LayoutDiffError as exc:
        return emit_error("diff", str(exc), args.format)

    emit_success(
        report, args.format, _print_flattened_text if args.flattened else _print_text
    )
    return 0 if report["equivalent"] else EXIT_DIFFERENT


def _print_grid(report: dict) -> None:
    """The streams' database units and, whenever the XOR was skipped, why.

    The reason is printed for equal units too: the boolean limits do not
    depend on the grid.
    """
    if not report["dbu_equal"]:
        a, b = report["a"], report["b"]
        print(f"dbu_um: a={a['dbu_um']} b={b['dbu_um']}")
        grid = report["comparison_dbu_um"]
        if grid is not None:
            print(f"compared on the {grid} um grid")
    reason = report["xor_skip_reason"]
    if reason is not None:
        print(f"xor skipped ({reason}): {_XOR_SKIP_TEXT.get(reason, reason)}")


def _print_flattened_text(report: dict) -> None:
    a, b = report["a"], report["b"]
    print(f"a: {a['file']}")
    print(f"b: {b['file']}")
    print(f"status: {report['status']} (flattened)")
    if report["equivalent"]:
        return
    _print_grid(report)
    drawn = report["drawn_layers"]
    for label, key in (("only in a", "only_in_a"), ("only in b", "only_in_b")):
        if drawn[key]:
            pairs = ", ".join(f"{e['layer']}/{e['datatype']}" for e in drawn[key])
            print(f"drawn layers {label}: {pairs}")
    if not report["bbox"]["equal"]:
        print("flattened bbox differs")
    for layer in report["layers"]:
        if not layer["equivalent"]:
            print(
                f"  layer {layer['layer']}/{layer['datatype']}: "
                f"xor polygons={layer['xor_polygon_count']} "
                f"area_um2={layer['xor_area_um2']}"
            )
    for layer in report["labels"]["layers"]:
        print(
            f"  labels {layer['layer']}/{layer['texttype']}: "
            f"{layer['only_in_a_count']} only in a, "
            f"{layer['only_in_b_count']} only in b"
        )
    if report["truncated"]:
        print(
            f"(output truncated at --max-items {report['max_items']}; see JSON counts)"
        )


def _print_text(report: dict) -> None:
    a, b = report["a"], report["b"]
    print(f"a: {a['file']}")
    print(f"b: {b['file']}")
    if report["equivalent"]:
        note = "" if not report["stream_identical"] else " (byte-identical)"
        print(f"status: equivalent{note}")
        if not report["stream_identical"]:
            print(
                "streams differ only in ignored detail (timestamps, element order, ...)"
            )
        return

    print("status: different")
    if not report["dbu_equal"]:
        print(f"dbu_um: a={a['dbu_um']} b={b['dbu_um']}")
    for label, key in (
        ("only in a", "cells_only_in_a"),
        ("only in b", "cells_only_in_b"),
    ):
        if report[key]:
            print(f"cells {label}: {', '.join(report[key])}")
    for diff in report["differences"]:
        print(f"cell {diff['cell']}:")
        for layer in diff["layers"]:
            print(
                f"  layer {layer['layer']}/{layer['datatype']}: "
                f"{layer['only_in_a_count']} only in a, "
                f"{layer['only_in_b_count']} only in b"
            )
        inst = diff["instances"]
        if inst["only_in_a_count"] or inst["only_in_b_count"]:
            print(
                f"  instances: {inst['only_in_a_count']} only in a, "
                f"{inst['only_in_b_count']} only in b"
            )
    if report["truncated"]:
        print(
            f"(output truncated at --max-items {report['max_items']}; see JSON counts)"
        )
