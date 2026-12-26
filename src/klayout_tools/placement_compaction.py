"""Integer-DBU constrained placement compaction (issue #11306).

:func:`solve_compaction` proposes smaller placements for a set of child
footprints, from their current origins and a fixed set of explicit
constraints. It is the geometry half of opt-in subcell compaction: it never
routes, never writes a layout file, and never decides whether a candidate is
legal -- the verified composition pass evaluates what it returns.

Inputs follow the ``gen_compose`` convention: a footprint is an
already-oriented local bbox (``gen_compose._orient_bbox_um``) and an origin
is the translation added to it, never a lower-left corner. The layout-plan
``rows[]`` contract is not re-parsed here; the caller maps it onto
:data:`Alignment`, :data:`Abutment` and the two axis orderings.

**How it solves.** For one axis, every constraint is a difference
constraint ``pos[v] - pos[u] >= w`` over integer database units:

* the fixed one-axis ordering: ``u`` before ``v``, with the two closer on the
  perpendicular axis than their clearance floor, means ``v`` starts at least
  the floor past ``u``;
* that floor is the larger of the two footprints' declared clearances and at
  least any :data:`ChannelFloor` for the pair;
* an :data:`Abutment`, :data:`FixedOffset`, :data:`Alignment` or symmetry
  pair is an equality (both directions);
* a pinned footprint or an :data:`Obstacle` bounds a position from the frame.

The longest path from the layout's lower-left anchor is the pointwise
smallest feasible placement, hence the smallest span, for that constraint
set. Which pairs interact depends on the perpendicular axis, so the solver
alternates X and Y until a full round changes nothing, once from each
starting axis, and keeps the best valid state of each run. Every pass is
bounded, so the solver always terminates.

Two footprints closer than their floor on one axis are separated on the other
in the declared order; a pair separated on either axis is otherwise free to
reorder. The anchor is the baseline's lower-left corner, so a candidate never
extends beyond it. Origins land on ``grid_um`` (the deck's manufacturing
grid): weights round away from the gap, so floors stay lower bounds and an
exact abutment gap rounds up as ``layout_plan_execute`` does.

**Symmetry.** A :data:`SymmetryGroup` shares one axis. Parallel to it the
group is one rigid node whose pair separations shrink to the smallest value
the ordering allows; perpendicular to it each pair is centre-aligned.

A symmetry, abutted, fixed-offset or nested pair (one footprint entirely
inside another, such as a ring around a device) keeps its exact relation and
takes no floor between its two members.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from .placement_compaction_constraints import AXES, PlacementCandidate, build_problem
from .placement_compaction_solver import candidate, run, span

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
    if (
        isinstance(max_passes, bool)
        or not isinstance(max_passes, int)
        or max_passes < 1
    ):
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
        },
    )
    baseline = candidate(p, p.baseline, {n: dict(origins[n]) for n in p.ids})
    if len(p.pins) == len(p.ids):
        return CompactionResult(NO_CANDIDATE, RIGID, "", baseline, ())
    width, height = span(p, p.baseline)
    runs = [run(p, first, max_passes, width * height) for first in AXES]
    found: list[dict[str, tuple[int, int]]] = []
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
