"""Which scope each tied parasitic substrate net has in a written deck (#11838).

ngspice resolves a ``.GLOBAL`` name to the global node even where the same name
is a formal port of the enclosing ``.SUBCKT``, so a card for a net that is also
a port makes the instance's port connection a silent no-op. Each tied net
therefore has exactly one scope in a deck:

- ``"port"``: the ``.SUBCKT`` lists it, the instance line binds it, no card;
- ``"global"``: it is not a port, and the ``.GLOBAL`` card is how a testbench
  reaches it (issue #1503).

The card covers the whole simulation deck, so concatenating decks that give one
name both scopes needs :func:`join_global_scopes`. No ``klayout.db`` import.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from typing import Any

from .extract_base import (
    SUBSTRATE_DC_TIE_RESISTANCE_OHM,
    spice_safe_net_name,
    substrate_tie_written_ohms,
)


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


def join_global_scopes(texts: Sequence[str]) -> tuple[list[str], list[str]]:
    """``(texts, file_cards)`` for decks about to be concatenated.

    A name one deck declares ``.GLOBAL`` and another's ``.SUBCKT`` lists as a
    port would override that port. Every deck declaring it gets a fresh
    ``<name>__global`` in its place, and ``file_cards`` bridge that back to
    node ``<name>``, so a testbench still reaches it there. With no such name,
    ``texts`` come back unchanged and ``file_cards`` is empty.
    """
    declared: list[dict[str, str]] = []  # per deck: folded name -> spelling
    ports: set[str] = set()
    used: set[str] = set()
    for text in texts:
        names: dict[str, str] = {}
        for tokens in _cards(text):
            used.update(token.casefold() for token in tokens)
            if tokens[0].upper() == ".GLOBAL":
                names.update((token.casefold(), token) for token in tokens[1:])
            elif tokens[0].upper() == ".SUBCKT":
                ports.update(token.casefold() for token in tokens[2:])
        declared.append(names)

    rewritten = list(texts)
    file_cards: list[str] = []
    for key in sorted(ports & {key for names in declared for key in names}):
        name = next(names[key] for names in declared if key in names)
        alias = f"{name}__global"
        while alias.casefold() in used:
            alias += "_"
        used.add(alias.casefold())
        for index, names in enumerate(declared):
            if key in names:
                rewritten[index] = _rename_token(rewritten[index], name, alias)
        file_cards += [
            f"R{alias}_bridge {name} {alias} {substrate_tie_written_ohms(0):g}",
            # The deck's own ties are inside its `.SUBCKT`, so the bridged pair
            # would float wherever a testbench instantiates none of them.
            f"R{alias}_dctie {alias} 0 {SUBSTRATE_DC_TIE_RESISTANCE_OHM:g}",
        ]
    return rewritten, file_cards


def _cards(text: str) -> Iterator[list[str]]:
    """Each card's tokens, ``+`` continuations joined and comments skipped."""
    card: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("*"):
            continue
        if line.startswith("+"):
            card += line[1:].split()
            continue
        if card:
            yield card
        card = line.split()
    if card:
        yield card


def _rename_token(text: str, name: str, alias: str) -> str:
    """Replace the whole token ``name`` on every non-comment line."""
    token = re.compile(rf"(?<!\S){re.escape(name)}(?!\S)", re.IGNORECASE)
    return "\n".join(
        line if line.lstrip().startswith("*") else token.sub(lambda _: alias, line)
        for line in text.split("\n")
    )
