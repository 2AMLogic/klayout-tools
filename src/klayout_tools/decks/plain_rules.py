"""Physical thresholds for plain single-layer rules: those a curated PDK
deck states (:func:`largest_plain_rule_um`) and those a KLayout-script deck's
transcription carries (:func:`script_deck_limits`)."""

from .. import decks
from .asap7_plain_limits import NOMINAL_DBU_UM, PLAIN_LIMITS, Asap7PlainLimit


def largest_plain_rule_um(
    family: str, layer: tuple[int, int] | None, check: str
) -> tuple[float, str] | None:
    """Return the largest plain-rule threshold on ``layer`` for ``check``.

    Considers only plain single-layer rules (``other_layer`` and
    ``derived_layer`` unset) whose layer matches. Returns
    ``(threshold_um, rule_id)`` for the largest matching threshold; ties
    keep deck order. Returns ``None`` when ``layer`` is ``None``, when
    ``family`` has no resolvable deck (``decks.UnknownDeckError``), or when
    the deck holds no matching plain rule for the layer.
    """
    if layer is None:
        return None
    try:
        deck_rules = decks.get_deck(family)
        nominal_dbu_um = decks.get_nominal_dbu(family)
    except decks.UnknownDeckError:
        return None
    best: tuple[float, str] | None = None
    for rule in deck_rules:
        if (
            rule.check == check
            and rule.layer == layer
            and rule.other_layer is None
            and rule.derived_layer is None
        ):
            threshold_um = rule.threshold_dbu * nominal_dbu_um
            if best is None or threshold_um > best[0]:
                best = (threshold_um, rule.id)
    return best


def script_deck_limits(
    name: str,
) -> tuple[float, tuple[Asap7PlainLimit, ...]] | None:
    """Return ``(nominal_dbu_um, limits)`` for a deck whose DRC is a KLayout
    script rather than a curated rule table: the plain minimum area, width
    and spacing it states per routed-metal layer, transcribed in
    :mod:`~klayout_tools.decks.asap7_plain_limits` for the consumers that
    cannot read the DSL.

    ``None`` for a curated-table deck -- those go through
    :func:`~klayout_tools.decks.get_deck` and ``get_nominal_dbu`` -- and for
    an unregistered name, so a caller that fell through
    :class:`~klayout_tools.decks.UnknownDeckError` tells a script deck with
    nothing transcribed from any other family through
    :func:`~klayout_tools.decks.deck_provides`.
    """
    if name == "asap7":
        return NOMINAL_DBU_UM, PLAIN_LIMITS
    return None
