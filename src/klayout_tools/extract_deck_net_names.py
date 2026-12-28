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

This module reads each net's writer token off the writer itself
(:func:`klayout_tools.extract_netlist_spellings._record_writer_spellings`,
never re-derived), inside the port-alias context the real write runs in,
**before** the deck is opened. ``--safe-spice-names`` then renames the written
deck, and that pass can mint a spelling nothing before it knew (an unsafe port
no report spelling holds, such as a declared pin ``--tie-declared-pins``
appends, is
renamed on the spot), so the tokens are put through the map the pass *finally*
used -- :attr:`~klayout_tools.spice_safe_names.SafeSpiceRenames.nets`
-- only once the deck is written. The finished report's entries are then
re-keyed onto those spellings: a new ``spice_name`` per entry, and ``hub_net``
as the deck spells the hub node for a label drawn on several nets. A net with
a unique label keeps the ``hub_net`` it always had; its deck spelling is the
additive ``spice_name``.

Like the rest of the parasitics subsystem this is a **private implementation
module, not part of the public API**.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from .extract_netlist_spellings import _record_writer_spellings
from .extract_top_cell_pins import spice_port_names
from .spice_safe_names import SafeSpiceRenames, renamed_node_spelling


@dataclass(frozen=True)
class DeckNetSpellings:
    """How the deck spells each net of one circuit.

    ``extracted`` is ``{net_id: spelling}`` for every extracted net, keyed by
    its nonzero ``cluster_id`` -- ``parasitics.nets[].net_id`` -- which no
    alias or rename touches. ``minted`` is ``{report spelling: spelling}`` for
    every parasitic leg/hub node minted after extraction: those carry no
    cluster, but their name is unique in the circuit. ``repeated`` holds the
    ``net_id`` of every extracted net whose label is drawn on more than one
    extracted net of the circuit -- the nets the writer tells apart with a
    ``$<n>`` suffix, and the only ones whose ``hub_net`` follows the deck.

    As probed (:func:`deck_net_spellings`) the spellings are the writer's own
    tokens; :meth:`renamed` puts them through ``--safe-spice-names``'s final
    map to give what the finished deck carries."""

    extracted: dict[int, str]
    minted: dict[str, str]
    repeated: frozenset[int] = frozenset()

    def renamed(self, node_map: Mapping[str, str] | None) -> DeckNetSpellings:
        """These spellings as the finished deck carries them: every token put
        through ``node_map`` -- the complete rename map the safe-name pass
        ended with, :attr:`SafeSpiceRenames.nets
        <klayout_tools.spice_safe_names.SafeSpiceRenames.nets>`, which holds
        the names it minted on the spot as well as the ones it was given.
        ``None`` (no ``--safe-spice-names``) leaves them as written."""
        if node_map is None:
            return self
        return replace(
            self,
            extracted={
                net_id: renamed_node_spelling(token, node_map)
                for net_id, token in self.extracted.items()
            },
            minted={
                name: renamed_node_spelling(token, node_map)
                for name, token in self.minted.items()
            },
        )


def written_net_spellings(netlist: Any, circuit_name: str | None) -> DeckNetSpellings:
    """``circuit_name``'s nets keyed the way a report names them, each with
    the token ``NetlistSpiceWriter`` gives it -- read from the writer itself,
    so a label drawn on several disconnected nets comes back as the distinct
    ``NAME``/``NAME$1``/... the deck carries. Call it inside the port-alias
    context the real write runs in; :func:`deck_net_spellings` does."""
    nets = _record_writer_spellings(netlist).get(circuit_name or "", [])
    return DeckNetSpellings(
        extracted={net_id: token for net_id, _, token in nets if net_id},
        minted={spelling: token for net_id, spelling, token in nets if not net_id},
    )


def _repeated_label_net_ids(circuit: Any) -> frozenset[int]:
    """The ``cluster_id`` of every extracted net of ``circuit`` that shares its
    label with another one. Read from the circuit's own net names, so call it
    outside the port-alias context: an alias renames a duplicate before the
    writer sees it, but the report still names the nets by the one label."""
    if circuit is None:
        return frozenset()
    by_label: dict[str, list[int]] = {}
    for net in circuit.each_net():
        if net.cluster_id:
            by_label.setdefault(net.expanded_name(), []).append(net.cluster_id)
    return frozenset(
        net_id
        for net_ids in by_label.values()
        if len(net_ids) > 1
        for net_id in net_ids
    )


def deck_net_spellings(
    netlist: Any, circuit: Any, aliases: list[tuple[Any, str]]
) -> DeckNetSpellings:
    """:func:`written_net_spellings` for ``circuit`` under the ``aliases`` the
    deck is written with, plus which of its nets repeat a label. The tokens are
    the writer's, not yet renamed: ``--safe-spice-names`` runs on the written
    deck, so :meth:`DeckNetSpellings.renamed` finishes them once it has."""
    repeated = _repeated_label_net_ids(circuit)
    with spice_port_names(netlist, aliases=aliases):
        spellings = written_net_spellings(
            netlist, None if circuit is None else circuit.name
        )
    return replace(spellings, repeated=repeated)


def _with_deck_net_names(
    nets: list[dict[str, Any]], spellings: DeckNetSpellings
) -> list[dict[str, Any]]:
    """``parasitics.nets[]`` with each entry naming its nodes the way the
    written deck does: ``spice_name`` inserted after ``net_id`` -- the deck's
    spelling of ``net``, ``net`` itself unchanged -- and, for a net whose label
    is drawn on several nets, ``hub_net`` replaced by the deck's spelling of
    the hub node.

    A net with a unique label keeps its ``hub_net`` exactly as reported before
    issue #9314: its hub is told apart from every other net's by that name
    already, and its deck spelling is in ``spice_name``.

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
        if net_id in spellings.repeated:
            hub_net = rest["hub_net"]
            rest["hub_net"] = (
                spice_name if hub_net == net else spellings.minted.get(hub_net, hub_net)
            )
        resolved.append(
            {"net": net, "net_id": net_id, "spice_name": spice_name, **rest}
        )
    return resolved


def resolve_deck_net_names(
    spellings: DeckNetSpellings,
    safe_spice_renames: SafeSpiceRenames | None,
    parasitics_report: dict[str, Any],
) -> None:
    """Re-key ``parasitics_report["nets"]`` onto the finished deck's spellings,
    in place: the list is replaced, the entries it held are not touched.
    ``spellings`` is what :func:`deck_net_spellings` probed before the deck was
    opened; ``safe_spice_renames`` is what ``--safe-spice-names`` did to the
    written deck (``None`` without the flag), whose final ``nets`` map renames
    the tokens -- so a reader can pair each entry to the nodes the deck's own
    cards carry (issue #9314)."""
    node_map = None if safe_spice_renames is None else safe_spice_renames.nets
    parasitics_report["nets"] = _with_deck_net_names(
        parasitics_report["nets"], spellings.renamed(node_map)
    )
