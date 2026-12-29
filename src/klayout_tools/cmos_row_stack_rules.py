"""The physical stack rules of a complementary CMOS row, in the input DBU.

:func:`stack_rules` resolves what :mod:`klayout_tools.cmos_row_geometry`
draws around the scheduled strips -- the cut sizes, the local-interconnect and
metal rules, the gate landing pad, the implants, the well and the ties -- for
one row input of the sky130 or gf180mcu family. Values the curated deck of the
family transcribes are read from it by rule id and scaled like
``cmos_row_strip_rules`` scales the strip rules; the rest are cited literals:

* sky130: ``sky130A.lydrc`` (open-pdks ``f6eeac7d``) and Magic's
  ``sky130A.tech`` of the same install, which hold the same ids and numbers.
* gf180mcu: the 3.3V rules of the foundry KLayout runset the same open-pdks
  revision installs (``libs.tech/klayout/tech/drc/rule_decks``).

Every distance rounds up to whole DBU, then up to the manufacturing grid, so
no clearance is ever below its rule.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from fractions import Fraction

from .cmos_row import RowError, RowInput
from .cmos_row_strip_rules import Rules, _decimal, _unit, strip_rules
from .decks import TapDistanceSpec, get_deck, get_nominal_dbu

_SKY130_LYDRC = "sky130A.lydrc (open-pdks f6eeac7d)"
_SKY130_TECH = "sky130A.tech (open-pdks f6eeac7d)"
_GF_RUNSET = "gf180mcu_fd_pv rule_decks (open-pdks f6eeac7d): "

#: Deck rule ids of the values each curated deck transcribes.
_DECK_RULES = {
    "sky130": {
        # A fixed 0.17 um: the deck's minimum and maximum coincide for it, and
        # ``mcon.width.1`` (ct.1) fixes the mcon at the same side.
        "cut": "licon1.width.1",
        "cut_space": "mcon.space.1",  # ct.2
        "li_space": "li1.space.1",  # li.3
        "li_enclosure": "li1.enclosing_adjacent.licon1.1",  # li.5, adjacent edges
        "gate_length": "poly.width.1",  # poly.1a
        "poly_space": "poly.space.1",  # poly.2
        "active_space": "diff.space.1",  # difftap.3
        "tap_enclosure": "tap.enclosing_adjacent.licon.1",  # licon.7, opposite edges
        "well_enclosure": "tap.enclosed.nwell.1",  # difftap.10
        "metal_space": "met1.space.1",  # m1.2
        "metal_enclosure": "met1.enclosing_adjacent.mcon.1",  # m1.5, adjacent edges
        "npc_merge": "npc.space.1",  # npc.2: nearer npc shapes are merged
    },
    "gf180mcu": {
        "cut": "contact.width.1",  # CO.1, a fixed 0.22 um
        "cut_space": "contact.space.1",  # CO.2a
        "poly_space": "poly2.space.1",  # PL.3a
        "active_space": "comp.space.1",  # DF.3a
        "tap_enclosure": "comp.enclosing.contact.1",  # CO.4
        "well_enclosure": "nwell.enclosing.comp.1",  # DF.4d
        "metal_space": "metal1.space.1",  # M1.2a
        "route_space": "metal2.space.1",  # M2.2a, the wider of the two metals
        "n_gate_implant": "nplus.enclosing.poly2.1",  # NP.5a
        "p_gate_implant": "pplus.enclosing.poly2.1",  # PP.5a
    },
}
#: The curated rules holding a family's tap reach (DF.13_LV, DF.14_LV); a family
#: without them cites a literal.
_TAP_RULES = {
    "gf180mcu": ("comp.tap_distance.nwell.lv.1", "comp.tap_distance.psub.lv.1")
}

#: Values the curated decks do not transcribe, in micrometres with their ids.
_LITERAL_RULES = {
    "sky130": {
        "npc_margin": ("0.1", "licon.15", _SKY130_LYDRC),
        "well_pdiff": ("0.18", "difftap.8", _SKY130_LYDRC),
        "ndiff_well_space": ("0.34", "difftap.9", _SKY130_LYDRC),
        "implant": ("0.125", "n/psdm.5a and n/psdm.5b", _SKY130_LYDRC),
        "tap_gate_space": ("0.3", "poly.6", _SKY130_LYDRC),
        # The stack draws no areaid.sc, so the standard cells' 0.36 does not apply.
        "gate_width": ("0.42", "difftap.2", _SKY130_LYDRC),
        # The row contract's own latch-up margin; no curated rule holds it.
        "tap_reach": ("6", "row contract", "docs/design/cmos-row-contract.md"),
    },
    "gf180mcu": {
        "gate_length": ("0.28", "PL.2_LV", _GF_RUNSET + "poly2.rb"),
        "gate_width": ("0.22", "DF.2a_LV", _GF_RUNSET + "comp.rb"),
        "well_pdiff": ("0.43", "DF.4c_LV", _GF_RUNSET + "comp.rb"),
        "ndiff_well_space": ("0.43", "DF.16_LV", _GF_RUNSET + "comp.rb"),
        # Metal1 past a contact at a line end or beside a tight edge.
        "cut_metal": ("0.06", "CO.6a and CO.6b", _GF_RUNSET + "contact.rb"),
    },
}
#: M1.3, the minimum Metal1 area in square micrometres (metal.rb).
_GF_METAL1_AREA_UM2 = "0.1444"

#: The manufacturing grid every FEOL vertex must sit on (sky130 ``x.1b``; the
#: gf180mcu decks' ``*.ongrid.1`` rules).
_GRID_UM = "0.005"


@dataclass(frozen=True)
class StackRules:
    """One family's stack rules in the row's DBU, every value on the grid."""

    dbu: Fraction
    grid: int
    #: Whether contacts land on a local interconnect under the first metal
    #: (sky130 licon, li1, mcon, met1) or on that metal (gf180mcu Contact,
    #: Metal1), and whether gate contacts carry an npc shape.
    local_interconnect: bool
    npc: bool
    cut: int
    #: Rail and tie contact pitch: one cut plus the cut spacing.
    rail_pitch: int
    li_space: int
    gate_length: int
    gate_length_rule: str
    gate_width: int
    gate_width_rule: str
    poly_space: int
    active_space: int
    #: The clearance between the first routing metal's shapes.
    met1_space: int
    #: A rail's metal margin around its cut.
    met1_enclosure: int
    npc_margin: int
    npc_merge: int
    #: N-well beyond its n+ tie and beyond the p strip's diffusion.
    well_enclosure: int
    well_pdiff: int
    ndiff_well_space: int
    ndiff_well_rule: str
    implant: int
    #: The p+ substrate tie below the n strip and the n+ well tie above the p
    #: strip, diffusion to diffusion.
    sub_gap: int
    well_gap: int
    #: The lowest Y of the substrate tie and the least gap from the well tie up
    #: to the VDD rail, as the rail's conductors ask.
    sub_floor: int
    vdd_gap: int
    #: Every diffusion point must be nearer than this to its tap.
    tap_reach: int
    tap_reach_um: str
    #: The landing pad's side: a cut enclosed by the margin of the metal on it.
    pad: int
    #: A tie band's height: one contact region, holding a cut by its margin.
    tap_height: int
    #: A rail's metal height: the cut enclosed by the metal margin on both sides.
    rail_height: int


def _grid_up(value: int, grid: int) -> int:
    """Round ``value`` up to a multiple of the manufacturing ``grid``."""
    return math.ceil(value / grid) * grid


def _sky130(v: Mapping, strip: Rules, step: int) -> dict:
    """licon under li1 under mcon under met1, npc on gates, a tap layer."""
    cut, enclosure = v["cut"], v["metal_enclosure"]
    # One grid step over li.5 keeps the pad's enclosure of its cut above the
    # rule whatever the deck's comparison at the limit.
    pad = cut + 2 * (v["li_enclosure"] + step)
    return dict(
        local_interconnect=True,
        npc=True,
        li_space=v["li_space"],
        gate_length=v["gate_length"],
        gate_length_rule="poly.1a",
        gate_width=v["gate_width"],
        gate_width_rule="difftap.2",
        met1_enclosure=enclosure,
        npc_margin=v["npc_margin"],
        npc_merge=v["npc_merge"],
        well_pdiff=v["well_pdiff"],
        ndiff_well_space=v["ndiff_well_space"],
        ndiff_well_rule="difftap.9",
        implant=v["implant"],
        sub_gap=v["active_space"],
        well_gap=v["tap_gate_space"],
        # The rail's li1 stripe sits inside its met1 and binds the ties.
        sub_floor=enclosure + cut + v["li_space"],
        vdd_gap=v["li_space"] + enclosure,
        pad=_grid_up(pad, step),
        rail_height=cut + 2 * enclosure,
    )


def _gf180mcu(v: Mapping, strip: Rules, step: int) -> dict:
    """Contact directly under Metal1, Comp for both diffusion and taps."""
    cut = v["cut"]
    area = math.ceil(Fraction(_GF_METAL1_AREA_UM2) / strip.dbu**2)
    pad = _grid_up(max(math.isqrt(area - 1) + 1, cut + 2 * v["cut_metal"]), step)
    implant = max(v["n_gate_implant"], v["p_gate_implant"])
    # NP.12 / PP.12: a tie's implant may not touch the end cap of a gate of the
    # other type, which reaches ``endcap`` past the strip towards the tie.
    tie_gap = max(v["active_space"], strip.endcap + implant + step)
    return dict(
        local_interconnect=False,
        npc=False,
        li_space=v["metal_space"],
        gate_length=v["gate_length"],
        gate_length_rule="PL.2",
        gate_width=v["gate_width"],
        gate_width_rule="DF.2a",
        met1_enclosure=(pad - cut) // 2,
        npc_margin=0,
        npc_merge=0,
        well_pdiff=v["well_pdiff"],
        ndiff_well_space=v["ndiff_well_space"],
        ndiff_well_rule="DF.16",
        implant=implant,
        sub_gap=tie_gap,
        well_gap=tie_gap,
        # Rail and tie pad stay the wider metal's space apart, so the router's
        # pitch gives each its own track.
        sub_floor=pad + v["route_space"],
        vdd_gap=v["route_space"],
        pad=pad,
        rail_height=pad,
    )


_FAMILIES = {"sky130": _sky130, "gf180mcu": _gf180mcu}


def stack_rules(row: RowInput) -> tuple[Rules, StackRules]:
    """Resolve ``row``'s family's stack rules; raise RowError for another family.

    The strip rules come back as well: the contact region, the gate clearances
    and the field-poly clearance the geometry draws with.
    """
    pdk, strip = strip_rules(row)
    deck = {rule.id: rule for rule in get_deck(pdk)}
    nominal = _decimal(get_nominal_dbu(pdk))
    um = {
        name: Fraction(deck[rule_id].threshold_dbu) * nominal
        for name, rule_id in _DECK_RULES[pdk].items()
    }
    um |= {name: Fraction(value) for name, (value, _, _) in _LITERAL_RULES[pdk].items()}
    specs = [deck[r].region_spec for r in _TAP_RULES.get(pdk, ())]
    reaches = [s.max_distance_um for s in specs if isinstance(s, TapDistanceSpec)]
    if reaches:
        um["tap_reach"] = _decimal(min(reaches))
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
    cut = values["cut"]
    tap = max(strip.contact_region, cut + 2 * values["tap_enclosure"])
    return strip, StackRules(
        dbu=strip.dbu,
        grid=step,
        cut=cut,
        rail_pitch=cut + values["cut_space"],
        poly_space=values["poly_space"],
        active_space=values["active_space"],
        met1_space=values["metal_space"],
        well_enclosure=values["well_enclosure"],
        tap_height=_grid_up(tap, step),
        tap_reach=values["tap_reach"],
        tap_reach_um=str(um["tap_reach"]),
        **_FAMILIES[pdk](values, strip, step),
    )
