"""The placement solver's inputs for verified compaction, read from a
composition request and its baseline report (issue #11307).

The baseline report already carries every block's oriented footprint (its
placed bbox minus its offset) and origin. :class:`SolverInputs` adds what the
request declares beside them -- each generator's clearance hint, a layout
plan's rows, abutments and enclosures, a direct gen-compose ``abuts`` pair
held at its baseline offset -- and the routing channels between neighbours:

* A pair nested in the baseline (a ring around a device) is held at its
  baseline offset, as a declared enclosure is.
* A pair separated on exactly one axis shares a **channel**. Its floor is the
  larger clearance of the two, or :func:`channel_demand` when the nets joining
  the pair need more room; the baseline gap is the most a back-off may ask.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from itertools import combinations
from typing import Any

from ._jsonnum import is_finite_number
from .gen_compose_routing import _CHANNEL_TRACK_PITCH_WIDTHS
from .placement_compaction import (
    Abutment,
    Alignment,
    ChannelFloor,
    CompactionResult,
    Containment,
    FixedOffset,
    solve_compaction,
)
from .placement_compaction_constraints import key

#: Below this gap (um) two footprints touch or overlap on an axis.
_TOUCH_UM = 1e-9

#: A footprint nested with at least this margin (um) on every edge is held at
#: its baseline offset inside the other; closer than that, the pair keeps the
#: solver's own pair floor.
_NEST_MARGIN_UM = 1e-6


@dataclass(frozen=True)
class CompactionInputs:
    """What a request declares beyond the baseline placement itself.

    ``clearance_um`` is each block's generator-declared keep-out
    (``drc_hints.foreign_clearance_um``, else ``drc_hints.min_spacing_um``).
    ``rigid_pairs`` are pairs to hold at their baseline offset (a direct
    gen-compose ``blocks[].abuts`` declaration). A declared containment is
    validated against the baseline nesting by the solver.
    """

    clearance_um: dict[str, float]
    alignments: tuple[Alignment, ...] = ()
    abutments: tuple[Abutment, ...] = ()
    containments: tuple[Containment, ...] = ()
    rigid_pairs: tuple[tuple[str, str], ...] = ()


def channel_demand(request: dict[str, Any]) -> dict[tuple[str, str], float]:
    """Per pair of blocks, the channel width the nets joining them directly
    need: one route width to jog through, then one channel-track pitch
    (:data:`klayout_tools.gen_compose_routing._CHANNEL_TRACK_PITCH_WIDTHS`
    route widths) per further net. Empty without a route width."""
    width = (request.get("routing") or {}).get("width_um")
    if not is_finite_number(width) or width <= 0:
        return {}
    joining: dict[tuple[str, str], int] = {}
    for net in request.get("connectivity") or []:
        blocks = sorted({pin["block"] for pin in net.get("pins") or []})
        for a, b in combinations(blocks, 2):
            joining[key(a, b)] = joining.get(key(a, b), 0) + 1
    pitch = _CHANNEL_TRACK_PITCH_WIDTHS * float(width)
    return {pair: float(width) + (count - 1) * pitch for pair, count in joining.items()}


def gap(a: dict[str, float], b: dict[str, float], axis: str) -> float:
    """Signed gap between two placed bboxes along ``axis``; negative overlaps."""
    lo, hi = sorted((a, b), key=lambda box: box[axis + "0"])
    return hi[axis + "0"] - lo[axis + "1"]


def snap_up(value: float, grid_um: float) -> float:
    """``value`` rounded up onto the ``grid_um`` lattice (``value`` itself when
    the family declares no grid)."""
    if grid_um <= 0.0:
        return value
    return round(math.ceil(value / grid_um - 1e-6) * grid_um, 6)


def nested(outer: dict[str, float], inner: dict[str, float]) -> bool:
    """``inner`` lies inside ``outer`` on every edge by more than the margin."""
    return all(
        inner[lo] >= outer[lo] + _NEST_MARGIN_UM
        and inner[hi] <= outer[hi] - _NEST_MARGIN_UM
        for lo, hi in (("x0", "x1"), ("y0", "y1"))
    )


class SolverInputs:
    """The solver's inputs built once from the baseline report; :meth:`solve`
    adds the channel back-off of one search step."""

    def __init__(
        self,
        request: dict[str, Any],
        baseline: dict[str, Any],
        inputs: CompactionInputs,
    ) -> None:
        self.footprints: dict[str, dict[str, float]] = {}
        self.origins: dict[str, dict[str, float]] = {}
        placed: dict[str, dict[str, float]] = {}
        for block in baseline["blocks"]:
            offset, bbox, name = block["offset_um"], block["bbox_um"], block["id"]
            self.origins[name] = dict(offset)
            placed[name] = dict(bbox)
            self.footprints[name] = {
                edge: bbox[edge] - offset[edge[0]] for edge in ("x0", "y0", "x1", "y1")
            }
        self.dbu_um = baseline["dbu_um"]
        self.clearance_um = {
            name: inputs.clearance_um.get(name, 0.0) for name in self.footprints
        }
        self.alignments = inputs.alignments
        self.abutments = inputs.abutments
        fixed: dict[tuple[str, str], FixedOffset] = {}
        for a, b in inputs.rigid_pairs:
            if a in self.origins and b in self.origins:
                fixed.setdefault(
                    key(a, b),
                    FixedOffset(
                        a,
                        b,
                        self.origins[b]["x"] - self.origins[a]["x"],
                        self.origins[b]["y"] - self.origins[a]["y"],
                    ),
                )
        self.fixed_offsets = tuple(fixed.values())
        declared = {(c.outer, c.inner) for c in inputs.containments}
        containments = [
            Containment(outer, inner)
            for a, b in combinations(sorted(self.footprints), 2)
            for outer, inner in ((a, b), (b, a))
            if (outer, inner) not in declared and nested(placed[outer], placed[inner])
        ]
        self.containments = (*inputs.containments, *containments)
        held = (
            set(fixed)
            | {key(c.outer, c.inner) for c in self.containments}
            | {key(a.a, a.b) for a in inputs.abutments}
        )
        floors = channel_demand(request)
        #: channel pair -> (minimum floor, baseline gap) a back-off interpolates.
        self.ranges: dict[tuple[str, str], tuple[float, float]] = {}
        for a, b in combinations(sorted(self.footprints), 2):
            pair = key(a, b)
            if pair in held:
                floors.pop(pair, None)
                continue
            gaps = [gap(placed[a], placed[b], axis) for axis in ("x", "y")]
            open_axes = [i for i, width in enumerate(gaps) if width > _TOUCH_UM]
            if len(open_axes) != 1:
                continue
            floor = max(
                self.clearance_um[a], self.clearance_um[b], floors.get(pair, 0.0)
            )
            floors[pair] = floor
            if gaps[open_axes[0]] > floor + _TOUCH_UM:
                self.ranges[pair] = (floor, gaps[open_axes[0]])
        self.channel_floors = tuple(
            ChannelFloor(a, b, width) for (a, b), width in sorted(floors.items())
        )

    def solve(self, fraction: float, grid_um: float = 0.0) -> CompactionResult:
        """Propose placements under the channel floors backed off by
        ``fraction`` (0: the minimum floors, 1: the baseline gaps)."""
        floors = list(self.channel_floors)
        if fraction > 0.0:
            floors.extend(
                ChannelFloor(a, b, snap_up(low + fraction * (high - low), grid_um))
                for (a, b), (low, high) in sorted(self.ranges.items())
            )
        return solve_compaction(
            self.footprints,
            self.origins,
            dbu_um=self.dbu_um,
            grid_um=grid_um,
            clearance_um=self.clearance_um,
            abutments=self.abutments,
            alignments=self.alignments,
            channel_floors=floors,
            fixed_offsets=self.fixed_offsets,
            containments=self.containments,
        )
