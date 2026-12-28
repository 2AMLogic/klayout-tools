"""Where ``klt place-and-route``'s minimum-area repair reads its floors from.

Split out of ``place_and_route_min_area`` (issue #9447), which owns the
geometry: that module floors every routed-metal polygon against its own
layer's minimum-*area* rule and sizes each patch against the same layer's
minimum *width* and *spacing*, and this one answers which rule, for which
layer, out of which source. Only :func:`plain_layer_limits` and the two skip
reasons cross the boundary back -- each called once, from
:func:`~klayout_tools.place_and_route_min_area.repair_min_area`.

Two sources, chosen by what the resolved PDK family ships:

* a **curated rule table** (``decks.get_deck``: sky130, gf180mcu, sg13g2,
  sg13cmos5l) -- the same ``DrcRule`` set ``klt drc`` judges the geometry
  with, never a private hard-coded threshold;
* a **KLayout-script deck** (ASAP7, ``decks/asap7.drc``). The script is not
  a rule table -- ``get_deck("asap7")`` raises -- so until #9447 the pass
  answered ``status: "skipped"`` for every ASAP7 block, with a reason that
  read as "this PDK has no deck", although the script states
  ``M1.A.1``-``M3.A.1`` and ``M8.A.1``/``M9.A.1``. The pass now reads those
  metals' floors from ``decks.asap7_plain_limits``, a transcription of the
  script's own values that ``tests/test_asap7_plain_limits.py`` holds to
  the script, in place of a DSL reader.

Width and spacing travel with the area floor on either source because the
pass's patch checks are only as strict as those two numbers: at zero they
accept a patch one database unit wide and one database unit from a
neighbour, so an area-only source would trade the area violation for
``*.W.*`` and ``*.S.*`` ones.

A family with neither source degrades the pass to a named skip rather than
raising -- this subsystem's "malformed/absent input never raises"
convention -- and the two reason functions word that skip by what was
actually looked at: never "no curated deck" for a family that does ship a
deck.
"""

from __future__ import annotations

from typing import Any

from .decks import UnknownDeckError, deck_provides, get_deck, get_nominal_dbu
from .decks.plain_rules import script_deck_limits
from .pdk_families import pdk_variant_family

_LayerLimits = dict[tuple[int, int], dict[str, Any]]


def _is_script_deck(family: str) -> bool:
    """Whether ``family``'s DRC is a shipped KLayout DRC-DSL script and not
    a curated rule table (``decks.deck_provides``)."""
    provides = deck_provides(family)
    return "klayout_drc" in provides and "curated_drc" not in provides


def _script_deck_limits(family: str) -> tuple[_LayerLimits, float] | None:
    """:func:`plain_layer_limits`' result for a KLayout-script deck, from
    its transcribed plain limits -- or ``None`` when none are transcribed."""
    table = script_deck_limits(family)
    if table is None:
        return None
    nominal_dbu_um, entries = table
    limits = {
        entry.layer: {
            "area": (entry.area_dbu2, entry.area_rule),
            "width": entry.width_dbu,
            "space": entry.space_dbu,
        }
        for entry in entries
    }
    return limits, nominal_dbu_um


def plain_layer_limits(
    variant: str,
) -> tuple[_LayerLimits, float] | None:
    """``({(layer, datatype): {"area": (min_dbu2, rule_id), "width":
    min_dbu, "space": min_dbu}}, nominal_dbu_um)`` for every layer in
    ``variant``'s resolved family that carries a **plain** minimum-area rule,
    or ``None`` when the family has neither a curated deck nor a transcribed
    plain-limits table.

    From a curated deck this mirrors ``gen_compose_routing._min_area_um2_for_layer`` /
    ``min_width_um_for_layer`` (issues #2072 / #1501) -- same deck, same
    ``other_layer``/``derived_layer`` filters, same "largest matching
    threshold wins" rule -- but collects **every** layer in one pass and
    carries the width/spacing floors alongside, because the repair needs the
    whole set up front and needs all three limits per layer to size a patch
    safely. ``derived_layer`` rules are excluded deliberately: a layer's
    ``*.holes_area.*`` sibling checks the area of an interior *void* of the
    merged region, which drawing more metal can never satisfy.

    A KLayout-script deck supplies the same three limits per layer from
    :func:`~klayout_tools.decks.plain_rules.script_deck_limits` instead. An
    unresolvable family degrades the pass to a no-op rather than raising,
    exactly like both helpers it mirrors.
    """
    family = pdk_variant_family(variant)
    try:
        deck_rules = get_deck(family)
        nominal_dbu_um = get_nominal_dbu(family)
    except UnknownDeckError:
        return _script_deck_limits(family)

    limits: _LayerLimits = {}
    for rule in deck_rules:
        if rule.other_layer is not None or rule.derived_layer is not None:
            continue
        entry = limits.setdefault(rule.layer, {"area": None, "width": 0, "space": 0})
        if rule.check == "area" and rule.area_min_dbu2 is not None:
            if entry["area"] is None or rule.area_min_dbu2 > entry["area"][0]:
                entry["area"] = (rule.area_min_dbu2, rule.id)
        elif rule.check == "width":
            entry["width"] = max(entry["width"], rule.threshold_dbu)
        elif rule.check == "space":
            entry["space"] = max(entry["space"], rule.threshold_dbu)
    return (
        {layer: entry for layer, entry in limits.items() if entry["area"] is not None},
        nominal_dbu_um,
    )


def unresolved_reason(variant: str) -> str:
    """The ``status: "skipped"`` reason for a variant
    :func:`plain_layer_limits` could not resolve, naming what the family
    actually ships."""
    family = pdk_variant_family(variant)
    if _is_script_deck(family):
        return (
            f"deck '{family}' is a KLayout script, which min_area_repair cannot "
            "read: it floors routed metal against curated DRC rule tables and a "
            "script deck's transcribed plain limits only, and neither states a "
            f"minimum-area rule for PDK variant '{variant}'"
        )
    return (
        f"PDK variant '{variant}' resolves to no curated deck, so no "
        "minimum-area rule is available to floor routed metal against"
    )


def no_area_rule_reason(variant: str) -> str:
    """The ``status: "skipped"`` reason for a variant whose source was
    resolved but states no plain minimum-area rule on a routed-net layer."""
    if _is_script_deck(pdk_variant_family(variant)):
        return (
            f"the plain limits transcribed for PDK variant '{variant}' (its deck "
            "is a KLayout script) carry no plain minimum-area rule on any "
            "routed-net layer"
        )
    return (
        f"the curated deck for PDK variant '{variant}' carries no plain "
        "minimum-area rule on any routed-net layer"
    )
