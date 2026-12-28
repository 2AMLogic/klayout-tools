"""The frame a completed CMOS row is drawn in: validation, gate columns, shapes.

Support for :mod:`klayout_tools.cmos_row_geometry`: the checks a schedule must
pass before it can be drawn, the gates grouped by column reference, and the
accumulator the drawing fills -- every shape with the net it conducts, the
access entries and the labels. Pure integer arithmetic in the row's DBU; no
``klayout.db``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TypedDict

from .cmos_row import RowError, RowInput
from .cmos_row_stack_rules import StackRules
from .decks import get_extraction_deck, get_layer_names
from .gen_layer_tables import PDK_ROLE_LAYERS
from .pdk_models import resolve_mos_model_table_for_deck

GEOMETRY = "klt.cmos_row.geometry/1"
POLARITIES = ("n", "p")
#: Drawing roles on the PDK's role layers (``PDK_ROLE_LAYERS`` keys).
ROLE_LAYERS = {
    "diffusion": "active",
    "tap": "tap",
    "gate": "poly",
    "cut": "contact",
    "wire": "metal",
    "mcon": "via1",
    "nsdm": "nplus",
    "psdm": "pplus",
    "npc": "npc",
    "well": "well",
    "rail": "metal2",
    "pad": "metal2",
}
PIN, MET1 = "pin", "pad"


class Shape(TypedDict):
    """One drawn rectangle: its PDK layer, box, and the net it conducts or null."""

    layer: str
    box_dbu: list[int]
    net: str | None
    role: str


class TerminalAccess(TypedDict):
    net: str
    layer: str
    box_dbu: list[int]
    device_id: str
    terminal: str


class RoleAccess(TypedDict):
    net: str
    layer: str
    box_dbu: list[int]
    role: str


class Obstacle(TypedDict):
    layer: str
    box_dbu: list[int]
    net: str


class Label(TypedDict):
    layer: str
    text: str
    x_dbu: int
    y_dbu: int


def box(x0: int, y0: int, x1: int, y1: int) -> list[int]:
    return [x0, y0, x1, y1]


def grown(b: list[int], by: int) -> list[int]:
    return [b[0] - by, b[1] - by, b[2] + by, b[3] + by]


def moved(b: list[int], dx: int, dy: int) -> list[int]:
    return [b[0] + dx, b[1] + dy, b[2] + dx, b[3] + dy]


def centre(b: list[int], grid: int) -> tuple[int, int]:
    """The box centre snapped down to the manufacturing grid."""
    return (
        (b[0] + b[2]) // (2 * grid) * grid,
        (b[1] + b[3]) // (2 * grid) * grid,
    )


def square(cx: int, cy: int, side: int) -> list[int]:
    """A ``side`` square with its floor centre at ``cx``, ``cy``."""
    return box(
        cx - side // 2, cy - side // 2, cx - side // 2 + side, cy - side // 2 + side
    )


def layer_pairs(pdk: str) -> dict[str, list[int]]:
    """Drawing role to ``[layer, datatype]`` for every layer the row draws.

    The pin purpose is the met1 label purpose of the extraction deck's stackup
    (``met1.pin`` for sky130); a family without a drawing role is rejected.
    """
    roles = PDK_ROLE_LAYERS[pdk]
    pairs = {}
    for role, key in ROLE_LAYERS.items():
        layer = roles.get(key)
        if layer is None:
            raise RowError("unsupported_pdk", f"the {pdk} deck has no {key} layer")
        pairs[role] = list(layer)
    labels = [entry for entry in get_extraction_deck(pdk).metal_labels if entry]
    pin = next(layer for layer, _ in labels if layer == pairs[MET1][0])
    pairs[PIN] = [pin, 5]
    return pairs


def checked(row: RowInput, geometry: object) -> Mapping:
    """The schedule checked against ``row``; ``invalid_geometry`` otherwise."""
    if (
        row.get("schema_version") != "klt.cmos_row.input/1"
        or not isinstance(geometry, Mapping)
        or geometry.get("schema_version") != GEOMETRY
        or not isinstance(geometry.get("strips"), Mapping)
    ):
        raise RowError("invalid_geometry", f"Expected a {GEOMETRY} document")
    devices = {d["id"]: d for d in row["devices"]}
    for pol in POLARITIES:
        strip = geometry["strips"].get(pol)
        if not isinstance(strip, Mapping) or not isinstance(
            strip.get("segments"), list
        ):
            raise RowError("invalid_geometry", f"strips.{pol} must hold segments")
        for segment in strip["segments"]:
            _checked_segment(segment, pol, devices)
    if devices:
        raise RowError("invalid_geometry", f"Missing devices: {sorted(devices)}")
    return geometry


def _checked_segment(segment: object, pol: str, devices: dict) -> None:
    where = f"strips.{pol} segment"
    if not isinstance(segment, Mapping) or not isinstance(segment.get("devices"), list):
        raise RowError("invalid_geometry", f"{where} must hold devices and regions")
    regions = segment.get("regions")
    if (
        not segment["devices"]
        or not isinstance(regions, list)
        or len(regions) != len(segment["devices"]) + 1
    ):
        raise RowError("invalid_geometry", f"{where}: wrong region count")
    expected: list[set[str]] = [set() for _ in regions]
    nets = {}
    for i, placed in enumerate(segment["devices"]):
        name = placed.get("id") if isinstance(placed, Mapping) else None
        device = devices.pop(name, None) if isinstance(name, str) else None
        if device is None or device["polarity"] != pol:
            raise RowError("invalid_geometry", f"{where}: no {pol} device {placed!r}")
        _check_device(device, placed)
        name = device["id"]
        nets[name] = device["terminals"]
        expected[i].add(name)
        expected[i + 1].add(name)
    seen: set[tuple[str, str]] = set()
    for region, adjacent in zip(regions, expected, strict=True):
        _check_region(region, adjacent, nets, seen)


def _check_device(device: Mapping, placed: Mapping) -> None:
    if placed.get("net") != device["terminals"]["G"]:
        raise RowError("invalid_geometry", f"{device['id']}: wrong gate net")
    if device["w_dbu"] != placed.get("w_dbu") or device["l_dbu"] != placed.get("l_dbu"):
        raise RowError(
            "invalid_geometry",
            f"{device['id']}: the schedule sizes it differently from the input",
        )


def _check_region(region: object, adjacent: set, nets: dict, seen: set) -> None:
    if not isinstance(region, Mapping) or not isinstance(region.get("terminals"), list):
        raise RowError("invalid_geometry", "Expected a region with terminals")
    for ref in region["terminals"]:
        if not isinstance(ref, Mapping):
            raise RowError("invalid_geometry", "Expected a terminal reference")
        name, pin = ref.get("device_id"), ref.get("terminal")
        if (
            not isinstance(name, str)
            or name not in adjacent
            or pin not in ("S", "D")
            or (name, pin) in seen
        ):
            raise RowError("invalid_geometry", f"Unexpected region terminal {ref!r}")
        if region.get("net") != nets[name][pin]:
            raise RowError("invalid_geometry", f"{name}.{pin}: wrong diffusion net")
        adjacent.remove(name)
        seen.add((name, pin))
    if adjacent:
        raise RowError(
            "invalid_geometry", f"Missing region terminals for {sorted(adjacent)}"
        )


def check_models(row: RowInput) -> None:
    models = resolve_mos_model_table_for_deck(row["pdk"])
    for device in row["devices"]:
        pol = device["polarity"]
        if device["model"] not in (models[pol + "fet"], pol + "fet", pol + "mos"):
            raise RowError(
                "unsupported_model", f"{device['id']}: no stack for {device['model']}"
            )


def on_grid(placed: Mapping, grid: int) -> None:
    """A channel centred on a grid point needs L on two grids and W on one."""
    length, width = placed["l_dbu"], placed["w_dbu"]
    if length % (2 * grid) or width % grid:
        raise RowError(
            "offgrid_dimension",
            f"{placed['id']}: l_dbu {length} and w_dbu {width} are not multiples of "
            f"{2 * grid} and {grid} DBU, the manufacturing grid of its channel",
        )


def shifted_strip(strip: Mapping, dx: int, dy: int) -> dict:
    """The schedule's strip document moved by ``(dx, dy)``; every other field kept."""

    def span(raw):
        return [raw[0] + dx, raw[1] + dx]

    segments = []
    for segment in strip["segments"]:
        devices = [
            placed
            | {
                "x_dbu": span(placed["x_dbu"]),
                "column_dbu": placed["column_dbu"] + dx,
                "channel_dbu": moved(placed["channel_dbu"], dx, dy),
            }
            for placed in segment["devices"]
        ]
        regions = [
            region
            | {
                "box_dbu": moved(region["box_dbu"], dx, dy),
                "boundary_dbu": (
                    None
                    if region["boundary_dbu"] is None
                    else region["boundary_dbu"] + dx
                ),
            }
            for region in segment["regions"]
        ]
        segments.append(
            {"x_dbu": span(segment["x_dbu"]), "devices": devices, "regions": regions}
        )
    return {
        "x_dbu": span(strip["x_dbu"]),
        "y_dbu": strip["y_dbu"] + dy,
        "height_dbu": strip["height_dbu"],
        "segments": segments,
    }


@dataclass(frozen=True)
class Gate:
    """Every device on one column reference: one landing pad and one poly shape."""

    column: int
    net: str
    devices: tuple[tuple[str, Mapping], ...]


def gates(strips: Mapping, nets: Mapping, pad: int, space: int) -> list[Gate]:
    """The gates by column.

    Two whose poly shapes cannot keep apart are a ``gate_conflict``.
    """
    columns: dict[int, list[tuple[str, Mapping]]] = {}
    for pol in POLARITIES:
        for segment in strips[pol]["segments"]:
            for placed in segment["devices"]:
                columns.setdefault(placed["column_dbu"], []).append((pol, placed))
    found = [
        Gate(column, _shared(column, devices, nets), tuple(devices))
        for column, devices in sorted(columns.items())
    ]
    for before, after in zip(found, found[1:], strict=False):
        _apart(before, after, pad, space)
    return found


def _shared(column: int, devices: list, nets: Mapping) -> str:
    """The one gate net of a column's devices; two nets on one column conflict."""
    ids = [placed["id"] for _, placed in devices]
    gates = {nets[placed["id"]]["G"] for _, placed in devices}
    if len(gates) != 1:
        raise RowError(
            "gate_conflict",
            f"gates {ids[0]} ({nets[devices[0][1]['id']]['G']}) and {ids[1]} "
            f"({nets[devices[1][1]['id']]['G']}) share column {column}",
        )
    return gates.pop()


def _apart(before: Gate, after: Gate, pad: int, space: int) -> None:
    apart = after.column - before.column
    # Both stems end at the landing band. Each must clear the opposite pad.
    widest = max(d["l_dbu"] for gate in (before, after) for _, d in gate.devices)
    needed = (max(widest, pad) + pad) // 2 + space
    if apart < needed:
        raise RowError(
            "gate_conflict",
            f"gates {before.devices[0][1]['id']} ({before.net}) and "
            f"{after.devices[0][1]['id']} ({after.net}) sit {apart} DBU apart on "
            f"columns {before.column} and {after.column}; the gates need {needed} DBU",
        )


@dataclass
class Drawing:
    """The shapes, access entries and labels under construction."""

    name_of: dict[str, str]
    stack: StackRules
    shapes: list[Shape] = field(default_factory=list)
    access: list[TerminalAccess | RoleAccess] = field(default_factory=list)
    labels: set[tuple[str, int, int]] = field(default_factory=set)

    def add(self, role: str, b: list[int], net: str | None) -> None:
        self.shapes.append(
            Shape(layer=self.name_of[role], box_dbu=list(b), net=net, role=role)
        )

    def cut(self, b: list[int], net: str) -> list[int]:
        """A licon with an mcon on it and the met1 pad the router reaches."""
        self.add("cut", b, net)
        self.add("mcon", b, net)
        pad = square((b[0] + b[2]) // 2, (b[1] + b[3]) // 2, self.stack.pad)
        self.add(MET1, pad, net)
        return pad

    def reach(self, pad: list[int], net: str, device_id: str, terminal: str) -> None:
        self.access.append(
            TerminalAccess(
                net=net,
                layer=self.name_of[MET1],
                box_dbu=pad,
                device_id=device_id,
                terminal=terminal,
            )
        )
        self.label(net, (pad[0] + pad[2]) // 2, (pad[1] + pad[3]) // 2)

    def role(self, b: list[int], net: str, role: str, at: tuple[int, int]) -> None:
        self.access.append(
            RoleAccess(net=net, layer=self.name_of[MET1], box_dbu=b, role=role)
        )
        self.label(net, *at)

    def label(self, text: str, x: int, y: int) -> None:
        self.labels.add((text, x, y))


def _access_key(entry: Mapping) -> tuple:
    return (
        entry["box_dbu"][1],
        entry["box_dbu"][0],
        entry.get("role") or ("~", entry["device_id"], entry["terminal"]),
    )


def document(d: Drawing) -> dict:
    """The drawn lists in their documented order, plus the layer table."""
    shapes = sorted(d.shapes, key=lambda s: (s["layer"], s["box_dbu"], s["net"] or ""))
    return {
        "shapes": shapes,
        "access": sorted(d.access, key=_access_key),
        "obstacles": [
            {"layer": s["layer"], "box_dbu": s["box_dbu"], "net": s["net"]}
            for s in shapes
            if s["role"] in (MET1, "rail")
        ],
        "labels": [
            {"layer": d.name_of[PIN], "text": text, "x_dbu": x, "y_dbu": y}
            for text, x, y in sorted(d.labels, key=lambda t: (t[1], t[2], t[0]))
        ],
    }


def drawing_layers(pdk: str) -> tuple[dict[str, str], dict[str, list[int]]]:
    """Role to PDK layer name, and every layer's name to ``[layer, datatype]``.

    The pin purpose is named after the met1 drawing layer (``met1.drawing``
    becomes ``met1.pin``); the deck's name table lists drawing layers only.
    """
    pairs = layer_pairs(pdk)
    names = get_layer_names(pdk)
    name_of = {
        role: names[(pair[0], pair[1])] for role, pair in pairs.items() if role != PIN
    }
    name_of[PIN] = name_of[MET1].replace(".drawing", ".pin")
    layers = {name_of[role]: pair for role, pair in pairs.items()}
    return name_of, layers
