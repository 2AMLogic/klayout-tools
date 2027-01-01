"""Compare deck-list attach inputs before publishing any results (#12422).

A matching digest from the same job location covers all staged files. That
digest also covers worker settings, so a different or absent digest requires
a file-by-file comparison with the upload. Refuse all known differences before
polling. For gaps, consult the downloaded report and verified completion
records in temporary storage. Only unresolved decks need a warning.

Files read in place on the worker (host_resolved) are outside this comparison.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from functools import cache
from typing import Any

from . import (
    _provenance,
    remote_transport,
    sim_batch,
    sim_decks,
    sim_decks_inputs,
    sim_decks_jobs,
    sim_decks_record,
)
from ._digest import normalize_sha256
from .sim_decks_shard_map import DeckShardManifest, job_location
from .sim_errors import SimError

ATTACH_MISMATCH_CODE = "attach_request_mismatch"
FILES_NOT_COMPARED = "attach_files_not_compared"

_Hashes = dict[str, str | None]
_HashFile = Callable[[str], str | None]


@dataclass(frozen=True)
class _Job:
    job_id: str
    units: list[dict[str, Any]]
    recorded: Mapping[str, Any]
    submitted: dict[str, Any] | None = None


def _digest(path: str) -> str | None:
    try:
        return _provenance.sha256_file(path)
    except OSError:
        return None


def _uploaded_hash(root: str, staged: Any, digest: _HashFile) -> str | None:
    """Never follow a name supplied by the downloaded job outside its tree."""
    if not isinstance(staged, str):
        return None
    try:
        path = os.path.realpath(os.path.join(root, staged))
        return digest(path) if os.path.commonpath([root, path]) == root else None
    except (ValueError, OSError):
        return None


def _uploaded_units(root: str) -> dict[str, Any]:
    """Index readable units independently so one bad entry cannot hide another."""
    path = os.path.join(root, remote_transport.REMOTE_REQUEST_FILENAME)
    try:
        with open(path, encoding="utf-8") as handle:
            decks = json.load(handle)[sim_decks.DECKS_FIELD]
        return {
            deck["id"]: deck
            for deck in decks
            if isinstance(deck, dict) and isinstance(deck.get("id"), str)
        }
    except (OSError, ValueError, KeyError, TypeError):
        return {}


@dataclass
class _Deck:
    """Accumulate evidence by role and unit-relative name across sources.

    A missing list leaves the set of names unknown. A missing file in a
    known list leaves only that file's content unknown.
    """

    job_id: str
    unit: dict[str, Any]
    local: dict[str, _Hashes]
    known_roles: set[str] = field(default_factory=set)
    verified: set[str] = field(default_factory=set)
    changed: set[str] = field(default_factory=set)

    @property
    def incomplete(self) -> bool:
        return self.known_roles != self.local.keys() or len(self.verified) < sum(
            len(files) for files in self.local.values()
        )

    def compare(self, role: str, hashes: Any, *, complete: bool = True) -> None:
        if not isinstance(hashes, dict):
            return
        mine = self.local[role]
        if complete and role not in self.known_roles:
            self.known_roles.add(role)
            for name in mine.keys() - hashes.keys():
                self.changed.add(f"{role} {name} (not submitted)")
        for name, value in hashes.items():
            label = f"{role} {name}"
            if name not in mine:
                self.changed.add(f"{label} (submitted, not in this request)")
            elif mine[name] is not None and (digest := normalize_sha256(value)):
                if mine[name] != digest:
                    self.changed.add(label)
                else:
                    self.verified.add(label)

    def upload(self, unit: dict[str, Any], root: str, digest: _HashFile) -> None:
        for role, refs in (
            ("deck", [unit.get("deck")]),
            ("input", unit.get("inputs")),
            ("include", unit.get("includes")),
        ):
            if not isinstance(refs, list):
                continue
            hashes = {
                ref["name"]: _uploaded_hash(root, ref.get("staged"), digest)
                for ref in refs
                if isinstance(ref, dict) and isinstance(ref.get("name"), str)
            }
            self.compare(role, hashes, complete=len(hashes) == len(refs))

    def evidence(self, row: dict[str, Any]) -> None:
        name = row.get("deck")
        if not isinstance(name, str) and normalize_sha256(row.get("deck_sha256")):
            # A unit has a single deck. Its hash alone can prove a change.
            name = self.unit["deck"]["name"]
        if isinstance(name, str):
            self.compare("deck", {name: row.get("deck_sha256")})
        self.compare("input", row.get("input_sha256"))
        self.compare("include", row.get("include_sha256"))

    def outputs(self, root: str, row: dict[str, Any]) -> None:
        self.evidence(row)
        record = sim_decks_record.verified_unit_record(
            self.unit, unit_dir=os.path.join(root, self.unit["id"])
        )
        if record is not None:
            # Verification projects both closure maps into the result. The key
            # also preserves the deck's hash before the engine started.
            self.evidence(record["result"])
            self.evidence(record["key"])


class Comparison:
    """Only decks that still need evidence survive the pre-poll check."""

    def __init__(self) -> None:
        self.pending: dict[str, _Deck] = {}

    def refuse_differences(self) -> None:
        differing = {i: deck for i, deck in self.pending.items() if deck.changed}
        if not differing:
            return
        detail = "; ".join(
            f"{deck_id}: {', '.join(sorted(deck.changed))}, batch job {deck.job_id}"
            for deck_id, deck in differing.items()
        )
        raise SimError(
            f"--attach: the local files of deck(s) {', '.join(differing)} differ "
            f"from the ones their batch job was submitted with ({detail}). "
            "Restore the submitted files and attach again, or submit the edited "
            "decks as a new job (refused before the output directory was modified)",
            code=ATTACH_MISMATCH_CODE,
        )

    def read_report(
        self,
        job_id: str,
        read: Callable[[str], dict[str, Any]],
        collected: str,
        *,
        defer: bool = False,
    ) -> dict[str, Any]:
        """Check the fresh download even when a killed job left no report."""
        try:
            report = read(collected)
        except sim_batch.BatchError:
            self._outputs(job_id, collected, [], defer)
            raise
        self._outputs(job_id, collected, report["units"], defer)
        return report

    def _outputs(
        self, job_id: str, collected: str, rows: list[dict[str, Any]], defer: bool
    ) -> None:
        root = os.path.join(collected, sim_batch.BATCH_ARTIFACTS_DIRNAME)
        by_id = {row["id"]: row for row in rows}
        for deck_id, deck in self.pending.items():
            if deck.job_id == job_id:
                deck.outputs(root, by_id.get(deck_id, {}))
        if not defer:
            self.refuse_differences()

    def note_uncompared(self, report: dict[str, Any]) -> dict[str, Any]:
        for row in report["units"]:
            deck = self.pending.get(row["id"])
            if deck is not None and deck.incomplete:
                row.setdefault("diagnostics", []).append(
                    {
                        "severity": "warning",
                        "code": FILES_NOT_COMPARED,
                        "message": "Some local files of this deck were not compared "
                        f"with the files batch job {deck.job_id} was submitted with. "
                        "The upload, report and verified completion records lack "
                        "sufficient evidence. Check the submitted files before "
                        "using this result.",
                    }
                )
        return report


def _pending_decks(
    job: _Job, settings: dict[str, Any], request_dir: str, digest: _HashFile
) -> list[_Deck]:
    """Hash local files once, reusing them if the recorded digest falls short."""
    pending = []
    for unit in job.units:
        key = sim_decks_record.unit_input_key(
            unit, staging_root=request_dir, hash_host_resolved=False, hash_file=digest
        )
        recorded = normalize_sha256(job.recorded.get(unit["id"]))
        if recorded and recorded == sim_decks_inputs.input_digest(key, settings):
            continue
        local = {
            "deck": {key["deck"]: key["deck_sha256"]},
            "input": key["inputs"],
            "include": key["includes"],
        }
        pending.append(_Deck(job.job_id, unit, local))
    return pending


def _check(
    request: dict[str, Any],
    jobs: list[_Job],
    request_dir: str,
    config: sim_batch.BatchConfig,
) -> Comparison:
    comparison = Comparison()
    local_digest = cache(_digest)
    settings = sim_decks_inputs.worker_settings(request)
    for job in jobs:
        pending = _pending_decks(job, settings, request_dir, local_digest)
        if not pending:
            continue
        try:
            with sim_decks_inputs.downloaded_inputs(config, job.job_id) as root:
                root = os.path.realpath(root)
                # A job-id attach already read the submitted request to check IDs.
                ran = job.submitted or _uploaded_units(root)
                uploaded_digest = cache(_digest)
                for deck in pending:
                    deck_id = deck.unit["id"]
                    deck.upload(ran.get(deck_id, {}), root, uploaded_digest)
                    if deck.changed or deck.incomplete:
                        comparison.pending[deck_id] = deck
        except sim_batch.BatchError:
            comparison.refuse_differences()
            raise
    comparison.refuse_differences()
    return comparison


def refuse_changed(
    request: dict[str, Any],
    config: sim_batch.BatchConfig,
    job_id: str,
    job_request: dict[str, Any],
    *,
    request_dir: str,
    outdir: str,
) -> Comparison:
    """Use the recorded digest only for the same ID at the same location."""
    units = sim_decks.plan_deck_units(
        request, request_dir=request_dir, allow_worker_form=False
    )
    try:
        job = sim_decks_jobs.recorded_jobs(request, outdir).get(job_id)
    except SimError:
        job = None
    recorded = (
        job.inputs
        if job and job.entry.get(sim_decks_jobs.LOCATION_KEY) == job_location(config)
        else {}
    )
    submitted = {u["id"]: u for u in job_request[sim_decks.DECKS_FIELD]}
    return _check(
        request, [_Job(job_id, units, recorded, submitted)], request_dir, config
    )


def refuse_changed_shards(
    request: dict[str, Any],
    manifest: DeckShardManifest,
    slices: list[list[str]],
    *,
    request_dir: str,
) -> Comparison:
    """Check every shard before polling the first. Held-back decks ran nowhere."""
    units = sim_decks.plan_deck_units(
        request, request_dir=request_dir, allow_worker_form=False
    )
    by_id = {unit["id"]: unit for unit in units}
    try:
        config = sim_batch.resolve_batch_config(
            request,
            corner_count=1,
            timeout_s=1.0,
            check_runner=False,
            check_budget_ceiling=False,
        )
        location = job_location(config)
        jobs = []
        for index, ids in enumerate(slices):
            entry = manifest.prior[str(index)]
            if entry.get("state") == "failed" and entry.get("runner_version_refusal"):
                continue
            recorded = entry.get(sim_decks_jobs.DECK_INPUTS_KEY)
            if (
                not isinstance(recorded, dict)
                or entry.get(sim_decks_jobs.LOCATION_KEY) != location
            ):
                recorded = {}
            jobs.append(_Job(entry["job_id"], [by_id[i] for i in ids], recorded))
        return _check(request, jobs, request_dir, config)
    except sim_batch.BatchError as exc:
        raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc
