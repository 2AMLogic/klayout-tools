"""``klt drc``'s ``--negative-control-*`` option resolvers (issues #3076,
#11765), each refused without ``--negative-control``.

Split out of :mod:`klayout_tools.cli.drc_cmd` to keep that module under its
per-file size ceiling.
"""

from __future__ import annotations

import argparse

from ..drc import DrcError


def _negative_control_categories(args: argparse.Namespace) -> list[str] | None:
    """Split ``--negative-control-categories`` (issue #3076) into names;
    refused without ``--negative-control`` rather than silently ignored."""
    raw = args.negative_control_categories
    if raw is None:
        return None
    if args.negative_control is None:
        raise DrcError(
            "--negative-control-categories requires --negative-control <layout>"
        )
    names = sorted({name.strip() for name in raw.split(",") if name.strip()})
    if not names:
        raise DrcError("--negative-control-categories names no category")
    return names


def _negative_control_top_var(args: argparse.Namespace) -> str | None:
    """``--negative-control-top-var`` (issue #11765), refused without
    ``--negative-control`` rather than silently ignored."""
    name = args.negative_control_top_var
    if name is not None and args.negative_control is None:
        raise DrcError(
            "--negative-control-top-var requires --negative-control <layout>"
        )
    return name
