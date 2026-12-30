"""The non-metal conductor roles of ``klt extract --parasitics`` Pass 1, the
instance-drawn mask of a conductor layer, the ``--parasitics-top-cell-only``
masks (moved here from :mod:`klayout_tools.extract_parasitics`, issue
#11529), and the gate/contact regions the gate-sidewall pass couples.

Split out of :mod:`klayout_tools.extract_parasitics` (moved byte-for-byte)
to keep that module inside its size ratchet when the poly role gained the
dead-end gate-poly measurement of
:mod:`klayout_tools.extract_poly_dead_end` (issue #9918). A **private
implementation module, not part of the public API**, and a leaf: it imports
no extraction module.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from .decks.parasitics import CONTACT_ROLE, GATE_ROLE
from .extract_base import spice_safe_net_name
from .extract_detect_substrate_label import is_synthesized_substrate_net_name
from .extract_fragment_resistance import _region_n_squares
from .extract_graph_mos import shared_net_gates
from .extract_sub_metals import conductor_key

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck, ParasiticsDeck
    from .decks.parasitics import CrossLayerRole
    from .extract_parasitics import _GroundMeasurements


def _gate_keys(deck: ExtractionDeck) -> list[str]:
    """``layer_index`` keys of every recognised MOS gate region: the default
    pair, then each declared flavour's own."""
    return [
        "nfet_gate",
        "pfet_gate",
        *(
            f"{family}_gate_{flavour.flavour}"
            for flavour in deck.mos_flavours
            for family in ("nfet", "pfet")
        ),
    ]


def measure_coupling_regions(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    layer_index: dict[str, int],
    parasitics_deck: ParasiticsDeck,
    state: _GroundMeasurements,
) -> None:
    """Record on ``state.role_regions`` the geometry only the gate-sidewall
    pass reads (issue #11529): a net's **gate** region -- every recognised
    MOS gate it carries, the ``poly``-over-``active`` part the poly role
    subtracts -- when the deck curates a gate row, and its ``contact`` cut
    geometry when a row names ``'contact'``. Nothing runs otherwise."""
    import klayout.db as kdb

    if not parasitics_deck.gate_sidewalls:
        return
    # The registered recognition masks can also carry poly that ends inside
    # active without forming a transistor, including spurs on a real gate net.
    gate = sum((shape for _, shape in shared_net_gates(l2n, net)), kdb.Region())
    if not gate.is_empty():
        poly = l2n.polygons_of_net(net, layer_index["poly"])
        # The intersection with active also creates polygon edges across
        # continuous poly. Keep only the physical poly boundary on the gate.
        state.gate_edges[net] = poly.edges() & gate
        state.role_regions.setdefault(GATE_ROLE, {})[net] = gate
    if CONTACT_ROLE in parasitics_deck.gate_roles:
        contact = l2n.polygons_of_net(net, layer_index["contact"])
        if not contact.is_empty():
            state.role_regions.setdefault(CONTACT_ROLE, {})[net] = contact


def gate_reference_nets(
    circuit: kdb.Circuit,
    deck: ExtractionDeck,
    parasitics_deck: ParasiticsDeck,
    parasitics_nets: frozenset[str] | None,
    identity_name: Callable[[kdb.Net], str],
) -> list[kdb.Net]:
    """The synthesized substrate nets a gate row may couple to, narrowed by
    ``--parasitics-net``; empty when the deck curates no gate row."""
    if not parasitics_deck.gate_sidewalls:
        return []
    return [
        net
        for net in circuit.each_net()
        if net.cluster_id
        and is_synthesized_substrate_net_name(net.expanded_name(), deck.substrate_net)
        and (
            parasitics_nets is None
            or spice_safe_net_name(identity_name(net)) in parasitics_nets
        )
    ]


def gate_reference_regions(
    l2n: kdb.LayoutToNetlist,
    references: list[kdb.Net],
    deck: ExtractionDeck,
    parasitics_deck: ParasiticsDeck,
    layer_index: dict[str, int],
    metal_index: list[int],
    excluded_metal: Mapping[tuple[int, int], kdb.Region],
) -> dict[CrossLayerRole, dict[kdb.Net, kdb.Region]]:
    """Measure substrate metal and sub-metal targets of gate rows, less any
    MoM capacitor's own metal (``excluded_metal``, issue #11794; keyed by
    metal level, so it does not apply to sub-metal roles)."""
    if not references:
        return {}
    indices: dict[CrossLayerRole, int] = dict(enumerate(metal_index))
    indices.update(
        (level.name, layer_index[conductor_key(level)]) for level in deck.sub_metals
    )
    regions: dict[CrossLayerRole, dict[kdb.Net, kdb.Region]] = {}
    for role in parasitics_deck.gate_roles:
        if role not in indices:
            continue
        regions[role] = {}
        for net in references:
            region = l2n.polygons_of_net(net, indices[role])
            owned = None
            if isinstance(role, int):
                owned = excluded_metal.get((net.cluster_id, role))
            regions[role][net] = region if owned is None else region - owned
    return regions


def sheet_r_ohm(
    sheet: float | None, region: kdb.Region, dbu: float, **how: Any
) -> float:
    """``sheet`` ohm/sq times ``region``'s squares, counted as
    :func:`~klayout_tools.extract_fragment_resistance._region_n_squares` takes
    ``how``. ``None`` is a capacitance-only role (issue #12312): no R, and no
    squares counted."""
    return 0.0 if sheet is None else sheet * _region_n_squares(region, dbu, **how)


def role_ports(
    role: str,
    contacts: kdb.Region | None,
    sub_ports: dict[str | int, list[kdb.Region]],
) -> kdb.Region | list[kdb.Region] | None:
    """The resistance ports of a non-metal role: the deck's contacts (which
    reach only poly and diffusion) plus any ``sub_metals`` cuts joining it."""
    if role not in ("diffusion", "poly"):
        return sub_ports.get(role)
    extra = sub_ports.get(role)
    if not extra:
        return contacts
    return extra if contacts is None else [contacts, *extra]


def _build_non_metal_roles(
    deck: ExtractionDeck,
    layer_index: dict[str, int],
    parasitics_deck: ParasiticsDeck,
    *,
    resistance_graph: bool = False,
) -> list[tuple[str, Any, list[int], list[int]]]:
    """``(role name, LayerRC, [include indices], [subtract indices])`` for
    every non-metal role that has both a coefficient set and at least one
    present layer, or poly geometry used for cross-layer coupling. The
    roles are ordered diffusion then poly. The subtract list is empty except for the
    poly role, which removes the transistor gate regions. Metal roles are
    handled separately in :func:`_measure_metal_roles` since they participate
    in the vertical-overlap coupling pass.

    A poly role with a ``poly_capacitance`` model (issue #12312) carries that
    :class:`~klayout_tools.decks.parasitics_poly.PolyCapacitance` in the
    ``LayerRC`` slot; its ``sheet_res_ohm_sq`` is ``None``, meaning no R. A
    deck setting both ``poly`` and ``poly_capacitance`` is refused.

    Every declared MOS flavour's own SD/gate registrations (issue #1111,
    ``layer_index[f"nfet_sd_{flavour}"]`` etc. -- see ``_extract_netlist``'s
    own registration loop) are folded in alongside the default ``nfet_sd``/
    ``pfet_sd``/``nfet_gate``/``pfet_gate`` indices, so a flavoured
    transistor's own diffusion/gate geometry is measured (or excluded from
    the poly role) exactly like an unflavoured one -- neither role would
    otherwise "see" it at all, silently under-measuring a net that happens
    to carry a flavoured device."""
    flavour_sd_indices: list[int] = []
    for flavour in deck.mos_flavours:
        flavour_sd_indices.append(layer_index[f"nfet_sd_{flavour.flavour}"])
        flavour_sd_indices.append(layer_index[f"pfet_sd_{flavour.flavour}"])
    flavour_gate_indices = [layer_index[key] for key in _gate_keys(deck)[2:]]

    # Each tuple's leading `str` is the role name reported in a net's
    # `by_layer[]` breakdown (issue #1701) -- `"diffusion"`/`"poly"`, matching
    # the `ParasiticsDeck` field name the coefficient came from.
    non_metal_roles: list[tuple[str, Any, list[int], list[int]]] = []
    if parasitics_deck.diffusion is not None:
        non_metal_roles.append(
            (
                "diffusion",
                parasitics_deck.diffusion,
                [layer_index["nfet_sd"], layer_index["pfet_sd"], *flavour_sd_indices],
                [],
            )
        )
    poly_rc: Any = parasitics_deck.poly
    if parasitics_deck.poly_capacitance is not None:
        if poly_rc is not None:
            raise ValueError("a parasitics deck sets poly or poly_capacitance")
        poly_rc = parasitics_deck.poly_capacitance
    if poly_rc is not None or "poly" in parasitics_deck.cross_layer_roles:
        # Exclude the transistor gate regions from the poly role (issue #226):
        # gate poly sits over the channel (not the substrate these coefficients
        # describe) and its capacitance is already in the device model, so the
        # nfet/pfet gate shapes are subtracted from the net's poly shapes before
        # measuring. These registrations back the device connectivity too and
        # are left untouched -- only the parasitic measurement subtracts them.
        non_metal_roles.append(
            (
                "poly",
                poly_rc,
                [layer_index["poly"]],
                [
                    *[layer_index[key] for key in _gate_keys(deck)[:2]],
                    *flavour_gate_indices,
                ],
            )
        )
    # Conductor levels below `metals[0]` (issue #11529): a ground role when
    # the file gives them R/C, and measured whenever a coupling row names
    # them -- the role name is the level's own, the token the rows use.
    coupling_roles = parasitics_deck.cross_layer_roles | parasitics_deck.gate_roles
    for rc, level in zip(parasitics_deck.sub_metals, deck.sub_metals, strict=False):
        if rc is not None or level.name in coupling_roles or resistance_graph:
            non_metal_roles.append(
                (level.name, rc, [layer_index[conductor_key(level)]], [])
            )
    return non_metal_roles


def _instance_drawn_mask(
    layout: kdb.Layout, top_cell: kdb.Cell, drawn_layer: tuple[int, int] | None
) -> kdb.Region:
    """The merged union of ``drawn_layer``'s geometry across every instance
    placed (directly or transitively) under ``top_cell`` -- i.e. everything
    *not* drawn directly in ``top_cell`` itself -- for the
    ``--parasitics-top-cell-only`` hierarchy split (issue #1704; see
    ``docs/design/parasitics-hierarchy-attribution-spike.md`` section 3.1).

    Built from the **layout layer index** (``layout.find_layer(*drawn_layer)``),
    never from an ``l2n.register()`` handle -- the latter are
    ``LayoutToNetlist``-internal identifiers meaningful only to
    ``polygons_of_net``, an unrelated integer space from a ``kdb.Layout``
    layer index; mixing the two silently reads a plausible-looking wrong
    layer rather than raising.

    ``min_depth = 1`` on the recursive shape iterator skips the depth-0
    shapes (the ones drawn directly on ``top_cell``), so the result is
    exactly the instance subtree's own geometry, transforms applied --
    deliberately *not* ``all_drawn - own_drawn``: that difference form hands
    any top-cell/instance overlap back to the top cell, the bias the spike
    doc's section 3.3 rejects. ``net_region - instance_drawn`` (this mask)
    charges the overlap to the instance side instead, so a caller who has
    already extracted a sub-block separately can cleanly subtract its
    contribution back out of a composed top-level net's R/C.

    Returns an empty ``Region`` when ``drawn_layer`` is ``None`` or the layer
    carries no shapes anywhere in the stream (``find_layer`` returns
    ``None``) -- in either case any net's geometry on that role is empty too
    (built the same way, via ``_layout.region()``), so the split is a no-op.
    """
    import klayout.db as kdb

    if drawn_layer is None:
        return kdb.Region()
    layer_index = layout.find_layer(*drawn_layer)
    if layer_index is None:
        return kdb.Region()
    it = top_cell.begin_shapes_rec(layer_index)
    it.min_depth = 1
    return kdb.Region(it).merged()


def _build_top_cell_masks(
    deck: ExtractionDeck,
    parasitics_deck: ParasiticsDeck,
    layout: kdb.Layout | None,
    top_cell: kdb.Cell | None,
    non_metal_roles: list[tuple[str, Any, list[int], list[int]]],
) -> tuple[dict[str, kdb.Region], list[kdb.Region | None]]:
    """The ``--parasitics-top-cell-only`` (issue #1704) instance masks: one
    :func:`_instance_drawn_mask` per curated layer, built once per curated
    layer -- not once per net or per instance -- as
    ``{role_name: Region}`` for the non-metal roles and ``[Region | None]``
    per metal level (``None`` for a level with no curated coefficient).

    ``deck`` (not ``parasitics_deck``) is the source of each role's *drawn*
    (layer, datatype) pair; ``layer_index``/`metal_index`` are deliberately
    never consulted here (see ``_instance_drawn_mask``'s docstring)."""
    assert layout is not None and top_cell is not None, (
        "parasitics_top_cell_only requires layout/top_cell"
    )
    non_metal_masks: dict[str, kdb.Region] = {}
    metal_masks: list[kdb.Region | None] = [None] * len(parasitics_deck.metals)
    role_drawn_layer = {"diffusion": deck.active, "poly": deck.poly}
    role_drawn_layer.update({level.name: level.layer for level in deck.sub_metals})
    for role_name, _layer_rc, _indices, _subtract in non_metal_roles:
        non_metal_masks[role_name] = _instance_drawn_mask(
            layout, top_cell, role_drawn_layer.get(role_name)
        )
    for i in range(len(parasitics_deck.metals)):
        if parasitics_deck.metals[i] is None:
            continue
        drawn_layer = deck.metals[i] if i < len(deck.metals) else None
        metal_masks[i] = _instance_drawn_mask(layout, top_cell, drawn_layer)
    return non_metal_masks, metal_masks
