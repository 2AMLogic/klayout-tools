"""Two reference ports drawn on one layout conductor (issue #11759).

``NetlistComparer`` pairs nets by topology. Where no device tells two nets
apart -- a routing-only cell -- a layout that connects two separately declared
reference ports still compares ``match``: the one layout net pairs with one
port's net and the comparer resolves the other on its own. So the labels drawn
on each layout net are read against the reference's ports.

Two halves, because the layout labels exist only right after extraction and
the reference ports only once the reference has been prepared:
:func:`stage_port_label_nets` in the layout stage, :func:`port_short_findings`
after the compare.

Two labels count as shorted only when both hold:

* they are drawn directly in the top cell. Extraction is flat, so a sub-cell's
  own port names (``A``, ``Y``) land on whatever parent net touches them
  (issue #9298) and say nothing about the top cell's ports;
* one piece of drawn routing carries both. Extraction also joins nets no wire
  joins -- through the deck's synthesized substrate above all, so the grounds
  of separately tapped cells share one net -- which is not a drawn short.

Label *texts* are read, never a net's ``|``-joined name: one literal ``A|B``
text is one label.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from ._layout import load_layout, region, resolve_top_cell
from .decks import get_extraction_deck
from .extract_core_connectivity import connect_metal_stack
from .extract_label_scope import top_cell_texts
from .lvs_base import LvsError
from .lvs_checkpoint import PORT_LABELS_STATE, record_checkpoint_state
from .lvs_mismatch import _mismatch
from .lvs_net_identity import NULL_NET_IDENTITY, _name_or_none

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck
    from .lvs_run_options import _LvsRunOptions

#: ``(text, x_um, y_um)``, as ``nets[].label_positions_um`` rounds a label.
_LabelKey = tuple[str, float, float]

#: Issue #11759: one layout net carries the drawn labels of two or more
#: separately declared reference ports (always an error; forces ``mismatch``).
CATEGORY_PIN_SHORT = "pin.short"


def _label_key(label: Mapping[str, Any]) -> _LabelKey:
    return label["text"], label["x_um"], label["y_um"]


def _top_routing_labels(
    layout: kdb.Layout, cell: kdb.Cell, deck: ExtractionDeck
) -> dict[_LabelKey, list[tuple[int, kdb.Point]]]:
    """Index top-cell label anchors by report key, with their routing layer
    index (poly first, then metals) and original database coordinates."""
    import klayout.db as kdb

    anchors: dict[_LabelKey, list[tuple[int, kdb.Point]]] = {}
    label_layers = (deck.poly_label, *deck.metal_labels[: len(deck.metals)])
    for index, layer in enumerate(label_layers):
        for text in top_cell_texts(layout, cell, layer).each():
            x_um = round(text.x * layout.dbu, 6)
            y_um = round(text.y * layout.dbu, 6)
            anchors.setdefault((text.string, x_um, y_um), []).append(
                (index, kdb.Point(text.x, text.y))
            )
    return anchors


def _drawn_label_islands(
    layout: kdb.Layout,
    cell: kdb.Cell,
    deck: ExtractionDeck,
    anchors: Mapping[_LabelKey, list[tuple[int, kdb.Point]]],
) -> dict[_LabelKey, set[int]]:
    """The routing islands under the given top-cell label anchors.

    An island is one piece of drawn routing: ``deck``'s poly, contact, metals
    and vias, read straight off the layout, with nothing else joining them (no
    diffusion, well or substrate).
    """
    import klayout.db as kdb

    l2n = kdb.LayoutToNetlist(cell.name, layout.dbu)

    def register_conductor(pair: tuple[int, int], name: str) -> kdb.Region:
        shapes = region(layout, cell, pair)
        l2n.register(shapes, name)
        return shapes

    poly = register_conductor(deck.poly, "poly")
    contact = register_conductor(deck.contact, "contact")
    metals = [
        register_conductor(pair, f"metal{i}") for i, pair in enumerate(deck.metals)
    ]
    vias = [
        register_conductor(pair, f"via{i}")
        for i, pair in enumerate(deck.vias[: max(len(metals) - 1, 0)])
    ]
    l2n.connect(poly)
    l2n.connect(contact)
    l2n.connect(poly, contact)
    connect_metal_stack(l2n, contact, metals, vias, ())
    l2n.extract_netlist()

    routing_layers = (poly, *metals)
    islands: dict[_LabelKey, set[int]] = {}
    for key, locations in anchors.items():
        for index, point in locations:
            net = l2n.probe_net(routing_layers[index], point)
            if net is not None:
                islands.setdefault(key, set()).add(net.cluster_id)
    return islands


def port_label_nets(
    circuit: kdb.Circuit,
    label_positions: Mapping[int, list[dict[str, Any]]],
    layout_path: str,
    layout_spec: Mapping[str, Any],
    opts: _LvsRunOptions,
) -> list[dict[str, Any]]:
    """``[{"net": <name>, "labels": [...]}, ...]``: for each net of the layout
    top ``circuit``, each drawn routing island carrying two or more distinct
    top-cell label strings (without regard to case); ``labels`` holds the
    first ``{"text", "x_um", "y_um"}`` of each string.

    ``label_positions`` is inline extraction's drawn labels per
    ``Net.cluster_id``; a pre-extracted netlist has none, so ``[]``. The
    layout is read again only when some net carries two or more strings.
    Building the routing graph also requires that at least two of those
    strings on one net come from top-cell routing labels.
    """
    candidates = [
        (net, labels)
        for net in circuit.each_net()
        if len(_distinct(labels := label_positions.get(net.cluster_id, ()))) > 1
    ]
    if not candidates:
        return []
    layout = load_layout(layout_path, LvsError)
    cell = resolve_top_cell(layout, layout_spec.get("top"), LvsError)
    deck = get_extraction_deck(
        layout_spec["deck"], opts.deck_options, opts.label_layers
    )
    anchors = _top_routing_labels(layout, cell, deck)
    top_candidates = []
    for net, labels in candidates:
        drawn = [label for label in labels if _label_key(label) in anchors]
        if len(_distinct(drawn)) > 1:
            top_candidates.append((net, drawn))
    if not top_candidates:
        return []

    islands = _drawn_label_islands(layout, cell, deck, anchors)
    entries = []
    for net, labels in top_candidates:
        groups: dict[int, list[dict[str, Any]]] = {}
        for label in labels:
            for island in islands.get(_label_key(label), ()):
                groups.setdefault(island, []).append(label)
        for group in groups.values():
            own = _distinct(group)
            if len(own) > 1:
                shorted = [own[text] for text in sorted(own)]
                entries.append({"net": _name_or_none(net), "labels": shorted})
    return sorted(entries, key=lambda entry: (entry["net"], str(entry["labels"])))


def stage_port_label_nets(
    circuit: kdb.Circuit,
    label_positions: Mapping[int, list[dict[str, Any]]],
    layout_path: str,
    layout_spec: Mapping[str, Any],
    opts: _LvsRunOptions,
    checkpoint: Mapping[str, Any],
    netlist_path: str | None,
) -> list[dict[str, Any]]:
    """:func:`port_label_nets` as the layout stage runs it, ``[]`` for every
    engine but ``"klayout"``. A resumed netlist carries no drawn label, so its
    ``checkpoint`` answers; a run that retains one (``netlist_path``) records
    the answer in that netlist's checkpoint."""
    if opts.engine != "klayout":
        return []
    if checkpoint.get("resumed"):
        return checkpoint["record"]["state"][PORT_LABELS_STATE]
    entries = port_label_nets(circuit, label_positions, layout_path, layout_spec, opts)
    if netlist_path is not None:
        record_checkpoint_state(netlist_path, PORT_LABELS_STATE, entries)
    return entries


def _distinct(labels: Any) -> dict[str, dict[str, Any]]:
    """``{upper-cased text: the first label entry carrying it}``."""
    distinct: dict[str, dict[str, Any]] = {}
    for label in labels:
        distinct.setdefault(label["text"].upper(), label)
    return distinct


def _reference_ports(circuit: kdb.Circuit) -> dict[str, tuple[str, int]]:
    """``{upper-cased pin name: (pin name, index of the pin's net)}`` for the
    named pins of ``circuit``. Grouped by walking each net's own pins: two
    KLayout wrappers of one net do not compare equal."""
    ports: dict[str, tuple[str, int]] = {}
    for index, net in enumerate(circuit.each_net()):
        for ref in net.each_pin():
            name = ref.pin().name()
            if name:
                ports[name.upper()] = (name, index)
    return ports


def port_short_findings(
    label_nets: list[dict[str, Any]], reference_circuit: kdb.Circuit
) -> list[dict[str, Any]]:
    """One :data:`CATEGORY_PIN_SHORT` error per :func:`port_label_nets` entry
    whose labels name pins on two or more distinct nets of
    ``reference_circuit``. Ports the reference itself ties to one net are one
    node there, and a label naming no reference pin is not counted."""
    if not label_nets:
        return []
    ports = _reference_ports(reference_circuit)
    findings = []
    for entry in label_nets:
        labels = [label for label in entry["labels"] if label["text"].upper() in ports]
        named = [ports[label["text"].upper()] for label in labels]
        if len({index for _, index in named}) < 2:
            continue
        names = sorted(name for name, _ in named)
        listing = ", ".join(f"'{name}'" for name in names)
        findings.append(
            _mismatch(
                CATEGORY_PIN_SHORT,
                "error",
                f"layout net '{entry['net']}' shorts reference ports {listing}: "
                "their labels are drawn in the top cell on one conductor, while "
                f"reference circuit '{reference_circuit.name}' declares them on "
                "separate nets",
                "layout",
                net={"layout": entry["net"], "reference": None, **NULL_NET_IDENTITY},
                details={"ports": names, "labels": labels},
            )
        )
    return findings
