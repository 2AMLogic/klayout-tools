"""Where the pad ring's supply rails break, and what each segment is called
(issue #11568, design note section 6.2).

:func:`supply_groups` turns the request's power domains into runs of pad slots
holding one power and one ground pad each; :func:`break_gaps` names the gaps
between two runs, the only places a breaker is put. :func:`rail_nets` then
walks the placed ring and gives every break-delimited rail segment a net:
``<domain>_<rail>`` where one domain's pads feed it, the request's supply net
where a kept rail is common to several domains, and ``FLOAT_<rail>__<n>`` for
a segment no pad feeds. Rails a supply cell ``joins`` share one net; no segment
is ever merged with its neighbour.

A leaf of the ``klt chip`` verb group: pure data in, findings out.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .chip_assign import Pad
from .chip_place import Frame, Item
from .io_library_description import finding

Label = tuple[str, int]


@dataclass
class RailNets:
    """``nets[(item index, rail)]``, the fed nets in order of appearance, and
    the report's ``rail_segments[]``."""

    nets: dict[tuple[int, str], str]
    supply_nets: list[str]
    segments: list[dict[str, Any]]


def _contiguity(tagged: list[tuple[int, str]], findings: list) -> None:
    order = [domain for _, domain in tagged]
    starts = [d for i, d in enumerate(order) if d != order[i - 1]]
    for domain in sorted({d for d in starts if starts.count(d) > 1}):
        findings.append(
            finding(
                "chip.domain_not_contiguous",
                f"the pads of power domain '{domain}' are interleaved with "
                "another domain's; a domain is one arc of the ring",
                ("domain", domain),
            )
        )


def _span(start: int, end: int, count: int) -> list[int]:
    return [(start + k) % count for k in range((end - start) % count + 1)]


def _single_arc(tagged: list[tuple[int, str]], count: int) -> list[list[int]]:
    """The candidate walks of the only domain: the ring minus its largest run
    of pads outside the domain, or every rotation when it has none."""
    at = [index for index, _ in tagged]
    gaps = [(at[(k + 1) % len(at)] - index - 1) % count for k, index in enumerate(at)]
    if len(at) == 1:
        gaps = [count - 1]
    widest = max(gaps)
    if widest == 0:
        return [_span(start, start - 1, count) for start in range(count)]
    before = gaps.index(widest)
    return [_span(at[(before + 1) % len(at)], at[before], count)]


def _arcs(tagged: list[tuple[int, str]], count: int) -> dict[str, list[list[int]]]:
    """Per domain, the pad indices it covers in walking order (one or more
    candidate walks)."""
    domains = list(dict.fromkeys(domain for _, domain in tagged))
    if len(domains) == 1:
        return {domains[0]: _single_arc(tagged, count)}
    arcs: dict[str, list[list[int]]] = {}
    for k, (index, domain) in enumerate(tagged):
        if tagged[k - 1][1] == domain:
            continue
        last = k
        while tagged[(last + 1) % len(tagged)][1] == domain:
            last += 1
        arcs[domain] = [_span(index, tagged[last % len(tagged)][0], count)]
    return arcs


def _split(walk: list[int], roles: list[str | None]) -> list[list[tuple[int, str]]]:
    """``walk`` cut before any second power or second ground pad; each group is
    ``[(pad index, supply role or "")]``."""
    groups: list[list[tuple[int, str]]] = [[]]
    seen: set[str] = set()
    for index in walk:
        role = roles[index]
        if role in seen:
            groups.append([])
            seen = set()
        if role:
            seen.add(role)
        groups[-1].append((index, role or ""))
    return groups


def _missing(group: list[tuple[int, str]]) -> list[str]:
    present = {role for _, role in group}
    return [role for role in ("power", "ground") if role not in present]


def supply_groups(
    slots: list[str], pads: dict[str, Pad], cells: dict, domains: list[str]
) -> tuple[list[Label | None], list[dict[str, Any]]]:
    """``(label per pad slot in ring order, findings)``. ``slots`` are the pad
    slot names in ring order; a label is ``(domain, group)``, ``None`` outside
    every domain."""
    findings: list[dict[str, Any]] = []
    labels: list[Label | None] = [None] * len(slots)
    tagged = [(i, d) for i, s in enumerate(slots) if (d := pads[s].domain)]
    roles = [
        cells[pads[s].cell]["role"] if pads[s].rail is not None else None for s in slots
    ]
    fed = {(pads[s].domain, roles[i]) for i, s in enumerate(slots) if roles[i]}
    for domain in domains:
        for role, code in (
            ("power", "chip.domain_missing_supply"),
            ("ground", "chip.domain_missing_ground"),
        ):
            if (domain, role) not in fed:
                findings.append(
                    finding(
                        code,
                        f"power domain '{domain}' has no {role} pad",
                        ("domain", domain),
                    )
                )
    if not findings:
        _contiguity(tagged, findings)
    if findings:
        return labels, findings
    for domain, walks in _arcs(tagged, len(slots)).items():
        options = [_split(walk, roles) for walk in walks]
        groups = next(
            (g for g in options if not any(_missing(group) for group in g)), options[0]
        )
        for number, group in enumerate(groups):
            for index, _ in group:
                labels[index] = (domain, number)
            for role in _missing(group):
                code = "supply" if role == "power" else "ground"
                findings.append(
                    finding(
                        f"chip.domain_missing_{code}",
                        f"power domain '{domain}': the pads from "
                        f"'{slots[group[0][0]]}' to '{slots[group[-1][0]]}' form a "
                        f"supply group with no {role} pad",
                        ("domain", domain),
                        ("slot", slots[group[0][0]]),
                    )
                )
    return labels, findings


def break_gaps(frame: Frame, labels: list[Label | None]) -> set[int]:
    """The gaps of ``frame`` that take a breaker: one between every two
    neighbouring pads with different labels, just before the pad that enters a
    supply group, else just after the pad that left one."""
    at = [i for i, item in enumerate(frame.fixed) if item.kind == "pad"]
    gaps = set()
    for i, label in enumerate(labels):
        j = (i + 1) % len(labels)
        if label != labels[j]:
            gaps.add((at[j] - 1) % len(frame.fixed) if labels[j] else at[i])
    return gaps


class _Union:
    def __init__(self) -> None:
        self.parent: dict = {}

    def find(self, key):
        root = self.parent.setdefault(key, key)
        if root != key:
            root = self.parent[key] = self.find(root)
        return root

    def join(self, a, b) -> None:
        self.parent[self.find(a)] = self.find(b)


def _segments(items: list[Item], cells: dict, rail: str) -> dict[int, int]:
    """``{item index: segment number}`` of ``rail``; a breaker that breaks it
    is in no segment."""
    count = len(items)
    cut = [
        i
        for i, item in enumerate(items)
        if item.kind == "breaker" and rail in cells[item.cell].get("breaks", ())
    ]
    if not cut:
        return dict.fromkeys(range(count), 0)
    segments: dict[int, int] = {}
    number = 0
    for step in range(1, count + 1):
        index = (cut[0] + step) % count
        if index in cut:
            number += 1
        else:
            segments[index] = number
    return segments


def _declared_nets(domains: list[dict], names: list[str], rails: set[str]) -> list[str]:
    """The distinct supply nets the named domains declare for ``rails``."""
    return sorted(
        {
            supply["net"]
            for domain in domains
            if domain["name"] in names
            for supply in domain["supplies"]
            if supply["rail"] in rails
        }
    )


class _Namer:
    def __init__(self, request: dict, rail_roles: dict):
        self.domains = request["power_domains"]
        self.order = list(rail_roles)
        self.used: set[str] = set()
        self.floats: dict[str, int] = {}
        self.findings: list[dict[str, Any]] = []

    def name(self, members: set, feeders: list[tuple[str, str]]) -> str:
        """The net of one class of ``(rail, segment)`` members fed by
        ``feeders``, ``(domain, rail)`` per supply pad."""
        rails = {rail for rail, _ in members}
        if not feeders:
            rail = min(rails, key=self.order.index)
            self.floats[rail] = self.floats.get(rail, 0) + 1
            return f"FLOAT_{rail}__{self.floats[rail]}"
        fed = min((rail for _, rail in feeders), key=self.order.index)
        names = list(dict.fromkeys(domain for domain, _ in feeders))
        if len(names) == 1:
            base = f"{names[0]}_{fed}"
        else:
            declared = _declared_nets(self.domains, names, rails)
            if len(declared) > 1:
                self.findings.append(
                    finding(
                        "chip.supply_net_conflict",
                        f"rail {fed} is common to domains {', '.join(names)} but "
                        f"they name it {', '.join(declared)}",
                        *(("net", n) for n in declared),
                    )
                )
            base = declared[0] if declared else f"COMMON_{fed}"
        name, number = base, 1
        while name in self.used:
            number += 1
            name = f"{base}__{number}"
        self.used.add(name)
        return name


def _ends(items: list[Item], indices: list[int]) -> tuple[str, str]:
    """The first and last pad (or corner) of a segment, or of its neighbours
    when it holds neither."""
    for kinds in (("pad",), ("corner",)):
        held = [items[i].name for i in indices if items[i].kind in kinds]
        if held:
            return held[0], held[-1]
    fixed = ("pad", "corner")
    before, after = indices[0], indices[-1]
    while items[before].kind not in fixed:
        before = (before - 1) % len(items)
    while items[after].kind not in fixed:
        after = (after + 1) % len(items)
    return items[before].name, items[after].name


def _walk_order(segment: dict[int, int], number: int, count: int) -> list[int]:
    held = sorted(i for i, n in segment.items() if n == number)
    for position, index in enumerate(held):
        if (index - 1) % count not in held:
            return held[position:] + held[:position]
    return held


def _joined(
    items: list[Item], cells: dict, per_rail: dict[str, dict[int, int]]
) -> _Union:
    """Every rail segment, merged where a cell of the ring joins two rails."""
    union = _Union()
    for rail, segment in per_rail.items():
        for number in sorted(set(segment.values())):
            union.find((rail, number))
    for index, item in enumerate(items):
        joins = cells[item.cell].get("joins") or []
        for other in joins[1:]:
            union.join(
                (joins[0], per_rail[joins[0]][index]), (other, per_rail[other][index])
            )
    return union


def _feeders(
    items: list[Item],
    pads: dict[str, Pad],
    per_rail: dict[str, dict[int, int]],
    union: _Union,
) -> dict[Any, list[tuple[str, str]]]:
    """``(domain, rail)`` of the supply pads feeding each merged segment."""
    feeders: dict[Any, list[tuple[str, str]]] = {}
    for index, item in enumerate(items):
        pad = pads.get(item.name) if item.kind == "pad" else None
        if pad is not None and pad.rail and pad.domain:  # a supply pad
            root = union.find((pad.rail, per_rail[pad.rail][index]))
            feeders.setdefault(root, []).append((pad.domain, pad.rail))
    return feeders


def _segment_row(
    items: list[Item], pads: dict[str, Pad], rail: str, held: list[int], net: str
) -> dict[str, Any]:
    """The ``rail_segments`` row of one segment."""
    inside = {
        pads[items[i].name].domain
        for i in held
        if items[i].kind == "pad" and pads[items[i].name].domain
    }
    start, end = _ends(items, held)
    return {
        "rail": rail,
        "from_slot": start,
        "to_slot": end,
        "domain": inside.pop() if len(inside) == 1 else None,
        "net": net,
    }


def rail_nets(
    items: list[Item],
    cells: dict,
    pads: dict[str, Pad],
    request: dict,
    rail_roles: dict[str, str],
) -> tuple[RailNets, list[dict[str, Any]]]:
    """``(nets of every rail segment of the placed ring, findings)``."""
    per_rail = {rail: _segments(items, cells, rail) for rail in rail_roles}
    union = _joined(items, cells, per_rail)
    feeders = _feeders(items, pads, per_rail, union)
    members: dict[Any, set] = {}
    for key in list(union.parent):
        members.setdefault(union.find(key), set()).add(key)
    namer = _Namer(request, rail_roles)
    class_net: dict[Any, str] = {}
    nets: dict[tuple[int, str], str] = {}
    supply_nets: list[str] = []
    segments: list[dict[str, Any]] = []
    for rail, segment in per_rail.items():
        for number in sorted(set(segment.values())):
            root = union.find((rail, number))
            if root not in class_net:
                class_net[root] = namer.name(members[root], feeders.get(root, []))
                if root in feeders:
                    supply_nets.append(class_net[root])
            held = _walk_order(segment, number, len(items))
            nets.update({(index, rail): class_net[root] for index in held})
            segments.append(_segment_row(items, pads, rail, held, class_net[root]))
    return RailNets(nets, supply_nets, segments), namer.findings


__all__ = ["RailNets", "break_gaps", "rail_nets", "supply_groups"]
