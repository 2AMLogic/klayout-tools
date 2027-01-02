"""Memory-kill classification for the ``engine_killed`` diagnostic (issue
#8357).

``engine_killed`` fires for any signal the harness did not send, and its
message names three equally weighted causes: the OOM killer, a host reaper,
a reclaimed worker. Nothing says which. This module lets a ``SIGKILL`` corner
say whether a memory kill is the likely cause -- on stated evidence only,
never on a guess -- and adds the pool width and host memory to the message
either way.

Two bases, tried in order; the first that applies wins:

``kernel_oom_counter`` (**reported**)
    The host's own OOM-kill counter rose between the samples taken right
    before and right after the engine ran: cgroup v2 ``memory.events``
    ``oom_kill`` (fallback v1 ``memory.oom_control``). Host/cgroup-wide, not
    per-unit: under a pool a sibling's kill reads the same, so the message
    says an OOM kill occurred on this host/cgroup during the run, never that
    it was this unit. Both samples come from the **same file**: the first
    picks the nearest readable counter and the second re-reads that file
    (:class:`Watch`), never whichever is nearest at that moment -- an
    ancestor's count includes its descendants', so a leaf turning unreadable
    mid-run must not hand the comparison its parent's larger count. An
    unreadable counter (non-Linux, a cgroup without the memory controller, an
    unverified fleet AMI, a file gone between the samples) silently falls
    through.
``declared_footprint_exceeds_host`` (**inferred**, "probable")
    No kernel evidence, but ``workers x options.mem_per_worker_mb`` exceeds
    the host's available memory. Computable only when the request declared
    ``mem_per_worker_mb`` (klt invents no default footprint, issue #8348).
    By that cap's construction this is reachable only when its floor engaged
    (a single declared worker larger than the host) or the cap was not
    applied.

Neither basis names a victim unit or an RSS: under a pool ``RUSAGE_CHILDREN``
is process-wide, so per-unit RSS at death is not attributable
(``sim_peak_rss``).
"""

from __future__ import annotations

import dataclasses
import os
from typing import Any, NamedTuple

from . import sim_memory_cap as sim_memory_cap

#: Where Linux mounts the cgroup hierarchy and names this process's place in
#: it. Injectable so tests need no real cgroup.
CGROUP_MOUNT = "/sys/fs/cgroup"
CGROUP_PROC_PATH = "/proc/self/cgroup"

#: The cgroup v1 fallback, read only when no v2 ``memory.events`` is readable.
V1_OOM_CONTROL_PATH = "/sys/fs/cgroup/memory/memory.oom_control"
V2_EVENTS_NAME = "memory.events"
COUNTER_FIELD = "oom_kill"

#: The OOM killer's signal. Any other signal is a crash or a deliberate kill
#: and is never classified as a memory kill.
OOM_KILL_SIGNAL = "SIGKILL"

KERNEL_OOM_COUNTER = "kernel_oom_counter"
DECLARED_FOOTPRINT_EXCEEDS_HOST = "declared_footprint_exceeds_host"

#: Today's generic cause list, kept verbatim after the pool/memory text.
GENERIC_CAUSE = "e.g. the OOM killer, a host reaper, or a reclaimed worker"

GIB = 1024**3


@dataclasses.dataclass(frozen=True)
class Context:
    """What the corner runner knows about the pool a killed unit ran in,
    bound once per sweep by :func:`bind_context`."""

    workers: int
    mem_per_worker_mb: float | None
    mem_available_bytes: int | None
    mem_total_bytes: int | None

    @property
    def host_memory_bytes(self) -> int | None:
        """The host memory a declared footprint is compared against:
        ``MemAvailable``, falling back to ``MemTotal`` -- the same figure
        :func:`sim_memory_cap.read_available_bytes` hands the pool cap."""
        if self.mem_available_bytes is not None:
            return self.mem_available_bytes
        return self.mem_total_bytes

    @property
    def host_memory_label(self) -> str:
        """Which ``/proc/meminfo`` field :attr:`host_memory_bytes` came from."""
        return "MemAvailable" if self.mem_available_bytes is not None else "MemTotal"

    def declared_footprint_bytes(self) -> float | None:
        """``workers x mem_per_worker_mb`` in bytes; ``None`` unless declared."""
        if self.mem_per_worker_mb is None:
            return None
        return self.workers * self.mem_per_worker_mb * sim_memory_cap.MB

    def footprint_exceeds_host(self) -> bool:
        """Whether the declared footprint is above the host memory. ``False``
        unless the request declared the footprint and memory was readable."""
        footprint = self.declared_footprint_bytes()
        host = self.host_memory_bytes
        return footprint is not None and host is not None and footprint > host

    def memory_text(self) -> str:
        """``"X GiB available of Y GiB"`` from whichever fields were read."""
        if self.mem_available_bytes is not None and self.mem_total_bytes is not None:
            return (
                f"{_gib(self.mem_available_bytes)} available of "
                f"{_gib(self.mem_total_bytes)}"
            )
        if self.mem_total_bytes is not None:
            return f"{_gib(self.mem_total_bytes)} total"
        if self.mem_available_bytes is not None:
            return f"{_gib(self.mem_available_bytes)} available"
        return "unknown"


@dataclasses.dataclass(frozen=True)
class Report:
    """The basis that applied to one killed corner."""

    basis: str
    context: Context
    oom_kill_delta: int | None = None

    def field(self) -> dict[str, Any]:
        """The additive ``corners[].memory_kill`` object."""
        out: dict[str, Any] = {
            "basis": self.basis,
            "workers": self.context.workers,
            "host_memory_bytes": self.context.host_memory_bytes,
        }
        if self.context.mem_per_worker_mb is not None:
            out["mem_per_worker_mb"] = self.context.mem_per_worker_mb
        if self.oom_kill_delta is not None:
            out["oom_kill_delta"] = self.oom_kill_delta
        return out

    def cause(self) -> str:
        """The evidence clause of the diagnostic message."""
        if self.basis == KERNEL_OOM_COUNTER:
            return (
                "reported memory kill: the host's cgroup oom_kill counter "
                f"rose by {self.oom_kill_delta} during the run (an OOM kill "
                "occurred on this host/cgroup; the counter does not name "
                "this unit)"
            )
        per_worker = self.context.mem_per_worker_mb
        footprint = self.context.declared_footprint_bytes()
        if per_worker is None or footprint is None:
            return GENERIC_CAUSE
        host = _gib(self.context.host_memory_bytes)
        return (
            "probable memory kill (inferred, no kernel evidence): the pool's "
            f"declared footprint, {self.context.workers} x {per_worker:g} MiB = "
            f"{_gib(footprint)}, exceeds the host's {host} "
            f"({self.context.host_memory_label}); otherwise e.g. a host reaper "
            "or a reclaimed worker"
        )


def bind_context(
    workers: int,
    request: dict[str, Any],
    *,
    meminfo_path: str | None = None,
) -> Context:
    """Bind the per-sweep context where the pool width is known; the request
    supplies only ``options.mem_per_worker_mb``. Memory is read here, once,
    when the pool is bound -- not per corner -- so every corner of a sweep
    names the same host figures."""
    fields = sim_memory_cap.read_meminfo_bytes(
        meminfo_path or sim_memory_cap.MEMINFO_PATH
    )
    return Context(
        workers=workers,
        mem_per_worker_mb=sim_memory_cap.validate_mem_per_worker_mb(
            (request.get("options") or {}).get("mem_per_worker_mb")
        ),
        mem_available_bytes=fields.get("MemAvailable"),
        mem_total_bytes=fields.get("MemTotal"),
    )


class Counter(NamedTuple):
    """One ``oom_kill`` reading and the file it came from. Two readings are
    comparable only when ``path`` is the same file."""

    path: str
    kills: int


def read_oom_counter(
    *,
    cgroup_proc: str | None = None,
    mount: str | None = None,
    v1_path: str | None = None,
) -> Counter | None:
    """The nearest readable ``oom_kill`` counter, or ``None`` when no
    readable file carries it (the caller then falls through to the next
    basis)."""
    candidates = v2_events_paths(cgroup_proc or CGROUP_PROC_PATH, mount or CGROUP_MOUNT)
    candidates.append(v1_path or V1_OOM_CONTROL_PATH)
    for path in candidates:
        count = _read_counter(path)
        if count is not None:
            return Counter(path, count)
    return None


class Watch:
    """The ``oom_kill`` counter either side of one engine run, classified
    when the run ends (the shape of :class:`sim_peak_rss.RunWatch`).

    Construct it right before the engine launches; that reading fixes the
    file. The second reading re-reads **that file**, never the nearest
    readable one then, so the delta is always one counter's own. :meth:`stop`
    takes it, unless :meth:`engine_gone` already did: a caller with work
    between the engine's end and its classification calls that first, so a
    kill counted during that work is not read as one during the run.
    """

    def __init__(self, context: Context | None) -> None:
        self._context = context
        self._first = read_oom_counter()
        self._after: int | None = None
        self._gone = False
        self._signal: str | None = None
        self.report: Report | None = None

    def engine_gone(self) -> None:
        """Take the second reading: the engine has just been reaped."""
        self._gone = True
        if self._first is not None:
            self._after = _read_counter(self._first.path)

    def stop(self, killed_by_signal: str | None) -> None:
        """Classify the run, taking the second reading if it is still due;
        ``report`` stays ``None`` unless ``SIGKILL`` ended it and a basis
        applies."""
        if not self._gone:
            self.engine_gone()
        before = None if self._first is None else self._first.kills
        self._signal = killed_by_signal
        self.report = classify(
            killed_by_signal, before=before, after=self._after, context=self._context
        )

    def engine_killed(self, engine_name: str, tail_suffix: str) -> dict[str, str]:
        """The ``engine_killed`` diagnostic for the signal :meth:`stop` was
        given (always a signal here)."""
        message = diagnostic_message(
            engine_name, str(self._signal), self.report, self._context
        )
        return {
            "severity": "error",
            "code": "engine_killed",
            "message": message + tail_suffix,
        }


def classify(
    killed_by_signal: str | None,
    *,
    before: int | None,
    after: int | None,
    context: Context | None,
) -> Report | None:
    """The basis for calling ``killed_by_signal`` a memory kill, or ``None``.

    Only ``SIGKILL`` qualifies (the OOM killer's signal; a ``SIGSEGV`` is a
    crash even when a sibling was OOM-killed meanwhile) and only with a
    :class:`Context`: without one nothing is known about the pool, so the
    diagnostic stays exactly what it was. The kernel's counter is tried
    first (reported), then the declared footprint (inferred).
    """
    if killed_by_signal != OOM_KILL_SIGNAL or context is None:
        return None
    delta = _rose_by(before, after)
    if delta is not None:
        return Report(KERNEL_OOM_COUNTER, context, oom_kill_delta=delta)
    if context.footprint_exceeds_host():
        return Report(DECLARED_FOOTPRINT_EXCEEDS_HOST, context)
    return None


def diagnostic_message(
    engine_name: str,
    killed_by_signal: str,
    report: Report | None,
    context: Context | None,
) -> str:
    """The ``engine_killed`` message without the output tail: today's text
    when no basis applies, the evidence clause when one does, and the
    pool/memory text whenever a context is known."""
    head = (
        f"{engine_name} was killed by {killed_by_signal} (not by the harness timeout)"
    )
    cause = GENERIC_CAUSE if report is None else report.cause()
    return f"{head} -- {cause}{pool_text(context)}"


def pool_text(context: Context | None) -> str:
    """``"; pool width N, host memory ..."``; empty without a context."""
    if context is None:
        return ""
    return f"; pool width {context.workers}, host memory {context.memory_text()}"


def corner_field(report: Report | None) -> dict[str, Any]:
    """``{"memory_kill": {...}}`` when a basis applied, else ``{}`` so an
    unclassified corner's record is byte-identical to before."""
    if report is None:
        return {}
    return {"memory_kill": report.field()}


def _rose_by(before: int | None, after: int | None) -> int | None:
    """``after - before`` when both were readable and it is positive."""
    if before is None or after is None:
        return None
    delta = after - before
    return delta if delta > 0 else None


def _gib(value: float | None) -> str:
    if value is None:
        return "unknown"
    return f"{value / GIB:.1f} GiB"


def v2_events_paths(cgroup_proc: str, mount: str) -> list[str]:
    """``memory.events`` of this process's cgroup and each of its ancestors,
    nearest first. The engine is a child of this process, so its kill lands
    in this cgroup's count; an ancestor's count includes its descendants', so
    it catches the kill too when the leaf carries no file. The mount root's
    own ``memory.events`` comes last: on many cgroup v2 hosts (the loom
    workers among them) the root cgroup has none."""
    own = _own_cgroup_path(cgroup_proc)
    return [
        os.path.join(mount, part.lstrip("/"), V2_EVENTS_NAME)
        for part in _with_ancestors(own)
    ]


def _own_cgroup_path(cgroup_proc: str) -> str:
    """The unified-hierarchy path from ``/proc/self/cgroup`` (``0::/a/b``),
    or ``""`` when the file is unreadable or names none."""
    try:
        with open(cgroup_proc, encoding="ascii", errors="replace") as handle:
            for line in handle:
                parts = line.rstrip("\n").split(":", 2)
                if len(parts) == 3 and parts[0] == "0" and parts[1] == "":
                    return parts[2].strip()
    except OSError:
        return ""
    return ""


def _with_ancestors(path: str) -> list[str]:
    """``/a/b`` -> ``["/a/b", "/a", "/"]``; ``""`` -> ``[""]`` (the root)."""
    out = [path]
    while path not in ("", "/"):
        path = path.rpartition("/")[0] or "/"
        out.append(path)
    return out


def _read_counter(path: str) -> int | None:
    """``oom_kill <n>`` from a cgroup counter file; ``None`` when the file
    is unreadable or carries no such line."""
    try:
        with open(path, encoding="ascii", errors="replace") as handle:
            for line in handle:
                parts = line.split()
                if len(parts) == 2 and parts[0] == COUNTER_FIELD:
                    return int(parts[1]) if parts[1].isdigit() else None
    except (OSError, ValueError):
        return None
    return None
