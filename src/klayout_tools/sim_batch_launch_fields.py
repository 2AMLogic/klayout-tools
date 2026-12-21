"""The launch-configuration fields a batch report echoes (issue #10198).

:meth:`klayout_tools.sim_batch.BatchConfig.launch_environment` builds the
``environment.remote`` keys that describe how a job was *selected* to run,
as against what the fleet's ``status.json`` *observed* (instance type,
lifecycle, state): the purchase model, the image profile, the launch limit
and the concurrency cap. Hosted here so ``sim_batch`` stays within its
file-size ratchet, beside ``_batch_common.set_shared_launch_limit``, whose
rule the capacity shares.

**The capacity** is ``request.batch.capacity`` resolved: ``"spot"`` or
``"on-demand"``. Unlike the launch limit it is always reported for a verb
that selects one -- an evidence record can state which capacity a number
was measured on, and Spot is a statement too. A job collected by ``--attach``
carries the capacity of its own persisted ``job.json``
(:func:`klayout_tools.sim_batch._submitted_job_config`), never the local
request's, so changing ``batch.capacity`` cannot describe that job falsely.

**Under sharding** (``shards`` given: a corner resume or a deck ``--attach
<map>``), the fleet-level capacity is the one every reported shard confirms
from its own job. A shard that reported none (lost, held back) has no
opinion; shards that disagree leave the fleet level to each ``fleet[]`` /
``shards[]`` member, which keeps its own.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from ._batch_common import set_shared_launch_limit

if TYPE_CHECKING:
    from .sim_batch import BatchConfig


def set_shared_capacity(
    environment: dict[str, Any], shards: Sequence[dict[str, Any] | None]
) -> None:
    """Set ``environment["capacity"]`` to the capacity every reported shard
    confirms; drop the key when the reported shards disagree."""
    chosen = {entry["capacity"] for entry in shards if entry and entry.get("capacity")}
    if len(chosen) == 1:
        environment["capacity"] = chosen.pop()
    elif chosen:
        environment.pop("capacity", None)


def launch_fields(
    config: BatchConfig,
    include_concurrency: bool = False,
    shards: Sequence[dict[str, Any] | None] | None = None,
) -> dict[str, Any]:
    """The fields one job's ``environment.remote`` shares with every other
    job launched from ``config``.

    ``capacity`` for a verb that selects one; ``image_profile`` when one is
    named; ``max_launch_attempts`` at the fleet level only when every
    supplied shard confirms it (without ``shards``, the configured limit);
    ``max_concurrent_jobs`` only when ``include_concurrency`` and set.
    ``shards`` is the run's per-job environments or shard summaries.
    """
    fields: dict[str, Any] = {}
    if config.capacity is not None:
        fields["capacity"] = config.capacity
    if config.image_profile is not None:
        fields["image_profile"] = config.image_profile
    if shards is not None:
        set_shared_capacity(fields, shards)
        set_shared_launch_limit(fields, shards)
    elif config.max_launch_attempts is not None:
        fields["max_launch_attempts"] = config.max_launch_attempts
    if include_concurrency and config.max_concurrent_jobs is not None:
        fields["max_concurrent_jobs"] = config.max_concurrent_jobs
    return fields
