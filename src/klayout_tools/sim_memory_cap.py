"""Memory-aware ``local-parallel`` pool cap and the effective-pool report
(issue #8348).

The ``local-parallel`` pool is otherwise sized from cores alone
(``_default_max_workers``, or the batch command's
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

import os
import threading
from collections.abc import Callable
from typing import Any

from . import _warn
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


#: Assumed ngspice worker-thread count used to derive the ``local-parallel``
#: backend's conservative default ``max_workers`` -- see :func:`_default_max_workers`.
#: Each ``ngspice -b`` process is itself internally multi-threaded (BLAS/matrix
#: solve), so a naive one-worker-per-corner pool oversubscribes a small box
#: immediately (see #253/#168's design note); this factor is a deliberately
#: conservative estimate, not a measured value.
_ASSUMED_THREADS_PER_NGSPICE = 8

#: Host-level upper bound on the ``local-parallel`` worker pool (issue #2286),
#: read from the environment rather than from any request document: the box a
#: sweep happens to land on is a property of the *host*, not of the design
#: being simulated, and the callers that oversubscribe a shared box (this
#: package's own test suite, agent-driven runs) are exactly the ones that never
#: pass ``--max-workers``. Set it once in the shared box's environment and
#: every entry point -- CLI, library call, ``pytest`` -- is bounded by it. See
#: :func:`host_max_workers_cap` and docs/cli/sim.md's "Useful on a
#: workstation, harmful on a shared worker" section.
MAX_WORKERS_ENV = "KLT_SIM_MAX_WORKERS"

#: Clamp notices already printed for the sweep in progress, plus its guard --
#: see :func:`_worker_cap_notice`/:func:`reset_worker_cap_notices`.
_WORKER_CAP_NOTICES_EMITTED: set[str] = set()
_WORKER_CAP_NOTICE_LOCK = threading.Lock()


def host_max_workers_cap() -> int | None:
    """The host-level ``local-parallel`` worker cap, or ``None`` when unset.

    Read from ``$KLT_SIM_MAX_WORKERS`` (:data:`MAX_WORKERS_ENV`) on every
    call -- never cached at import time -- so a library caller that sets the
    variable between two sweeps gets the new cap,
    and so a test can set/clear it (``monkeypatch.setenv``/``delenv``)
    without any reset hook. Unset (or set to the empty/whitespace-only
    string, which is what ``KLT_SIM_MAX_WORKERS=`` in a shell env file
    produces) means "no cap": behaviour is then byte-identical to before
    issue #2286.

    Applies to whichever box is actually running the worker pool: the
    ``remote``/``batch`` backends re-invoke ``klt sim --backend
    local-parallel`` on the provisioned instance, where *that* host's own
    environment decides the cap -- the caller's cap describes the caller's
    box and deliberately does not travel with the job.

    A value that is not a positive integer is an **application error**
    (:class:`SimError`, exit 1), deliberately matching how ``run_sim``
    validates an explicit ``options.max_workers``/``--max-workers`` -- a
    typo'd cap that silently degraded to "uncapped" would defeat the entire
    point of setting it on a shared box.
    """
    raw = os.environ.get(MAX_WORKERS_ENV)
    if raw is None or not raw.strip():
        return None
    try:
        cap = int(raw.strip(), 10)
    except ValueError:
        cap = 0
    if cap < 1:
        raise SimError(f"{MAX_WORKERS_ENV} must be a positive integer (got {raw!r})")
    return cap


def _worker_cap_notice(message: str) -> None:
    """Print a clamp notice to stderr at most once per sweep.

    Deduplicated on the message itself (reset per sweep by
    :func:`reset_worker_cap_notices`) because ``hosts > 1`` re-enters
    the local-parallel runner once per shard, from several threads at
    once -- the caller asked for one oversized pool, so they get one notice,
    not one per shard. stderr rather than the report body so a caller piping
    ``--format json`` to a file still sees it on the terminal, the same
    convention ``_provenance._warn_klayout_version_mismatch`` follows.
    """
    with _WORKER_CAP_NOTICE_LOCK:
        if message in _WORKER_CAP_NOTICES_EMITTED:
            return
        _WORKER_CAP_NOTICES_EMITTED.add(message)
    _warn.warn(message)


def reset_worker_cap_notices() -> None:
    """Clear the per-sweep clamp-notice dedupe set (see
    :func:`_worker_cap_notice`). Called once at the start of each sweep, so
    a long-lived process running several sweeps is told about the clamp once
    per sweep rather than once per process."""
    with _WORKER_CAP_NOTICE_LOCK:
        _WORKER_CAP_NOTICES_EMITTED.clear()


def _default_max_workers() -> int:
    """Conservative default worker count for the ``local-parallel`` backend.

    Each ``ngspice -b`` process is itself internally multi-threaded (matrix
    solve/BLAS), so naive one-worker-per-corner on a small box oversubscribes
    immediately (see #253/#168's design note). The default divides the local
    CPU count by :data:`_ASSUMED_THREADS_PER_NGSPICE`, floored to at least 1
    worker -- useful headroom on a workstation, but callers running on a
    shared/CI box should still set ``options.max_workers``/``--max-workers``
    explicitly (see docs/cli/sim.md's shared-worker warning); ``local``
    remains the default backend everywhere for exactly that reason.

    A host-level ``$KLT_SIM_MAX_WORKERS`` cap (issue #2286), when set, bounds
    this derived default too -- silently, since nobody asked for a specific
    number here. The clamp notice is reserved for the case where a caller
    *did* ask (:func:`resolve_max_workers`).
    """
    cpu_count = os.cpu_count() or 1
    default = max(1, cpu_count // _ASSUMED_THREADS_PER_NGSPICE)
    cap = host_max_workers_cap()
    return default if cap is None else min(default, cap)


def resolve_max_workers(max_workers: int | None) -> int:
    """Final ``local-parallel`` pool size: ``min(requested_or_default, cap)``.

    The single place both worker-count paths converge (issue #2286): the
    "nothing given" default from :func:`_default_max_workers` (already capped
    there) and an explicit ``options.max_workers``/``--max-workers``, which
    is clamped **here**. An over-cap request is clamped rather than refused --
    the caller's number is a preference about this sweep, the cap is a fact
    about the box, and failing a sweep outright over a preference would be a
    worse outcome than running it slightly slower -- but the clamp is never
    silent: see :func:`_worker_cap_notice`.
    """
    if max_workers is None:
        return _default_max_workers()
    cap = host_max_workers_cap()
    if cap is not None and max_workers > cap:
        _worker_cap_notice(
            f"klt: notice: max_workers={max_workers} exceeds this host's "
            f"{MAX_WORKERS_ENV}={cap} cap; clamping the local-parallel worker "
            f"pool to {cap}."
        )
        return cap
    return max_workers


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

    ``resolve`` defaults to ``resolve_max_workers`` (default + host
    clamp) and ``notice`` to the per-sweep deduped ``_worker_cap_notice``.
    ``hosts`` > 1 on ``local-parallel`` runs that many pools at once on this
    box, so the memory is shared among them.
    """
    resolve = resolve or resolve_max_workers
    notice = notice or _worker_cap_notice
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
    (``reset_worker_cap_notices``, as ``run_sim`` does for corners)
    rather than once per process.
    """
    reset_worker_cap_notices()
    _, environment = resolve_pool(backend, max_workers, options, None)
    return environment.get("max_workers", 0), environment
