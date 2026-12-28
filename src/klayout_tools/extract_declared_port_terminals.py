"""Declared ``--resistance-port`` selections of device terminals (issue #10676).

The device half of :mod:`klayout_tools.extract_declared_ports`, beside the
geometry half. A port declared with ``terminals=`` names MOS source or drain
terminals instead of a place, and every one of them on the net is tied to a
single equipotential, the way the ordinary graph treats one card terminal's
contacts. Each keeps its attachment there: its contacted diffusion at zero
sheet resistance up to its device face, and its contact cut. Diffusion under
the terminals nobody selected stays out of the graph, as it does for every
box and edge port, so it cannot short the rail.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .extract_base import (
    SPICE_HIERARCHY_SEPARATOR,
    SPICE_SAFE_HIERARCHY_JOIN,
    ExtractError,
    spice_safe_net_name,
)
from .extract_declared_port_geometry import FLAG
from .extract_graph_mos import mos_graph_inputs
from .extract_resistance_graph import GraphDiagnostic, PortInput

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ParasiticsDeck
    from .extract_declared_ports import ResistancePort
    from .extract_graph_mos import GraphRole, MosLayers


@dataclass(frozen=True)
class DeviceTerminal:
    """One device terminal as ``parasitics.nets[].terminals[]`` spells it:
    ``device`` is ``devices[].name`` and ``terminal`` its ``S`` or ``D``."""

    device: str
    terminal: str

    @property
    def text(self) -> str:
        return f"{self.device}.{self.terminal}"


def _member(value: Any, name: str) -> DeviceTerminal:
    """One selected terminal: ``<device>.<terminal>``, or the request
    document's ``{"device", "terminal"}`` object."""
    if isinstance(value, Mapping):
        unknown = sorted(str(key) for key in value if key not in ("device", "terminal"))
        if unknown:
            raise ExtractError(
                f"{FLAG} {name!r}: a terminal selection has unknown key(s) "
                f"{', '.join(unknown)} (expected device, terminal)"
            )
        device, terminal = value.get("device"), value.get("terminal")
        if (
            isinstance(device, str)
            and isinstance(terminal, str)
            and device.strip()
            and terminal.strip()
        ):
            return DeviceTerminal(device.strip(), terminal.strip())
    elif isinstance(value, str):
        text = value.strip()
        device, terminal = text.rsplit(".", 1) if "." in text else (text, "")
        if device and terminal:
            return DeviceTerminal(device, terminal)
    raise ExtractError(
        f"{FLAG} {name!r}: {value!r} is not <device>.<terminal>, as "
        "parasitics.nets[].terminals[] spells a device terminal"
    )


def parse_terminals(value: Any, name: str) -> tuple[DeviceTerminal, ...]:
    """The members of a terminal port, in the order given: a flag's
    ``<device>.<terminal>`` selections joined by ``+``, or the request
    document's array of those strings and ``{"device", "terminal"}`` objects."""
    if isinstance(value, str):
        parts: list[Any] = value.split("+")
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        parts = list(value)
    else:
        raise ExtractError(
            f"{FLAG} {name!r}: terminals must be <device>.<terminal> selections "
            f"joined by '+' or an array of them (got {value!r})"
        )
    if not parts or (len(parts) == 1 and not str(parts[0]).strip()):
        raise ExtractError(f"{FLAG} {name!r}: terminals selects no device terminal")
    members = tuple(_member(part, name) for part in parts)
    seen: set[DeviceTerminal] = set()
    for member in members:
        if member in seen:
            raise ExtractError(
                f"{FLAG} {name!r}: {member.text!r} is selected more than once"
            )
        seen.add(member)
    return members


def _report_net_name(net: kdb.Net) -> str:
    """The net's name as ``parasitics.nets[].net`` spells it."""
    renamed = net.expanded_name().replace(
        SPICE_HIERARCHY_SEPARATOR, SPICE_SAFE_HIERARCHY_JOIN
    )
    return spice_safe_net_name(renamed)


def _selection(ref: kdb.NetTerminalRef) -> DeviceTerminal:
    return DeviceTerminal(ref.device().expanded_name(), ref.terminal_def().name)


def _require_on_net(
    port: ResistancePort,
    member: DeviceTerminal,
    found: tuple[kdb.Net, kdb.NetTerminalRef] | None,
    terminals_of: Mapping[str, set[str]],
    deck: ParasiticsDeck | None,
) -> int:
    import klayout.db as kdb

    who = f"device {member.device!r} terminal {member.terminal!r}"
    if member.device not in terminals_of:
        raise ExtractError(
            f"{FLAG} {port.name!r}: device {member.device!r} is not in the "
            "extracted netlist. Spell both as parasitics.nets[].terminals[] does"
        )
    if found is None:
        raise ExtractError(
            f"{FLAG} {port.name!r}: device {member.device!r} has no terminal "
            f"{member.terminal!r} (it has "
            f"{', '.join(sorted(terminals_of[member.device]))})"
        )
    net, ref = found
    if _report_net_name(net) != port.net:
        raise ExtractError(
            f"{FLAG} {port.name!r}: {who} is on net {_report_net_name(net)!r}, "
            f"not {port.net!r}"
        )
    if ref.terminal_def().name not in ("S", "D") or not isinstance(
        ref.device().device_class(), kdb.DeviceClassMOS3Transistor
    ):
        raise ExtractError(
            f"{FLAG} {port.name!r}: {who} is not a MOS source or drain; only S "
            "and D reach a net through a contact"
        )
    if deck is None or not deck.diffusion_contacts:
        raise ExtractError(
            f"{FLAG} {port.name!r}: {who}: this deck has no diffusion contacts, "
            "so a source or drain has no contact for a port to attach to"
        )
    return net.cluster_id


def device_terminal_owners(
    ports: Sequence[ResistancePort],
    circuit: kdb.Circuit,
    deck: ParasiticsDeck | None,
) -> dict[DeviceTerminal, int]:
    """Resolve every selected device terminal against the extracted ``circuit``.

    Returns the cluster id of the net each selection is on. A selection the
    netlist does not have, one on a net other than its port's, one that is not
    a MOS source or drain, or any at all on a deck without curated diffusion
    contacts, is refused by name: nothing later could attach it."""
    selected = {m for port in ports if port.terminals for m in port.terminals}
    if not selected:
        return {}
    found: dict[DeviceTerminal, tuple[kdb.Net, kdb.NetTerminalRef]] = {}
    terminals_of: dict[str, set[str]] = {}
    for net in circuit.each_net():
        for ref in net.each_terminal():
            member = _selection(ref)
            terminals_of.setdefault(member.device, set()).add(member.terminal)
            if member in selected:
                found[member] = (net, ref)
    owners: dict[DeviceTerminal, int] = {}
    for port in ports:
        if port.terminals is not None:
            for member in port.terminals:
                # Per port, not per member: a second port may name a sound
                # selection on a net of its own.
                owners[member] = _require_on_net(
                    port, member, found.get(member), terminals_of, deck
                )
    return owners


def tied_device_ports(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    layers: MosLayers | None,
    contacts: kdb.Region | None,
    dbu: float,
    ports: Sequence[ResistancePort],
    owners: Mapping[DeviceTerminal, int],
) -> tuple[list[GraphRole], dict[str, tuple[PortInput, tuple[DeviceTerminal, ...]]]]:
    """The terminal ports of ``ports`` whose selections are on ``net``.

    Returns the zero-sheet diffusion roles of the selected terminals and,
    per port, one graph port over every face of its selected terminals, with
    the members it ties here. A selected terminal on this net without
    contacted diffusion is refused by name rather than dropped. Adjacent
    cards share a diffusion, so selecting one of them reaches the other's
    contacts as well: they are the same conductor."""
    owned = {
        member
        for port in ports
        if port.terminals
        for member in port.terminals
        if owners.get(member) == net.cluster_id
    }
    if not owned:
        return [], {}
    roles, faces = mos_graph_inputs(
        l2n, net, layers, contacts, dbu, select=lambda ref: _selection(ref) in owned
    )
    reached: dict[DeviceTerminal, list[PortInput]] = {}
    for face, ref in faces:
        assert ref is not None  # every selected face belongs to a card terminal
        reached.setdefault(_selection(ref), []).append(face)
    for member in sorted(owned - reached.keys(), key=lambda m: m.text):
        naming = sorted(port.name for port in ports if member in (port.terminals or ()))
        raise ExtractError(
            f"{FLAG} {', '.join(repr(name) for name in naming)}: device "
            f"{member.device!r} terminal {member.terminal!r} has no contacted "
            "source or drain diffusion on this net for the port to attach to"
        )
    tied: dict[str, tuple[PortInput, tuple[DeviceTerminal, ...]]] = {}
    for port in ports:
        if port.terminals is None:
            continue
        members = tuple(member for member in port.terminals if member in owned)
        patches = tuple(
            patch
            for member in members
            for face in reached[member]
            for patch in face.patches
        )
        if patches:
            tied[port.name] = (PortInput(port.name, patches), members)
    return roles, tied


def declared_ties(
    ports: Sequence[ResistancePort],
    device_ports: Mapping[str, tuple[PortInput, Sequence[DeviceTerminal]]],
) -> tuple[
    list[PortInput],
    dict[str, str],
    list[dict[str, Any]],
    list[GraphDiagnostic],
]:
    """Report the terminal ports of ``ports`` on one net, in the four parts
    :func:`.extract_declared_port_geometry.declared_electrodes` returns for the
    box and edge ports. ``device_ports`` is :func:`tied_device_ports`' result;
    each tie is an electrode of its own, and a port it leaves out is named by
    an ``unattached_port`` diagnostic."""
    attached: list[PortInput] = []
    electrode_of: dict[str, str] = {}
    declared: list[dict[str, Any]] = []
    missed: list[GraphDiagnostic] = []
    for port in ports:
        if port.terminals is None:
            continue
        tied = device_ports.get(port.name)
        declared.append(
            {
                "name": port.name,
                "terminals": [
                    {"device": member.device, "terminal": member.terminal}
                    for member in (tied[1] if tied else ())
                ],
            }
        )
        if tied is None:
            missed.append(
                GraphDiagnostic(
                    "unattached_port",
                    f"port {port.name!r}: none of its selected device terminals "
                    f"is on this copy of net {port.net!r}",
                    {
                        "port": port.name,
                        "net": port.net,
                        "terminals": [member.text for member in port.terminals],
                    },
                )
            )
            continue
        attached.append(tied[0])
        electrode_of[port.name] = port.name
    return attached, electrode_of, declared, missed


def require_reported_terminals(
    ports: Sequence[ResistancePort], ground: Sequence[dict[str, Any]]
) -> None:
    """Each selected member must appear on at least one island for its port."""
    requested = [
        (port.name, member) for port in ports for member in port.terminals or ()
    ]
    if not requested:
        return
    # A cluster with no measured geometry never reaches tied_device_ports.
    # Union the attachments by port (names are unique across the request).
    attached = {
        (declaration["name"], DeviceTerminal(**member))
        for entry in ground
        for declaration in entry["resistance_graph"].get("declared_ports", ())
        for member in declaration.get("terminals", ())
    }
    for name, member in requested:
        if (name, member) not in attached:
            raise ExtractError(
                f"{FLAG} {name!r}: device {member.device!r} terminal "
                f"{member.terminal!r} has no contacted source or drain diffusion "
                "on any measured island of the net for the port to attach to"
            )
