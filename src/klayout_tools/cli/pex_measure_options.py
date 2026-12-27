"""Translate PEX measurement and schematic DUT flags for both run modes."""

import argparse
import shlex
from typing import Any

from ..pex_errors import PexError


def measure_options(args: argparse.Namespace) -> dict[str, Any]:
    """Build the measurement keywords shared by dry-run and execution."""
    return {
        "measure_command": _parse_measure_command(args.measure_command),
        "reference_netlist": args.reference_netlist,
        "measure_timeout_s": args.measure_timeout_s,
        "flatten_schematic": args.flatten_schematic,
        "schematic_top": args.schematic_top,
        "bind_pins_by_name": args.bind_pins_by_name,
    }


def _parse_measure_command(raw: str | None) -> list[str] | None:
    """Parse the CLI's shell-quoted command into the argv passed to PEX."""
    if raw is None:
        return None
    try:
        argv = shlex.split(raw)
    except ValueError as exc:
        raise PexError(f"--measure-command could not be parsed: {exc}") from exc
    if not argv:
        raise PexError("--measure-command is empty -- name the command to run")
    return argv
