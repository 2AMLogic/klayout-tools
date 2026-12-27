"""Which moment ``klt sim``'s netlist evidence describes (issues #5569, #8400).

:func:`collection_only` is the one test behind both scope fields: a run that
resolved a request for an *earlier* submission and only collected it never
staged anything, so its top-deck digest is ``client-at-collection``. The
include closure has more to say -- a collecting run can still be bound to the
submitted inputs by the runner's own report or by the submit receipt -- which
is what :func:`netlist_environment` decides. Split out of
:mod:`klayout_tools.sim_environment_report` (file-size ratchet).
"""

from __future__ import annotations

from typing import Any

#: ``environment.remote`` (and each ``fleet[]`` member): the include closure
#: the runner's own ``klt sim`` reported, as the client lifted it from the
#: collected report -- or ``None`` when the runner reported none.
RUNNER_CLOSURE = "runner_netlist_closure"
#: ``environment.remote``: what bound ``environment.netlist_closure`` to the
#: submitted inputs -- ``"worker"`` when the runner's reported include digests
#: matched the staged inputs, ``"receipt"`` when the submit receipt recorded
#: the same closure key. Absent when neither did (issue #8400).
CLOSURE_VERIFIED_BY = "netlist_closure_verified_by"
#: ``environment.remote``: one ``{target, unhashed_reason}`` per include the
#: executing host reads for itself, which the submit receipt recorded under a
#: nonce no later run re-matches. Present only when ``--attach`` collected the
#: job on such a receipt: everything else matched, these stay unverified
#: (issue #11346).
UNVERIFIED_CLOSURE = "netlist_closure_unverified"

_STAGED = "staged"
_AT_COLLECTION = "client-at-collection"


def collection_only(
    attach_job_id: str | None,
    resume: bool,
    remote_environment: dict[str, Any] | None,
) -> bool:
    """Whether this run only collected previously dispatched work: an
    explicit ``--attach``, or a batch ``--resume`` whose every job reports no
    submission or launch by this client. A missing shard report or timestamp
    leaves dispatch unknown, so that is *not* collection-only."""
    if attach_job_id is not None:
        return True
    if not resume or remote_environment is None:
        return False
    jobs = remote_environment.get("fleet", [remote_environment])
    return bool(jobs) and all(
        job is not None
        and job.get("client_submitted_at", False) is None
        and job.get("client_launched_at", False) is None
        for job in jobs
    )


def netlist_environment(
    netlist_sha256: str | None,
    closure: dict[str, Any],
    attach_job_id: str | None,
    resume: bool,
    remote_environment: dict[str, Any] | None,
) -> dict[str, Any]:
    """Describe the captured digests and, when known, their relation to dispatch.

    A single batch job uploads its captured bytes. A collection can also
    verify them through the worker or its receipt. Fresh sharded and other
    backends read their inputs separately from this report's capture.
    """
    only_collected = collection_only(attach_job_id, resume, remote_environment)
    remote = remote_environment or {}
    environment: dict[str, Any] = {
        "netlist_sha256": netlist_sha256,
        "netlist_sha256_scope": _AT_COLLECTION if only_collected else _STAGED,
        **closure,
    }
    if "netlist_closure" in closure:
        # A submit timestamp at the top level belongs to a single batch job.
        # Shards record their own submissions and checks under remote.fleet.
        if remote.get("client_submitted_at") or remote.get(CLOSURE_VERIFIED_BY):
            environment["netlist_closure_scope"] = _STAGED
        elif only_collected:
            environment["netlist_closure_scope"] = _AT_COLLECTION
    return environment


__all__ = [
    "CLOSURE_VERIFIED_BY",
    "RUNNER_CLOSURE",
    "UNVERIFIED_CLOSURE",
    "collection_only",
    "netlist_environment",
]
