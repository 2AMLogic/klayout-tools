"""Complete a scheduled complementary CMOS row as physical geometry, on sky130
or gf180mcu.

:func:`complete_row_geometry` takes a ``RowInput`` and the strip schedule
``cmos_row_schedule.schedule_row`` returns, and gives back the completed
``klt.cmos_row.geometry/1`` document: the cell box, the strips restacked into
the cell, every drawn shape, the net-tagged access points and obstacles the
router consumes, and the net labels. :func:`row_layout` writes that document
into a ``klayout.db`` layout for DRC, extraction and tap-distance runs. The
handoffs are specified in docs/design/cmos-row-contract.md.

Model
-----
* **Stack.** Bottom to top: the VSS rail, a p+ substrate tie band, the n strip,
  the gate landing pads, the p strip inside its n-well, an n+ well tie band and
  the VDD rail. The schedule's strips keep their relative places; the whole
  row moves up by the rail and tie band below it and right by the n-well
  enclosure, so every shape lies inside ``bounds_dbu``.
* **Terminals.** An S/D region is diffusion, a local-interconnect pad over it
  and a licon; the licon's own position carries an mcon and a met1 pad, and
  that met1 pad is the access point the router sees. A gate is one continuous
  poly shape from its bottom endcap to its top endcap through a landing pad
  between the strips; a paired gate shares that pad and shape. The pad carries
  a licon, its npc and the same licon-mcon-met1 stack. gf180mcu has no local
  interconnect and no npc: a Contact lands directly on a Metal1 pad, which is
  the access point, and the rails are Metal1 too.
* **Ties and rails.** A rail is a met1 bar over a local-interconnect stripe
  joined by mcons. A tie band is a full-width tap under its implant with
  licons on the rail's own stripe; it joins the rail's stripe when the body
  net is the rail net, and otherwise keeps its own met1 access. The n-well
  encloses the p strip and the n+ band; the n strip keeps the well's distance.
  gf180mcu draws a tie on the device's ``Comp`` layer under the other implant,
  with one Metal1 bar over its contacts.
* **Grid.** Every vertex lies on the manufacturing grid. A device whose L is
  not a multiple of two grids, or whose W is not a multiple of one, cannot be
  drawn on it and is ``offgrid_dimension``.
* **npc.** On sky130, gate contacts nearer than the npc spacing share one
  merged npc shape.
* **Rejected.** A schedule that is not what ``schedule_row`` gives for the row
  is ``invalid_geometry``, as is a channel shorter than the family's gate
  length minimum (``poly.1a``; gf180mcu ``PL.2``). A gate narrower than
  ``difftap.2`` (gf180mcu ``DF.2a``) allows is ``narrow_width``. Two gates
  closer than their poly shapes need are a ``gate_conflict`` unless they share
  a column and a net: the scheduler constrains columns through shared strips
  only, so unpaired gates of the two strips can land on one column.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, TypedDict

from .cmos_row import RowError, RowInput
from .cmos_row_frame import (
    GEOMETRY,
    MET1,
    POLARITIES,
    Drawing,
    Gate,
    Label,
    Obstacle,
    RoleAccess,
    Shape,
    TerminalAccess,
    box,
    centre,
    check_models,
    checked,
    document,
    drawing_layers,
    gates,
    grown,
    moved,
    on_grid,
    shifted_strip,
    square,
)
from .cmos_row_stack_rules import StackRules, stack_rules
from .cmos_row_strip_rules import Rules

_BODY_ROLE = {"n": "n_body", "p": "p_body"}
_RAIL_ROLE = {"n": "vss", "p": "vdd"}
_RAIL_KEY = {"n": "vss", "p": "vdd"}
_BODY_KEY = {"n": "n", "p": "p"}
#: The implant over each strip's own diffusion, and over its body's tie band:
#: a substrate tie is p+ under psdm (Pplus), a well tie n+ under nsdm (Nplus).
_STRIP_IMPLANT = {"n": "nsdm", "p": "psdm"}
_TIE_IMPLANT = {"n": "psdm", "p": "nsdm"}
if TYPE_CHECKING:
    import klayout.db as kdb


class RowGeometry(TypedDict):
    """The completed ``klt.cmos_row.geometry/1`` document."""

    schema_version: Literal["klt.cmos_row.geometry/1"]
    pdk: str
    cell: str
    dbu_um: float
    bounds_dbu: list[int]
    layers: dict[str, list[int]]
    strips: dict[str, object]
    shapes: list[Shape]
    access: list[TerminalAccess | RoleAccess]
    obstacles: list[Obstacle]
    labels: list[Label]


@dataclass(frozen=True)
class _Plan:
    """The resolved cell: its rules, where every band sits, and its gates."""

    row: RowInput
    strips: Mapping
    rules: Rules
    stack: StackRules
    gates: list[Gate]
    dx: int
    dy: int
    width: int
    height: int
    n_top: int
    pad_y0: int
    pad_y1: int
    rail: dict[str, list[int]]
    tie: dict[str, list[int]]
    well: list[int]

    @classmethod
    def resolve(cls, row: RowInput, schedule: Mapping) -> _Plan:
        rules, stack = stack_rules(row)
        check_models(row)
        strips = schedule["strips"]
        nets = {device["id"]: device["terminals"] for device in row["devices"]}
        for pol in POLARITIES:
            for segment in strips[pol]["segments"]:
                for placed in segment["devices"]:
                    _drawable(placed, stack)
        frame = _frame(strips, rules, stack, schedule["bounds_dbu"])
        return cls(
            row=row,
            strips=strips,
            rules=rules,
            stack=stack,
            gates=gates(strips, nets, rules.contact_region, stack.poly_space),
            **frame,
        )

    def draw(self, d: Drawing) -> None:
        centres = [
            centre(moved(r["box_dbu"], self.dx, self.dy), self.stack.grid)[0]
            for pol in POLARITIES
            for s in self.strips[pol]["segments"]
            for r in s["regions"]
        ]
        grid = self.stack.grid
        anchor = min(centres, default=self.width // 2 // grid * grid)
        for pol in POLARITIES:
            self._supply(d, pol, anchor)
            self._strip(d, pol)
        self._gates(d)
        d.add("well", self.well, self.row["bodies"]["p"])

    def _supply(self, d: Drawing, pol: str, anchor: int) -> None:
        """The rail of this polarity's supply and the body tie band beside it.

        With a local interconnect the rail's own conductor is an li1 stripe
        inside the met1 bar, joined to it by mcons; without one it is the bar.
        """
        s = self.stack
        rail, tie = self.rail[pol], self.tie[pol]
        rail_net = self.row["rails"][_RAIL_KEY[pol]]
        body_net = self.row["bodies"][_BODY_KEY[pol]]
        inset = s.met1_enclosure if s.local_interconnect else 0
        stripe = box(0, rail[1] + inset, self.width, rail[3] - inset)
        d.add("rail", rail, rail_net)
        if rail_net == body_net:
            d.add(
                "wire",
                box(0, min(stripe[1], tie[1]), self.width, max(stripe[3], tie[3])),
                rail_net,
            )
        else:
            if s.local_interconnect:
                d.add("wire", stripe, rail_net)
            d.add("wire", tie, body_net)
        if s.local_interconnect:
            x = s.met1_enclosure
            while x + s.cut + s.met1_enclosure <= self.width:
                d.add("mcon", box(x, stripe[1], x + s.cut, stripe[3]), rail_net)
                x += s.rail_pitch
        self._tie(d, pol, tie, body_net, anchor)
        d.role(
            rail,
            rail_net,
            _RAIL_ROLE[pol],
            (s.met1_enclosure + s.cut // 2, (rail[1] + rail[3]) // 2),
        )

    def _tie(self, d: Drawing, pol: str, tie: list[int], net: str, anchor: int) -> None:
        """The tap band, its implant, its contacts and the pad of its body net."""
        s = self.stack
        d.add("tap", tie, net)
        d.add(_TIE_IMPLANT[pol], grown(tie, s.implant), None)
        cy = tie[1] + s.tap_height // 2
        cuts = range(tie[0] + s.implant, tie[2] - s.implant - s.cut + 1, s.rail_pitch)
        for x in cuts:
            d.add("cut", square(x + s.cut // 2, cy, s.cut), net)
        # The body net's pad sits on the leftmost S/D track, where the router's
        # grid always keeps an x-track, and on the band's own wire.
        if s.local_interconnect:
            d.add("mcon", square(anchor, cy, s.cut), net)
        pad = square(anchor, cy, s.pad)
        d.add(MET1, pad, net)
        d.role(pad, net, _BODY_ROLE[pol], (anchor, cy))

    def _strip(self, d: Drawing, pol: str) -> None:
        """One strip's implant, diffusion, contacts and the pads on them."""
        strip = self.strips[pol]
        if not strip["segments"]:
            return
        x0, x1 = strip["x_dbu"]
        span = moved(
            box(x0, strip["y_dbu"], x1, strip["y_dbu"] + strip["height_dbu"]),
            self.dx,
            self.dy,
        )
        d.add(_STRIP_IMPLANT[pol], grown(span, self.stack.implant), None)
        for segment in strip["segments"]:
            pads = [moved(r["box_dbu"], self.dx, self.dy) for r in segment["regions"]]
            for region, rb in zip(segment["regions"], pads, strict=True):
                d.add("diffusion", rb, region["net"])
                if self.stack.local_interconnect:
                    d.add("wire", rb, region["net"])
                pad = d.cut(
                    square(*centre(rb, self.stack.grid), self.stack.cut), region["net"]
                )
                for t in region["terminals"]:
                    d.reach(pad, region["net"], t["device_id"], t["terminal"])
            for k, placed in enumerate(segment["devices"]):
                _, y0, _, y1 = moved(placed["channel_dbu"], self.dx, self.dy)
                d.add("diffusion", box(pads[k][2], y0, pads[k + 1][0], y1), None)

    def _gates(self, d: Drawing) -> None:
        """One landing pad per column, and each gate's poly and pads through it."""
        s, rules = self.stack, self.rules
        half = rules.contact_region // 2
        cy = (self.pad_y0 + self.pad_y1) // 2
        if s.npc:
            cuts = [square(gate.column + self.dx, cy, s.cut) for gate in self.gates]
            around = [grown(c, s.npc_margin) for c in cuts]
            for npc in _npc_shapes(around, s.npc_merge):
                d.add("npc", npc, None)
        for gate in self.gates:
            cx = gate.column + self.dx
            landing = box(
                cx - half, self.pad_y0, cx - half + rules.contact_region, self.pad_y1
            )
            d.add("gate", landing, gate.net)
            pad = d.cut(square(cx, cy, s.cut), gate.net)
            # The li pad spans the inter-strip gap outside the S/D pads' li.
            if s.local_interconnect:
                d.add(
                    "wire",
                    box(
                        cx - s.pad // 2,
                        self.n_top + s.li_space,
                        cx - s.pad // 2 + s.pad,
                        self.pad_y1 + rules.endcap - s.li_space,
                    ),
                    gate.net,
                )
            for pol, placed in gate.devices:
                x0, y0, x1, y1 = moved(placed["channel_dbu"], self.dx, self.dy)
                if pol == "n":
                    d.add("gate", box(x0, y0 - rules.endcap, x1, self.pad_y0), gate.net)
                else:
                    d.add("gate", box(x0, self.pad_y1, x1, y1 + rules.endcap), gate.net)
                d.reach(pad, gate.net, placed["id"], "G")


def _npc_shapes(around: list[list[int]], merge: int) -> list[list[int]]:
    """The npc squares of the gate licons, bridged where too near to stay apart.

    ``around`` is in column order on one Y span. npc conducts nothing, so a
    bridge between two nets' contacts joins no nets.
    """
    bridges = [
        box(a[2], a[1], b[0], a[3])
        for a, b in zip(around, around[1:], strict=False)
        if 0 < b[0] - a[2] < merge
    ]
    return around + bridges


def _drawable(placed: Mapping, stack: StackRules) -> None:
    """The channel is on the grid and no smaller than the family's gate minima."""
    on_grid(placed, stack.grid)
    if placed["l_dbu"] < stack.gate_length:
        raise RowError(
            "invalid_geometry",
            f"{placed['id']}: L {placed['l_dbu']} DBU is below the "
            f"{stack.gate_length} DBU minimum gate length ({stack.gate_length_rule})",
        )
    if placed["w_dbu"] < stack.gate_width:
        raise RowError(
            "narrow_width",
            f"{placed['id']}: W {placed['w_dbu']} DBU is below the "
            f"{stack.gate_width} DBU minimum gate width ({stack.gate_width_rule})",
        )


class _Frame(TypedDict):
    """Where the bands sit once the schedule is placed in the cell box."""

    dx: int
    dy: int
    width: int
    height: int
    n_top: int
    pad_y0: int
    pad_y1: int
    rail: dict[str, list[int]]
    tie: dict[str, list[int]]
    well: list[int]


def _frame(strips: Mapping, rules: Rules, s: StackRules, bounds: list[int]) -> _Frame:
    """Place the bands from the VSS rail up, and the schedule inside the cell box."""
    over = (s.tap_height - s.pad) // 2
    side = max(s.well_enclosure, s.well_pdiff, s.implant)
    dx = side - bounds[0]
    width = bounds[2] - bounds[0] + 2 * side
    vss = box(0, 0, width, s.rail_height)
    sub_y0 = max(s.rail_height + s.met1_space - over, s.sub_floor)
    inset = max(s.implant, math.ceil(s.active_space / 2 / s.grid) * s.grid)
    tie_n = box(inset, sub_y0, width - inset, sub_y0 + s.tap_height)
    dy = tie_n[3] + s.sub_gap - strips["n"]["y_dbu"]
    n_top = dy + strips["n"]["y_dbu"] + strips["n"]["height_dbu"]
    p_low = dy + strips["p"]["y_dbu"]
    p_top = p_low + strips["p"]["height_dbu"]
    pad_y0 = n_top + rules.clearance
    pad_y1 = pad_y0 + rules.contact_region
    if p_low - pad_y1 < rules.endcap:
        raise RowError(
            "no_room",
            f"the gate landing pads leave {p_low - pad_y1} DBU under the p strip; "
            f"its gates need {rules.endcap} DBU of endcap",
        )
    well_y0 = p_top + s.well_gap
    tie_p = box(side, well_y0, width - side, well_y0 + s.tap_height)
    vdd_y0 = tie_p[3] + max(s.met1_space - over, s.vdd_gap)
    vdd = box(0, vdd_y0, width, vdd_y0 + s.rail_height)
    well = box(0, p_low - s.well_pdiff, width, tie_p[3] + s.well_enclosure)
    if well[1] < n_top + s.ndiff_well_space:
        raise RowError(
            "no_room",
            f"the n-well would sit {well[1] - n_top} DBU above the n strip; "
            f"{s.ndiff_well_rule} asks {s.ndiff_well_space} DBU",
        )
    # The taps span the active width, so the opposite strip edge is farthest.
    for pol, distance in (("n", n_top - tie_n[3]), ("p", tie_p[1] - p_low)):
        if distance >= s.tap_reach:
            raise RowError(
                "no_room",
                f"{pol} diffusion must be within {s.tap_reach_um} um of its tap",
            )
    return _Frame(
        dx=dx,
        dy=dy,
        width=width,
        height=vdd[3],
        n_top=n_top,
        pad_y0=pad_y0,
        pad_y1=pad_y1,
        rail={"n": vss, "p": vdd},
        tie={"n": tie_n, "p": tie_p},
        well=well,
    )


def _gridded(shapes: list[Shape], grid: int) -> None:
    """No vertex may leave the manufacturing grid at this database unit."""
    for shape in shapes:
        if any(v % grid for v in shape["box_dbu"]):
            raise RowError(
                "offgrid_geometry",
                f"{shape['role']} on {shape['layer']} at {shape['box_dbu']} has a "
                f"vertex off the {grid} DBU manufacturing grid",
            )


def complete_row_geometry(row: RowInput, geometry: Mapping) -> RowGeometry:
    """Complete ``geometry``, the schedule of ``row``, as physical geometry of the
    row's family.

    Raise :class:`RowError` with ``invalid_geometry``, ``unsupported_pdk``,
    ``unsupported_model``, ``unsupported_scale``, ``offgrid_dimension``,
    ``narrow_width``, ``gate_conflict`` or ``no_room``; no partial document is
    returned.
    """
    schedule = checked(row, geometry)
    plan = _Plan.resolve(row, schedule)
    name_of, layers = drawing_layers(row["pdk"])
    drawing = Drawing(name_of, plan.stack)
    plan.draw(drawing)
    _gridded(drawing.shapes, plan.stack.grid)
    return RowGeometry(
        schema_version=GEOMETRY,
        pdk=row["pdk"],
        cell=row["cell"],
        dbu_um=row["dbu_um"],
        bounds_dbu=[0, 0, plan.width, plan.height],
        layers=layers,
        strips={
            pol: shifted_strip(schedule["strips"][pol], plan.dx, plan.dy)
            for pol in POLARITIES
        },
        **document(drawing),  # type: ignore[typeddict-item]
    )


def row_layout(document: Mapping) -> kdb.Layout:
    """The completed document as a ``klayout.db`` layout with one top cell."""
    import klayout.db as kdb

    layout = kdb.Layout()
    layout.dbu = document["dbu_um"]
    top = layout.create_cell(document["cell"])
    indexes = {name: layout.layer(*pair) for name, pair in document["layers"].items()}
    for shape in document["shapes"]:
        top.shapes(indexes[shape["layer"]]).insert(kdb.Box(*shape["box_dbu"]))
    for label in document["labels"]:
        text = kdb.Text(label["text"], label["x_dbu"], label["y_dbu"])
        top.shapes(indexes[label["layer"]]).insert(text)
    return layout


def write_row_geometry(document: Mapping, path) -> str:
    """Write :func:`row_layout` of ``document`` to ``path``; return the path."""
    row_layout(document).write(str(path))
    return str(path)
