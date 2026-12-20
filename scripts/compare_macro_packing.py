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
FLOW_IDS = {"five_transistor_ota": "five-transistor-ota"}
# The held-out fixture is the single qualifying design in routed/manifest.json.
# Groups use the case's existing physical blocks and do not alter the netlist.
PAIRS = {
    "two-squares": ("exact", DATA / "small-case.json", (("00", "01"),)),
    "routed_candidates": ("exact", FLOWS["routed_candidates"], (("cap", "sink"),)),
    "dense_pair": ("exact", FLOWS["dense_pair"], (("sink", "src"),)),
    "gf180-cryo-char-4um": (
        "gf180",
        DATA / "gf180-case.json",
        tuple((f"{i:02}", f"{i + 1:02}") for i in range(0, 10, 2)),
    ),
    "five-transistor-ota": (
        "routed",
        FLOWS["five_transistor_ota"],
        (("diffpair", "mirror"),),
    ),
}


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _row(family, fixture, search, **fields) -> dict:
    return {
        "family": family,
        "fixture": fixture,
        "design": "gf180-cryo-char" if family == "gf180" else fixture,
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
                target_met=_strict_target(score),
                fixture_target_met=score.get("target_met"),
                oracle_target_met=row["oracle_target_met"],
                placements_failed=int(score == {}),
                elapsed_ns=row["elapsed_ns"],
            )
        )
    return rows


def _strict_target(score: dict) -> bool | None:
    return (
        100 * score["open_area_nm2"] < 3 * score["enclosing_area_nm2"]
        if score
        else None
    )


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
        outcome="verified_routed" if doc["verified"] else "route_rejected",
        open_fraction=doc["geometry"]["open_fraction"],
        target_met=doc["geometry"]["target_met"],
        routed="pass" if doc["verified"] else "rejected",
        signals_verified=doc["signals_verified"],
        checks={name: v for name, v in verdicts.items()},
        checks_failed=sum(v not in {"pass", "within"} for v in verdicts.values()),
        elapsed_ns=None,
    )


def _flow(family: str, fixture: str, report: dict) -> dict:
    """One candidate flow as a comparison row."""
    flow = report["flow"] or {}
    failed = [c for c in flow.get("candidates", []) if c["verdict"] != "passed"]
    return _row(
        family,
        fixture,
        "maxrects/candidates",
        outcome=report["outcome"],
        open_fraction=report["open_fraction"],
        target_met=report["target_met"],
        routed={
            "verified_routed": "pass",
            "routed_unchecked": "unchecked",
            "route_rejected": "rejected",
        }.get(report["outcome"]),
        routes_failed=sum(c["failed"]["stage"] == "routing" for c in failed),
        checks_failed=sum(c["failed"]["stage"] == "checks" for c in failed),
        routes_failed_at={
            stage: sum(1 for c in failed if c["failed"]["stage"] == stage)
            for stage in ("routing", "readback", "checks")
        },
        placements_failed=int(report["search"]["candidates"] == 0)
        + sum(c["failed"]["stage"] == "readback" for c in failed),
        elapsed_ns=report["elapsed_ns"],
    )


def _paired_rows(paired: dict[str, dict]) -> list[dict]:
    rows = []
    for name, pair in paired.items():
        family, manifest, _ = PAIRS[name]
        for mode, result in pair["modes"].items():
            score = result["score"] or {}
            failures = result["failures"]
            rows.append(
                _row(
                    family,
                    name,
                    f"paired/{mode}",
                    manifest=str(manifest.relative_to(DATA)),
                    open_fraction=score.get("open_fraction"),
                    target_met=score.get("target_met"),
                    outcome=result["outcome"],
                    routed=result["routed"],
                    routes_failed=failures.get("routing", 0),
                    checks_failed=failures.get("checks", 0),
                    placements_failed=result["placements_failed"]
                    + failures.get("readback", 0),
                    elapsed_ns=result["elapsed_ns"],
                )
            )
    return rows


def _summary(rows: list[dict]) -> dict:
    """Target hits, routed hits and failures over a group of rows."""
    routed = [r for r in rows if r["routed"] is not None]
    return {
        "runs": len(rows),
        "fixtures": len({r["fixture"] for r in rows}),
        "designs": len({r["design"] for r in rows}),
        "target_hits": sum(1 for r in rows if r["target_met"]),
        "routed_runs": len(routed),
        "routed_designs": len({r["design"] for r in routed}),
        "routed_hits": sum(
            1 for r in routed if r["routed"] == "pass" and r["target_met"]
        ),
        "placements_failed": sum(r["placements_failed"] for r in rows),
        "routes_failed": sum(r["routes_failed"] for r in rows),
        "checks_failed": sum(r.get("checks_failed", 0) for r in rows),
        "elapsed_ns": sum(r["elapsed_ns"] or 0 for r in rows),
    }


def compare(flows: dict[str, dict], paired: dict[str, dict]) -> dict:
    """The comparison: every row, then the tallies by family and by search."""
    rows = [
        *_replays(_read(DATA / "results.json")),
        *_hierarchy(_read(DATA / "interlock/results.json")),
        *_floorplans(_read(DATA / "cryochar/results.json")),
        _witness(_read(DATA / "routed/cryochar-witness/validation.json")),
        *_held_out(_read(DATA / "routed/results.json")),
        *(
            _flow(
                "exact" if name != "five_transistor_ota" else "routed",
                FLOW_IDS.get(name, name),
                report,
            )
            for name, report in flows.items()
        ),
        *_paired_rows(paired),
    ]
    families = {
        name: _summary([r for r in rows if r["family"] == name]) for name in FAMILIES
    }
    searches = {}
    for search in dict.fromkeys(r["search"] for r in rows):
        searches[search] = _summary([r for r in rows if r["search"] == search])
    return {
        "schema_version": 2,
        "target": {"open_fraction_max": TARGET, "comparison": "strict"},
        "open_area": "leaf to outer box: the tight box of the placed leaves, uncovered",
        "families": families,
        "searches": searches,
        "rows": rows,
        "flows": flows,
        "paired": paired,
    }


def measure() -> tuple[dict[str, dict], dict[str, dict]]:
    """Run the three candidate flows and keep their reports."""
    from macro_packing_paired import measure as measure_pair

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
        paired = {
            name: measure_pair(manifest, groups, Path(tmp) / name)
            for name, (_, manifest, groups) in PAIRS.items()
        }
    return flows, paired


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--measure",
        action="store_true",
        help="run the candidate flows and paired searches instead of replaying",
    )
    args = parser.parse_args()
    if args.measure:
        flows, paired = measure()
    else:
        record = _read(RECORD)
        flows, paired = record["flows"], record["paired"]
    print(json.dumps(compare(flows, paired), indent=2))


if __name__ == "__main__":
    main()
