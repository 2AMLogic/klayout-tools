"""The files a deck-list ``--attach`` compares with its job (issue #12422).

``--attach`` checked that a job ran the decks the request names, by id. A
deck, declared input or staged include edited after the submit was still
collected as that job's result, ``pass`` included. :func:`refuse_changed`
(one job id) and :func:`refuse_changed_shards` (a shard map) compare the
content digest of each of those files with the file the job was submitted
with. They run before the job is polled, so a refusal leaves everything under
``-o`` as it was, and they raise :data:`ATTACH_MISMATCH_CODE` naming every
deck that differs.

What a job was submitted with is read from two places:

* A submit receipt or shard map records one digest per deck
  (:func:`sim_decks_inputs.input_digests`). A deck whose local digest equals
  the recorded one has the submitted files, and nothing is downloaded for it.
* That digest also covers the deck's outputs, its timeout and the worker
  settings, so a difference does not say that a file changed. A deck it does
  not vouch for, and every deck of a job without a record (a fresh ``-o``), is
  compared file by file with the ``inputs/`` the job uploaded.

A deck whose uploaded files cannot be read there is still collected, and
:func:`note_uncompared` puts :data:`FILES_NOT_COMPARED` on its row. A target
the worker reads in place (``host_resolved``) is not a staged file: it is not
compared, and it is never a reason to refuse.

Imports :mod:`sim_decks` and :mod:`sim_decks_jobs` at load time;
:mod:`sim_decks_attach` and :mod:`sim_decks_split` import this module at load
time.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial
from typing import Any

from . import (
    _provenance,
    remote_transport,
    sim_batch,
    sim_decks,
    sim_decks_inputs,
    sim_decks_jobs,
)
from .sim_decks_shard_map import DeckShardManifest
from .sim_errors import SimError

ATTACH_MISMATCH_CODE = "attach_request_mismatch"

#: Unit diagnostic (``warning``) of a deck collected by ``--attach`` whose
#: local files could not be compared with the ones its job was submitted with.
FILES_NOT_COMPARED = "attach_files_not_compared"


@dataclass(frozen=True)
class _Job:
    """One job an attach collects: the local ``units`` it is collected for,
    and the digest a receipt or shard map ``recorded`` for each deck."""

    job_id: str
    units: list[dict[str, Any]]
    recorded: Mapping[str, Any]


def _inside(root: str, staged: str) -> str | None:
    """``staged`` under ``root``, ``None`` when it leads outside: the name
    comes from the request document a job uploaded, not from this client."""
    top = os.path.realpath(root)
    path = os.path.realpath(os.path.join(top, staged))
    return path if os.path.commonpath([top, path]) == top else None


def _files(unit: Any, locate: Callable[[str], str | None]) -> dict[str, str] | None:
    """``"<role> <unit-relative name>"`` -> content digest of the deck, the
    declared inputs and the staged includes of ``unit``, each read from
    ``locate(<its staged name>)``. ``None`` when ``unit`` does not name them
    or one of them cannot be read."""
    files: dict[str, str] = {}
    try:
        refs = [
            ("deck", unit["deck"]),
            *(("input", ref) for ref in unit["inputs"]),
            *(("include", ref) for ref in unit["includes"]),
        ]
        for role, ref in refs:
            digest = _provenance.sha256_file(locate(ref["staged"]))
            if digest is None:
                return None
            files[f"{role} {ref['name']}"] = digest
    except (KeyError, TypeError, ValueError, OSError):
        return None
    return files


def _uploaded_units(root: str) -> dict[str, Any]:
    """Deck id -> unit of the request document in the downloaded ``inputs/``
    at ``root``. Empty when there is none to read."""
    path = os.path.join(root, remote_transport.REMOTE_REQUEST_FILENAME)
    try:
        with open(path, encoding="utf-8") as handle:
            decks = json.load(handle)[sim_decks.DECKS_FIELD]
        return {deck["id"]: deck for deck in decks}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def _differences(theirs: dict[str, str], mine: dict[str, str]) -> list[str]:
    """The files whose content differs between what a job was submitted with
    (``theirs``) and this request (``mine``), and those only one side has."""
    found = []
    for name in sorted(theirs.keys() | mine.keys()):
        if name not in theirs:
            found.append(f"{name} (not submitted)")
        elif name not in mine:
            found.append(f"{name} (submitted, not in this request)")
        elif theirs[name] != mine[name]:
            found.append(name)
    return found


def _check(
    request: dict[str, Any],
    jobs: list[_Job],
    request_dir: str,
    location: Callable[[], sim_batch.BatchConfig],
) -> dict[str, str]:
    """Compare every job's decks and refuse when any differs. Returns deck id
    -> job id of the decks that could not be compared."""
    differing: dict[str, tuple[str, list[str]]] = {}
    uncompared: dict[str, str] = {}
    local = partial(os.path.join, request_dir)
    for job in jobs:
        current = sim_decks_inputs.input_digests(request, job.units, request_dir)
        pending = [
            unit
            for unit in job.units
            if job.recorded.get(unit["id"]) != current[unit["id"]]
        ]
        if not pending:
            continue
        try:
            with sim_decks_inputs.downloaded_inputs(location(), job.job_id) as root:
                ran = _uploaded_units(root)
                for unit in pending:
                    theirs = _files(ran.get(unit["id"]), partial(_inside, root))
                    mine = _files(unit, local)
                    if theirs is None or mine is None:
                        uncompared[unit["id"]] = job.job_id
                    elif changed := _differences(theirs, mine):
                        differing[unit["id"]] = (job.job_id, changed)
        except sim_batch.BatchError as exc:
            raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc
    if differing:
        detail = "; ".join(
            f"{deck}: {', '.join(changed)}, batch job {job_id}"
            for deck, (job_id, changed) in differing.items()
        )
        raise SimError(
            f"--attach: the local files of deck(s) {', '.join(differing)} differ "
            f"from the ones their batch job was submitted with ({detail}). "
            "Restore the submitted files and attach again, or submit the edited "
            "decks as a new job (refused before the output directory was modified)",
            code=ATTACH_MISMATCH_CODE,
        )
    return uncompared


def _recorded(request: dict[str, Any], outdir: str, job_id: str) -> dict[str, Any]:
    """Deck id -> digest that a record under ``outdir`` holds for ``job_id``.
    Empty without a readable record of that job."""
    try:
        job = sim_decks_jobs.recorded_jobs(request, outdir).get(job_id)
    except SimError:
        return {}
    return dict(job.inputs) if job is not None else {}


def refuse_changed(
    request: dict[str, Any],
    config: sim_batch.BatchConfig,
    job_id: str,
    *,
    request_dir: str,
    outdir: str,
) -> dict[str, str]:
    """Refuse ``--attach <job_id>`` when a deck of ``request`` has a local
    deck, declared input or staged include that differs from the one the job
    was submitted with. Returns what :func:`note_uncompared` takes."""
    units = sim_decks.plan_deck_units(
        request, request_dir=request_dir, allow_worker_form=False
    )
    job = _Job(job_id, units, _recorded(request, outdir, job_id))
    return _check(request, [job], request_dir, lambda: config)


def refuse_changed_shards(
    request: dict[str, Any],
    manifest: DeckShardManifest,
    slices: list[list[str]],
    *,
    request_dir: str,
) -> dict[str, str]:
    """:func:`refuse_changed` for every shard of a map, before the first one
    is collected: shards are installed one by one, so a check made on each
    would leave the earlier ones under ``-o``. A shard held back at the submit
    has no job and is skipped."""
    units = {
        unit["id"]: unit
        for unit in sim_decks.plan_deck_units(
            request, request_dir=request_dir, allow_worker_form=False
        )
    }
    jobs = []
    for index, ids in enumerate(slices):
        entry = manifest.prior[str(index)]
        if entry.get("state") == "failed" and entry.get("runner_version_refusal"):
            continue
        recorded = entry.get(sim_decks_jobs.DECK_INPUTS_KEY)
        jobs.append(
            _Job(
                str(entry["job_id"]),
                [units[deck_id] for deck_id in ids],
                recorded if isinstance(recorded, dict) else {},
            )
        )
    return _check(
        request,
        jobs,
        request_dir,
        lambda: sim_batch.resolve_batch_config(
            request,
            corner_count=1,
            timeout_s=1.0,
            check_runner=False,
            check_budget_ceiling=False,
        ),
    )


def note_uncompared(
    report: dict[str, Any], uncompared: dict[str, str]
) -> dict[str, Any]:
    """Add :data:`FILES_NOT_COMPARED` to each row of ``report`` named in
    ``uncompared``, in place. No status changes."""
    for row in report["units"]:
        job_id = uncompared.get(row.get("id"))
        if job_id is not None:
            row.setdefault("diagnostics", []).append(
                {
                    "severity": "warning",
                    "code": FILES_NOT_COMPARED,
                    "message": "the local deck, declared inputs and staged "
                    "includes of this deck were not compared with the files "
                    f"batch job {job_id} was submitted with: its uploaded inputs "
                    "do not show them. Compare this row's deck_sha256, "
                    "input_sha256 and include_sha256 with the local files "
                    "before using its result",
                }
            )
    return report
