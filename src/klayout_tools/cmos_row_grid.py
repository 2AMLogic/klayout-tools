"""Rules-derived M1/M2 routing grid for one complementary CMOS row.

:func:`build_row_grid` takes what the ``klt.cmos_row.geometry/1`` handoff
supplies -- the cell box, the terminal access boxes and the static conductors
-- together with the row's DBU scale and PDK variant, and returns the legal
M1/M2 nodes, wire edges and via edges a row router may use. It is a library
call: no CLI verb, GDS or DRC run. The handoffs are specified in
docs/design/cmos-row-contract.md; the rules and the pitch they give are
:mod:`klayout_tools.cmos_row_rules`.

Model
-----
* **Tracks.** ``xs`` and ``ys`` are the track coordinates: access-box centres
  first, then a uniform grid centred on the cell box, each at least the
  rule pitch from the next. Both axes share that pitch, so any two adjacent
  tracks clear each other with wires or landing pads.
* **Wire.** A node's footprint is its ``width x width`` square and a wire edge
  is the rectangle between two adjacent nodes. Each must lie inside the bounds
  and clear every blocking obstacle on its own layer.
* **Via.** A via edge joins the M1 and M2 nodes at one crossing when both
  landing pads and the cut are inside the bounds and clear.
* **Obstacles.** A conductor owned by another net, or with ``net: null``,
  blocks on its own layer only (M1, M2 or the cut). An access box is a
  conductor owned by its net, so another net's terminal blocks the same way.
  Same-net geometry never blocks; the grid makes no claim about the merged
  same-net shape beyond the grid shape's own legality.
* **Crossings.** Wires on different metals never connect; the only M1-M2
  links are via edges.
* **Not enforced.** Minimum area over a routed path (cited, for the router),
  same-net merging and via arrays. Access, obstacles and widths on any layer
  other than the two metals and the cut are rejected rather than ignored.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from functools import partial
from typing import TypedDict

from .cmos_row import RowError
from .cmos_row_rules import (
    ROW_RULE_FAMILIES,
    LayerRules,
    ResolvedRules,
    RowRuleFamily,
    RuleRef,
    resolve_row_rules,
)
from .decks import get_layer_names

SCHEMA_VERSION = "klt.cmos_row.grid/1"
_ROLES = ("m1", "m2", "via")
_Box = tuple[int, int, int, int]


class GridNode(TypedDict):
    id: int
    layer: str
    x_dbu: int
    y_dbu: int


class WireEdge(TypedDict):
    """Two wire-legal nodes on one layer at adjacent coordinates on one axis."""

    a: int
    b: int


class ViaEdge(TypedDict):
    """An M1 node and the M2 node at the same point, both pad-legal, cut clear."""

    lower: int
    upper: int


class GridAccess(TypedDict):
    """One access entry and the nodes on its layer whose point lies inside it."""

    net: str
    layer: str
    nodes: list[int]


class RowGrid(TypedDict):
    schema_version: str
    pdk: str
    variant: str
    dbu_um: float
    net: str | None
    layers: dict[str, str]
    bounds_dbu: list[int]
    pitch_dbu: int
    wire_width_dbu: dict[str, int]
    pad_dbu: dict[str, int]
    xs: list[int]
    ys: list[int]
    nodes: list[GridNode]
    wire_edges: list[WireEdge]
    via_edges: list[ViaEdge]
    access: list[GridAccess]
    rules: list[RuleRef]


@dataclass(frozen=True)
class _Access:
    net: str
    role: str
    box: _Box


@dataclass(frozen=True)
class _Obstacle:
    role: str
    box: _Box
    net: str | None


def _box(raw: object, label: str, bounds: _Box | None = None) -> _Box:
    if (
        isinstance(raw, (str, bytes))
        or not isinstance(raw, Sequence)
        or len(raw) != 4
        or not all(type(v) is int for v in raw)
    ):
        raise RowError("invalid_geometry", f"{label} must be four integer DBU")
    box = (raw[0], raw[1], raw[2], raw[3])
    if box[0] >= box[2] or box[1] >= box[3]:
        raise RowError("invalid_geometry", f"{label} must have positive area")
    if bounds is not None and not (
        bounds[0] <= box[0]
        and box[2] <= bounds[2]
        and bounds[1] <= box[1]
        and box[3] <= bounds[3]
    ):
        raise RowError("invalid_geometry", f"{label} lies outside bounds_dbu")
    return box


def _role(
    layer: object, roles: dict[str, str], label: str, allowed: Sequence[str]
) -> str:
    role = roles.get(layer) if isinstance(layer, str) else None
    if role is None or role not in allowed:
        raise RowError(
            "unsupported_layer", f"{label} {layer!r} is not one of {sorted(roles)}"
        )
    return role


def _name(raw: object, label: str) -> str:
    if isinstance(raw, str) and raw:
        return raw
    raise RowError("invalid_net", f"{label} must be a non-empty net name")


def _owner(raw: object, label: str) -> str | None:
    return None if raw is None else _name(raw, label)


def _access(
    entries: Sequence[Mapping], roles: dict[str, str], bounds: _Box
) -> list[_Access]:
    out = []
    for index, entry in enumerate(entries):
        label = f"access[{index}]"
        if not isinstance(entry, Mapping):
            raise RowError("invalid_geometry", f"{label} must be an object")
        out.append(
            _Access(
                net=_name(entry.get("net"), f"{label}.net"),
                role=_role(entry.get("layer"), roles, f"{label}.layer", ("m1", "m2")),
                box=_box(entry.get("box_dbu"), f"{label}.box_dbu", bounds),
            )
        )
    return out


def _obstacles(
    entries: Sequence[Mapping], roles: dict[str, str], bounds: _Box
) -> list[_Obstacle]:
    out = []
    for index, entry in enumerate(entries):
        label = f"obstacles[{index}]"
        if not isinstance(entry, Mapping):
            raise RowError("invalid_geometry", f"{label} must be an object")
        out.append(
            _Obstacle(
                role=_role(entry.get("layer"), roles, f"{label}.layer", _ROLES),
                box=_box(entry.get("box_dbu"), f"{label}.box_dbu", bounds),
                net=_owner(entry.get("net"), f"{label}.net"),
            )
        )
    return out


def _axis(
    low: int, high: int, pitch: int, inset: tuple[int, int], centres: Sequence[int]
) -> list[int]:
    """Track coordinates on one axis, each at least ``pitch`` from the next.

    Access centres go first, nearest-free; a uniform grid centred on the bounds
    fills the gaps, so the result depends only on the set of centres.
    """
    lo, hi = low + inset[0], high - inset[1]
    if lo > hi:
        raise RowError(
            "no_room",
            f"bounds_dbu spans {high - low} DBU on this axis; a wire needs at "
            f"least {inset[0] + inset[1]} DBU of it",
        )
    kept: list[int] = []

    def fits(coordinate: int) -> bool:
        return lo <= coordinate <= hi and all(
            abs(coordinate - k) >= pitch for k in kept
        )

    for centre in sorted(set(centres)):
        if fits(centre):
            kept.append(centre)
    mid = (low + high) // 2
    reach = 0
    while True:
        uniform = (mid,) if reach == 0 else (mid - reach * pitch, mid + reach * pitch)
        for coordinate in uniform:
            if fits(coordinate):
                kept.append(coordinate)
        if mid + reach * pitch > hi and mid - reach * pitch < lo:
            return sorted(kept)
        reach += 1


def _inside(rect: _Box, bounds: _Box) -> bool:
    return (
        bounds[0] <= rect[0]
        and bounds[1] <= rect[1]
        and rect[2] <= bounds[2]
        and rect[3] <= bounds[3]
    )


def _gap(layer: LayerRules | None, extent_dbu: int, side_dbu: int) -> int:
    """Space from a shape of ``extent_dbu`` to an obstacle of ``side_dbu``.

    ``layer`` is None for the cut, which has no wide-metal rule.
    """
    return extent_dbu if layer is None else layer.gap(extent_dbu, side_dbu)


def _clear(rect: _Box, boxes: Sequence[_Box], gap: Callable[[int], int]) -> bool:
    """True when every box keeps ``gap(shorter side)`` from ``rect`` on both axes."""
    x0, y0, x1, y1 = rect
    for ox0, oy0, ox1, oy1 in boxes:
        needed = gap(min(ox1 - ox0, oy1 - oy0))
        dx = max(ox0 - x1, x0 - ox1, 0)
        dy = max(oy0 - y1, y0 - oy1, 0)
        if dx < needed and dy < needed:
            return False
    return True


def _square(x: int, y: int, side: int) -> _Box:
    half = side // 2
    return (x - half, y - half, x - half + side, y - half + side)


def _strip(a: int, b: int, fixed: int, side: int, horizontal: bool) -> _Box:
    """The wire rectangle between coordinates ``a`` and ``b`` at ``fixed``."""
    half = side // 2
    if horizontal:
        return (a - half, fixed - half, b + side - half, fixed + side - half)
    return (fixed - half, a - half, fixed + side - half, b + side - half)


_NodeIndex = dict[tuple[str, int, int], int]
_Blocking = dict[str, list[_Box]]


def _nodes(
    xs: Sequence[int],
    ys: Sequence[int],
    bounds: _Box,
    rules: ResolvedRules,
    blocking: _Blocking,
) -> _NodeIndex:
    """Wire-legal nodes keyed by (role, x, y), M1 before M2, in coordinate order."""
    node_id: _NodeIndex = {}
    for role in ("m1", "m2"):
        layer = rules.layers[role]
        gap = partial(_gap, layer, layer.width)
        for y in ys:
            for x in xs:
                square = _square(x, y, layer.width)
                if _inside(square, bounds) and _clear(square, blocking[role], gap):
                    node_id[(role, x, y)] = len(node_id)
    return node_id


def _wire_edges(
    xs: Sequence[int],
    ys: Sequence[int],
    bounds: _Box,
    rules: ResolvedRules,
    blocking: _Blocking,
    node_id: _NodeIndex,
) -> list[WireEdge]:
    """Edges between adjacent nodes whose wire rectangle is also legal."""
    wires: list[WireEdge] = []
    for role in ("m1", "m2"):
        layer = rules.layers[role]
        gap = partial(_gap, layer, layer.width)
        for horizontal, fixed, moving in ((True, ys, xs), (False, xs, ys)):
            for outer in fixed:
                for a, b in zip(moving, moving[1:], strict=False):
                    if horizontal:
                        ends = ((role, a, outer), (role, b, outer))
                    else:
                        ends = ((role, outer, a), (role, outer, b))
                    if ends[0] not in node_id or ends[1] not in node_id:
                        continue
                    rect = _strip(a, b, outer, layer.width, horizontal)
                    if _inside(rect, bounds) and _clear(rect, blocking[role], gap):
                        wires.append(WireEdge(a=node_id[ends[0]], b=node_id[ends[1]]))
    return sorted(wires, key=lambda edge: (edge["a"], edge["b"]))


def _via_edges(
    xs: Sequence[int],
    ys: Sequence[int],
    bounds: _Box,
    rules: ResolvedRules,
    blocking: _Blocking,
    node_id: _NodeIndex,
) -> list[ViaEdge]:
    """The crossings where both landing pads and the cut are legal."""
    vias: list[ViaEdge] = []
    for y in ys:
        for x in xs:
            if ("m1", x, y) not in node_id or ("m2", x, y) not in node_id:
                continue
            shapes = [
                (_square(x, y, rules.layers[role].pad), role, rules.layers[role].pad)
                for role in ("m1", "m2")
            ]
            shapes.append((_square(x, y, rules.via), "via", rules.via_space))
            if all(
                _inside(rect, bounds)
                and _clear(
                    rect, blocking[role], partial(_gap, rules.layers.get(role), extent)
                )
                for rect, role, extent in shapes
            ):
                vias.append(
                    ViaEdge(lower=node_id[("m1", x, y)], upper=node_id[("m2", x, y)])
                )
    return vias


def _layer_names(
    family: RowRuleFamily, pdk: str
) -> tuple[dict[str, str], dict[str, str]]:
    deck_names = get_layer_names(pdk)
    names = {
        "m1": deck_names[family.metals[0].layer],
        "m2": deck_names[family.metals[1].layer],
        "via": deck_names[family.via_layer],
    }
    return names, {name: role for role, name in names.items()}


def build_row_grid(
    *,
    pdk: str,
    variant: str,
    dbu_um: float,
    bounds_dbu: Sequence[int],
    access: Sequence[Mapping] = (),
    obstacles: Sequence[Mapping] = (),
    net: str | None = None,
    wire_width_dbu: Mapping[str, int] | None = None,
) -> RowGrid:
    """Return the legal M1/M2 nodes, wire edges and via edges for one row.

    ``bounds_dbu`` is the cell box ``[xmin, ymin, xmax, ymax]`` in the row's
    DBU. ``access`` holds the geometry handoff's ``{net, layer, box_dbu}``
    entries on M1 or M2; ``obstacles`` holds its ``{layer, box_dbu, net}``
    conductors on M1, M2 or the cut, with ``net`` null for an unowned
    obstruction. ``net`` names the net being routed: obstacles and access
    boxes it owns do not block. With ``net`` None all of them block, so no
    access entry reaches a node. ``wire_width_dbu`` overrides the wire width
    per PDK layer name (at least the rule minimum). Layers are named as the
    deck names them. Raise :class:`RowError` with a code from the contract's
    error table.
    """
    family = ROW_RULE_FAMILIES.get(pdk)
    if family is None:
        raise RowError("unsupported_pdk", f"No row grid rules for {pdk!r}")
    if variant not in family.variants:
        raise RowError(
            "unsupported_variant",
            f"{pdk} row grid rules cover {', '.join(family.variants)}, not {variant!r}",
        )
    if type(dbu_um) not in (int, float) or not 0 < dbu_um <= sys.float_info.max:
        raise RowError("invalid_dimension", "dbu_um must be positive and finite")
    net = _owner(net, "net")
    dbu = Fraction(str(dbu_um))
    bounds = _box(bounds_dbu, "bounds_dbu")
    names, roles = _layer_names(family, pdk)
    rules = resolve_row_rules(family, pdk, dbu, variant, names, roles, wire_width_dbu)
    entries = _access(access, roles, bounds)
    static = _obstacles(obstacles, roles, bounds)
    # A terminal's access box is metal its net owns: foreign to every other net.
    static += [_Obstacle(role=a.role, box=a.box, net=a.net) for a in entries]
    blocking = {
        role: [
            o.box for o in static if o.role == role and (o.net is None or o.net != net)
        ]
        for role in _ROLES
    }
    widths = [layer.width for layer in rules.layers.values()]
    inset = (max(w // 2 for w in widths), max(w - w // 2 for w in widths))
    xs = _axis(
        bounds[0],
        bounds[2],
        rules.pitch,
        inset,
        [(a.box[0] + a.box[2]) // 2 for a in entries],
    )
    ys = _axis(
        bounds[1],
        bounds[3],
        rules.pitch,
        inset,
        [(a.box[1] + a.box[3]) // 2 for a in entries],
    )
    node_id = _nodes(xs, ys, bounds, rules, blocking)
    wires = _wire_edges(xs, ys, bounds, rules, blocking, node_id)
    vias = _via_edges(xs, ys, bounds, rules, blocking, node_id)
    nodes = [
        GridNode(id=index, layer=rules.layers[key[0]].name, x_dbu=key[1], y_dbu=key[2])
        for index, key in enumerate(sorted(node_id, key=lambda k: node_id[k]))
    ]
    reached = [
        GridAccess(
            net=a.net,
            layer=names[a.role],
            nodes=sorted(
                index
                for (role, x, y), index in node_id.items()
                if role == a.role
                and a.box[0] < x < a.box[2]
                and a.box[1] < y < a.box[3]
            ),
        )
        for a in entries
    ]
    return RowGrid(
        schema_version=SCHEMA_VERSION,
        pdk=pdk,
        variant=variant,
        dbu_um=dbu_um,
        net=net,
        layers=names,
        bounds_dbu=list(bounds),
        pitch_dbu=rules.pitch,
        wire_width_dbu={layer.name: layer.width for layer in rules.layers.values()},
        pad_dbu={layer.name: layer.pad for layer in rules.layers.values()},
        xs=xs,
        ys=ys,
        nodes=nodes,
        wire_edges=wires,
        via_edges=vias,
        access=reached,
        rules=rules.refs,
    )
