"""Effective ngspice init-file provenance for ``klt sim`` (issue #5648).

ngspice reads one ``.spiceinit`` -- the run directory's, else
``$HOME/.spiceinit`` -- and a run-directory file *replaces* the home one
rather than merging with it. Which file was in effect changes results (e.g.
``set wnflag=1`` decides whether ``W`` is total or per-finger width), yet it
was the one input that changes numbers and was absent from the report.

:func:`effective_init` reports what ngspice will actually read, as
``environment.ngspice_init``: ``{source, lines, sha256}``. ``source`` is a
path-free label on purpose -- the block is committed evidence and an absolute
``$HOME`` path names the resolving machine's home directory (the same rule
``provenance.pdk.ambiguous_sources`` follows). The path is named only in
the stderr warnings from :func:`warn`, and there as ``~/.spiceinit`` (issue
#8975) -- never as the expanded ``$HOME``, which would put the same user name
on a channel consumers commit beside the report.

The batch runner that applies deck-list ``options.ngspice_init`` without
recording this block is :mod:`klayout_tools.sim_deck_init_provenance`'s
concern (issue #11353).

A collected corner-mode ``batch`` run knows more than ``runner``: each job's
worker reports the init file it resolved (``environment.remote``'s
``worker_environment.ngspice_init``). :func:`observe_batch_init` surfaces that
observation as ``environment.ngspice_init.observed`` -- only when every job
behind the report, including the earlier jobs of corners ``--resume`` reused,
reported the same one -- and warns when a job read no init file at all (issue
#11663).
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterable, Sequence
from typing import Any

from . import _warn, sim_batch_reuse
from ._home_path import home_relative
from .sim_batch_contract_worker import bounded_ngspice_init
from .sim_batch_fleet_rollups import job_records
from .sim_batch_hints import is_model_selection_abort
from .sim_errors import SimError

#: ``source`` values. ``runner`` is for off-host backends: the init file is
#: resolved by the worker, which this client cannot observe.
SOURCES = ("request", "thread_pin", "home", "none", "runner")


BATCH_INIT_UNVERIFIED = "batch_ngspice_init_unverified"
MODEL_SELECTION_INIT_HINT = "ngspice_model_selection_init_hint"


def validate_ngspice_init(value: Any) -> tuple[str, ...]:
    """Preserve the order, whitespace and duplicates in requested init lines."""
    if value is None:
        return ()
    if not isinstance(value, (list, tuple)):
        raise SimError(
            "options.ngspice_init must be an array of ngspice .spiceinit "
            'line strings (e.g. ["set ngbehavior=hsa"])'
        )
    lines: list[str] = []
    for entry in value:
        if not isinstance(entry, str) or not entry.strip():
            raise SimError(
                "options.ngspice_init entries must be non-empty ngspice "
                "init-line strings"
            )
        lines.append(entry)
    return tuple(lines)


def _serialize_lines(lines: Iterable[str]) -> bytes:
    return "".join(line + "\n" for line in lines).encode("utf-8")


def write_spiceinit(run_dir: str, ngspice_init: tuple[str, ...]) -> None:
    """Write the init file ngspice reads from its working directory.

    An empty request removes a stale file left by a previous run that kept
    artifacts in the same directory, restoring ngspice's home-file lookup.
    """
    spiceinit_path = os.path.join(run_dir, ".spiceinit")
    if not ngspice_init:
        if os.path.isfile(spiceinit_path):
            os.remove(spiceinit_path)
        return
    with open(spiceinit_path, "wb") as handle:
        handle.write(_serialize_lines(ngspice_init))


def write_deck_spiceinit(unit_dir: str, lines: tuple[str, ...]) -> None:
    """Write the init klt generates for a deck unit ahead of the unit's own.

    A deck may stage its own ``.spiceinit`` (``options.ngspice_init`` set
    beside it is refused), and a run-directory file *replaces* the home one:
    overwriting the staged file would drop its lines, leaving it alone would
    drop the pin (issue #9908). Neither side is dropped. ``lines`` -- the
    #3619 thread pin, then the declared lines -- go first and the staged
    file's bytes follow verbatim, so a staged line overrides the pin exactly
    as a declared one does. Only called with ``lines`` set.
    """
    spiceinit_path = os.path.join(unit_dir, ".spiceinit")
    staged = b""
    if os.path.isfile(spiceinit_path):
        with open(spiceinit_path, "rb") as handle:
            staged = handle.read()
    with open(spiceinit_path, "wb") as handle:
        handle.write(_serialize_lines(lines))
        handle.write(staged)


def home_spiceinit_path() -> str:
    return os.path.join(os.path.expanduser("~"), ".spiceinit")


def _read_home() -> bytes | None:
    """Bytes of a readable ``$HOME/.spiceinit``; ``None`` when absent or
    unreadable (ngspice reads nothing from a file it cannot open)."""
    try:
        with open(home_spiceinit_path(), "rb") as handle:
            return handle.read()
    except OSError:
        return None


def _digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _lines_digest(lines: tuple[str, ...] | list[str]) -> str:
    return _digest(_serialize_lines(lines))


def default_threads_per_worker(concurrent_workers: int, engine: str) -> int | None:
    """Pin shared pools, and lone ngspice workers on an oversubscribed host."""
    if concurrent_workers > 1:
        return 1
    if concurrent_workers == 1 and engine == "ngspice":
        try:
            load = os.getloadavg()[0]
        except (AttributeError, OSError):  # Unavailable on some hosts.
            return None
        cpus = os.cpu_count()
        if cpus is not None and load > cpus:
            return 1
    return None


def with_thread_pin(
    ngspice_init: tuple[str, ...], threads_per_worker: int | None, engine: str
) -> tuple[str, ...]:
    """Also pin the thread count through ``.spiceinit`` (issue #3619).

    ``OMP_NUM_THREADS`` alone did not stop ngspice-46 from oversubscribing
    on the batch fleet, while ``set num_threads=1`` did. The pin line goes
    first so a user ``options.ngspice_init`` line still wins; a netlist
    ``.control`` ``set num_threads`` runs later still.
    """
    if threads_per_worker is None or engine == "xyce":
        return ngspice_init
    return (f"set num_threads={threads_per_worker}", *ngspice_init)


def effective_init(
    declared: tuple[str, ...],
    written: tuple[str, ...],
    *,
    engine: str,
    offhost: bool,
) -> dict[str, Any] | None:
    """The ``environment.ngspice_init`` block.

    ``declared`` is the validated ``options.ngspice_init``; ``written`` is
    what klt writes to the run directory's ``.spiceinit`` (declared lines
    plus the #3619 thread pin) -- ``source`` follows ``written``, never
    ``declared``, so a declared option that reached no file is not reported.
    ``None`` for Xyce, which has no init-file lookup.
    """
    if engine == "xyce":
        return None
    if offhost:
        return {"source": "runner", "lines": None, "sha256": None}
    if written:
        return {
            "source": "request" if declared else "thread_pin",
            "lines": list(written),
            "sha256": _lines_digest(written),
        }
    home = _read_home()
    if home is None:
        return {"source": "none", "lines": None, "sha256": None}
    return {"source": "home", "lines": None, "sha256": _digest(home)}


def warning_for(block: dict[str, Any] | None) -> str | None:
    """The stderr warning for ``block``, or ``None`` when no
    ``$HOME/.spiceinit`` is in play (the ordinary case). The ambient file is
    named as ``~/.spiceinit`` (issue #8975), never by its expanded path."""
    if not block or block["source"] in ("runner", "none"):
        return None
    path = home_relative(home_spiceinit_path())
    if block["source"] == "home":
        return (
            f"klt: warning: this run reads the ambient init file {path} "
            "(options.ngspice_init is not declared), so its results depend "
            "on this host's settings. Declare the needed lines in "
            "options.ngspice_init to make the request self-contained."
        )
    if _read_home() is None:
        return None
    return (
        f"klt: warning: klt wrote its own .spiceinit for this run, which "
        f"replaces (does not merge with) the ambient init file {path}; "
        "settings only that file holds were not applied. Declare the needed "
        "lines in options.ngspice_init."
    )


def warn(block: dict[str, Any] | None) -> None:
    message = warning_for(block)
    if message is not None:
        _warn.warn(message)


def record(
    declared: tuple[str, ...],
    threads_per_worker: int | None,
    engine: str,
    offhost: bool,
) -> dict[str, Any] | None:
    """Build ``environment.ngspice_init`` for a run and emit its warning."""
    block = effective_init(
        declared,
        with_thread_pin(declared, threads_per_worker, engine),
        engine=engine,
        offhost=offhost,
    )
    warn(block)
    return block


def _batch_job_init_identity(member: dict[str, Any], declared: tuple[str, ...]) -> str:
    """Compare the worker's recorded request file with these effective init lines."""
    worker = member.get("worker_environment")
    if not isinstance(worker, dict):
        return "unverified"
    observed = worker.get("ngspice_init")
    if not isinstance(observed, dict) or observed.get("source") != "request":
        return "unverified"
    lines = observed.get("lines")
    pinned = with_thread_pin(declared, worker.get("threads_per_worker"), "ngspice")
    if lines in (list(declared), list(pinned)) and observed.get(
        "sha256"
    ) == _lines_digest(lines):
        return "digest_reported"
    return "unverified"


def batch_init_diagnostic(
    backend: str, engine: str, declared: tuple[str, ...], remote: dict[str, Any] | None
) -> dict[str, Any] | None:
    """Qualify init evidence on corner-mode batch collection (issue #7368)."""
    if backend != "batch" or engine != "ngspice" or not declared:
        return None
    remote = remote or {}
    fleet = remote.get("fleet")
    members: list[tuple[int | None, Any]] = (
        list(enumerate(fleet))
        if isinstance(fleet, list) and fleet
        else [(None, remote)]
    )
    jobs = []
    for index, entry in members:
        member = entry if isinstance(entry, dict) else {}
        jobs.append(
            {
                "job_id": member.get("job_id"),
                "fleet_index": index,
                "request_identity": _batch_job_init_identity(member, declared),
            }
        )
    return {
        "code": BATCH_INIT_UNVERIFIED,
        "severity": "warning",
        "feature": "options.ngspice_init",
        "simulator_application": "unverified",
        "jobs": jobs,
        "message": (
            "Worker reports do not confirm that ngspice applied options.ngspice_init. "
            "Jobs marked digest_reported reported the requested init contents. "
            "For jobs marked unverified, the request identity is also unknown."
        ),
    }


def report_init_diagnostic(
    backend: str,
    engine: str,
    declared: tuple[str, ...],
    remote: dict[str, Any] | None,
    corners: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Explain a declared batch init or suggest one on a model-selection abort."""
    if declared:
        return batch_init_diagnostic(backend, engine, declared, remote)
    if engine != "ngspice" or backend not in (
        "local",
        "local-parallel",
        "remote",
        "batch",
    ):
        return None
    return _model_selection_hint(
        diagnostic
        for corner in corners
        if corner.get("status") == "error"
        for diagnostic in corner.get("diagnostics", [])
    )


def _model_selection_hint(
    diagnostics: Iterable[dict[str, Any]],
) -> dict[str, Any] | None:
    if not any(is_model_selection_abort(diagnostic) for diagnostic in diagnostics):
        return None
    return {
        "code": MODEL_SELECTION_INIT_HINT,
        "severity": "warning",
        "feature": "options.ngspice_init",
        "message": (
            "ngspice could not select a model. If this library needs a "
            "compatibility mode, declare the required lines in options.ngspice_init "
            "(for example, set ngbehavior=hsa for an HSPICE-style library). "
            "See docs/cli/sim.md under ngspice's working directory and .spiceinit."
        ),
    }


def add_deck_init_hints(report: dict, declared: tuple[str, ...]) -> dict:
    """Qualify failed deck units, including units collected from older workers."""
    if declared:
        return report
    for unit in report.get("units", []):
        if unit.get("status") != "error":
            continue
        diagnostics = unit.get("diagnostics", [])
        if any(d.get("code") == MODEL_SELECTION_INIT_HINT for d in diagnostics):
            continue
        if hint := _model_selection_hint(diagnostics):
            diagnostics.append(hint)
    return report


def observed_members(
    remote: dict[str, Any] | None, reused: Sequence[dict[str, Any] | None] = ()
) -> list[dict[str, Any] | None]:
    """The bounded init blocks behind a corner-mode batch report (issue
    #11663): one per job record of ``remote``
    (:func:`~klayout_tools.sim_batch_fleet_rollups.job_records`), each read
    from that job's own ``worker_environment`` and bounded again on the way, so
    ``source`` is a path-free label; then ``reused``, one per corner an
    earlier job produced (:func:`~klayout_tools.sim_batch_reuse.reused_ngspice_init`).
    ``None`` marks a job without a usable observation -- lost, missing, legacy,
    Xyce or malformed -- including each ``unfinished_shards[]`` entry, a job
    ``--collect-partial`` left uncollected."""
    blocks = [
        bounded_ngspice_init(record.get("worker_environment")) if record else None
        for record in job_records(remote)
    ]
    unfinished = (remote or {}).get("unfinished_shards")
    if isinstance(unfinished, list):
        blocks.extend([None] * len(unfinished))
    return [*blocks, *reused]


def observed_init(
    remote: dict[str, Any] | None, reused: Sequence[dict[str, Any] | None] = ()
) -> dict[str, Any] | None:
    """``environment.ngspice_init.observed`` of a corner-mode batch report: the
    worker's ``{source, lines, sha256}`` when every job behind it reported the
    same one. ``None`` when a job is unobserved, the jobs differ or there is no
    job record at all, so no one member's value stands for the whole run -- the
    per-job blocks stay on ``environment.remote``
    (``worker_environment.ngspice_init`` of the single job or of each
    ``fleet[]`` member). No client value is ever substituted."""
    blocks = observed_members(remote, reused)
    if not blocks or blocks[0] is None or any(block != blocks[0] for block in blocks):
        return None
    return blocks[0]


def batch_none_warning(
    backend: str,
    engine: str,
    declared: tuple[str, ...],
    remote: dict[str, Any] | None,
    reused: Sequence[dict[str, Any] | None] = (),
) -> str | None:
    """The stderr warning for an ngspice batch report one of whose workers read
    no init file (issue #11663): ``None`` when the request declares
    ``options.ngspice_init`` lines, the engine is Xyce, the backend is not
    ``batch``, or no job reported ``none`` -- an unobserved job never warns.
    Names the option, never a home directory."""
    if backend != "batch" or engine != "ngspice" or declared:
        return None
    members = observed_members(remote, reused)
    if not any(block and block["source"] == "none" for block in members):
        return None
    return (
        "klt: warning: a worker on this batch run read no init file from the "
        "request or its home directory. Declare the needed lines in "
        "options.ngspice_init to make the request self-contained."
    )


def observe_batch_init(
    block: dict[str, Any] | None,
    run: Any,
    backend: str,
    remote: dict[str, Any] | None,
    reused: dict[str, dict[str, Any]],
    checkpoint: Any,
) -> dict[str, Any] | None:
    """``block`` -- the client's ``environment.ngspice_init`` -- as a
    corner-mode ``batch`` run reports it (issue #11663): the ``runner`` block
    plus ``observed`` (:func:`observed_init`), and the no-init warning
    (:func:`batch_none_warning`) emitted once for the run. ``run`` is the
    resolved request, ``reused`` the corners an earlier run produced, by id,
    and ``checkpoint`` the run's, for what their workers reported."""
    if backend != "batch":
        return block
    earlier = sim_batch_reuse.reused_ngspice_init(reused, checkpoint)
    declared = run.ngspice_init_lines
    if warning := batch_none_warning(backend, run.engine, declared, remote, earlier):
        _warn.warn(warning, once=True)
    if not block:
        return block
    return {**block, "observed": observed_init(remote, earlier)}
