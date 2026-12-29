"""Which MOS channels ``--on-resistance-channel`` conducts, and the diffusion
stripes they join (issue #12011).

A selected device conducts when its source and drain lie on the two port nets.
One that reaches a third net stays open, unless selected channels also lead
from there to a second diffusion stripe of the port nets (on either of them):
current could take that path, whose routing is not modelled, so the measurement
is refused.
"""

from __future__ import annotations

import math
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


class _Leaving(NamedTuple):
    """A selected channel from a port net to a third net."""

    device: kdb.Device
    terminal: str  # the one on the port net
    side: int
    third: int | None


def _refuse_third_net_paths(
    l2n: kdb.LayoutToNetlist,
    deck: ExtractionDeck,
    others: UnionFind,
    leaving: Sequence[_Leaving],
) -> None:
    """Refuse when the third nets selected channels reach can carry current:
    ``others`` joins the third nets those channels connect, and each joined
    group may attach to only one diffusion stripe (one potential)."""
    groups: dict[Any, list[_Leaving]] = {}
    for channel in leaving:
        groups.setdefault(others.find(channel.third), []).append(channel)
    sd = mos_sd_layers(l2n, deck.mos_flavours)
    for group in groups.values():
        if len(group) < 2:  # one channel cannot pass current through
            continue
        stripes: set[StripeKey] = set()
        for channel in checked(group):
            role, polygon = _terminal_stripe(l2n, channel.device, channel.terminal, sd)
            stripes.add(_stripe_key(channel.side, role, polygon))
        if len(stripes) > 1:
            raise Refusal(
                "series_channels_unsupported",
                "selected channels also join two points of the port nets "
                "through a third net, whose routing this measurement does not "
                "model",
            )


def contact_overrides(
    models: dict[str, ChannelModel], roles: dict[str, str]
) -> dict[str, float]:
    """A class prices its polarity's contacts even if none of its fingers
    conducts between the ports."""
    contact: dict[str, float] = {}
    for name, model in models.items():
        role = roles[name]
        ohm = model.contact_ohm
        if ohm is not None and contact.setdefault(role, ohm) != ohm:
            raise Refusal(
                "conflicting_contact_resistance",
                f"selected classes give different contact_ohm for {role}",
                {"role": role, "values": sorted((contact[role], ohm))},
            )
    return contact


def select_channels(
    l2n: kdb.LayoutToNetlist,
    deck: ExtractionDeck,
    circuit: kdb.Circuit,
    models: dict[str, ChannelModel],
    nets: Sequence[kdb.Net],
) -> tuple[list[_Device], dict[str, int], dict[str, str]]:
    """The selected devices whose channel lies between the two port nets (or
    within one), and how many channels touching them stay open."""
    import klayout.db as kdb

    side_of = {net.cluster_id: side for side, net in enumerate(nets)}
    selected: list[_Device] = []
    roles: dict[str, str] = {}
    unselected = 0
    others = UnionFind()
    leaving: list[_Leaving] = []
    for device in checked(circuit.each_device()):
        if not isinstance(device.device_class(), kdb.DeviceClassMOS3Transistor):
            continue
        ends = [device.net_for_terminal(name) for name in ("S", "D")]
        ids = [None if net is None else net.cluster_id for net in ends]
        sides = [None if i is None else side_of.get(i) for i in ids]
        class_name = _class_name(device)
        roles[class_name] = (
            "nfet_sd" if device.device_class().name == deck.nfet_class else "pfet_sd"
        )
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
                _Leaving(device, terminal, side, third)
                for terminal, side, third in zip(
                    ("S", "D"), sides, reversed(ids), strict=True
                )
                if side is not None
            ]
    if missing := sorted(models.keys() - roles.keys()):
        raise Refusal(
            "channel_class_not_found",
            f"the layout has no MOS device of class {', '.join(missing)}",
            {"classes": missing, "available": sorted(roles)},
        )
    _refuse_third_net_paths(l2n, deck, others, leaving)
    if not selected:
        raise Refusal(
            "no_selected_channels",
            "no device of a selected class has its channel on the port nets",
        )
    counts = {"unselected": unselected, "dead_end": len(leaving)}
    return selected, counts, {name: roles[name] for name in models}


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


def _stripe_key(side: int, role: str, polygon: kdb.Polygon) -> StripeKey:
    box = polygon.bbox()
    return (side, role, box.left, box.bottom, box.right, box.top, polygon.area())


def conducting_channels(
    l2n: kdb.LayoutToNetlist,
    deck: ExtractionDeck,
    selected: Sequence[_Device],
) -> tuple[list[Channel], dict[StripeKey, kdb.Polygon]]:
    """Each participating finger with its resistance and the stripes it joins."""
    sd = mos_sd_layers(l2n, deck.mos_flavours)
    channels: list[Channel] = []
    stripes: dict[StripeKey, kdb.Polygon] = {}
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
        ohm = model.ohm_um / width
        if not (math.isfinite(ohm) and ohm > 0):
            raise Refusal(
                "non_finite_result",
                f"the channel resistance of {name!r} is not positive and finite",
                {"device": name},
            )
        keys = []
        for terminal, side in zip(("S", "D"), sides, strict=True):
            role, polygon = _terminal_stripe(l2n, device, terminal, sd)
            key = _stripe_key(side, role, polygon)
            stripes.setdefault(key, polygon)
            keys.append(key)
        at = device.trans.disp
        channels.append(
            Channel(
                model.device_class,
                width,
                ohm,
                (round(at.x, 6), round(at.y, 6)),
                (keys[0], keys[1]),
            )
        )
    return channels, stripes
