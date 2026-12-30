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
_TOP_CELL_PIN_NAMES = "klt_top_cell_pin_names"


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


def _top_cell_label_nets(
    l2n: kdb.LayoutToNetlist,
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    deck: ExtractionDeck,
    poly: kdb.Region,
    nwell: kdb.Region,
    tap: kdb.Region,
    metals: list[kdb.Region],
) -> dict[int, set[str]]:
    """Map ``cluster_id`` -> top-cell text strings drawn directly in ``top_cell``."""
    return probe_top_cell_labels(
        l2n, layout, top_cell, _label_probe_targets(deck, poly, nwell, tap, metals)
    )


def probe_top_cell_labels(
    l2n: kdb.LayoutToNetlist,
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    targets: Iterable[tuple[tuple[int, int] | None, list[kdb.Region]]],
) -> dict[int, set[str]]:
    """Resolve literal top-cell texts on the extractor's own conductors."""
    import klayout.db as kdb

    nets: dict[int, set[str]] = {}
    for layer_pair, probe_regions in targets:
        if layer_pair is None:
            continue
        layer_index = layout.find_layer(*layer_pair)
        if layer_index is None:
            continue
        for text in kdb.Texts(top_cell.shapes(layer_index)).each():
            for region in probe_regions:
                net = l2n.probe_net(region, kdb.Point(text.x, text.y))
                if net is not None:
                    nets.setdefault(net.cluster_id, set()).add(text.string)
    return nets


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
    """
    return set(
        _top_cell_label_nets(l2n, layout, top_cell, deck, poly, nwell, tap, metals)
    )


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


def _top_pin_name_map(circuit: kdb.Circuit) -> dict[int, str]:
    raw = circuit.property(_TOP_CELL_PIN_NAMES)
    if not raw:
        return {}
    return {int(pair[0]): str(pair[1]) for pair in raw}


def _top_pin_aliases(
    circuit: kdb.Circuit, below_top_ids: set[int]
) -> dict[int, tuple[kdb.Net, str]]:
    top_names = _top_pin_name_map(circuit)
    if not top_names:
        return {}
    non_below_top_internal = {
        net.expanded_name().casefold()
        for net in circuit.each_net()
        if not net.pin_count() and net.cluster_id not in below_top_ids
    }
    renames: dict[int, tuple[kdb.Net, str]] = {}
    for net in circuit.each_net():
        if not net.pin_count() or net.cluster_id not in top_names:
            continue
        target = top_names[net.cluster_id]
        if target.casefold() in non_below_top_internal:
            continue
        if net.name != target:
            renames[net.cluster_id] = (net, target)
    return renames


def _spice_aliases(
    circuit: kdb.Circuit,
    below_top_ids: set[int],
    *,
    all_duplicates: bool,
    reserved_ports: Set[str],
    top_pin_names: bool = False,
) -> Iterator[tuple[kdb.Net, str]]:
    """Reserve port names before assigning disambiguated internal SPICE nodes."""
    pin_renames = _top_pin_aliases(circuit, below_top_ids) if top_pin_names else {}
    pinned = {
        (
            pin_renames[net.cluster_id][1]
            if net.cluster_id in pin_renames
            else net.name
        ).casefold()
        for net in circuit.each_net()
        if net.pin_count()
    }
    used = {
        (
            pin_renames[net.cluster_id][1]
            if net.cluster_id in pin_renames
            else net.expanded_name()
        ).casefold()
        for net in circuit.each_net()
    }
    used.update(name.casefold() for name in reserved_ports)
    for net, target in pin_renames.values():
        yield net, target
    seen: set[str] = set()
    next_suffix: dict[str, int] = {}
    for net in circuit.each_net():
        if net.cluster_id in pin_renames:
            seen.add(pin_renames[net.cluster_id][1])
            continue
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
    top_pin_names: bool = False,
) -> list[tuple[kdb.Net, str]]:
    """Give ports priority over below-top islands in every circuit. For a safe
    deck, also explicitly name every duplicate so its physical net and deck
    spelling can be associated in the report."""
    aliases: list[tuple[kdb.Net, str]] = []
    for circuit in netlist.each_circuit():
        ids = circuit.property(_BELOW_TOP_IDS)
        has_top_names = top_pin_names and bool(circuit.property(_TOP_CELL_PIN_NAMES))
        if ids or all_duplicates or has_top_names:
            aliases.extend(
                _spice_aliases(
                    circuit,
                    set(ids or ()),
                    all_duplicates=all_duplicates,
                    reserved_ports=reserved_ports,
                    top_pin_names=top_pin_names,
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
    netlist: kdb.Netlist,
    *,
    aliases: list[tuple[kdb.Net, str]] | None = None,
    top_pin_names: bool = False,
) -> Iterator[None]:
    """Apply the selected aliases only while serializing the netlist."""
    if aliases is None:
        aliases = spice_net_aliases(netlist, top_pin_names=top_pin_names)
    originals = [(net, net.name) for net, _ in aliases]
    try:
        for net, alias in aliases:
            net.name = alias
        yield
    finally:
        for net, name in originals:
            net.name = name


def _record_top_cell_pin_names(
    circuit: kdb.Circuit | None, top_labels_by_id: dict[int, set[str]]
) -> None:
    if circuit is None or not top_labels_by_id:
        return
    pairs: list[list[object]] = []
    seen_ids: set[int] = set()
    for pin in circuit.each_pin():
        net = circuit.net_for_pin(pin.id())
        if net is None or net.cluster_id in seen_ids:
            continue
        labels = top_labels_by_id.get(net.cluster_id)
        if labels and len(labels) == 1:
            (label,) = labels
            if net.name != label:
                pairs.append([net.cluster_id, label])
                seen_ids.add(net.cluster_id)
    if pairs:
        circuit.set_property(_TOP_CELL_PIN_NAMES, pairs)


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
    top_labels_by_id: dict[int, set[str]] = {}
    if demote and not top_cell.is_leaf() and label_strings:
        top_labels_by_id = _top_cell_label_nets(
            l2n, layout, top_cell, deck, poly, nwell, tap, metals
        )
        below_top_ids = _below_top_only_net_ids(
            netlist.circuit_by_name(top_cell.name),
            set(top_labels_by_id),
            label_strings,
            l2n,
            label_indexes,
            substrate_taps,
        )
    affected = _reconcile_top_pins(
        netlist,
        top_cell.name,
        below_top_labels,
        demote=demote,
        unresolved=unresolved,
        below_top_ids=below_top_ids,
    )
    if demote and top_labels_by_id:
        _record_top_cell_pin_names(
            netlist.circuit_by_name(top_cell.name), top_labels_by_id
        )
    return affected
