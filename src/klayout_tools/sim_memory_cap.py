"""Memory-aware ``local-parallel`` pool cap and the effective-pool report
(issue #8348).

The ``local-parallel`` pool is otherwise sized from cores alone
(``sim._default_max_workers``, or the batch command's
``--max-workers "$EDA_PHYSICAL_CORES"``). A deck whose ``ngspice -b`` peaks
near 5 GB RSS then runs eight-wide on a 32 GiB instance and is OOM-killed.
klt cannot know a deck's footprint, so the bound is opt-in: the request
declares ``options.mem_per_worker_mb`` and the host that actually runs the
pool -- this one for ``local-parallel``, the job instance for
``remote``/``batch`` (which re-run ``klt sim --backend local-parallel`` from
the forwarded request) -- divides its own available memory by it.

The cap only ever lowers a pool: it is applied after the host's
``$KLT_SIM_MAX_WORKERS`` clamp, to an explicit ``max_workers`` and to the
CPU-derived default alike. Unset, nothing here changes the pool.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ._jsonnum import is_finite_number
from .sim_errors import SimError

#: Where Linux reports memory. Injectable so tests need no real memory.
MEMINFO_PATH = "/proc/meminfo"

#: Bytes per ``mem_per_worker_mb`` unit: MiB, the unit ``ps``/``top``
#: report RSS in and the unit ``/proc/meminfo`` uses (kB = KiB).
MB = 1024 * 1024

#: Memory held back from the pool before dividing by the per-worker
#: footprint: the kernel's own reserve, this ``klt`` process and its
#: interpreter, the page cache the corners' rawfile writes go through, and
#: overshoot past a measured peak (a declared ``mem_per_worker_mb`` is
#: usually one observed ``peak_rss_bytes``, not a bound). 2 GiB keeps a
#: 32 GiB instance at six 4.84 GB workers, where the observed failure ran
#: eight.
HEADROOM_BYTES = 2 * 1024 * MB


def validate_mem_per_worker_mb(value: Any) -> int | float | None:
    """Validate ``options.mem_per_worker_mb``: absent, or a positive number
    (``SimError``, exit 1, the ``options.max_workers`` style otherwise)."""
    if value is None:
        return None
    if not is_finite_number(value) or value <= 0:
        raise SimError("options.mem_per_worker_mb must be a positive number")
    return value


def read_meminfo_bytes(path: str = MEMINFO_PATH) -> dict[str, int]:
    """Every ``/proc/meminfo`` field in ``path`` in bytes (kB -> bytes);
    empty when the file is unreadable (non-Linux hosts have no
    ``/proc/meminfo``)."""
    fields: dict[str, int] = {}
    try:
        with open(path, encoding="ascii", errors="replace") as handle:
            for line in handle:
                name, _, rest = line.partition(":")
                parts = rest.split()
                if parts and parts[0].isdigit():
                    fields[name.strip()] = int(parts[0]) * 1024  # kB -> bytes
    except OSError:
        return {}
    return fields


def read_available_bytes(path: str = MEMINFO_PATH) -> int | None:
    """``MemAvailable`` (fallback ``MemTotal``) from ``path`` in bytes, or
    ``None`` when the file is unreadable or carries neither field (non-Linux
    hosts have no ``/proc/meminfo``)."""
    fields = read_meminfo_bytes(path)
    return fields.get("MemAvailable", fields.get("MemTotal"))


def memory_worker_cap(
    mem_per_worker_mb: float, available_bytes: int, *, concurrent_pools: int = 1
) -> int:
    """Workers that fit: ``floor((available - headroom) / per_worker)``,
    shared across ``concurrent_pools`` pools on this box, floored at one."""
    usable = available_bytes - HEADROOM_BYTES
    fit = int(usable // (mem_per_worker_mb * MB)) if usable > 0 else 0
    return max(1, fit // max(1, concurrent_pools))


def resolve_pool(
    backend: str,
    max_workers: int | None,
    options: dict[str, Any],
    hosts: int | None,
    *,
    resolve: Callable[[int | None], int] | None = None,
    notice: Callable[[str], None] | None = None,
    meminfo_path: str | None = None,
) -> tuple[int | None, dict[str, Any]]:
    """Apply the memory cap to the sweep's pool once, up front, and say how
    wide it is.

    Returns ``(max_workers, environment_fields)``. ``max_workers`` is the
    caller's value unless the memory cap lowered the pool, in which case it
    is the capped width (so every later ``resolve`` -- per shard, and the
    thread-count rule -- sees the same number without re-reading memory).
    ``environment_fields`` is the additive ``environment.max_workers`` (``1``
    for ``local``, the resolved pool for ``local-parallel``) plus
    ``mem_per_worker_mb``/``memory_cap`` when the option was given; empty for
    the off-host backends, whose worker reports its own pool.

    ``resolve`` defaults to ``sim._resolve_max_workers`` (default + host
    clamp) and ``notice`` to the per-sweep deduped ``sim._worker_cap_notice``.
    ``hosts`` > 1 on ``local-parallel`` runs that many pools at once on this
    box, so the memory is shared among them.
    """
    from . import sim

    resolve = resolve or sim._resolve_max_workers
    notice = notice or sim._worker_cap_notice
    meminfo_path = meminfo_path or MEMINFO_PATH
    mem_per_worker_mb = validate_mem_per_worker_mb(options.get("mem_per_worker_mb"))
    if backend not in ("local", "local-parallel"):
        return max_workers, {}
    if backend == "local":
        return max_workers, {"max_workers": 1}
    pool = resolve(max_workers)
    if mem_per_worker_mb is None:
        return max_workers, {"max_workers": pool}
    env: dict[str, Any] = {"mem_per_worker_mb": mem_per_worker_mb}
    available = read_available_bytes(meminfo_path)
    if available is None:
        notice(
            f"klt: notice: options.mem_per_worker_mb={mem_per_worker_mb:g} "
            f"ignored: {meminfo_path} is unreadable on this host; the "
            f"local-parallel worker pool stays {pool}."
        )
        return max_workers, {"max_workers": pool, **env}
    cap = memory_worker_cap(mem_per_worker_mb, available, concurrent_pools=hosts or 1)
    env["memory_cap"] = {"workers": cap, "available_bytes": available}
    if cap >= pool:
        return max_workers, {"max_workers": pool, **env}
    notice(
        f"klt: notice: max_workers={pool} needs more than this host's "
        f"{available} available bytes at options.mem_per_worker_mb="
        f"{mem_per_worker_mb:g}; capping the local-parallel worker pool to "
        f"{cap}."
    )
    return cap, {"max_workers": cap, **env}


def resolve_deck_pool(
    backend: str, max_workers: int | None, options: dict[str, Any]
) -> tuple[int, dict[str, Any]]:
    """The deck-list pool (issue #8373): :func:`resolve_pool` for the path
    that runs its units in this process and so needs the width itself, not
    only the cap. Returns the width to build the unit pool with -- ``1`` on
    ``local``, otherwise the ``max_workers`` :func:`resolve_pool` reports
    (the request or the CPU default, the ``$KLT_SIM_MAX_WORKERS`` clamp,
    then the memory cap) -- and that same ``environment`` block for the deck
    report. An off-host backend has no pool on the client -- the worker
    resolves its own from the forwarded option -- and yields ``(0, {})``.

    A deck run is one sweep, so the clamp notices are deduped per call
    (``sim._reset_worker_cap_notices``, as ``run_sim`` does for corners)
    rather than once per process.
    """
    from . import sim

    sim._reset_worker_cap_notices()
    _, environment = resolve_pool(backend, max_workers, options, None)
    return environment.get("max_workers", 0), environment
