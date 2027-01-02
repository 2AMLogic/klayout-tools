"""``klt place-and-route --resume`` stage commit records (issue #4411).

Each flow stage (``floorplan``/``place``/``cts``/``route``) is a separate
OpenROAD process chained by ``<top>_<stage>.odb`` checkpoints. After a stage
finishes -- including everything the Python side derives from its stdout --
the flow writes ``<top>_<stage>.commit.json`` next to the checkpoint. A later
``--resume`` run reuses a stage only when that record exists, its input hash
matches, and every artifact it names is still on disk; the first stage that
fails the check (and every stage after it) runs normally. The hash chains the
previous stage's hash, so a changed input invalidates all later stages.

A record is written *last*, so a stage killed mid-way (partial ``.odb``) has
no record and is never reused. Version 2 records store the stage's LEF rule
scan, including an empty result. Older records are replayed once so an
incomplete set of retained logs cannot pass as a clean scan.

Inside the ``route`` stage, each ``detailed_route`` pass keeps a checkpoint
of its own (:mod:`klayout_tools.place_and_route_checkpoints`, issue #11979).
Those are never stage records: a checkpoint alone commits nothing, and
``--resume --route-checkpoint <i>`` finishes the stage from one before the
stage record here is written.
"""

from __future__ import annotations

import hashlib
import json
import os
from typing import Any

from ._provenance import sha256_file
from .place_and_route_base import DETAILED_PLACEMENT_STAGES, PlaceAndRouteError
from .place_and_route_fence_audit import evidence_complete, retained_artifacts
from .place_and_route_lef_warnings import LefRuleSkip

COMMIT_SCHEMA = "klt.place_and_route.stage_commit/2"

#: Request keys that do not influence what a stage computes; the per-stage
#: script text and input-file hashes already pin everything that does.
#: ``fail_on_skipped_lef_rule`` (issue #10982) only decides whether a
#: completed stage is accepted, so a strict ``--resume`` reuses what a run
#: without the flag committed and applies the policy to its stored scan.
#:
#: The ``post_route_spef`` pass's keys (issue #11401) are consumed only
#: after the stage loop. Dropping or restoring the pass preserves the stage
#: records. With ``macro_views``, the route session always checkpoints the
#: estimated timing model, so the stage script is also independent of the pass.
#:
#: The two antenna-repair keys (issue #11979) reach only the route stage's own
#: script, which names the repair passes and their margin, so that stage's
#: record still follows them; no earlier stage reads them. Leaving them out
#: lets a request that only changes them keep its floorplan/place/cts records
#: and, through the route checkpoints' binding
#: (:mod:`klayout_tools.place_and_route_checkpoints`), finish the route stage
#: from a checkpoint written under the other setting.
_POST_ROUTE_PASS_KEYS = (
    "post_route_spef",
    "post_route_spef_engine",
    "post_route_spef_rules",
    "post_route_sdf",
    "post_route_sdf_time_unit",
    "post_route_sdf_preset_clear_arcs",
)

_REQUEST_HASH_EXCLUDE = (
    "target_stage",
    "threads",
    "stage_timeout_s",
    "pin_audit_timeout_s",
    "fail_on_skipped_lef_rule",
    *_POST_ROUTE_PASS_KEYS,
    "max_antenna_repair_iterations",
    "antenna_repair_ratio_margin",
)

# Route acceptance also depends on Python checks that do not change the Tcl.
_ROUTE_CHECK_VERSION = b"route_blocked_gcell_overflow\0"


def commit_path(output_dir: str, hdl_toplevel: str, stage: str) -> str:
    return os.path.join(output_dir, f"{hdl_toplevel}_{stage}.commit.json")


def floorplan_def_path(stage: str, floorplan: dict[str, Any]) -> str | None:
    """The ``def``-method floorplan's DEF for the one stage whose Tcl
    ``read_def``s it, exactly as the Tcl names it (issue #10279): the
    request-anchored path ``_resolve_floorplan_def_path`` produced, so the
    hash follows the file OpenROAD opens from any cwd. ``None`` for every
    other stage and floorplan method, and for a ``def_path`` validation
    leaves to the engine (a non-string, or empty).
    """
    if stage != "floorplan" or floorplan.get("method") != "def":
        return None
    def_path = floorplan.get("def_path")
    return def_path if isinstance(def_path, str) and def_path else None


def input_files(
    base: list[str | None],
    macro_liberty_paths: list[str],
    macros: list[dict[str, Any]],
    floorplan_def_path: str | None = None,
) -> list[str | None]:
    """Every file a stage's output depends on, in a stable order.

    A ``floorplan_def_path`` -- the ``def``-method floorplan's DEF, from
    :func:`floorplan_def_path` -- adds the DEF's *contents* to the stage
    key. The request and the Tcl carry only its pathname, so without this a
    DEF edited at the same path kept the old floorplan checkpoint and every
    stage chained to it. It is appended only when given, so a floorplan that
    reads no DEF keeps its key.
    """
    files = [*base, *macro_liberty_paths, *(macro["lef"] for macro in macros)]
    if floorplan_def_path:
        files.append(floorplan_def_path)
    return files


def stage_input_hash(
    *,
    stage: str,
    previous_hash: str | None,
    request: dict[str, Any],
    script_lines: list[str],
    input_files: list[str | None],
    identities: dict[str, str | None] | None = None,
) -> str:
    """Digest of everything the stage's output depends on. A file named in
    ``identities`` contributes that ``sha256:`` digest and is not read here."""
    digest = hashlib.sha256()
    # The Tcl did not change when we began rejecting unconverged placement.
    # Invalidate pre-gate checkpoints and any descendants chained to them.
    if stage in DETAILED_PLACEMENT_STAGES:
        digest.update(b"DPL-0701\0")
    if stage == "route":
        digest.update(_ROUTE_CHECK_VERSION)
    digest.update((previous_hash or "").encode())
    trimmed = {k: v for k, v in request.items() if k not in _REQUEST_HASH_EXCLUDE}
    digest.update(json.dumps(trimmed, sort_keys=True, default=str).encode())
    digest.update("\n".join(script_lines).encode())
    file_hash: str | None
    for path in input_files:
        try:
            if identities and path in identities:
                file_hash = (identities[path] or "").removeprefix("sha256:")
            else:
                file_hash = sha256_file(path)
        except OSError as exc:
            raise PlaceAndRouteError(
                f"could not hash {stage} input '{path}': {exc}"
            ) from exc
        digest.update((file_hash or "-").encode())
    return digest.hexdigest()


def load_commit(
    output_dir: str, hdl_toplevel: str, stage: str, input_hash: str
) -> dict[str, Any] | None:
    """The committed record for ``stage`` iff it is reusable, else ``None``."""
    try:
        with open(commit_path(output_dir, hdl_toplevel, stage), encoding="utf-8") as fh:
            record = json.load(fh)
    except (OSError, ValueError):
        return None
    if (
        not isinstance(record, dict)
        or record.get("schema") != COMMIT_SCHEMA
        or record.get("input_hash") != input_hash
        or not isinstance(record.get("stage_entry"), dict)
        or not isinstance(record.get("engine_logs"), list)
        or not isinstance(record.get("lef_rule_skips"), list)
    ):
        return None
    # Older route records predate per-pin library reports. Replay the route once.
    if stage == "route" and "library_limit_report_path" not in record["stage_entry"]:
        return None
    artifacts = record.get("artifacts")
    if not isinstance(artifacts, list) or not all(
        isinstance(name, str) and os.path.isfile(os.path.join(output_dir, name))
        for name in artifacts
    ):
        return None
    return record


def write_commit(
    output_dir: str,
    hdl_toplevel: str,
    stage: str,
    *,
    input_hash: str,
    artifacts: list[str],
    stage_entry: dict[str, Any],
    engine_logs: list[dict[str, Any]],
    placement_routability: dict[str, Any],
    lef_rule_skips: list[LefRuleSkip],
) -> None:
    """Atomically write the record; a failure to write is non-fatal (the
    stage simply is not resumable)."""
    record = {
        "schema": COMMIT_SCHEMA,
        "stage": stage,
        "input_hash": input_hash,
        "artifacts": artifacts,
        "stage_entry": stage_entry,
        "engine_logs": engine_logs,
        "placement_routability": placement_routability,
        "lef_rule_skips": lef_rule_skips,
    }
    path = commit_path(output_dir, hdl_toplevel, stage)
    tmp = f"{path}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(record, fh)
        os.replace(tmp, path)
    except (OSError, TypeError, ValueError):
        try:
            os.unlink(tmp)
        except OSError:
            pass


def invalidate(output_dir: str, hdl_toplevel: str, stage: str) -> None:
    """Drop a stale record before its stage re-runs, so a crash mid-stage
    cannot leave an old record next to a half-written ``.odb``."""
    try:
        os.unlink(commit_path(output_dir, hdl_toplevel, stage))
    except OSError:
        pass


def stage_artifacts(
    hdl_toplevel: str,
    stage: str,
    checkpoint_path: str,
    metrics_path: str,
    groups: list[dict[str, Any]] | None = None,
) -> list[str]:
    """File names (relative to the output dir) a committed ``stage`` must keep.
    A fenced ``groups`` also keeps the model its repeater audit reads (issue
    #11303)."""
    names = [os.path.basename(checkpoint_path), os.path.basename(metrics_path)]
    if stage == "route":
        names += [f"{hdl_toplevel}.def", f"{hdl_toplevel}.v"]
    return names + retained_artifacts(groups, hdl_toplevel, stage)


def reuse_or_invalidate(
    output_dir: str,
    hdl_toplevel: str,
    stage: str,
    input_hash: str,
    artifacts: list[str],
    *,
    attempt: bool,
) -> dict[str, Any] | None:
    """The record to reuse for ``stage``, or ``None`` after dropping any stale
    record because the stage must (re)run. ``attempt`` is False when resume is
    off or an earlier stage already re-ran."""
    record = (
        load_commit(output_dir, hdl_toplevel, stage, input_hash) if attempt else None
    )
    if (
        record is not None
        and set(artifacts) <= set(record["artifacts"])
        and evidence_complete(output_dir, artifacts)
    ):
        record["placement_routability"] = record.get("placement_routability") or {}
        # Fields a record from an older klt may lack. A missing `clock_mode`
        # (issue #10681) can only mean ideal: a constrained `cts` script now
        # measures it, so an older record of that stage, or of the `route`
        # stage chained to it, no longer matches its hash.
        entry = record["stage_entry"]
        entry.setdefault("threads", 1)
        entry.setdefault("clock_roots", [])
        entry.setdefault("clock_mode", "ideal")
        return record
    invalidate(output_dir, hdl_toplevel, stage)
    return None


def annotate_response(
    response: dict[str, Any],
    resume: bool,
    resumed_stages: list[str],
    route_checkpoint: int | None = None,
) -> None:
    """Additive response field (issue #4411): present only under ``--resume``.
    ``route_checkpoint`` (issue #11979) is the pass the route stage resumed
    from, ``route_checkpoint`` in the same block."""
    if resume:
        response["resume"] = {"resumed_stages": resumed_stages}
        if route_checkpoint is not None:
            response["resume"]["route_checkpoint"] = route_checkpoint
