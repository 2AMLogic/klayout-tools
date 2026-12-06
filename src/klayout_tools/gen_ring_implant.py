"""The implant ``klt gen`` draws over a well tie, shared with ``klt gen-compose``.

A leaf between the ring generators' layer parameters and the compose well-tap
repair (issue #9037), the way :mod:`klayout_tools.gen_plain_rules` shares the
plain-rule lookup: ``gen_layer_params`` resolves the ring implant for the
``klt gen`` ring generators (``_ring_tap_implant_layer`` /
``_ring_implant_margin_um``), and :func:`well_tie_implant` is the public door
``klt gen-compose``'s well-tap repair goes through to draw the same implant
over the tie it draws, so the two cannot drift.
"""

from __future__ import annotations

from typing import Any

from .gen_layer_params import _ring_implant_margin_um, _ring_tap_implant_layer


def well_tie_implant(family: str) -> tuple[Any, float] | None:
    """``(implant, margin_um)`` a tie inside a well carries on ``family``:
    the ``kdb.LayerInfo`` ``klt gen`` draws over a well-tie ring's own tap
    and how far it extends past the tap on every side, or ``None`` where the
    family's tie needs no implant.

    ``family`` is a key of ``PDK_ROLE_LAYERS``; an unknown one raises
    :class:`KeyError`, as every ``_ring_tap_implant_layer`` caller's would.
    """
    implant = _ring_tap_implant_layer(family, well_tie=True)
    if implant is None:
        return None
    return implant, _ring_implant_margin_um(family)
