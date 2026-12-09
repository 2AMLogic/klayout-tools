"""Determine which named nets are ports after flat extraction.

Explicit pin lists select by name. Top-cell-only promotion selects by the
physical location of each net's labels. A shared label such as vdd can name
both a port and several internal nets.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence, Set
from contextlib import contextmanager
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck


_BELOW_TOP_IDS = "klt_below_top_pin_clusters"


def _label_probe_targets(
    deck: ExtractionDeck,
    poly: kdb.Region,
    nwell: kdb.Region,
    tap: kdb.Region,
    metals: list[kdb.Region],
) -> list[tuple[tuple[int, int] | None, list[kdb.Region]]]:
    """Each of ``deck``'s own label layers paired with the conductor
    region(s) a text drawn on it can name -- ``nwell``/``tap`` for
    ``well_label``, ``poly`` for ``poly_label``, ``metals[i]`` for
    ``metal_labels[i]``. The input to every ``LayoutToNetlist.probe_net``
    label probe in :mod:`klayout_tools.extract` and this module
    (:func:`_top_cell_label_net_ids`, ``_pin_source_cell_net_names``,
    ``_unpromoted_def_pin_geometry``), so they cannot drift apart."""
    return [
        (deck.well_label, [nwell, tap]),
        (deck.poly_label, [poly]),
    ] + [
        (layer, [metals[index]])
        for index, layer in enumerate(deck.metal_labels)
        if index < len(metals)
    ]


def _label_layer_strings(
    layout: kdb.Layout,
    cell: kdb.Cell,
    layers: list[tuple[int, int] | None],
    *,
    recursive: bool,
) -> set[str]:
    """The set of text strings on ``layers`` under ``cell`` (issue #291).

    ``recursive=False`` reads only shapes drawn *directly* in ``cell``
    (``cell.shapes``); ``recursive=True`` reads the whole sub-tree
    (``begin_shapes_rec``, the same flatten :func:`_texts` uses). The
    difference -- strings that appear recursively but not directly in the top
    cell -- is exactly the set of labels that live below an instance boundary,
    i.e. sub-cell port names that are internal nodes once instanced.

    ``None`` layers (a deck that declares no such label layer) and layers
    absent from the stream contribute nothing.
    """
    import klayout.db as kdb

    strings: set[str] = set()
    for layer in layers:
        if layer is None:
            continue
        layer_index = layout.find_layer(*layer)
        if layer_index is None:
            continue
        shapes = (
            cell.begin_shapes_rec(layer_index)
            if recursive
            else cell.shapes(layer_index)
        )
        for text in kdb.Texts(shapes).each():
            strings.add(text.string)
    return strings


def _top_cell_label_net_ids(
    l2n: kdb.LayoutToNetlist,
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    deck: ExtractionDeck,
    poly: kdb.Region,
    nwell: kdb.Region,
    tap: kdb.Region,
    metals: list[kdb.Region],
) -> set[int]:
    """``cluster_id`` of every net a label drawn *directly* in ``top_cell``
    sits on (issue #8236) -- the positional counterpart of
    ``_label_layer_strings(recursive=False)``.

    Each text on ``deck``'s own label layers in ``top_cell.shapes`` is
    probed at its own origin (``LayoutToNetlist.probe_net`` on the label
    layer's conductor region(s), the pairing :func:`_label_probe_targets`
    gives every other label probe) -- the rule KLayout itself applies when
    it turns a text into a net name, so a label whose origin lies off every
    conductor names nothing here either. Every conductor's net at the origin
    is recorded (a well label can sit on both ``nwell`` and ``tap``): erring
    towards "labelled in the top cell" can only keep a pin that is promoted
    today, never drop one.

    A net whose id is in the result carries a top-cell label of its own and
    is never demoted by identity, whatever other nets are called.
    """
    import klayout.db as kdb

    net_ids: set[int] = set()
    for layer_pair, probe_regions in _label_probe_targets(
        deck, poly, nwell, tap, metals
    ):
        if layer_pair is None:
            continue
        layer_index = layout.find_layer(*layer_pair)
        if layer_index is None:
            continue
        for text in kdb.Texts(top_cell.shapes(layer_index)).each():
            for region in probe_regions:
                net = l2n.probe_net(region, kdb.Point(text.x, text.y))
                if net is not None:
                    net_ids.add(net.cluster_id)
    return net_ids


def _below_top_only_net_ids(
    circuit: kdb.Circuit | None,
    top_label_net_ids: set[int],
    label_strings: Set[str],
    l2n: kdb.LayoutToNetlist,
    label_indexes: Sequence[int],
    substrate_taps: dict[str, int],
) -> frozenset[int]:
    """Select only nets whose own drawn labels supply all parts of their name."""
    if circuit is None:
        return frozenset()
    ids: set[int] = set()
    for net in circuit.each_net():
        if not net.name or not net.cluster_id or net.cluster_id in top_label_net_ids:
            continue
        names = set(net.name.split(","))
        if not names <= label_strings:
            continue
        # A real substrate tie may itself carry the global name as a label.
        if any(
            not l2n.polygons_of_net(net, substrate_taps[name], False).is_empty()
            for name in names.intersection(substrate_taps)
        ):
            continue
        drawn = {
            text.string
            for index in label_indexes
            for text in l2n.texts_of_net(net, index, False).each()
        }
        if names <= drawn:
            ids.add(net.cluster_id)
    return frozenset(ids)


def _reconcile_top_pins(
    netlist: kdb.Netlist,
    top_name: str,
    below_top_labels: set[str],
    *,
    demote: bool,
    unresolved: Sequence[kdb.Net] = (),
    below_top_ids: frozenset[int] | None = None,
) -> list[str]:
    """Remove the selected pins and return their unique names for diagnostics.

    Explicit pin filters supply names. Top-cell-only promotion supplies
    cluster IDs so an internal net can share a name with a port. Abstract
    instance pins in unresolved are removed by object identity.
    """
    if demote:
        for net in unresolved:
            _remove_pins(net.circuit(), [net])
    circuit = netlist.circuit_by_name(top_name)
    if circuit is None or not (below_top_labels or below_top_ids):
        return []

    affected: set[str] = set()
    demoted: list[kdb.Net] = []
    for pin in circuit.each_pin():
        net = circuit.net_for_pin(pin.id())
        if net is None:
            continue
        name = net.name
        selected = (
            name in below_top_labels
            if below_top_ids is None
            else net.cluster_id in below_top_ids
        )
        if name and selected:
            affected.add(name)
            if demote:
                demoted.append(net)

    _remove_pins(circuit, demoted)
    if below_top_ids and demote:
        circuit.set_property(_BELOW_TOP_IDS, sorted(below_top_ids))
    return sorted(affected)


def _remove_pins(circuit: kdb.Circuit, nets: Iterable[kdb.Net]) -> None:
    """Remove from ``circuit`` every pin each of ``nets`` carries."""
    for net in nets:
        for pin_id in [ref.pin().id() for ref in net.each_pin()]:
            circuit.remove_pin(pin_id)


def _spice_aliases(
    circuit: kdb.Circuit,
    below_top_ids: set[int],
    *,
    all_duplicates: bool,
    reserved_ports: Set[str],
) -> Iterator[tuple[kdb.Net, str]]:
    """Reserve port names before assigning disambiguated internal SPICE nodes."""
    pinned = {net.name.casefold() for net in circuit.each_net() if net.pin_count()}
    used = {net.expanded_name().casefold() for net in circuit.each_net()}
    used.update(name.casefold() for name in reserved_ports)
    seen: set[str] = set()
    next_suffix: dict[str, int] = {}
    for net in circuit.each_net():
        name = net.expanded_name()
        key = name.casefold()
        shadows_port = (
            net.cluster_id in below_top_ids and not net.pin_count() and key in pinned
        )
        if not shadows_port and not (all_duplicates and name in seen):
            seen.add(name)
            continue
        suffix = next_suffix.get(key, 1)
        while f"{key}${suffix}" in used:
            suffix += 1
        next_suffix[key] = suffix + 1
        alias = f"{name}${suffix}"
        used.add(alias.casefold())
        yield net, alias


def spice_net_aliases(
    netlist: kdb.Netlist,
    *,
    all_duplicates: bool = False,
    reserved_ports: Set[str] = frozenset(),
) -> list[tuple[kdb.Net, str]]:
    """Give ports priority over below-top islands in every circuit. For a safe
    deck, also explicitly name every duplicate so its physical net and deck
    spelling can be associated in the report."""
    aliases: list[tuple[kdb.Net, str]] = []
    for circuit in netlist.each_circuit():
        ids = circuit.property(_BELOW_TOP_IDS)
        if ids or all_duplicates:
            aliases.extend(
                _spice_aliases(
                    circuit,
                    set(ids or ()),
                    all_duplicates=all_duplicates,
                    reserved_ports=reserved_ports,
                )
            )
    return aliases


def circuit_spice_aliases(
    circuit: kdb.Circuit, *, all_duplicates: bool = False
) -> dict[int, str]:
    """``{Net.cluster_id: alias}`` for the nets of ``circuit`` that
    :func:`spice_net_aliases` renames while the deck is serialized (issue
    #9557): the nets of this one circuit, read from the production rule, so
    the leg nets a parasitic pass is about to mint can be named after the node
    the deck gives their net. ``all_duplicates`` is ``--safe-spice-names``.
    The ports ``--tie-declared-pins`` appends are not known this early, so a
    tied port is not reserved against the alias suffixes here."""
    ids = circuit.property(_BELOW_TOP_IDS)
    return {
        net.cluster_id: alias
        for net, alias in _spice_aliases(
            circuit,
            set(ids or ()),
            all_duplicates=all_duplicates,
            reserved_ports=frozenset(),
        )
    }


@contextmanager
def spice_port_names(
    netlist: kdb.Netlist, *, aliases: list[tuple[kdb.Net, str]] | None = None
) -> Iterator[None]:
    """Apply the selected aliases only while serializing the netlist."""
    if aliases is None:
        aliases = spice_net_aliases(netlist)
    originals = [(net, net.name) for net, _ in aliases]
    try:
        for net, alias in aliases:
            net.name = alias
        yield
    finally:
        for net, name in originals:
            net.name = name


def _reconcile_below_top_pins(
    netlist: kdb.Netlist,
    top_cell: kdb.Cell,
    below_top_labels: set[str],
    label_strings: Set[str],
    label_indexes: Sequence[int],
    substrate_taps: dict[str, int],
    *,
    demote: bool,
    unresolved: Sequence[kdb.Net],
    l2n: kdb.LayoutToNetlist,
    layout: kdb.Layout,
    deck: ExtractionDeck,
    poly: kdb.Region,
    nwell: kdb.Region,
    tap: kdb.Region,
    metals: list[kdb.Region],
) -> list[str]:
    """Reconcile top-cell pins or report the legacy below-top warning.

    The reporting-only path uses the historical string difference. Pin
    demotion inspects the labels attached to each physical net.
    """
    below_top_ids = None
    if demote and not top_cell.is_leaf() and label_strings:
        top_ids = _top_cell_label_net_ids(
            l2n, layout, top_cell, deck, poly, nwell, tap, metals
        )
        below_top_ids = _below_top_only_net_ids(
            netlist.circuit_by_name(top_cell.name),
            top_ids,
            label_strings,
            l2n,
            label_indexes,
            substrate_taps,
        )
    return _reconcile_top_pins(
        netlist,
        top_cell.name,
        below_top_labels,
        demote=demote,
        unresolved=unresolved,
        below_top_ids=below_top_ids,
    )
