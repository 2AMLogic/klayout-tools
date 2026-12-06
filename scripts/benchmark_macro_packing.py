#!/usr/bin/env python3
"""Measure explicit replay and compact column placement on the same geometry."""

from __future__ import annotations

import argparse
import hashlib
import json
import time
from collections.abc import Callable
from fractions import Fraction
from functools import partial
from pathlib import Path

import verify_macro_packing as verifier

from klayout_tools import gen_compose_compact

DATA = Path(__file__).resolve().parents[1] / "benchmarks" / "macro-packing"
NM_PER_UM = 1000
GRID_UM = 0.001
DEFAULT_BUDGET_NS = 1_000_000_000


def replay(path: Path) -> list[verifier.Placement]:
    # Sorting keeps duplicate and unknown IDs visible to the verifier.
    return sorted(verifier.load_placement(path), key=lambda row: row.id)


def _offset_nm(offset_um: float) -> int:
    nm = Fraction(str(offset_um)) * NM_PER_UM
    if nm.denominator != 1:
        raise ValueError(f"column offset {offset_um} µm is off the 1 nm grid")
    return nm.numerator


def compact_column(case: verifier.Case) -> list[verifier.Placement]:
    order = sorted(case.footprints)
    boxes = {
        name: {
            "x0": 0.0,
            "y0": 0.0,
            "x1": fp.width / NM_PER_UM,
            "y1": fp.height / NM_PER_UM,
        }
        for name, fp in case.footprints.items()
    }
    offsets, _ = gen_compose_compact.compute_compact_placement(
        order, boxes, case.clearance / NM_PER_UM, GRID_UM
    )
    return [
        verifier.Placement(
            name,
            case.core.x0 + _offset_nm(offsets[name]["x"]),
            case.core.y0 + _offset_nm(offsets[name]["y"]),
            case.footprints[name].width,
            case.footprints[name].height,
        )
        for name in order
    ]


def measure(
    case: verifier.Case,
    candidate: Callable[[], list[verifier.Placement]],
    budget_ns: int,
    clock: Callable[[], int] = time.monotonic_ns,
) -> dict:
    """Time one candidate through verification. Only credit a verdict before expiry."""
    start = clock()
    verdict = verifier.verify(case, candidate()) if budget_ns > 0 else None
    elapsed = clock() - start
    row = {
        "status": "unresolved_feasibility",
        "elapsed_ns": elapsed,
        "first_legal_ns": None,
        "first_target_ns": None,
        "score": None,
        "violations": verdict["violations"] if verdict else [],
    }
    if verdict is None or elapsed >= budget_ns:
        return row
    if not verdict["geometry_legal"]:
        row["status"] = "rejected"
        return row
    row.update(
        status="legal",
        first_legal_ns=elapsed,
        first_target_ns=elapsed if verdict["target_met"] else None,
        score={
            key: verdict[key]
            for key in (
                "bbox_nm",
                "occupied_area_nm2",
                "enclosing_area_nm2",
                "open_area_nm2",
                "open_fraction",
                "target_met",
            )
        },
    )
    return row


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def benchmark(budget_ns: int) -> dict:
    runner_sha = sha256(Path(__file__))
    column_sha = sha256(Path(gen_compose_compact.__file__))
    rows = []
    for stem in ("small", "gf180"):
        manifest = DATA / f"{stem}-case.json"
        witness = DATA / f"{stem}-placement.csv"
        case = verifier.load_case(manifest)
        common = {
            "case_id": case.case_id,
            "case_manifest": manifest.name,
            "case_sha256": sha256(manifest),
            "seed": "deterministic",
            "budget_ns": budget_ns,
        }
        rows.append(
            {
                **common,
                "engine": "explicit_replay",
                "engine_sha256": runner_sha,
                "timing_kind": "replay_and_verification",
                "placement_csv": witness.name,
                "placement_sha256": sha256(witness),
                **measure(case, partial(replay, witness), budget_ns),
            }
        )
        rows.append(
            {
                **common,
                "engine": "compact_column",
                "engine_sha256": column_sha,
                "timing_kind": "placement_and_verification",
                **measure(case, partial(compact_column, case), budget_ns),
            }
        )
    return {
        "schema_version": 1,
        "runner_sha256": runner_sha,
        "verifier_sha256": sha256(Path(verifier.__file__)),
        "constraints": {
            "coordinate_frame": "absolute lower-left corners in nm",
            "order": "ascending string ID",
            "orientation": "translation only",
            "column_anchor": "core lower-left corner",
            "column_grid_nm": 1,
        },
        "rows": rows,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--budget-ns",
        type=int,
        default=DEFAULT_BUDGET_NS,
        help="wall-clock budget per candidate including verification (default: 1 s)",
    )
    args = parser.parse_args()
    if args.budget_ns < 0:
        parser.error("--budget-ns must be nonnegative")
    print(json.dumps(benchmark(args.budget_ns), indent=2))


if __name__ == "__main__":
    main()
