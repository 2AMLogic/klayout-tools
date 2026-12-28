"""Deck-run resume: skip units whose recorded completion still verifies
(issue #3957).

Split out of `sim_decks.py` when that module reached its per-file size
ceiling (scripts/check_file_size_baseline.py, issue #2766); the resume
lookup, the fold-back into a partial report, the backend gate and the
refusals that precede any submission live here. Unit completion records
(`unit.json`) are written by `sim_decks.run_deck_unit` and read back by
`_find_resumable`.
"""

from __future__ import annotations

import os
from typing import Any

from . import (
    _digest,
    _warn,
    sim_batch_observer,
    sim_batch_pdk,
    sim_batch_shards,
    sim_decks_record,
)
from .sim_batch_knobs import _resolve_capacity
from .sim_errors import SimError


def refuse(request: dict[str, Any], resume: bool | None, backend: str) -> None:
    """Refuse ``--resume``/``options.resume`` for a deck-list request before
    anything is submitted or written: on ``remote``, which has no resume, and
    combined with a required PDK revision match (issue #9399) -- a completion
    record does not say which PDK revision its worker used, so a skipped unit
    could not be graded."""
    if not resume or sim_batch_observer.capacity_retry_report() is not None:
        return
    if backend == "remote":
        raise SimError(
            "--resume/options.resume is not yet supported for deck-list "
            "requests on backend 'remote' -- use backend 'local', "
            "'local-parallel' or 'batch'"
        )
    if sim_batch_pdk.require_pdk_match_requested(request):
        raise SimError(
            "--resume/options.resume cannot be combined with "
            "--require-pdk-match/options.require_pdk_match for a deck-list "
            "request -- a completion record does not say which PDK revision "
            "its worker used"
        )


def refuse_async(resume: bool, detached: bool) -> None:
    """Refuse ``--resume`` on a ``--submit-only`` or ``--attach`` run."""
    if resume and detached:
        raise SimError(
            "--resume/options.resume cannot be combined with --submit-only or "
            "--attach for a deck-list request -- the submitted job is one "
            "unit of work that is collected whole"
        )


def _retry_identity(
    request: dict[str, Any], units: list[dict[str, Any]]
) -> tuple[str, dict[str, str]]:
    """Identify the request and every distinct source staged by the submitter."""
    sources = {
        ref["staged"]
        for unit in units
        for ref in (unit["deck"], *unit["inputs"], *unit["includes"])
    }
    return sim_batch_shards.request_sha256(request), {
        path: _digest.sha256_file_required(path) for path in sources
    }


def tracked_source_digests() -> dict[str, str]:
    """Source path -> digest the member's first attempt verified, or ``{}``
    when no capacity retry is tracked. The staged copy of each is checked
    against it (:mod:`sim_batch_verified_input`), so the bytes uploaded are the
    bytes the identity covered, not whatever the path holds by then."""
    observer = sim_batch_observer.current_job_observer()
    identity = (
        observer.retry_inputs.identity if observer and observer.retry_inputs else None
    )
    if isinstance(identity, tuple) and isinstance(identity[1], dict):
        return identity[1]
    return {}


def _find_resumable(
    units: list[dict[str, Any]],
    *,
    staging_root: str,
    outdir: str,
    engine_version: str | None,
    backend: str,
    hash_host_resolved: bool,
) -> dict[int, dict[str, Any]]:
    """Index -> recorded result for every unit already complete under
    ``outdir``. ``hash_host_resolved`` says whether the files the decks
    leave to the executing host are part of the key
    (:func:`sim_decks_record.unit_input_key`): true where this host is the
    executing host, false on ``batch``, where they are the worker's.

    On ``batch``, a result whose deck loads files the worker resolves
    (``host_resolved``) lists them under ``unverified_files`` (issue #10639):
    this host never sees them, so it cannot tell whether they changed since.
    That holds for every record read from disk, also in a
    ``--retry-interrupted`` pass, where another run may have replaced it."""
    from . import sim_decks

    resumed: dict[int, dict[str, Any]] = {}
    unverified: dict[str, None] = {}
    affected = 0
    for index, unit in enumerate(units):
        key = {
            **sim_decks_record.unit_input_key(
                unit, staging_root=staging_root, hash_host_resolved=hash_host_resolved
            ),
            "engine_version": engine_version,
        }
        done = sim_decks._load_complete_unit(
            unit, unit_dir=os.path.join(outdir, unit["id"]), key=key
        )
        if done is None:
            continue
        if backend == "batch" and unit["host_resolved"]:
            done["unverified_files"] = list(unit["host_resolved"])
            unverified.update(dict.fromkeys(unit["host_resolved"]))
            affected += 1
        resumed[index] = done
    if unverified:
        _warn.warn(
            f"klt sim: notice: --resume reused {affected} finished deck unit(s) "
            "without checking file(s) that only the batch worker can read: "
            f"{', '.join(unverified)}. If one changed, run again without "
            "--resume"
        )
    return resumed


def _apply_resume(
    report: dict[str, Any],
    units: list[dict[str, Any]],
    resumed: dict[int, dict[str, Any]],
) -> dict[str, Any]:
    """Fold skipped units into a report that covers only the units that ran:
    request-order ``units`` (``resumed: false`` on the ones that ran),
    recomputed counts, and the additive ``environment.resume`` block."""
    ran = {item["id"]: item for item in report["units"]}
    merged = []
    for index, unit in enumerate(units):
        if index in resumed:
            merged.append(resumed[index])
        elif unit["id"] in ran:
            merged.append({**ran[unit["id"]], "resumed": False})
    report["units"] = merged
    _recount(report)
    environment = report.setdefault("environment", {})
    if not environment.get("engine_version"):
        environment["engine_version"] = next(
            (item["engine_version"] for item in merged if item["engine_version"]),
            None,
        )
    environment["resume"] = {
        "resumed_units": len(resumed),
        "resumed_ids": [units[index]["id"] for index in sorted(resumed)],
    }
    if shards := retry_shards():
        _merge_retry_shards(report, shards, resumed)
    return report


def retry_shards() -> list[dict[str, Any]]:
    """Only a previously split submission has a shard map to continue."""
    previous = sim_batch_observer.capacity_retry_report()
    if previous is None:
        return []
    return previous["environment"]["remote"].get("shards", [])


def retry_slices(
    shards: list[dict[str, Any]], pending: list[dict[str, Any]]
) -> list[list[dict[str, Any]]]:
    """Retain the original partition for withdrawn deck shards."""
    by_id = {unit["id"]: unit for unit in pending}
    slices = [
        [by_id[unit] for unit in row["unit_ids"]]
        for row in shards
        if set(row["unit_ids"]) <= by_id.keys()
    ]
    if {unit["id"] for chunk in slices for unit in chunk} != by_id.keys():
        raise SimError(
            "capacity retry could not identify the original unfinished deck shards"
        )
    return slices


def _merge_retry_shards(
    report: dict[str, Any],
    previous_shards: list[dict[str, Any]],
    resumed: dict[int, dict[str, Any]],
) -> None:
    """Keep the collected shards' job identities and worker provenance."""
    retained = {unit["id"] for unit in resumed.values()}
    remote = report["environment"]["remote"]
    shards = [
        row for row in previous_shards if set(row["unit_ids"]) <= retained
    ] + remote["shards"]
    remote.update(
        shards=sorted(shards, key=lambda row: row["index"]), shard_count=len(shards)
    )


def _recount(report: dict[str, Any]) -> None:
    """Recompute the counts and ``status`` over ``report["units"]``. ``status``
    never turns from ``"error"`` into ``"pass"``: an error the units show
    survives (the resume fold keeps every unit that ran, and the PDK gate only
    adds errors), so the rule changes nothing for them, and a job killed at
    its ceiling after all of its decks verified (issue #9412) stays the run's
    failure."""
    filled = report["units"]
    errored = sum(1 for item in filled if item["status"] == "error")
    timed_out = sum(1 for item in filled if item["status"] == "timeout")
    report.update(
        {
            "status": (
                "error"
                if (errored or timed_out or report["status"] == "error")
                else "pass"
            ),
            "unit_count": len(filled),
            "passed": sum(1 for item in filled if item["status"] == "pass"),
            "errored": errored,
            "timed_out": timed_out,
        }
    )


def resolve_resumed(
    request: dict[str, Any],
    units: list[dict[str, Any]],
    *,
    resume: bool,
    backend: str,
    request_dir: str,
    outdir: str,
    ngspice_binary: str,
) -> dict[int, dict[str, Any]]:
    """The ``--resume`` lookup of ``sim_decks.run_deck_request``: unit
    index -> completion record for every unit that can be skipped."""
    from .sim import _probe_engine_version

    if backend == "batch":
        sim_batch_observer.check_capacity_retry_inputs(
            lambda: _retry_identity(request, units)
        )
    if not resume:
        return {}
    if backend == "batch":
        # A fully cached resume launches nothing: refuse a bad selection here.
        _resolve_capacity(request.get("batch") or {})
    if (previous := sim_batch_observer.capacity_retry_report()) is not None:
        retained = {
            unit["id"]: unit
            for unit in sim_batch_observer.retained_retry_units(previous, "units")
        }
        return {
            index: {**retained[unit["id"]], "resumed": True}
            for index, unit in enumerate(units)
            if unit["id"] in retained
        }
    if backend == "remote":
        raise SimError(
            "options.resume is not yet supported for backend 'remote' -- "
            "use resume with backend 'local', 'local-parallel' or 'batch'"
        )
    return _find_resumable(
        units,
        staging_root=request_dir,
        outdir=outdir,
        # The fleet's engine cannot be probed before submit; its units
        # are matched on everything else (see docs/cli/sim.md).
        engine_version=(
            None
            if backend == "batch"
            else _probe_engine_version("ngspice", ngspice_binary)
        ),
        backend=backend,
        hash_host_resolved=backend in ("local", "local-parallel"),
    )
