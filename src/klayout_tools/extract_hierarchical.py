"""Opt-in hierarchical (deep) sky130 extraction for inline LVS (issue #11418).

The default :func:`~klayout_tools.extract._extract_netlist` flattens every
layer before it reaches KLayout's ``LayoutToNetlist``, so a layout built
from one repeated device-bearing cell pays the native extraction once per
instance. KLayout's extractor can instead take a ``RecursiveShapeIterator``
and derive its layers hierarchically, paying once per cell *definition*.
The measured native saving on the 533 x 533 PMOS array of #11249 is 13.4 s
flat against 2.9 s hierarchical; this module is the production path that
keeps the saving while giving the post-processing the flat netlist it
already consumes.

The path is deliberately narrow, and :func:`_validate_hierarchical_request`
refuses everything outside it with an :class:`~klayout_tools.extract.ExtractError`
naming the field or layer:

* the curated ``sky130`` deck, and only its core MOS and interconnect
  layers (``active``/``poly``/``nwell``/``tap``/``contact``, the
  ``metals``/``vias`` stack and the label layers). A layout drawing a
  resistor, capacitor, bipolar, diode, inductor or MOS-flavour marker, the
  deep-substrate isolation layer, the dummy marker or a reserved
  annotation layer is refused: the flat path models those, this one does
  not, and a silently smaller netlist would be a wrong LVS verdict, not a
  slower one.
* no option that needs a flat ``LayoutToNetlist`` probe (``--def-net-names``,
  ``--def-pins``, ``--pin-source-cells``, ``--top-cell-pins``), parasitics,
  abstract cells, ``--hierarchical-cells`` or a FinFET deck.

**Occurrences.** A hierarchical netlist gives every instance of a cell the
same leaf ``kdb.Net`` object. KLayout's ``probe_net`` returns that leaf net
with the instance path whenever the probed conductor is private to the
cell, so a name written on it -- the way the DEF naming pass writes one --
lands on every occurrence at once. :class:`OccurrenceResolver` lifts each
such probe into a net of its own in the top circuit: the leaf net gets a
pin, and only that one subcircuit instance gets a fresh parent net bound to
it. The lifted net survives :meth:`kdb.Netlist.flatten`, so every
coordinate-based read or write after the lift is per occurrence. Nets that
leave the cell -- shared gate columns, well rows, routed wires -- are
already pinned by the extractor and are returned as the top-circuit net
they belong to, so connections across instance boundaries stay connected.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from .extract_device_corrections import _apply_device_parameter_corrections
from .extract_label_scope import LABEL_SCOPE_TOP, label_inventory
from .extract_progress import advance, stage
from .extract_top_cell_pins import _label_probe_targets, _reconcile_top_pins

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck

#: The decks :func:`extract_hierarchical_netlist` models: those whose core
#: MOS and interconnect derivation this module transcribes. Everything else
#: is refused by name.
HIERARCHICAL_DECKS: frozenset[str] = frozenset({"sky130"})

#: The first ``cluster_id`` assigned to a lifted occurrence net. KLayout
#: numbers its own clusters from 1 and its flattened copies from -1
#: downwards (read back as ``2**64 - n``), so ``2**62`` cannot collide with
#: either, and ``LayoutNetLocations`` still recognises the net as one with
#: a layout cluster rather than the ``0`` "synthesized" sentinel.
LIFTED_CLUSTER_ID_BASE = 2**62

#: Pin names minted for a lift. They vanish with the subcircuit at flatten.
LIFT_PIN_PREFIX = "$klt_occ_"

#: A top-circuit property, ``[circuits, top subcircuits, lifted nets]`` as
#: the native call left them before the flatten -- the evidence that the
#: hierarchy reached KLayout's extraction.
HIERARCHY_PROPERTY = "klt_hierarchical_extraction"


def _core_layers(deck: ExtractionDeck) -> frozenset[tuple[int, int]]:
    """The layers this path derives and connects, from ``deck``."""
    return frozenset(
        (
            deck.active,
            deck.poly,
            deck.nwell,
            deck.tap,
            deck.contact,
            *deck.metals,
            *deck.vias,
            deck.well_label,
            deck.poly_label,
            *deck.metal_labels,
        )
    )


def _unmodelled_markers(deck: ExtractionDeck) -> frozenset[tuple[int, int]]:
    """Every layer whose shapes switch on a flat-path device family or
    classification this path does not transcribe."""
    markers: set[tuple[int, int]] = set()
    families = (
        *deck.resistors,
        *deck.diodes,
        *deck.bipolars,
        *deck.mos_flavours,
        *deck.inductors,
        *deck.mom_capacitors,
    )
    for spec in families:
        marker = getattr(spec, "marker", None)
        if marker is not None:
            markers.add(marker)
    for capacitor in deck.capacitors:
        if capacitor.top_plate is not None:
            markers.add(capacitor.top_plate)
    for optional in (deck.dummy, deck.substrate_isolation, deck.poly_interconnect):
        if optional is not None:
            markers.add(optional)
    return frozenset(markers)


def _drawn_layers(layout: kdb.Layout, top_cell: kdb.Cell) -> set[tuple[int, int]]:
    """The ``(layer, datatype)`` pairs with any shape under ``top_cell``."""
    drawn: set[tuple[int, int]] = set()
    for index in layout.layer_indexes():
        if not top_cell.begin_shapes_rec(index).at_end():
            info = layout.get_info(index)
            drawn.add((info.layer, info.datatype))
    return drawn


def _validate_hierarchical_request(
    deck_name: str,
    deck: ExtractionDeck,
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    *,
    unsupported: Mapping[str, bool],
) -> None:
    """Refuse, by name, every input the hierarchical path does not model.

    ``unsupported`` maps each request field to whether it is active; the
    first active one is named in the error, in the order given.
    """
    from .extract import ExtractError
    from .extract_finfet import is_finfet_deck

    if deck_name not in HIERARCHICAL_DECKS or is_finfet_deck(deck):
        raise ExtractError(
            "layout.hierarchical supports the curated sky130 deck only; "
            f"'{deck_name}' is extracted flat -- omit layout.hierarchical"
        )
    if deck.tap is None or deck.tap_nplus is not None or deck.tap_pplus is not None:
        raise ExtractError(
            "layout.hierarchical requires a deck with a drawn tap layer; "
            f"'{deck_name}' derives its taps, which this path does not model"
        )
    for field, active in unsupported.items():
        if active:
            raise ExtractError(
                f"layout.hierarchical does not support {field}; omit it, or "
                "omit layout.hierarchical to extract flat"
            )
    refused = _unmodelled_markers(deck) - _core_layers(deck)
    hit = sorted(refused & _drawn_layers(layout, top_cell))
    if hit:
        joined = ", ".join(f"{layer}/{datatype}" for layer, datatype in hit)
        raise ExtractError(
            "layout.hierarchical models the sky130 core MOS and interconnect "
            f"layers only, and this layout draws device-recognition geometry "
            f"the flat path models and this path does not: {joined} -- omit "
            "layout.hierarchical to extract these devices flat"
        )


class OccurrenceResolver:
    """Resolve a hierarchical probe to one top-circuit net per occurrence.

    ``lifted`` lists every net this resolver created, in creation order;
    each survives :meth:`kdb.Netlist.flatten` as the flat net of exactly
    that occurrence, so a caller may keep referring to it afterwards. Every
    net returned by :meth:`probe` is a net of the top circuit with a
    ``cluster_id`` that is unique in it, so cluster-keyed consumers can tell
    the occurrences of one leaf net apart.
    """

    def __init__(self, l2n: kdb.LayoutToNetlist, top_circuit: kdb.Circuit) -> None:
        self._l2n = l2n
        self._top_circuit = top_circuit
        self.lifted: list[kdb.Net] = []

    def probe(self, region: Any, point: Any) -> kdb.Net | None:
        """The top-circuit net of the conductor ``region`` draws at
        ``point``, or ``None`` when nothing is there."""
        path: list[kdb.SubCircuit] = []
        net = self._l2n.probe_net(region, point, path)
        if net is None:
            return None
        for subcircuit in reversed(path):
            net = self._in_parent(net, subcircuit)
        # KLayout itself climbs a pinned net to the top even when it is
        # bound to a net synthesized above, which has no cluster id yet.
        return self._number(net)

    def name_at(self, region: Any, point: Any, name: str) -> kdb.Net | None:
        """Name the occurrence under ``point`` ``name``, and only it.

        The occurrence-aware counterpart of writing ``name`` on the net a
        probe returns: the leaf net is shared by every instance, the lifted
        one is not.
        """
        net = self.probe(region, point)
        if net is not None:
            net.name = name
        return net

    def _in_parent(self, net: kdb.Net, subcircuit: kdb.SubCircuit) -> kdb.Net:
        pin_id = self._pin_of(net)
        if pin_id is None:
            pin = net.circuit().create_pin(f"{LIFT_PIN_PREFIX}{net.cluster_id}")
            net.circuit().connect_pin(pin, net)
            pin_id = pin.id()
            bind_unbound_pins(netlist_of(net), pin_id)
        parent_net = subcircuit.net_for_pin(pin_id)
        if parent_net is None:
            parent_net = subcircuit.circuit().create_net()
            subcircuit.connect_pin(pin_id, parent_net)
        return self._number(parent_net)

    def _number(self, net: kdb.Net) -> kdb.Net:
        """Give a synthesized occurrence net its own ``cluster_id``.

        A net created for an unbound pin has no layout cluster (``0``). The
        first probe that reaches it is the one that needs it told apart from
        every other occurrence, so it is numbered and recorded here."""
        if net.cluster_id != 0:
            return net
        net.cluster_id = LIFTED_CLUSTER_ID_BASE + len(self.lifted)
        self.lifted.append(net)
        return net

    @staticmethod
    def _pin_of(net: kdb.Net) -> int | None:
        for reference in net.each_pin():
            return reference.pin().id()
        return None


def _deep_empty(
    l2n: kdb.LayoutToNetlist,
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    fallback: tuple[int, int],
) -> Any:
    """An empty hierarchical layer for ``l2n``.

    Derived from any layer the stream holds under ``top_cell`` (itself minus
    itself), so it is of deep kind like every other input layer -- a device
    terminal must be, and a flat empty ``Region`` is refused. When the top
    cell draws nothing at all, an empty ``fallback`` index is added to the
    layout for the purpose: there is nothing left in that case for the
    extra index to perturb."""
    for index in layout.layer_indexes():
        if not top_cell.begin_shapes_rec(index).at_end():
            seed = l2n.make_polygon_layer(index, f"klt_seed{len(l2n.layer_indexes())}")
            return seed - seed
    seed = l2n.make_polygon_layer(
        layout.layer(*fallback), f"klt_seed{len(l2n.layer_indexes())}"
    )
    return seed - seed


def bind_unbound_pins(netlist: kdb.Netlist, only_pin: int | None = None) -> int:
    """Give every unbound subcircuit pin a private net of its parent circuit.

    ``Netlist.flatten`` maps a subcircuit's pinned net onto the parent net
    bound to that pin -- and leaves the terminal dangling when no net is.
    The extractor leaves a pin unbound wherever that instance's net reaches
    nothing in the parent, which flat extraction records as a private net of
    that instance, not as no net. Binding each such pin to a fresh parent
    net first makes the flattened netlist the flat one; returns how many
    were bound. ``only_pin`` restricts the pass to one pin id of every
    circuit, for the pin a lift has just created."""
    bound = 0
    for circuit in netlist.each_circuit():
        for parent in netlist.each_circuit():
            for subcircuit in parent.each_subcircuit():
                if subcircuit.circuit_ref() != circuit:
                    continue
                for pin in circuit.each_pin():
                    pin_id = pin.id()
                    if only_pin is not None and pin_id != only_pin:
                        continue
                    if subcircuit.net_for_pin(pin_id) is None:
                        subcircuit.connect_pin(pin_id, parent.create_net())
                        bound += 1
    return bound


def netlist_of(net: kdb.Net) -> kdb.Netlist:
    return net.circuit().netlist()


def _label_records(
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    *,
    label_scope: str | None,
    conductors: Mapping[tuple[int, int] | None, Sequence[Any]],
    resolver: OccurrenceResolver,
) -> list[tuple[kdb.Net, str, int, int]]:
    """``(net, text, x, y)`` for every label that names a net.

    Each label is probed at its own position in the top cell's frame -- the
    recursive text iterator composes the instance transforms -- on the
    conductor layers its label layer can name, and lifted to the occurrence
    it sits on. ``label_scope="top"`` reads the top cell's own labels only,
    the same narrowing the flat ``_label_texts`` applies.
    """
    import klayout.db as kdb

    records: list[tuple[kdb.Net, str, int, int]] = []
    for label_layer, probe_regions in conductors.items():
        if label_layer is None:
            continue
        index = layout.find_layer(*label_layer)
        if index is None:
            continue
        texts = (
            kdb.Texts(top_cell.shapes(index))
            if label_scope == LABEL_SCOPE_TOP
            else kdb.Texts(top_cell.begin_shapes_rec(index))
        )
        for text in texts.each():
            point = kdb.Point(text.x, text.y)
            for region in probe_regions:
                net = resolver.probe(region, point)
                if net is not None:
                    records.append((net, text.string, text.x, text.y))
                    break
    return records


def _reconcile_occurrence_names(
    records: Sequence[tuple[kdb.Net, str, int, int]],
) -> None:
    """Give each labelled occurrence the comma-joined name the flat
    extractor would have given it.

    Natively the top circuit's net carries only the top-cell label and a
    leaf net only its own; after flatten the leaf spelling would be lost.
    KLayout joins the labels of one flat net alphabetically with ``,`
    (``aaa,zzz``), which is the order reproduced here.
    """
    strings: dict[int, set[str]] = {}
    nets: dict[int, kdb.Net] = {}
    for net, text, _, _ in records:
        nets[net.cluster_id] = net
        strings.setdefault(net.cluster_id, set()).add(text)
    for cluster_id, names in strings.items():
        joined = ",".join(sorted(names))
        net = nets[cluster_id]
        if net.name != joined:
            net.name = joined


def extract_hierarchical_netlist(
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    deck: ExtractionDeck,
    *,
    deck_name: str,
    apply_resistor_fixed_offset: bool = True,
    label_scope: str | None = None,
    declared_pins: frozenset[str] | None = None,
    rename_declared_pins: bool = False,
    tie_declared_pins: bool = False,
    extractor_out: list[kdb.LayoutToNetlist] | None = None,
) -> tuple[Any, ...]:
    """Hierarchical sky130 extraction, flattened to the flat contract.

    Returns the same 14-tuple :func:`~klayout_tools.extract._extract_netlist`
    does, built from the core MOS and interconnect layers derived on a
    ``RecursiveShapeIterator`` so each cell definition is extracted once.
    Native extraction runs on the hierarchy; :class:`OccurrenceResolver`
    then reconciles every label to its own occurrence, and the netlist is
    flattened so the pin promotion, purge and rename passes below -- the
    same helpers the flat path calls -- see the circuit the flat extractor
    would have produced. ``device_instance_paths`` is read positionally
    off the flat circuit, as before. ``parasitic_nets``, ``dead_metal``,
    ``unmodelled_poly`` and the other diagnostics the flat path computes
    from flat ``Region``s are ``None``/empty here: they are refused as
    options, and the report-only ones are recomputed by the caller from
    the layout.
    """
    import klayout.db as kdb

    from .extract import (
        _apply_declared_pins,
        _device_instance_paths,
        _promote_orphan_named_nets,
        _purge_preserving_named_nets,
        _rename_declared_pin_nets,
        _rewrite_dotted_net_names,
    )
    from .extract_dotted_rename_warnings import _dotted_rename_warnings
    from .extract_net_locations import extracted_netlist

    advance("region_preparation")
    l2n = kdb.LayoutToNetlist(kdb.RecursiveShapeIterator(layout, top_cell, []))

    def polygons(layer: tuple[int, int] | None, name: str) -> Any:
        index = layout.find_layer(*layer) if layer is not None else None
        if index is None or top_cell.begin_shapes_rec(index).at_end():
            # An absent or empty layer is still derived hierarchically: a
            # device terminal must be of deep kind, so a flat empty
            # `Region` cannot stand in for one.
            return _deep_empty(l2n, layout, top_cell, deck.active)
        # The role names are what `conductor_layers` looks registered
        # layers up by, so `LayoutNetLocations` keeps working.
        return l2n.make_polygon_layer(index, name)

    active = polygons(deck.active, "active")
    poly = polygons(deck.poly, "poly")
    nwell = polygons(deck.nwell, "nwell")
    tap = polygons(deck.tap, "tap")
    contact = polygons(deck.contact, "contact")
    metals = [
        polygons(layer, f"metal{index}") for index, layer in enumerate(deck.metals)
    ]
    vias = [polygons(layer, f"via{index}") for index, layer in enumerate(deck.vias)]

    def texts(layer: tuple[int, int] | None, name: str) -> Any:
        index = layout.find_layer(*layer) if layer is not None else None
        if index is None:
            return kdb.Texts()
        if label_scope == LABEL_SCOPE_TOP:
            # Only text drawn directly in the top cell may name a net
            # (issue #9298); a flat collection belongs to that cell alone.
            return kdb.Texts(top_cell.shapes(index))
        return l2n.make_text_layer(index, name)

    well_label = texts(deck.well_label, "well_label")
    poly_label = texts(deck.poly_label, "poly_label")
    metal_labels = [
        texts(layer, f"metal{index}_label")
        for index, layer in enumerate(deck.metal_labels)
    ]

    # The flat path's NMOS-outside-the-well / PMOS-inside-it split.
    nfet_active = active - nwell
    pfet_active = active & nwell
    nfet_gate, pfet_gate = nfet_active & poly, pfet_active & poly
    nfet_sd, pfet_sd = nfet_active - poly, pfet_active - poly
    for name, region in (
        ("nfet_sd", nfet_sd),
        ("nfet_gate", nfet_gate),
        ("pfet_sd", pfet_sd),
        ("pfet_gate", pfet_gate),
    ):
        l2n.register(region, name)
    nfet_body = _deep_empty(l2n, layout, top_cell, deck.active)
    l2n.register(nfet_body, "nfet_body")
    tap_substrate = tap - nwell
    l2n.register(tap_substrate, "tap_substrate")

    l2n.extract_devices(
        kdb.DeviceExtractorMOS4Transistor(deck.nfet_class),
        {"SD": nfet_sd, "G": nfet_gate, "W": nfet_body},
    )
    l2n.extract_devices(
        kdb.DeviceExtractorMOS4Transistor(deck.pfet_class),
        {"SD": pfet_sd, "G": pfet_gate, "W": nwell},
    )

    # The flat path's connectivity, transcribed verbatim.
    l2n.connect(nfet_sd)
    l2n.connect(pfet_sd)
    l2n.connect(nfet_gate)
    l2n.connect(pfet_gate)
    l2n.connect(poly)
    l2n.connect(nfet_gate, poly)
    l2n.connect(pfet_gate, poly)
    l2n.connect(nwell)
    l2n.connect(tap)
    l2n.connect(nwell, tap)
    l2n.connect(tap, contact)
    l2n.connect(nwell, well_label)
    l2n.connect(poly, poly_label)
    l2n.connect(contact)
    l2n.connect(nfet_sd, contact)
    l2n.connect(pfet_sd, contact)
    l2n.connect(poly, contact)
    if metals:
        l2n.connect(contact, metals[0])
        l2n.connect(metals[0])
        l2n.connect(metals[0], metal_labels[0])
        for index in range(len(vias)):
            l2n.connect(metals[index], vias[index])
            l2n.connect(vias[index])
            l2n.connect(vias[index], metals[index + 1])
            l2n.connect(metals[index + 1])
            l2n.connect(metals[index + 1], metal_labels[index + 1])
    l2n.connect_global(nfet_body, deck.substrate_net)
    l2n.connect_global(tap_substrate, deck.substrate_net)

    # Every instance must survive to the flatten, including one whose nets
    # are all private: the flat purge below then judges each net exactly as
    # the flat extractor's purge would have.
    l2n.include_floating_subcircuits = True
    with stage("l2n_extract_netlist", note="no further output until it returns"):
        l2n.extract_netlist()
    netlist = l2n.netlist()
    advance("occurrence_resolution")
    top_circuit = netlist.circuit_by_name(top_cell.name)
    assert top_circuit is not None, (
        "top circuit must exist immediately after l2n.extract_netlist()"
    )
    resolver = OccurrenceResolver(l2n, top_circuit)
    records = _label_records(
        layout,
        top_cell,
        label_scope=label_scope,
        conductors=dict(_label_probe_targets(deck, poly, nwell, tap, metals)),
        resolver=resolver,
    )
    _reconcile_occurrence_names(records)
    # Every other pin the extractor left unbound on some instance too, so no
    # terminal is left dangling by the flatten (see `bind_unbound_pins`).
    bind_unbound_pins(netlist)
    # Left on the top circuit for the report: how much hierarchy the native
    # call saw, and how many private occurrences the resolver lifted.
    top_circuit.set_property(
        HIERARCHY_PROPERTY,
        [
            sum(1 for _ in netlist.each_circuit()),
            sum(1 for _ in top_circuit.each_subcircuit()),
            len(resolver.lifted),
        ],
    )
    netlist.flatten()
    top_circuit = netlist.circuit_by_name(top_cell.name)
    assert top_circuit is not None
    advance("netlist_postprocess")

    warnings = [str(entry.message) for entry in l2n.each_log_entry()]
    _apply_device_parameter_corrections(
        netlist, deck, apply_resistor_fixed_offset=apply_resistor_fixed_offset
    )
    below_top_labels, _all_label_strings, inventory_warnings = label_inventory(
        layout, top_cell, deck, label_scope=label_scope
    )
    warnings.extend(inventory_warnings)
    netlist.make_top_level_pins()
    _promote_orphan_named_nets(netlist)
    demoted = _reconcile_top_pins(
        netlist, top_cell.name, below_top_labels, demote=False
    )
    if demoted:
        joined = ", ".join(demoted)
        warnings.append(
            f"promoted {len(demoted)} net(s) to top-level pins from label(s) "
            f"found only below the top cell (inside instanced sub-cells): "
            f"{joined} -- these are internal nodes once instanced; pass "
            f"top_cell_pins_only (--top-cell-pins) to keep them internal "
            f"(issue #291)"
        )
    if declared_pins is not None:
        _apply_declared_pins(netlist, top_cell.name, declared_pins, warnings)
    final_circuit = netlist.circuit_by_name(top_cell.name)
    if final_circuit is not None and final_circuit.pin_count() == 0:
        warnings.append(
            f"0 top-level pins are promoted on '{top_cell.name}' after "
            "extraction -- `klt lvs` has no net/device anchor to seed "
            "correspondence against a reference netlist and will report a "
            "full mismatch regardless of device-count agreement (issue #1385)"
        )
    _purge_preserving_named_nets(netlist)
    pin_renames, rename_prose = _rename_declared_pin_nets(
        netlist,
        top_cell.name,
        declared_pins,
        None,
        enabled=rename_declared_pins or tie_declared_pins,
        tie=tie_declared_pins,
    )
    warnings.extend(rename_prose)
    warnings.extend(_dotted_rename_warnings(_rewrite_dotted_net_names(netlist)))
    final_circuit = netlist.circuit_by_name(top_cell.name)
    net_label_positions: dict[int, list[dict[str, Any]]] = {}
    device_instance_paths: dict[int, list[dict[str, Any]]] = {}
    if final_circuit is not None:
        dbu = layout.dbu
        for net, text, x, y in records:
            # A purged net keeps its id but is no longer in the circuit.
            if final_circuit.net_by_cluster_id(net.cluster_id) is not None:
                net_label_positions.setdefault(net.cluster_id, []).append(
                    {"text": text, "x_um": x * dbu, "y_um": y * dbu}
                )
        device_instance_paths = _device_instance_paths(top_cell, final_circuit)
    return (
        extracted_netlist(l2n, extractor_out),
        warnings,
        None,
        [],
        0,
        [],
        [],
        [],
        None,
        net_label_positions,
        device_instance_paths,
        None,
        None,
        pin_renames,
    )
