"""Run the flat and grouped searches with the same trial and routing limits."""

from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path

import macro_packing_hierarchy as hierarchy
import macro_packing_route as route
from macro_packing_candidates import MAX_CANDIDATES, Candidate, offer
from search_macro_packing import search
from verify_macro_packing import Case, Footprint, Placement, load_case, verify

SEED = 9278
TRIAL_LIMIT = 65  # includes each search's trial-zero seed


def _at(rows: list[Placement], x: int, y: int) -> list[Placement]:
    return [replace(row, x=row.x + x, y=row.y + y) for row in rows]


def _cluster(case: Case, name: str, members: tuple[str, ...], trials: int):
    """Choose one internal floorplan, normalized to its cluster's lower-left."""
    local = Case(
        case.case_id,
        None,
        {},
        case.clearance,
        case.target,
        {key: case.footprints[key] for key in members},
    )
    found = search(local, seed=SEED, work_limit=trials - 1, candidates=0)
    if found.verification is None:
        raise ValueError(f"no internal placement for {case.case_id}/{name}")
    x0, y0, x1, y1 = found.verification["bbox_nm"]
    return Footprint(name, "cluster", x1 - x0, y1 - y0), _at(found.rows, -x0, -y0)


def _expand(local: dict, placements: list[Placement]) -> list[Placement]:
    rows = []
    for row in placements:
        if row.id in local:
            rows.extend(_at(local[row.id], row.x, row.y))
        else:
            rows.append(row)
    return sorted(rows, key=lambda row: row.id)


def _grouped(case: Case, groups: tuple[tuple[str, ...], ...]):
    """Pack children first, then pack their parent boxes and verify the leaves."""
    shares = hierarchy.slices(TRIAL_LIMIT, len(groups) + 1)
    footprints = dict(case.footprints)
    local = {}
    for index, (members, trials) in enumerate(zip(groups, shares[:-1], strict=True)):
        name = f"cluster_{index}"
        cluster, local[name] = _cluster(case, name, members, trials)
        footprints[name] = cluster
        for member in members:
            del footprints[member]
    parent = replace(
        case, footprints=footprints, pins=(), connectivity=(), router=None, checks={}
    )
    found = search(parent, seed=SEED, work_limit=shares[-1] - 1)
    (plan,) = hierarchy.plans(case)
    ranked = []
    for _, candidate in found.candidates:
        rows = _expand(local, candidate.rows)
        score = verify(case, rows)
        if score["geometry_legal"]:
            rank = (not score["target_met"], score["enclosing_area_nm2"])
            offer(
                ranked,
                rank,
                Candidate(rows, score, candidate.attempts, plan),
                MAX_CANDIDATES,
            )
    rejected = len(found.candidates) - len(ranked)
    # A proof about packed cluster rectangles is not a proof about the leaves.
    return ranked, "budget_exhausted", rejected


def _results(case: Case, manifest: Path, out: Path, ranked, outcome: str) -> dict:
    flow = (
        route.select(case, ranked, out, case_dir=manifest.parent, exhaust=True)
        if case.router
        else None
    )
    selected = flow.selected if flow else None
    best = ranked[0][1] if ranked else None
    score = best.verification if best else None
    if selected:
        score = selected.detail["geometry"]
    if flow:
        outcome = flow.outcome(outcome)
    return {
        "outcome": outcome,
        "score": score,
        "best_geometry": hierarchy.explicit(case, best.rows) if best else None,
        "candidate_count": len(ranked),
        "routed": {
            "verified_routed": "pass",
            "routed_unchecked": "unchecked",
            "route_rejected": "rejected",
        }.get(outcome),
        "attempted_routes": len(flow.attempts) if flow else 0,
        "failures": {
            stage: sum(attempt.stage == stage for attempt in flow.attempts)
            for stage in route.STAGES
        }
        if flow
        else {},
        "selected": hierarchy.explicit(case, selected.candidate.rows)
        if selected
        else None,
        "checks": selected.detail["checks"] if selected else {},
    }


def measure(manifest: Path, groups: tuple[tuple[str, ...], ...], out: Path) -> dict:
    """Apply the original verifier and, where declared, the same route checks."""
    case = load_case(manifest)
    rows = {}
    for mode in ("flat", "grouped"):
        start = time.monotonic_ns()
        if mode == "flat":
            found = search(case, seed=SEED, work_limit=TRIAL_LIMIT - 1)
            ranked, outcome, rejected = found.candidates, found.outcome, 0
        else:
            ranked, outcome, rejected = _grouped(case, groups)
            if ranked and ranked[0][1].verification["target_met"]:
                outcome = "verified_geometry"
        result = _results(case, manifest, out / mode, ranked, outcome)
        rows[mode] = {
            **result,
            "placements_failed": rejected or int(not ranked),
            "elapsed_ns": time.monotonic_ns() - start,
        }
    return {
        "seed": SEED,
        "trial_limit": TRIAL_LIMIT,
        "candidate_limit": MAX_CANDIDATES,
        "groups": groups,
        "manifest_sha256": route.digest(manifest),
        "modes": rows,
    }
