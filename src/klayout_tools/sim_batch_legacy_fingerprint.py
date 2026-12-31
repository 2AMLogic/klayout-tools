"""Adopt a sharded Monte Carlo campaign written before #8390 keyed drawn seeds.

A map is recognised only when its fingerprint matches this request under the
pre-#8390 scheme. This checks the netlist, model library, measurements and
corner ids. Includes cannot be verified under that scheme.

A submit-only map must name the request by digest. For a digestless blocking
map with declared init lines, the user can assert the lines and unkeyed
settings (:mod:`sim_batch_init_lines`). Either way, each reused corner must
have a single worker row carrying the expected seeds. Client-synthesized
rows carry the requested seeds too and cannot prove a draw.

:mod:`sim_batch_legacy_resume` records the adoption for later collections.
A digest-backed map can also be inspected with a read-only partial attach.
"""

from __future__ import annotations

import json
import os
import threading
from typing import TYPE_CHECKING, Any

from ._broken_pipe import print_diagnostic
from .sim_checkpoint_file import (
    FINGERPRINT_SCHEME,
    FINGERPRINT_SCHEME_KEY,
    LEGACY_FINGERPRINT_SCHEME,
)
from .sim_errors import SimError

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .sim_batch_shards import ShardFingerprint
    from .sim_corner_point import CornerPoint

#: The opt-in, on ``--resume`` and on ``--attach <map> --collect-partial``.
FLAG = "--adopt-legacy-fingerprint"
#: Written into an adopted map. Kept through its later rewrites, and read by
#: the harvest and the attach to know collected corners need verifying.
ADOPTED_KEY = "adopted_legacy_fingerprint"
#: Inside it: ``{corner_id: reason}`` for the legacy checkpoint's corners that
#: were set aside to run again, so a later report can list them too.
CHECKPOINT_EXCLUDED_KEY = "checkpoint_unverified"
#: Inside it: the legacy checkpoint's corners that were kept, likewise.
CHECKPOINT_VERIFIED_KEY = "checkpoint_verified"
#: How a refusal names the scheme, with the bound it marks.
LEGACY_SCHEME = (
    "the pre-#8390 fingerprint scheme (written before #8390 keyed the "
    "Monte Carlo drawn seeds)"
)
#: ``reason`` of an unverified unit: no single row of the report is this
#: unit's, the row names no seeds, or it is one the client synthesized (which
#: carries the expected ones without showing a run).
NO_EVIDENCE = "no worker evidence of the drawn seeds"
#: ``reason`` of an unverified unit: the worker's seeds differ from those
#: this request draws for it.
OTHER_SEEDS = "worker evidence names other seeds than this request draws"
#: Codes of the rows the client's PDK gate puts in place of a worker's
#: (``sim_batch``). They are built from the request, seeds included.
PDK_WITHHELD_CODES = frozenset({"pdk_stamp_mismatch", "pdk_stamp_not_comparable"})

_ShardResult = tuple[list[dict[str, Any]], str | None, dict[str, Any] | None]


class LegacyAdoption:
    """A pre-#8390 map of this request that was admitted, and what collecting
    under it verified: ``verified`` corner ids and ``{corner_id: reason}`` for
    the units without matching worker evidence. Thread-safe: a fleet's shards
    record concurrently."""

    KEY = "legacy_fingerprint"
    LABEL = "legacy fingerprint adoption"

    def __init__(self, path: str, stored: str, current: str) -> None:
        self.path = path
        self.stored = stored
        self.current = current
        self._lock = threading.Lock()
        self.verified: list[str] = []
        self.unverified: dict[str, str] = {}

    def record(self, verified: list[str], unverified: dict[str, str]) -> None:
        with self._lock:
            self.verified.extend(verified)
            self.unverified.update(unverified)

    def covers(self, environment: dict[str, Any] | None) -> bool:
        return True  # every job of the map predates the seed key

    def judge(
        self, corner_id: str, corner: Any, point: Any, environment: Any
    ) -> str | None:
        return bound_evidence(corner_id, corner, point)

    def fresh(self) -> LegacyAdoption:
        return LegacyAdoption(self.path, self.stored, self.current)

    def merge(self, other: LegacyAdoption) -> None:
        self.record(other.verified, other.unverified)

    def report(self) -> dict[str, Any]:
        """``environment.remote.legacy_fingerprint``: the two fingerprints and
        the units collected under the adopted map, by verdict."""
        with self._lock:
            return {
                "stored_fingerprint": self.stored,
                "current_fingerprint": self.current,
                "fingerprint_scheme": FINGERPRINT_SCHEME,
                "stored_fingerprint_scheme": LEGACY_FINGERPRINT_SCHEME,
                "verified_units": sorted(set(self.verified) - set(self.unverified)),
                "unverified_units": [
                    {"corner_id": corner_id, "reason": reason}
                    for corner_id, reason in sorted(self.unverified.items())
                ],
            }

    def attach(self, environment: dict[str, Any] | None) -> dict[str, Any]:
        return {**(environment or {}), self.KEY: self.report()}


def refuse_misapplied(
    resume: bool | None, attach_job_id: str | None, collect_partial: bool
) -> None:
    """Refuse ``FLAG`` where it has nothing to adopt: it recovers on
    ``--resume``, or reads on ``--attach <shard map> --collect-partial``.

    A map attach needs ``--collect-partial`` whatever the map holds: a plain
    attach may launch a shard, so the same command must not turn from a
    refusal into a paid launch once a ``--resume`` has migrated the map."""
    from . import sim_batch

    if attach_job_id is not None and attach_job_id.endswith(".json"):
        if collect_partial:
            return
        raise SimError(
            f"{FLAG} with --attach reads a pre-#8390 shard map without writing "
            "it, so it needs --collect-partial (a plain attach may launch "
            "shards the map must then record)",
            code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
        )
    if resume:
        return
    raise SimError(
        f"{FLAG} recovers a retained shard map: pass it with --resume, or with "
        "--attach <batch-shards.json> --collect-partial to report one",
        code="adopt_legacy_requires_resume",
    )


def read_map(path: str) -> dict[str, Any] | None:
    """The shard map at ``path``, ``None`` without one or unreadable (the
    ordinary refusal follows, with its own message)."""
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            document = json.load(handle)
        str(document["fingerprint"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return document


def _resolve(current: ShardFingerprint | None) -> str:
    return str(current() if callable(current) else current)


def is_legacy(document: dict[str, Any], current: ShardFingerprint | None) -> bool:
    """Whether ``document`` (a shard map) was written for this very request
    under the pre-#8390 scheme and so mismatches the current one. A request
    that scheme hashed the same (no Monte Carlo samples, includes or init
    lines) is never legacy: its map already matches.

    Only a map that records no scheme and mismatches the current hash is a
    candidate; the legacy hash is not computed for any other."""
    from .sim_batch_shard_fingerprint import RunFingerprint

    if FINGERPRINT_SCHEME_KEY in document or not isinstance(current, RunFingerprint):
        return False
    if document.get("fingerprint") == current():
        return False
    legacy = current.legacy()
    return legacy is not None and document.get("fingerprint") == legacy


def require_provenance(
    action: str, path: str, document: dict[str, Any], request: dict[str, Any]
) -> None:
    """Verify the recorded request of a digest-backed legacy adoption."""
    from . import sim_batch, sim_batch_init_lines, sim_batch_shards
    from .sim_batch_shard_map import DISPATCH_DIGEST_FIELD

    code = sim_batch.BATCH_SHARD_MANIFEST_CODE
    if DISPATCH_DIGEST_FIELD in document and document[DISPATCH_DIGEST_FIELD] != (
        sim_batch_shards.dispatched_request_sha256(request)
    ):
        raise SimError(
            f"{action}: shard map {path} records a different {DISPATCH_DIGEST_FIELD}. "
            f"{FLAG} requires the request the shards were submitted from.",
            code=code,
        )
    if document.get("request_sha256") is None:
        raise SimError(
            f"{action}: shard map {path} was written under {LEGACY_SCHEME} and "
            "records no request digest (a blocking run's map); "
            f"{FLAG} cannot verify it -- collect a shard on its own with "
            "`--attach <job id>`, or run the request again without --resume "
            "in another -o directory",
            code=code,
        )
    mismatch = sim_batch_shards.shard_map_mismatch(document, request)
    if mismatch is not None:
        opt_in = (
            f"{FLAG} cannot override this digest; "
            if (request.get("options") or {}).get("ngspice_init")
            else ""
        )
        raise SimError(
            f"{action}: shard map {path} was written under {LEGACY_SCHEME} and "
            f"was submitted from a different request ({mismatch}), so the "
            f"Monte Carlo seed schedule cannot be established; {opt_in}"
            "pass the request the shards were submitted from",
            code=code,
        )
    sim_batch_init_lines.refuse_map(action, path, document, request)


def require_resolvable_circuit(
    action: str, path: str, current: ShardFingerprint | None
) -> None:
    """Refuse a legacy map of a deck with includes: that scheme keyed the top
    deck only (#8395), and no retained evidence shows which include bytes its
    shards ran."""
    from . import sim_batch
    from .sim_batch_shard_fingerprint import RunFingerprint

    if isinstance(current, RunFingerprint):
        unkeyed = current.worker_libraries if action == "--resume" else ()
        inputs = [*unkeyed, *current.legacy_model_inputs()]
        if inputs:
            raise SimError(
                f"{action}: {FLAG} cannot verify model or netlist .lib dependencies "
                f"used by the worker ({', '.join(inputs)}) for shard map {path}. "
                "Keep the map and collect individual shards with `--attach <job id>`.",
                code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
            )
    closure = current.closure if isinstance(current, RunFingerprint) else None
    if closure is not None and not closure:
        return
    raise SimError(
        f"{action}: shard map {path} was written under {LEGACY_SCHEME}, which "
        "did not key the netlist .include closure (#8395); "
        + (
            f"this deck includes {len(closure)} file(s) whose bytes cannot be "
            "shown to be those its shards ran"
            if closure
            else "this run holds no include closure to compare"
        )
        + f"; {FLAG} cannot adopt it. Collect a shard with `--attach <job id>`, "
        "or run the request again without --resume in another -o directory",
        code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
    )


def _codes(corner: dict[str, Any]) -> set[str]:
    return {
        str(d.get("code"))
        for d in corner.get("diagnostics") or ()
        if isinstance(d, dict)
    }


def never_ran(corner: dict[str, Any]) -> bool:
    """Whether ``corner`` is a client-synthesized report of a unit that never
    ran: its seeds are the request's own expectation, not evidence."""
    from .sim_batch_resume import NEVER_RAN_CODES

    return not NEVER_RAN_CODES.isdisjoint(_codes(corner))


def seed_evidence(corner: dict[str, Any], point: CornerPoint) -> str | None:
    """Why a collected ``corner`` that ran is not worker evidence for
    ``point``: ``None`` when it is the worker's own row and carries exactly
    the seeds this request draws for that unit."""
    if not PDK_WITHHELD_CODES.isdisjoint(_codes(corner)):
        return NO_EVIDENCE
    sample = corner.get("monte_carlo")
    if point.mc_seed is None:
        return None if sample is None else OTHER_SEEDS
    expected = {
        "sample_index": point.sample_index,
        "seed": point.mc_seed["rndseed"],
        "process_seed": point.mc_seed["process_seed"],
        "mismatch_seed": point.mc_seed["mismatch_seed"],
    }
    if not isinstance(sample, dict) or any(field not in sample for field in expected):
        return NO_EVIDENCE
    return None if all(sample[k] == v for k, v in expected.items()) else OTHER_SEEDS


def bound_evidence(
    corner_id: str, corner: dict[str, Any] | None, point: CornerPoint | None
) -> str | None:
    """:func:`seed_evidence` for the row filed under ``corner_id``, which must
    name that id itself and be a run of the request's unit of that id."""
    if (
        corner is None
        or point is None
        or corner.get("corner_id") != corner_id
        or never_ran(corner)
    ):
        return NO_EVIDENCE
    return seed_evidence(corner, point)


def verified_result(
    result: _ShardResult,
    points: list[CornerPoint],
    measurements_spec: list[dict[str, Any]],
    adoption: Any,
) -> _ShardResult:
    """One collected shard under an adopted map, in the order of ``points``.
    Each unit takes the one row the report files under its corner id, never
    the row at its position. A corner that ran is kept when its worker
    evidence names the seeds this request draws for its unit; each other unit
    becomes an unrun ``lost_shard`` corner saying why, so it runs again. A unit
    already reported as unrun passes through: it is outstanding, not
    unverifiable, and the dispatch runs it anyway."""
    from .sim_remote import _unrun_corner_report

    corners, engine_version, environment = result
    if not adoption.covers(environment):
        return result
    rows: dict[Any, list[dict[str, Any]]] = {}
    for row in corners:
        rows.setdefault(row.get("corner_id"), []).append(row)
    kept: list[dict[str, Any]] = []
    verified: list[str] = []
    unverified: dict[str, str] = {}
    for point in points:
        matches = rows.get(point.corner_id, [])
        corner = matches[0] if len(matches) == 1 else None
        if corner is not None and never_ran(corner):
            kept.append(corner)
            continue
        reason = adoption.judge(point.corner_id, corner, point, environment)
        if reason is None and corner is not None:
            kept.append(corner)
            verified.append(point.corner_id)
            continue
        unverified[point.corner_id] = reason or NO_EVIDENCE
        unrun = _unrun_corner_report(
            point,
            measurements_spec,
            "lost_shard",
            message=(
                f"{adoption.LABEL}: {unverified[point.corner_id]} "
                "for this unit; it runs again"
            ),
        )
        if corner is not None and not PDK_WITHHELD_CODES.isdisjoint(_codes(corner)):
            # The PDK gate's refusal is still why this unit has no result.
            unrun["diagnostics"] = [*corner["diagnostics"], *unrun["diagnostics"]]
        kept.append(unrun)
    adoption.record(verified, unverified)
    return kept, engine_version, environment


def recorded_adoption(document: dict[str, Any], path: str, fingerprint: str) -> Any:
    """The adoption a retained map records, if any: of the drawn seeds (issue
    #11555: every corner its shards yield is verified against the request's)
    or of unknown init lines (#11960)."""
    adopted = document.get(ADOPTED_KEY)
    if not isinstance(adopted, dict):
        from . import sim_batch_init_lines  # deferred: it imports this module

        return sim_batch_init_lines.recorded_adoption(document, path)
    adoption = LegacyAdoption(path, str(adopted.get("fingerprint")), fingerprint)
    excluded = adopted.get(CHECKPOINT_EXCLUDED_KEY)
    if isinstance(excluded, dict) and all(
        isinstance(k, str) and isinstance(v, str) for k, v in excluded.items()
    ):
        adoption.unverified.update(excluded)
    verified = adopted.get(CHECKPOINT_VERIFIED_KEY)
    if isinstance(verified, list):
        adoption.verified.extend(unit for unit in verified if isinstance(unit, str))
    return adoption


def manifest_adoption(manifest: Any) -> Any:
    """The adoption recorded in the map ``manifest`` retains, if any: what a
    dispatch or attach that reads an adopted map verifies its jobs through."""
    from .sim_batch_init_lines import InitAdoption

    if manifest is None:
        return None
    adoption = recorded_adoption(
        manifest._location, manifest.path, str(manifest._fingerprint)
    )
    if isinstance(adoption, InitAdoption) and not manifest.read_only:
        adoption.persist = manifest.save_adoption_verdict
    return adoption


def verified_entry(
    adoption: Any,
    result: _ShardResult,
    entry: dict[str, Any],
    by_id: dict[str, Any],
    measurements_spec: list[dict[str, Any]],
    replacement_jobs: set[str],
) -> list[dict[str, Any]]:
    """The corners of one harvested shard, unchanged unless the map records an
    adoption (issue #11555): then each corner without matching worker
    evidence is replaced by an unrun unit, so it is neither checkpointed nor
    reused and the dispatch runs it again. Its job joins ``replacement_jobs``:
    re-attaching to it would only return the same rows."""
    from . import sim_batch_init_lines, sim_batch_shard_map

    if adoption is None:
        return result[0]
    unit_ids = sim_batch_shard_map.recorded_units(entry) or []
    # As in dispatch: reserve durably, so an unsaved verdict reruns these units.
    checking = sim_batch_init_lines.checks_legacy_draws(adoption, str(entry["job_id"]))
    if checking:
        adoption.begin_dispatch(unit_ids)
    found = adoption.fresh()
    points = [by_id[unit] for unit in unit_ids]
    rows = verified_result(result, points, measurements_spec, found)[0]
    adoption.merge(found)
    if checking:
        adoption.finish_dispatch(set(unit_ids), result[2])
    if found.unverified:
        replacement_jobs.add(str(entry["job_id"]))
    return rows


def harvested_block(adoption: Any) -> dict[str, Any]:
    """What a harvest that collected under an adoption adds to its
    ``environment.remote`` (issue #11555); ``{}`` without an adoption."""
    if adoption is None:
        return {}
    notice_unverified(adoption, "--resume")
    return {adoption.KEY: adoption.report()}


def attach_adoption(
    document: dict[str, Any],
    path: str,
    current: ShardFingerprint | None,
    *,
    requested: bool,
) -> LegacyAdoption | None:
    """``--attach <shard map>``'s reading of a pre-#8390 map (issue #11555):
    ``None`` unless the map is one and ``requested``.
    :func:`refuse_misapplied` has already required ``--collect-partial``, and
    :func:`attach_fingerprint` checks the provenance before the map is opened."""
    if not requested or not is_legacy(document, current):
        return None
    return LegacyAdoption(path, str(document["fingerprint"]), _resolve(current))


def notice_unverified(adoption: Any, action: str) -> None:
    """Say on stderr that results of an adopted map's jobs were set aside."""
    if adoption.unverified:
        print_diagnostic(
            f"klt sim: notice: {action}: {len(adoption.unverified)} unit(s) of the "
            "adopted shard map were set aside on worker evidence "
            f"({adoption.KEY}.unverified_units); those results are not reused"
        )


def verified_attach(
    result: _ShardResult,
    artifacts_dir: str,
    points: list[CornerPoint],
    measurements_spec: list[dict[str, Any]],
    request: dict[str, Any],
) -> _ShardResult:
    """``--attach <job id>`` beside an adopted map: that job may be one the
    adoption retained, so its corners get the same check as a harvest's."""
    from . import sim_batch, sim_batch_init_lines

    path = os.path.join(artifacts_dir, sim_batch.BATCH_SHARDS_FILENAME)
    document = read_map(path)
    if document is None:
        return result
    adoption = recorded_adoption(document, path, str(document["fingerprint"]))
    if adoption is None:
        return result
    if adoption.covers(result[2]):
        sim_batch_init_lines.require_asserted_request(
            "--attach: shard map " + path,
            document.get(sim_batch_init_lines.ADOPTED_KEY),
            request,
        )
    corners, engine_version, environment = verified_result(
        result, points, measurements_spec, adoption
    )
    return corners, engine_version, adoption.attach(environment)
