"""Argument parser for the device-limits command."""

import argparse
from collections.abc import Callable
from typing import Any

from .. import device_limits_cmd


def add_device_limits_parser(
    subparsers: argparse._SubParsersAction,
    add_format_arg: Callable[..., Any],
) -> None:
    """Register the ``device-limits`` verb: per-device geometry limits."""
    p = subparsers.add_parser(
        "device-limits",
        help="check a SPICE netlist's device sizes against PDK per-device limits",
        description=(
            "Read a SPICE netlist and its .include closure, and report device "
            "instances whose drawn size is outside the PDK's per-device DRC "
            "limits, before any layout exists. Limit data ships for SG13G2 MIM "
            "capacitors (MIM.f, MIM.g); no installed PDK is needed. See "
            "docs/cli/device-limits.md."
        ),
    )
    p.add_argument("netlist", help="SPICE netlist to check")
    p.add_argument(
        "--pdk",
        default=None,
        help="PDK variant whose limits apply (e.g. ihp-sg13g2); overrides $PDK",
    )
    add_format_arg(p)
    p.set_defaults(func=device_limits_cmd.run)
