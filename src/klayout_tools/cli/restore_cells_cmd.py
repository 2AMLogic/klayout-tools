"""CLI for restoring unchanged GDSII structures after the final layout rewrite."""

import argparse
from collections.abc import Callable

from ..restore_cells import RestoreCellsError, run_restore_cells
from .output import emit_error, emit_success


def add_parser(
    subparsers: argparse._SubParsersAction,
    add_format_arg: Callable[[argparse.ArgumentParser], None],
) -> None:
    parser = subparsers.add_parser(
        "restore-cells",
        help="restore unchanged GDSII cells in their original record order",
        description=(
            "Copy named structures byte for byte from a source GDSII library "
            "into a copy of a merged layout. Write the result only if the "
            "entire hierarchy compares equal at zero tolerance. "
            "See docs/cli/restore-cells.md."
        ),
    )
    parser.add_argument("file", help="path to the merged GDSII layout")
    parser.add_argument(
        "--source", required=True, help="path to the original GDSII library"
    )
    parser.add_argument(
        "--cell",
        action="append",
        required=True,
        metavar="NAME",
        help="exact cell name to restore (repeat for each structure)",
    )
    parser.add_argument(
        "-o", "--output", required=True, help="separate uncompressed GDSII output path"
    )
    add_format_arg(parser)
    parser.set_defaults(func=run)


def run(args: argparse.Namespace) -> int:
    try:
        report = run_restore_cells(args.file, args.source, args.output, cells=args.cell)
    except RestoreCellsError as exc:
        return emit_error("restore-cells", str(exc), args.format)
    emit_success(report, args.format, _print_text)
    return 0


def _print_text(report: dict) -> None:
    print(f"Restored {', '.join(report['cells'])} in {report['output']}")
