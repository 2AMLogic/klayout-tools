"""Connectivity-derived net anchors for the ``klayout`` engine's compare
(issue #9146).

A regular array -- thousands of identical instances, a memory's bitcells
say -- leaves ``NetlistComparer`` with nets it cannot tell apart by
neighbourhood, and a full-macro compare reaches no verdict. A
``hints.same_nets`` entry pins such a pairing down by hand, but an unnamed
layout net is addressable only by the ``$<cluster id>`` expanded name *its
own* extraction assigns, which no reusable request can state in advance.

``options.derive_net_anchors: true`` derives the anchors inside the compare
instead, from the two prepared top circuits that are both already in memory
after reference flattening. No prior layout, cluster id, intermediate SPICE
or second extraction is involved.

**Method** (``connectivity_refinement``). Each circuit becomes a graph whose
vertices are its nets, its devices and its subcircuit instances. A net
starts in a class given by the top-level pin names it carries that the
other circuit declares too (``_pin_nets_by_name``'s rules drop
repeated-label families and a name two pins share). Every device vertex
carries its device class, every instance its circuit name. Both graphs are
then refined together: each round re-classes a vertex by its current class
and by its edges' sorted ``(role, neighbour class)`` list, until no class
splits further. A role is a terminal name -- source and drain of a MOS
transistor share one, as do both terminals of a two-terminal passive: the
exchanges ``NetlistComparer`` makes itself -- or a subcircuit pin name, with
an ``hints.equivalent_pins`` group sharing one role. Repeated connections
are kept: two terminals of one device on the same net are two edges.

**Tear tolerance** (issue #9179). The refinement is global: a cut wire puts
its two fragments in classes the other side lacks, every vertex next to them
differs next round, and on a circuit whose supply nets touch every cell the
difference reaches every class within a few rounds -- one defect withdrew
all 1,863 anchors of a 256x32 SRAM macro. So a class holding different
numbers of vertices on the two sides contributes no edge to its neighbours'
signatures in that round. Its own vertices still re-class on their own
signatures. Two circuits that refine alike give every class the same count
on both sides, so the rule never fires and an intact layout derives the same
pairs in the same rounds as without it.

**What is asserted.** A final class holding exactly one net on each side is
a pair. A class with several members on either side is a symmetry the
refinement cannot break, one with members on a single side is unmatched (the
defect's own neighbourhood: a cut wire's fragments and what they touch),
and both are left to KLayout. Each pair is asserted with
``NetlistComparer.same_nets(..., must_match=True)`` after the request's own
declarations and anchors, and skips an endpoint either already names, so a
hand-written pair stays the authority on its nets. KLayout decides the
verdict: a refused assertion is reported as ``hints.rejected`` carrying
``details.derived_net_anchor``, and a class left unmatched is a finding only
if the comparer says so -- a top-level pin on a layout net that touches
nothing is not one (issue #9194).

**Budget** (issue #9163). With ``options.compare_timeout_s`` set, the
refinement runs under the same per-pass budget as the compare it precedes.
The deadline is observed after each graph build, at the top of every round
and on both sides of pair collection. An expiry
raises ``CompareTimeout`` for the pass to report as a compare that ran out
of time.

**Disclosures.** ``derived_net_anchors`` in the response is the method and
the asserted pairs of the pass that supplied the verdict, kept apart from
``same_nets_applied``, which stays the caller's declarations. ``--check
--rerun`` replays the opt-in only -- the pairs name nets of one extraction
-- so each run derives its own.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any, NamedTuple

from ._unionfind import UnionFind
from .lvs_base import (
    CATEGORY_TOPOLOGY_NET_ANCHORS_DERIVED,
    DERIVED_NET_ANCHOR_METHOD,
    LvsError,
)
from .lvs_mismatch import _has_interchangeable_terminals, _mismatch

_DERIVED_PAIR_SAMPLE_LIMIT = 20


class _DerivedAnchors(NamedTuple):
    """What one compare pass asserted on the comparer's behalf (issue #9146).

    ``pairs`` are the asserted ``(layout net, reference net)`` expanded
    names, sorted by reference name; ``skipped_occupied`` counts candidates
    whose endpoint a declaration, binding or pin anchor already named;
    ``ambiguous_classes``/``unmatched_classes`` count the net classes left
    to KLayout; ``rounds`` is how long the refinement ran.
    """

    method: str
    pairs: list[tuple[str, str]]
    skipped_occupied: int
    ambiguous_classes: int
    unmatched_classes: int
    rounds: int


class _Side(NamedTuple):
    """One circuit as a refinement graph. The first ``len(nets)`` vertices
    are the nets; each device and each subcircuit instance adds one more."""

    nets: list[Any]
    kinds: list[tuple[Any, ...]]
    edges: list[list[tuple[str, int]]]


class _Candidates(NamedTuple):
    """The refinement's outcome before any occupied endpoint is skipped."""

    pairs: list[tuple[Any, Any]]
    ambiguous_classes: int
    unmatched_classes: int
    rounds: int


def parse_derive_net_anchors(options: Mapping[str, Any], engine: str) -> bool:
    """Resolve ``options.derive_net_anchors`` (issue #9146): ``False`` when
    omitted, the caller's boolean otherwise.

    A non-boolean value is a clean request error, like every other option
    parser. An explicit ``true`` on ``"engine": "netgen"`` is rejected rather
    than silently ignored: the anchors are asserted through
    ``klayout.db``'s ``NetlistComparer.same_nets``, the same hook
    ``request.hints`` is rejected for on that engine. ``false`` is accepted
    on both engines -- it asks for the behaviour netgen already has.
    """
    if "derive_net_anchors" not in options:
        return False
    value = options["derive_net_anchors"]
    if not isinstance(value, bool):
        raise LvsError(
            "options.derive_net_anchors must be a boolean -- true to assert "
            "every net pair a joint connectivity refinement of the two "
            "prepared top circuits finds unique on both sides before "
            "comparing, false to compare without such anchors"
        )
    if value and engine != "klayout":
        raise LvsError(
            "options.derive_net_anchors is only supported for engine "
            "'klayout' -- it is applied through klayout.db's "
            "NetlistComparer.same_nets, the same hook request.hints is "
            "rejected for on the netgen engine (see docs/cli/lvs.md, "
            '"Engine")'
        )
    return value


def _pin_equivalence_roles(hints: Mapping[str, Any]) -> dict[str, dict[str, str]]:
    """``{<circuit name>: {<pin name>: <role>}}`` for ``hints.equivalent_pins``:
    every pin of a group shares the role of the group's alphabetically first
    name, across overlapping groups too. Keys and roles are upper-cased, the
    spelling both sides' readers agree on."""
    roles: dict[str, dict[str, str]] = {}
    for circuit, pin_groups in (hints.get("equivalent_pins") or {}).items():
        groups = UnionFind(min_root=True)
        seen: set[str] = set()
        for pin_group in pin_groups:
            names = [pin.upper() for pin in pin_group]
            seen.update(names)
            for name in names[1:]:
                groups.union(names[0], name)
        roles[circuit.upper()] = {name: groups.find(name) for name in seen}
    return roles


def _terminal_role(device_class: Any, terminal: Any) -> str:
    """``terminal``'s role in the refinement, with the terminals
    ``NetlistComparer`` exchanges freely sharing one role: source and drain
    of a MOS transistor, both terminals of a two-terminal passive. A generic
    ``DeviceClass`` may declare an equivalence the Python API cannot read
    back, so all of its terminals share one role."""
    import klayout.db as kdb

    name = terminal.name.upper()
    if _has_interchangeable_terminals(device_class):
        return "AB" if name in ("A", "B") else name
    if isinstance(
        device_class, (kdb.DeviceClassMOS3Transistor, kdb.DeviceClassMOS4Transistor)
    ):
        return "SD" if name in ("S", "D") else name
    return "" if type(device_class) is kdb.DeviceClass else name


def _add_vertex(
    kinds: list[tuple[Any, ...]],
    edges: list[list[tuple[str, int]]],
    index: Mapping[str, int],
    kind: tuple[Any, ...],
    terminals: Sequence[tuple[str, Any]],
) -> None:
    """Append one device or instance vertex and its edges to the nets its
    terminals touch. A repeated connection stays a repeated edge; an
    unconnected terminal adds none."""
    vertex = len(kinds)
    kinds.append(kind)
    edges.append([])
    for role, net in terminals:
        wire = None if net is None else index.get(net.expanded_name())
        if wire is None:
            continue
        edges[wire].append((role, vertex))
        edges[vertex].append((role, wire))


def _net_vertices(
    nets: Sequence[Any], named: Mapping[str, str], shared_pins: set[str]
) -> _Side:
    """The net vertices of a circuit: one per net, in a class given by the
    shared top-level pin names it carries."""
    kinds: list[tuple[Any, ...]] = []
    edges: list[list[tuple[str, int]]] = []
    for net in nets:
        expanded = net.expanded_name()
        seeds = tuple(sorted(pin for pin in shared_pins if named.get(pin) == expanded))
        kinds.append(("net", seeds))
        edges.append([])
    return _Side(list(nets), kinds, edges)


def _circuit_graph(
    circuit: Any, *, shared_pins: set[str], roles: Mapping[str, Mapping[str, str]]
) -> _Side:
    """``circuit`` as a refinement graph: its nets, then one vertex per
    device (kind: device class) and per subcircuit instance (kind: circuit
    name), each edge labelled with the terminal or pin's role. Names are
    upper-cased: the SPICE reader normalises to upper case and an in-process
    extraction does not."""
    from .lvs_pin_anchors import _pin_nets_by_name

    named = {
        name: net.expanded_name() for name, net in _pin_nets_by_name(circuit)[0].items()
    }
    nets = list(circuit.each_net())
    index = {net.expanded_name(): position for position, net in enumerate(nets)}
    side = _net_vertices(nets, named, shared_pins)
    for device in circuit.each_device():
        device_class = device.device_class()
        _add_vertex(
            side.kinds,
            side.edges,
            index,
            ("device", device_class.name.upper()),
            [
                (
                    _terminal_role(device_class, terminal),
                    device.net_for_terminal(terminal.id()),
                )
                for terminal in device_class.terminal_definitions()
            ],
        )
    for instance in circuit.each_subcircuit():
        cell = instance.circuit_ref()
        merged = roles.get(cell.name.upper(), {})
        _add_vertex(
            side.kinds,
            side.edges,
            index,
            ("cell", cell.name.upper()),
            [
                (
                    merged.get(pin.name().upper(), pin.name().upper()),
                    instance.net_for_pin(pin.id()),
                )
                for pin in cell.each_pin()
            ],
        )
    return side


def _torn_classes(colors: Sequence[Sequence[int]]) -> frozenset[int]:
    """The classes whose sides hold different numbers of vertices
    (issue #9179): a one-sided class, or one a defect has left unequal."""
    counts: dict[int, list[int]] = {}
    for side, side_colors in enumerate(colors):
        for color in side_colors:
            counts.setdefault(color, [0, 0])[side] += 1
    return frozenset(
        color for color, per_side in counts.items() if per_side[0] != per_side[1]
    )


def _refine_round(
    sides: Sequence[_Side],
    colors: Sequence[Sequence[int]],
    torn: frozenset[int],
) -> tuple[list[list[int]], int]:
    """One refinement round: each vertex's new class from its current class
    and its edges' sorted ``(role, neighbour class)`` list, numbered jointly
    across the sides. Returns the new classes and how many there are.

    An edge to a neighbour in a ``torn`` class (``_torn_classes``) adds
    nothing to the signature: that neighbour is where the two circuits
    differ, so the vertices next to it are re-classed on what they still
    share and keep matching. A vertex of a torn class is re-classed on its
    own edges like any other."""
    signatures: dict[Any, int] = {}

    def reclass(side: int, position: int, color: int) -> int:
        neighbours = tuple(
            sorted(
                (role, colors[side][vertex])
                for role, vertex in sides[side].edges[position]
                if colors[side][vertex] not in torn
            )
        )
        return signatures.setdefault((color, neighbours), len(signatures))

    refined = [
        [reclass(side, position, color) for position, color in enumerate(side_colors)]
        for side, side_colors in enumerate(colors)
    ]
    return refined, len(signatures)


def _refine(
    sides: Sequence[_Side], check: Callable[[], None]
) -> tuple[list[list[int]], int]:
    """Refine both sides together until no class splits further. Returns
    each side's final classes and the rounds run. A new class is always
    inside one old class, so the class count strictly rises until then. The
    torn classes are read off the classes each round starts from, so a round
    that changes no class leaves the next round's torn classes unchanged
    too: a stable partition is a fixed point.

    ``check`` (issue #9163) is the pass's deadline checkpoint, observed at
    the top of every round."""
    classes: dict[Any, int] = {}
    colors = [
        [classes.setdefault(kind, len(classes)) for kind in side.kinds]
        for side in sides
    ]
    total = len(classes)
    rounds = 0
    while True:
        check()
        rounds += 1
        refined, found = _refine_round(sides, colors, _torn_classes(colors))
        if found == total:
            return refined, rounds
        colors, total = refined, found


def _unique_pairs(
    sides: Sequence[_Side], colors: Sequence[Sequence[int]], rounds: int
) -> _Candidates:
    """The net classes with exactly one member on each side, as net pairs,
    with a count of the classes left to KLayout."""
    members: dict[int, list[list[int]]] = {}
    for side, (graph, side_colors) in enumerate(zip(sides, colors, strict=True)):
        for position, color in enumerate(side_colors[: len(graph.nets)]):
            members.setdefault(color, [[], []])[side].append(position)
    pairs: list[tuple[Any, Any]] = []
    ambiguous = unmatched = 0
    for layout, reference in members.values():
        if len(layout) == 1 and len(reference) == 1:
            pairs.append((sides[0].nets[layout[0]], sides[1].nets[reference[0]]))
        elif not layout or not reference:
            unmatched += 1
        else:
            ambiguous += 1
    return _Candidates(pairs, ambiguous, unmatched, rounds)


def _derive(
    layout_circuit: Any,
    reference_circuit: Any,
    hints: Mapping[str, Any],
    check: Callable[[], None],
) -> _Candidates:
    """Refine the two prepared top circuits together and return the unique
    net pairs.

    ``check`` (issue #9163) is the pass's deadline checkpoint, observed
    after each graph build and before and after pair collection. Each round
    also checks on entry."""
    from .lvs_pin_anchors import _pin_nets_by_name

    shared = set(_pin_nets_by_name(layout_circuit)[0]) & set(
        _pin_nets_by_name(reference_circuit)[0]
    )
    roles = _pin_equivalence_roles(hints)
    sides = []
    for circuit in (layout_circuit, reference_circuit):
        sides.append(_circuit_graph(circuit, shared_pins=shared, roles=roles))
        check()
    colors, rounds = _refine(sides, check)
    check()
    candidates = _unique_pairs(sides, colors, rounds)
    check()
    return candidates


def apply_derived_net_anchors(
    comparer: Any,
    layout_circuit: Any,
    reference_circuit: Any,
    *,
    hints: Mapping[str, Any],
    occupied: Sequence[tuple[str, str]],
    check: Callable[[], None],
) -> _DerivedAnchors:
    """Derive the anchor pairs and assert each on ``comparer`` (issue #9146).

    ``occupied`` are the ``(layout net, reference net)`` endpoints the
    request already spoke for -- its ``hints.same_nets`` declarations,
    ``hints.constant_nets`` bindings and top-level pin anchors. A candidate
    reusing one on either side is skipped: the caller's own declaration is
    the authority on that net. Returns what was asserted, for the report.

    ``check`` (issue #9163) is the pass's deadline checkpoint, a no-op when
    the request sets no ``options.compare_timeout_s``. The derivation
    observes it between its phases, and it raises ``CompareTimeout`` there
    once the budget is spent, before anything is asserted."""
    candidates = _derive(layout_circuit, reference_circuit, hints, check=check)
    taken = {name for pair in occupied for name in pair}
    pairs: list[tuple[str, str]] = []
    skipped = 0
    for layout_net, reference_net in sorted(
        candidates.pairs,
        key=lambda pair: (pair[1].expanded_name(), pair[0].expanded_name()),
    ):
        names = (layout_net.expanded_name(), reference_net.expanded_name())
        if taken.isdisjoint(names):
            comparer.same_nets(
                layout_circuit, reference_circuit, layout_net, reference_net, True
            )
            pairs.append(names)
        else:
            skipped += 1
    return _DerivedAnchors(
        DERIVED_NET_ANCHOR_METHOD,
        pairs,
        skipped,
        candidates.ambiguous_classes,
        candidates.unmatched_classes,
        candidates.rounds,
    )


def derived_anchor_warnings(derived: _DerivedAnchors | None) -> list[dict[str, Any]]:
    """The single ``severity: "warning"`` ``topology.net_anchors_derived``
    entry for a pass that asserted at least one derived pair, else ``[]``.

    Always a warning: the anchors only remove a degree of freedom the
    comparer could otherwise have used, so they never change ``status`` on
    their own. The entry exists so a ``"match"`` that rests on
    connectivity-derived anchors is distinguishable from one reached by
    topology alone. ``details.pairs`` is truncated to
    :data:`_DERIVED_PAIR_SAMPLE_LIMIT`; ``details.pair_count`` is the exact
    total, and the response's ``derived_net_anchors`` block lists every
    pair.
    """
    if derived is None or not derived.pairs:
        return []
    sample = [
        [layout, reference]
        for layout, reference in derived.pairs[:_DERIVED_PAIR_SAMPLE_LIMIT]
    ]
    return [
        _mismatch(
            CATEGORY_TOPOLOGY_NET_ANCHORS_DERIVED,
            "warning",
            f"{len(derived.pairs)} net pair(s) were asserted before comparing "
            "from a joint connectivity refinement of the two prepared top "
            f"circuits (options.derive_net_anchors, method '{derived.method}'): "
            "each layout net is tied to the reference "
            "net whose pin-seeded neighbourhood is unique on both sides, "
            "which the comparer's topology-only pairing does not otherwise "
            "require. A pair the comparer refuses is reported as "
            "hints.rejected carrying details.derived_net_anchor -- see "
            'docs/cli/lvs.md, "Derived net anchors"',
            "both",
            details={
                "method": derived.method,
                "pairs": sample,
                "pair_count": len(derived.pairs),
                "pairs_truncated": len(sample) < len(derived.pairs),
                "skipped_occupied_count": derived.skipped_occupied,
                "ambiguous_class_count": derived.ambiguous_classes,
                "unmatched_class_count": derived.unmatched_classes,
                "rounds": derived.rounds,
            },
        )
    ]


def derived_net_anchors_block(derived: _DerivedAnchors | None) -> dict[str, Any]:
    """``{"derived_net_anchors": {...}}`` for a run that opted in: the
    method and every asserted pair of the pass that supplied the verdict,
    with the classes left to KLayout counted. ``{}`` otherwise, so a request
    without the option produces a byte-identical report."""
    if derived is None:
        return {}
    return {
        "derived_net_anchors": {
            "enabled": True,
            "method": derived.method,
            "pairs": [[layout, reference] for layout, reference in derived.pairs],
            "pair_count": len(derived.pairs),
            "skipped_occupied_count": derived.skipped_occupied,
            "ambiguous_class_count": derived.ambiguous_classes,
            "unmatched_class_count": derived.unmatched_classes,
            "rounds": derived.rounds,
        }
    }
