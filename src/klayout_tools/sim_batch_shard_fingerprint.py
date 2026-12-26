"""The resume fingerprint as ``--attach <shard map>`` reads it (issue #10900).

A gated run without a ``models.pdk_expect`` pin keys the submitting host's
own PDK stamp into its resume fingerprint, and a corner request's shard map
is written with that fingerprint. Nothing is reused from the map on an
attach: every shard's worker evidence is collected and graded again, against
the attaching host's current stamp. So a stamp corrected on the host is
tolerated when it is all that changed -- a submit records the requirement
its map was keyed with when that is the host's stamp, an attach never
rewrites it, and the fingerprint is recomputed under it. Anything else, a
changed pin or gate included, is refused in words for ``--attach``: the map
is the record of paid-for shard jobs, so it is kept and never to be deleted.
Split out of :mod:`sim_batch_shards` to keep both under the per-file size
ratchet."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from . import sim_batch, sim_batch_pdk, sim_batch_shard_map
from ._broken_pipe import print_diagnostic
from .sim_errors import SimError

if TYPE_CHECKING:
    from .sim_batch import BatchConfig
    from .sim_batch_shards import ShardFingerprint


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


def _requirement_key(value: Any) -> str | None:
    """The cache key of a PDK requirement: its canonical JSON, ``None`` when
    ``value`` is no object (a run keyed with no requirement)."""
    if not isinstance(value, dict):
        return None
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


class RunFingerprint:
    """The one resume fingerprint of a run -- computed lazily and once -- and
    the same run keyed with another PDK requirement (issue #10900).

    ``compute(requirement)`` is the fingerprint of the run with ``requirement``
    keyed in (``None``: none keyed in); it runs once per distinct requirement.
    Calling the object yields the run's own. Elsewhere it stands in for the
    ``str`` or ``Callable[[], str]`` a run's fingerprint always was."""

    def __init__(
        self, compute: Callable[[dict[str, Any] | None], str], requirement: Any
    ) -> None:
        self._compute = compute
        self._own = _requirement_key(requirement)
        self._values: dict[str | None, str] = {}

    def __call__(self) -> str:
        return self._value(self._own)

    def rekeyed(self, requirement: dict[str, Any]) -> str:
        """The run's fingerprint with ``requirement`` in place of its own (an
        object :func:`sim_batch_pdk.recorded_requirement` accepts)."""
        return self._value(_requirement_key(requirement))

    def _value(self, key: str | None) -> str:
        if key not in self._values:
            self._values[key] = self._compute(None if key is None else json.loads(key))
        return self._values[key]


def requirement_text(requirement: dict[str, Any] | None) -> str:
    """A PDK requirement as one phrase: variant, scheme and a stamp prefix."""
    requirement = requirement or {}
    return (
        f"{requirement.get('variant') or 'no variant'} "
        f"{requirement.get('scheme') or 'no scheme'} "
        f"{(requirement.get('stamp_sha256') or 'no stamp')[:12]}"
    )


def pdk_note(request: dict[str, Any] | None, recorded: Any) -> str | None:
    """What a shard-map fingerprint refusal says about the PDK requirement
    (issue #10900): nothing unless the run's requirement is the host's own
    stamp, since no other PDK fact is keyed in; then whether that stamp
    changed, as far as ``recorded`` (the requirement the map kept) and the
    host's stamp now can tell. Without the ``request`` the cause can only be
    named as possible."""
    recorded = sim_batch_pdk.recorded_requirement(recorded)
    if request is None:
        return (
            "If the run was gated (options.require_pdk_match) without a "
            "models.pdk_expect pin, this host's own PDK stamp is part of the "
            "fingerprint and may be what changed."
        )
    if not sim_batch_pdk.requirement_read_from_host(request):
        return None
    now = sim_batch_pdk.checkpoint_requirement(request)
    if recorded is None:
        return (
            "Possible cause: the PDK requirement of this run is this host's "
            "own PDK stamp (options.require_pdk_match without a "
            "models.pdk_expect pin) and is part of the fingerprint; the map "
            "does not record the one it was submitted under, and this host's "
            f"stamp is now {requirement_text(now)}."
        )
    if recorded == now:
        return (
            f"The PDK requirement is unchanged ({requirement_text(now)}), so "
            "the change is elsewhere in the fingerprint."
        )
    return (
        "The PDK requirement changed too: the map was submitted under "
        f"{requirement_text(recorded)}, this host's stamp is now "
        f"{requirement_text(now)}, and something else in the fingerprint "
        "changed as well."
    )


def kept_map_route(document: dict[str, Any]) -> str:
    """What an ``--attach <shard map>`` refusal says about the map and its
    jobs (issue #10900): the map is the record of the shard jobs, so it is
    kept -- never to be deleted -- and each shard is collected on its own by
    job id."""
    try:
        ids = [
            str(entry["job_id"])
            for entry in sim_batch_shard_map.active_entries(
                document, int(document["hosts"])
            )
        ]
    except (KeyError, TypeError, ValueError):
        ids = []
    listed = ", ".join(ids) or "none recorded"
    return (
        "the map is kept and nothing was collected: to collect a shard on its "
        "own, run the same request with the same -o directory and "
        f"`--attach <job id>` (shard job ids: {listed}); to collect all of "
        "them together, submit the request again into another -o directory."
    )


def attach_message(
    path: str,
    stored: dict[str, Any],
    difference: str,
    *,
    request: dict[str, Any] | None,
) -> str:
    """The refusal for a shard map whose fingerprint is another request's on
    ``--attach <shard map>`` (issue #10900): what differed, that the map is
    kept and how to reach each shard job, and -- as far as ``request`` tells --
    the PDK requirement's part in it."""
    note = pdk_note(request, stored.get("pdk_requirement"))
    return (
        f"--attach: shard map {path} was written for a different request "
        f"({difference}); {kept_map_route(stored)}" + (f" {note}" if note else "")
    )


def _tolerance_notice(
    path: str, request: dict[str, Any], recorded: dict[str, Any]
) -> None:
    """Say on stderr that an ``--attach`` accepted a map written under another
    PDK requirement than the attaching host's current one (issue #10900)."""
    now = requirement_text(sim_batch_pdk.checkpoint_requirement(request))
    print_diagnostic(
        "klt sim: notice: --attach: shard map "
        f"{path} was submitted under another PDK requirement "
        f"({requirement_text(recorded)}); this host's is now {now}, and the "
        "collected results are graded against it"
    )


def attach_fingerprint(
    path: str,
    document: dict[str, Any],
    request: dict[str, Any],
    current: ShardFingerprint | None,
) -> str | None:
    """The fingerprint ``--attach <shard map>`` opens the map's manifest with
    (issue #10900). ``None`` when the caller has none to compare: the map's
    own is used, as before. Otherwise the map's own when it is the current
    one -- and also when the host's own PDK stamp is all that differs (the
    run was submitted, and is attached, gated and without a pin), which is
    said on stderr: the run then collects and grades against the attaching
    host's current stamp, under the fingerprint the map was written with.
    Anything else is refused before a shard is read, the map left as it is."""
    stored = str(document["fingerprint"])
    if current is None:
        return None
    now = current() if callable(current) else current
    if now == stored:
        return now
    recorded = sim_batch_pdk.recorded_requirement(document.get("pdk_requirement"))
    if (
        isinstance(current, RunFingerprint)
        and recorded is not None
        and sim_batch_pdk.requirement_read_from_host(request)
        and current.rekeyed(recorded) == stored
    ):
        _tolerance_notice(path, request, recorded)
        return stored
    raise SimError(
        attach_message(
            path, document, sim_batch._manifest_difference(stored, now), request=request
        ),
        code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
    )


def unreadable_message(path: str, exc: Exception, *, attach: bool) -> str:
    """Why a shard map cannot be read. ``--resume`` may say "delete it or
    drop --resume" (resuming would re-submit shards that may already have
    finished); ``--attach`` (issue #10900) may not -- the map is the only
    record of those shards."""
    if attach:
        return f"--attach: shard map {path} is unreadable ({exc}); the map is kept"
    return (
        f"--resume: shard map {path} is unreadable ({exc}); delete it "
        "or drop --resume (resuming would otherwise re-submit shards "
        "that may already have finished)"
    )
