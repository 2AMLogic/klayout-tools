"""Opt-in FinFET bulk policy for ``klt lvs`` (``options.finfet_bulk``).

ASAP7 standard cells draw no taps while the reference CDL ties NMOS bulk to
``VSS`` and PMOS bulk to ``VDD``. Rather than drawing taps, a caller may
*assert* the tie (e.g. ``{"nmos": "VSS", "pmos": "VDD"}``): per polarity, the
bulk terminals of every device must already sit on exactly one net, which is
joined with the single named layout net. The policy is a caller assertion,
never geometry read from the layout, so every tie is disclosed as a warning
(a ``"match"`` reached under it is never silent) and any ambiguity -- several
same-named target nets, bulk terminals spread over several nets -- is a
request error rather than a silent tie.

Moved out of :mod:`klayout_tools.lvs_finfet` (issue #8801), which re-exports
every public name here; a sibling of ``lvs_finfet_flatten`` and
``lvs_finfet_power`` under the same ``lvs_finfet_<concern>`` convention.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from .decks import FinFETExtractionDeck, get_extraction_deck
from .lvs_base import LvsError

if TYPE_CHECKING:
    import klayout.db as kdb

#: Polarity keys in the request, independent of the process's device names.
BULK_POLARITIES = ("nmos", "pmos")


def parse_finfet_bulk(options: Mapping[str, Any]) -> dict[str, str] | None:
    """``options.finfet_bulk`` -> ``{"nmos": <layout net>, "pmos": <layout
    net>}`` (either key optional) or ``None`` when omitted/``null``."""
    value = options.get("finfet_bulk")
    if value is None:
        return None
    if (
        not isinstance(value, dict)
        or not value
        or any(key not in BULK_POLARITIES for key in value)
        or any(not isinstance(name, str) or not name.strip() for name in value.values())
    ):
        raise LvsError(
            "options.finfet_bulk must be a non-empty JSON object mapping "
            f"{' and/or '.join(repr(p) for p in BULK_POLARITIES)} to the "
            "layout net name the device bulk is asserted to sit on, e.g. "
            '{"nmos": "VSS", "pmos": "VDD"}'
        )
    return {key: value[key].strip() for key in BULK_POLARITIES if key in value}


def apply_finfet_bulk(
    circuit: kdb.Circuit,
    spec: Mapping[str, str] | None,
    *,
    classes: Mapping[str, set[str]] | None = None,
) -> list[dict[str, Any]]:
    """Apply ``options.finfet_bulk`` to the *layout* circuit and return one
    disclosure record per requested polarity.

    Per polarity, the bulk terminals of the selected classes must land on
    exactly one net (the synthesized
    substrate or drawn well); that net is joined with the single net the
    caller named. Absent or ambiguous (several same-named) target nets, and
    bulk terminals spread over several nets, are request errors -- never a
    silent tie. Geometry is untouched; only the comparison netlist changes.
    """
    records: list[dict[str, Any]] = []
    if not spec:
        return records
    available = sorted({net.name for net in circuit.each_net() if net.name})
    for polarity, target_name in spec.items():
        names = classes[polarity] if classes is not None else None
        records.append(_tie_polarity(circuit, polarity, target_name, available, names))
    return records


def _tie_polarity(
    circuit: kdb.Circuit,
    polarity: str,
    target_name: str,
    available: list[str],
    classes: set[str] | None,
) -> dict[str, Any]:
    """One polarity's disclosure record: ``no_devices`` when the circuit has
    none, else the single bulk net joined onto (or found already on) the
    ``available``-named layout net ``target_name``."""

    def selected(name: str) -> bool:
        # Direct circuit callers without a deck retain their prefix convention.
        return name.startswith(polarity) if classes is None else name in classes

    devices = [
        device
        for device in circuit.each_device()
        if selected(device.device_class().name.lower())
        and device.device_class().has_terminal("B")
    ]
    record: dict[str, Any] = {
        "circuit": circuit.name,
        "polarity": polarity,
        "net": target_name,
        "device_count": len(devices),
        "device_classes": sorted({d.device_class().name for d in devices}),
        "bulk_net": None,
        "status": "no_devices",
    }
    if not devices:
        return record
    bulk_nets = {}
    for device in devices:
        net = device.net_for_terminal(device.device_class().terminal_id("B"))
        if net is None:
            raise LvsError(
                f"options.finfet_bulk['{polarity}']: a {polarity} "
                f"device ({device.expanded_name()}) has an unconnected "
                "bulk terminal; refusing to tie it by policy"
            )
        bulk_nets[net.cluster_id if net.cluster_id else id(net)] = net
    if len(bulk_nets) > 1:
        names = sorted(n.expanded_name() for n in bulk_nets.values())
        raise LvsError(
            f"options.finfet_bulk['{polarity}']: the {polarity} bulk "
            f"terminals land on {len(bulk_nets)} different nets "
            f"({', '.join(names)}); the bulk policy only ties a single "
            "unambiguous bulk net -- draw taps or fix the layout"
        )
    bulk_net = next(iter(bulk_nets.values()))
    named = [n for n in circuit.each_net() if n.name == target_name]
    # The bulk net itself may already carry the name (a labeled well);
    # the join partner is then the *other* net of that name, if any.
    others = [
        n
        for n in named
        if n.cluster_id != bulk_net.cluster_id
        or (n.expanded_name() != bulk_net.expanded_name())
    ]
    if not named:
        shown = ", ".join(available) or "(none)"
        raise LvsError(
            f"options.finfet_bulk['{polarity}']: layout net "
            f"'{target_name}' not found in circuit '{circuit.name}' "
            f"(named nets: {shown})"
        )
    if len(others) > 1:
        raise LvsError(
            f"options.finfet_bulk['{polarity}']: layout net name "
            f"'{target_name}' is ambiguous ({len(others)} distinct "
            "nets besides the bulk net carry it); fix the supply "
            "fragmentation first -- the bulk policy never merges "
            "several nets by name"
        )
    record["bulk_net"] = bulk_net.expanded_name()
    if not others:
        record["status"] = "already_connected"
    else:
        circuit.join_nets(others[0], bulk_net)
        record["status"] = "joined"
    return record


def _bulk_classes(deck_name: str) -> dict[str, set[str]]:
    deck = get_extraction_deck(deck_name)
    if not isinstance(deck, FinFETExtractionDeck):
        raise LvsError("options.finfet_bulk requires a FinFET layout.deck")
    return {
        "nmos": {deck.nfet_class.lower()}
        | {vt.nfet_class.lower() for vt in deck.vt_flavours},
        "pmos": {deck.pfet_class.lower()}
        | {vt.pfet_class.lower() for vt in deck.vt_flavours},
    }


def apply_finfet_bulk_hierarchy(
    top: kdb.Circuit, spec: Mapping[str, str] | None, *, deck_name: str | None = None
) -> list[dict[str, Any]]:
    """Apply ``options.finfet_bulk`` to ``top`` and every circuit beneath it.

    Each circuit resolves the named net inside itself, so rail labels drawn in
    a sub-cell are enough. A circuit without devices of a polarity is skipped;
    a polarity with no devices anywhere is disclosed once as ``no_devices``
    on ``top``. Must run before ``flatten_layout`` (flattening merges sub-cell
    nets by connectivity, so the tie made here survives it).
    """
    if not spec:
        return []
    classes = _bulk_classes(deck_name) if deck_name is not None else None
    circuits: list[kdb.Circuit] = []
    seen: set[str] = set()
    pending = [top]
    while pending:
        circuit = pending.pop(0)
        if circuit.name in seen:
            continue
        seen.add(circuit.name)
        circuits.append(circuit)
        pending.extend(sub.circuit_ref() for sub in circuit.each_subcircuit())
    records: list[dict[str, Any]] = []
    empty: dict[str, dict[str, Any]] = {}
    for circuit in circuits:
        for record in apply_finfet_bulk(circuit, spec, classes=classes):
            if record["status"] == "no_devices":
                empty.setdefault(record["polarity"], record)
            else:
                records.append(record)
    tied = {record["polarity"] for record in records}
    top_records = [r for p, r in empty.items() if p not in tied]
    return top_records + records


def bulk_disclosures(
    records: list[dict[str, Any]], category: str
) -> list[dict[str, Any]]:
    """``severity: "warning"`` ``mismatches[]`` entries, one per polarity, so
    a ``"match"`` reached under the policy is never silent."""
    from .lvs_mismatch import _mismatch

    entries = []
    for record in records:
        if record["status"] == "joined":
            action = (
                f"joined the {record['polarity']} bulk net "
                f"'{record['bulk_net']}' onto layout net '{record['net']}'"
            )
        elif record["status"] == "already_connected":
            action = (
                f"found the {record['polarity']} bulk already on layout net "
                f"'{record['net']}' (no join needed)"
            )
        else:
            action = f"found no {record['polarity']} devices to tie"
        entries.append(
            _mismatch(
                category,
                "warning",
                f"options.finfet_bulk {action} on {record['device_count']} "
                "device(s) before comparing -- the bulk connectivity is a "
                "caller assertion, not geometry read from the layout",
                "layout",
                details=dict(record),
            )
        )
    return entries


def finfet_bulk_replay_options(echoed: Mapping[str, Any]) -> dict[str, Any]:
    """``{"finfet_bulk": {...}}`` when the committed report echoed a policy."""
    value = echoed.get("finfet_bulk")
    return {"finfet_bulk": dict(value)} if isinstance(value, dict) else {}
