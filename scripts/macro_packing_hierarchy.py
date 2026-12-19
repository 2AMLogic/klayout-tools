"""Variant selection over the flat macro-packing search, and its replay (#9395).

A child may declare several realizable rectangles (``Footprint.variants`` in
``macro_packing_variants.py``), each with the layout that realizes it. The
parent search here enumerates one variant per child, runs the Phase 1 flat
search on each assignment under one shared work limit and keeps the best
verified result, so the legality oracle (``verify_macro_packing.py``) stays
the only checker. A footprint without variants is one fixed rectangle in every
assignment, which is what keeps a matched group atomic unless its author
supplies alternatives.

The declared rectangles are the bounded set of alternatives a child offers
its parent. Adjacent groups may trade blocks through them (#9985): an
assignment is searched only when its rectangles together hold every leaf
exactly as often as the default rectangles do, so no block is dropped or
doubled, and a group a fixed partner never releases is never exchanged. A
group declared flexible then reaches the flat search with its leaves, which
is what lets the refinement interlock it with a neighbour.

The selection is replayed on the existing explicit placement path:
:func:`explicit` is the Phase 1 replay object, and :func:`compose_request`
turns it into a ``klt gen-compose`` request with the selected layout per
child. :func:`pin_locations` reports where each of the case's top-level pins
lands, as a claim the written stream is checked against independently.
"""

from __future__ import annotations

import itertools
import math
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, replace
from fractions import Fraction
from pathlib import Path
from typing import Any

from macro_packing_case import Case, Footprint
from macro_packing_variants import DEFAULT_VARIANT, FLIPS_X, FLIPS_Y, Port, Variant
from verify_macro_packing import Placement, union_area

from klayout_tools.gen_compose import GenComposeError, read_cell_bbox_um
from klayout_tools.gen_compose_base import orient_port

NM_PER_UM = 1000
#: Assignments beyond this cost more in seeds and verifications than a search
#: can use; the author should narrow the variants instead.
MAX_ASSIGNMENTS = 256


@dataclass
class SearchResult:
    rows: list[Placement]
    verification: dict | None
    outcome: str
    best_trial: int | None = None
    proof: str | None = None
    plan: VariantPlan | None = None


@dataclass(frozen=True)
class VariantPlan:
    """One variant per child, and the flat case declaring exactly those rectangles."""

    selection: dict[str, str]
    case: Case
    variants: dict[str, Variant]


def _flat_case(case: Case, chosen: dict[str, Variant]) -> Case:
    """``case`` with every footprint reduced to its selected variant's rectangle."""

    def bare(item: tuple[str, Footprint]) -> tuple[str, Footprint]:
        footprint_id, fp = item
        variant = chosen[footprint_id]
        return footprint_id, Footprint(
            footprint_id,
            fp.kind,
            variant.width,
            variant.height,
            variant.orientations,
            leaves=variant.leaves,
            flexible=fp.flexible,
        )

    return Case(
        case_id=case.case_id,
        core=case.core,
        regions=case.regions,
        clearance=case.clearance,
        target=case.target,
        footprints=dict(map(bare, case.footprints.items())),
        fixed=case.fixed,
        aspect=case.aspect,
        inclusive=case.inclusive,
        pins=case.pins,
        pdk=case.pdk,
    )


def leaves(chosen: dict[str, Variant]) -> Counter[str]:
    """How often a selection of rectangles holds each leaf."""
    return Counter(leaf.id for variant in chosen.values() for leaf in variant.leaves)


def plans(case: Case) -> list[VariantPlan]:
    """Every admissible assignment of one declared variant per child, all-default first.

    An assignment is admissible when its rectangles hold every leaf exactly as
    often as the default rectangles do (#9985): adjacent groups may exchange
    blocks through their variants, but none is dropped or doubled. A case
    without leaves admits every assignment.
    """
    ids = sorted(case.footprints)
    shapes = [case.footprints[i].shapes for i in ids]
    if math.prod(map(len, shapes)) > MAX_ASSIGNMENTS:
        raise ValueError(
            f"{case.case_id}: more than {MAX_ASSIGNMENTS} variant assignments"
        )
    reference = leaves({i: s[0] for i, s in zip(ids, shapes, strict=True)})
    out = []
    for picked in itertools.product(*shapes):
        chosen = dict(zip(ids, picked, strict=True))
        if leaves(chosen) != reference:
            continue
        flat = case
        if any(v.name != DEFAULT_VARIANT for v in picked):
            flat = _flat_case(case, chosen)
        out.append(VariantPlan({i: v.name for i, v in chosen.items()}, flat, chosen))
    return out


def slices(work_limit: int, count: int) -> list[int]:
    """Attempts after the seed for each assignment: an even split, remainder first."""
    base, extra = divmod(work_limit, count)
    return [base + (index < extra) for index in range(count)]


def covered_area(fp: Footprint, variant: Variant) -> int:
    """What a footprint covers at a rectangle: itself, or a flexible group's leaves."""
    row = Placement(fp.id, 0, 0, variant.width, variant.height, variant.name)
    return union_area([rect for _, rect in fp.occupied(row)])


def infeasibility_proof(case: Case) -> str | None:
    """Phase 1's area proof, at the smallest declared variant of every footprint.

    A flexible group counts its leaves, not the box around them, so two groups
    whose boxes overrun a core may still interlock inside it.
    """
    if case.core is None:
        return None
    smallest = sum(
        min(covered_area(fp, v) for v in fp.shapes) for fp in case.footprints.values()
    )
    return "footprint area exceeds core area" if smallest > case.core.area else None


def _seed_plan(assignments: list[VariantPlan], initial: list[Placement]) -> int:
    """The assignment a supplied seed carries: by the rectangles it names when
    it names them, since two may share a size, else by its rectangles.

    An illegal seed reaches no assignment; the first takes it, so it is still
    evaluated and rejected at trial zero as on a case without variants.
    """

    def carries(plan: VariantPlan, named: bool) -> bool:
        for footprint_id, fp in plan.case.footprints.items():
            row = rows.get(footprint_id)
            if row is None or row[1:] != (fp.width, fp.height):
                return False
            if named and row[0] != plan.selection[footprint_id]:
                return False
        return True

    rows = {row.id: (row.variant, row.width, row.height) for row in initial}
    for named in (True, False):
        found = next(
            (n for n, plan in enumerate(assignments) if carries(plan, named)), None
        )
        if found is not None:
            return found
    return 0


def _unnamed(rows: list[Placement]) -> list[Placement]:
    """A seed for one assignment's flat case, whose rectangle is decided anyway."""
    return [replace(row, variant="") for row in rows]


def _rank(result: SearchResult) -> tuple[bool, int]:
    # Different variants occupy different areas, so a smaller box is not
    # always the one that meets the target: a hit outranks a denser miss.
    verdict = result.verification
    assert verdict is not None
    return (not verdict["target_met"], verdict["enclosing_area_nm2"])


def search(
    case: Case,
    *,
    seed: int,
    work_limit: int,
    initial: list[Placement] | None,
    tie_break: Callable[[list[Placement]], int] | None,
    engine: str,
    flat: Callable[..., SearchResult],
) -> SearchResult:
    """Search every variant assignment under one work limit; keep the best result.

    Each assignment gets an equal share of ``work_limit`` and its own seed
    derived from ``seed``. A supplied ``initial`` seeds the assignment whose
    rectangles it carries. The smallest variant of every footprint exceeding
    the core area together is the Phase 1 proof, reported as
    ``proven_infeasible``; otherwise the outcome is the best result's own.
    """
    proof = infeasibility_proof(case)
    if proof is not None:
        return SearchResult([], None, "proven_infeasible", proof=proof)
    assignments = plans(case)
    budget = slices(work_limit, len(assignments))
    seeded = _seed_plan(assignments, initial) if initial is not None else None
    best: tuple[SearchResult, VariantPlan] | None = None
    for index, plan in enumerate(assignments):
        result = flat(
            plan.case,
            seed=seed + index,
            work_limit=budget[index],
            initial=_unnamed(initial) if index == seeded else None,
            tie_break=tie_break,
            engine=engine,
        )
        if result.rows and (best is None or _rank(result) < _rank(best[0])):
            best = (result, plan)
    if best is None:
        return SearchResult([], None, "budget_exhausted")
    best[0].plan = best[1]
    return best[0]


# --- replay --------------------------------------------------------------------


def _coordinate_um(nm: int) -> float:
    um = nm / NM_PER_UM
    if Fraction(str(um)) * NM_PER_UM != nm:
        raise ValueError(f"{nm} nm cannot be replayed exactly as a compose coordinate")
    return um


def case_orientations(case: Case) -> dict[str, str]:
    """The orientation each footprint is placed at: its first declared choice."""
    return {i: fp.orientations[0] for i, fp in case.footprints.items()}


def explicit(case: Case, rows: list[Placement]) -> dict:
    """The compose placement that replays ``rows``: explicit bbox targets.

    Compose applies the orientation before aligning the actual local bbox.
    Its four legal transforms all preserve an axis-aligned rectangle's spans.
    """
    chosen = case_orientations(case)
    return {
        "orientations": {p.id: chosen[p.id] for p in rows},
        "placement": {
            "strategy": "explicit",
            "order": [p.id for p in rows],
            "target_bbox_um": {
                p.id: {"x": _coordinate_um(p.x), "y": _coordinate_um(p.y)} for p in rows
            },
        }
        if rows
        else None,
    }


def oriented_offset(port: Port, variant: Variant, orientation: str) -> tuple[int, int]:
    """A pin's nm offset from its rectangle's lower left after ``orientation``.

    The compose orientations only flip signs, so this holds whatever the
    layout cell's own origin is.
    """
    x = variant.width - port.x if orientation in FLIPS_X else port.x
    y = variant.height - port.y if orientation in FLIPS_Y else port.y
    return x, y


def pin_locations(
    case: Case, plan: VariantPlan, rows: list[Placement]
) -> list[dict[str, Any]]:
    """Where each of the case's top-level pins lands, in the composed frame."""
    placed = {row.id: row for row in rows}
    out = []
    for net, block_id, port_name in case.pins:
        variant = plan.variants[block_id]
        port = next(p for p in variant.ports if p.name == port_name)
        orientation = variant.orientations[0]
        x, y = oriented_offset(port, variant, orientation)
        facing = orient_port({"direction_deg": port.direction_deg}, orientation)
        out.append(
            {
                "net": net,
                "block": block_id,
                "port": port_name,
                "layer": {"layer": port.layer[0], "datatype": port.layer[1]},
                "x_um": (placed[block_id].x + x) / NM_PER_UM,
                "y_um": (placed[block_id].y + y) / NM_PER_UM,
                "direction_deg": facing["direction_deg"],
            }
        )
    return out


def _cell_ports(
    block_id: str, variant: Variant, gds_path: Path
) -> list[dict[str, Any]]:
    """The variant's declared pins in its cell's local frame, for ``cell.ports``."""
    layout = variant.layout
    assert layout is not None
    where = f"'{block_id}' variant '{variant.name}'"
    try:
        bbox = layout.get("bbox_um") or read_cell_bbox_um(
            str(gds_path), layout["cell_name"], where
        )
    except GenComposeError as exc:
        raise ValueError(str(exc)) from exc
    measured = (bbox["x1"] - bbox["x0"], bbox["y1"] - bbox["y0"])
    if any(
        abs(edge * NM_PER_UM - size) > 1e-6
        for edge, size in zip(measured, (variant.width, variant.height), strict=True)
    ):
        raise ValueError(
            f"{where}: cell '{layout['cell_name']}' measures "
            f"{measured[0] * NM_PER_UM:g} x {measured[1] * NM_PER_UM:g} nm, not "
            f"the declared {variant.width} x {variant.height} nm"
        )
    return [
        {
            "name": port.name,
            "x_um": bbox["x0"] + port.x / NM_PER_UM,
            "y_um": bbox["y0"] + port.y / NM_PER_UM,
            "layer": {"layer": port.layer[0], "datatype": port.layer[1]},
            **({"width_um": port.width_um} if port.width_um is not None else {}),
            **(
                {"direction_deg": port.direction_deg}
                if port.direction_deg is not None
                else {}
            ),
        }
        for port in variant.ports
    ]


def compose_request(
    case: Case,
    plan: VariantPlan,
    replay: dict,
    *,
    case_dir: Path,
    output: Path,
    cell_name: str | None = None,
) -> dict[str, Any]:
    """A ``klt gen-compose`` request replaying ``plan`` at ``replay``'s targets.

    Every selected variant must declare a layout. A relative ``gds_path``
    resolves against ``case_dir``, the manifest's directory, so the saved
    request runs from anywhere.
    """
    order = replay["placement"]["order"]
    for block_id in order:
        if plan.variants[block_id].layout is None:
            raise ValueError(
                f"'{block_id}' at variant '{plan.selection[block_id]}' has no layout"
            )
    blocks = []
    for block_id in order:
        variant = plan.variants[block_id]
        assert variant.layout is not None
        gds_path = case_dir / variant.layout["gds_path"]
        blocks.append(
            {
                "id": block_id,
                "cell": {
                    **variant.layout,
                    "gds_path": str(gds_path),
                    "ports": _cell_ports(block_id, variant, gds_path),
                },
                "orientation": replay["orientations"][block_id],
            }
        )
    request: dict[str, Any] = {"blocks": blocks, "placement": replay["placement"]}
    if case.pins:
        request["pins"] = [
            dict(zip(("net", "block", "port"), pin, strict=True)) for pin in case.pins
        ]
    if case.pdk is not None:
        request["pdk"] = dict(case.pdk)
    request["options"] = {"cell_name": cell_name or case.case_id, "output": str(output)}
    return request
