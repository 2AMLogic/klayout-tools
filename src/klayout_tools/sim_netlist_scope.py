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
    """``environment.netlist_sha256`` and ``netlist_sha256_scope`` (issue
    #5569), then the captured ``netlist_closure``/``netlist_closure_error``
    fragment, plus ``netlist_closure_scope`` when the closure resolved (issue
    #8400).

    Both scopes read ``client-at-collection`` for a run that only collected,
    with one difference: the closure still reads ``staged`` when something
    collected corroborated it -- the runner's reported include digests, or the
    submit receipt's own closure key -- because then the entries do describe
    the inputs the job was staged with. Only an uncorroborated scan of the
    client's files is disclosed as such."""
    only_collected = collection_only(attach_job_id, resume, remote_environment)
    # Each shard verifies its own capture. Only a single job verifies the
    # capture used to assemble this report.
    corroborated = (remote_environment or {}).get(CLOSURE_VERIFIED_BY)
    environment: dict[str, Any] = {
        "netlist_sha256": netlist_sha256,
        "netlist_sha256_scope": _AT_COLLECTION if only_collected else _STAGED,
        **closure,
    }
    if "netlist_closure" in closure:
        environment["netlist_closure_scope"] = (
            _AT_COLLECTION if only_collected and not corroborated else _STAGED
        )
    return environment


__all__ = [
    "CLOSURE_VERIFIED_BY",
    "RUNNER_CLOSURE",
    "collection_only",
    "netlist_environment",
]
