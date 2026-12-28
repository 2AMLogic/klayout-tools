"""Argument registration for the ``klt chip`` verb group (issue #11567)."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any

from .. import chip_cmd

_DOC = "See docs/cli/chip.md."


def add_chip_parser(
    subparsers: argparse._SubParsersAction,
    _no_subcommand_handler: Callable[..., Any],
    _add_pdk_args: Callable[..., Any],
    _add_format_arg: Callable[..., Any],
) -> None:
    """Register ``klt chip`` with its ``check`` stage.

    One stage ships today; the ring, interface, assemble, signoff and run
    stages of ``docs/design/chip-assembly.md`` section 2 register here as
    they land, each as its own leaf so ``klt mcp serve`` derives one tool per
    stage.
    """
    chip = subparsers.add_parser(
        "chip",
        help="assemble a chip from a die, an I/O library and finished blocks",
        description=(
            "Chip assembly in stages, each separately falsifiable and "
            "returning its own result envelope (docs/design/chip-assembly.md). "
            "`check` validates an I/O library description against the LEF, "
            "Liberty and GDS of its source. " + _DOC
        ),
    )
    chip_sub = chip.add_subparsers(dest="chip_command", metavar="<stage>")
    chip.set_defaults(func=_no_subcommand_handler(chip))

    check = chip_sub.add_parser(
        "check",
        help="validate a klt.io_library/1 description against its LEF, Liberty and GDS",
        description=(
            "Load a klt.io_library/1 I/O library description: resolve its "
            "source, read every cell's LEF (size, site, pins, port geometry), "
            "the Liberty corner (drive_current) and the GDS (ESD sub-cells, "
            "rail joins through metal and vias), and verify every claim the "
            "description makes. Exit 3 when any claim fails. " + _DOC
        ),
    )
    check.add_argument(
        "document",
        metavar="DOCUMENT",
        help=(
            "path to a klt.io_library/1 JSON file, or the name of a shipped "
            "I/O library description (gf180mcu_fd_io)"
        ),
    )
    _add_pdk_args(check)
    check.add_argument(
        "-o",
        "--output",
        default=None,
        metavar="DIR",
        help="also write the envelope to <DIR>/check.json (created if absent)",
    )
    _add_format_arg(check)
    check.set_defaults(func=chip_cmd.run_check)


__all__ = ["add_chip_parser"]
