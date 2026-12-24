"""Open a run's shard map with everything it records beside its shards: where
the jobs live, the request they were submitted from and the PDK requirement of
a gated run. Split out of :mod:`sim_batch_shard_map`, which holds the entries."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from . import sim_batch, sim_batch_pdk

if TYPE_CHECKING:
    from .sim_batch import BatchConfig

#: What a shard map records of the run beside its shards, each kept verbatim
#: by every rewrite: the request its shards were submitted from (issue #4878)
#: and -- a gated run without a pin only -- the PDK requirement its fingerprint
#: was keyed with (issue #10900).
IDENTITY_FIELDS = ("request_sha256", "request_sections", "pdk_requirement")


def pdk_requirement_field(request: dict[str, Any] | None) -> dict[str, Any]:
    """The map field recording the host's own PDK stamp as keyed into a run's
    fingerprint (issue #10900): it lets a later ``--attach`` tell a stamp that
    changed on the host from a changed request. Empty unless the requirement
    is read from the host (a gated run without a ``models.pdk_expect`` pin): a
    recorded pin reads just like a host stamp, so an attach could not tell
    that the pin was dropped. Empty too with no request at hand (an attach,
    which keeps what the map recorded)."""
    if request is None or not sim_batch_pdk.requirement_read_from_host(request):
        return {}
    return {"pdk_requirement": sim_batch_pdk.checkpoint_requirement(request)}


def open_manifest(
    artifacts_dir: str,
    shard_fingerprint: str | None,
    hosts: int,
    *,
    resume: bool,
    config: BatchConfig,
    request: dict[str, Any] | None = None,
    request_identity: dict[str, Any] | None = None,
    submit_only: bool = False,
    attach: bool = False,
) -> sim_batch._ShardManifest | None:
    """Open the run's shard map, recording where the jobs live (issue #3896)
    and -- given the ``request`` of a gated, unpinned run -- the PDK
    requirement its fingerprint was keyed with (issue #10900); ``None`` when
    the run has no fingerprint to key it by. ``request_identity`` is recorded
    by a sharded ``--submit-only`` only (issue #4620). ``attach`` words a
    refusal for ``--attach <shard map>``."""
    if shard_fingerprint is None:
        return None
    return sim_batch._ShardManifest.open(
        artifacts_dir,
        shard_fingerprint,
        hosts,
        resume=resume,
        submit_only=submit_only,
        attach=attach,
        location={
            "jobs_prefix": getattr(config, "jobs_prefix", None),
            "region": getattr(config, "region", None),
            "profile": getattr(config, "profile", None),
            **(request_identity or {}),
            **pdk_requirement_field(request),
        },
    )


def retained_identity(
    stored: dict[str, Any], location: dict[str, Any] | None
) -> dict[str, Any]:
    """The location fields a resumed manifest is opened with: ``location``
    plus the request identity and the PDK requirement the map on disk
    (``stored``) recorded, so the rewrites of an ``--attach`` or ``--resume``
    collect keep them (issue #9983: a rewrite that dropped ``request_sha256``
    left a collected map no later ``--attach`` could refuse; issue #10900: a
    rewrite that dropped ``pdk_requirement`` would likewise). Each recorded
    field goes forward verbatim, a legacy digest included. A map recording
    none stays without one -- its identity is never inferred from the
    attaching request -- and a submit that supplies its own keeps that."""
    kept = {key: stored[key] for key in IDENTITY_FIELDS if key in stored}
    return {**kept, **(location or {})}
