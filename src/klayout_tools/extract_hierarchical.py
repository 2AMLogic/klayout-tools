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

The path is deliberately narrow, and
:func:`~klayout_tools.extract_hierarchical_preflight._validate_hierarchical_request`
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

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from .extract_device_corrections import _apply_device_parameter_corrections
from .extract_hierarchical_layers import LabelRole, prepare_hierarchical_layers
from .extract_label_scope import LABEL_SCOPE_TOP, label_inventory
from .extract_netlist_cleanup import (
    _promote_orphan_named_nets,
    _purge_preserving_named_nets,
)
from .extract_progress import advance, stage
from .extract_top_cell_pins import _reconcile_top_pins

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck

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
            for reference in net.circuit().each_ref():
                _bind_private_net(reference, pin_id)
        parent_net = subcircuit.net_for_pin(pin_id)
        if parent_net is None:
            parent_net = _bind_private_net(subcircuit, pin_id)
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


def _bind_private_net(subcircuit: kdb.SubCircuit, pin_id: int) -> kdb.Net:
    parent_net = subcircuit.circuit().create_net()
    subcircuit.connect_pin(pin_id, parent_net)
    return parent_net


def bind_unbound_pins(netlist: kdb.Netlist) -> int:
    """Give every unbound subcircuit pin a private net of its parent circuit.

    ``Netlist.flatten`` maps a subcircuit's pinned net onto the parent net
    bound to that pin -- and leaves the terminal dangling when no net is.
    The extractor leaves a pin unbound wherever that instance's net reaches
    nothing in the parent, which flat extraction records as a private net of
    that instance, not as no net. Binding each such pin to a fresh parent
    net first makes the flattened netlist the flat one; returns how many
    were bound."""
    bound = 0
    for circuit in netlist.each_circuit():
        pin_ids = [pin.id() for pin in circuit.each_pin()]
        for reference in circuit.each_ref():
            for pin_id in pin_ids:
                if reference.net_for_pin(pin_id) is None:
                    _bind_private_net(reference, pin_id)
                    bound += 1
    return bound


def _drawn_at(top_cell: kdb.Cell, index: int, point: kdb.Point) -> bool:
    """Whether a shape on layer ``index`` under ``top_cell`` covers ``point``."""
    import klayout.db as kdb

    iterator = top_cell.begin_shapes_rec_touching(index, kdb.Box(point, point))
    while not iterator.at_end():
        polygon = iterator.shape().polygon
        if polygon is not None and polygon.transformed(iterator.trans()).inside(point):
            return True
        iterator.next()
    return False


def _label_records(
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    *,
    label_scope: str | None,
    roles: Sequence[LabelRole],
    resolver: OccurrenceResolver,
) -> list[tuple[kdb.Net, str, int, int]]:
    """``(net, text, x, y)`` for every label that names a net.

    Each label is probed at its own position in the top cell's frame -- the
    recursive text iterator composes the instance transforms -- on every
    conductor its label layer is connected to, and lifted to the occurrence
    it sits on. A role counts only where its conductor is drawn under the
    text: ``probe_net`` also answers through the layers connected to the one
    probed, which text connectivity does not. ``label_scope="top"`` reads
    the top cell's own labels only, the same narrowing the flat
    ``_label_texts`` applies.
    """
    import klayout.db as kdb

    records: list[tuple[kdb.Net, str, int, int]] = []
    for label_layer, conductor, region in roles:
        if label_layer is None or conductor is None:
            continue
        index = layout.find_layer(*label_layer)
        drawn = layout.find_layer(*conductor)
        if index is None or drawn is None:
            continue
        texts = (
            kdb.Texts(top_cell.shapes(index))
            if label_scope == LABEL_SCOPE_TOP
            else kdb.Texts(top_cell.begin_shapes_rec(index))
        )
        for text in texts.each():
            point = kdb.Point(text.x, text.y)
            if not _drawn_at(top_cell, drawn, point):
                continue
            net = resolver.probe(region, point)
            if net is not None:
                records.append((net, text.string, text.x, text.y))
    return records


def _reconcile_occurrence_names(
    records: Sequence[tuple[kdb.Net, str, int, int]],
) -> list[tuple[int, str, int, int]]:
    """Give each labelled occurrence the comma-joined name the flat
    extractor would have given it.

    Natively the top circuit's net carries only the top-cell label and a
    leaf net only its own; after flatten the leaf spelling would be lost.
    KLayout joins the labels of one flat net alphabetically with ``,`
    (``aaa,zzz``), which is the order reproduced here.

    Returns the records keyed by ``cluster_id`` in place of the net object:
    the purge later removes and recreates device-free pinned nets, so a net
    object held across it no longer refers to the net it was read from.
    """
    strings: dict[int, set[str]] = {}
    nets: dict[int, kdb.Net] = {}
    for net, text, _, _ in records:
        if text:
            nets[net.cluster_id] = net
            strings.setdefault(net.cluster_id, set()).add(text)
    for cluster_id, names in strings.items():
        joined = ",".join(sorted(names))
        net = nets[cluster_id]
        if net.name != joined:
            net.name = joined
    return [(net.cluster_id, text, x, y) for net, text, x, y in records]


def _occurrence_port_labels(
    enabled: bool,
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    roles: Sequence[LabelRole],
    records: Sequence[tuple[kdb.Net, str, int, int]],
) -> dict[int, set[str]] | None:
    """The top-cell texts among ``records``, which already probed each label."""
    if not enabled:
        return None
    import klayout.db as kdb

    drawn: set[tuple[str, int, int]] = set()
    for label_layer, _, _ in roles:
        if label_layer is None:
            continue
        index = layout.find_layer(*label_layer)
        if index is not None:
            texts = kdb.Texts(top_cell.shapes(index))
            drawn.update((text.string, text.x, text.y) for text in texts.each())
    selected: dict[int, set[str]] = {}
    for net, text, x, y in records:
        if (text, x, y) in drawn:
            selected.setdefault(net.cluster_id, set()).add(text)
    return selected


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
    dotted_renames_out: list[tuple[str, str, str]] | None = None,
    extractor_out: list[kdb.LayoutToNetlist] | None = None,
    capture_port_labels: bool = False,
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
    from .extract import (
        _apply_declared_pins,
        _device_instance_paths,
        _rename_declared_pin_nets,
        _rewrite_dotted_net_names,
    )
    from .extract_dotted_rename_warnings import _dotted_rename_warnings
    from .extract_net_locations import extracted_netlist
    from .extract_port_labels import record_port_labels

    advance("region_preparation")
    l2n, label_roles = prepare_hierarchical_layers(
        layout, top_cell, deck, label_scope=label_scope
    )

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
        roles=label_roles,
        resolver=resolver,
    )
    port_labels = _occurrence_port_labels(
        capture_port_labels, layout, top_cell, label_roles, records
    )
    labelled = _reconcile_occurrence_names(records)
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
    dotted_renames = _rewrite_dotted_net_names(netlist)
    if dotted_renames_out is not None:
        # Issue #2903, as on the flat path: the `(circuit, before, after)`
        # triples, so `--def-net-connections` keys can follow the rename.
        dotted_renames_out.extend(dotted_renames)
    warnings.extend(_dotted_rename_warnings(dotted_renames))
    final_circuit = netlist.circuit_by_name(top_cell.name)
    if port_labels is not None and final_circuit is not None:
        record_port_labels(final_circuit, port_labels, declared_pins)
    net_label_positions: dict[int, list[dict[str, Any]]] = {}
    device_instance_paths: dict[int, list[dict[str, Any]]] = {}
    if final_circuit is not None:
        dbu = layout.dbu
        # Ordered and rounded as the flat path's `_net_label_positions` does.
        for cluster_id, text, x, y in sorted(labelled, key=lambda r: r[1:]):
            # A purged net is no longer in the circuit.
            if final_circuit.net_by_cluster_id(cluster_id) is not None:
                net_label_positions.setdefault(cluster_id, []).append(
                    {
                        "text": text,
                        "x_um": round(x * dbu, 6),
                        "y_um": round(y * dbu, 6),
                    }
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
