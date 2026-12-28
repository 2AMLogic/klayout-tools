"""The physical stack rules of a complementary CMOS row, in the input DBU.

:func:`stack_rules` resolves what :mod:`klayout_tools.cmos_row_geometry`
draws around the scheduled strips -- the cut sizes, the local-interconnect and
metal1 rules, the gate landing pad, the implants, the well and the ties -- for
one row input. Values the curated sky130 deck transcribes are read from it by
rule id and scaled like ``cmos_row_strip_rules`` scales the strip rules; the
rest are cited literals of ``sky130A.lydrc`` (open-pdks ``f6eeac7d``) and of
Magic's ``sky130A.tech`` of the same install, which hold the same ids and
numbers. Every distance rounds up to whole DBU, then up to the manufacturing
grid, so no clearance is ever below its rule.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from fractions import Fraction

from .cmos_row import RowError, RowInput
from .cmos_row_strip_rules import Rules, _decimal, _unit, strip_rules
from .decks import get_deck, get_nominal_dbu

_SKY130_LYDRC = "sky130A.lydrc (open-pdks f6eeac7d)"
_SKY130_TECH = "sky130A.tech (open-pdks f6eeac7d)"

#: Deck rule ids of the values the curated sky130 deck transcribes.
_DECK_RULES = {
    # A fixed 0.17 um: the deck's minimum and maximum coincide for it, and
    # ``mcon.width.1`` (ct.1) fixes the mcon at the same side.
    "cut": "licon1.width.1",
    "mcon_space": "mcon.space.1",  # ct.2
    "li_width": "li1.width.1",  # li.1
    "li_space": "li1.space.1",  # li.3
    "li_enclosure": "li1.enclosing_adjacent.licon1.1",  # li.5, two adjacent edges
    "poly_width": "poly.width.1",  # poly.1a
    "poly_space": "poly.space.1",  # poly.2
    "difftap_space": "diff.space.1",  # difftap.3
    "tap_enclosure": "tap.enclosing_adjacent.licon.1",  # licon.7, opposite edges
    "well_enclosure": "tap.enclosed.nwell.1",  # difftap.10
    "met1_width": "met1.width.1",  # m1.1
    "met1_space": "met1.space.1",  # m1.2
    "met1_enclosure": "met1.enclosing_adjacent.mcon.1",  # m1.5, two adjacent edges
    "npc_width": "npc.width.1",  # npc.1
    "npc_merge": "npc.space.1",  # npc.2: nearer npc shapes are merged
}

#: Values the curated deck does not transcribe, in micrometres with their ids.
_LITERAL_RULES = {
    "poly_field_tap": ("0.055", "poly.5", _SKY130_LYDRC),
    "gate_licon_space": ("0.235", "licon.9 + psdm.5a", _SKY130_TECH),
    "npc_margin": ("0.1", "licon.15", _SKY130_LYDRC),
    "npc_space": ("0.09", "npc.4 and licon.13", _SKY130_LYDRC),
    "well_pdiff": ("0.18", "difftap.8", _SKY130_LYDRC),
    "ndiff_well_space": ("0.34", "difftap.9", _SKY130_LYDRC),
    "ptap_well_space": ("0.13", "difftap.11", _SKY130_LYDRC),
    "implant": ("0.125", "n/psdm.5a and n/psdm.5b", _SKY130_LYDRC),
    "implant_width": ("0.38", "nsdm.1 and psdm.1", _SKY130_LYDRC),
    "tap_gate_space": ("0.3", "poly.6", _SKY130_LYDRC),
    # The stack draws no areaid.sc, so the standard cells' 0.36 does not apply.
    "gate_width": ("0.42", "difftap.2", _SKY130_LYDRC),
}

#: The manufacturing grid every FEOL vertex must sit on (``x.1b``).
_GRID_UM = "0.005"


@dataclass(frozen=True)
class StackRules:
    """One family's stack rules in the row's DBU, every value on the grid."""

    dbu: Fraction
    grid: int
    cut: int
    mcon_space: int
    li_width: int
    li_space: int
    li_enclosure: int
    poly_width: int
    poly_space: int
    difftap_space: int
    tap_enclosure: int
    well_enclosure: int
    met1_width: int
    met1_space: int
    met1_enclosure: int
    npc_width: int
    npc_merge: int
    poly_field_tap: int
    gate_licon_space: int
    npc_margin: int
    npc_space: int
    well_pdiff: int
    ndiff_well_space: int
    ptap_well_space: int
    implant: int
    implant_width: int
    tap_gate_space: int
    gate_width: int
    #: The landing pad's side: a cut enclosed by the local-interconnect margin.
    pad: int
    #: A tie band's height: one contact region, holding a cut by the licon.7 margin.
    tap_height: int
    #: A rail's metal1 height: the cut enclosed by the met1 margin on both sides.
    rail_height: int
    #: Rail mcon pitch: one cut plus the cut spacing.
    rail_pitch: int


def _grid_up(value: int, grid: int) -> int:
    """Round ``value`` up to a multiple of the manufacturing ``grid``."""
    return math.ceil(value / grid) * grid


def stack_rules(row: RowInput) -> tuple[Rules, StackRules]:
    """Resolve ``row``'s family's stack rules; raise RowError for another family.

    The strip rules come back as well: the contact region, the gate clearances
    and the field-poly clearance the geometry draws with.
    """
    pdk, strip = strip_rules(row)
    if pdk != "sky130":
        raise RowError(
            "unsupported_pdk", f"No row stack rules for {pdk!r}; only sky130 is mapped"
        )
    deck = {rule.id: rule for rule in get_deck(pdk)}
    nominal = _decimal(get_nominal_dbu(pdk))
    um = {
        name: Fraction(deck[rule_id].threshold_dbu) * nominal
        for name, rule_id in _DECK_RULES.items()
    }
    um |= {name: Fraction(value) for name, (value, _, _) in _LITERAL_RULES.items()}
    grid = Fraction(_GRID_UM) / strip.dbu
    if grid.denominator != 1:
        raise RowError(
            "unsupported_scale",
            f"dbu_um {strip.dbu} does not divide the {_GRID_UM} um manufacturing grid",
        )
    step = int(grid)
    values = {
        name: _grid_up(_unit(value, strip.dbu), step) for name, value in um.items()
    }
    # One grid step over li.5 keeps the pad's enclosure of its cut above the
    # rule whatever the deck's comparison at the limit.
    pad = values["cut"] + 2 * (values["li_enclosure"] + step)
    tap = max(strip.contact_region, values["cut"] + 2 * values["tap_enclosure"])
    return strip, StackRules(
        dbu=strip.dbu,
        grid=step,
        pad=_grid_up(pad, step),
        tap_height=_grid_up(tap, step),
        rail_height=values["cut"] + 2 * values["met1_enclosure"],
        rail_pitch=values["cut"] + values["mcon_space"],
        **values,
    )
