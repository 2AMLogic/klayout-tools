"""Map graph ports to emitted terminals and check eligibility for scalar resistance."""

from __future__ import annotations

import math
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

#: Two device-to-graph-terminal distances closer than this (micrometres) are
#: a tie. Graph terminal names round positions to 1e-4 um
#: (``extract_parasitics``), so no finer difference is observable.
_POSITION_TIE_TOL_UM = 1e-4

#: Relative tolerance on a pair resistance: the written network against the
#: solved matrix, and the rows of two ports 0 ohm apart against each other.
PAIR_RESISTANCE_REL_TOL = 1e-6

# Extracted device ID, terminal ID, and geometry port name.
PortOwner = tuple[int, int, str]


def _pair_ownership_mismatch(owners: Sequence[PortOwner]) -> bool:
    """Whether a two-port graph has a grouped terminal or a contested port."""
    claims = set(owners)
    claimed_terminals = {(device, terminal) for device, terminal, _ in claims}
    claimed_ports = {port for _, _, port in claims}
    return len(claims) > len(claimed_terminals) or len(claims) > len(claimed_ports)


def _grouped_terminal_mismatch(
    terminals: Sequence[str],
    owners: Sequence[PortOwner],
    device_count: int,
    external_pins: int,
) -> bool:
    """Check the grouped ports can represent the emitted card terminals and pins."""
    # Only an owned port or an unclaimed device face can supply a device
    # endpoint. An open via still counts towards the graph cap.
    claimed = {name for _, _, name in owners}
    cards = {(device, terminal) for device, terminal, _ in owners}
    free_faces = sum(
        name.startswith("device@") and name not in claimed for name in terminals
    )
    if len(cards) + free_faces != device_count:
        return True
    if external_pins != sum(name.startswith("pin:") for name in terminals):
        return True
    return len(terminals) == 2 and device_count + external_pins != 2


def _with_selected_resistance(
    report: dict[str, Any], *, terminal_mismatch: bool = False
) -> dict[str, Any]:
    """Select a solved pair whose ownership permits two distinct endpoints (#2983)."""
    terminals = report["terminals"]
    pair = report["pair_resistance_ohm"]
    selected: float | None = None
    if terminal_mismatch and report["status"] in ("ok", "skipped"):
        reason = "terminal_mismatch"
    elif report["status"] != "ok":
        reason = f"graph_status_{report['status']}"
    elif len(terminals) != 2:
        reason = "terminal_count_not_two"
    else:
        selected = pair[0][1]
        reason = (
            "pair_resistance_unavailable" if selected is None else "two_terminal_graph"
        )
    if selected is None:
        report["selected_resistance_ohm"] = report["legacy_resistance_ohm"]
        report["resistance_source"] = "legacy"
        report["selected_resistance_split_ohm"] = None
    else:
        report["selected_resistance_ohm"] = selected
        report["resistance_source"] = "graph"
        # The pair's sheet and per-cut parts (issue #11573); absent when the
        # caller built its matrix without them.
        report["selected_resistance_split_ohm"] = (
            {
                "sheet_ohm": report["pair_sheet_resistance_ohm"][0][1],
                "cut_ohm": report["pair_cut_resistance_ohm"][0][1],
            }
            if report.get("pair_sheet_resistance_ohm")
            else None
        )
    report["resistance_source_reason"] = reason
    return report


def _lumped_resistance_ohm(entry: dict[str, Any], emit_selected: bool) -> float:
    """A net's lumped R (issue #4037): the terminal-aware
    ``selected_resistance_ohm`` when ``emit_selected`` and the net's
    ``resistance_source`` is ``"graph"`` (and no MoM-RLC override), else
    ``resistance_ohm``."""
    graph_report = entry.get("resistance_graph")
    if (
        emit_selected
        and graph_report is not None
        and graph_report.get("resistance_source") == "graph"
        and not entry.get("mom_rlc_r_override")
    ):
        return graph_report["selected_resistance_ohm"]
    return entry["resistance_ohm"]


@dataclass(frozen=True)
class TerminalMapping:
    """Graph ports held at each device terminal, and the independent pin if present.

    ``other_pins`` and ``pin_names`` are set for a net written with several
    pins (issue #10720): ``pin_index`` keeps the net object, and the names
    cover ``pin_index`` first, then each of ``other_pins``.
    ``isolated_faces`` are the ports :func:`leave_out_isolated_faces` found on
    a conductor of their own; they stay in their ``device_groups`` entry."""

    device_groups: tuple[tuple[int, ...], ...]
    pin_index: int | None
    other_pins: tuple[int, ...] = ()
    pin_names: tuple[str, ...] = ()
    isolated_faces: tuple[int, ...] = ()

    @property
    def pin_indices(self) -> tuple[int, ...]:
        """Graph index of every pin, the one that keeps the net object first."""
        return () if self.pin_index is None else (self.pin_index, *self.other_pins)

    @property
    def connected_groups(self) -> tuple[tuple[int, ...], ...]:
        """``device_groups`` without the isolated faces."""
        return tuple(
            tuple(port for port in group if port not in self.isolated_faces)
            for group in self.device_groups
        )

    @property
    def graph_indices(self) -> tuple[int, ...]:
        """Representative graph index for each device leg, in emission order."""
        return tuple(group[0] for group in self.connected_groups)


def leave_out_isolated_faces(
    mapping: TerminalMapping,
    graph_terminals: Sequence[str],
    pair_resistance_ohm: Sequence[Sequence[float | None]],
) -> TerminalMapping:
    """Mark each device face that is alone on its conductor while its card
    terminal has another face on the conductor holding every other port
    (issue #10576: a gate's poly past the channel). No other port reaches such
    a face, so it carries no current between the net's terminals.

    Any other disconnected group leaves ``mapping`` as it is, and its null
    pairs refuse the reduction. That includes a one-sided contact (``via@``):
    its card may be what joins two drawn conductors.
    """
    reached = [
        {j for j, value in enumerate(row) if value is not None}
        for row in pair_resistance_ohm
    ]
    isolated = tuple(i for i, ports in enumerate(reached) if ports <= {i})
    connected = set(range(len(reached))).difference(isolated)
    if any(reached[i] != connected for i in connected):
        return mapping
    for face in isolated:
        group = next((g for g in mapping.device_groups if face in g), ())
        if not graph_terminals[face].startswith("device@") or connected.isdisjoint(
            group
        ):
            return mapping
    return replace(mapping, isolated_faces=isolated)


def electrical_nodes(
    pairs: Sequence[Sequence[float | None]], terminals: Sequence[tuple[int, ...]]
) -> list[list[tuple[int, ...]]] | None:
    """Group ``terminals`` (each the ports one card terminal or pin holds) into
    electrical nodes: two of them with ports 0 ohm apart are one node.

    ``None`` when ports 0 ohm apart disagree about their resistance to a third
    port, which no resistor network can produce."""
    ports = [port for terminal in terminals for port in terminal]
    for position, a in enumerate(ports):
        for b in ports[position + 1 :]:
            if pairs[a][b] == 0 and not all(
                math.isclose(
                    pairs[a][port] or 0.0,
                    pairs[b][port] or 0.0,
                    rel_tol=PAIR_RESISTANCE_REL_TOL,
                )
                for port in ports
            ):
                return None
    nodes: list[list[tuple[int, ...]]] = []
    for terminal in terminals:
        joined: list[list[tuple[int, ...]]] = []
        apart: list[list[tuple[int, ...]]] = []
        for node in nodes:
            touches = any(
                pairs[a][b] == 0 for held in node for a in held for b in terminal
            )
            (joined if touches else apart).append(node)
        merged = [held for node in joined for held in node]
        nodes = [*apart, [*merged, terminal]]
    return nodes


def distinct_ports(
    pairs: Sequence[Sequence[float | None]], node: Sequence[tuple[int, ...]]
) -> list[int]:
    """One port of ``node`` per point of the conductor, so that every short
    applied between them has a nonzero resistance to remove."""
    distinct: list[int] = []
    for terminal in node:
        for port in terminal:
            if all(pairs[port][other] != 0 for other in distinct):
                distinct.append(port)
    return distinct


def parse_graph_terminal_position(name: str) -> tuple[float, float] | None:
    """The ``(x_um, y_um)`` encoded in a ``"<kind>@<x>,<y>"`` terminal name,
    or ``None`` for a name that does not encode a position."""
    if "@" not in name:
        return None
    try:
        x_s, y_s = name.rsplit("@", 1)[1].split(",")
        return (float(x_s), float(y_s))
    except ValueError:
        return None


def _graph_span(positions: Sequence[tuple[float, float]]) -> float:
    """The largest pairwise distance among ``positions`` (0.0 for one)."""
    return max(
        (
            math.hypot(ax - bx, ay - by)
            for i, (ax, ay) in enumerate(positions)
            for bx, by in positions[i + 1 :]
        ),
        default=0.0,
    )


def _has_tied_competitor(
    candidates: Sequence[tuple[float, int, int]],
    start: int,
    graph_of: Mapping[int, list[int]],
    taken: set[int],
) -> bool:
    """Whether the candidate at ``start`` is accepted only because of an
    index tie-break: a later candidate within :data:`_POSITION_TIE_TOL_UM`
    of the same distance that shares its device (with a still-free graph
    terminal) or its graph terminal (with a still-unassigned device)."""
    distance, device_index, graph_index = candidates[start]
    for other_distance, other_device, other_graph in candidates[start + 1 :]:
        if other_distance - distance > _POSITION_TIE_TOL_UM:
            return False
        if other_device == device_index and other_graph not in taken:
            return True
        if other_graph == graph_index and other_device not in graph_of:
            return True
    return False


def _owned_groups(
    assigned: Collection[tuple[int, int]],
    graph_terminals: Sequence[str],
    device_count: int,
) -> dict[int, list[int]] | None:
    """A port can belong to one card terminal, and a terminal can own several ports."""
    graph_of: dict[int, list[int]] = {}
    taken: set[int] = set()
    for device, port in sorted(set(assigned)):
        if not (0 <= device < device_count and 0 <= port < len(graph_terminals)):
            return None
        if port in taken or graph_terminals[port].startswith("pin:"):
            return None
        graph_of.setdefault(device, []).append(port)
        taken.add(port)
    return graph_of


def map_device_terminals(
    graph_terminals: Sequence[str],
    device_positions: Sequence[tuple[float, float]],
    *,
    assigned: Collection[tuple[int, int]] = (),
    max_pins: int = 1,
) -> tuple[TerminalMapping | None, str | None]:
    """Keep extracted (device index, graph index) pairs fixed and match the
    remaining terminals by nearest placement. Refuse conflicts, geometric
    ties, or placements farther away than the full graph's span. A net may
    hold up to ``max_pins`` pins, and needs no device once it has two.
    """
    graph_of = _owned_groups(assigned, graph_terminals, len(device_positions))
    if graph_of is None:
        return None, "terminal_mismatch"
    taken = {port for ports in graph_of.values() for port in ports}
    pins = [i for i, name in enumerate(graph_terminals) if name.startswith("pin:")]
    if len(pins) > max_pins:
        return None, "terminal_mismatch"
    taken.update(pins)
    if len(graph_terminals) - len(pins) > len(device_positions):
        # Extra, unclaimed one-sided landings have no external injection.
        # Never use proximity to assign several faces to one card.
        taken.update(
            i for i, name in enumerate(graph_terminals) if name.startswith("via@")
        )
    unmatched = len(device_positions) - len(graph_of)
    if (not device_positions and len(pins) < 2) or (
        len(graph_terminals) - len(taken) != unmatched
    ):
        return None, "terminal_mismatch"
    positions = [parse_graph_terminal_position(name) for name in graph_terminals]
    if any(p is None for p in positions):
        return None, "terminal_mismatch"
    terminal_positions = [p for p in positions if p is not None]
    span = _graph_span(terminal_positions)
    candidates = sorted(
        (
            math.hypot(gx - dx, gy - dy),
            device_index,
            graph_index,
        )
        for device_index, (dx, dy) in enumerate(device_positions)
        if device_index not in graph_of
        for graph_index, (gx, gy) in enumerate(terminal_positions)
        if graph_index not in taken
    )
    for position, (distance, device_index, graph_index) in enumerate(candidates):
        if device_index in graph_of or graph_index in taken:
            continue
        if distance > span or _has_tied_competitor(
            candidates, position, graph_of, taken
        ):
            return None, "terminal_mismatch"
        graph_of[device_index] = [graph_index]
        taken.add(graph_index)
    if len(graph_of) != len(device_positions):
        return None, "terminal_mismatch"
    return (
        TerminalMapping(
            tuple(tuple(graph_of[i]) for i in range(len(device_positions))),
            next(iter(pins), None),
            tuple(pins[1:]),
        ),
        None,
    )


def _map_extracted_terminals(
    graph_terminals: Sequence[str],
    refs: list[Any],
    owners: Sequence[PortOwner],
    external_pins: int,
    *,
    max_pins: int = 1,
) -> tuple[TerminalMapping | None, str | None]:
    from .extract_terminal_topology import _terminal_star_positions_um

    if len(graph_terminals) > len(refs) and external_pins != sum(
        name.startswith("pin:") for name in graph_terminals
    ):
        # Grouping cannot attach an unlocated pin to an arbitrary card.
        return None, "terminal_mismatch"
    assigned: set[tuple[int, int]] = set()
    if owners:
        ref_indices = {
            (ref.device().id(), ref.terminal_id()): i for i, ref in enumerate(refs)
        }
        port_indices = {name: i for i, name in enumerate(graph_terminals)}
        try:
            assigned = {
                (ref_indices[device, pin], port_indices[name])
                for device, pin, name in owners
            }
        except KeyError:
            # A face's owner or its port is absent from the emitted net.
            return None, "terminal_mismatch"
    return map_device_terminals(
        graph_terminals,
        _terminal_star_positions_um(refs),
        assigned=assigned,
        max_pins=max_pins,
    )
