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
* the slices read the same netlist and model files, as far as their reports
  record them.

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
from dataclasses import dataclass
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
)
from ._jsonnum import is_int
from ._provenance import sha256_file
from .sim_errors import SimError
from .sim_measurement_grading import _attach_not_reached_count
from .sim_merge import MergeError

#: ``merge.kind`` of a report merged from unit slices.
MERGE_KIND = "unit_slices"

#: Report-level ``diagnostics[]`` codes a run judges over all of its rows, so
#: the merge judges them again instead of keeping one slice's answer.
_GRID_JUDGED = (
    sim_process_legs.PROCESS_LEG_CHECK_CODE,
    sim_mismatch_scale.UNREACHED_FAMILY_CODE,
    sim_mismatch_scale.NO_SPREAD_CODE,
)

#: What every slice has to agree on to be one run: ``(where, key, label)``.
_AGREED = (
    ("report", "schema_version", "schema_version"),
    ("report", "netlist", "simulated netlist"),
    ("environment", "engine", "engine"),
    ("environment", "netlist_identity", "netlist identity"),
    ("environment", "netlist_sha256", "netlist digest"),
    ("environment", "models_lib_sha256", "model library digest"),
    ("environment", "models_param_file_sha256", "model parameter file digest"),
)


@dataclass(frozen=True)
class _Slice:
    path: str
    report: dict[str, Any]
    offset: int
    count: int
    block: dict[str, Any]

    @property
    def last(self) -> int:
        return self.offset + self.count - 1

    def units(self) -> str:
        return f"units {self.offset} to {self.last}"


def _resolve(request_path: str, pdk_root: str | None) -> Any:
    """The request as a run resolves it, with nothing written or dispatched.

    It is the resolution of a local ``--dry-run``, so the engine binary has to
    be found on this host and an ``engine_version`` pin is checked against it;
    no deck is run."""
    from . import sim

    try:
        request = sim.load_request(request_path)
        if "commands" in request or "decks" in request:
            raise SimError(
                "unit slices are cut from a corner request; deck-list and "
                "command-list requests have none"
            )
        return sim._prepare_sim_request(
            request_path,
            request=request,
            artifacts_dir=None,
            backend="local",
            max_workers=None,
            hosts=None,
            budget_s=None,
            resume=None,
            plot_dir=None,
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


def _load_slice(path: str) -> _Slice:
    report = sim_merge._load_json(path, "report")
    if report.get("mode") in ("decks", "commands"):
        raise MergeError(f"{path}: deck-list and command-list reports have no units")
    corners = report.get("corners")
    if not isinstance(corners, list) or not all(
        isinstance(c, dict) and isinstance(c.get("corner_id"), str) for c in corners
    ):
        raise MergeError(f"{path}: not a klt sim report (no corners[] list)")
    block = (report.get("environment") or {}).get(sim_slice.ENVIRONMENT_KEY)
    if not isinstance(block, dict):
        raise MergeError(
            f"{path}: not a unit slice -- the report records no "
            f"environment.{sim_slice.ENVIRONMENT_KEY}. Only reports of `klt sim "
            "--shard`/`--units` runs of one request recombine; independent "
            "runs each draw their own sample sequence"
        )
    offset, count, total = (block.get(key) for key in ("offset", "count", "total"))
    if (
        not (is_int(offset) and is_int(count) and is_int(total))
        or offset < 0
        or count < 1
        or offset + count > total
        or not isinstance(block.get("expansion_sha256"), str)
    ):
        raise MergeError(
            f"{path}: environment.{sim_slice.ENVIRONMENT_KEY} is not a valid "
            "slice record (offset, count, total, expansion_sha256)"
        )
    return _Slice(path, report, offset, count, block)


def _identity(corner_id: str, sample: Any, seeds: Any) -> tuple[Any, ...]:
    if sample is None:
        return (corner_id,)
    return (corner_id, sample, *seeds)


def _point_identity(point: Any) -> tuple[Any, ...]:
    seed = point.mc_seed or {}
    return _identity(
        point.corner_id,
        point.sample_index,
        [seed.get(key) for key in ("rndseed", "process_seed", "mismatch_seed")],
    )


def _row_identity(row: dict[str, Any]) -> tuple[Any, ...]:
    sampled = row.get("monte_carlo")
    if not isinstance(sampled, dict):
        return _identity(row["corner_id"], None, ())
    return _identity(
        row["corner_id"],
        sampled.get("sample_index"),
        [sampled.get(key) for key in ("seed", "process_seed", "mismatch_seed")],
    )


def _foreign(part: _Slice, resolved: Any, digest: str) -> tuple[str, str] | None:
    """``(refusal code, message)`` when ``part`` is not a slice of this
    request's expansion, else ``None``."""
    points = resolved.corner_points
    recorded = (part.report.get("environment") or {}).get("request_identity")
    if recorded != resolved.request_identity:
        return sim_merge.CODE_REQUEST_MISMATCH, (
            f"{part.path}: request_identity {recorded} is not this request's "
            f"{resolved.request_identity} -- the slice was run from another "
            "request (a different seed, sample count, netlist or measurement)"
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
    for index, row in enumerate(rows, start=part.offset):
        if _row_identity(row) != _point_identity(points[index]):
            return sim_merge.CODE_CORNER_MISMATCH, (
                f"{part.path}: row {row['corner_id']!r} is not the request's "
                f"unit {index} ({points[index].corner_id!r}) with its sample "
                "index and seeds"
            )
    return None


def _tiling(parts: list[_Slice], total: int) -> list[tuple[str, str]]:
    """``(refusal code, message)`` for every gap, repeat and overlap."""
    problems: list[tuple[str, str]] = []
    reach: _Slice | None = None  # the slice reaching furthest so far
    seen: dict[tuple[int, int], _Slice] = {}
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


def _section_library_digests(part: _Slice) -> list[Any]:
    """Each per-section library's digest. Every slice lists the request's whole
    set, in one order; the paths beside them are the host's own."""
    entries = (part.report.get("environment") or {}).get("corner_section_libs")
    return [
        entry.get("sha256") if isinstance(entry, dict) else entry
        for entry in entries or []
    ]


def _edited_dependencies(parts: list[_Slice]) -> list[str]:
    """Model library dependencies that two slices read differently.

    Whole closures are not comparable: a slice lists only the sections it ran,
    and what one ``.lib`` card resolves to depends on the cards before it. Two
    facts are. A path relative to one root library is one file, whichever
    section reached it, so its digest may not change; and one sequence of cards
    resolves to one set of files. A slice without an observation (``null``)
    says nothing here.
    """
    from . import sim_model_closure  # reaches the runners, as _resolve's sim does

    digests: dict[tuple[str, str], tuple[str, _Slice]] = {}
    resolutions: dict[tuple[tuple[str, str], ...], tuple[list[Any], _Slice]] = {}
    problems: dict[str, None] = {}  # ordered, each once: sections share files
    for part in parts:
        for group in sim_model_closure.runner_closure(part.report) or []:
            for entry in group:
                for name, digest in entry["files"].items():
                    key = (entry["library"], name)
                    known, first = digests.setdefault(key, (digest, part))
                    if known != digest:
                        problems[
                            f"{part.path}: {entry['library']} dependency {name!r} "
                            f"has digest {digest}, {known} in {first.path}"
                        ] = None
            cards = tuple((entry["library"], entry["section"]) for entry in group)
            files = [sorted(entry["files"]) for entry in group]
            resolved, first = resolutions.setdefault(cards, (files, part))
            if resolved != files:
                problems[
                    f"{part.path}: the model cards {list(cards)} read files {files}, "
                    f"{resolved} in {first.path}"
                ] = None
    return list(problems)


def _disagreements(parts: list[_Slice]) -> list[str]:
    def read(part: _Slice, where: str, key: str) -> Any:
        report = part.report
        return (report if where == "report" else report.get("environment") or {}).get(
            key
        )

    problems = []
    for part in parts[1:]:
        for where, key, label in _AGREED:
            mine, theirs = read(part, where, key), read(parts[0], where, key)
            if mine != theirs:
                problems.append(
                    f"{part.path}: {label} {mine!r} differs from {theirs!r} "
                    f"in {parts[0].path}"
                )
        if _section_library_digests(part) != _section_library_digests(parts[0]):
            problems.append(
                f"{part.path}: per-section model library digests differ from "
                f"{parts[0].path}"
            )
        if sim_merge._capture_only(part.report) != sim_merge._capture_only(
            parts[0].report
        ):
            problems.append(
                f"{part.path}: coverage.capture_only differs from {parts[0].path}"
            )
    return problems + _edited_dependencies(parts)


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
    resolved = _resolve(request_path, pdk_root)
    points = resolved.corner_points
    digest = sim_slice.expansion_sha256(points)
    parts = [_load_slice(path) for path in report_paths]
    problems = [
        found for part in parts if (found := _foreign(part, resolved, digest))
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
    disagreements = _disagreements(parts)
    if disagreements:
        raise MergeError(
            "refusing to merge: " + "; ".join(disagreements),
            code=sim_merge.CODE_INCONSISTENT_SHARDS,
        )
    return _merge(request_path, resolved, parts, digest)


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


def _merge(
    request_path: str, resolved: Any, parts: list[_Slice], digest: str
) -> dict[str, Any]:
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
        capture_only=sim_merge._capture_only(reports[0]),  # agreed: _disagreements
        grid_stats=grid_stats,
        summarise=sim_merge._all_summarised(reports),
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
    request_sha256 = sha256_file(request_path)
    merged["merge"] = {
        "schema_version": sim_merge.MERGE_SCHEMA_VERSION,
        "kind": MERGE_KIND,
        "shard_count": len(parts),
        "unit_count": len(corners),
        "expansion_sha256": digest,
        "shards": [
            {
                "id": f"{part.offset}:{part.count}",
                "request": os.path.basename(request_path),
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
    return merged
