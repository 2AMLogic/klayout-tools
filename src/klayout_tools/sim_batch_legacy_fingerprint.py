"""A retained shard map and checkpoint written before #8390 keyed the Monte
Carlo drawn seeds (issue #11555).

That change moved the resume fingerprint of every Monte Carlo request, so a
campaign collected across sessions by an older client could be neither
resumed nor attached on a current one: the refusal was the one a genuinely
changed request gets, and the only recoveries re-billed every finished draw.
The fingerprint is also unrecorded in those artifacts -- no scheme -- so a
newer client could not say whether the client or an input had changed.

This module is the explicit way back, ``--adopt-legacy-fingerprint``:

- **Recognised, not assumed.** A map is pre-#8390 only when its stored
  fingerprint is *this* request's hash recomputed as a client before #8390
  did (:data:`~.sim_checkpoint_file.LEGACY_FINGERPRINT_SCHEME`: the same
  netlist, model library, analysis, measurements and corner ids, with no
  seeds, include closure or init lines keyed). So an edited netlist or model
  library is refused exactly as before.
- **Evidence the hash cannot give.** That scheme did not key the seeds, so the
  drawn schedule is established only by a ``request_sha256`` on the map naming
  this request (a ``--submit-only`` records one; a blocking run does not),
  which also satisfies the init-line rule (#11270). The deck's include closure
  must be empty: that scheme did not key it, and nothing retained can show
  which bytes its shards ran (#8395). A missing piece is named in the refusal.
- **Worker evidence, per unit.** Under an adopted map every collected corner
  must carry the seeds this request draws for it, in the one row the report
  files under that corner id. A client-synthesized row (never ran, or withheld
  by the PDK gate) carries the expected seeds too, so it is no evidence of a
  run; a unit without matching evidence runs again (:func:`verified_result`).
- **Durable.** ``--resume`` rewrites the map and checkpoint under the current
  fingerprint and scheme (:mod:`sim_batch_legacy_resume`), recording the
  adoption (:data:`ADOPTED_KEY`), so the next ``--resume`` needs no flag. Every
  later collection from that map verifies worker evidence too, and reports it.
  ``--attach <map> --collect-partial`` never writes: it reports the verified
  units and lists the rest under ``environment.remote.legacy_fingerprint``.

Scope: sharded ``batch`` work in that one legacy format, which records no
scheme. A map that records any scheme is never adopted.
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
        return {**(environment or {}), "legacy_fingerprint": self.report()}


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
    """Refuse a legacy map unless what it retains establishes the seeds its
    units drew: a request digest naming this request. A blocking run's map
    has none, and nothing else can stand in for it, so the flag cannot help
    there either."""
    from . import sim_batch, sim_batch_init_lines, sim_batch_shards

    code = sim_batch.BATCH_SHARD_MANIFEST_CODE
    recorded = document.get("request_sha256")
    if recorded is None:
        raise SimError(
            f"{action}: shard map {path} was written under {LEGACY_SCHEME} and "
            "records no request digest (a blocking run's map), so the Monte "
            "Carlo seeds its units drew cannot be established; "
            f"{FLAG} cannot verify it -- collect a shard on its own with "
            "`--attach <job id>`, or run the request again without --resume "
            "in another -o directory",
            code=code,
        )
    if (mismatch := sim_batch_shards.shard_map_mismatch(document, request)) is not None:
        raise SimError(
            f"{action}: shard map {path} was written under {LEGACY_SCHEME} and "
            f"was submitted from a different request ({mismatch}), so the "
            "Monte Carlo seed schedule cannot be established; pass the request "
            "the shards were submitted from",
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
        + "; collect a shard on its own with `--attach <job id>`, or run the "
        "request again without --resume in another -o directory",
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
    adoption: LegacyAdoption,
) -> _ShardResult:
    """One collected shard under an adopted map, in the order of ``points``.
    Each unit takes the one row the report files under its corner id, never
    the row at its position. A corner that ran is kept when its worker
    evidence names the seeds this request draws for its unit; each other unit
    becomes an unrun ``lost_shard`` corner saying why, so it runs again and
    never stands as this request's result. A unit the shard already reports as
    unrun passes through: it is outstanding, not unverifiable, and the
    dispatch runs it anyway."""
    from .sim_remote import _unrun_corner_report

    corners, engine_version, environment = result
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
        reason = bound_evidence(point.corner_id, corner, point)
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
                f"legacy fingerprint adoption: {unverified[point.corner_id]} "
                "for this unit; it runs again"
            ),
        )
        if corner is not None and not PDK_WITHHELD_CODES.isdisjoint(_codes(corner)):
            # The PDK gate's refusal is still why this unit has no result.
            unrun["diagnostics"] = [*corner["diagnostics"], *unrun["diagnostics"]]
        kept.append(unrun)
    adoption.record(verified, unverified)
    return kept, engine_version, environment


def recorded_adoption(
    document: dict[str, Any], path: str, fingerprint: str
) -> LegacyAdoption | None:
    """The adoption a retained map records (issue #11555): every corner its
    shards yield is verified against the request's drawn seeds."""
    adopted = document.get(ADOPTED_KEY)
    if not isinstance(adopted, dict):
        return None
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


def manifest_adoption(manifest: Any) -> LegacyAdoption | None:
    """The adoption recorded in the map ``manifest`` retains, if any: what a
    dispatch or attach that reads an adopted map verifies its jobs through."""
    if manifest is None:
        return None
    return recorded_adoption(
        manifest._location, manifest.path, str(manifest._fingerprint)
    )


def merged_block(*environments: dict[str, Any] | None) -> dict[str, Any]:
    """``{"legacy_fingerprint": ...}`` joining what each phase of one run
    verified and set aside, or ``{}`` when none of them reports an adoption."""
    blocks = [
        block
        for environment in environments
        if isinstance(block := (environment or {}).get("legacy_fingerprint"), dict)
    ]
    if not blocks:
        return {}
    unverified = {
        row["corner_id"]: row for block in blocks for row in block["unverified_units"]
    }
    verified = {unit for block in blocks for unit in block["verified_units"]}
    return {
        "legacy_fingerprint": {
            **blocks[0],
            "verified_units": sorted(verified - set(unverified)),
            "unverified_units": [unverified[unit] for unit in sorted(unverified)],
        }
    }


def verified_entry(
    adoption: LegacyAdoption | None,
    corners: list[dict[str, Any]],
    entry: dict[str, Any],
    by_id: dict[str, Any],
    measurements_spec: list[dict[str, Any]],
    replacement_jobs: set[str],
) -> list[dict[str, Any]]:
    """``corners`` of one harvested shard, unchanged unless the map records an
    adoption (issue #11555): then each corner without matching worker
    evidence is replaced by an unrun unit, so it is neither checkpointed nor
    reused and the dispatch runs it again. Its job joins ``replacement_jobs``:
    re-attaching to it would only return the same rows."""
    from . import sim_batch_shard_map

    if adoption is None:
        return corners
    unit_ids = sim_batch_shard_map.recorded_units(entry) or []
    found = LegacyAdoption(adoption.path, adoption.stored, adoption.current)
    rows = verified_result(
        (corners, None, None),
        [by_id[unit] for unit in unit_ids],
        measurements_spec,
        found,
    )[0]
    adoption.record(found.verified, found.unverified)
    if found.unverified:
        replacement_jobs.add(str(entry["job_id"]))
    return rows


def harvested_block(adoption: LegacyAdoption | None) -> dict[str, Any]:
    """What a harvest that collected under an adoption adds to its
    ``environment.remote`` (issue #11555); ``{}`` without an adoption."""
    if adoption is None:
        return {}
    notice_unverified(adoption, "--resume")
    return {"legacy_fingerprint": adoption.report()}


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


def notice_unverified(adoption: LegacyAdoption, action: str) -> None:
    """Say on stderr that units of an adopted map were set aside to run again."""
    if adoption.unverified:
        print_diagnostic(
            f"klt sim: notice: {action}: {len(adoption.unverified)} unit(s) of the "
            "adopted legacy shard map had no matching worker evidence "
            "(legacy_fingerprint.unverified_units); they run again"
        )


def directory_adoption(artifacts_dir: str) -> LegacyAdoption | None:
    """The adoption recorded by the shard map in ``artifacts_dir``, if any."""
    from . import sim_batch

    path = os.path.join(artifacts_dir, sim_batch.BATCH_SHARDS_FILENAME)
    document = read_map(path)
    if document is None:
        return None
    return recorded_adoption(document, path, str(document["fingerprint"]))


def verified_attach(
    result: _ShardResult,
    adoption: LegacyAdoption | None,
    points: list[CornerPoint],
    measurements_spec: list[dict[str, Any]],
) -> _ShardResult:
    """``--attach <job id>`` beside an adopted map: that job may be one the
    adoption retained, so its corners get the same check as a harvest's."""
    if adoption is None:
        return result
    corners, engine_version, environment = verified_result(
        result, points, measurements_spec, adoption
    )
    return corners, engine_version, adoption.attach(environment)
