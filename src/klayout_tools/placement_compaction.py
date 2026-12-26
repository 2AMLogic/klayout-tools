"""Integer-DBU constrained placement compaction (issue #11306).

:func:`solve_compaction` proposes smaller placements for a set of child
footprints, from their current origins and a fixed set of explicit
constraints. It solves geometry in memory. The verified composition pass
handles routing, layout writes, DRC and LVS for each candidate.

Inputs follow the ``gen_compose`` convention. A footprint is an oriented
local bbox (``gen_compose._orient_bbox_um``), and an origin is the translation
added to it. The caller maps layout-plan rows and abutments onto
:class:`Alignment`, :class:`Abutment` and the two axis orderings.

Install the ``compaction`` extra for the integer optimizer. Each axis pass
minimizes the distance between the enclosing bbox edges while holding the
perpendicular coordinates fixed. Pins, exact offsets, alignments, obstacles
and mirror centres constrain the same solve. Origins lie on both the DBU and
manufacturing lattices. Abutments use the first grid displacement that
preserves the physical gap on the declared side.

Pairs closer than their floor on one axis must separate in the declared order
on the other. A declared abutment overrides foreign clearance. An explicit
containment preserves the relative origins of an enclosing ring and its
device. Channel demand remains a hard lower bound in either case.

The solver alternates X and Y from both starting axes for at most
``max_passes`` per run and keeps each run's smallest valid improvement.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from ._jsonnum import is_int
from .placement_compaction_constraints import (
    AXES,
    PlacementCandidate,
    Pos,
    build_problem,
)
from .placement_compaction_solver import (
    candidate,
    lattice_conflict,
    run,
    span,
    violation,
)

COMPACTED = "compacted"
NO_CANDIDATE = "no_candidate"

#: ``CompactionResult.reason`` values: every footprint is pinned; the
#: constraints admit no placement from the current origins; or no placement
#: smaller than the baseline.
RIGID = "rigid"
INFEASIBLE = "infeasible"
ALREADY_TIGHT = "already_tight"


@dataclass(frozen=True)
class Abutment:
    """``b`` sits exactly ``gap_um`` past ``a``'s ``edge`` (a layout-plan
    ``abutment[]`` entry); the gap is a lower bound on the database grid.

    The other axis is whatever the remaining constraints give: add an
    :class:`Alignment` to centre the pair, as layout-plan does for an
    abutment with no row.
    """

    a: str
    b: str
    edge: str
    gap_um: float


@dataclass(frozen=True)
class Alignment:
    """The ``members`` share one ``mode`` edge or their centre on ``axis``
    -- the ``align`` of a layout-plan row."""

    members: tuple[str, ...]
    axis: str
    mode: str


@dataclass(frozen=True)
class SymmetryGroup:
    """Footprints mirror-symmetric about one shared ``axis``.

    ``pairs`` are unordered; the member nearer the lower edge of the current
    placement is the lower side. ``centered`` footprints sit on the axis.
    """

    axis: str
    pairs: tuple[dict[str, str], ...] = ()
    centered: tuple[str, ...] = ()


@dataclass(frozen=True)
class Obstacle:
    """A fixed rectangle in the frame that no footprint comes closer to than
    its own clearance or ``clearance_um``, whichever is larger."""

    x0: float
    y0: float
    x1: float
    y1: float
    clearance_um: float = 0.0


@dataclass(frozen=True)
class ChannelFloor:
    """Routing-channel demand: ``a`` and ``b`` keep at least ``width_um`` on
    whichever axis separates them, over and above their clearances."""

    a: str
    b: str
    width_um: float


@dataclass(frozen=True)
class FixedOffset:
    """``b``'s origin stays exactly ``dx_um``/``dy_um`` from ``a``'s."""

    a: str
    b: str
    dx_um: float
    dy_um: float


@dataclass(frozen=True)
class Containment:
    """Keep the enclosed footprint at its baseline offset inside the outer one."""

    outer: str
    inner: str


@dataclass(frozen=True)
class CompactionResult:
    """``status`` is ``compacted`` with at most one candidate per starting
    axis (smallest first, ties broken by width, height then origins), or
    ``no_candidate`` with a ``reason``; ``baseline`` is the placement given."""

    status: str
    reason: str
    detail: str
    baseline: PlacementCandidate
    candidates: tuple[PlacementCandidate, ...]


def solve_compaction(
    footprints: dict[str, Any],
    origins: dict[str, dict[str, float]],
    *,
    dbu_um: float,
    grid_um: float = 0.0,
    clearance_um: dict[str, float] | None = None,
    order_x: Any = None,
    order_y: Any = None,
    abutments: Iterable[Any] = (),
    alignments: Iterable[Any] = (),
    symmetry: Iterable[Any] = (),
    obstacles: Iterable[Any] = (),
    channel_floors: Iterable[Any] = (),
    fixed_offsets: Iterable[Any] = (),
    containments: Iterable[Any] = (),
    pinned: frozenset[str] = frozenset(),
    max_passes: int = 8,
) -> CompactionResult:
    """Return the smallest placements the constraints admit, or why there is
    none smaller than ``origins``.

    ``footprints`` maps each id to its oriented local ``bbox_um`` and
    ``origins`` each id to its current ``{"x", "y"}`` translation, both in
    micrometres. ``clearance_um`` is each footprint's
    ``layout_plan_clearance.group_clearance_um``. ``order_x``/``order_y`` fix
    the one-axis orderings; omitted, each is read off the current placement.
    Constraint entries may be the dataclasses above or equivalent mappings
    (a symmetry ``pairs`` entry is ``{"a": ..., "b": ...}``).

    Raises ``ValueError`` for malformed input. A candidate is returned only
    when it satisfies every constraint and has a strictly smaller area than
    the baseline; otherwise ``status`` is ``no_candidate``.
    """
    if not is_int(max_passes) or max_passes < 1:
        raise ValueError("max_passes must be a positive integer")
    p = build_problem(
        footprints,
        origins,
        {
            "dbu_um": dbu_um,
            "grid_um": grid_um,
            "clearance_um": clearance_um,
            "order_x": order_x,
            "order_y": order_y,
            "abutments": abutments,
            "alignments": alignments,
            "symmetry": symmetry,
            "obstacles": obstacles,
            "channel_floors": channel_floors,
            "fixed_offsets": fixed_offsets,
            "pinned": pinned,
            "containments": containments,
        },
    )
    baseline = candidate(p, p.baseline, {n: dict(origins[n]) for n in p.ids})
    rigid = len(p.pins) == len(p.ids)
    issue = violation(p, p.baseline) if rigid else lattice_conflict(p)
    if issue:
        return CompactionResult(NO_CANDIDATE, INFEASIBLE, issue, baseline, ())
    if rigid:
        return CompactionResult(NO_CANDIDATE, RIGID, "", baseline, ())
    width, height = span(p, p.baseline)
    runs = [run(p, first, max_passes, width * height) for first in AXES]
    found: list[Pos] = []
    ranked = sorted(
        ((r.key, r.pos) for r in runs if r.key is not None and r.pos is not None),
        key=lambda state: state[0],
    )
    for _, pos in ranked:
        if pos is not None and pos not in found:
            found.append(pos)
    if found:
        return CompactionResult(
            COMPACTED, "", "", baseline, tuple(candidate(p, pos) for pos in found)
        )
    if all(r.failure for r in runs):
        detail = "; ".join(
            f"{axis}-first: {r.failure}" for axis, r in zip(AXES, runs, strict=True)
        )
        return CompactionResult(NO_CANDIDATE, INFEASIBLE, detail, baseline, ())
    return CompactionResult(NO_CANDIDATE, ALREADY_TIGHT, "", baseline, ())
