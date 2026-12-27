"""``klt sim --portable-paths`` plumbing (issues #10937, #10968).

Kept out of :mod:`.sim_cmd`, which is at its file-size ceiling, like
:mod:`._drc_portable`: the one place a finished single-request report is
handed to :mod:`klayout_tools.sim_portable` for rewriting. The rewrite itself
lives there; ``klt sim --batch-set`` reaches the same function through
:func:`klayout_tools.sim_set_runtime.write_member_report`.
"""

from __future__ import annotations

import argparse
from typing import Any

from .. import sim_portable


def apply(report: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    """``report`` with its host paths made portable when ``args.portable_paths``
    is set; ``report`` itself otherwise, so a default run's bytes are
    unchanged. The request's checkout is what the paths are measured against
    and ``-o`` the directory the kept artifacts were written to (the default
    ``.klt/sim`` beside the request when unset), so the rewrite needs nothing
    the run itself did not resolve."""
    if not getattr(args, "portable_paths", False):
        return report
    return sim_portable.portable_report(
        report,
        enabled=True,
        request=args.request,
        backend=args.backend,
        outdir=args.outdir,
    )
