"""``klt drc --portable-paths`` / ``request.portable_paths`` plumbing
(issue #8986).

Kept out of :mod:`.drc_cmd`, which is at its file-size ceiling, like
``_drc_native`` and ``_drc_list_categories``: the request-field reader and
the one place a fresh run's report is handed to
:mod:`klayout_tools.drc_portable` for rewriting. The rewrite itself lives
there, beside the ``--check --rerun`` replay that applies it to its own
fresh report.
"""

from __future__ import annotations

import argparse
from typing import Any

from .. import drc_portable
from ..drc import DrcError
from . import _request_document as reqdoc


def request_field(request: dict[str, Any]) -> bool:
    """``request.portable_paths`` (issue #8986): absent/``null`` is ``False``,
    the same default as the ``store_true`` flag it mirrors; any other
    non-boolean is a :class:`DrcError`, never a silent no-op."""
    return reqdoc.get_bool(request, "portable_paths", verb="drc", error_cls=DrcError)


def apply(report: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    """``report`` with its host paths made portable when ``args.portable_paths``
    is set; ``report`` itself otherwise, so a default run's bytes are
    unchanged. The one hand-off for both backends: ``--backend batch``
    reaches here too (issue #9007), the field being caller-side rather than
    sent to the runner, whose extracted tree has no repository. The rewrite
    runs once the collected report's runner paths are re-rooted under the
    caller's checkout, so ``environment.remote.batch_root`` becomes a
    ``{path, scope}`` envelope and a deck comes out repo-relative, as on a
    local run."""
    if not args.portable_paths:
        return report
    return drc_portable.portable_report(
        report, input_path=args.file, pdk_root=args.pdk_root
    )
