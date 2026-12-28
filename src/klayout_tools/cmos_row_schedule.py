"""Size the complementary diffusion trails of a planned CMOS row.

The versioned library handoffs are specified in docs/design/cmos-row-contract.md.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, TypedDict

from .cmos_row import OrientedDevice, RowInput, RowPlan
from .cmos_row_strip_rules import (
    RowScheduleError,
    Rules,
    Sized,
    fit_segment,
    sized_devices,
    strip_rules,
)

_PLAN = "klt.cmos_row.plan/1"
_POLARITIES = ("n", "p")
_OTHER = {"S": "D", "D": "S"}


class ScheduleDevice(TypedDict):
    """One placed occurrence: its boundaries, gate column and channel."""

    id: str
    net: str
    w_dbu: int
    l_dbu: int
    x_dbu: list[int]
    column_dbu: int
    channel_dbu: list[int]


class RegionTerminal(TypedDict):
    device_id: str
    terminal: str


class ScheduleRegion(TypedDict):
    """One source/drain contact region and the terminals that reach it."""

    net: str
    box_dbu: list[int]
    boundary_dbu: int | None
    terminals: list[RegionTerminal]


class ScheduleSegment(TypedDict):
    """One continuous diffusion region between two isolation gaps."""

    x_dbu: list[int]
    devices: list[ScheduleDevice]
    regions: list[ScheduleRegion]


class ScheduleStrip(TypedDict):
    """One polarity's diffusion, in cell coordinates."""

    x_dbu: list[int]
    y_dbu: int
    height_dbu: int
    segments: list[ScheduleSegment]


class AccessPoint(TypedDict):
    net: str
    layer: str
    box_dbu: list[int]
    device_id: str
    terminal: str


class RowGeometry(TypedDict):
    """The strip geometry and terminal access of ``klt.cmos_row.geometry/1``."""

    schema_version: Literal["klt.cmos_row.geometry/1"]
    bounds_dbu: list[int]
    strips: dict[str, ScheduleStrip]
    access: list[AccessPoint]


@dataclass
class _Trail:
    """One strip of the plan: oriented devices with sizes and segment starts."""

    devices: list[tuple[OrientedDevice, Sized]]
    breaks: set[int]


@dataclass
class _Region:
    """A contact region under construction; two terminals may share one."""

    x0: int
    x1: int
    net: str
    heights: list[int]
    terminals: list[RegionTerminal]

    def boundary(self) -> int | None:
        """The exact DBU where two sharing devices meet: the pad centre."""
        if len(self.terminals) == 1:
            return None
        return (self.x0 + self.x1) // 2


def _facing(
    pol: str, trail: list[tuple[OrientedDevice, Sized]], breaks: set[str]
) -> None:
    """Devices that share diffusion must present the same net."""
    for (a, sa), (b, sb) in zip(trail, trail[1:], strict=False):
        if b["id"] not in breaks:
            left = sa.device["terminals"][a["right"]]
            right = sb.device["terminals"][b["left"]]
            if left != right:
                raise RowScheduleError(
                    "invalid_plan",
                    f"{pol} strip: {a['id']} and {b['id']} share diffusion "
                    f"on different nets {left} and {right}",
                )


def _rows(pol: str, plan: RowPlan, sized: dict[str, Sized]) -> _Trail:
    """Validate and index one strip of the plan."""
    oriented, breaks = plan["rows"].get(pol), plan["breaks_before"].get(pol)
    if not isinstance(oriented, list) or not isinstance(breaks, list):
        raise RowScheduleError(
            "invalid_plan", f"Expected lists for rows.{pol} and breaks_before.{pol}"
        )
    trail: list[tuple[OrientedDevice, Sized]] = []
    for entry in oriented:
        device_id = entry.get("id") if isinstance(entry, Mapping) else None
        found = sized.get(device_id) if isinstance(device_id, str) else None
        if (
            found is None
            or found.device["polarity"] != pol
            or not isinstance(entry.get("left"), str)
            or entry["left"] not in _OTHER
            or entry.get("right") != _OTHER[entry["left"]]
        ):
            raise RowScheduleError(
                "invalid_plan",
                f"rows.{pol}: expected {{id, left, right}} of each {pol} device "
                "with opposite S and D labels",
            )
        trail.append((entry, found))
    ids = [o["id"] for o, _ in trail]
    if sorted(ids) != sorted(
        k for k, s in sized.items() if s.device["polarity"] == pol
    ):
        raise RowScheduleError(
            "invalid_plan", f"rows.{pol} must list each {pol} device once"
        )
    if (
        not all(isinstance(b, str) for b in breaks)
        or len(set(breaks)) != len(breaks)
        or not set(breaks) <= set(ids[1:])
    ):
        raise RowScheduleError(
            "invalid_plan",
            f"breaks_before.{pol} must name later devices in rows.{pol} once",
        )
    _facing(pol, trail, set(breaks))
    return _Trail(trail, {k for k, device_id in enumerate(ids) if device_id in breaks})


def _fitted(pdk: str, rules: Rules, trail: _Trail) -> _Trail:
    """Size each device for the diffusion segment the plan draws it in."""
    bounds = sorted({0, *trail.breaks, len(trail.devices)})
    devices: list[tuple[OrientedDevice, Sized]] = []
    for lo, hi in zip(bounds, bounds[1:], strict=False):
        oriented, sized = zip(*trail.devices[lo:hi], strict=True)
        fitted = fit_segment(pdk, rules, list(sized))
        devices.extend(zip(oriented, fitted, strict=True))
    return _Trail(devices, trail.breaks)


def _uncrossed(by_n: dict[int, int], trails: dict[str, _Trail]) -> None:
    """Paired columns follow the same order in both strips, or no schedule exists.

    Scanning pairs by n position, each must sit further along the p strip than
    every earlier one; a device is in at most one pair, so a non-crossing
    successor is strictly beyond the highest p position seen so far.
    """
    n_ids = [o["id"] for o, _ in trails["n"].devices]
    p_ids = [o["id"] for o, _ in trails["p"].devices]
    highest: int | None = None
    for i in sorted(by_n):
        if highest is not None and by_n[i] < by_n[highest]:
            a, b = by_n[highest], by_n[i]
            first = f"{n_ids[highest]}/{p_ids[a]}"
            raise RowScheduleError(
                "alignment_conflict",
                f"gate pairs {first} and {n_ids[i]}/{p_ids[b]} cross: "
                f"{n_ids[highest]} precedes {n_ids[i]} in the n strip but "
                f"{p_ids[a]} follows {p_ids[b]} in the p strip",
            )
        highest = i


def _pairs(
    plan: RowPlan, sized: dict[str, Sized], trails: dict[str, _Trail]
) -> dict[int, int]:
    """Map each paired n position to its p position; reject bad nets and crossings."""
    pairs = plan.get("gate_pairs")
    if not isinstance(pairs, list):
        raise RowScheduleError("invalid_plan", "Expected a list of gate pairs")
    position = {
        pol: {o["id"]: k for k, (o, _) in enumerate(trails[pol].devices)}
        for pol in _POLARITIES
    }
    by_n: dict[int, int] = {}
    taken: set[int] = set()
    for pair in pairs:
        if not isinstance(pair, Mapping):
            raise RowScheduleError("invalid_plan", f"Invalid gate pair {pair!r}")
        n, p, net = pair.get("n"), pair.get("p"), pair.get("net")
        if (
            not (isinstance(n, str) and isinstance(p, str))
            or n not in position["n"]
            or p not in position["p"]
        ):
            raise RowScheduleError(
                "invalid_plan",
                f"gate pair {n!r}/{p!r}: expected an n and a p device id",
            )
        if position["n"][n] in by_n or position["p"][p] in taken:
            raise RowScheduleError(
                "invalid_plan", f"gate pair {n}/{p}: a device appears in two pairs"
            )
        gates = [sized[d].device["terminals"]["G"] for d in (n, p)]
        if gates != [net, net]:
            raise RowScheduleError(
                "invalid_plan",
                f"gate pair {n}/{p}: gate nets {gates[0]} and {gates[1]} "
                f"differ from {net!r}",
            )
        by_n[position["n"][n]] = position["p"][p]
        taken.add(position["p"][p])
    _uncrossed(by_n, trails)
    return by_n


def _columns(
    trails: dict[str, _Trail], by_n: dict[int, int]
) -> dict[tuple[str, int], int]:
    """One column per gate, shared by a pair: n devices in order, then unpaired p."""
    index = {("n", k): k for k in range(len(trails["n"].devices))}
    paired_n = {p: n for n, p in by_n.items()}
    count = len(index)
    for j in range(len(trails["p"].devices)):
        index[("p", j)] = paired_n[j] if j in paired_n else count
        count += j not in paired_n
    return index


def _constraints(
    trails: dict[str, _Trail], index: Mapping[tuple[str, int], int], rules: Rules
) -> tuple[list[list[tuple[int, int]]], list[int]]:
    """``x_next >= x + w`` edges between consecutive columns, and source floors.

    A shared contact region needs one ``contact_region``; a break adds a
    second one and the isolation gap.
    """
    cr = rules.contact_region
    count = 1 + max(index.values(), default=-1)
    outgoing: list[list[tuple[int, int]]] = [[] for _ in range(count)]
    floors = [0] * count
    for pol in _POLARITIES:
        trail = trails[pol]
        for k, (_, s) in enumerate(trail.devices):
            here = index[(pol, k)]
            if k == 0:
                floors[here] = max(floors[here], s.lead() + cr)
            if k + 1 < len(trail.devices):
                t = trail.devices[k + 1][1]
                gap = cr + rules.isolation(s.mv, t.mv) if k + 1 in trail.breaks else 0
                outgoing[here].append(
                    (index[(pol, k + 1)], s.reach() + cr + gap + t.lead())
                )
    return outgoing, floors


def _earliest(outgoing: list[list[tuple[int, int]]], floors: list[int]) -> list[int]:
    """Pointwise-earliest references: each column as far left as the edges allow."""
    indegree = [0] * len(outgoing)
    for edges in outgoing:
        for b, _ in edges:
            indegree[b] += 1
    queue = deque(c for c, degree in enumerate(indegree) if not degree)
    order = []
    while queue:
        a = queue.popleft()
        order.append(a)
        for b, _ in outgoing[a]:
            indegree[b] -= 1
            if not indegree[b]:
                queue.append(b)
    refs = floors[:]
    for a in order:
        for b, w in outgoing[a]:
            refs[b] = max(refs[b], refs[a] + w)
    return refs


def _edge(region: ScheduleRegion, side: int) -> int:
    """The boundary a device presents on one side.

    A shared pad meets the other device at its centre; a terminal region ends
    the segment.
    """
    middle = region["boundary_dbu"]
    return region["box_dbu"][side] if middle is None else middle


def _region(x0: int, x1: int, net: str, w: int, who: RegionTerminal) -> _Region:
    return _Region(x0, x1, net, [w], [who])


def _strip(
    pol: str,
    trail: _Trail,
    index: Mapping[tuple[str, int], int],
    refs: list[int],
    rules: Rules,
    y: int,
) -> tuple[ScheduleStrip, list[AccessPoint]]:
    """Draw one strip: its contact regions, segments, devices and access."""
    cr = rules.contact_region
    regions: list[_Region] = []
    placed: list[tuple[int, int, int, int, int]] = []
    for k, (o, s) in enumerate(trail.devices):
        ref = refs[index[(pol, k)]]
        x0 = ref - s.device["l_dbu"] // 2
        x1 = x0 + s.device["l_dbu"]
        w, nets = s.device["w_dbu"], s.device["terminals"]
        left_terminal = RegionTerminal(device_id=o["id"], terminal=o["left"])
        if k == 0 or k in trail.breaks:
            regions.append(
                _region(
                    x0 - s.offset - cr, x0 - s.offset, nets[o["left"]], w, left_terminal
                )
            )
        else:
            regions[-1].x1 = x0 - s.offset
            regions[-1].heights.append(w)
            regions[-1].terminals.append(left_terminal)
        left = len(regions) - 1
        regions.append(
            _region(
                x1 + s.offset,
                x1 + s.offset + cr,
                nets[o["right"]],
                w,
                RegionTerminal(device_id=o["id"], terminal=o["right"]),
            )
        )
        placed.append((ref, left, len(regions) - 1, x0, x1))
    drawn = [
        ScheduleRegion(
            net=r.net,
            box_dbu=[r.x0, y, r.x1, y + max(r.heights + [cr])],
            boundary_dbu=r.boundary(),
            terminals=r.terminals,
        )
        for r in regions
    ]
    devices = [
        ScheduleDevice(
            id=o["id"],
            net=s.device["terminals"]["G"],
            w_dbu=s.device["w_dbu"],
            l_dbu=s.device["l_dbu"],
            x_dbu=[_edge(drawn[left], 0), _edge(drawn[right], 2)],
            column_dbu=ref,
            channel_dbu=[x0, y, x1, y + s.device["w_dbu"]],
        )
        for (o, s), (ref, left, right, x0, x1) in zip(
            trail.devices, placed, strict=True
        )
    ]
    segments: list[ScheduleSegment] = []
    start = 0
    for k in range(len(placed)):
        if k + 1 == len(placed) or k + 1 in trail.breaks:
            lo, hi = placed[start][1], placed[k][2]
            segments.append(
                ScheduleSegment(
                    x_dbu=[drawn[lo]["box_dbu"][0], drawn[hi]["box_dbu"][2]],
                    devices=devices[start : k + 1],
                    regions=drawn[lo : hi + 1],
                )
            )
            start = k + 1
    access = [
        AccessPoint(
            net=r["net"],
            layer=rules.layer,
            box_dbu=r["box_dbu"],
            device_id=t["device_id"],
            terminal=t["terminal"],
        )
        for r in drawn
        for t in r["terminals"]
    ]
    x_dbu = [drawn[0]["box_dbu"][0], drawn[-1]["box_dbu"][2]] if drawn else [0, 0]
    height = max((r["box_dbu"][3] for r in drawn), default=y) - y
    return ScheduleStrip(
        x_dbu=x_dbu, y_dbu=y, height_dbu=height, segments=segments
    ), access


def schedule_row(row: RowInput, plan: RowPlan) -> RowGeometry:
    """Size both strips of ``plan`` for ``row``.

    Raise RowScheduleError with ``unsupported_pdk``, ``invalid_input``,
    ``invalid_dimension``, ``duplicate_device``, ``narrow_width``,
    ``invalid_plan`` or ``alignment_conflict``.
    """
    pdk, rules = strip_rules(row)
    sized = sized_devices(row, pdk, rules)
    if not isinstance(plan, Mapping) or plan.get("schema_version") != _PLAN:
        raise RowScheduleError("invalid_plan", f"Expected schema_version {_PLAN}")
    if not (
        isinstance(plan.get("rows"), Mapping)
        and isinstance(plan.get("breaks_before"), Mapping)
    ):
        raise RowScheduleError(
            "invalid_plan", "Expected rows and breaks_before keyed by polarity"
        )
    trails = {pol: _fitted(pdk, rules, _rows(pol, plan, sized)) for pol in _POLARITIES}
    index = _columns(trails, _pairs(plan, sized, trails))
    refs = _earliest(*_constraints(trails, index, rules))
    n_strip, n_access = _strip("n", trails["n"], index, refs, rules, 0)
    p_strip, p_access = _strip(
        "p", trails["p"], index, refs, rules, n_strip["height_dbu"] + rules.gap
    )
    strips = {"n": n_strip, "p": p_strip}
    return RowGeometry(
        schema_version="klt.cmos_row.geometry/1",
        bounds_dbu=[
            0,
            0,
            max(s["x_dbu"][1] for s in strips.values()),
            p_strip["y_dbu"] + p_strip["height_dbu"],
        ],
        strips=strips,
        access=n_access + p_access,
    )
