"""Per-corner completion evidence for batch jobs killed before report publication."""

from __future__ import annotations

import contextlib
import contextvars
import hashlib
import json
import os
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import _warn, sim_batch_observer
from ._broken_pipe import print_diagnostic
from ._digest import sha256_file_required
from ._jsonnum import is_finite_number, is_int
from .sim_batch_contract import (
    BATCH_ARTIFACTS_DIRNAME,
    BATCH_REPORT_FILENAME,
    BatchError,
)
from .sim_batch_failure import (
    BATCH_JOB_FAILED_CODE,
    BATCH_REPORT_INVALID_CODE,
    classify_collected_report,
)
from .sim_batch_kept_artifacts import install_batch_artifacts
from .sim_batch_receipt import receipt_request_sha256
from .sim_corner_point import CornerPoint
from .sim_errors import SimError
from .sim_remote import _unrun_corner_report

IDENTITY_ENV = "KLT_BATCH_CORNER_IDENTITY"
_RECORDS = "corner-results"
_RECORD_VERSION = 1
# Kept worker files used by local replay in addition to paths in the report.
_COMPANIONS = (
    ".spiceinit",
    "netlist.expanded.cir",
    "netlist.supply_waveforms.cir",
    "corner.json",
)


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


@dataclass
class Followed:
    """The recorded job a ``--resume`` is following (issue #10663)."""

    job_id: str
    #: The ``request_sha256`` the job was submitted under. The resume may have
    #: regrouped the request since; the worker's records still carry this one.
    submitted_sha256: str | None
    #: A shard or partial dispatch must join these rows to units by ID.
    require_corner_ids: bool
    #: Why completed units may exist that this run could not read or install.
    collection_error: str | None = None


# Collection runs synchronously. A future thread-pool handoff for this job
# must propagate its context; fresh capacity-retry shards have their own jobs.
_FOLLOWED: contextvars.ContextVar[Followed | None] = contextvars.ContextVar(
    "klt_followed_batch_job", default=None
)


@contextlib.contextmanager
def following(
    job_id: str, receipt: dict[str, Any], *, require_corner_ids: bool
) -> Iterator[Followed]:
    """Collect ``job_id`` as the submission its ``receipt`` recorded."""
    digest = receipt.get("request_sha256")
    followed = Followed(
        job_id, digest if isinstance(digest, str) else None, require_corner_ids
    )
    token = _FOLLOWED.set(followed)
    try:
        yield followed
    finally:
        _FOLLOWED.reset(token)


def _followed(job_id: str) -> Followed | None:
    followed = _FOLLOWED.get()
    return followed if followed and followed.job_id == job_id else None


def note_collection_failure(job_id: str, error: str) -> None:
    """A failed read or install is no evidence that a unit did not complete."""
    followed = _followed(job_id)
    if followed is not None:
        followed.collection_error = error


def job_identity(
    job_id: str, request: dict[str, Any], inputs: tuple[str, list[str]]
) -> str:
    """Bind the worker's records to one submission, including the staged input bytes."""
    followed = _followed(job_id)
    submitted = followed.submitted_sha256 if followed else None
    return _digest([job_id, submitted or receipt_request_sha256(request), inputs])


def _references(corner: dict[str, Any], unit_dir: Path) -> set[str]:
    """File names referenced by this result, all directly inside its own directory."""
    artifacts = corner["artifacts"]
    if not {"raw", "log", "waveform", "deck"} <= artifacts.keys():
        raise ValueError("incomplete artifacts")
    if "raw_bytes" in artifacts and (
        not is_int(artifacts["raw_bytes"]) or artifacts["raw_bytes"] < 0
    ):
        raise ValueError("invalid rawfile size")
    paths = [v for k, v in artifacts.items() if k != "raw_bytes"]
    paths.extend(p["raw"] for p in corner.get("passes", []))
    files = set()
    for value in paths:
        if value is None:
            continue
        path = Path(value)
        if path.parent != unit_dir or path.name in ("", ".", ".."):
            raise ValueError("artifact outside corner directory")
        files.add(path.name)
    return files


def publish(
    identity: str,
    point: CornerPoint,
    result: dict[str, Any],
    version: str | None,
    artifacts_dir: str,
    workers: int,
) -> None:
    """Publish after grading and retries, independently of local resume/retention.

    The record is optional evidence. Failing to build or write it warns and
    leaves the corner run to continue."""
    try:
        from .sim_batch_shard_map import _publish_batch_json

        root = Path(artifacts_dir)
        directory = root / point.slug
        names = _references(result, directory)
        names.update(name for name in _COMPANIONS if (directory / name).is_file())
        files = {name: sha256_file_required(str(directory / name)) for name in names}
        payload = dict(
            identity=identity,
            result=result,
            engine_version=version,
            max_workers=workers,
            artifact_root=str(root),
            files=files,
        )
        record = dict(
            record_version=_RECORD_VERSION,
            payload=payload,
            payload_sha256=_digest(payload),
        )
        _publish_batch_json(str(root.parent / _RECORDS / f"{point.slug}.json"), record)
    except Exception as exc:
        _warn.warn(
            f"klt sim: could not record completed corner {point.corner_id}: "
            f"{type(exc).__name__}: {exc}"
        )


def _valid_measurement(row: dict[str, Any]) -> bool:
    return row["status"] in (
        "pass",
        "fail",
        "error",
        "inconclusive",
        "absent",
        "not_reached",
    ) and all(row[k] is None or is_finite_number(row[k]) for k in ("value", "margin"))


def _matches_sample(corner: dict[str, Any], point: CornerPoint) -> bool:
    sample = corner["monte_carlo"]
    if point.mc_seed is None:
        return sample is None
    return (
        sample["sample_index"] == point.sample_index
        and sample["seed"] == point.mc_seed["rndseed"]
        and sample["process_seed"] == point.mc_seed["process_seed"]
        and sample["mismatch_seed"] == point.mc_seed["mismatch_seed"]
    )


def _valid_result(
    corner: dict[str, Any], point: CornerPoint, measurements: list[dict[str, Any]]
) -> bool:
    return (
        corner["corner_id"] == point.corner_id
        and corner["temperature_c"] == point.temperature_c
        and corner["process"] == point.process
        and corner["supply_v"] == point.supply_v
        and _matches_sample(corner, point)
        and corner["status"] in ("pass", "fail", "error", "inconclusive")
        and is_finite_number(corner["runtime_s"])
        and corner["runtime_s"] >= 0
        and isinstance(corner["measurements"], list)
        and [m["name"] for m in corner["measurements"]]
        == [m["name"] for m in measurements]
        and all(_valid_measurement(m) for m in corner["measurements"])
        and isinstance(corner["diagnostics"], list)
        and all(
            isinstance(d[k], str)
            for d in corner["diagnostics"]
            for k in ("severity", "code", "message")
        )
    )


def _regular(path: Path) -> bool:
    return path.is_file() and not path.is_symlink()


def _verified_files(
    payload: dict[str, Any], point: CornerPoint, source: Path
) -> dict[str, Path]:
    root = Path(payload["artifact_root"])
    if not root.is_absolute() or root.name != BATCH_ARTIFACTS_DIRNAME:
        raise ValueError("invalid worker artifact root")
    names = _references(payload["result"], root / point.slug)
    files = payload["files"]
    if not names <= files.keys() <= names.union(_COMPANIONS):
        raise ValueError("incomplete artifact manifest")
    directory = source / point.slug
    if source.is_symlink() or directory.is_symlink():
        raise ValueError("invalid artifact directory")
    verified = {}
    for name, digest in files.items():
        path = directory / name
        if not _regular(path) or sha256_file_required(str(path)) != digest:
            raise ValueError("artifact missing or changed")
        verified[name] = path
    return verified


def _install(
    corner: dict[str, Any],
    files: dict[str, Path],
    point: CornerPoint,
    artifacts_dir: str,
    client_netlist: str,
    include_sources: Callable[[], dict[str, str]],
    job_id: str,
    collected: str,
) -> None:
    """Give the normal installer only the verified files of this unit."""
    with tempfile.TemporaryDirectory(dir=collected) as stage:
        unit = Path(stage, BATCH_ARTIFACTS_DIRNAME, point.slug)
        unit.mkdir(parents=True)
        for name, path in files.items():
            os.link(path, unit / name)
        install_batch_artifacts(
            [corner],
            collected_dir=stage,
            artifacts_dir=artifacts_dir,
            client_netlist=client_netlist,
            include_sources=include_sources,
            job_id=job_id,
        )
    for item in corner.get("passes", []):
        if item["raw"]:
            item["raw"] = str(Path(artifacts_dir, point.slug, Path(item["raw"]).name))


def _read_completed(
    path: Path,
    identity: Callable[[], str],
    point: CornerPoint,
    measurements: list[dict[str, Any]],
) -> dict[str, Any]:
    if not _regular(path):
        raise ValueError("no completion record")
    record = json.loads(path.read_bytes())
    payload = record["payload"]
    if (
        not is_int(record["record_version"])
        or record["record_version"] != _RECORD_VERSION
        or payload["identity"] != identity()
        or _digest(payload) != record["payload_sha256"]
    ):
        raise ValueError("invalid completion record")
    if not _valid_result(payload["result"], point, measurements):
        raise ValueError("incomplete or mismatched corner result")
    workers = payload["max_workers"]
    version = payload["engine_version"]
    if (
        not is_int(workers)
        or workers < 1
        or not (version is None or isinstance(version, str))
    ):
        raise ValueError("invalid worker observations")
    return payload


def recover(
    collected: str,
    points: list[CornerPoint],
    measurements: list[dict[str, Any]],
    identity: Callable[[], str],
    *,
    artifacts_dir: str | None,
    client_netlist: str,
    include_sources: Callable[[], dict[str, str]],
    job_id: str,
) -> tuple[dict[int, dict[str, Any]], dict[str, Any]]:
    """Read only this job's expected units. One bad record costs only its own corner."""
    records = Path(collected, _RECORDS)
    recovered: dict[int, dict[str, Any]] = {}
    evidence: dict[str, Any] = {}
    if records.is_symlink() or not records.is_dir():
        return recovered, evidence
    for index, point in enumerate(points):
        try:
            payload = _read_completed(
                records / f"{point.slug}.json", identity, point, measurements
            )
            corner = payload["result"]
            files = _verified_files(
                payload, point, Path(collected, BATCH_ARTIFACTS_DIRNAME)
            )
            if artifacts_dir is not None:
                try:
                    _install(
                        corner,
                        files,
                        point,
                        artifacts_dir,
                        client_netlist,
                        include_sources,
                        job_id,
                        collected,
                    )
                except Exception as exc:
                    note_collection_failure(
                        job_id,
                        f"could not install completed corner {point.corner_id}: {exc}",
                    )
                    raise
            else:
                corner["artifacts"] = dict.fromkeys(corner["artifacts"])
                for item in corner.get("passes", []):
                    item["raw"] = None
        except (
            AttributeError,
            KeyError,
            OSError,
            TypeError,
            ValueError,
            BatchError,
            RecursionError,
            SimError,
        ):
            continue
        recovered[index] = corner
        evidence["worker_max_workers"] = payload["max_workers"]
        if payload["engine_version"] is not None:
            evidence["runner_engine_version"] = payload["engine_version"]
    if recovered:
        evidence["recovered_corners"] = len(recovered)
    return recovered, evidence


def timeout_log_dirs(
    collected: str, points: list[CornerPoint], recovered: dict[int, Any]
) -> set[str]:
    """Use only logs from expected unfinished units in the timeout diagnostic."""
    return {
        os.path.join(collected, BATCH_ARTIFACTS_DIRNAME, point.slug)
        for i, point in enumerate(points)
        if i not in recovered
    }


def reported_workers(report: dict[str, Any]) -> int | None:
    env = report.get("environment")
    workers = env.get("max_workers") if isinstance(env, dict) else None
    return workers if is_int(workers) and workers > 0 else None


def recovered_timeout(environment: dict[str, Any] | None) -> bool:
    """Keep the job failure even if every corner finished before the ceiling kill."""
    remote = environment or {}
    jobs = remote.get("fleet")
    return any(
        isinstance(job, dict)
        and job.get("recovered_corners")
        and job.get("state") == "timeout"
        for job in (jobs if isinstance(jobs, list) else [remote])
    )


def _missing_corner_ids(
    job_id: str, corners: list[dict[str, Any]], points: list[CornerPoint]
) -> list[str]:
    reported = {
        cid for row in corners if isinstance(cid := row.get("corner_id"), str) and cid
    }
    missing = [p.corner_id for p in points if p.corner_id not in reported]
    if len(missing) == len(points):
        followed = _followed(job_id)
        if followed is None:
            return []
        # A complete standalone job can return its worker's own ID spelling.
        # Joining to shards or checkpointed rows needs each requested ID.
        if not followed.require_corner_ids and len(reported) == len(corners) == len(
            points
        ):
            return []
    return missing


def collected_failure(
    job_id: str,
    report: dict[str, Any],
    points: list[CornerPoint],
    measurements_spec: list[dict[str, Any]],
    status: dict[str, Any],
) -> list[dict[str, Any]] | None:
    """Judge a downloaded report against the units it has to cover.

    ``None`` when it can be used. A worker's klt error envelope becomes the
    requested corners' failed rows, keeping its diagnosis. A report covering
    only some of the requested corner ids (or missing any ID needed for
    shard or checkpoint reassembly) raises ``batch_report_invalid``, as does
    an unrecognized report shape."""
    if not points:
        return None
    kind, error = classify_collected_report(report)
    if error is not None:
        sim_batch_observer.report_failure(job_id, error)
        print_diagnostic(
            f"klt sim: notice: batch job {job_id}: the job's klt reported: "
            f"{error['message']}"
        )
        return failure_corners(
            points, measurements_spec, status, job_id, runner_error=error
        )
    problem = "has an unrecognized shape"
    if kind == "report":
        missing = _missing_corner_ids(job_id, report["corners"], points)
        if not missing:
            return None
        problem = (
            f"has no result for {len(missing)} of {len(points)} requested "
            f"corner(s), first {missing[0]!r}"
        )
    raise BatchError(
        f"collected {BATCH_REPORT_FILENAME} {problem}", code=BATCH_REPORT_INVALID_CODE
    )


def failure_corners(
    corner_points: list[CornerPoint],
    measurements_spec: list[dict[str, Any]],
    status: dict[str, Any],
    job_id: str,
    *,
    runner_error: dict[str, Any] | None = None,
    collection_note: str | None = None,
    log_note: str | None = None,
    log_diagnostic: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Every unit of a job that reached ``failed``/``timeout`` without
    writing a usable report, reported through the shared unrun-corner shape
    (``batch_job_failed``/``batch_job_timeout``) rather than aborting the
    sweep. The client never retries these: a genuine job failure is
    terminal, and an ``interrupted`` job (the only re-runnable state) is
    2am's ``reconcile``'s business, not the client's.

    ``runner_error`` is the recovered ``error`` object of the job's own klt
    error envelope (see :func:`classify_collected_report`); its message is
    appended to the diagnostic (its ``code``, when present, attached as
    ``runner_code``) so the actionable reason is visible without S3 access.
    ``collection_note`` records why recovery found nothing usable. Neither
    replaces the primary job-failure code or the failed status.

    ``log_note`` is the tail of the retrieved engine log (or a statement that
    none was available) and ``log_diagnostic`` a ``missing_include``
    diagnostic derived from it; both are additive."""
    state = str(status.get("state") or "")
    code = "batch_job_timeout" if state == "timeout" else BATCH_JOB_FAILED_CODE
    detail = str(status.get("detail") or "").strip()
    if runner_error is not None:
        message = (
            f"batch job {job_id} finished {state!r}"
            + (f" ({detail})" if detail else "")
            + f": the job's klt reported: {runner_error['message']}"
        )
    else:
        message = f"batch job {job_id} finished {state!r} without a usable report" + (
            f": {detail}" if detail else ""
        )
        if collection_note:
            message += f" [output recovery: {collection_note}]"
    if log_note:
        message += f" [{log_note}]"
    corners = [
        _unrun_corner_report(point, measurements_spec, code, message=message)
        for point in corner_points
    ]
    if log_diagnostic is not None:
        for corner in corners:
            corner["diagnostics"].append(dict(log_diagnostic))
    if runner_error is not None and runner_error.get("code"):
        for corner in corners:
            for diagnostic in corner.get("diagnostics") or []:
                if diagnostic.get("code") == code:
                    diagnostic["runner_code"] = runner_error["code"]
    return corners
