"""Which scope each tied parasitic substrate net has in a written deck (#11838).

ngspice resolves a ``.GLOBAL`` name to the global node even where the same name
is a formal port of the enclosing ``.SUBCKT``, so a card for a net that is also
a port makes the instance's port connection a silent no-op. Each tied net
therefore has exactly one scope in a deck:

- ``"port"``: the ``.SUBCKT`` lists it, the instance line binds it, no card;
- ``"global"``: it is not a port, and the ``.GLOBAL`` card is how a testbench
  reaches it (issue #1503).

The card covers the whole simulation deck, so a port spelled like it anywhere
else in the deck (another top, a child or stub pin) needs
:func:`unshadow_global_ports`. No ``klayout.db`` import.
"""

from __future__ import annotations

import re
from collections.abc import (
    Collection,
    Iterable,
    Iterator,
    Mapping,
    MutableMapping,
    Sequence,
)
from typing import Any

from .extract_base import spice_safe_net_name


def substrate_net_scope(net: Any) -> str:
    """``"port"`` for a ``kdb.Net`` its circuit exposes as a pin, else
    ``"global"``."""
    return "port" if net.pin_count() else "global"


def substrate_node_scope(entries: Iterable[Mapping[str, Any]]) -> str:
    """``substrate_dc_tie.node_scope`` for its ``nets[]``: the scope they all
    share, ``"mixed"`` when they differ, ``"global"`` when there are none."""
    scopes = {entry["scope"] for entry in entries}
    if len(scopes) > 1:
        return "mixed"
    return next(iter(scopes), "global")


def with_deck_nodes(
    block: Mapping[str, Any], renames: Mapping[str, str]
) -> Mapping[str, Any]:
    """A ``parasitics`` block with ``deck_node`` on each substrate tie whose
    node the combined netlist spells differently from its net name."""
    tie = block.get("substrate_dc_tie")
    if not tie or not renames:
        return block
    nets = [
        {**entry, "deck_node": renames[entry["net"].casefold()]}
        if entry["net"].casefold() in renames
        else entry
        for entry in tie["nets"]
    ]
    return {**block, "substrate_dc_tie": {**tie, "nets": nets}}


def global_substrate_nets(
    tied: Iterable[str], circuit: Any, appended_ports: Iterable[str] = ()
) -> list[str]:
    """The members of ``tied`` to declare ``.GLOBAL`` in ``circuit``'s deck:
    those it still holds and does not expose as a port. ``appended_ports`` are
    the ones a later text pass adds to the header (``--tie-declared-pins``)."""
    if circuit is None:
        return []
    ports = {name.casefold() for name in appended_ports}
    present = set()
    for net in circuit.each_net():
        name = spice_safe_net_name(net.expanded_name())
        present.add(name)
        if net.pin_count():
            ports.add(name.casefold())
    return [name for name in tied if name in present and name.casefold() not in ports]


def unshadow_global_ports(
    texts: Sequence[str],
) -> tuple[list[str], list[dict[str, str]]]:
    """``(texts, renames)`` for decks a simulator reads together (or one deck).

    A ``.SUBCKT`` port spelled like a ``.GLOBAL`` name -- another top's
    substrate, or a child or abstract-cell stub pin -- would be overridden by
    the card. Such a formal gets a fresh ``<name>__port``, at the node
    positions of its own subcircuit only. Instance lines bind positionally, so
    no card is added and nothing changes electrically.

    ``renames`` maps each deck's renamed ports, case-folded, to the new
    spelling. A deck with no conflict comes back unchanged.
    """
    declared, used = _global_and_used_names(texts)
    aliases: dict[str, str] = {}  # folded name -> spelling, shared by all decks
    rewritten: list[str] = []
    renames: list[dict[str, str]] = []
    for text in texts:
        edits, renamed = _deck_edits(text, declared, used, aliases)
        rewritten.append(_replace_spans(text, edits))
        renames.append(renamed)
    return rewritten, renames


def _global_and_used_names(texts: Sequence[str]) -> tuple[set[str], set[str]]:
    """Case-folded ``.GLOBAL`` names, and every token, across ``texts``."""
    declared: set[str] = set()
    used: set[str] = set()
    for text in texts:
        for card in _cards(text):
            used.update(token.casefold() for _, token in card)
            if card[0][1].upper() == ".GLOBAL":
                declared.update(token.casefold() for _, token in card[1:])
    return declared, used


def _deck_edits(
    text: str, declared: set[str], used: set[str], aliases: dict[str, str]
) -> tuple[list[tuple[tuple[int, int, int], str]], dict[str, str]]:
    """``(token replacements, renamed ports)`` for one deck."""
    renamed: dict[str, str] = {}
    edits: list[tuple[tuple[int, int, int], str]] = []
    local: dict[str, str] = {}  # the enclosing `.SUBCKT`'s renamed ports
    for card in _cards(text):
        head = card[0][1].upper()
        if head == ".SUBCKT":
            local = {
                token.casefold(): _port_alias(token, used, aliases)
                for _, token in _positional(card[2:])
                if token.casefold() in declared
            }
            renamed.update(local)
            nodes = card[2:]
        elif head == ".ENDS":
            local, nodes = {}, []
        else:
            nodes = _node_tokens(card)
        edits += [
            (span, local[token.casefold()])
            for span, token in nodes
            if token.casefold() in local
        ]
    return edits, renamed


def _port_alias(port: str, used: set[str], aliases: dict[str, str]) -> str:
    """``port``'s new spelling: one no deck already uses."""
    key = port.casefold()
    if key not in aliases:
        alias = f"{port}__port"
        while alias.casefold() in used:
            alias += "_"
        used.add(alias.casefold())
        aliases[key] = alias
    return aliases[key]


def unshadow_global_ports_in_file(path: str) -> None:
    """:func:`unshadow_global_ports` on one written deck."""
    with open(path, encoding="utf-8", newline="") as handle:
        text = handle.read()
    if ".global" not in text.casefold():
        return
    (rewritten,), _ = unshadow_global_ports([text])
    if rewritten != text:
        with open(path, "w", encoding="utf-8", newline="") as handle:
            handle.write(rewritten)


def public_port_names(pins: Iterable[str], declared: Collection[str]) -> list[str]:
    """``pins`` case-folded, each as it was before :func:`unshadow_global_ports`
    renamed it where ``declared`` (another netlist's folded pins) has that name
    and not the pin's own."""
    names = []
    for pin in (pin.lower() for pin in pins):
        base = re.sub(r"__port_*$", "", pin)
        names.append(base if pin not in declared and base in declared else pin)
    return names


#: One token of a card: ``((line, start, end), text)``.
_Token = tuple[tuple[int, int, int], str]


def _cards(text: str) -> Iterator[list[_Token]]:
    """Each card's tokens, ``+`` continuations joined and comments skipped."""
    card: list[_Token] = []
    for number, line in enumerate(text.split("\n")):
        stripped = line.strip()
        if not stripped or stripped.startswith("*"):
            continue
        tokens = [
            ((number, match.start(), match.end()), match[0])
            for match in re.finditer(r"\S+", line)
        ]
        if stripped.startswith("+"):
            span, first = tokens[0]
            if first == "+":
                tokens = tokens[1:]
            else:
                tokens[0] = ((number, span[1] + 1, span[2]), first[1:])
            card += tokens
            continue
        if card:
            yield card
        card = tokens
    if card:
        yield card


def _positional(tokens: Sequence[_Token]) -> list[_Token]:
    """``tokens`` up to the first ``name=value`` parameter."""
    for index, (_, token) in enumerate(tokens):
        if "=" in token or token.upper() == "PARAMS:":
            return list(tokens[:index])
    return list(tokens)


_NUMBER_RE = re.compile(r"[+-]?(\d+\.?\d*|\.\d+)(e[+-]?\d+)?[a-z]*", re.IGNORECASE)


def _node_tokens(card: Sequence[_Token]) -> list[_Token]:
    """The node tokens of an element card as KLayout writes it: never the
    element name, a value, a model or subcircuit name, or a parameter."""
    letter = card[0][1][0].upper()
    words = _positional(card[1:])
    if letter in "XMQD":  # nodes..., model or subcircuit name
        return words[:-1]
    if letter in "RCL":  # nodes..., value[, class name]
        if words and not _NUMBER_RE.fullmatch(words[-1][1]):
            words = words[:-1]
        return words[:-1]
    if letter in "VI":
        return words[:2]
    return []


def _replace_spans(text: str, edits: Iterable[tuple[tuple[int, int, int], str]]) -> str:
    lines = text.split("\n")
    for (number, start, end), alias in sorted(edits, reverse=True):
        lines[number] = lines[number][:start] + alias + lines[number][end:]
    return "\n".join(lines)


def tied_pin_ports(pin_renames: Mapping[str, Any] | None) -> list[str]:
    """The ports ``--tie-declared-pins`` appends to the header after writing."""
    ties = (pin_renames or {}).get("ties") or []
    return [pin for tie in ties for pin in tie["tied_pins"]]


def resolve_substrate_scopes(
    tie: MutableMapping[str, Any], circuit: Any, pin_renames: Mapping[str, Any] | None
) -> list[str]:
    """The tied net names, after setting the ``substrate_dc_tie`` block's
    ``scope``/``node_scope`` from the same :func:`global_substrate_nets` answer
    the deck writer uses, so the report cannot disagree with the deck."""
    names = [entry["net"] for entry in tie["nets"]]
    declared = global_substrate_nets(names, circuit, tied_pin_ports(pin_renames))
    for entry in tie["nets"]:
        entry["scope"] = "global" if entry["net"] in declared else "port"
    tie["node_scope"] = substrate_node_scope(tie["nets"])
    return names
