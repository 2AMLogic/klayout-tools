"""Top-level pins joined only by a wire, paired by their names (issue #12104).

A net with no device and no subcircuit pin on it -- ``assign out = in;`` in a
gate-level reference -- has nothing topology can tell it apart by.
``NetlistComparer`` accepts such nets however the pin names are spread over
them, so under ``options.anchor_top_level_pins`` they are paired here by their
**set** of top-level pin names instead:

* :func:`prepare_pass_through`, before the compare: a wire carrying two
  top-cell labels extracts as one pin, while the reference holds two pins
  ``a`` and ``b`` on one net. The layout pin is split into the same shape.
* :func:`pass_through_findings`, after the compare: the grouping verdict,
  which replaces the refused anchors of the groups it judges.

Extracted SPICE can carry the same label evidence as inline extraction.
Without it, only literal declared SPICE port names identify reference ports.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Set
from typing import Any, NamedTuple

from .extract_port_labels import pin_islands
from .lvs_base import CATEGORY_HINTS_REJECTED, STATUS_INCONCLUSIVE
from .lvs_mismatch import _mismatch
from .lvs_net_identity import NULL_NET_IDENTITY, _name_or_none

#: Issue #12104: the layout groups the pins of a wire-only reference net
#: differently (always an error; forces ``mismatch``).
CATEGORY_PIN_GROUPING = "pin.grouping"
#: Issue #12104: the layout does not name such a group's pins well enough to
#: decide its grouping (always a warning; never moves ``status``).
CATEGORY_PIN_GROUPING_UNCHECKED = "pin.grouping_unchecked"


class _PinNet(NamedTuple):
    """One top-level net that carries named pins."""

    net: Any
    #: ``[(pin id, pin name)]``, in pin order.
    pins: list[tuple[int, str]]

    is_wire_only: bool


class _Ports(NamedTuple):
    """The reference side's pin names, all upper-cased."""

    #: Every named top-level pin: ``{NAME: spelling}``.
    spelled: dict[str, str]
    #: ``[(net name, pin names on it)]`` for each wire-only net.
    groups: list[tuple[str, frozenset[str]]]
    #: The union of ``groups``.
    wire_only: frozenset[str]


class _Grouping(NamedTuple):
    """How the layout holds one reference group."""

    reference_net: str
    ports: frozenset[str]
    #: Ports on no layout pin.
    missing: list[str]
    #: Ports named on more than one layout net.
    repeated: list[str]
    #: The names of all candidate layout nets.
    layout_nets: list[str]
    #: The reference pin names on each of those nets.
    layout_groups: list[list[str]]
    wired: bool
    differs: bool

    @property
    def confirmed(self) -> bool:
        return not (self.differs or self.missing or self.repeated)


def wired_pin_ids(circuit: Any, flatten: bool) -> frozenset[int]:
    """Trace subcircuit attachments through flattening by top-level pin ID."""
    if not flatten:
        return frozenset()
    return frozenset(
        pin.id()
        for pin in circuit.each_pin()
        if (net := circuit.net_for_pin(pin.id())) is not None
        and net.subcircuit_pin_count()
    )


def _pin_nets(
    circuit: Any, wired_before_flatten: Set[int] = frozenset()
) -> Iterator[_PinNet]:
    """Every net of ``circuit`` with named pins, read by walking the net's own
    pins: two KLayout wrappers of one net do not compare equal."""
    for net in circuit.each_net():
        pins = []
        for ref in net.each_pin():
            pin = ref.pin()
            if pin.name():
                pins.append((pin.id(), pin.name()))
        if pins:
            has_terminals = net.terminal_count() + net.subcircuit_pin_count() > 0
            was_wired = any(pin_id in wired_before_flatten for pin_id, _ in pins)
            yield _PinNet(net, pins, not (has_terminals or was_wired))


def _reference_ports(circuit: Any) -> _Ports:
    spelled: dict[str, str] = {}
    groups = []
    for entry in _pin_nets(circuit):
        names = {name.upper(): name for _, name in entry.pins}
        spelled.update(names)
        if entry.is_wire_only:
            groups.append((entry.net.expanded_name(), frozenset(names)))
    wire_only = frozenset().union(*(names for _, names in groups))
    return _Ports(spelled, groups, wire_only)


class _Island(NamedTuple):
    """A drawn conductor of an electrical pin net and the reference ports it carries."""

    entry: _PinNet
    names: set[str]


class _LayoutNames(NamedTuple):
    entries: list[_PinNet]
    islands: list[_Island]
    #: Reference port name -> candidate drawn conductor indices.
    carried: dict[str, set[int]]
    #: Layout pin ID -> reference names evidenced by that pin.
    pin_ports: dict[int, set[str]]


def _layout_names(
    layout_circuit: Any, ports: _Ports, wired_before_flatten: Set[int]
) -> _LayoutNames:
    entries = list(_pin_nets(layout_circuit, wired_before_flatten))
    layout = _LayoutNames(entries, [], {}, {})
    for entry in entries:
        # Ordinary pins of one net sit on one conductor. Extraction can
        # partition a substrate-connected port slot into distinct islands.
        conductors: list[set[str]] = [set()]
        for pin_id, _ in entry.pins:
            held: set[str] = set()
            for i, texts in enumerate(pin_islands(layout_circuit.pin_by_id(pin_id))):
                names = {
                    name for text in texts if (name := text.upper()) in ports.spelled
                }
                held.update(names)
                if i == 0:
                    conductors[0].update(names)
                else:
                    conductors.append(names)
            layout.pin_ports[pin_id] = held
        for conductor in conductors:
            index = len(layout.islands)
            layout.islands.append(_Island(entry, conductor))
            for name in conductor:
                layout.carried.setdefault(name, set()).add(index)
    return layout


def _grouping(
    layout: _LayoutNames, reference_net: str, group: frozenset[str]
) -> _Grouping:
    own = {name: layout.carried[name] for name in group if name in layout.carried}
    candidates = sorted({index for found in own.values() for index in found})
    common = set.intersection(*own.values()) if own else set()
    wired_nets = {
        index
        for index in candidates
        if len(group) > 1 and not layout.islands[index].entry.is_wire_only
    }
    viable = any(
        group.issuperset(layout.islands[index].names) for index in common - wired_nets
    )
    wired = bool(common and common <= wired_nets) or any(
        found <= wired_nets for found in own.values()
    )
    return _Grouping(
        reference_net,
        group,
        missing=sorted(group - own.keys()),
        repeated=sorted(name for name, found in own.items() if len(found) > 1),
        layout_nets=[
            str(_name_or_none(layout.islands[i].entry.net)) for i in candidates
        ],
        layout_groups=[sorted(layout.islands[i].names) for i in candidates],
        wired=wired,
        differs=bool(own) and not viable,
    )


def _split_pins(layout_circuit: Any, layout: _LayoutNames, ports: _Ports) -> None:
    """Give each evidenced reference port on a wire its own layout pin."""
    for entry in layout.entries:
        if not entry.is_wire_only:
            continue
        existing = {spelling.upper() for _, spelling in entry.pins}
        for pin_id, spelling in entry.pins:
            names = layout.pin_ports[pin_id]
            if ports.wire_only.isdisjoint(names):
                continue
            if any(len(layout.carried[name]) > 1 for name in names):
                continue
            new_names = sorted(names - existing)
            existing.update(new_names)
            if new_names and spelling.upper() not in names:
                layout_circuit.rename_pin(pin_id, ports.spelled[new_names.pop(0)])
            for name in new_names:
                pin = layout_circuit.create_pin(ports.spelled[name])
                layout_circuit.connect_pin(pin, entry.net)


class _PassThrough(NamedTuple):
    ports: _Ports
    groupings: list[_Grouping]
    circuit_name: str


def prepare_pass_through(
    layout_circuit: Any,
    reference_circuit: Any,
    *,
    enabled: bool,
    wired_before_flatten: Set[int] = frozenset(),
) -> _PassThrough | None:
    """Read the layout evidence once, then split pins before comparing."""
    if not enabled:
        return None
    ports = _reference_ports(reference_circuit)
    if not ports.groups:
        return None
    layout = _layout_names(layout_circuit, ports, wired_before_flatten)
    groupings = [_grouping(layout, net, group) for net, group in ports.groups]
    _split_pins(layout_circuit, layout, ports)
    return _PassThrough(ports, groupings, reference_circuit.name)


def _braced(names: list[str]) -> str:
    return "{" + ", ".join(names) + "}"


def _grouping_mismatch(
    grouping: _Grouping, ports: _Ports, circuit_name: str
) -> dict[str, Any]:
    reference = sorted(ports.spelled[port] for port in grouping.ports)
    layout = [
        [ports.spelled[port] for port in names] for names in grouping.layout_groups
    ]
    return _mismatch(
        CATEGORY_PIN_GROUPING,
        "error",
        f"reference circuit '{circuit_name}' holds the top-level pin(s) "
        f"{_braced(reference)} on one net with no device on it, but the layout "
        f"groups them as {' and '.join(map(_braced, layout))}"
        + (", on a net wired to devices or cells" if grouping.wired else ""),
        "both",
        net={
            "layout": grouping.layout_nets[0],
            "reference": grouping.reference_net,
            **NULL_NET_IDENTITY,
        },
        details={
            "reference_ports": reference,
            "layout_groups": layout,
            "layout_wired": grouping.wired,
        },
    )


def _grouping_unchecked(grouping: _Grouping, ports: _Ports) -> dict[str, Any]:
    reference = sorted(ports.spelled[port] for port in grouping.ports)
    missing = [ports.spelled[port] for port in grouping.missing]
    repeated = [ports.spelled[port] for port in grouping.repeated]
    reasons = []
    if missing:
        reasons.append(f"no layout pin identifies {', '.join(missing)}")
    if repeated:
        reasons.append(f"{', '.join(repeated)} is named on more than one layout net")
    return _mismatch(
        CATEGORY_PIN_GROUPING_UNCHECKED,
        "warning",
        f"the pin grouping of reference net '{grouping.reference_net}', "
        f"{_braced(reference)}, was not checked: {'; '.join(reasons)}",
        "layout",
        net={"layout": None, "reference": grouping.reference_net, **NULL_NET_IDENTITY},
        details={
            "reference_ports": reference,
            "missing_ports": missing,
            "repeated_ports": repeated,
        },
    )


def _is_refused_anchor(entry: Mapping[str, Any], names: Set[str]) -> bool:
    details = entry.get("details")
    return (
        entry["category"] == CATEGORY_HINTS_REJECTED
        and isinstance(details, dict)
        and details.get("anchored_top_level_pin") in names
    )


def pass_through_findings(
    evidence: _PassThrough | None,
    mismatches: list[dict[str, Any]],
    *,
    status: str,
) -> list[dict[str, Any]]:
    """One :data:`CATEGORY_PIN_GROUPING` error per wire-only reference net whose
    pin names the layout groups differently; ``run_lvs`` forces ``mismatch``
    on them.

    ``mismatches``, the compare's own entries, is edited in place. A group of
    two or more pins the layout does not name well enough to decide gets a
    :data:`CATEGORY_PIN_GROUPING_UNCHECKED` warning there, which never moves
    ``status``. The refused anchors of every group judged either way are
    dropped from it: the comparer's refusal of an anchor on a wire-only net
    does not reach ``status``, and the group's own entry says what is known.

    The mismatch list is left alone when no grouping evidence was prepared or
    the compare timed out.
    """
    if evidence is None or status == STATUS_INCONCLUSIVE:
        return []
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    judged: set[str] = set()
    for grouping in evidence.groupings:
        if grouping.differs:
            errors.append(
                _grouping_mismatch(grouping, evidence.ports, evidence.circuit_name)
            )
        elif len(grouping.ports) > 1 and not grouping.confirmed:
            warnings.append(_grouping_unchecked(grouping, evidence.ports))
        else:
            continue
        if len(grouping.ports) > 1:
            judged.update(grouping.ports)
    kept = [entry for entry in mismatches if not _is_refused_anchor(entry, judged)]
    mismatches[:] = [*kept, *warnings]
    return errors
