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

Only text drawn directly in the top cell counts. Extraction is flat, so a
sub-cell's own port names (``A``, ``Y``) land on whatever parent net touches
them (issue #9298) and say nothing about the top cell's ports. Label *texts*
are read, never a net's ``|``-joined name: one literal ``A|B`` text is one
label.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from ._layout import load_layout, resolve_top_cell
from .decks import get_extraction_deck
from .extract_label_scope import top_cell_label_anchors
from .lvs_base import LvsError
from .lvs_checkpoint import PORT_LABELS_STATE, record_checkpoint_state
from .lvs_mismatch import _mismatch
from .lvs_net_identity import NULL_NET_IDENTITY, _name_or_none

if TYPE_CHECKING:
    import klayout.db as kdb

    from .lvs_run_options import _LvsRunOptions

#: Issue #11759: one layout net carries the drawn labels of two or more
#: separately declared reference ports (always an error; forces ``mismatch``).
CATEGORY_PIN_SHORT = "pin.short"


def port_label_nets(
    circuit: kdb.Circuit,
    label_positions: Mapping[int, list[dict[str, Any]]],
    layout_path: str,
    layout_spec: Mapping[str, Any],
    opts: _LvsRunOptions,
) -> list[dict[str, Any]]:
    """``[{"net": <name>, "labels": [...]}, ...]`` for each net of the layout
    top ``circuit`` carrying two or more distinct label strings (without
    regard to case) drawn directly in the top cell; ``labels`` holds the first
    ``{"text", "x_um", "y_um"}`` of each string.

    ``label_positions`` is inline extraction's drawn labels per
    ``Net.cluster_id``; a pre-extracted netlist has none, so ``[]``. The
    layout is read again, for the top cell's own texts, only when some net
    carries two or more strings at all.
    """
    candidates = [
        (net, labels)
        for net in circuit.each_net()
        if len(_distinct(labels := label_positions.get(net.cluster_id, ()))) > 1
    ]
    if not candidates:
        return []
    # Not `preflight_layout`: its timed read would add a stage to `timing`.
    layout = load_layout(layout_path, LvsError)
    drawn = top_cell_label_anchors(
        layout,
        resolve_top_cell(layout, layout_spec.get("top"), LvsError),
        get_extraction_deck(layout_spec["deck"], opts.deck_options, opts.label_layers),
    )
    entries = []
    for net, labels in candidates:
        own = _distinct(
            label
            for label in labels
            if (label["text"], label["x_um"], label["y_um"]) in drawn
        )
        if len(own) > 1:
            labels = [own[text] for text in sorted(own)]
            entries.append({"net": _name_or_none(net), "labels": labels})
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
