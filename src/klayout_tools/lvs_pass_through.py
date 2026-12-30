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

Pre-extracted netlists have no drawn label evidence. Their joined SPICE
port names are read on wire-only nets (and see :func:`_add_wired_shorts`).
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Set
from typing import Any, NamedTuple

from .lvs_base import CATEGORY_HINTS_REJECTED, STATUS_INCONCLUSIVE
from .lvs_mismatch import _mismatch
from .lvs_net_identity import NULL_NET_IDENTITY, _name_or_none

#: Issue #12104: the layout groups the pins of a wire-only reference net
#: differently (always an error; forces ``mismatch``).
CATEGORY_PIN_GROUPING = "pin.grouping"
#: Issue #12104: the layout does not name such a group's pins well enough to
#: decide its grouping (always a warning; never moves ``status``).
CATEGORY_PIN_GROUPING_UNCHECKED = "pin.grouping_unchecked"

#: ``,`` joins the labels of one extracted net; the SPICE writer spells it ``|``.
_JOINED_NAMES = re.compile(r"[,|]")
#: The SPICE writer's ``$k`` on the second and later nets of one name.
_REPEATED_NAME = re.compile(r"^(.+)\$\d+$")


class _PinNet(NamedTuple):
    """One top-level net that carries named pins."""

    net: Any
    #: ``[(pin id, pin name)]``, in pin order.
    pins: list[tuple[int, str]]

    @property
    def is_wire_only(self) -> bool:
        """No device terminal and no subcircuit pin."""
        return self.net.terminal_count() + self.net.subcircuit_pin_count() == 0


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
    #: ``{name: layout net indices}`` for the ports the layout names at all.
    carried: Mapping[str, set[int]]
    #: Ports on no layout pin.
    missing: list[str]
    #: Ports named on more than one layout net.
    repeated: list[str]
    #: The names of the layout nets the singly named ports sit on.
    layout_nets: list[str]
    #: The reference pin names on each of those nets.
    layout_groups: list[list[str]]
    #: A port of a group of two or more sits on a wired layout net.
    wired: bool

    @property
    def differs(self) -> bool:
        """The named ports are wired to something, split over nets, or share
        one with other ports."""
        return (
            self.wired
            or len(self.layout_groups) > 1
            or any(not self.ports.issuperset(names) for names in self.layout_groups)
        )

    @property
    def confirmed(self) -> bool:
        return not (self.differs or self.missing or self.repeated)


def _pin_nets(circuit: Any) -> Iterator[_PinNet]:
    """Every net of ``circuit`` with named pins, read by walking the net's own
    pins: two KLayout wrappers of one net do not compare equal."""
    for net in circuit.each_net():
        pins = []
        for ref in net.each_pin():
            pin = ref.pin()
            if pin.name():
                pins.append((pin.id(), pin.name()))
        if pins:
            yield _PinNet(net, pins)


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


def _split_names(name: str) -> list[str]:
    return [part for part in _JOINED_NAMES.split(name) if part]


def _port_names(name: str, entry: _PinNet, ports: _Ports) -> list[str]:
    """The reference pin names the layout pin ``name`` (upper-cased) stands
    for on ``entry``; ``[]`` when it stands for none. A joined name is read on
    a wire-only net that lists a wire-only reference pin; its other labels
    name no pin and are not counted."""
    if name in ports.spelled:
        return [name]
    if not entry.is_wire_only:
        return []
    known = [part for part in _split_names(name) if part in ports.spelled]
    return known if not ports.wire_only.isdisjoint(known) else []


def _family_names(entries: list[_PinNet]) -> dict[str, str]:
    """``{upper-cased pin name: BASE}`` for every name of a repeated-label
    family (``BASE``, ``BASE$1``, ... on different nets). A lone ``X$1`` with
    no sibling is a name of its own and is not listed."""
    names = {name.upper() for entry in entries for _, name in entry.pins}
    bases = {name: _REPEATED_NAME.sub(r"\1", name) for name in names}
    counts = Counter(bases.values())
    return {name: base for name, base in bases.items() if counts[base] > 1}


class _LayoutNames(NamedTuple):
    """Which layout nets name which reference pins."""

    entries: list[_PinNet]
    families: dict[str, str]
    #: ``{reference pin name: indices into entries}``.
    carried: dict[str, set[int]]
    #: ``{index into entries: reference pin names}``.
    held: dict[int, set[str]]
    #: ``{layout pin ID: reference names evidenced by that pin}``.
    pin_ports: dict[int, set[str]]

    def add(self, index: int, names: Iterable[str]) -> None:
        for name in names:
            self.carried.setdefault(name, set()).add(index)
            self.held.setdefault(index, set()).add(name)


def _base_name(name: str, families: Mapping[str, str], ports: _Ports) -> str:
    """``name`` without a repeat suffix, unless a reference pin is so named."""
    return name if name in ports.spelled else families.get(name, name)


def _layout_names(
    layout_circuit: Any,
    ports: _Ports,
    top_pin_texts: Mapping[int, list[str]] | None,
) -> _LayoutNames:
    entries = list(_pin_nets(layout_circuit))
    families = _family_names(entries) if top_pin_texts is None else {}
    layout = _LayoutNames(entries, families, {}, {}, {})
    for index, entry in enumerate(entries):
        for pin_id, spelling in entry.pins:
            if top_pin_texts is None:
                name = _base_name(spelling.upper(), families, ports)
                names = set(_port_names(name, entry, ports))
            else:
                names = {
                    name
                    for text in top_pin_texts.get(pin_id, ())
                    if (name := text.upper()) in ports.spelled
                }
            layout.pin_ports[pin_id] = names
            layout.add(index, names)
    if top_pin_texts is None:
        _add_wired_shorts(layout, ports)
    return layout


def _add_wired_shorts(layout: _LayoutNames, ports: _Ports) -> None:
    """A wire-only pair no open layout net names, listed *with other reference
    pins* on a wired net: the layout shorts the pair into logic. A joined name
    on a wired net is read in no other case."""
    unnamed = {
        name: group
        for _, group in ports.groups
        if len(group) > 1 and not any(name in layout.carried for name in group)
        for name in group
    }
    if not unnamed:
        return
    for index, entry in enumerate(layout.entries):
        if entry.is_wire_only:
            continue
        for _, spelling in entry.pins:
            parts = _split_names(_base_name(spelling.upper(), layout.families, ports))
            known = {part for part in parts if part in ports.spelled}
            if any(known > unnamed[name] for name in known if name in unnamed):
                layout.add(index, sorted(known))


def _groupings(layout: _LayoutNames, ports: _Ports) -> list[_Grouping]:
    groupings = []
    for reference_net, group in ports.groups:
        own = {name: layout.carried[name] for name in group if name in layout.carried}
        singly = sorted(
            {index for found in own.values() if len(found) == 1 for index in found}
        )
        groupings.append(
            _Grouping(
                reference_net,
                group,
                own,
                missing=sorted(group - own.keys()),
                repeated=sorted(name for name, found in own.items() if len(found) > 1),
                layout_nets=[str(_name_or_none(layout.entries[i].net)) for i in singly],
                layout_groups=[sorted(layout.held[i]) for i in singly],
                wired=len(group) > 1
                and not all(layout.entries[i].is_wire_only for i in singly),
            )
        )
    return groupings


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
    top_pin_texts: Mapping[int, list[str]] | None,
) -> _PassThrough | None:
    """Read the layout evidence once, then split pins before comparing."""
    if not enabled:
        return None
    ports = _reference_ports(reference_circuit)
    if not ports.groups:
        return None
    layout = _layout_names(layout_circuit, ports, top_pin_texts)
    groupings = _groupings(layout, ports)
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
