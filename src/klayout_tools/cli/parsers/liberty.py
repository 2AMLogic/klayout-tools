"""``klt liberty`` argument parser (kept out of ``parser.py``: it is at its
file-size ratchet ceiling and may not grow). Parser registration lives here;
``run_check`` and ``run_merge`` stay in :mod:`.liberty_cmd`. See
docs/cli/liberty.md."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any

from ...liberty_check import DEFAULT_AREA_TOLERANCE
from .. import liberty_cmd

CHECK_DESCRIPTION = (
    "Parse each Liberty (.lib) file with the shared reader in strict mode "
    "and report what it declares: the library name against the file stem, "
    "units, nom_* attributes, operating conditions, every cell's pins and "
    "bus bits, and every timing() group with its tables. Findings cover "
    "malformed Liberty (an unclosed group, an unmatched double quote, a "
    "missing ';', a repeated singleton attribute), timing tables whose "
    "entries are not finite numbers or "
    "whose values do not match index_1 x index_2, and -- with --lef -- the "
    "pin names a LEF MACRO and the cell of the same name do not share; with "
    "--check-area, a cell area that differs from its MACRO's SIZE. "
    "Runs offline: no PDK, no design, no OpenROAD. Exits 1 when the report "
    "contains a finding. See docs/cli/liberty.md."
)

MERGE_DESCRIPTION = (
    "Write a new .lib holding the cells of two or more existing NLDM "
    "libraries of one corner and one grid, without re-simulating anything. "
    "Units, operating conditions, thresholds, other header fields and shared "
    "table templates must agree, and no cell name may repeat. A refusal exits "
    "1, names the conflict and leaves the output path untouched. Runs "
    "offline: no PDK, netlist or simulator. See docs/cli/liberty.md."
)


def add_liberty_parser(
    subparsers: argparse._SubParsersAction,
    _no_subcommand_handler: Callable[..., Any],
    _add_format_arg: Callable[..., Any],
) -> None:
    """Register the ``liberty`` verb with its nested ``check`` (issue #9384)
    and ``merge`` (issue #11916) subcommands, mirroring ``pdk``/``mcp``'s
    grouped-verb pattern."""
    liberty_parser = subparsers.add_parser(
        "liberty",
        help="validate or merge standalone Liberty (.lib) files offline",
        description=(
            "Work on Liberty (.lib) files on their own -- no netlist, no PDK "
            "and no OpenROAD, which is what every other verb that reads "
            "Liberty needs. `check` parses each file, reports what it "
            "declares, and exits 1 on a finding; `merge` combines compatible "
            "libraries into a new one. See docs/cli/liberty.md."
        ),
    )
    liberty_sub = liberty_parser.add_subparsers(
        dest="liberty_command", metavar="<subcommand>"
    )
    liberty_parser.set_defaults(func=_no_subcommand_handler(liberty_parser))

    check_parser = liberty_sub.add_parser(
        "check",
        help="parse Liberty files, report their cells and timing, flag defects",
        description=CHECK_DESCRIPTION,
    )
    check_parser.add_argument(
        "files",
        metavar="FILE",
        nargs="+",
        help="path to a Liberty (.lib) file; the files are checked in argument order",
    )
    check_parser.add_argument(
        "--lef",
        metavar="MACRO.lef",
        default=None,
        help=(
            "path to a LEF file; each MACRO in it is compared with the "
            "Liberty cell of the same name in every file, pin by pin"
        ),
    )
    check_parser.add_argument(
        "--check-area",
        action="store_true",
        default=False,
        help=(
            "with --lef: also compare each cell's area (um^2) with its "
            "MACRO's SIZE (width x height), within --area-tolerance"
        ),
    )
    check_parser.add_argument(
        "--area-tolerance",
        metavar="REL",
        type=float,
        default=None,
        help=(
            "relative tolerance for --check-area, as a fraction of the LEF "
            f"area (default {DEFAULT_AREA_TOLERANCE * 100:g}%%); requires "
            "--check-area"
        ),
    )
    _add_format_arg(check_parser)
    check_parser.set_defaults(func=liberty_cmd.run_check)

    merge_parser = liberty_sub.add_parser(
        "merge",
        help="combine compatible Liberty files into one new .lib",
        description=MERGE_DESCRIPTION,
    )
    merge_parser.add_argument(
        "files",
        metavar="FILE",
        nargs="+",
        help=(
            "two or more Liberty (.lib) files; their cells are written in "
            "argument order, under the first file's header"
        ),
    )
    merge_parser.add_argument(
        "-o",
        "--output",
        metavar="OUT.lib",
        required=True,
        help=(
            "path of the new library, which is named after the file stem; an "
            "existing file is replaced unless it is one of the inputs"
        ),
    )
    _add_format_arg(merge_parser)
    merge_parser.set_defaults(func=liberty_cmd.run_merge)
