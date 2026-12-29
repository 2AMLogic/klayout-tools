"""Translate a reported RC topology into SPEF ``*D_NET`` blocks.

Split out of ``extract_spef.py`` (issue #8471) beside :mod:`extract_spef_def`,
which owns SPEF and DEF identifier spelling. This module plans each block's
node topology (:func:`_spef_net_topology_nodes` and :func:`_plan_file_nodes`),
works out the coupling plan the blocks share (:func:`_plan_coupling_and_hubs`),
and formats one block's ``*CONN``/``*CAP``/``*RES`` cards
(:func:`_spef_d_net_block`, :func:`_spef_rc_lines`). ``extract_spef.py``
imports from here and nothing here imports back, so the three modules form a
DAG (``extract_spef_def`` <- ``extract_spef_rc`` <- ``extract_spef``).
"""

from __future__ import annotations

from collections.abc import Container, Mapping, Sequence
from typing import Any

from .extract_base import ExtractError
from .extract_spef_def import (
    _def_spef,
    _net_spef,
    _spef_port_node_name,
    _unescape_spice_safe_net_name,
)

_BlockNodes = tuple[str, str, int]


def _spef_net_topology_nodes(
    spef_net: str, *, hub_differs: bool, port_node_name: str | None = None
) -> _BlockNodes:
    """Plan the two SPEF node identifiers one ``*D_NET`` block's own RC star
    needs -- ``net_node`` (where the DEF-instance-pin legs and (when
    ``hub_differs``) the Gamma-shunt resistor all originate) and ``hub_node``
    (where the net's self- and coupling-capacitance attach) -- plus the next
    free internal-node index a caller should continue numbering from for any
    additional per-block nodes (a distributed ladder's non-middle legs).

    **PR #984's root-cause fix (issue #961), live-verified against a real
    OpenSTA session:** for a *non-port* net, OpenSTA's SPEF reader only
    accepts a **colon-scoped, two-part identifier** -- ``*I <inst>:<pin>``
    or a properly-scoped internal node ``<net>:<N>`` (IEEE 1481-1999's own
    convention for a net's non-pin internal nodes) -- as either endpoint of
    a two-node ``*RES``/coupling ``*CAP`` entry. A *bare*, single-token
    non-port net name is never valid there. Given that, ``net_node`` is a
    fresh internal node ``<net>:1`` by default -- never the bare net name.

    **Issue #961's own residual, live-verified against a real OpenSTA
    session (`docs/cli/place-and-route.md`'s "``*CONN`` device-terminal pin
    correlation" section has the full log):** PR #984's own finding that a
    bare identifier is *never* a valid endpoint turned out to be incomplete
    for *port* nets specifically -- OpenSTA's ``findParasiticNode`` resolves
    a colon-free node through ``Network::findPin`` on the design's own
    top-level pin, not through any net-name lookup, so a bare **port** name
    genuinely does resolve there (confirmed directly against OpenSTA's own
    shipped ``examples/gcd_sky130hd.spef`` test fixture, whose ``*RES 1 clk
    *198:13 ...`` line is exactly this shape) -- see
    :func:`~klayout_tools.extract_spef_def._spef_port_node_name`'s own
    docstring for the full mechanism, including the separate
    bus-bracket-escaping wrinkle a bus-indexed port (``a_in[0]``) needs on
    top of this. Pass ``port_node_name`` (that function's own output,
    restricted to unambiguous port names -- see its docstring) to use it as
    ``net_node`` instead of the ``<net>:1`` default.

    ``hub_node`` is a second, distinct internal node (``<net>:2``) only when
    the net's capacitance hub is not the net's own node (``hub_differs`` --
    the no-device-terminal Gamma-shunt fallback, ``docs/cli/extract.md``'s
    "The model: a star topology" section); when the hub *is* the net's own
    node (a lumped net with at least one device terminal, whatever its
    report ``hub_net`` spelling -- issue #11265), ``hub_node`` is
    simply ``net_node`` (the port's own bare name, when ``port_node_name``
    is given). The Gamma-shunt ``<net>:2`` hub itself is unaffected by
    ``port_node_name`` either way -- it is colon-scoped, resolved through
    ``findNet`` rather than ``findPin``, and issue #951 already
    live-verified that path tolerates a net's name regardless of port
    status.
    """
    net_node = port_node_name if port_node_name is not None else f"{spef_net}:1"
    if hub_differs:
        hub_node = f"{spef_net}:2"
        next_idx = 3
    else:
        hub_node = net_node
        next_idx = 2
    return net_node, hub_node, next_idx


def _is_unique_port(
    net: str,
    port_name_set: Container[str],
    name_counts: Mapping[str, int],
    renamed_ports: Container[str],
) -> bool:
    """A declared port whose name appears exactly once in the report and is
    not a renamed port -- the only nets allowed their own bare name as a
    ``*RES``/``*CAP`` node (see
    :func:`~klayout_tools.extract_spef_def._spef_port_node_name`)."""
    return (
        net in port_name_set
        and name_counts.get(net, 0) == 1
        and net not in renamed_ports
    )


def _hub_differs_from_net(entry: Mapping[str, Any]) -> bool:
    """Whether ``entry``'s capacitance hub is planned as a node apart from
    its primary node (:func:`_spef_net_topology_nodes`'s ``hub_differs``).

    Only the no-device-terminal Gamma-shunt fallback puts the capacitance
    behind the resistor, so only that shape keeps a separate hub. A lumped
    net with device terminals joins its pins and its capacitance on one node
    even when the report's ``hub_net`` spelling differs from ``net`` (a label
    drawn on several nets, see ``_with_deck_net_names``): the hub is still
    the net's own object, and a ``<net>:2`` node there would hang the
    ``*CAP`` off a node nothing else in the block references (issue #11265).
    A distributed ladder keeps the node numbering it had."""
    if entry["hub_net"] == entry["net"]:
        return False
    if entry.get("rc_model", "lumped") == "distributed":
        return True
    return not entry.get("terminals")


def _plan_net_nodes(
    entry: Mapping[str, Any],
    spef_net: str,
    *,
    port_name_set: Container[str],
    name_counts: Mapping[str, int],
    renamed_ports: Container[str],
) -> _BlockNodes:
    """Plan ``entry``'s own ``*D_NET`` node identifiers (see
    :func:`_spef_net_topology_nodes`): the internal ``<net>:<N>`` star, or --
    for an unambiguous port -- the port's own bare name as the primary node
    (issue #961's residual fix)."""
    return _spef_net_topology_nodes(
        spef_net,
        hub_differs=_hub_differs_from_net(entry),
        port_node_name=(
            _spef_port_node_name(entry["net"])
            if _is_unique_port(entry["net"], port_name_set, name_counts, renamed_ports)
            else None
        ),
    )


def _plan_file_nodes(
    entries: Sequence[Mapping[str, Any]],
    *,
    def_net_spellings: Mapping[str, str],
    port_name_set: Container[str],
    name_counts: Mapping[str, int],
    renamed_ports: Container[str],
) -> list[tuple[str, _BlockNodes]]:
    """Plan the topology of each emitted block in report order.

    Single-node lumped islands with the same label share a ``<net>:<N>``
    namespace. Allocate distinct indices after reserving the indices used
    by any Gamma-shunt or distributed block with that spelling, so those
    blocks keep their existing numbering.
    """
    plans: list[tuple[str, _BlockNodes]] = []
    lumped_islands: list[int] = []
    next_indices: dict[str, int] = {}
    for index, entry in enumerate(entries):
        net = entry["net"]
        spef_net = _net_spef(def_net_spellings, net)
        nodes = _plan_net_nodes(
            entry,
            spef_net,
            port_name_set=port_name_set,
            name_counts=name_counts,
            renamed_ports=renamed_ports,
        )
        plans.append((spef_net, nodes))
        if name_counts[net] == 1:
            continue
        net_node, hub_node, next_idx = nodes
        if net_node == hub_node and entry.get("rc_model", "lumped") == "lumped":
            lumped_islands.append(index)
        else:
            # Each ladder terminal uses at most one additional index.
            reserved_end = next_idx + len(entry.get("terminals", ()))
            next_indices[spef_net] = max(next_indices.get(spef_net, 1), reserved_end)

    for index in lumped_islands:
        spef_net, _ = plans[index]
        node_idx = next_indices.get(spef_net, 1)
        next_indices[spef_net] = node_idx + 1
        node = f"{spef_net}:{node_idx}"
        plans[index] = spef_net, (node, node, node_idx + 1)
    return plans


def _spef_rc_lines(
    entry: Mapping[str, Any],
    spef_net: str,
    net_node: str,
    hub_node: str,
    next_node_idx: int,
) -> tuple[list[str], list[str]]:
    """Translate ground caps and resistors, preserving the report's RC topology.

    The lumped model writes one ``*RES`` card that carries resistance: the
    no-device-terminal Gamma-shunt resistor, which sits in the path between
    the pins' node and the capacitance. A lumped net's per-device-terminal
    star legs are not written (issue #11265): nothing sat at their far end,
    so each card claimed wire resistance that no current crossed. The legs
    stay in ``parasitics.nets[].terminals[]`` and in the SPICE netlist."""
    rc_model = entry.get("rc_model", "lumped")
    if rc_model not in ("lumped", "distributed"):
        raise ExtractError(f"--spef: unsupported rc_model {rc_model!r}")

    terminals = entry.get("terminals", [])
    cap_lines: list[str] = []
    res_lines: list[str] = []
    if rc_model == "distributed":
        # The middle leg reuses the original net (pin_order); the other
        # ladder nodes need SPEF-scoped names, just like the hub node does.
        nodes: dict[str, str] = {}
        for terminal in terminals:
            leg = terminal["leg_net"]
            if leg == entry["net"]:
                node = net_node
            else:
                node = f"{spef_net}:{next_node_idx}"
                next_node_idx += 1
            nodes[leg] = node
            cap_lines.append(
                f"{len(cap_lines) + 1} {node} {terminal['capacitance_ff']:.6f}"
            )
        for segment in entry["segments"]:
            # Terminals were already unescaped at the report boundary in
            # the writer; segment endpoints carry the same SPICE spelling.
            a = nodes[_unescape_spice_safe_net_name(segment["net_a"])]
            b = nodes[_unescape_spice_safe_net_name(segment["net_b"])]
            res_lines.append(
                f"{len(res_lines) + 1} {a} {b} {segment['resistance_ohm']:.6f}"
            )
    else:
        cap_lines.append(f"1 {hub_node} {entry['capacitance_ff']:.6f}")
        if hub_node != net_node:
            # No-device-terminal Gamma-shunt fallback (issue #11265): the
            # one lumped-model resistor, bridging the pins' node to the
            # capacitance the planner put behind it.
            res_lines.append(f"1 {net_node} {hub_node} {entry['resistance_ohm']:.6f}")
    return cap_lines, res_lines


def _net_key(entry: Mapping[str, Any]) -> Any:
    """What a net's ``*D_NET`` block and its ``coupled[]`` entries resolve
    by: the net's ``net_id``, unique per net *object* so two same-labelled
    islands stay apart (issue #9516), falling back to the display ``net``
    name for a report that carries no id (the writer's pre-#9516 input)."""
    return entry.get("net_id", entry["net"])


def _plan_coupling_and_hubs(
    entries: Sequence[Mapping[str, Any]],
    node_plans: Sequence[tuple[str, _BlockNodes]],
) -> tuple[dict[Any, list[dict[str, Any]]], dict[Any, str]]:
    """Work out the whole-file plan every ``*D_NET`` block shares.

    ``coupling_by_net`` holds, per net (keyed by :func:`_net_key`), the
    coupling cards to emit in its own block: exactly one per distinct pair
    (issue #760's ``coupled[]``), since ``coupled[]`` reports every pair
    from *both* endpoints
    (``docs/cli/extract.md``'s "Vertical-overlap coupling capacitance"
    section) -- deduplicated by an order-independent key and attached to
    whichever net's block is written first. The key is the pair of net ids,
    so two same-labelled islands each carry only their own couplings
    (issue #9516).

    ``hub_by_net_key`` maps each coupling partner to the hub *node* its own
    block uses (issue #961 defect 2), from the same plan used to render the
    blocks. For a report without ``net_id``s, the first occurrence of a name
    supplies the hub for coupling references to that name."""
    coupling_by_net: dict[Any, list[dict[str, Any]]] = {}
    hub_by_net_key: dict[Any, str] = {}
    seen_pairs: set[frozenset[Any]] = set()
    for entry, (_, nodes) in zip(entries, node_plans, strict=True):
        this_key = _net_key(entry)
        _, hub_node, _ = nodes
        hub_by_net_key.setdefault(this_key, hub_node)
        for coupled in entry.get("coupled", []):
            pair_key = frozenset((this_key, _net_key(coupled)))
            if pair_key in seen_pairs:
                continue
            seen_pairs.add(pair_key)
            coupling_by_net.setdefault(this_key, []).append(coupled)
    return coupling_by_net, hub_by_net_key


def _coupling_cap_lines(
    own_coupling: Sequence[Mapping[str, Any]],
    hub_node: str,
    hub_by_net_key: Mapping[Any, str],
    def_net_spellings: Mapping[str, str],
    first_idx: int,
) -> list[str]:
    """Two-terminal coupling ``*CAP`` cards from ``hub_node`` to each coupled
    net's own hub *node*, numbered from ``first_idx`` (issue #961 defect 2 --
    never the partner's bare name, see :func:`_plan_coupling_and_hubs`)."""
    lines: list[str] = []
    for idx, coupled in enumerate(own_coupling, start=first_idx):
        coupled_hub_node = hub_by_net_key.get(
            _net_key(coupled), _net_spef(def_net_spellings, coupled["net"])
        )
        lines.append(
            f"{idx} {hub_node} {coupled_hub_node} {coupled['capacitance_ff']:.6f}"
        )
    return lines


def _pin_leg_res_lines(
    instance_pins: Sequence[tuple[str, str]], net_node: str, first_idx: int
) -> list[str]:
    """Zero-ohm ``*RES`` legs from ``net_node`` to each correlated DEF instance
    pin, numbered from ``first_idx``, so every real design pin is a resolvable
    node in the RC network. No resistance is apportioned between pins: this
    model has no notion of which pin drives and which loads."""
    return [
        f"{idx} {net_node} {_def_spef(inst)}:{_def_spef(pin)} 0.000000"
        for idx, (inst, pin) in enumerate(instance_pins, start=first_idx)
    ]


def _spef_d_net_block(
    entry: Mapping[str, Any],
    *,
    spef_net: str,
    nodes: _BlockNodes,
    conn_lines: list[str],
    instance_pins: Sequence[tuple[str, str]],
    own_coupling: Sequence[Mapping[str, Any]],
    hub_by_net_key: Mapping[Any, str],
    def_net_spellings: Mapping[str, str],
) -> list[str]:
    """Format one ``*D_NET`` block through its ``*END``: the ``*CONN``
    section (the caller's ``*P`` lines plus one ``*I`` entry per correlated
    instance pin, omitted when empty), the ``*CAP`` cards (self and coupling)
    and the ``*RES`` cards (ladder segments or the Gamma-shunt resistor,
    followed by zero-ohm pin legs; omitted when there are none).

    ``nodes`` is the block's planned ``(net_node, hub_node,
    next_node_idx)``. ``conn_lines`` holds the port-membership ``*P`` entries
    the caller spells; it is not mutated. The block's ``*D_NET`` total is the
    net's own capacitance plus every coupling card emitted here."""
    net_node, hub_node, next_node_idx = nodes
    total_cap_ff = entry["capacitance_ff"] + sum(
        coupled["capacitance_ff"] for coupled in own_coupling
    )
    lines = ["", f"*D_NET {spef_net} {total_cap_ff:.6f}"]
    # Direction is unknown without a LEF pin-direction lookup (the DEF
    # `NETS` section alone does not carry it) -- declared `B`, matching the
    # same "never guessed" posture the `*PORTS`/`*P` entries already follow.
    conn_lines = conn_lines + [
        f"*I {_def_spef(inst)}:{_def_spef(pin)} B" for inst, pin in instance_pins
    ]
    if conn_lines:
        lines.append("*CONN")
        lines += conn_lines

    cap_lines, res_lines = _spef_rc_lines(
        entry, spef_net, net_node, hub_node, next_node_idx
    )
    cap_lines += _coupling_cap_lines(
        own_coupling, hub_node, hub_by_net_key, def_net_spellings, len(cap_lines) + 1
    )
    res_lines += _pin_leg_res_lines(instance_pins, net_node, len(res_lines) + 1)
    lines.append("*CAP")
    lines += cap_lines
    if res_lines:
        lines.append("*RES")
        lines += res_lines
    lines.append("*END")
    return lines
