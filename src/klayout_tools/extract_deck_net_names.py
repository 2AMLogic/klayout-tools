"""How the written deck spells each net, for the ``parasitics`` report (issue
#9314).

``klt extract --parasitics`` builds its ``parasitics.nets[]`` entries before
the deck is written, naming every net by its bare layout label. The deck does
not: ``NetlistSpiceWriter`` disambiguates a label drawn on several
disconnected nets as ``NAME``, ``NAME$1``, ``NAME$2``, ... (``NAME_1``, ...
once ``--safe-spice-names`` has renamed the deck), and escapes or renames
other spellings besides. A reader attaching the report's per-net R/C to the
deck's nodes by name therefore collapsed those nets: the report said the hub
of four nets was one node while the deck said four.

This module reads each net's deck spelling off the writer itself
(:func:`klayout_tools.extract_netlist_write._record_writer_spellings`, never
re-derived), inside the port-alias context the real write runs in and with
the safe-name rename applied last, then re-keys the finished report's entries
onto those spellings: a new ``spice_name`` per entry, and ``hub_net`` as the
deck spells the hub node.

Like the rest of the parasitics subsystem this is a **private implementation
module, not part of the public API**.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .extract_netlist_write import _record_writer_spellings
from .extract_top_cell_pins import spice_port_names
from .spice_safe_names import renamed_node_spelling


@dataclass(frozen=True)
class DeckNetSpellings:
    """How the finished deck spells each net of one circuit.

    ``extracted`` is ``{net_id: spelling}`` for every extracted net, keyed by
    its nonzero ``cluster_id`` -- ``parasitics.nets[].net_id`` -- which no
    alias or rename touches. ``minted`` is ``{report spelling: spelling}`` for
    every parasitic leg/hub node minted after extraction: those carry no
    cluster, but their name is unique in the circuit.
    """

    extracted: dict[int, str]
    minted: dict[str, str]


def written_net_spellings(netlist: Any, circuit_name: str | None) -> DeckNetSpellings:
    """``circuit_name``'s nets keyed the way a report names them, each with
    the token ``NetlistSpiceWriter`` gives it -- read from the writer itself,
    so a label drawn on several disconnected nets comes back as the distinct
    ``NAME``/``NAME$1``/... the deck carries. Call it inside the port-alias
    context the real write runs in; :func:`deck_net_spellings` does, and
    applies ``--safe-spice-names`` last."""
    nets = _record_writer_spellings(netlist).get(circuit_name or "", [])
    return DeckNetSpellings(
        extracted={net_id: token for net_id, _, token in nets if net_id},
        minted={spelling: token for net_id, spelling, token in nets if not net_id},
    )


def deck_net_spellings(
    netlist: Any,
    circuit: Any,
    aliases: list[tuple[Any, str]],
    net_map: Mapping[str, str] | None,
) -> DeckNetSpellings:
    """:func:`written_net_spellings` for ``circuit`` under the ``aliases`` the
    deck is written with, each token then put through the ``net_map`` rename
    ``--safe-spice-names`` applies to the deck (``None`` leaves them)."""
    with spice_port_names(netlist, aliases=aliases):
        spellings = written_net_spellings(
            netlist, None if circuit is None else circuit.name
        )
    if net_map is None:
        return spellings
    return DeckNetSpellings(
        extracted={
            net_id: renamed_node_spelling(token, net_map)
            for net_id, token in spellings.extracted.items()
        },
        minted={
            name: renamed_node_spelling(token, net_map)
            for name, token in spellings.minted.items()
        },
    )


def _with_deck_net_names(
    nets: list[dict[str, Any]], spellings: DeckNetSpellings
) -> list[dict[str, Any]]:
    """``parasitics.nets[]`` with each entry naming its nodes the way the
    written deck does: ``spice_name`` inserted after ``net_id`` -- the deck's
    spelling of ``net``, ``net`` itself unchanged -- and ``hub_net`` replaced
    by the deck's spelling of the hub node.

    An entry's hub is either the entry's own net object (the star, the
    ladder's middle leg, the reduced network's middle terminal, ``drop-r``),
    which the report spells exactly as it spells ``net``, or a node minted
    into the circuit under a name unique in it (the Gamma-shunt fallback). The
    first resolves with ``spice_name``; the second by that unique name. A net
    the writer did not spell (``spellings`` covers the written circuit only)
    keeps its report spelling."""
    resolved = []
    for entry in nets:
        rest = dict(entry)
        net = rest.pop("net")
        net_id = rest.pop("net_id")
        spice_name = spellings.extracted.get(net_id, net)
        hub_net = rest["hub_net"]
        if hub_net == net:
            rest["hub_net"] = spice_name
        else:
            rest["hub_net"] = spellings.minted.get(hub_net, hub_net)
        resolved.append(
            {"net": net, "net_id": net_id, "spice_name": spice_name, **rest}
        )
    return resolved


def resolve_parasitics_deck_net_names(
    netlist: Any,
    circuit: Any,
    aliases: list[tuple[Any, str]],
    net_map: Mapping[str, str] | None,
    parasitics_report: dict[str, Any],
) -> None:
    """Re-key ``parasitics_report["nets"]`` onto the deck's spellings, in
    place: the list is replaced, the entries it held are not touched. Runs
    before the deck is written, so a reader of the report can pair each entry
    to the nodes the deck actually has (issue #9314)."""
    spellings = deck_net_spellings(netlist, circuit, aliases, net_map)
    parasitics_report["nets"] = _with_deck_net_names(
        parasitics_report["nets"], spellings
    )
