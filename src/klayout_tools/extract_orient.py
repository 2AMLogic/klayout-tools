"""Asymmetric-MOS (LDMOS) S/D orientation pass of the netlist extractor.

Split out of :mod:`klayout_tools.extract` (issues #4570, #4949) to keep that
module under its per-file size ratchet.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .pdk_models import MOS_FLAVOUR_PROPERTY

if TYPE_CHECKING:
    import klayout.db as kdb

    from .extract import ExtractionDeck


def _diffusion_net(
    l2n: kdb.LayoutToNetlist,
    layer: kdb.Region,
    drawn: kdb.Region,
    measured: kdb.Region,
    gate: kdb.Region,
) -> kdb.Net | None:
    """Probe the drawn diffusion covered by a MOS4 junction at this gate."""
    faces = (drawn & measured).edges() & gate.edges()
    face = next(iter(faces.each()), None)
    return l2n.probe_net(layer, face.p1) if face is not None else None


def orient_asymmetric_mos(
    l2n: kdb.LayoutToNetlist,
    circuit: kdb.Circuit | None,
    deck: ExtractionDeck,
    flavour_terminals: list[tuple[kdb.Region, kdb.Region] | None],
    flavour_gates: tuple[list[kdb.Region], list[kdb.Region]],
) -> None:
    """Make each ``drain_marker`` flavour device's ``D`` terminal the net of
    the drain-marked diffusion touching its gate (issue #4570), swapping
    ``S``/``D`` and the matching ``AS``/``AD``/``PS``/``PD`` parameters when
    KLayout's geometric S/D ordering disagrees. The terminal shapes retain
    that ordering even when both terminals share a net (issue #12121)."""
    import klayout.db as kdb

    if circuit is None:
        return
    layout = l2n.internal_layout()
    cell = layout.cell(circuit.cell_index)
    by_flavour = {}
    for flavour, terminals, gates_n, gates_p in zip(
        deck.mos_flavours, flavour_terminals, *flavour_gates, strict=True
    ):
        if terminals is not None:
            # The registered layers also contain MOS4 terminal annotations
            # in device abstracts. Only the circuit cell holds drawn diffusion.
            physical = tuple(
                kdb.Region(cell.shapes(l2n.layer_index(t))) for t in terminals
            )
            by_flavour[flavour.flavour] = (terminals, physical, gates_n + gates_p)
    dbu = layout.dbu
    for device in circuit.each_device():
        entry = by_flavour.get(device.property(MOS_FLAVOUR_PROPERTY))
        if entry is None:
            continue
        (source, drain), (drawn_source, drawn_drain), gates = entry
        centre = device.trans.disp
        cx, cy = round(centre.x / dbu), round(centre.y / dbu)
        gate = gates.interacting(kdb.Region(kdb.Box(cx - 1, cy - 1, cx + 1, cy + 1)))
        # Read MOS4's geometric S even if it has no net. If it covers
        # drain-marked diffusion at this gate, the junctions are reversed.
        abstract = layout.cell(device.device_abstract.cell_index())
        geometric_source, geometric_drain = (
            kdb.Region(abstract.shapes(l2n.layer_index(layer))).transformed(
                device.trans.to_itrans(dbu)
            )
            for layer in (source, drain)
        )
        true_drain = _diffusion_net(l2n, drain, drawn_drain, geometric_source, gate)
        if true_drain is None:
            continue
        true_source = _diffusion_net(l2n, source, drawn_source, geometric_drain, gate)
        if true_source is None:
            device.disconnect_terminal("S")
        else:
            device.connect_terminal("S", true_source)
        device.connect_terminal("D", true_drain)
        for a, b in (("AS", "AD"), ("PS", "PD")):
            va, vb = device.parameter(a), device.parameter(b)
            device.set_parameter(a, vb)
            device.set_parameter(b, va)
