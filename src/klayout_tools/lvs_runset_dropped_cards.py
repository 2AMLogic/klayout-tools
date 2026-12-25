"""The cards ``klt lvs`` removes from a ``klayout-runset`` reference at the
request's say-so, and the record of them the report carries.

Two request fields remove value-only cards that have no layout counterpart
before the IHP runsets read the reference: ``reference.source_cards``
(independent sources, issue #9316) and, since issue #11087, a
``reference.ideal_passives`` entry ``{"drop": "open" | "short"}`` (an
inductor model's series or parallel loss resistor, say). A match reached by
removing cards must stay visible: each removed card is one warning, never a
status decision. :class:`ReferenceFilter` is what the staging step hands the
report for both -- the echoed policy and the warnings.

A ``"short"`` drop also joins the card's two nets, in the circuit that owns
the card and nowhere else, where ``hints.short_nets.nets`` renames by net
name in every circuit. The join is lexical like the package's other SPICE
pre-passes and reuses the net-tie pass's card lexer and node positions. One
rule keeps a cell's interface intact: a port of the owning circuit (or of
the xschem wrapper top handling will promote, for a top-level card) and a
``.global`` node keep their names, so the card's first node survives unless
the second is such a net, and joining two of them is a request error.

:mod:`klayout_tools.lvs_runset_ideal_passives` validates the dropped card
itself and imports this module; this imports nothing from it.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, NamedTuple

from ._spice_tokens import split_spice_tokens
from .lvs_base import LvsError
from .lvs_runset_net_ties import _cards, _join_card, _subckt_ports, _track
from .lvs_runset_top import promoted_wrapper_name
from .lvs_source_cards import (
    SourceCardFilter,
    _logical_line,
    open_source_card_disclosures,
)

#: Issue #11087: ``reference.ideal_passives`` removed one value-only passive
#: card from the reference before the runset read it (one warning per card).
CATEGORY_REFERENCE_IDEAL_PASSIVE_DROPPED = "reference.ideal_passive_dropped"

#: What a drop entry's ``drop`` says about the card's two nodes, in the
#: ``reference.source_cards`` vocabulary: ``open`` leaves them distinct,
#: ``short`` joins them in the circuit owning the card.
DROPS = ("open", "short")
_OPEN_OUTCOME = "the two nets stay distinct unless something else joins them"


class ReferenceFilter(NamedTuple):
    """What the report needs of the cards removed from a staged reference:
    the ``reference.source_cards`` policy as echoed (``None`` without one)
    and one warning per removed card, each an entry of ``mismatches[]``."""

    policy: dict[str, str] | None
    disclosures: list[dict[str, Any]]


class PendingDrop(NamedTuple):
    """A drop entry matched to its card, held until every other card is
    settled: the card's ``[start, end)`` line span, its owning ``circuit``,
    the ``card`` as the file spells it and the ``treatment``."""

    start: int
    end: int
    circuit: str | None
    card: str
    treatment: str


class DroppedPassive(NamedTuple):
    """One value-only card ``reference.ideal_passives`` dropped (issue
    #11087), spelled as :class:`klayout_tools.lvs_source_cards.SourceCard`
    spells a removed source card: ``circuit`` is ``None`` outside every
    ``.subckt``, ``line`` the one-based source line of the card's first
    physical line, ``action`` the drop's ``"open"``/``"short"`` and
    ``joined`` whether a ``"short"`` rewrote another card of the circuit."""

    element: str
    instance: str
    nodes: list[str]
    circuit: str | None
    line: int
    action: str
    joined: bool


def reference_filter(
    source_cards: SourceCardFilter, dropped: Sequence[dict[str, Any]]
) -> ReferenceFilter:
    """The report's record of every card removed from the staged reference:
    the source-card policy, one warning per removed source card (issue
    #9316) and the dropped passives' warnings (issue #11087)."""
    return ReferenceFilter(
        source_cards.policy,
        open_source_card_disclosures(source_cards.removed) + list(dropped),
    )


def is_drop(binding: Any) -> bool:
    """Whether an ``ideal_passives`` entry is a drop rather than a binding."""
    return isinstance(binding, dict) and "drop" in binding


def drop_treatment(binding: dict) -> str:
    """The treatment a drop entry names; a drop takes no other field."""
    treatment = binding["drop"]
    if treatment not in DROPS:
        raise LvsError(f'drop must be "open" or "short" -- got {treatment!r}')
    extra = binding.keys() - {"drop"}
    if extra:
        raise LvsError("a drop takes no other field: " + ", ".join(sorted(extra)))
    return treatment


def disclosure(record: DroppedPassive, outcome: str) -> dict[str, Any]:
    """The warning reporting one dropped card: what was removed, where, and
    what the request said to do with its nodes."""
    from .lvs_mismatch import _mismatch

    owner = (
        f"reference circuit {record.circuit!r}"
        if record.circuit
        else "the reference's top level"
    )
    return _mismatch(
        CATEGORY_REFERENCE_IDEAL_PASSIVE_DROPPED,
        "warning",
        "request.reference.ideal_passives removed passive card "
        f"{record.instance!r} ({record.element}) on nodes {record.nodes[0]!r} "
        f"and {record.nodes[1]!r} of {owner} (line {record.line}) before the "
        "reference was read and applied the requested treatment "
        f'"{record.action}" to its nodes: {outcome} -- this treatment was '
        "asserted by the request, not read from the reference netlist, so the "
        "passive's own connection was not compared (see docs/cli/lvs.md, "
        "'reference.ideal_passive_dropped')",
        "reference",
        details={
            "element": record.element,
            "instance": record.instance,
            "nodes": list(record.nodes),
            "circuit": record.circuit,
            "line": record.line,
            "action": record.action,
            "joined": record.joined,
        },
    )


def _globals(text: str) -> set[str]:
    """Lower-cased ``.global`` node names of the reference ``text``."""
    seen: set[str] = set()
    for _, raw in _cards(text.split("\n")):
        if raw.lstrip()[0] == ".":
            _track([], [], seen, raw)
    return seen


def _interface_nets(
    text: str, owner: str | None, layout_top: str | None, ref_top: str | None
) -> set[str]:
    """Lower-cased names a scoped join must keep: the ports of the circuit
    ``owner`` -- for a top-level card, of the xschem wrapper top handling will
    promote -- and every ``.global`` node."""
    circuit = owner or promoted_wrapper_name(
        text, layout_top=layout_top, ref_top=ref_top
    )
    ports = {
        port.lower()
        for subckt, declared in _subckt_ports(text, layout_top, ref_top)
        if circuit is not None and subckt.lower() == circuit.lower()
        for port in declared
    }
    return ports | _globals(text)


def _survivor(
    text: str,
    owner: str | None,
    nodes: list[str],
    layout_top: str | None,
    ref_top: str | None,
) -> tuple[str, str]:
    """``(keep, gone)``: the node whose name survives and the one rewritten to
    it. The card's first node survives unless the second is an interface net
    and the first is not; joining two interface nets is refused."""
    interface = _interface_nets(text, owner, layout_top, ref_top)
    first, second = (node.lower() in interface for node in nodes)
    if first and second and nodes[0].lower() != nodes[1].lower():
        raise LvsError(
            'drop "short" would join the interface nets '
            f"{nodes[0]!r} and {nodes[1]!r} (ports or globals of one circuit) "
            '-- drop the card with "open", or name the join in '
            "hints.short_nets.nets, which applies in every circuit"
        )
    return (nodes[1], nodes[0]) if second and not first else (nodes[0], nodes[1])


def _rename_in_scope(lines: list[str], owner: str | None, gone: str, keep: str) -> bool:
    """Rewrite the node ``gone`` to ``keep`` on every card of the circuit
    ``owner`` (``None``: outside every ``.subckt``) and nowhere else; whether
    any changed."""
    members = {gone.lower(): gone, keep.lower(): keep}
    replaced = {gone.lower(): keep}
    scope: list[str] = []
    order: list[str | None] = []
    seen: set[str] = set()
    changed = False
    for start, raw in _cards(lines):
        if raw.lstrip()[0] == ".":
            _track(scope, order, seen, raw)
        elif scope[-1:] == ([owner] if owner else []) and gone.lower() in raw.lower():
            new, renamed = _join_card(raw, members, replaced, seen)
            if renamed:
                lines[start : start + raw.count("\n") + 1] = new.split("\n")
                changed = True
    return changed


def _short_join(
    lines: list[str],
    text: str,
    owner: str | None,
    nodes: list[str],
    layout_top: str | None,
    ref_top: str | None,
) -> tuple[bool, str]:
    """Join a dropped card's two ``nodes`` in their own circuit, rewriting
    ``lines`` in place; whether any other card changed, and the outcome the
    disclosure states. ``text`` is the reference as written, read for the
    circuit's interface nets; ``layout_top`` and ``ref_top`` are the request's
    two top selectors."""
    keep, gone = _survivor(text, owner, nodes, layout_top, ref_top)
    if gone.lower() == keep.lower():
        return False, "no nets were joined: the two nodes are already one net"
    if not _rename_in_scope(lines, owner, gone, keep):
        return False, (
            f"no nets were joined: node {gone!r} has no other connection in "
            "that circuit"
        )
    return True, (
        f"node {gone!r} is rewritten to {keep!r} on every other card of that circuit"
    )


def apply_drops(
    lines: list[str],
    text: str,
    drops: Sequence[PendingDrop],
    layout_top: str | None,
    ref_top: str | None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Remove each dropped card from ``lines`` and join the ``"short"`` ones,
    in file order; one warning per card and one message per refused join.

    Call once every other card has its final spelling, so a join also renames
    a node a binding wrote (a ``substrate``, say) wherever that card sits.
    """
    disclosures: list[dict[str, Any]] = []
    errors: list[str] = []
    for drop in drops:
        instance, *nodes = split_spice_tokens(drop.card)[:3]
        element = instance[0].upper()
        joined, outcome = False, _OPEN_OUTCOME
        # Re-read the card first: an earlier join may have renamed its nodes.
        current = split_spice_tokens(_logical_line(lines, drop.start, True)[1])
        lines[drop.start : drop.end] = [""] * (drop.end - drop.start)
        if drop.treatment == "short":
            try:
                joined, outcome = _short_join(
                    lines, text, drop.circuit, current[1:3], layout_top, ref_top
                )
            except LvsError as exc:
                errors.append(
                    f"line {drop.start + 1}, circuit {drop.circuit or '.TOP'}, "
                    f"{instance} ({element}): {exc}"
                )
                continue
        record = DroppedPassive(
            element,
            instance,
            nodes,
            drop.circuit,
            drop.start + 1,
            drop.treatment,
            joined,
        )
        disclosures.append(disclosure(record, outcome))
    return disclosures, errors
