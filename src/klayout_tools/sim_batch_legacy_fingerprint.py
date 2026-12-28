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
  must carry the seeds this request draws for it. A client-synthesized
  placeholder carries the expected seeds too, so it is no evidence of a run;
  a unit without matching evidence runs again (:func:`verified_result`).
- **Durable.** ``--resume`` rewrites the map and checkpoint under the current
  fingerprint and scheme, recording the adoption
  (:data:`ADOPTED_KEY`), so the next ``--resume`` needs no flag.
  ``--attach <map> --collect-partial`` never writes: it reports the verified
  units and lists the rest under ``environment.remote.legacy_fingerprint``.

Scope: sharded ``batch`` work in that one legacy format. A map of any other
scheme is refused with the scheme named.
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
    _Checkpoint,
    _load_checkpoint,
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
#: How a refusal names the scheme, with the bound it marks.
LEGACY_SCHEME = (
    "the pre-#8390 fingerprint scheme (written before #8390 keyed the "
    "Monte Carlo drawn seeds)"
)
#: ``reason`` of an unverified unit: the report names no seeds, or is a
#: client placeholder (which carries the expected ones without a run).
NO_EVIDENCE = "no worker evidence of the drawn seeds"
#: ``reason`` of an unverified unit: the worker's seeds differ from those
#: this request draws for it.
OTHER_SEEDS = "worker evidence names other seeds than this request draws"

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
                "verified_units": sorted(self.verified),
                "unverified_units": [
                    {"corner_id": corner_id, "reason": reason}
                    for corner_id, reason in sorted(self.unverified.items())
                ],
            }

    def attach(self, environment: dict[str, Any] | None) -> dict[str, Any]:
        return {**(environment or {}), "legacy_fingerprint": self.report()}


def refuse_misapplied(resume: bool | None, attach_job_id: str | None) -> None:
    """Refuse ``FLAG`` where it has nothing to adopt: it recovers on
    ``--resume``, or reads on ``--attach <shard map> --collect-partial``."""
    if resume or (attach_job_id is not None and attach_job_id.endswith(".json")):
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


def legacy_of(current: ShardFingerprint | None) -> str | None:
    """This request's fingerprint as a client before #8390 computed it, or
    ``None`` when the run cannot recompute it."""
    from .sim_batch_shard_fingerprint import RunFingerprint

    return current.legacy() if isinstance(current, RunFingerprint) else None


def is_legacy(document: dict[str, Any], current: ShardFingerprint | None) -> bool:
    """Whether ``document`` (a shard map) was written for this very request
    under the pre-#8390 scheme and so mismatches the current one. A request
    that scheme hashed the same (no Monte Carlo samples, includes or init
    lines) is never legacy: its map already matches."""
    legacy = legacy_of(current)
    if legacy is None or document.get("fingerprint") != legacy:
        return False
    return legacy != _resolve(current)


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

    closure = current.closure() if isinstance(current, RunFingerprint) else None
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


def never_ran(corner: dict[str, Any]) -> bool:
    """Whether ``corner`` is a client-synthesized report of a unit that never
    ran: its seeds are the request's own expectation, not evidence."""
    from .sim_batch_resume import NEVER_RAN_CODES

    return any(
        isinstance(d, dict) and d.get("code") in NEVER_RAN_CODES
        for d in corner.get("diagnostics") or ()
    )


def seed_evidence(corner: dict[str, Any], point: CornerPoint) -> str | None:
    """Why a collected ``corner`` that ran is not worker evidence for
    ``point``: ``None`` when it carries exactly the seeds this request draws
    for that unit."""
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


def verified_result(
    result: _ShardResult,
    points: list[CornerPoint],
    measurements_spec: list[dict[str, Any]],
    adoption: LegacyAdoption,
) -> _ShardResult:
    """One collected shard under an adopted map. A corner that ran is kept
    when its worker evidence names the seeds this request draws for its unit;
    each other unit that claims a run becomes an unrun ``lost_shard`` corner
    saying why, so it runs again and never stands as this request's result.
    A unit the shard already reports as unrun passes through: it is
    outstanding, not unverifiable, and the dispatch runs it anyway."""
    from .sim_remote import _unrun_corner_report

    corners, engine_version, environment = result
    kept: list[dict[str, Any]] = []
    verified: list[str] = []
    unverified: dict[str, str] = {}
    for position, point in enumerate(points):
        corner = corners[position] if position < len(corners) else None
        if corner is not None and never_ran(corner):
            kept.append(corner)
            continue
        reason = None if corner is None else seed_evidence(corner, point)
        if reason is None and corner is not None:
            kept.append(corner)
            verified.append(point.corner_id)
            continue
        unverified[point.corner_id] = reason or NO_EVIDENCE
        kept.append(
            _unrun_corner_report(
                point,
                measurements_spec,
                "lost_shard",
                message=(
                    f"legacy fingerprint adoption: {unverified[point.corner_id]} "
                    "for this unit; it runs again"
                ),
            )
        )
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
    return adoption


def verified_entry(
    adoption: LegacyAdoption | None,
    corners: list[dict[str, Any]],
    entry: dict[str, Any],
    by_id: dict[str, Any],
    measurements_spec: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """``corners`` of one harvested shard, unchanged unless the map records an
    adoption (issue #11555): then each corner without matching worker
    evidence is replaced by an unrun unit, so it is neither checkpointed nor
    reused and the dispatch runs it again."""
    from . import sim_batch_shard_map

    if adoption is None:
        return corners
    unit_ids = sim_batch_shard_map.recorded_units(entry) or []
    return verified_result(
        (corners, None, None),
        [by_id[unit] for unit in unit_ids],
        measurements_spec,
        adoption,
    )[0]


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
    collect_partial: bool,
    requested: bool,
) -> LegacyAdoption | None:
    """``--attach <shard map>``'s reading of a pre-#8390 map (issue #11555):
    ``None`` unless the map is one and ``requested``. Refused without
    ``--collect-partial``: the read writes nothing, so a plain attach could
    launch a shard the map must then record. :func:`attach_fingerprint`
    checks the provenance before the map is opened."""
    from . import sim_batch

    if not requested or not is_legacy(document, current):
        return None
    if not collect_partial:
        raise SimError(
            f"{FLAG} with --attach reads a pre-#8390 shard map without writing "
            "it, so it needs --collect-partial (a plain attach may launch "
            "shards the map must then record)",
            code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
        )
    return LegacyAdoption(path, str(document["fingerprint"]), _resolve(current))


def notice_unverified(adoption: LegacyAdoption, action: str) -> None:
    """Say on stderr that units of an adopted map were set aside to run again."""
    if adoption.unverified:
        print_diagnostic(
            f"klt sim: notice: {action}: {len(adoption.unverified)} unit(s) of the "
            "adopted legacy shard map had no matching worker evidence "
            "(legacy_fingerprint.unverified_units); they run again"
        )


def adopt_for_resume(
    artifacts_dir: str,
    request: dict[str, Any],
    current: ShardFingerprint | None,
    corner_points: list[CornerPoint],
    *,
    requested: bool,
    active: bool,
) -> LegacyAdoption | None:
    """``--resume``'s hook, run before the checkpoint is opened.

    ``active`` is the harvest's own gate (``--resume`` on ``batch``, neither
    dry run, submit-only nor attach). Returns ``None`` when there is nothing
    to adopt: no map, one already under the current fingerprint, or one of
    any other scheme -- the harvest's own refusal then follows. A legacy map
    is refused unless ``requested`` and its provenance verifies; then the map
    and checkpoint are rewritten under the current fingerprint, so the rest
    of the run needs no flag, and the adoption is returned."""
    from . import sim_batch
    from .sim_batch_launch_seen import publish_shard_map
    from .sim_checkpoint import _checkpoint_path

    if not active:
        return None
    path = os.path.join(artifacts_dir, sim_batch.BATCH_SHARDS_FILENAME)
    document = read_map(path)
    if document is None or not is_legacy(document, current):
        return None
    require_provenance("--resume", path, document, request)
    require_resolvable_circuit("--resume", path, current)
    stored, now = str(document["fingerprint"]), _resolve(current)
    if not requested:
        raise SimError(
            f"--resume: shard map {path} was written under {LEGACY_SCHEME} "
            f"(fingerprint: map {stored[:12]}, request {now[:12]}); its "
            "finished units can be verified and kept: re-run with --resume "
            f"{FLAG}, or delete it or drop --resume",
            code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
        )
    adoption = LegacyAdoption(path, stored, now)
    kept = _adopt_checkpoint(
        _checkpoint_path(artifacts_dir), request, now, corner_points, adoption
    )
    document["fingerprint"] = now
    document[FINGERPRINT_SCHEME_KEY] = FINGERPRINT_SCHEME
    document[ADOPTED_KEY] = {
        "fingerprint": stored,
        "fingerprint_scheme": LEGACY_FINGERPRINT_SCHEME,
        **(
            {CHECKPOINT_EXCLUDED_KEY: adoption.unverified}
            if adoption.unverified
            else {}
        ),
    }
    publish_shard_map(path, document)
    print_diagnostic(
        f"klt sim: --resume: shard map {path} was written under {LEGACY_SCHEME}; "
        f"its fingerprint ({stored[:12]}) is this request's under that scheme, "
        f"so it is adopted under the current one ({now[:12]}); {kept} "
        "checkpointed unit(s) kept"
    )
    notice_unverified(adoption, "--resume")
    return adoption


def _adopt_checkpoint(
    path: str,
    request: dict[str, Any],
    now: str,
    corner_points: list[CornerPoint],
    adoption: LegacyAdoption,
) -> int:
    """Rewrite a legacy ``checkpoint.json`` under ``now``, keeping the corners
    whose worker evidence matches this request. The digest the map verified
    lets the file name this request (so #11270's rule reuses it), and the
    fingerprint it now carries keys the init lines. Returns how many were
    kept; nothing is written when none were."""
    from . import sim_batch_shards

    completed, engine_version, _, _, libraries, _ = _load_checkpoint(
        path, adoption.stored
    )
    by_id = {point.corner_id: point for point in corner_points}
    verified: dict[str, dict[str, Any]] = {}
    unverified: dict[str, str] = {}
    for corner_id, corner in completed.items():
        point = by_id.get(corner_id)
        reason = (
            NO_EVIDENCE
            if point is None or never_ran(corner)
            else seed_evidence(corner, point)
        )
        if reason is None:
            verified[corner_id] = corner
        else:
            unverified[corner_id] = reason
    adoption.record(list(verified), unverified)
    checkpoint = _Checkpoint(path, now)
    checkpoint.request_sha256 = sim_batch_shards.resume_request_sha256(request)
    checkpoint.record_many(verified.items(), engine_version, libraries)
    return len(verified)
