"""A shard map whose fingerprint carries per-process nonces (issue #11581).

An include the worker reads for itself (``$PDK_ROOT/...``, a path under
``models.pdk_root``) is keyed ``{"host_resolved", "reason", "nonce"}`` with a
fresh nonce per run, so this host never reuses a saved result on the strength
of a target string (#8395, #8697). That nonce is part of the resume
fingerprint, so a sharded run's map -- which stores the fingerprint alone --
matched no later run, not even of an unchanged deck: ``--attach <shard map>``
and ``--resume`` refused a map the same request had just written.

As for a single job's receipt (#11346), everything this host *can* read is
compared, and only the nonce is let through. A map written since records the
closure key it was keyed with (:data:`CLOSURE_KEY`); an
attach re-keys this run under those recorded nonces and hashes it again.
Equal, and only the nonces differ: the map is collected, and every shard
reports the entries as unverified, never as verified. A map without the key,
``--resume`` (which reuses what the map records) and any other difference
keep refusing, naming the entries and the per-shard route. Split out of
:mod:`sim_batch_shard_fingerprint` to keep both under the per-file size
ratchet."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from ._broken_pipe import print_diagnostic
from .sim_netlist_scope import UNVERIFIED_CLOSURE

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .sim_batch_shard_fingerprint import RunFingerprint

#: Top-level key of a shard map written for a deck with worker-resolved
#: includes (issue #11581): the include-closure key, nonces included, that
#: its fingerprint was computed with, so an attach can re-key a later run.
CLOSURE_KEY = "netlist_closure"
#: Top-level key of a shard map written for a deck with a worker-resolved
#: ``.lib`` (#10632): those files. A ``.lib`` is outside the closure key, so
#: this is all a later report has to say ``--resume`` refuses the map (#12042).
WORKER_LIBRARIES_KEY = "worker_libraries"


def host_resolved(closure: Any) -> tuple[dict[str, str], ...]:
    """``{target, unhashed_reason}`` per include the worker reads for itself,
    as a closure key records it: the report's shape for entries neither host
    can vouch for (:data:`sim_netlist_scope.UNVERIFIED_CLOSURE`)."""
    if not isinstance(closure, list):
        return ()
    return tuple(
        {"target": entry["host_resolved"], "unhashed_reason": entry.get("reason")}
        for entry in closure
        if isinstance(entry, dict) and "host_resolved" in entry
    )


def named(unverified: Sequence[dict[str, str]]) -> str:
    return "; ".join(
        f"{entry['target']!r} ({entry['unhashed_reason']})" for entry in unverified
    )


def candidates(
    document: dict[str, Any], run: RunFingerprint | None
) -> tuple[dict[str, str], ...]:
    """This run's worker-resolved entries when the nonces keyed on them may
    be what keeps the map's fingerprint from this run's: it has some, and the
    map either records no closure key (written before #11581) or one that
    differs from this run's in nothing this host can read."""
    if run is None or not (own := host_resolved(getattr(run, "closure", None))):
        return ()
    recorded = document.get(CLOSURE_KEY)
    if recorded is None:
        return own
    from .sim_batch_netlist import nonce_only_entries

    return own if nonce_only_entries(recorded, run.closure) else ()


def tolerance(
    document: dict[str, Any], run: RunFingerprint | None
) -> tuple[dict[str, str], ...]:
    """The entries that alone keep the map's fingerprint from ``run``'s:
    :func:`candidates` re-checked by hashing this run under the map's own
    recorded key. Equal, so everything this host can read -- netlist, staged
    includes, the worker-resolved targets, analysis, measurements, corners --
    is as it was, and the map may be collected with these entries reported
    unverified. Empty otherwise: no key on record, another key, or something
    else that differs."""
    recorded = document.get(CLOSURE_KEY)
    if run is None or recorded is None or not candidates(document, run):
        return ()
    if run.under(run.requirement, recorded) != str(document["fingerprint"]):
        return ()
    return host_resolved(recorded)


def job_ids(document: dict[str, Any]) -> list[str]:
    # Deferred: the shard map imports CLOSURE_KEY from this module.
    from . import sim_batch_shard_map

    try:
        return [
            str(entry["job_id"])
            for entry in sim_batch_shard_map.active_entries(
                document, int(document["hosts"])
            )
        ]
    except (KeyError, TypeError, ValueError):
        return []


def nonce_note(document: dict[str, Any], unverified: Sequence[dict[str, str]]) -> str:
    """What a refusal says when this run's deck keys includes under nonces:
    which, and why the map's fingerprint cannot be compared on them -- it
    records no key to re-key this run under, or its key says something else
    differs too."""
    if not document.get(CLOSURE_KEY):
        why = (
            "this map records no include-closure key, so one written from "
            "this same deck by another run, or by a klt before #11581, "
            "differs here as well"
        )
    else:
        why = (
            "the map's key matches this run's in everything this host can "
            "read, so something else differs too"
        )
    return (
        f"this run's deck leaves {len(unverified)} include(s) for the worker "
        f"to read, which this host cannot hash ({named(unverified)}): every "
        f"run keys them afresh, and {why}"
    )


def resume_message(
    path: str, stored: dict[str, Any], unverified: Sequence[dict[str, str]]
) -> str:
    """The ``--resume`` refusal for such a map: ``--resume`` reuses what the
    map records, so it cannot take a map whose inputs it cannot vouch for.
    The map is kept -- never deleted -- and the refusal names the collects
    that reach its paid-for shards."""
    listed = ", ".join(job_ids(stored)) or "none recorded"
    return (
        f"--resume: shard map {path} was written by another run of a deck "
        f"with {len(unverified)} include(s) the worker reads for itself "
        f"({named(unverified)}), which this host cannot hash: every run keys "
        "them afresh, so the map's fingerprint matches no later run, even of "
        "an unchanged deck. --resume cannot vouch for what those shards ran, "
        "so the map is kept and nothing was collected. To collect the shards "
        "that finished, run the same request with the same -o directory and "
        f"`--attach {path} --collect-partial` (a plain `--attach {path}` also "
        "waits for the rest and launches shards that were submitted but "
        "never launched); to collect one shard, `--attach <job id>` with the "
        f"same -o (shard job ids: {listed}). Units still unmeasured "
        "afterwards can be run from a request narrowed to them."
    )


def unverified_notice(path: str, unverified: Sequence[dict[str, str]]) -> None:
    """Say on stderr that an ``--attach`` accepted a map whose fingerprint
    differs from this run's only in the nonces keyed on worker-resolved
    includes, and that those entries are reported unverified."""
    print_diagnostic(
        "klt sim: notice: --attach: shard map "
        f"{path} was written by another run of this deck; only the nonces "
        f"keyed on its worker-resolved include(s) differ ({named(unverified)}), "
        "which this host cannot verify: the collected results report them as "
        "unverified (netlist_closure_unverified)"
    )


def mark_unverified(
    environment: dict[str, Any] | None, unverified: Sequence[dict[str, str]]
) -> dict[str, Any] | None:
    """``environment`` with ``netlist_closure_unverified`` on every collected
    shard of a fleet: the shape a single job's ``--attach`` reports under
    ``environment.remote`` (issue #11346). The map was admitted on a
    nonce-tolerant fingerprint, so no shard's worker-resolved include is
    vouched for."""
    if not unverified or not isinstance(environment, dict):
        return environment
    fleet = environment.get("fleet")
    if not isinstance(fleet, list):
        return {**environment, UNVERIFIED_CLOSURE: list(unverified)}
    return {
        **environment,
        "fleet": [
            {**job, UNVERIFIED_CLOSURE: list(unverified)}
            if isinstance(job, dict)
            else job
            for job in fleet
        ],
    }
