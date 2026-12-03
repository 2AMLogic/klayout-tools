"""``klt env-provenance emit`` argument parser (moved out of ``parser.py``
as a pure move: ``parser.py`` is at its file-size ratchet ceiling and may
not grow, and the ``emit --repo-root`` option (issue #8854) is what would
have grown it). Parser registration lives here; the ``run_*`` handlers stay
in :mod:`.env_provenance_cmd`. Parser-wide helpers are callables the caller
passes in, so this module never imports :mod:`parser` back. See
docs/cli/env-provenance.md.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any

from .. import env_provenance_cmd


def add_emit_parser(
    env_sub: argparse._SubParsersAction, add_format_arg: Callable[..., Any]
) -> None:
    """Register the ``emit`` subcommand of ``env-provenance``."""
    emit_parser = env_sub.add_parser(
        "emit",
        help="emit the environment-provenance block for an evidence record",
        description=(
            "Emit the environment-provenance block: schema_version, host_id, "
            "os (system/release/machine), python_version, klt_version, "
            "klayout_version, and any --path entries normalised to "
            "repo-relative form. A path outside the repo is reported as "
            "{path: null, scope: 'external'} -- never as an absolute path; "
            "pin such an input by identity (name/version/content hash) "
            "instead. Refuses to emit (exit 1) if any collected value would "
            "carry a local identifier."
        ),
    )
    emit_parser.add_argument(
        "--path",
        dest="paths",
        action="append",
        metavar="LABEL=PATH",
        default=None,
        help=(
            "a path to record under LABEL, normalised repo-relative (e.g. "
            "--path netlist=sim/bandgap/bandgap.spice). Repeatable."
        ),
    )
    emit_parser.add_argument(
        "--repo-root",
        dest="repo_root",
        metavar="PATH",
        default=None,
        help=(
            "the repo root each --path entry is normalised against, for a "
            "caller that cannot cd into the checkout a record belongs to "
            "(default: the nearest ancestor of the current directory "
            "holding .git). Relative --path values still resolve from the "
            "current directory."
        ),
    )
    add_format_arg(emit_parser)
    emit_parser.set_defaults(func=env_provenance_cmd.run_emit)
