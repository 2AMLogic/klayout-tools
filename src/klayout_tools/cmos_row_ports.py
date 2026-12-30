"""Place the declared CMOS row ports on the boundary of the completed geometry.

A new port is a minimum-area strip of metal ending flush with the cell.
Its box serves as an ordinary terminal for its net and a fixed obstacle for
the others. Where the geometry already supplies boundary access (typically a
rail), the existing conductor needs only a label.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .cmos_row import PortConstraint, RowError, normalize_port_constraints
from .cmos_row_clearance import Box, inside_box, square_box
from .cmos_row_grid import Access, RowGridModel, row_grid_model
from .cmos_row_route_graph import apart
from .cmos_row_routing import Port, Wire, wire_box


@dataclass(frozen=True)
class Slot:
    port: Port
    pad: Access
    wire: Wire | None
    cost: int
    space: int

    def conflicts(self, other: Slot) -> bool:
        # Slots on one edge reserve spacing across both routing layers.
        same_edge = self.port["edge"] == other.port["edge"]
        return (same_edge or self.pad.role == other.pad.role) and not apart(
            self.pad.box, other.pad.box, max(self.space, other.space)
        )


def _locations(
    model: RowGridModel, request: PortConstraint
) -> Iterator[tuple[str, int, int]]:
    """Track-aligned slots along each edge, overridden by an exact X."""
    left, bottom, right, top = model.bounds
    want = request.get("x_dbu")
    if want is not None and not left <= want <= right:
        raise RowError(
            "infeasible_port",
            f"Port {model.net!r}: X {want} is outside [{left}, {right}]",
        )
    side_x = {"left": left, "right": right}.get(request.get("edge", ""))
    if side_x is not None and want not in (None, side_x):
        raise RowError(
            "infeasible_port",
            f"Port {model.net!r}: {request['edge']} requires X {side_x}, got {want}",
        )
    for edge in ("left", "right", "top", "bottom"):
        if "edge" in request and edge != request["edge"]:
            continue
        if edge in ("left", "right"):
            x = left if edge == "left" else right
            if want is None or want == x:
                yield from ((edge, x, y) for y in model.ys)
        else:
            y = bottom if edge == "bottom" else top
            yield from ((edge, x, y) for x in (model.xs if want is None else [want]))


_INWARD = {"left": (1, 0), "right": (-1, 0), "bottom": (0, 1), "top": (0, -1)}


def _existing_box(
    own: Sequence[Access], role: str, port: Port, cap: Box, step: int
) -> Box | None:
    """Reserve the part of the endcap already covered by same-net access."""
    x, y = port["x_dbu"], port["y_dbu"]
    if x % step or y % step:
        return None
    for access in own:
        if access.role == role and inside_box((x, y, x, y), access.box):
            x0, y0, x1, y1 = access.box
            return max(x0, cap[0]), max(y0, cap[1]), min(x1, cap[2]), min(y1, cap[3])
    return None


def _slot(
    model: RowGridModel, own: Sequence[Access], port: Port, role: str
) -> Slot | None:
    layer = model.rules.layers[role]
    width, step = layer.width, model.rules.grid_step
    dx, dy = _INWARD[port["edge"]]
    # Wires have square endcaps. Inset the centre so the *edge* of
    # the metal and its label land exactly on the requested boundary.
    inset = width // 2 if dx + dy > 0 else width - width // 2
    x = port["x_dbu"] + dx * inset
    y = port["y_dbu"] + dy * inset
    cap = square_box(x, y, width)
    name = port["name"]
    clearance = model.blocking.metals[role]
    existing = _existing_box(own, role, port, cap, step)
    if existing is not None and clearance.clears(existing, width):
        return Slot(port, Access(name, role, existing), None, 0, layer.space)
    if any(v % step for v in cap) or not inside_box(cap, model.bounds):
        return None

    # Extend by a multiple of two steps to keep the pad centre (the
    # router's off-track stub endpoint) on the same lattice as its cap.
    unit = 2 * step
    extra_area = max(0, layer.area - width * width)
    length = (extra_area + width * unit - 1) // (width * unit) * unit
    wire = Wire(
        net=name,
        layer=layer.name,
        start_dbu=[x, y],
        end_dbu=[x + dx * length, y + dy * length],
        width_dbu=width,
    )
    x0, y0, x1, y1 = wire_box(wire)
    box = x0, y0, x1, y1
    if not inside_box(box, model.bounds) or not clearance.clears(box, width):
        return None
    # Distance from the inner tip to the nearest same-net access. Allow
    # one pitch for a change of metal, as in the grid's via cost.
    tx, ty = wire["end_dbu"]
    cost = length + min(
        max(a.box[0] - tx, 0, tx - a.box[2])
        + max(a.box[1] - ty, 0, ty - a.box[3])
        + (model.rules.pitch if a.role != role else 0)
        for a in own
    )
    return Slot(port, Access(name, role, box), wire, cost, layer.space)


def _candidates(model: RowGridModel, name: str, request: PortConstraint) -> list[Slot]:
    own = [a for a in model.entries if a.net == name]
    if not own:
        raise RowError("infeasible_port", f"Port {name!r} has no net access in the row")
    slots = []
    for edge, x, y in _locations(model, request):
        for role in ("m1", "m2"):
            port = Port(name=name, layer=model.names[role], edge=edge, x_dbu=x, y_dbu=y)
            slot = _slot(model, own, port, role)
            if slot is not None:
                slots.append(slot)
    if not slots:
        raise RowError(
            "infeasible_port",
            f"Port {name!r} has no in-bounds, grid-aligned metal access clear of "
            f"obstacles for {request}",
        )
    return sorted(slots, key=lambda slot: slot.cost)


def port_candidates(
    base: Mapping[str, Any],
    obstacles: Sequence[Mapping],
    ports: Sequence[str],
    constraints: Mapping[str, PortConstraint] | None,
) -> dict[str, list[Slot]]:
    """Legal pads per port, ordered by placement priority and then by cost."""
    requests = normalize_port_constraints(constraints, ports)
    choices = {}
    for name in ports:
        model = row_grid_model(**base, obstacles=obstacles, net=name)
        choices[name] = _candidates(model, name, requests.get(name, {}))
    order = sorted(ports, key=lambda n: (n not in requests, len(choices[n])))
    return {name: choices[name] for name in order}


def reserve_slots(choices: Mapping[str, list[Slot]]) -> dict[str, Slot]:
    """Give the more constrained ports first choice of clear boundary metal."""
    selected: dict[str, Slot] = {}
    for name, slots in choices.items():
        blocked = set()
        for slot in slots:
            conflicts = [n for n, other in selected.items() if slot.conflicts(other)]
            if not conflicts:
                selected[name] = slot
                break
            blocked.update(conflicts)
        else:
            raise RowError(
                "infeasible_port",
                f"Port {name!r} conflicts with boundary access for {sorted(blocked)}",
            )
    return selected
