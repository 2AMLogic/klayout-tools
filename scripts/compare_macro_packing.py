#!/usr/bin/env python3
"""Compare flat and hierarchical macro-packing search on identical fixtures (#10005).

Epic #8890's benchmark comparison (issue #8889): every measured row of the
macro-packing benchmark in one table, by design family, each with its
leaf-to-outer-box open area, its 3% target verdict, its routed verdict where
a flow was run, its runtime, and the placements or routes that failed. The
recorded results of the earlier phases are joined as they lie; the three
candidate flows of Phase 4's second increment are measured by ``--measure``
and kept under ``flows``. Without it the recorded comparison is rebuilt from
what is on disk, so a clean checkout replays it offline.

    python3 scripts/compare_macro_packing.py                 # rebuild from the record
    python3 scripts/compare_macro_packing.py --measure \
        > benchmarks/macro-packing/comparison.json
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "benchmarks" / "macro-packing"
RECORD = DATA / "comparison.json"
FLOWS = {
    "routed_candidates": DATA / "routed-candidates" / "case.json",
    "dense_pair": DATA / "routed-candidates" / "pair-case.json",
    "five_transistor_ota": DATA / "routed-candidates" / "ota-case.json",
}
FAMILIES = ("exact", "gf180", "hierarchical", "routed")
TARGET = [3, 100]


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _row(family, fixture, search, **fields) -> dict:
    return {
        "family": family,
        "fixture": fixture,
        "search": search,
        "open_fraction": None,
        "target_met": None,
        "outcome": None,
        "routed": None,
        "placements_failed": 0,
        "routes_failed": 0,
        "elapsed_ns": None,
        **fields,
    }


def _replays(doc: dict) -> list[dict]:
    """The explicit replay and compact column rows of Phase 1."""
    family = {"two-squares": "exact", "gf180-cryo-char-4um": "gf180"}
    rows = []
    for row in doc["rows"]:
        score = row["score"] or {}
        legal = row["status"] == "legal"
        outcome = "unresolved_feasibility"
        if legal:
            outcome = "verified_geometry" if score["target_met"] else "budget_exhausted"
        elif row["status"] == "rejected":
            outcome = "budget_exhausted"
        rows.append(
            _row(
                family[row["case_id"]],
                row["case_id"],
                row["engine"],
                outcome=outcome,
                open_fraction=score.get("open_fraction"),
                target_met=score.get("target_met"),
                placements_failed=int(not legal),
                elapsed_ns=row["elapsed_ns"],
            )
        )
    return rows


def _hierarchy(doc: dict) -> list[dict]:
    rows = []
    for row in doc["rows"]:
        score = row["leaf_score"] or {}
        rows.append(
            _row(
                "hierarchical",
                row["fixture"],
                row["mode"],
                outcome=row["outcome"],
                open_fraction=score.get("open_fraction"),
                target_met=score.get("target_met"),
                oracle_target_met=row["oracle_target_met"],
                placements_failed=int(score == {}),
                elapsed_ns=row["elapsed_ns"],
            )
        )
    return rows


def _floorplans(doc: dict) -> list[dict]:
    rows = []
    for row in doc["rows"]:
        verdict = row["verification"] or {}
        rows.append(
            _row(
                "gf180",
                row["case_id"],
                row["engine"]
                if row["engine"] != "maxrects"
                else f"maxrects/{row['initial']}",
                outcome=row["outcome"],
                open_fraction=verdict.get("open_fraction"),
                target_met=verdict.get("target_met"),
                placements_failed=int(row["verification"] is None),
                elapsed_ns=row["elapsed_ns"],
            )
        )
    return rows


def _held_out(doc: dict) -> list[dict]:
    """The frozen held-out routed benchmark (#8894): one compact column per design."""
    rows = []
    for row in doc["rows"]:
        checked = all(c["verdict"] == "pass" for c in row["checks"].values())
        passed = row["route_verdict"] == "complete" and checked
        rows.append(
            _row(
                "routed",
                row["id"],
                "compact_column",
                outcome="verified_routed" if passed else "route_rejected",
                open_fraction=row["open_fraction"],
                target_met=row["target_met"],
                routed="pass" if passed else "rejected",
                routes_failed=int(row["route_verdict"] != "complete"),
                checks_failed=sum(
                    c["verdict"] != "pass" for c in row["checks"].values()
                ),
                elapsed_ns=round(row["elapsed_seconds"] * 1e9),
            )
        )
    return rows


def _witness(doc: dict) -> dict:
    """The GF180 CryoChar selection routing as it was routed and recorded (#10005)."""
    verdicts = doc["verdicts"]
    return _row(
        "gf180",
        "gf180-selection-top",
        "recorded/route.py",
        outcome="verified_routed" if doc["routed"] else "route_rejected",
        open_fraction=doc["geometry"]["open_fraction"],
        target_met=doc["geometry"]["target_met"],
        routed="pass" if doc["routed"] else "rejected",
        checks={name: v for name, v in verdicts.items()},
        elapsed_ns=None,
    )


def _flow(family: str, fixture: str, report: dict) -> dict:
    """One candidate flow as a comparison row."""
    flow = report["flow"] or {}
    failed = [c for c in flow.get("candidates", []) if c["verdict"] != "passed"]
    verdict = None
    if flow:
        verdict = "pass" if report["selected"] else "rejected"
    return _row(
        family,
        fixture,
        "maxrects/candidates",
        outcome=report["outcome"],
        open_fraction=report["open_fraction"],
        target_met=report["target_met"],
        routed=verdict,
        routes_failed=len(failed),
        routes_failed_at={
            stage: sum(1 for c in failed if c["failed"]["stage"] == stage)
            for stage in ("routing", "readback", "checks")
        },
        placements_failed=int(report["search"]["candidates"] == 0),
        elapsed_ns=report["elapsed_ns"],
    )


def _summary(rows: list[dict]) -> dict:
    """Target hits, routed hits and failures over a group of rows."""
    routed = [r for r in rows if r["routed"] is not None]
    return {
        "cases": len(rows),
        "target_hits": sum(1 for r in rows if r["target_met"]),
        "routed_cases": len(routed),
        "routed_hits": sum(
            1 for r in routed if r["routed"] == "pass" and r["target_met"]
        ),
        "placements_failed": sum(r["placements_failed"] for r in rows),
        "routes_failed": sum(r["routes_failed"] for r in rows),
        "elapsed_ns": sum(r["elapsed_ns"] or 0 for r in rows),
    }


def compare(flows: dict[str, dict]) -> dict:
    """The comparison: every row, then the tallies by family and by search."""
    rows = [
        *_replays(_read(DATA / "results.json")),
        *_hierarchy(_read(DATA / "interlock/results.json")),
        *_floorplans(_read(DATA / "cryochar/results.json")),
        _witness(_read(DATA / "routed/cryochar-witness/validation.json")),
        *_held_out(_read(DATA / "routed/results.json")),
        *(
            _flow("exact" if name != "five_transistor_ota" else "routed", name, report)
            for name, report in flows.items()
        ),
    ]
    families = {
        name: _summary([r for r in rows if r["family"] == name]) for name in FAMILIES
    }
    searches = {}
    for search in dict.fromkeys(r["search"] for r in rows):
        searches[search] = _summary([r for r in rows if r["search"] == search])
    return {
        "schema_version": 1,
        "target": {"open_fraction_max": TARGET, "comparison": "strict"},
        "open_area": "leaf to outer box: the tight box of the placed leaves, uncovered",
        "families": families,
        "searches": searches,
        "rows": rows,
        "flows": flows,
    }


def measure() -> dict[str, dict]:
    """Run the three candidate flows and keep their reports."""
    flows = {}
    with tempfile.TemporaryDirectory(prefix="macro-packing-flow-") as tmp:
        for name, case in FLOWS.items():
            proc = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts/route_macro_packing.py"),
                    str(case),
                    "--out",
                    str(Path(tmp) / name),
                    "--all-candidates",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            report = json.loads(proc.stdout)
            report.pop("out_dir")
            flows[name] = report
    return flows


def _without_timings(doc: dict) -> dict:
    """The comparison with every runtime removed, for a replay to compare."""
    rows = [{k: v for k, v in row.items() if k != "elapsed_ns"} for row in doc["rows"]]
    tallies = {
        name: {k: v for k, v in tally.items() if k != "elapsed_ns"}
        for name, tally in doc["searches"].items()
    }
    return {
        "rows": rows,
        "searches": tallies,
        "families": {
            name: {k: v for k, v in tally.items() if k != "elapsed_ns"}
            for name, tally in doc["families"].items()
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--measure",
        action="store_true",
        help="run the candidate flows instead of replaying",
    )
    args = parser.parse_args()
    flows = measure() if args.measure else _read(RECORD)["flows"]
    print(json.dumps(compare(flows), indent=2))


if __name__ == "__main__":
    main()
