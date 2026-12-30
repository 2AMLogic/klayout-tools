"""The capacitance-only poly model of a parasitics deck (issue #12312).

:class:`~klayout_tools.decks.parasitics.ParasiticsDeck` imports
:class:`PolyCapacitance` from here; a leaf that imports nothing.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar


@dataclass(frozen=True)
class PolyCapacitance:
    """Capacitance rows of a poly conductor whose PDK publishes no poly sheet
    resistance, so a :class:`~klayout_tools.decks.parasitics.LayerRC` (which
    requires one) cannot describe it. ``ParasiticsDeck.poly_capacitance``
    holds it; ``ParasiticsDeck.poly`` must then be ``None``
    (``klt extract --parasitics`` refuses a deck setting both).

    ``cap_area_ff_um2`` and ``cap_perim_ff_um`` are poly-to-substrate, with
    the units of the ``LayerRC`` fields of the same name, charged over poly
    less the recognised MOS gate regions. An explicit ``0.0`` is a model.

    ``sidewall_ff_um`` is the same-layer coupling per micrometre of facing
    edge between two nets' field poly closer than ``sidewall_lookback_um``,
    charged for critical nets only (``metal_sidewalls``' role on a metal).

    ``metal_overlaps_ff_um2`` is index-aligned with the deck's ``metals``:
    entry ``i`` is the plate coupling between poly and ``metals[i]`` per
    square micrometre of overlap with no lower metal between them. ``None``
    or a missing entry is uncurated.
    """

    cap_area_ff_um2: float
    cap_perim_ff_um: float
    sidewall_ff_um: float | None = None
    sidewall_lookback_um: float | None = None
    metal_overlaps_ff_um2: tuple[float | None, ...] = ()
    #: No series-resistance model: poly adds no R and no graph conductor.
    sheet_res_ohm_sq: ClassVar[None] = None
