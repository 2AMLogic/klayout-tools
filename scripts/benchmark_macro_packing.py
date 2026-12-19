#!/usr/bin/env python3
"""Compare macro placements under a time budget or a seeded search work limit."""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import tempfile
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path

import search_macro_packing as floorplan
import verify_macro_packing as verifier
from search_macro_packing import (
    case_orientations,
    compact_column,
    hpwl_nm,
    load_nets,
)

from klayout_tools import gen_compose_compact

DATA = Path(__file__).resolve().parents[1] / "benchmarks" / "macro-packing"
DEFAULT_BUDGET_NS = 1_000_000_000


def replay(path: Path) -> list[verifier.Placement]:
    # Sorting keeps duplicate and unknown IDs visible to the verifier.
    return sorted(verifier.load_placement(path), key=lambda row: row.id)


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


def _imported(source: bytes, package: list[str]) -> list[str]:
    """Dotted names the ``import`` statements in ``source`` may load.

    ``package`` is the importing module's own package, the anchor a relative
    import is resolved against.
    """
    targets = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            targets += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level <= len(package) + 1:
            anchor = package if node.level else []
            base = anchor[: len(anchor) - node.level + 1]
            if node.module:
                base += node.module.split(".")
            targets += [".".join([*base, alias.name]) for alias in node.names]
    return targets


def _siblings(root: Path, dotted: str) -> list[Path]:
    """Files under ``root`` that ``dotted`` and its prefixes load.

    A regular package takes precedence over a module of the same name.
    A module ends the search; only packages (including namespace
    directories) can contain further components.
    """
    found = []
    for part in dotted.split("."):
        base = root / part
        initializer = base / "__init__.py"
        module = base.with_suffix(".py")
        if initializer.is_file():
            found.append(initializer)
        elif module.is_file():
            found.append(module)
            break
        elif not base.is_dir():
            break
        root = base
    return found


def import_closure(entry: Path) -> dict[str, str]:
    """Map each module in ``entry``'s import graph to a digest of its file.

    The graph starts at ``entry`` and follows each ``import`` in a reached
    file, nested ones included, keeping a target only where it resolves under
    ``entry``'s own directory (``name.py``, or a package's ``__init__.py``).
    The standard library, ``klayout_tools`` and anything else installed
    elsewhere stay out. Keys are dotted names relative to that directory, so
    the result depends on the files alone, never on where the tree is
    checked out.
    """
    root = entry.resolve().parent
    closure: dict[str, str] = {}
    pending = [entry.resolve()]
    while pending:
        path = pending.pop()
        parts = path.relative_to(root).with_suffix("").parts
        package = list(parts[:-1])
        if parts[-1] == "__init__":
            parts = parts[:-1]
        name = ".".join(parts)
        if name in closure:
            continue
        source = path.read_bytes()
        closure[name] = hashlib.sha256(source).hexdigest()
        for dotted in _imported(source, package):
            pending += _siblings(root, dotted)
    return closure


def closure_sha256(entry: Path) -> str:
    """One digest over ``name:sha256`` lines for the closure, sorted by name."""
    lines = (
        f"{name}:{digest}\n" for name, digest in sorted(import_closure(entry).items())
    )
    return hashlib.sha256("".join(lines).encode()).hexdigest()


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
        "verifier_sha256": closure_sha256(Path(verifier.__file__)),
        "constraints": {
            "coordinate_frame": "absolute lower-left corners in nm",
            "order": "ascending string ID",
            "orientation": "translation only",
            "column_anchor": "core lower-left corner",
            "column_grid_nm": 1,
        },
        "rows": rows,
    }


def floorplan_benchmark(seed: int, work_limit: int) -> dict:
    """Compare equal attempt counts; wall time is an observation, never a cutoff."""
    directory = DATA / "cryochar"
    pins = directory / "core-pins.csv"
    nets = load_nets(pins)
    rows = []
    for stem in ("carrier", "isolated-ring"):
        manifest = directory / f"{stem}-case.json"
        witness = directory / f"{stem}-placement.csv"
        case = verifier.load_case(manifest)
        scorer = partial(hpwl_nm, nets, orientations=case_orientations(case))
        for engine, start, attempts in [
            ("compact_column", "column", 0),
            ("explicit_replay", "witness", 0),
            ("maxrects", "column", work_limit),
            ("maxrects", "witness", work_limit),
            ("maxrects", "expanded_witness", work_limit),
            ("pair_exchange", "witness", work_limit),
        ]:
            t0 = time.monotonic_ns()
            initial = compact_column(case) if start == "column" else replay(witness)
            if start == "expanded_witness":
                initial = [
                    verifier.Placement(
                        p.id, 105 * p.x // 100, 105 * p.y // 100, p.width, p.height
                    )
                    for p in initial
                ]
            result = floorplan.search(
                case,
                seed=seed,
                work_limit=attempts,
                initial=initial,
                engine="pair_exchange" if engine == "pair_exchange" else "maxrects",
                tie_break=scorer,
            )
            elapsed = time.monotonic_ns() - t0
            rows.append(
                {
                    "case_id": case.case_id,
                    "case_manifest": manifest.name,
                    "case_sha256": sha256(manifest),
                    "engine": engine,
                    "initial": start,
                    "seed": seed,
                    "work_limit": attempts,
                    "elapsed_ns": elapsed,
                    "outcome": result.outcome,
                    "best_trial": result.best_trial,
                    "verification": result.verification,
                    "hpwl_nm": scorer(result.rows) if result.rows else None,
                    "initial_hpwl_nm": scorer(initial),
                    "initial_verification": verifier.verify(case, initial),
                    "placement_sha256": hashlib.sha256(
                        floorplan.placement_csv(result.rows).encode()
                    ).hexdigest()
                    if result.rows
                    else None,
                }
            )
    return {
        "schema_version": 1,
        "regular_nets": len(nets),
        "terminals": sum(map(len, nets)),
        "pins_sha256": sha256(pins),
        "runner_sha256": sha256(Path(__file__)),
        "search_sha256": closure_sha256(Path(floorplan.__file__)),
        "column_sha256": sha256(Path(gen_compose_compact.__file__)),
        "verifier_sha256": closure_sha256(Path(verifier.__file__)),
        "rows": rows,
    }


#: The Phase 3 fixtures (#9985) and the three searches compared on each.
INTERLOCK = DATA / "interlock"
FIXTURES = ("interlock", "snug", "exchange")
MODES = ("flat", "fixed_hierarchy", "flexible_hierarchy")
SCORE_KEYS = (
    "bbox_nm",
    "occupied_area_nm2",
    "enclosing_area_nm2",
    "open_area_nm2",
    "open_fraction",
    "target_met",
)


def opened(doc: dict) -> dict:
    """The fixture as a flat case: a flexible group's default leaves are footprints."""
    out = json.loads(json.dumps(doc))
    out["case_id"] += "-flat"
    flat = {}
    for name, fp in doc["footprints"].items():
        if fp.get("flexible") and name not in doc.get("fixed_nm", {}):
            for leaf in fp["leaves"]:
                x0, y0, x1, y1 = leaf["rect_nm"]
                flat[f"{name}.{leaf['id']}"] = {
                    "kind": "leaf",
                    "width_nm": x1 - x0,
                    "height_nm": y1 - y0,
                }
        else:
            flat[name] = fp
    out["footprints"] = flat
    out["pins"] = [p for p in doc.get("pins", []) if p["block"] in flat]
    return out


def sealed(doc: dict) -> dict:
    """The fixture as a fixed hierarchy: every group is one rectangle, so every
    boundary between two is a straight cut."""
    out = json.loads(json.dumps(doc))
    out["case_id"] += "-fixed"
    for fp in out["footprints"].values():
        fp.pop("flexible", None)
    return out


def leaf_score(
    case: verifier.Case, rows: list[verifier.Placement], selection: dict[str, str]
) -> dict:
    """The oracle's area block with every group read at its leaves, flexible or not.

    ``selection`` names the rectangle each row places, as a saved CSV would.
    """
    rects = []
    for placed in rows:
        row = verifier.Placement(
            placed.id,
            placed.x,
            placed.y,
            placed.width,
            placed.height,
            selection[placed.id],
        )
        fp = case.footprints[row.id]
        shape = fp.shape(row)
        rects += [rect for _, rect in fp.leaves_at(row)] or [
            verifier.Rect(row.x, row.y, row.x + shape.width, row.y + shape.height)
        ]
    return {
        key: value
        for key, value in verifier.score(
            rects, case.target, True, case.inclusive
        ).items()
        if key in SCORE_KEYS
    }


def _tally(rows: list[dict], mode: str) -> dict:
    mine = [row for row in rows if row["mode"] == mode]
    return {
        "cases": len(mine),
        "target_hits": sum(
            bool(row["leaf_score"] and row["leaf_score"]["target_met"]) for row in mine
        ),
        "exhausted": sum(row["outcome"] == "budget_exhausted" for row in mine),
        "infeasible": sum(row["outcome"] == "proven_infeasible" for row in mine),
        "elapsed_ns": sum(row["elapsed_ns"] for row in mine),
    }


def hierarchy_benchmark(seed: int, work_limit: int) -> dict:
    """Compare flat, fixed-hierarchy and flexible-hierarchy searches.

    The three run on identical fixtures under the same seed and work limit;
    wall time is an observation, never a cutoff. Every result is scored leaf
    to outer box, so the searches are compared alike whatever a group's
    rectangle is worth to the oracle.
    """
    rows = []
    with tempfile.TemporaryDirectory() as tmp:
        for stem in FIXTURES:
            manifest = INTERLOCK / f"{stem}-case.json"
            doc = json.loads(manifest.read_text(encoding="utf-8"))
            for mode, derive in zip(MODES, (opened, sealed, lambda d: d), strict=True):
                derived = Path(tmp) / f"{stem}-{mode}.json"
                derived.write_text(json.dumps(derive(doc)), encoding="utf-8")
                case = verifier.load_case(derived)
                exchange_groups = (
                    frozenset(
                        i for i, fp in doc["footprints"].items() if fp.get("flexible")
                    )
                    if mode == "fixed_hierarchy"
                    else frozenset()
                )
                t0 = time.monotonic_ns()
                result = floorplan.search(
                    case,
                    seed=seed,
                    work_limit=work_limit,
                    extra_exchange_groups=exchange_groups,
                )
                rows.append(
                    {
                        "case_id": case.case_id,
                        "fixture": manifest.name,
                        "fixture_sha256": sha256(manifest),
                        "mode": mode,
                        "seed": seed,
                        "work_limit": work_limit,
                        "elapsed_ns": time.monotonic_ns() - t0,
                        "outcome": result.outcome,
                        "proof": result.proof,
                        "attempts_to_best": result.attempts_to_best,
                        "variants": result.plan.selection if result.plan else None,
                        "oracle_target_met": (
                            result.verification["target_met"]
                            if result.verification
                            else None
                        ),
                        "leaf_score": leaf_score(
                            case, result.rows, result.plan.selection
                        )
                        if result.rows
                        else None,
                        "placement_sha256": hashlib.sha256(
                            floorplan.placement_csv(result.rows).encode()
                        ).hexdigest()
                        if result.rows
                        else None,
                    }
                )
    return {
        "schema_version": 1,
        "seed": seed,
        "work_limit": work_limit,
        "modes": list(MODES),
        "runner_sha256": sha256(Path(__file__)),
        "search_sha256": closure_sha256(Path(floorplan.__file__)),
        "column_sha256": sha256(Path(gen_compose_compact.__file__)),
        "verifier_sha256": closure_sha256(Path(verifier.__file__)),
        "summary": {mode: _tally(rows, mode) for mode in MODES},
        "rows": rows,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--floorplan",
        action="store_true",
        help="run the two 45-macro work-limited comparisons",
    )
    mode.add_argument(
        "--hierarchy",
        action="store_true",
        help="run the three searches on the interlock fixtures",
    )
    parser.add_argument(
        "--work-limit", type=int, default=256, help="attempts per floorplan search"
    )
    parser.add_argument("--seed", type=int, default=9278)
    mode.add_argument(
        "--budget-ns",
        type=int,
        default=DEFAULT_BUDGET_NS,
        help="wall-clock budget per candidate including verification (default: 1 s)",
    )
    args = parser.parse_args()
    if args.budget_ns < 0:
        parser.error("--budget-ns must be nonnegative")
    if args.work_limit < 0:
        parser.error("--work-limit must be nonnegative")
    if args.floorplan:
        result = floorplan_benchmark(args.seed, args.work_limit)
    elif args.hierarchy:
        result = hierarchy_benchmark(args.seed, args.work_limit)
    else:
        result = benchmark(args.budget_ns)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
