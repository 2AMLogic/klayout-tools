"""The artifacts directory of a ``klt sim`` run, and who owns it.

Without ``-o`` every request in a directory keeps its artifacts in the same
``<request dir>/.klt/sim``: the default belongs to the directory, not to the
request. Each run that writes there owns it -- and its ``--plot`` directory --
for its whole lifetime (:mod:`klayout_tools.output_lock`, issue #2770), which
is what keeps two runs from interleaving their artifacts and their one
``batch-receipt.json`` / ``batch-shards.json``. The same ownership is why
sibling requests submitted from one directory contend (issue #11323): a
second ``--submit-only`` is refused with ``outdir_locked`` while the first
still owns the directory, through its capacity wait included, and submits run
one after the other overwrite each other's receipt, so a later ``--attach``
finds none for its job.

The default stays where it is: ``--resume`` and ``--attach`` find a run's
checkpoint, receipt and shard map there. The refusal names the remedy
instead -- a distinct ``-o`` per request, and the same ``-o`` to attach it.
"""

from __future__ import annotations

import contextlib

from . import output_lock

#: What a refusal of the default artifacts directory tells the caller to do
#: instead (issue #11323); see :func:`own_persistent_roots`.
SHARED_DEFAULT_HINT = (
    "pass a distinct -o/--outdir per request (every request in one directory "
    "defaults to the same .klt/sim; --attach takes the same -o)"
)


def shared_default_hint(artifacts_dir: str | None) -> str | None:
    """:data:`SHARED_DEFAULT_HINT` for a run left on the default artifacts
    directory, ``None`` for one whose caller chose its own: a chosen
    directory is not shared by convention, so nothing is claimed about it."""
    return None if artifacts_dir is not None else SHARED_DEFAULT_HINT


def own_persistent_roots(
    ownership: contextlib.ExitStack,
    artifacts_dir: str,
    plot_dir: str | None,
    *,
    persistent: bool,
    dry_run: bool = False,
    hint: str | None = None,
) -> None:
    """Enter the output-directory lock for each persistent root (#2770).

    A dry run (#3064) writes nothing, so it owns nothing.

    Roots are taken outermost first (shortest canonical path), so a
    ``plot_dir`` that contains ``artifacts_dir`` (or vice versa) is owned
    once and the inner one re-enters for free instead of self-contending.
    ``hint`` (issue #11323) is the remedy named when ``artifacts_dir``
    itself is the directory refused; a refused ``plot_dir`` keeps the plain
    message.
    """
    if dry_run:
        return
    roots = ([artifacts_dir] if persistent else []) + (
        [plot_dir] if plot_dir is not None else []
    )
    canonical = [output_lock.canonical_dir(root) for root in roots]
    artifacts = canonical[0] if persistent else None
    for root in sorted(canonical, key=len):
        ownership.enter_context(
            output_lock.hold_output_dir(root, hint=hint if root == artifacts else None)
        )
