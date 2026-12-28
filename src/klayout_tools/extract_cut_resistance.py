"""Per-landing cut-resistance resolution for ``--resistance-graph``
(issue #6917).

``klt extract`` stamps each landing with the per-cut resistance its own
landing type resolves to, in this order:

1. ``--resistance-graph-r-cut`` when given -- one uniform value for every
   landing, ``0.0`` included (an ideal via; the flag's existing semantics);
2. otherwise the deck's selected corner (nominal by default), from its
   poly contact, MOS source/drain contacts and adjacent inter-metal cuts;
3. ``None`` -- the deck curates nothing for that landing type, and the graph
   reports ``via_resistance_unknown`` / ``unsupported`` rather than assuming
   an ideal via.

A leaf module by design (issue #6917): it imports only from ``decks``, adds
no internal import edge, and keeps the resolution table out of the
ratchet-capped ``extract_parasitics`` module.
"""

from __future__ import annotations

from collections.abc import Callable

from .decks import ParasiticsDeck

#: Maps a landing's ``(lower_role, upper_role)`` to its per-cut resistance
#: in ohms, or ``None`` when no source curates that landing type.
CutResistanceResolver = Callable[[str, str], float | None]


def cut_resistance_resolver(
    override_ohm: float | None, deck: ParasiticsDeck | None
) -> CutResistanceResolver:
    """The resolver for one ``--resistance-graph`` request: the explicit
    ``override_ohm`` (``--resistance-graph-r-cut``) uniformly when given,
    otherwise the selected deck coefficient for that pair of conductor roles."""
    if override_ohm is not None:
        return lambda _lower, _upper: override_ohm
    values: dict[tuple[str, str], float] = {}
    if deck is not None:
        for cut in deck.cuts:
            i = cut.lower_metal_index
            values[f"metal{i}", f"metal{i + 1}"] = cut.nominal_ohm
        if deck.poly_contact is not None:
            values["poly", "metal0"] = deck.poly_contact.nominal_ohm
        for role, cut in deck.diffusion_contacts:
            values[role, "metal0"] = cut.nominal_ohm
    return lambda lower, upper: values.get((lower, upper))
