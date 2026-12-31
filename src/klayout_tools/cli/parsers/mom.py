"""``klt mom`` argument parser (split out of ``parser.py``, issue #3962).

Parser registration lives here; ``run()`` stays in ``mom_cmd``. Shared
helpers are passed in as callables, following ``parsers/inspect.py``.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any

from .. import mom_cmd


def add_mom_parser(
    subparsers: argparse._SubParsersAction, _add_format_arg: Callable[..., Any]
) -> None:
    """Register the ``mom`` verb for Method-of-Moments capacitance extraction.

    Discretises conductor surfaces from a layout per a stackup spec and
    solves for the Maxwell capacitance matrix (issue #718, Phase 0/1 of the
    Method-of-Moments epic #701). Numerics run in the klt_mom_native Rust
    extension. See docs/cli/mom.md.
    """
    mom_parser = subparsers.add_parser(
        "mom",
        help="quasi-static capacitance extraction (Method of Moments)",
        add_help=False,  # MomHelpAction below also reports the solver
        description=(
            "Discretise conductor surfaces from a GDSII/OASIS layout per a "
            "stackup spec, fill the potential-coefficient matrix, and solve "
            "for the Maxwell capacitance matrix -- issue #718, Phase 0/1 of "
            "the Method-of-Moments epic #701. Numerics run in the "
            "klt_mom_native Rust extension (native/mom/); see "
            "docs/cli/mom.md for the spec-file schema, the JSON contract, "
            "and how to build the extension."
        ),
    )
    mom_parser.add_argument(
        "-h",
        "--help",
        action=mom_cmd.MomHelpAction,
        help="show this help message and exit",
    )
    mom_parser.add_argument("file", help="path to a GDSII or OASIS layout file")
    mom_parser.add_argument(
        "spec",
        help=(
            "path to a JSON spec file: a non-empty 'stackup' array mapping "
            "GDS layer/datatype pairs to conductor names + z-extents, plus "
            "'background_permittivity' and optional 'panel_size_um' -- see "
            "docs/cli/mom.md's 'Spec file' section"
        ),
    )
    mom_parser.add_argument(
        "--top",
        default=None,
        help=(
            "top cell to discretise when the stream has more than one "
            "(required in that case -- klt mom operates on exactly one "
            "top cell, unlike klt layers' default of summing across all)"
        ),
    )
    mom_parser.add_argument(
        "--touchstone",
        default=None,
        metavar="PATH",
        help=(
            "write a standard 2-port Touchstone (.s2p) file to PATH from the "
            "report's full_wave_sweep S-parameters (issue #1518) -- requires "
            "'ports' (exactly two entries) in the spec file; errors clearly if "
            "the report has no S-parameters or the two ports' "
            "reference_impedance_ohm differ. See docs/cli/mom.md's Touchstone "
            "export section"
        ),
    )
    _add_format_arg(mom_parser)
    mom_parser.set_defaults(func=mom_cmd.run)
