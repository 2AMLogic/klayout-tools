"""Persistence and validation of the deck-list form of the batch shard map."""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from . import (
    sim_batch,
    sim_batch_owner,
    sim_batch_shard_map,
    sim_batch_shards,
    sim_batch_transport,
    sim_decks,
)
from ._digest import normalize_sha256, sha256_file_required
from .sim_errors import SimError

SHARD_MAP_UNWRITABLE_CODE = "batch_shard_manifest_unwritable"

#: Shard-map key holding the deck ids of every shard, in shard order.
SLICES_KEY = "deck_slices"

#: Set on maps whose reservations are recovered through blocking resume.
BLOCKING_RUN_KEY = "blocking_run"

#: Entry keys of the launch facts a submit records for a shard (issue
#: #10200): the capacity wait its launch observed and its own ceiling
#: assessment. A map written before it records neither.
LAUNCH_FACT_KEYS = ("capacity_wait", "job_ceiling")


def units_digest(ids: list[str]) -> str:
    """Digest of a shard's ordered deck ids (the map's ``units_sha256``)."""
    return sim_batch._ids_digest(ids)


def slice_request(request: dict[str, Any], ids: list[str]) -> dict[str, Any]:
    """``request`` reduced to the decks ``ids``, in request order."""
    wanted = set(ids)
    return {
        **request,
        sim_decks.DECKS_FIELD: [
            entry
            for entry in request[sim_decks.DECKS_FIELD]
            if entry.get("id") in wanted
        ],
    }


def launch_facts(entry: dict[str, Any]) -> dict[str, Any]:
    """The launch facts a submit recorded for shard ``entry``, whichever it
    records. The map is a file anyone can edit, so a fact is taken only in
    the object shape the submit writes it in."""
    return {
        key: entry[key] for key in LAUNCH_FACT_KEYS if isinstance(entry.get(key), dict)
    }


class DeckShardManifest(sim_batch._ShardManifest):
    """A deck submission relies on a durable map before it can launch a job."""

    _deferred = False

    @contextmanager
    def defer_updates(self) -> Iterator[None]:
        """Buffer attach transitions until every shard passes its file check."""
        prior = self._entries
        self._deferred = True
        try:
            yield
            self._deferred = False
            if self._entries is not prior:
                self.flush()
        except BaseException:
            self._entries = prior
            raise
        finally:
            self._deferred = False

    def _flush_locked(self, entries: dict[str, dict[str, Any]] | None = None) -> None:
        if self._deferred:
            return
        document = sim_batch_shard_map.map_document(self, entries)
        try:
            sim_batch_shard_map._publish_batch_json(self.path, document)
        except OSError as exc:
            raise SimError(
                f"Could not write the shard map '{self.path}': {exc}",
                code=SHARD_MAP_UNWRITABLE_CODE,
            ) from exc

    @classmethod
    def from_document(cls, path: str, document: dict[str, Any]) -> DeckShardManifest:
        """Keep the original identity, location, slice boundaries and job records."""
        fields = {"schema_version", "fingerprint", "hosts", "shards"}
        return cls(
            os.path.realpath(path),
            document["fingerprint"],
            document["hosts"],
            prior={str(e["index"]): e for e in document["shards"]},
            location={k: v for k, v in document.items() if k not in fields},
        )


def annotate(manifest: sim_batch._ShardManifest, index: int, **fields: Any) -> None:
    """Record launch facts on shard ``index`` of ``manifest`` without
    advancing its state (issue #10200), committed the way ``mark`` commits
    a transition: in memory only once the write has succeeded. A call with
    no field writes nothing. Serves either manifest: a blocking split run
    writes the corner path's, ``--submit-only`` the deck-list one."""
    if not fields:
        return
    key = str(index)
    with manifest._lock:
        entry = manifest._entries.get(key) or manifest.prior.get(key)
        if entry is None:
            return
        entries = {**manifest._entries, key: {**entry, **fields}}
        manifest._flush_locked(entries)
        manifest._entries = entries


def resume_switch_forms(request: dict[str, Any]) -> list[dict[str, Any]]:
    """``request``, then as written with ``options.resume`` absent, true and
    false. The switch only steers the client, while a map records the digest
    of the request as written, so every form names the same jobs."""
    options = request.get("options")
    if options is not None and not isinstance(options, dict):
        return [request]
    others = {k: v for k, v in (options or {}).items() if k != "resume"}
    bare = {k: v for k, v in request.items() if k != "options"}
    forms = [request] if others else [request, bare]
    return forms + [
        {**bare, "options": {**others, **switch}}
        for switch in ({}, {"resume": True}, {"resume": False})
    ]


def load(
    request: dict[str, Any], manifest_path: str, *, action: str = "--attach"
) -> dict[str, Any]:
    """Read and validate a deck-list shard map against ``request``; return its
    document, including its original location."""
    document = read_document(manifest_path, action=action)
    mismatch = sim_batch_shards.shard_map_mismatch(document, request)
    if mismatch is not None and all(
        sim_batch_shards.shard_map_mismatch(document, form) is not None
        for form in resume_switch_forms(request)
    ):
        raise SimError(
            f"{action}: shard map {manifest_path} was submitted from a "
            f"different request ({mismatch}); pass the request the shards "
            "were submitted from",
            code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
        )
    known = {d.get("id") for d in request[sim_decks.DECKS_FIELD]}
    missing = sorted({i for ids in document[SLICES_KEY] for i in ids} - known)
    if missing:
        raise SimError(
            f"{action}: shard map {manifest_path} names decks {missing} that "
            "this request does not declare",
            code="attach_request_mismatch",
        )
    return document


def admit(
    path: str,
    request: dict[str, Any],
    document: dict[str, Any],
    config: sim_batch.BatchConfig | None = None,
    operation: str = "--resume",
) -> dict[str, str]:
    """Admit this run to the deck map at ``path``
    (:func:`~klayout_tools.sim_batch_owner.admit`) and return the
    ``owner_record`` entry the map is written with. Without a ``config``, one is
    resolved from ``request`` when ``document`` names records to read."""
    if config is None and sim_batch_owner.RECORD_KEY in document:
        try:
            config = sim_batch.resolve_batch_config(
                sim_batch_shards.without_submission_only(request),
                corner_count=1,
                timeout_s=1.0,
                check_runner=False,
                check_budget_ceiling=False,
            )
        except sim_batch.BatchError as exc:
            raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc
    token = sim_batch_owner.admit(path, document, config, operation)
    return {sim_batch_owner.RECORD_KEY: token} if token else {}


def load_attached(request: dict[str, Any], manifest_path: str) -> dict[str, Any]:
    """:func:`load` for ``--attach``, which also reads the map's submitter
    for the report (issue #12049)."""
    document = load(request, manifest_path)
    admit(manifest_path, request, document, operation="--attach")
    return document


def read_document(manifest_path: str, *, action: str) -> dict[str, Any]:
    """Read the recorded groups and jobs before comparing the current request."""
    sim_batch_shards.check_shard_map_filename(manifest_path)
    try:
        with open(manifest_path, encoding="utf-8") as handle:
            document = json.load(handle)
        slices = document[SLICES_KEY]
        entries = {e["index"]: e for e in document["shards"]}
        if any(type(i) is not int for i in entries):
            raise ValueError("invalid shard index")
        if (
            not isinstance(slices, list)
            or not slices
            or len(entries) != len(document["shards"])
            or len(entries) != len(slices)
            or len(entries) != document["hosts"]
            or type(document["schema_version"]) is not int
            or document["schema_version"] != 1
            or type(document["hosts"]) is not int
            or not _valid_map_digests(document)
        ):
            raise ValueError("incomplete or invalid shard map")
        for index, ids in enumerate(slices):
            if (
                not isinstance(ids, list)
                or not ids
                or not all(isinstance(i, str) for i in ids)
            ):
                raise ValueError(f"invalid deck list for shard {index}")
            if not isinstance(entries[index]["job_id"], str):
                raise ValueError(f"invalid job ID for shard {index}")
            if entries[index]["units_sha256"] != units_digest(ids):
                raise ValueError(f"shard {index} digest does not match its decks")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise SimError(
            f"{action}: shard map {manifest_path} is unreadable or is not "
            f"a deck-list shard map ({exc})",
            code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
        ) from exc
    return document


def stage_inputs(
    spec: sim_batch.BatchJobSpec, index: int, staging: str
) -> tuple[str, str]:
    """Hash the private upload tree, including request.json, before dispatch."""
    root = sim_batch_transport.stage_job_inputs(spec, os.path.join(staging, str(index)))
    return root, _inputs_digest(Path(root))


def _inputs_digest(root: Path) -> str:
    """Include every relative filename and its bytes, including request.json."""
    return sim_batch_shards._canonical_sha256(
        {
            path.relative_to(root).as_posix(): sha256_file_required(str(path))
            for path in root.rglob("*")
            if path.is_file()
        }
    )


def uploaded_inputs_digest(config: sim_batch.BatchConfig, job_id: str) -> str:
    """Read the original upload of a legacy shard that recorded no digest."""
    with tempfile.TemporaryDirectory(prefix="klt-deck-upload-") as copy:
        uri = f"{sim_batch.job_uri(config, job_id)}/inputs/"
        sim_batch._run_checked(
            sim_batch._run_subprocess,
            sim_batch._aws_argv(
                config, "s3", "cp", uri, copy, "--recursive", "--only-show-errors"
            ),
            sim_batch._BATCH_INPUTS_TIMEOUT_S,
            "aws s3 cp (submitted deck inputs)",
            aws_transfer=True,
            redact=config.bucket,
        )
        return _inputs_digest(Path(copy))


def job_location(config: sim_batch.BatchConfig) -> dict[str, Any]:
    """Keep the bucket name, which can contain the account number, out of the map."""
    return {
        "jobs_prefix": getattr(config, "jobs_prefix", None),
        "region": getattr(config, "region", None),
        "profile": getattr(config, "profile", None),
        "bucket_sha256": sim_batch_shards._canonical_sha256(
            getattr(config, "bucket", None)
        ),
    }


def location_mismatch(
    document: dict[str, Any], config: sim_batch.BatchConfig, request: dict[str, Any]
) -> str | None:
    """Compare the resolved fleet, including a bucket omitted by an old map."""
    location = job_location(config)
    if "bucket_sha256" not in document:
        del location["bucket_sha256"]
        if not request.get("batch", {}).get("bucket") and not any(
            sim_batch.job_exists(config, e["job_id"]) for e in document["shards"]
        ):
            return "cannot verify the bucket of this older map"
    if any(k not in document or document[k] != v for k, v in location.items()):
        return "the resolved batch job location differs from the map"
    return None


def _valid_map_digests(document: dict[str, Any]) -> bool:
    """A missing legacy field is valid. A malformed digest cannot identify a job."""
    digests = [document["fingerprint"]]
    digests.extend(
        document[key] for key in ("request_sha256", "bucket_sha256") if key in document
    )
    digests.extend(
        row["inputs_sha256"] for row in document["shards"] if "inputs_sha256" in row
    )
    return all(normalize_sha256(digest) is not None for digest in digests)
