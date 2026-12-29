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
* **Tracks.** ``xs`` and ``ys`` put wire, pad and cut vertices on the
  manufacturing grid. Tracks nearest access-box centres take priority. A
  uniform grid centred on the cell fills the gaps, with at least one rule
  pitch between tracks on either axis.
* **Wire.** A node's footprint is its ``width x width`` square and a wire edge
  is the rectangle between two adjacent nodes. Each must lie inside the bounds
  and clear every blocking obstacle on its own layer.
* **Via.** A via edge joins the M1 and M2 nodes at one crossing when both
  landing pads and the cut are inside the bounds and clear.
* **Obstacles.** A conductor owned by another net, or with ``net: null``,
  blocks on its own layer only (M1, M2 or the cut). An access box is a
  conductor owned by its net, so another net's terminal blocks the same way.
  Metal clearance follows the union of the blocking boxes. Same-net metal
  passes. Every distinct cut must clear the candidate cut, even on the same
  net. An exactly coincident cut may be reused by its owner.
* **Crossings.** Wires on different metals never connect; the only M1-M2
  links are via edges.
* **Not enforced.** Minimum area over a merged shape (resolved per metal
  for :mod:`klayout_tools.cmos_row_router`), same-net merging and via
  arrays. Access, obstacles and widths on any layer other than the two
  metals and the cut are rejected rather than ignored.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import TypedDict

from .cmos_row import RowError
from .cmos_row_clearance import Box as _Box
from .cmos_row_clearance import Obstacle, RowClearance
from .cmos_row_rules import (
    ROW_RULE_FAMILIES,
    ResolvedRules,
    RowRuleFamily,
    RuleRef,
    resolve_row_rules,
)
from .decks import get_layer_names

SCHEMA_VERSION = "klt.cmos_row.grid/1"
_ROLES = ("m1", "m2", "via")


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
class RowGridModel:
    """One net's resolved rules, blocking conductors and track coordinates.

    What :func:`build_row_grid` and the router's pad-to-track stubs share:
    the validated handoff, the rules in the row's DBU, the clearance test
    against every conductor that blocks ``net`` on each layer, and the
    tracks. ``entries`` repeats ``access`` with each layer's role.
    """

    pdk: str
    net: str | None
    rules: ResolvedRules
    names: dict[str, str]
    bounds: _Box
    blocking: RowClearance
    entries: list[_Access]
    xs: list[int]
    ys: list[int]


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
) -> list[Obstacle]:
    out = []
    for index, entry in enumerate(entries):
        label = f"obstacles[{index}]"
        if not isinstance(entry, Mapping):
            raise RowError("invalid_geometry", f"{label} must be an object")
        out.append(
            Obstacle(
                role=_role(entry.get("layer"), roles, f"{label}.layer", _ROLES),
                box=_box(entry.get("box_dbu"), f"{label}.box_dbu", bounds),
                net=_owner(entry.get("net"), f"{label}.net"),
            )
        )
    return out


def _axis(
    low: int,
    high: int,
    rules: ResolvedRules,
    inset: tuple[int, int],
    access_spans: Sequence[tuple[int, int]],
) -> list[int]:
    """Give terminals first choice of aligned tracks, then fill at the rule pitch."""
    step, pitch = rules.grid_step, rules.pitch
    phase = (rules.via // 2) % step  # centre - cut // 2 is an on-grid vertex
    lo, hi = low + inset[0], high - inset[1]
    lo += (phase - lo) % step
    hi -= (hi - phase) % step
    if lo > hi:
        raise RowError("no_room", f"No aligned wire fits between {low} and {high} DBU")

    def nearest(left: int, right: int) -> int:
        midpoint = (left + right) // 2
        below = midpoint - (midpoint - phase) % step
        # Compare to the exact (possibly half-DBU) midpoint; ties go lower.
        coordinate = below if left + right - 2 * below <= step else below + step
        return min(max(coordinate, lo), hi)

    centres = set()
    for left, right in access_spans:
        centre = nearest(left, right)
        if left < centre < right:
            centres.add(centre)
    kept: list[int] = []
    for centre in sorted(centres):
        if not kept or centre - kept[-1] >= pitch:
            kept.append(centre)
    mid = nearest(low, high)
    uniform = range(lo + (mid - lo) % pitch, hi + 1, pitch)
    return sorted(kept + [c for c in uniform if all(abs(c - k) >= pitch for k in kept)])


def _inside(rect: _Box, bounds: _Box) -> bool:
    return (
        bounds[0] <= rect[0]
        and bounds[1] <= rect[1]
        and rect[2] <= bounds[2]
        and rect[3] <= bounds[3]
    )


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


def _nodes(
    xs: Sequence[int],
    ys: Sequence[int],
    rules: ResolvedRules,
    blocking: RowClearance,
) -> _NodeIndex:
    """Wire-legal nodes keyed by (role, x, y), M1 before M2, in coordinate order."""
    node_id: _NodeIndex = {}
    for role in ("m1", "m2"):
        layer = rules.layers[role]
        for y in ys:
            for x in xs:
                square = _square(x, y, layer.width)
                if blocking.metals[role].clears(square, layer.width):
                    node_id[(role, x, y)] = len(node_id)
    return node_id


def _wire_edges(
    xs: Sequence[int],
    ys: Sequence[int],
    rules: ResolvedRules,
    blocking: RowClearance,
    node_id: _NodeIndex,
) -> list[WireEdge]:
    """Edges between adjacent nodes whose wire rectangle is also legal."""
    wires: list[WireEdge] = []
    for role in ("m1", "m2"):
        layer = rules.layers[role]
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
                    if blocking.metals[role].clears(rect, layer.width):
                        wires.append(WireEdge(a=node_id[ends[0]], b=node_id[ends[1]]))
    return sorted(wires, key=lambda edge: (edge["a"], edge["b"]))


def _via_edges(
    xs: Sequence[int],
    ys: Sequence[int],
    bounds: _Box,
    rules: ResolvedRules,
    blocking: RowClearance,
    node_id: _NodeIndex,
) -> list[ViaEdge]:
    """The crossings where both landing pads and the cut are legal."""
    vias: list[ViaEdge] = []
    for y in ys:
        for x in xs:
            if ("m1", x, y) not in node_id or ("m2", x, y) not in node_id:
                continue
            if not blocking.cut_clear(_square(x, y, rules.via)):
                continue
            pads = [
                (role, _square(x, y, layer.pad)) for role, layer in rules.layers.items()
            ]
            if all(
                _inside(pad, bounds)
                and blocking.metals[role].clears(pad, rules.layers[role].pad)
                for role, pad in pads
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


def row_grid_model(
    *,
    pdk: str,
    variant: str,
    dbu_um: float,
    bounds_dbu: Sequence[int],
    access: Sequence[Mapping] = (),
    obstacles: Sequence[Mapping] = (),
    net: str | None = None,
    wire_width_dbu: Mapping[str, int] | None = None,
) -> RowGridModel:
    """Resolve and validate what :func:`build_row_grid` builds on.

    The arguments are ``build_row_grid``'s. Raise :class:`RowError` with
    ``unsupported_pdk``, ``unsupported_variant``, ``invalid_dimension``,
    ``invalid_net``, ``invalid_geometry``, ``unsupported_layer``,
    ``deck_rule_mismatch``, ``invalid_width``, ``unsupported_scale`` or
    ``no_room``.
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
    static += [Obstacle(role=a.role, box=a.box, net=a.net) for a in entries]
    blocking = RowClearance(rules, static, net)
    # Inset the tracks by the widest wire. Every node square and the strip
    # spanning two adjacent squares then fit inside the cell.
    widths = [layer.width for layer in rules.layers.values()]
    inset = (max(w // 2 for w in widths), max(w - w // 2 for w in widths))
    return RowGridModel(
        pdk=pdk,
        net=net,
        rules=rules,
        names=names,
        bounds=bounds,
        blocking=blocking,
        entries=entries,
        xs=_axis(
            bounds[0],
            bounds[2],
            rules,
            inset,
            [(a.box[0], a.box[2]) for a in entries],
        ),
        ys=_axis(
            bounds[1],
            bounds[3],
            rules,
            inset,
            [(a.box[1], a.box[3]) for a in entries],
        ),
    )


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
    obstruction. Metal owned by the routed ``net`` can be joined and an
    exactly coincident cut reused. Every distinct cut must keep its spacing.
    With ``net`` None all boxes block, so no access entry reaches a node.
    ``wire_width_dbu`` sets an exact width per PDK layer name. It must meet
    the rule minimum and align its vertices with the fixed cut's lattice.
    Raise :class:`RowError` with a code from the contract's error table.
    """
    model = row_grid_model(
        pdk=pdk,
        variant=variant,
        dbu_um=dbu_um,
        bounds_dbu=bounds_dbu,
        access=access,
        obstacles=obstacles,
        net=net,
        wire_width_dbu=wire_width_dbu,
    )
    rules, blocking, bounds = model.rules, model.blocking, model.bounds
    xs, ys = model.xs, model.ys
    node_id = _nodes(xs, ys, rules, blocking)
    wires = _wire_edges(xs, ys, rules, blocking, node_id)
    vias = _via_edges(xs, ys, bounds, rules, blocking, node_id)
    nodes = [
        GridNode(id=index, layer=rules.layers[key[0]].name, x_dbu=key[1], y_dbu=key[2])
        for index, key in enumerate(sorted(node_id, key=lambda k: node_id[k]))
    ]
    reached = [
        GridAccess(
            net=a.net,
            layer=model.names[a.role],
            nodes=sorted(
                index
                for (role, x, y), index in node_id.items()
                if role == a.role
                and a.box[0] < x < a.box[2]
                and a.box[1] < y < a.box[3]
            ),
        )
        for a in model.entries
    ]
    return RowGrid(
        schema_version=SCHEMA_VERSION,
        pdk=pdk,
        variant=variant,
        dbu_um=dbu_um,
        net=model.net,
        layers=model.names,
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
