"""Which MOS channels ``--on-resistance-channel`` conducts, and the diffusion
stripes they join (issue #12011).

A selected device conducts when its source and drain lie on the two port nets.
One that reaches a third net stays open, unless selected channels also lead
from there to the other port net: that path's routing is not modelled, so the
measurement is refused.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, NamedTuple

from ._time_budget import checked
from ._unionfind import UnionFind
from .extract_base import ExtractError, spice_safe_net_name
from .extract_graph_mos import MosLayers, mos_sd_layers
from .extract_parasitics import _net_identity_name
from .pdk_models import MOS_FLAVOUR_PROPERTY

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck
    from .extract_declared_ports import ResistancePort

#: One side's ``(side, diffusion role, left, bottom, right, top, area)``.
StripeKey = tuple[int, str, int, int, int, int, int]


@dataclass(frozen=True)
class ChannelModel:
    """The linear model of one selected MOS class: a finger of width ``W`` um
    is ``ohm_um / W`` ohm. ``contact_ohm`` is per source/drain contact cut."""

    device_class: str
    ohm_um: float
    contact_ohm: float | None = None


class Refusal(Exception):
    """The measurement cannot be made; ``diagnostics`` says why."""

    def __init__(
        self, code: str, message: str, detail: dict[str, Any] | None = None
    ) -> None:
        super().__init__(message)
        self.diagnostics = [{"code": code, "message": message, "detail": detail or {}}]


class Channel(NamedTuple):
    """One conducting finger. ``nodes`` are filled once the mesh exists."""

    device_class: str
    width_um: float
    ohm: float
    at_um: tuple[float, float]
    ends: tuple[StripeKey, StripeKey]
    nodes: tuple[str, str] = ("", "")


class _Device(NamedTuple):
    device: kdb.Device
    model: ChannelModel
    sides: tuple[int, int]


def port_net(circuit: kdb.Circuit, port: ResistancePort) -> kdb.Net:
    matches = [
        net
        for net in checked(circuit.each_net())
        if spice_safe_net_name(_net_identity_name(net)) == port.net
    ]
    if not matches:
        raise ExtractError(
            f"--on-resistance-port {port.name!r}: no extracted net {port.net!r} "
            "(spell it as parasitics.nets[].net does)"
        )
    if len(matches) > 1 or matches[0].cluster_id == 0:
        raise Refusal(
            "ambiguous_port",
            f"port {port.name!r}: net name {port.net!r} does not identify one "
            f"net with geometry ({len(matches)} nets carry it)",
            {"port": port.name, "net": port.net, "matches": len(matches)},
        )
    return matches[0]


def _class_name(device: kdb.Device) -> str:
    """The class ``--on-resistance-channel`` selects by. A voltage or threshold
    flavour (``nfet_lvt``, ``nfet_hvi``) has its own on-resistance, so it is
    its own class here although the netlist calls it ``nfet``."""
    name = device.device_class().name
    flavour = device.property(MOS_FLAVOUR_PROPERTY)
    return f"{name}_{flavour}" if flavour else name


def _refuse_series_paths(
    others: UnionFind, leaving: Sequence[tuple[int, int | None]]
) -> None:
    """Refuse when channels leaving the two port nets meet beyond them.
    ``others`` joins the third nets selected channels connect, and ``leaving``
    is ``(port side, third net)`` per channel that leaves a port net."""
    reached: dict[Any, set[int]] = {}
    for side, third in leaving:
        reached.setdefault(others.find(third), set()).add(side)
    if any(len(sides) > 1 for sides in reached.values()):
        raise Refusal(
            "series_channels_unsupported",
            "selected channels also join the two port nets through a third "
            "net, whose routing this measurement does not model",
        )


def select_channels(
    circuit: kdb.Circuit,
    models: dict[str, ChannelModel],
    nets: Sequence[kdb.Net],
) -> tuple[list[_Device], dict[str, int]]:
    """The selected devices whose channel lies between the two port nets (or
    within one), and how many channels touching them stay open."""
    import klayout.db as kdb

    side_of = {net.cluster_id: side for side, net in enumerate(nets)}
    selected: list[_Device] = []
    present: set[str] = set()
    unselected = 0
    others = UnionFind()
    leaving: list[tuple[int, int | None]] = []
    for device in checked(circuit.each_device()):
        if not isinstance(device.device_class(), kdb.DeviceClassMOS3Transistor):
            continue
        ends = [device.net_for_terminal(name) for name in ("S", "D")]
        ids = [None if net is None else net.cluster_id for net in ends]
        sides = [None if i is None else side_of.get(i) for i in ids]
        class_name = _class_name(device)
        present.add(class_name)
        model = models.get(class_name)
        if model is None:
            unselected += sides != [None, None]
            continue
        if None in ids:
            continue
        if sides[0] is not None and sides[1] is not None:
            selected.append(_Device(device, model, (sides[0], sides[1])))
        elif sides == [None, None]:
            others.union(ids[0], ids[1])
        else:
            leaving += [
                (side, third)
                for side, third in zip(sides, reversed(ids), strict=True)
                if side is not None
            ]
    if missing := sorted(set(models) - present):
        raise Refusal(
            "channel_class_not_found",
            f"the layout has no MOS device of class {', '.join(missing)}",
            {"classes": missing, "available": sorted(present)},
        )
    _refuse_series_paths(others, leaving)
    if not selected:
        raise Refusal(
            "no_selected_channels",
            "no device of a selected class has its channel on the port nets",
        )
    return selected, {"unselected": unselected, "dead_end": len(leaving)}


def _terminal_stripe(
    l2n: kdb.LayoutToNetlist, device: kdb.Device, terminal: str, sd: MosLayers
) -> tuple[str, kdb.Polygon]:
    shapes = l2n.shapes_of_terminal(device.terminal_ref(terminal))
    found = [
        (sd.direct[index], region)
        for index, region in shapes.items()
        if index in sd.direct and not region.is_empty()
    ]
    polygons = list(found[0][1].merged().each()) if len(found) == 1 else []
    if len(polygons) != 1:
        raise Refusal(
            "unsupported_channel_geometry",
            f"device {device.expanded_name()!r} terminal {terminal} is not one "
            "source/drain diffusion region",
            {"device": device.expanded_name(), "terminal": terminal},
        )
    return found[0][0], polygons[0]


def conducting_channels(
    l2n: kdb.LayoutToNetlist,
    deck: ExtractionDeck,
    selected: Sequence[_Device],
    dbu: float,
) -> tuple[list[Channel], dict[StripeKey, kdb.Polygon], dict[str, float]]:
    """Each selected finger with the stripes it joins, the stripes, and the
    caller's contact resistance by diffusion role."""
    sd = mos_sd_layers(l2n, deck.mos_flavours)
    channels: list[Channel] = []
    stripes: dict[StripeKey, kdb.Polygon] = {}
    contact: dict[str, float] = {}
    for device, model, sides in checked(selected):
        name = device.expanded_name()
        if device.property(MOS_FLAVOUR_PROPERTY) in sd.asymmetric:
            raise Refusal(
                "unsupported_channel_geometry",
                f"device {name!r} is an asymmetric-drain MOS, which this "
                "measurement does not model",
                {"device": name},
            )
        width = device.parameter("W")
        if not width > 0:
            raise Refusal(
                "unsupported_channel_geometry",
                f"device {name!r} has no positive width",
                {"device": name},
            )
        keys = []
        for terminal, side in zip(("S", "D"), sides, strict=True):
            role, polygon = _terminal_stripe(l2n, device, terminal, sd)
            box = polygon.bbox()
            sides_um = (box.left, box.bottom, box.right, box.top)
            key = (side, role, *sides_um, polygon.area())
            stripes.setdefault(key, polygon)
            keys.append(key)
            ohm = model.contact_ohm
            if ohm is not None and contact.setdefault(role, ohm) != ohm:
                raise Refusal(
                    "conflicting_contact_resistance",
                    f"selected classes give different contact_ohm for {role}",
                    {"role": role, "values": sorted((contact[role], ohm))},
                )
        at = device.trans.disp
        channels.append(
            Channel(
                model.device_class,
                width,
                model.ohm_um / width,
                (round(at.x, 6), round(at.y, 6)),
                (keys[0], keys[1]),
            )
        )
    return channels, stripes, contact
