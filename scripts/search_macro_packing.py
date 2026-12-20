#!/usr/bin/env python3
"""Search a hard-macro case and emit an independently verified explicit placement.

The best few distinct legal placements met on the way are reported as
``candidates`` for routed verification (#10004): geometry verdicts only, the
reported placement first.
"""

from __future__ import annotations

import argparse
import csv
import json
import random
from collections import defaultdict
from collections.abc import Callable
from fractions import Fraction
from functools import partial
from io import StringIO
from pathlib import Path

import macro_packing_hierarchy as hierarchy
import macro_packing_refine as refine
import verify_macro_packing as verifier
from macro_packing_candidates import MAX_CANDIDATES, Candidate, offer
from macro_packing_hierarchy import SearchResult, case_orientations
from verify_macro_packing import DEFAULT_VARIANT, Case, Placement, Rect

from klayout_tools import gen_compose_compact
from klayout_tools.gen_compose_base import ORIENTATIONS

NM_PER_UM = 1000
GRID_UM = 0.001


def _offset_nm(offset_um: float) -> int:
    nm = Fraction(str(offset_um)) * NM_PER_UM
    if nm.denominator != 1:
        raise ValueError(f"column offset {offset_um} µm is off the 1 nm grid")
    return nm.numerator


def compact_column(case: verifier.Case) -> list[verifier.Placement]:
    x0, y0 = (case.core.x0, case.core.y0) if case.core else (0, 0)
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
            x0 + _offset_nm(offsets[name]["x"]),
            y0 + _offset_nm(offsets[name]["y"]),
            case.footprints[name].width,
            case.footprints[name].height,
        )
        for name in order
    ]


def _at(case: Case, name: str, x: int, y: int) -> Placement:
    fp = case.footprints[name]
    return Placement(name, x, y, fp.width, fp.height)


def _frame(case: Case, rng: random.Random, trial: int) -> Rect:
    if case.core:
        return case.core
    # Without a hard outline, use a finite trial bin. Include absolute anchors
    # and keepouts, with room to try either side of them across restarts.
    # Include routing clearances and room for access on both sides.
    reserved = [*case.regions.values(), *case.routing.corridors.values()]
    xs = [0, *(p[0] for p in case.fixed.values()), *(r.x0 for r in reserved)]
    ys = [0, *(p[1] for p in case.fixed.values()), *(r.y0 for r in reserved)]
    spacing = max([case.clearance, *(c.clearance for c in case.routing.channels)])
    spacing += 2 * (case.routing.access or 0)
    width = sum(fp.width + spacing for fp in case.footprints.values())
    height = sum(fp.height + spacing for fp in case.footprints.values())
    xmax = max([*xs, *(r.x1 for r in reserved)])
    ymax = max([*ys, *(r.y1 for r in reserved)])
    x = min(xs) - (rng.randrange(width + 1) if trial % 4 == 2 else 0)
    y = min(ys) - (rng.randrange(height + 1) if trial % 4 == 3 else 0)
    return Rect(x, y, xmax + width, ymax + height)


def _restart(
    case: Case,
    initial: list[Placement],
    best: list[Placement],
    rng: random.Random,
    trial: int,
) -> list[Placement] | None:
    if best and trial % 8 == 0:
        vertical = trial % 16 == 0
        return refine.slide(case, refine.slide(case, best, vertical), not vertical)
    frame = _frame(case, rng, trial)
    anchors = [_at(case, i, *xy) for i, xy in sorted(case.fixed.items())]
    order = sorted(case.footprints.keys() - case.fixed.keys())
    if best and order and trial % 2:
        # Repack a neighbourhood of the incumbent in the spaces left by
        # its other blocks. Fixed instances always stay anchored.
        frame = refine.enclosure(case, best)
        order = rng.sample(order, rng.randint(1, len(order)))
        held = set(case.footprints) - set(order) - case.fixed.keys()
        anchors.extend(row for row in best if row.id in held)
    elif trial == 0:
        # Even an out-of-outline column seed supplies a spatial ordering.
        rank = {
            p.id: n
            for n, p in enumerate(sorted(initial, key=lambda p: (p.x, p.y, p.id)))
        }
        order.sort(key=lambda i: rank.get(i, len(rank)))
    else:
        rng.shuffle(order)
        if trial % 4 != 0:
            order.sort(
                key=lambda i: (
                    case.footprints[i].width
                    * case.footprints[i].height
                    * rng.uniform(0.5, 1.5)
                ),
                reverse=True,
            )
        if trial % 4 == 2:
            min_width = max(fp.width for fp in case.footprints.values())
            if frame.x1 - frame.x0 >= min_width:
                frame = Rect(
                    frame.x0,
                    frame.y0,
                    frame.x0 + rng.randint(min_width, frame.x1 - frame.x0),
                    frame.y1,
                )
    return refine.maxrects(case, frame, anchors, order, trial % 3)


def _validate_search(case: Case, work_limit: int, engine: str, candidates: int) -> None:
    if work_limit < 0:
        raise ValueError("work limit must be nonnegative")
    if not 0 <= candidates <= MAX_CANDIDATES:
        raise ValueError(f"at most {MAX_CANDIDATES} candidates can be kept")
    if engine not in ("maxrects", "pair_exchange"):
        raise ValueError(f"unknown search engine {engine!r}")
    for fp in case.footprints.values():
        for variant in fp.shapes:
            if not set(variant.orientations) <= ORIENTATIONS:
                where = (
                    fp.id
                    if variant.name == DEFAULT_VARIANT
                    else f"{fp.id} variant {variant.name!r}"
                )
                raise ValueError(f"{where} declares an unsupported compose orientation")


def search(
    case: Case,
    *,
    seed: int,
    work_limit: int,
    initial: list[Placement] | None = None,
    tie_break: Callable[[list[Placement]], int] | None = None,
    engine: str = "maxrects",
    extra_exchange_groups: frozenset[str] = frozenset(),
    candidates: int = MAX_CANDIDATES,
) -> SearchResult:
    """Keep the best verified placement. Trial zero denotes the input seed.

    Every variant assignment of the case is searched in turn (#9395); a case
    without variants is one assignment, searched as in Phase 1. The declared
    routing space is kept throughout (#10004), and the best ``candidates``
    distinct legal placements are kept for routed verification.
    """
    _validate_search(case, work_limit, engine, candidates)
    return hierarchy.search(
        case,
        seed=seed,
        work_limit=work_limit,
        initial=initial,
        tie_break=tie_break,
        engine=engine,
        flat=_search_fixed,
        extra_exchange_groups=extra_exchange_groups,
        candidates=candidates,
    )


def _search_fixed(
    case: Case,
    *,
    seed: int,
    work_limit: int,
    initial: list[Placement] | None = None,
    tie_break: Callable[[list[Placement]], int] | None = None,
    engine: str = "maxrects",
    candidates: int = MAX_CANDIDATES,
) -> SearchResult:
    """The Phase 1 search over one fixed rectangle per footprint.

    A flexible group is refined as its leaves (#9985), which is what lets it
    interlock. The core-area proof is ``hierarchy.search``'s to take before
    this runs.
    """
    rng = random.Random(seed)
    initial = compact_column(case) if initial is None else initial
    # A legal trial can guide later moves even if compose cannot replay it.
    incumbent: list[Placement] = []
    best_key = None
    pool: list[tuple[tuple, Candidate]] = []
    # Keep the winner internally even when the caller requests no candidates.
    pool_limit = max(1, candidates)
    for trial in range(work_limit + 1):
        if trial == 0:
            rows = initial
        elif engine == "pair_exchange":
            rows = _exchange(case, incumbent or initial, rng)
        else:
            rows = _restart(case, initial, incumbent, rng, trial - 1)
        if rows is None:
            continue
        verdict = verifier.verify(case, rows)
        if not verdict["geometry_legal"]:
            continue
        key = (verdict["enclosing_area_nm2"], tie_break(rows) if tie_break else 0)
        ordered = sorted(rows, key=lambda row: row.id)
        rank = (not verdict["target_met"], *key)
        offer(pool, rank, Candidate(ordered, verdict, trial), pool_limit)
        if best_key is None or key < best_key:
            best_key = key
            incumbent = ordered
    if not pool:
        return SearchResult([], None, "budget_exhausted")
    rank, winner = pool[0]
    return SearchResult(
        winner.rows,
        winner.verification,
        "verified_geometry"
        if winner.verification["target_met"]
        else "budget_exhausted",
        best_trial=winner.attempts,
        best_rank=rank,
        candidates=pool[:candidates],
    )


def _exchange(
    case: Case, base: list[Placement], rng: random.Random
) -> list[Placement] | None:
    """Non-slicing comparison: move two movable blocks into each other's sites."""
    movable = [
        row for row in base if row.id in case.footprints and row.id not in case.fixed
    ]
    if len(movable) < 2:
        return None
    a, b = rng.sample(movable, 2)
    return [row for row in base if row.id not in (a.id, b.id)] + [
        _at(case, a.id, b.x, b.y),
        _at(case, b.id, a.x, a.y),
    ]


def _csv_record(fields: tuple) -> str:
    # The standard CSV dialect quotes both CR and LF inside fields. Change only
    # the record terminator to keep the published LF-delimited witness format.
    stream = StringIO(newline="")
    csv.writer(stream).writerow(fields)
    return stream.getvalue().removesuffix("\r\n") + "\n"


def placement_csv(rows: list[Placement], variants: dict[str, str] | None = None) -> str:
    """Write row variant names verbatim, including a column when any is supplied."""
    named = bool(variants) or any(row.variant for row in rows)
    records = [_csv_record(verifier.CSV_COLUMNS + (("variant",) if named else ()))]
    for row in rows:
        fields = (row.id, row.x, row.y, row.width, row.height)
        if named:
            fields += (variants[row.id] if variants else row.variant,)
        records.append(_csv_record(fields))
    return "".join(records)


def load_nets(path: Path) -> list[list[tuple[str, int, int]]]:
    nets = defaultdict(list)
    with path.open(newline="", encoding="utf-8") as source:
        reader = csv.DictReader(source)
        if reader.fieldnames != ["net", "id", "pin", "x_nm", "y_nm"]:
            raise ValueError("pin CSV requires net,id,pin,x_nm,y_nm")
        for row in reader:
            if None in row or not all(row.values()):
                raise ValueError(
                    f"incomplete or extra pin field on line {reader.line_num}"
                )
            nets[row["net"]].append((row["id"], int(row["x_nm"]), int(row["y_nm"])))
    if not nets:
        raise ValueError("pin CSV contains no terminals")
    return list(nets.values())


def hpwl_nm(
    nets: list[list[tuple[str, int, int]]],
    rows: list[Placement],
    orientations: dict[str, str] | None = None,
) -> int:
    """Sum net bounding half-perimeters at pin offsets from each local lower left."""
    placed = {row.id: row for row in rows}
    transforms = orientations or {}
    total = 0
    for net in nets:
        points = []
        for name, x, y in net:
            row = placed[name]
            orientation = transforms.get(name, "none")
            if orientation in ("mirror_x", "rotate_180"):
                x = row.width - x
            if orientation in ("mirror_y", "rotate_180"):
                y = row.height - y
            points.append((row.x + x, row.y + y))
        xs, ys = zip(*points, strict=True)
        total += max(xs) - min(xs) + max(ys) - min(ys)
    return total


def _candidate(case: Case, entry: tuple) -> dict:
    """One kept placement as a routed verification takes it: the rectangles it
    selected, its explicit coordinates and transformed pins, and the geometry
    verdict alone."""
    _, kept = entry
    assert kept.plan is not None
    return {
        "attempts_to_best": kept.attempts,
        "variants": kept.plan.selection,
        **hierarchy.explicit(kept.plan.case, kept.rows),
        "verification": kept.verification,
        "pins": hierarchy.pin_locations(case, kept.plan, kept.rows),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", type=Path)
    parser.add_argument(
        "--initial", type=Path, help="supplied placement CSV (default: compact column)"
    )
    parser.add_argument("--seed", type=int, default=9278)
    parser.add_argument(
        "--work-limit", type=int, default=64, help="placement attempts after the seed"
    )
    parser.add_argument(
        "--pins", type=Path, help="break area ties by physical pin HPWL"
    )
    parser.add_argument(
        "--engine", choices=("maxrects", "pair_exchange"), default="maxrects"
    )
    parser.add_argument(
        "--csv", type=Path, help="write the best legal placement as witness CSV"
    )
    parser.add_argument(
        "--compose-request",
        type=Path,
        help="write a klt gen-compose request replaying the selected variants",
    )
    parser.add_argument(
        "--candidates",
        type=int,
        default=MAX_CANDIDATES,
        help="distinct legal placements to report for routed verification, at "
        f"most {MAX_CANDIDATES} (default: {MAX_CANDIDATES})",
    )
    args = parser.parse_args()
    try:
        case = verifier.load_case(args.case)
        initial = verifier.load_placement(args.initial) if args.initial else None
        scorer = None
        if args.pins:
            nets = load_nets(args.pins)
            if any(i not in case.footprints for net in nets for i, _, _ in net):
                raise ValueError("pin CSV references an unknown footprint")
            if case.has_variants:
                raise ValueError(
                    "pin CSV offsets describe the declared rectangles, not a variant's"
                )
            scorer = partial(hpwl_nm, nets, orientations=case_orientations(case))
        result = search(
            case,
            initial=initial,
            seed=args.seed,
            work_limit=args.work_limit,
            tie_break=scorer,
            engine=args.engine,
            candidates=args.candidates,
        )
        plan = result.plan
        replay = hierarchy.explicit(plan.case if plan else case, result.rows)
        if args.csv:
            args.csv.write_text(
                placement_csv(result.rows),
                encoding="utf-8",
                newline="",
            )
        if args.compose_request:
            if plan is None:
                raise ValueError("no legal placement to replay")
            request = hierarchy.compose_request(
                case,
                plan,
                replay,
                case_dir=args.case.parent,
                output=args.compose_request.with_suffix(".gds"),
            )
            args.compose_request.write_text(
                json.dumps(request, indent=2) + "\n", encoding="utf-8"
            )
        print(
            json.dumps(
                {
                    "hpwl_nm": scorer(result.rows) if scorer and result.rows else None,
                    "outcome": result.outcome,
                    "proof": result.proof,
                    "verification": result.verification,
                    "seed": args.seed,
                    "work_limit": args.work_limit,
                    "best_trial": result.best_trial,
                    "variants": plan.selection if plan else None,
                    **replay,
                    "pins": (
                        hierarchy.pin_locations(case, plan, result.rows) if plan else []
                    ),
                    "candidate_limit": args.candidates,
                    "candidates": [
                        _candidate(case, entry) for entry in result.candidates
                    ],
                },
                indent=2,
            )
        )
    except (verifier.InputError, OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
