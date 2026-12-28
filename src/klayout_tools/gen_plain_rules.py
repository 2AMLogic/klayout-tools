"""The plain-layer deck rule lookup ``klt gen`` and ``klt gen-compose`` share.

A leaf between the PDK decks and the generators (issue #9003): it resolves a
variant to its family with :func:`klayout_tools.gen_layer_params.pdk_family`
and reads that family's deck through
:func:`klayout_tools.decks.plain_rules.largest_plain_rule_um`.
``gen_ring_ports`` insets a ring opening's strap window with it and
``gen_compose_layer_rules`` builds its width and spacing floors on it; each
used to carry a private copy of the same body.
"""

from __future__ import annotations

from .decks.plain_rules import largest_plain_rule_um
from .gen_base import GenError
from .gen_layer_params import pdk_family


def min_rule_um_for_layer(
    variant: str, layer: tuple[int, int] | None, check: str
) -> tuple[float, str] | None:
    """Resolve ``variant``, then return its family's largest plain ``check``
    rule on ``layer`` as ``(threshold_um, rule_id)``.

    The one lookup behind ``klt gen``'s ring-opening strap window
    (:func:`klayout_tools.gen_ring_ports._ring_ports`) and ``klt
    gen-compose``'s layer rules
    (:mod:`klayout_tools.gen_compose_layer_rules`), which each used to carry
    a private copy of it (issue #9003). It reads the plain single-layer rule
    the resolved deck holds for ``layer`` -- the rule ``klt drc`` judges a
    shape on that layer with -- and nothing else: a caller's own floors, such
    as the GF180 top-metal via-landing space floor
    ``gen_compose_layer_rules._route_spacing_rule`` substitutes on top of
    this lookup, stay that caller's.

    Returns ``None`` when ``layer`` is ``None``, when ``variant`` does not
    resolve to a supported family (:class:`GenError`), or when the deck holds
    no matching plain rule. The ``(threshold_um, rule_id)`` contract lives on
    :func:`klayout_tools.decks.plain_rules.largest_plain_rule_um`.
    """
    if layer is None:
        return None
    try:
        family = pdk_family(variant)
    except GenError:
        return None
    return largest_plain_rule_um(family, layer, check)
