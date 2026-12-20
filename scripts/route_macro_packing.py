#!/usr/bin/env python3
"""Route a search's legal candidates through the project checks (#10005).

The search reports ``candidates`` best first, each legal by the geometry
oracle alone. This command feeds them in that order through the case's
declared flow -- ``klt gen-compose`` routes the case's nets at the
candidate's explicit coordinates, the stream must place the blocks where the
candidate said, and the declared checks must pass -- and reports the first
that clears every stage with everything needed to replay it: the selected
layouts, orientations, coordinates and transformed pins, the routed stream
and each check's verdict. When none clears them, every candidate is reported
with the stage that rejected it.
"""

from __future__ import annotations

import argparse
import json
import tempfile
import time
from pathlib import Path

import macro_packing_hierarchy as hierarchy
import macro_packing_route as route
import verify_macro_packing as verifier
from macro_packing_candidates import MAX_CANDIDATES, Candidate
from search_macro_packing import search


def _candidates(case, args) -> tuple[dict, list[tuple[tuple, Candidate]]]:
    """The search's own report, and its candidates best first."""
    if args.search is None:
        result = search(
            case,
            seed=args.seed,
            work_limit=args.work_limit,
            candidates=args.candidates,
        )
        report = {
            "seed": args.seed,
            "work_limit": args.work_limit,
            "outcome": result.outcome,
            "proof": result.proof,
            "best_trial": result.best_trial,
            "verification": result.verification,
        }
        return report, list(result.candidates)
    doc = json.loads(args.search.read_text(encoding="utf-8"))
    entries = doc["candidates"]
    if len(entries) > MAX_CANDIDATES:
        raise ValueError(f"saved search contains more than {MAX_CANDIDATES} candidates")
    rebuilt = [route.rebuild(case, entry) for entry in entries]
    # Preserve the saved search's tie order, including any pin-based tie-break.
    ranked = sorted(
        (
            (
                (
                    not c.verification["target_met"],
                    c.verification["enclosing_area_nm2"],
                ),
                c,
            )
            for c in rebuilt
        ),
        key=lambda entry: entry[0],
    )
    best = ranked[0][1] if ranked else None
    if best is None and doc.get("verification") is not None:
        best = route.rebuild(case, {**doc, "attempts_to_best": doc["best_trial"]})
    verdict = best.verification if best else None
    proof = None
    if doc.get("outcome") == "proven_infeasible" and best is None:
        proof = search(case, seed=args.seed, work_limit=0, candidates=0).proof
    outcome = (
        "verified_geometry" if verdict and verdict["target_met"] else "budget_exhausted"
    )
    return {
        "seed": doc.get("seed"),
        "work_limit": doc.get("work_limit"),
        "outcome": "proven_infeasible" if proof else outcome,
        "proof": proof,
        "best_trial": best.attempts if best else None,
        "verification": verdict,
    }, ranked[: args.candidates]


def _selected(attempt: route.Attempt, case) -> dict:
    """The retained placement with its replay inputs and physical references."""
    candidate, composition = attempt.candidate, attempt.composition
    assert composition is not None
    out = attempt.files["dir"]
    blocks = (
        "id",
        "cell_name",
        "placed_cell_name",
        "orientation",
        "offset_um",
        "bbox_um",
        "source_digest",
    )
    return {
        "index": attempt.index,
        "attempts_to_best": candidate.attempts,
        "variants": candidate.plan.selection,
        **hierarchy.explicit(candidate.plan.case, candidate.rows),
        "pins": candidate.plan.pin_locations(candidate.rows),
        "ports": route.port_locations(case, candidate),
        "route": attempt.detail["route"],
        "geometry": attempt.detail["geometry"],
        "layout": {
            "cell_name": composition["cell_name"],
            "output": f"{out}/routed.gds",
            "blocks": [{key: b[key] for key in blocks} for b in composition["blocks"]],
            "bbox_um": composition["bbox_um"],
        },
        "checks": attempt.detail["checks"],
    }


def run(case, args) -> dict:
    """Search (unless a saved report is given), route the candidates, report."""
    start = time.monotonic_ns()
    out = args.out or Path(tempfile.mkdtemp(prefix=f"{case.case_id}-routed-"))
    found, candidates = _candidates(case, args)
    flow = (
        route.select(
            case,
            candidates,
            out,
            case_dir=args.case.resolve().parent,
            pdk_root=args.pdk_root,
            exhaust=args.all_candidates,
        )
        if case.router
        else None
    )
    selected = flow.selected if flow else None
    # The placement this report retains: the routed one, else the search's
    # own when nothing was routed, else nothing.
    retained = found["verification"]
    if selected:
        retained = selected.detail["geometry"]
    elif flow and flow.attempts:
        retained = None
    return {
        "schema_version": 1,
        "case_id": case.case_id,
        "outcome": flow.outcome(found["outcome"]) if flow else found["outcome"],
        "open_fraction": retained["open_fraction"] if retained else None,
        "target_met": retained["target_met"] if retained else None,
        "search": {
            **found,
            "candidate_limit": args.candidates,
            "candidates": len(candidates),
        },
        "flow": (
            {
                "stages": list(route.STAGES),
                "checks": list(flow.checks),
                "attempted": len(flow.attempts),
                "candidates": [a.report() for a in flow.attempts],
                "elapsed_ns": flow.elapsed_ns,
            }
            if flow
            else None
        ),
        "selected": _selected(selected, case) if selected else None,
        "out_dir": str(out),
        "elapsed_ns": time.monotonic_ns() - start,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", type=Path)
    parser.add_argument("--out", type=Path, help="directory for streams and reports")
    parser.add_argument("--search", type=Path, help="a saved search report to route")
    parser.add_argument("--seed", type=int, default=9278)
    parser.add_argument("--work-limit", type=int, default=64)
    parser.add_argument(
        "--candidates",
        type=int,
        default=MAX_CANDIDATES,
        help=f"candidates to try, at most {MAX_CANDIDATES}",
    )
    parser.add_argument(
        "--all-candidates",
        action="store_true",
        help="try every candidate even after one passes, for the record",
    )
    parser.add_argument("--pdk-root", type=Path, help="PDK install to route with")
    args = parser.parse_args()
    try:
        case = verifier.load_case(args.case)
        if not 0 <= args.candidates <= MAX_CANDIDATES:
            raise ValueError(f"at most {MAX_CANDIDATES} candidates can be tried")
        report = run(case, args)
    except (verifier.InputError, OSError, ValueError, KeyError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
