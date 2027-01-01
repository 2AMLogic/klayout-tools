"""``klt sim-merge --slices``: recombine the unit slices of one request (#12425).

A scheduler that ran one ``klt sim --shard``/``--units`` slice per job
(:mod:`klayout_tools.sim_slice`) hands the saved reports back here, in any
order, with the request they were all cut from. Nothing is simulated.

The request is expanded exactly as a run expands it, so the unit list every
slice is checked against, the measurement declarations and the Monte Carlo
statistics settings are the run's own rather than a reconstruction from a
report. A set is merged only when it is that expansion, once:

* every report is a slice (``environment.slice``) of this request
  (``environment.request_identity``) and of this expansion
  (``slice.expansion_sha256`` -- two grids can share a request identity, which
  leaves the corner grid out, and even every corner id);
* each row is the request's unit at its position: ``corner_id``, sample index
  and all three seeds;
* the slices tile ``0..total`` with no gap, repeat or overlap;
* its rows were graded under this request's policy (``slice.grading``);
* the slices read the same netlist, replacement and model files as each other
  and as the request resolves to now, as far as their reports record them
  (:mod:`klayout_tools.sim_slice_inputs`).

Anything else is a :class:`~klayout_tools.sim_merge.MergeError` refusal with
the class's code. The merged report's rows are the slices' in unit order, and
every figure over them -- counters, ``coverage``, the per-measurement rollup
with its pooled and per-corner Monte Carlo statistics, ``status`` -- is
recomputed by the helpers a run uses, as :mod:`klayout_tools.sim_merge` does
for per-request shards. ``environment`` and ``provenance`` describe the hosts
that ran the slices: one value where they agree, per-slice arrays aligned
with ``merge.shards`` where they differ.
"""

from __future__ import annotations

import copy
import os
from typing import Any

from . import (
    sim_artifact_paths,
    sim_derive,
    sim_merge,
    sim_mismatch_scale,
    sim_probit_sigma,
    sim_process_legs,
    sim_report_rollup,
    sim_slice,
    sim_slice_inputs,
    sim_slice_report,
)
from ._json_file import load_request_json_with_digest
from .sim_corner_point import CornerPoint
from .sim_errors import SimError
from .sim_measurement_grading import _attach_not_reached_count
from .sim_merge import MergeError
from .sim_slice_report import Slice

#: ``merge.kind`` of a report merged from unit slices.
MERGE_KIND = "unit_slices"

#: Report-level ``diagnostics[]`` codes a run judges over all of its rows, so
#: the merge judges them again instead of keeping one slice's answer.
_GRID_JUDGED = (
    sim_process_legs.PROCESS_LEG_CHECK_CODE,
    sim_mismatch_scale.UNREACHED_FAMILY_CODE,
    sim_mismatch_scale.NO_SPREAD_CODE,
)


def _resolve(
    request_path: str, pdk_root: str | None, *, plotted: bool
) -> tuple[Any, str]:
    """The request as a run resolves it, with nothing written or dispatched,
    and the SHA-256 of the bytes it was read from.

    It is the resolution of a local ``--dry-run``, so the engine binary has to
    be found on this host and an ``engine_version`` pin is checked against it;
    no deck is run. ``plotted`` slices ran with ``--plot``, which captures
    waveforms whatever the request says: a ``capture_only`` request that
    declares none resolves only with it."""
    from . import sim

    try:
        document, digest = load_request_json_with_digest(request_path, SimError)
        request = sim.check_loaded_request(document)
        if "commands" in request or "decks" in request:
            raise SimError(
                "unit slices are cut from a corner request; deck-list and "
                "command-list requests have none"
            )
        resolved = sim._prepare_sim_request(
            request_path,
            request=request,
            artifacts_dir=None,
            backend="local",
            max_workers=None,
            hosts=None,
            budget_s=None,
            resume=None,
            plot_dir="plots" if plotted else None,  # only its presence is read
            fail_fast_probe=None,
            fail_on_diagnostic=None,
            max_units_per_job=None,
            max_concurrent_jobs=None,
            capacity_wait_s=None,
            pdk_root=pdk_root,
            dry_run=True,
        )
    except SimError as exc:
        raise MergeError(
            f"request '{request_path}' cannot be expanded: {exc}"
        ) from None
    return resolved, digest.removeprefix("sha256:")


def _matches_point(row: dict[str, Any], point: CornerPoint) -> bool:
    """Compare a validated row with its position in the unsplit expansion."""
    if row["corner_id"] != point.corner_id:
        return False
    sample = row.get("monte_carlo")
    if sample is None:
        return point.sample_index is None
    seed = point.mc_seed
    return (
        seed is not None
        and sample["sample_index"] == point.sample_index
        and sample["seed"] == seed["rndseed"]
        and sample["process_seed"] == seed["process_seed"]
        and sample["mismatch_seed"] == seed["mismatch_seed"]
    )


def _foreign(
    part: Slice, resolved: Any, ours: dict[str, Any]
) -> tuple[str, str] | None:
    """``(refusal code, message)`` when ``part`` is not a slice of this
    request's expansion, graded as it asks, else ``None``. ``ours`` is the
    request's own :func:`klayout_tools.sim_slice.describe`."""
    points, digest = resolved.corner_points, ours["expansion_sha256"]
    recorded = part.environment.get("request_identity")
    if recorded != resolved.request_identity:
        return sim_merge.CODE_REQUEST_MISMATCH, (
            f"{part.path}: request_identity {recorded} is not this request's "
            f"{resolved.request_identity} -- the slice was run from another "
            "request (a different seed, sample count, netlist or measurement)"
        )
    if part.block["grading"] != ours["grading"]:
        return sim_merge.CODE_REQUEST_MISMATCH, (
            f"{part.path}: its rows were graded under {part.block['grading']}, "
            f"where this request asks for {ours['grading']} -- "
            "measurements[].on_unreached or options.fail_on_diagnostic changed"
        )
    if part.block["total"] != len(points) or part.block["expansion_sha256"] != digest:
        return sim_merge.CODE_CORNER_MISMATCH, (
            f"{part.path}: cut from another expansion -- {part.block['total']} "
            f"unit(s), expansion_sha256 {part.block['expansion_sha256']}, where "
            f"this request expands to {len(points)} with {digest} (the corner "
            "grid, exclusions or seeds differ)"
        )
    rows = part.report["corners"]
    if len(rows) != part.count:
        return sim_merge.CODE_CORNER_MISMATCH, (
            f"{part.path}: carries {len(rows)} row(s) for a slice of "
            f"{part.count} unit(s)"
        )
    sim_slice_report.check_rows(part, resolved)
    for index, row in enumerate(rows, start=part.offset):
        if not _matches_point(row, points[index]):
            return sim_merge.CODE_CORNER_MISMATCH, (
                f"{part.path}: row {row['corner_id']!r} is not the request's "
                f"unit {index} ({points[index].corner_id!r}) with its sample "
                "index and seeds in monte_carlo"
            )
    return None


def _tiling(parts: list[Slice], total: int) -> list[tuple[str, str]]:
    """``(refusal code, message)`` for every gap, repeat and overlap."""
    problems: list[tuple[str, str]] = []
    reach: Slice | None = None  # the slice reaching furthest so far
    seen: dict[tuple[int, int], Slice] = {}
    covered = 0
    for part in sorted(parts, key=lambda p: (p.offset, p.count)):
        first = seen.setdefault((part.offset, part.count), part)
        if first is not part:
            problems.append(
                (
                    sim_merge.CODE_DUPLICATE_SHARD,
                    f"{part.path}: second report for {part.units()} "
                    f"(first: {first.path})",
                )
            )
            continue
        if part.offset > covered:
            problems.append(
                (
                    sim_merge.CODE_MISSING_SHARD,
                    f"no report for units {covered} to {part.offset - 1}",
                )
            )
        elif reach is not None and part.offset < covered:
            problems.append(
                (
                    sim_merge.CODE_OVERLAPPING_SLICES,
                    f"{part.path}: {part.units()} overlap {reach.path} "
                    f"({reach.units()})",
                )
            )
        if reach is None or part.last > reach.last:
            reach = part
        covered = max(covered, part.last + 1)
    if covered < total:
        problems.append(
            (
                sim_merge.CODE_MISSING_SHARD,
                f"no report for units {covered} to {total - 1}",
            )
        )
    return problems


def merge_slices(
    request_path: str, report_paths: list[str], *, pdk_root: str | None = None
) -> dict[str, Any]:
    """Merge the unit slices of ``request_path`` into its unsliced report.

    ``report_paths`` may come in any order. ``pdk_root`` is ``klt sim
    --pdk-root``, for a request the slices needed it to resolve. Raises
    :class:`MergeError` -- with a refusal ``code`` when the set is not exactly
    this request's expansion -- and otherwise returns a ``klt sim`` report
    plus the additive ``merge`` block naming the slices in unit order.
    """
    parts = [sim_slice_report.load(path) for path in report_paths]
    plotted = any("plots" in part.report for part in parts)
    resolved, request_sha256 = _resolve(request_path, pdk_root, plotted=plotted)
    points = resolved.corner_points
    try:
        ours = sim_slice.describe(resolved, points)
    except SimError as exc:
        raise MergeError(f"request '{request_path}': {exc}") from None
    problems = [
        found for part in parts if (found := _foreign(part, resolved, ours))
    ] + _tiling(parts, len(points))
    if problems:
        codes = {code for code, _ in problems}
        raise MergeError(
            "refusing to merge: "
            + "; ".join(
                message
                for wanted in sim_merge._REFUSAL_PRIORITY
                for code, message in problems
                if code == wanted
            ),
            code=next(c for c in sim_merge._REFUSAL_PRIORITY if c in codes),
        )
    parts.sort(key=lambda part: part.offset)
    disagreements = sim_slice_inputs.disagreements(
        parts, resolved
    ) or sim_slice_inputs.changed_since(parts[0], request_path, resolved, ours)
    if disagreements:
        raise MergeError(
            "refusing to merge: " + "; ".join(disagreements),
            code=sim_merge.CODE_INCONSISTENT_SHARDS,
        )
    merged = _merge(resolved, parts)
    merged["merge"] = _merge_block(
        parts, ours, os.path.basename(request_path), request_sha256
    )
    return merged


def _diagnostics(
    reports: list[dict[str, Any]],
    merged: dict[str, Any],
    resolved: Any,
    corners: list[dict[str, Any]],
) -> None:
    """The report-level ``diagnostics[]``: each slice's own, once, with the
    entries a run judges over all of its rows judged again over the union."""
    kept: list[Any] = []
    for report in reports:
        for entry in report.get("diagnostics") or []:
            grid = isinstance(entry, dict) and entry.get("code") in _GRID_JUDGED
            if not grid and entry not in kept:
                kept.append(copy.deepcopy(entry))
    merged.pop("diagnostics", None)
    if kept:
        merged["diagnostics"] = kept
    info = resolved.monte_carlo_info
    sim_process_legs.attach_process_leg_check(merged, corners)
    sim_mismatch_scale.attach_unreached_families(merged, info, resolved.corner_points)
    sim_mismatch_scale.attach_no_spread(merged, info, resolved.request.get("models"))


def _merge_block(
    parts: list[Slice], ours: dict[str, Any], request: str, request_sha256: str
) -> dict[str, Any]:
    """The ``merge`` block: what was merged, one entry per slice."""
    return {
        "schema_version": sim_merge.MERGE_SCHEMA_VERSION,
        "kind": MERGE_KIND,
        "shard_count": len(parts),
        "unit_count": ours["total"],
        "expansion_sha256": ours["expansion_sha256"],
        "shards": [
            {
                "id": f"{part.offset}:{part.count}",
                "request": request,
                "request_sha256": request_sha256,
                "corner_count": part.count,
                **{
                    key: part.block[key]
                    for key in ("offset", "count", "shard_index", "shard_count")
                    if key in part.block
                },
            }
            for part in parts
        ],
    }


def _merge(resolved: Any, parts: list[Slice]) -> dict[str, Any]:
    reports = [part.report for part in parts]
    sim_artifact_paths.align_shard_outdirs(reports)
    corners = [copy.deepcopy(c) for r in reports for c in r["corners"]]
    specs = resolved.measurements_spec
    stats = resolved.monte_carlo_stats

    measurements = sim_report_rollup.rollup_measurements(specs, corners, stats)
    grid_stats = sim_probit_sigma.rollup(stats, resolved.corner_points, corners)
    coverage = sim_report_rollup.build_coverage(
        measurements,
        corners,
        capture_only=resolved.capture_only,
        grid_stats=grid_stats,
        summarise=resolved.summarise_coverage,
    )
    measurements.extend(grid_stats)
    graded = sim_report_rollup.grade_corners(corners, measurements, coverage)

    environment = sim_merge._union_blocks(
        [r.get("environment") or {} for r in reports],
        per_report=sim_merge._PER_REPORT_ENVIRONMENT,
    )
    # The union is every unit once: it is no longer a slice of anything.
    environment.pop(sim_slice.ENVIRONMENT_KEY, None)
    merged: dict[str, Any] = copy.deepcopy(reports[0])
    merged.update(
        {
            "status": graded["status"],
            "corner_count": len(corners),
            "passed": graded["passed"],
            "failed": graded["failed"],
            "errored": graded["errored"],
            "inconclusive": graded["inconclusive"],
            "diagnostic_counts": sim_report_rollup.diagnostic_counts(corners),
            "metrics": sim_report_rollup.corner_metrics(len(corners), graded),
            "environment": environment,
            "coverage": coverage,
            "measurements": measurements,
            "corners": corners,
        }
    )
    provenances = [r.get("provenance") for r in reports]
    if any(isinstance(block, dict) for block in provenances):
        merged["provenance"] = sim_merge._union_blocks(
            [block if isinstance(block, dict) else {} for block in provenances]
        )
    if any("plots" in r for r in reports):
        merged["plots"] = [p for r in reports for p in r.get("plots") or []]
    _diagnostics(reports, merged, resolved, corners)
    merged.pop("not_reached", None)
    _attach_not_reached_count(
        merged, sim_derive.per_corner_measurements(specs), corners
    )
    return merged
