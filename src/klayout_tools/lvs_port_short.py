"""Two reference ports drawn on one layout conductor (issue #11759).

``NetlistComparer`` pairs nets by topology. Where no device tells two nets
apart -- a routing-only cell -- a layout that connects two separately declared
reference ports still compares ``match``: the one layout net pairs with one
port's net and the comparer resolves the other on its own. So the labels drawn
on each layout net are read against the reference's ports.

Two halves, because the layout labels can be placed only while the extractor is
alive and the reference ports only once the reference has been prepared:
:func:`stage_port_label_nets` right after extraction (so a retained checkpoint
is published with the answer in it), :func:`port_short_findings` after the
compare.

Two labels count as shorted only when both hold:

* they are drawn directly in the top cell. Extraction is flat, so a sub-cell's
  own port names (``A``, ``Y``) land on whatever parent net touches them
  (issue #9298) and say nothing about the top cell's ports;
* one piece of routing carries both, each on its own label layer. Routing is
  the extractor's effective poly, contact, metals and vias -- what is left once
  device bodies (a resistor, an inductor winding) are cut out. Extraction also
  joins nets no wire joins -- through the deck's synthesized substrate above
  all, so the grounds of separately tapped cells share one net -- which is not
  a drawn short.

Label *texts* are read, never a net's ``|``-joined name: one literal ``A|B``
text is one label.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, NamedTuple

from ._layout import load_layout, resolve_top_cell
from .decks import get_extraction_deck
from .decks.finfet import FinFETExtractionDeck
from .extract_core_connectivity import connect_metal_stack
from .extract_label_scope import top_cell_texts
from .lvs_base import STATUS_INCONCLUSIVE, LvsError
from .lvs_mismatch import _mismatch
from .lvs_net_identity import NULL_NET_IDENTITY, _name_or_none

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck

#: ``(text, x_um, y_um)``, as ``nets[].label_positions_um`` rounds a label.
_LabelKey = tuple[str, float, float]

#: Issue #11759: one layout net carries the drawn labels of two or more
#: separately declared reference ports (always an error; forces ``mismatch``).
CATEGORY_PIN_SHORT = "pin.short"


@dataclass
class LayoutPortLabels:
    """Label evidence from inline extraction, also kept in its checkpoint."""

    shorts: list[dict[str, Any]] = field(default_factory=list)
    # One list of texts per top pin, in SPICE declaration order.
    pin_texts: list[list[str]] | None = None


def _label_key(label: Mapping[str, Any]) -> _LabelKey:
    return label["text"], label["x_um"], label["y_um"]


class _Anchor(NamedTuple):
    """One routing label drawn directly in the top cell."""

    key: _LabelKey
    #: The conductor its label layer names: ``"poly"`` or ``"metal<i>"``.
    role: str
    point: kdb.Point


def _top_routing_labels(
    layout: kdb.Layout, cell: kdb.Cell, deck: ExtractionDeck
) -> list[_Anchor]:
    """The top cell's own routing labels, each with its conductor."""
    import klayout.db as kdb

    layers = [("poly", deck.poly_label)]
    layers += [
        (f"metal{index}", layer)
        for index, layer in enumerate(deck.metal_labels[: len(deck.metals)])
    ]
    anchors = []
    for role, layer in layers:
        for text in top_cell_texts(layout, cell, layer).each():
            x_um = round(text.x * layout.dbu, 6)
            y_um = round(text.y * layout.dbu, 6)
            key = (text.string, x_um, y_um)
            anchors.append(_Anchor(key, role, kdb.Point(text.x, text.y)))
    return anchors


def _conductor(l2n: kdb.LayoutToNetlist, role: str) -> kdb.Region:
    """The region the extractor registered as ``role``; empty if it has none."""
    import klayout.db as kdb

    index = l2n.layer_index(role)
    return kdb.Region() if index is None else l2n.layer_by_index(index)


def _top_pin_texts(
    l2n: kdb.LayoutToNetlist,
    circuit: kdb.Circuit,
    anchors: list[_Anchor],
    deck: ExtractionDeck,
) -> list[list[str]]:
    """Actual top-cell labels on the conductor of each declared layout pin."""
    roles = {a.role for a in anchors}
    layers = {role: _pin_conductor(l2n, role, deck) for role in roles}
    texts: dict[int, set[str]] = {}
    for anchor in anchors:
        region = layers[anchor.role]
        if not region.is_deep():
            continue
        net = l2n.probe_net(region, anchor.point)
        if net is not None:
            texts.setdefault(net.cluster_id, set()).add(anchor.key[0])
    pin_nets = (circuit.net_for_pin(pin.id()) for pin in circuit.each_pin())
    return [sorted(texts.get(net.cluster_id, ())) if net else [] for net in pin_nets]


def _pin_conductor(
    l2n: kdb.LayoutToNetlist, role: str, deck: ExtractionDeck
) -> kdb.Region:
    """FinFET extraction registers gate and one-based metal roles."""
    if not isinstance(deck, FinFETExtractionDeck):
        return _conductor(l2n, role)
    if role == "poly":
        return _conductor(l2n, "gate")
    metal = f"metal{int(role.removeprefix('metal')) + 1}"
    terminals = f"{metal}_terminals"
    return _conductor(
        l2n, terminals if l2n.layer_index(terminals) is not None else metal
    )


def _routing_islands(
    l2n: kdb.LayoutToNetlist,
    cell_name: str,
    dbu: float,
    deck: ExtractionDeck,
    anchors: list[_Anchor],
) -> list[list[_Anchor]]:
    """``anchors`` grouped by the piece of routing each sits on.

    The graph is the extractor ``l2n``'s own effective poly, contact, metal and
    via regions with nothing else joining them (no diffusion, well or
    substrate), so whatever extraction cut out of a conductor stays cut.
    """
    import klayout.db as kdb

    routing = kdb.LayoutToNetlist(cell_name, dbu)

    def register(role: str) -> kdb.Region:
        # A flat copy: the extractor's own region is deep, bound to its layout.
        shapes = kdb.Region(*_conductor(l2n, role).begin_shapes_rec())
        routing.register(shapes, role)
        return shapes

    poly = register("poly")
    contact = register("contact")
    metals = [register(f"metal{i}") for i in range(len(deck.metals))]
    vias = [
        register(f"via{i}") for i in range(min(len(deck.vias), max(len(metals) - 1, 0)))
    ]
    routing.connect(poly)
    routing.connect(contact)
    routing.connect(poly, contact)
    connect_metal_stack(routing, contact, metals, vias, ())
    routing.extract_netlist()

    layers = {"poly": poly, **{f"metal{i}": m for i, m in enumerate(metals)}}
    islands: dict[int, list[_Anchor]] = {}
    for anchor in anchors:
        net = routing.probe_net(layers[anchor.role], anchor.point)
        if net is not None:
            islands.setdefault(net.cluster_id, []).append(anchor)
    return list(islands.values())


def port_label_nets(
    l2n: kdb.LayoutToNetlist,
    circuit: kdb.Circuit,
    label_positions: Mapping[int, list[dict[str, Any]]],
    layout_path: str,
    deck: ExtractionDeck,
    *,
    pin_texts_out: list[list[str]] | None = None,
) -> list[dict[str, Any]]:
    """``[{"net": <name>, "labels": [...]}, ...]``: one entry per piece of
    routing carrying two or more distinct top-cell label strings (without
    regard to case); ``net`` names the extracted net it belongs to and
    ``labels`` holds the first ``{"text", "x_um", "y_um"}`` of each string.

    ``l2n`` is the extractor that built the layout top ``circuit`` and
    ``label_positions`` its drawn labels per ``Net.cluster_id``. The layout is
    read again if pin texts are requested for wire grouping, or when some net
    carries two or more strings. The routing graph is built only when two of
    those strings come from top-cell routing labels.
    """
    candidates = [
        labels
        for net in circuit.each_net()
        if len(_distinct(labels := label_positions.get(net.cluster_id, ()))) > 1
    ]
    if not candidates and pin_texts_out is None:
        return []
    layout = load_layout(layout_path, LvsError)
    cell = resolve_top_cell(layout, circuit.name, LvsError)
    anchors = _top_routing_labels(layout, cell, deck)
    if pin_texts_out is not None:
        pin_texts_out.extend(_top_pin_texts(l2n, circuit, anchors, deck))
    drawn = {anchor.key for anchor in anchors}
    if not any(
        len(_distinct([label for label in labels if _label_key(label) in drawn])) > 1
        for labels in candidates
    ):
        return []

    entries = []
    for island in _routing_islands(l2n, cell.name, layout.dbu, deck, anchors):
        own = _distinct(
            [dict(zip(("text", "x_um", "y_um"), a.key, strict=True)) for a in island]
        )
        if len(own) > 1:
            # Ask the extractor about this label on its own layer: coincident
            # labels on another layer may sit on a different net.
            first = island[0]
            net = l2n.probe_net(_conductor(l2n, first.role), first.point)
            shorted = [own[text] for text in sorted(own)]
            entries.append({"net": _name_or_none(net), "labels": shorted})
    return sorted(entries, key=lambda entry: (str(entry["net"]), str(entry["labels"])))


def stage_port_label_nets(
    extractors: Sequence[kdb.LayoutToNetlist] | None,
    top: str,
    label_positions: Mapping[int, list[dict[str, Any]]],
    layout_path: str,
    engine: str,
    deck_name: str,
    deck_options: Mapping[str, str] | None,
    label_layers: Mapping[str, tuple[int, int] | None] | None,
    *,
    pin_texts_out: list[list[str]] | None = None,
) -> list[dict[str, Any]]:
    """:func:`port_label_nets` as inline extraction runs it: ``[]`` for every
    engine but ``"klayout"``, and without a retained extractor."""
    if engine != "klayout" or not extractors:
        return []
    l2n = extractors[-1]
    circuit = l2n.netlist().circuit_by_name(top)
    if circuit is None:
        return []
    deck = get_extraction_deck(deck_name, deck_options, label_layers)
    return port_label_nets(
        l2n, circuit, label_positions, layout_path, deck, pin_texts_out=pin_texts_out
    )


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
    label_nets: list[dict[str, Any]], reference_circuit: kdb.Circuit, status: str
) -> list[dict[str, Any]]:
    """One :data:`CATEGORY_PIN_SHORT` error per :func:`port_label_nets` entry
    whose labels name pins on two or more distinct nets of
    ``reference_circuit``. Ports the reference itself ties to one net are one
    node there, and a label naming no reference pin is not counted.

    ``status`` is the engine's own verdict. A timed-out compare
    (:data:`~klayout_tools.lvs_base.STATUS_INCONCLUSIVE`) reports the
    ``compare.timeout`` entry alone, so ``[]`` is returned for it."""
    if not label_nets or status == STATUS_INCONCLUSIVE:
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
