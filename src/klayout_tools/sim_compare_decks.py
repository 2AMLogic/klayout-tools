"""Compare kept corner decks without changing their local replay paths (#12435)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from ._digest import normalize_sha256
from ._report_verify import get_path, load_committed_report, resolve_committed_path
from .sim_artifact_paths import report_entries
from .sim_batch_features import _joined_osdi_sha256
from .sim_batch_fleet_rollups import RECORD_STATUS, RECORD_UNKNOWN, job_records
from .sim_batch_kept_artifacts import _INCLUDE, _include_path, _read
from .sim_closure_paths import entry_path
from .sim_errors import SimError
from .sim_include_digest import RUNNER_SHA256, _job_digest
from .sim_netlist_scope import RUNNER_CLOSURE


def _load(path: str, corner_id: str) -> tuple[str, str, dict[str, Any]]:
    """The corner's deck path, deck text and recorded inputs."""
    report = load_committed_report(path, SimError)
    matches = [
        c
        for c in report_entries(report.get("corners"))
        if c.get("corner_id") == corner_id
    ]
    if len(matches) != 1:
        raise SimError(f"{path}: expected exactly one corner with id {corner_id!r}")
    deck = _deck_path(report, matches[0], path)
    text = _read(Path(deck)) if os.path.isfile(deck) else None
    if not text:
        raise SimError(f"{path}: cannot read a nonempty deck for corner {corner_id!r}")
    return os.path.realpath(deck), text, _inputs(report, matches[0], path)


def _deck_path(report: dict[str, Any], corner: dict[str, Any], path: str) -> str:
    """Where the report says the deck is. ``--portable-paths`` names it
    relative to ``outdir``, which is withheld when outside the checkout. A
    file of that name beside the report can belong to another run."""
    name = get_path(corner, ("artifacts", "deck"))
    if not isinstance(name, str) or not name:
        raise SimError(f"{path}: no kept deck for corner {corner['corner_id']!r}")
    if os.path.isabs(name):
        return name
    outdir = corner.get("outdir", report.get("outdir"))
    base = (
        resolve_committed_path(outdir, report_path=path)
        if isinstance(outdir, dict)
        else None
    )
    if base is None:
        raise SimError(
            f"{path}: cannot locate the deck {name!r}: the report does not place its "
            "output directory in the Git checkout that holds the report. Collect "
            "again with -o inside the checkout, or without --portable-paths"
        )
    return os.path.join(base, name)


def _job(
    report: dict[str, Any], corner: dict[str, Any], path: str
) -> dict[str, Any] | None:
    """The record of the job that ran ``corner``: ``{}`` when no batch job
    did, ``None`` when the report kept no record of it.

    A resumed report describes the jobs of its last round. Those of earlier
    rounds are in ``run.jobs[]`` (#12137)."""
    env = report["environment"]
    remote = env.get("remote")
    current = [job for job in job_records(remote) if job]
    records = [
        job
        for job in (*current, *report_entries(get_path(remote, ("run", "jobs"))))
        if job.get("job_id") and job.get(RECORD_STATUS) != RECORD_UNKNOWN
    ]
    job_id = corner.get("job_id")
    if job_id is not None:
        return next((job for job in records if job["job_id"] == job_id), None)
    if not records:
        return None if get_path(remote, ("run", "jobs")) else {}
    # A report written before #11576 does not name each corner's job.
    if len(records) == 1 and "resume" not in env:
        return records[0]
    raise SimError(
        f"{path}: cannot tell which batch job ran corner {corner['corner_id']!r}"
    )


def _retained_library(env: dict[str, Any], corner_id: str) -> str | None:
    """The worker library a resume kept for a corner it reused (#10653)."""
    reuse = get_path(env, ("resume", "models_lib_reuse", "libraries"))
    for library in report_entries(reuse):
        if corner_id in (library.get("corner_ids") or ()):
            return normalize_sha256(library.get("runner_models_lib_sha256"))
    return None


def _rows(entries: Any, *keys: str) -> list[list[Any]] | None:
    """Only the named keys of each entry: paths depend on the checkout."""
    if not isinstance(entries, list):
        return None
    return [[entry.get(key) for key in keys] for entry in report_entries(entries)]


def _section_libs(entries: Any, used: Any) -> list[list[Any]] | None:
    """The per-section libraries this corner loaded, or all of them if the
    worker did not record which. Other corners' can differ with the split."""
    rows = _rows(entries, "name", "sha256")
    if not rows or not isinstance(used, list) or not any(used):
        return rows
    return sorted(row for row in rows if row[1] in used)


def _model_closure(job: dict[str, Any], corner: dict[str, Any]) -> Any:
    """The worker's nested model files for this corner's sections, or for the
    whole job if none match. ``library`` numbers the job's own section
    libraries, so it can differ with the split. ``name`` does not."""
    groups = job.get("runner_model_library_closure")
    if not isinstance(groups, list):
        return None
    sections = corner.get("process_sections") or [corner.get("process")]
    rows = [_rows(group, "section", "name", "files") or [] for group in groups]
    return [row for row in rows if [root[0] for root in row] == sections] or rows


def _netlist_closure(
    env: dict[str, Any], job: dict[str, Any] | None, path: str
) -> list[dict[str, Any]]:
    """The ordered closure, with each worker-resolved include's digest taken
    from this corner's job. The report joins one only if all its jobs agree."""
    entries = env.get("netlist_closure")
    if not isinstance(entries, list) or not entries:
        raise SimError(f"{path}: missing environment.netlist_closure")
    closure = []
    for index, entry in enumerate(entries):
        key = "sha256"
        target = get_path(entry, ("target",))
        if index and target:
            key = RUNNER_SHA256
            if job != {}:
                digest = _job_digest((job or {}).get(RUNNER_CLOSURE), target)
                entry = {**entry, key: digest}
        if normalize_sha256(get_path(entry, (key,))) is None:
            raise SimError(f"{path}: missing or invalid netlist_closure[{index}].{key}")
        closure.append(entry)
    if env.get("netlist_sha256") != closure[0]["sha256"]:
        raise SimError(f"{path}: netlist_sha256 disagrees with netlist_closure[0]")
    return closure


def _inputs(
    report: dict[str, Any], corner: dict[str, Any], path: str
) -> dict[str, Any]:
    """Every recorded digest of a file this corner's simulation read. The
    client's and the worker's are separate evidence, so both are kept."""
    env = report.get("environment")
    if not isinstance(env, dict):
        raise SimError(f"{path}: missing environment.netlist_closure")
    corner_id = corner["corner_id"]
    job = _job(report, corner, path)
    closure = _netlist_closure(env, job, path)
    record = job or {}
    library = record.get("runner_models_lib_sha256")
    if library is None and job != {}:
        library = _retained_library(env, corner_id)
        if job is None and library is None:
            raise SimError(
                f"{path}: no record of the batch job that ran corner {corner_id!r}"
            )
    preload = record.get("runner_osdi_preload")
    for entry in report_entries(env.get("osdi_preload_runner_resolved")):
        if _joined_osdi_sha256(entry, preload) is None:
            raise SimError(
                f"{path}: no worker digest for options.osdi_preload"
                f"[{entry.get('index')}] of corner {corner_id!r}"
            )
    used = corner.get("process_section_lib_sha256")
    return {
        "netlist_closure": closure,
        "netlist_overrides": _rows(
            get_path(env, ("netlist_overrides", "subckt")),
            "name",
            "original_sha256",
            "replacement_sha256",
        ),
        "models_lib_sha256": env.get("models_lib_sha256"),
        "models_param_file_sha256": env.get("models_param_file_sha256"),
        "staged_model_inputs": _rows(
            env.get("staged_model_inputs"), "name", "sha256", "source_sha256"
        ),
        "corner_section_libs": _section_libs(env.get("corner_section_libs"), used),
        "osdi_preload": _rows(env.get("osdi_preload"), "name", "sha256"),
        "process_section_lib_sha256": used,
        "runner_netlist_closure": record.get(RUNNER_CLOSURE),
        "runner_models_lib_sha256": library,
        "runner_model_library_closure": _model_closure(record, corner),
        "runner_corner_section_libs": _section_libs(
            record.get("runner_corner_section_libs"), used
        ),
        "runner_osdi_preload": _rows(preload, "name", "sha256"),
    }


def _around_netlist(
    text: str, inputs: dict[str, Any], path: str
) -> tuple[str, str, str] | None:
    """Split only at the generated include of this checkout's top netlist,
    which follows that of any ``models.param_file``.

    Compare both sides verbatim. The argument includes any quotes added by
    collection for spaces. No sentinel string can collide with a real deck.
    """
    top = inputs["netlist_closure"][0]
    netlist = entry_path(top, report_path=path, root=None)
    found = [
        match
        for match in _INCLUDE.finditer(text)
        if _balanced(match["arg"]) and _include_path(match) == netlist
    ]
    if len(found) != 1:
        return None
    start, end = found[0].span("arg")
    return text[:start], top["path"], text[end:]


def _balanced(arg: str) -> bool:
    """``_INCLUDE`` reads an argument whose quote never closes as a bare word."""
    return arg[0] not in "\"'" or (len(arg) > 1 and arg[-1] == arg[0])


def compare_decks(left: str, right: str, *, corner_id: str) -> dict[str, Any]:
    """Compare a retained corner and its recorded inputs, without running a job."""
    deck_a, a, inputs_a = _load(left, corner_id)
    deck_b, b, inputs_b = _load(right, corner_id)
    if deck_a == deck_b:
        raise SimError(
            f"{left} and {right} name the same deck file, which holds only the "
            f"last deck written there: {deck_a}"
        )
    inputs_match = inputs_a == inputs_b
    deck = "identical"
    if a != b:
        parts = _around_netlist(a, inputs_a, left)
        if parts is not None and parts == _around_netlist(b, inputs_b, right):
            deck = "checkout_path_only"
        else:
            deck = "different"
    return {
        "schema_version": 1,
        "mode": "compare_decks",
        "corner_id": corner_id,
        "status": "match" if inputs_match and deck != "different" else "different",
        "deck": deck,
        "inputs_match": inputs_match,
    }
