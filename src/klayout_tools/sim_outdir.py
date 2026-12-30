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
instead -- a distinct ``-o`` per request, and the same ``-o`` to attach it --
and only what the refused request can do: a command list has no ``--attach``,
and a ``--plot`` directory is owned too, so a new ``-o`` alone does not move
it. Only a run that starts new work is offered one. A resume or an attach
picks up the checkpoint, receipt or shard map kept where the work was
submitted: under a new ``-o`` it would launch that work again or verify
nothing (and an attach claims its shard map's directory wherever ``-o``
points), so it is only told to wait.
"""

from __future__ import annotations

import contextlib
import json
import os

from . import output_lock, sim_batch_owner

_DISTINCT_OUTDIR = (
    "when starting a different request, pass a distinct -o/--outdir (every "
    "request in one directory defaults to the same .klt/sim"
)

#: What a refusal of the default artifacts directory tells the caller to do
#: instead (issue #11323); see :func:`shared_default_hint`.
SHARED_DEFAULT_HINT = f"{_DISTINCT_OUTDIR}; --attach takes the same -o)"
#: The same for a command list, which refuses ``--attach``.
COMMANDS_HINT = f"{_DISTINCT_OUTDIR})"
#: Added for a ``--plot`` run: that directory is owned as well, so one inside
#: the shared default (or shared with a sibling) would still be refused.
PLOT_CLAUSE = ", and a --plot directory of its own outside that .klt/sim"


def shared_default_hint(
    artifacts_dir: str | None,
    *,
    continuing: bool = False,
    attach: bool = True,
    plot_dir: str | None = None,
) -> str | None:
    """The remedy for new work left on the default artifacts directory.
    ``None`` for a caller that chose its own directory (not shared by
    convention, so nothing is claimed about it) and for a ``continuing`` run,
    one that resumes or attaches work already recorded there. ``attach`` is
    ``False`` for a request form without ``--attach``; ``plot_dir`` is the
    run's ``--plot``."""
    if artifacts_dir is not None or continuing:
        return None
    hint = SHARED_DEFAULT_HINT if attach else COMMANDS_HINT
    return hint if plot_dir is None else hint + PLOT_CLAUSE


def deck_submit_hint(
    artifacts_dir: str | None, map_path: str, request_sha256: str
) -> str | None:
    """A deck ``--submit-only``'s remedy. A shard map at ``map_path`` recording
    ``request_sha256`` makes this a rerun that finishes that plan, so it only
    waits; so does a map that cannot be read, which may be its own. Read before
    the lock, only to word its refusal."""
    continuing = os.path.lexists(map_path)
    if continuing:
        try:
            with open(map_path, encoding="utf-8") as handle:
                continuing = json.load(handle)["request_sha256"] == request_sha256
        except (OSError, ValueError, KeyError, TypeError):
            pass
    return shared_default_hint(artifacts_dir, continuing=continuing)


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

    The run's submitter heartbeats (:mod:`~klayout_tools.sim_batch_owner`,
    issue #12049) end on the same stack, before the locks are released.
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
    ownership.enter_context(sim_batch_owner.session())
