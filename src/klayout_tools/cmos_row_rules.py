"""The M1/M2 rules a complementary CMOS row grid is derived from.

One cited table per PDK family (``sky130A``; ``gf180mcuA`` to ``gf180mcuD``)
holds every rule :mod:`klayout_tools.cmos_row_grid` models on the two routing
metals and their cut. Rules the curated deck transcribes are read from it by
deck rule id; the wide-metal and end-of-line rules are literals cited here
because ``DrcRule`` cannot express their predicates.
``tests/test_cmos_row_rules.py`` pins the two together.

Model
-----
* **Wire.** ``width`` is the plain minimum (sky130 ``m1.1`` / ``m2.1``,
  gf180mcu ``M1.1`` / ``M2.1``); a caller may ask for more.
* **Space by width.** A rectangle is *wide* when its shorter side is over the
  family threshold -- sky130 3 um (``huge_m1 = m1.sized(-1.5).sized(1.5)``: a
  shape eroded by 1.5 um per side survives), gf180mcu 10 um (length and
  width) -- and the wide-metal space (sky130 ``m1.3ab`` / ``m2.3ab``, gf180mcu
  ``M1.2b`` / ``M2.2b``) replaces the plain one when **either** shape is wide.
  The opening acts on the union of the blocking metal. A rectangle exactly
  at the threshold erodes away.
* **Landing pad.** The fixed via square grown on **all four sides** by the
  largest enclosure-family value on that metal: sky130 ``via.5a`` / ``m2.5``
  (0.085 um on two adjacent edges) over ``via.4a`` / ``m2.4`` (0.055 um);
  gf180mcu ``V1.3c`` / ``V1.4b`` (0.06 um at the line end of metal under
  0.34 um wide) and ``V1.3d`` / ``V1.4c`` (0.06 um beside a side under
  0.04 um) over ``V1.3a`` (0.0 um) / ``V1.4a`` (0.01 um). A direction-aware
  pad is smaller but needs the router's wire directions; this one keeps a via
  legal however the wire turns or ends there.
* **Pitch.** The largest ``pad + space`` over the two metals, or ``via + via
  space``: any two adjacent tracks clear each other with wires or pads, on
  either metal and in either direction.
* **Rounding.** Every rule distance rounds **up** to whole DBU, so no
  clearance or enclosure is ever below its rule. Vertex positions must
  also lie on the PDK manufacturing grid. The cut fixes the common centre
  lattice for the two wires and pads. Default widths and pitch round up to
  fit it, and an incompatible exact width or scale raises a named error.
* **Area.** ``area`` is the minimum area of one merged shape on the metal
  (sky130 ``m1.6`` / ``m2.6``; gf180mcu ``M1.3`` / ``M2.3``, 0.1444 um²),
  rounded up to whole square DBU; ``hole_area`` is that of a void inside one
  (sky130 ``m1.7`` / ``m2.7``). The router checks both, and ``min_width``.
* **Not modelled.** Same-net merging and via arrays, and every rule of any
  layer other than the two metals and the cut.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from fractions import Fraction
from typing import TypedDict

from .cmos_row import RowError
from .decks import get_deck, get_nominal_dbu

_OPEN_PDKS = "f6eeac7d"
_SKY130_LYDRC = f"fossi-foundation/open-pdks@{_OPEN_PDKS}:sky130/klayout/sky130.lydrc"
_SKY130_MR = (
    "fossi-foundation/mpw_precheck@86b7362d:checks/tech-files/sky130A_mr.drc "
    f"(installed by open-pdks {_OPEN_PDKS} as libs.tech/klayout/drc/sky130A_mr.drc)"
)
_GF_DRM = "google/gf180mcu-pdk@de3240d:docs/physical_verification/design_manual"
_GF_METAL_CSV = f"{_GF_DRM}/tables_clear/22_Metaln_58.csv"
_GF_VIA_CSV = f"{_GF_DRM}/tables_clear/23_Vian_59.csv"
_GF_RUNSET = (
    "google/globalfoundries-pdk-libs-gf180mcu_fd_pv at open-pdks "
    f"{_OPEN_PDKS}:libs.tech/klayout/tech/drc/rule_decks"
)
_PAD_NOTE = "the landing pad applies it on every side"
_AREA_NOTE = "square micrometres; a routed path's metal is the router's check"
_METALS = ("m1", "m2")


class RuleRef(TypedDict):
    """One modelled rule: its official id, value in this row's DBU and citation."""

    id: str
    value_um: float
    value_dbu: int
    threshold_um: float | None
    deck: str | None
    source: str
    variant: str
    note: str


@dataclass(frozen=True)
class LayerRules:
    """One metal's numbers in the row's DBU."""

    name: str
    width: int
    space: int
    wide_space: int
    wide_threshold: Fraction
    pad: int
    #: Minimum area of one merged shape, in square DBU.
    area: int
    min_width: int  # the rule's; ``width`` above is what wires draw
    hole_area: int

    def gap(self, extent_dbu: int, other_dbu: int = 0) -> int:
        """Minimum space imposed by either metal shape's shorter side."""
        if max(extent_dbu, other_dbu) > self.wide_threshold:
            return self.wide_space
        return self.space


@dataclass(frozen=True)
class ResolvedRules:
    """The family's rules resolved for one row scale and wire widths."""

    layers: dict[str, LayerRules]
    via: int
    via_space: int
    pitch: int
    grid_step: int
    refs: list[RuleRef]


@dataclass(frozen=True)
class _Rule:
    id: str
    source: str
    deck: str | None = None
    value: str | None = None
    note: str = ""


@dataclass(frozen=True)
class _Metal:
    layer: tuple[int, int]
    width: _Rule
    space: _Rule
    wide: _Rule
    wide_threshold: str
    enclosures: tuple[_Rule, ...]
    area: _Rule
    holes: _Rule | None = None


@dataclass(frozen=True)
class RowRuleFamily:
    """One family's cited table: its variants, two metals and the via between them."""

    variants: tuple[str, ...]
    metals: tuple[_Metal, _Metal]
    via_layer: tuple[int, int]
    via_size: _Rule
    via_space: _Rule
    grids: tuple[_Rule, ...]


_SKY130 = RowRuleFamily(
    variants=("sky130A",),
    metals=(
        _Metal(
            layer=(68, 20),
            width=_Rule("m1.1", _SKY130_LYDRC, deck="met1.width.1"),
            space=_Rule("m1.2", _SKY130_LYDRC, deck="met1.space.1"),
            wide=_Rule(
                "m1.3ab",
                _SKY130_MR,
                value="0.28",
                note="met1 space to met1 over 3 um wide, wide to wide or narrow",
            ),
            wide_threshold="3",
            enclosures=(
                _Rule("via.4a", _SKY130_MR, deck="met1.enclosing.via.1"),
                _Rule(
                    "via.5a",
                    _SKY130_MR,
                    deck="met1.enclosing_adjacent.via.1",
                    note="no two adjacent met1 edges under this; " + _PAD_NOTE,
                ),
            ),
            area=_Rule("m1.6", _SKY130_MR, deck="met1.area.1", note=_AREA_NOTE),
            holes=_Rule("m1.7", _SKY130_MR, deck="met1.holes_area.1", note=_AREA_NOTE),
        ),
        _Metal(
            layer=(69, 20),
            width=_Rule("m2.1", _SKY130_MR, deck="met2.width.1"),
            space=_Rule("m2.2", _SKY130_MR, deck="met2.space.1"),
            wide=_Rule(
                "m2.3ab",
                _SKY130_MR,
                value="0.28",
                note="met2 space to met2 over 3 um wide, wide to wide or narrow",
            ),
            wide_threshold="3",
            enclosures=(
                _Rule("m2.4", _SKY130_MR, deck="met2.enclosing.via.1"),
                _Rule(
                    "m2.5",
                    _SKY130_MR,
                    deck="met2.enclosing_adjacent.via.1",
                    note="no two adjacent met2 edges under this; " + _PAD_NOTE,
                ),
            ),
            area=_Rule("m2.6", _SKY130_MR, deck="met2.area.1", note=_AREA_NOTE),
            holes=_Rule("m2.7", _SKY130_MR, deck="met2.holes_area.1", note=_AREA_NOTE),
        ),
    ),
    via_layer=(68, 44),
    via_size=_Rule("via.1a", _SKY130_MR, deck="via.width.1", note="fixed size"),
    via_space=_Rule("via.2", _SKY130_MR, deck="via.space.1"),
    # One native rule ID and grid for all three layers.
    grids=(
        _Rule(
            "x.1b", _SKY130_LYDRC, deck="via.ongrid.1", note="M1, M2 and via vertices"
        ),
    ),
)

_GF180MCU = RowRuleFamily(
    variants=("gf180mcuA", "gf180mcuB", "gf180mcuC", "gf180mcuD"),
    metals=(
        _Metal(
            layer=(34, 0),
            width=_Rule("M1.1", _GF_METAL_CSV, deck="metal1.width.1"),
            space=_Rule("M1.2a", _GF_METAL_CSV, deck="metal1.space.1"),
            wide=_Rule(
                "M1.2b",
                f"{_GF_RUNSET}/metal.rb",
                value="0.30",
                note="Metal1 space to wide Metal1: length and width over 10 um, "
                "an opening by 10 um in each axis",
            ),
            wide_threshold="10",
            enclosures=(
                _Rule("V1.3a", f"{_GF_RUNSET}/via.rb", deck="metal1.enclosing.via1.1"),
                _Rule(
                    "V1.3c",
                    f"{_GF_RUNSET}/via.rb",
                    value="0.06",
                    note="at the line end of metal under 0.34 um wide; " + _PAD_NOTE,
                ),
                _Rule(
                    "V1.3d",
                    f"{_GF_RUNSET}/via.rb",
                    deck="metal1.via_side_overlap.via1.1",
                    note="beside a side under 0.04 um; " + _PAD_NOTE,
                ),
            ),
            area=_Rule(
                "M1.3", f"{_GF_RUNSET}/metal.rb", value="0.1444", note=_AREA_NOTE
            ),
        ),
        _Metal(
            layer=(36, 0),
            width=_Rule("M2.1", _GF_METAL_CSV, deck="metal2.width.1"),
            space=_Rule("M2.2a", _GF_METAL_CSV, deck="metal2.space.1"),
            wide=_Rule(
                "M2.2b",
                f"{_GF_RUNSET}/metal.rb",
                value="0.30",
                note="Metal2 space to wide Metal2: length and width over 10 um, "
                "an opening by 10 um in each axis",
            ),
            wide_threshold="10",
            enclosures=(
                _Rule("V1.4a", f"{_GF_RUNSET}/via.rb", deck="metal2.enclosing.via1.1"),
                _Rule(
                    "V1.4b",
                    f"{_GF_RUNSET}/via.rb",
                    value="0.06",
                    note="at the line end of metal under 0.34 um wide; " + _PAD_NOTE,
                ),
                _Rule(
                    "V1.4c",
                    f"{_GF_RUNSET}/via.rb",
                    deck="metal2.via_side_overlap.via1.1",
                    note="beside a side under 0.04 um; " + _PAD_NOTE,
                ),
            ),
            area=_Rule(
                "M2.3", f"{_GF_RUNSET}/metal.rb", value="0.1444", note=_AREA_NOTE
            ),
        ),
    ),
    via_layer=(35, 0),
    via_size=_Rule("V1.1", _GF_VIA_CSV, deck="via1.width.1", note="fixed size"),
    via_space=_Rule("V1.2a", _GF_VIA_CSV, deck="via1.space.1"),
    grids=tuple(
        _Rule(f"{stem}_OFFGRID", f"{_GF_RUNSET}/geom.rb", deck=f"{stem}.ongrid.1")
        for stem in ("metal1", "metal2", "via1")
    ),
)

#: The families a row grid can be derived for, keyed by deck name.
ROW_RULE_FAMILIES: dict[str, RowRuleFamily] = {"sky130": _SKY130, "gf180mcu": _GF180MCU}


def to_dbu(value: Fraction, dbu: Fraction) -> int:
    """A rule distance in whole DBU, rounded up so it never shrinks."""
    return math.ceil(value / dbu)


def _deck_value(
    rule: _Rule,
    deck: Mapping,
    nominal: Fraction,
    *,
    square: bool = False,
    grid: bool = False,
) -> Fraction:
    found = deck.get(rule.deck)
    if found is not None:
        if grid:
            if (
                found.check == "ongrid"
                and found.grid_um is not None
                and found.grid_um > 0
            ):
                return Fraction(str(found.grid_um))
        else:
            raw = found.area_min_dbu2 if square else found.threshold_dbu
            if raw is not None:
                return Fraction(raw) * nominal ** (2 if square else 1)
    raise RowError(
        "deck_rule_mismatch",
        f"Curated deck rule {rule.deck!r} for {rule.id} lacks its dimension",
    )


def _values(family: RowRuleFamily, pdk: str) -> dict[_Rule, Fraction]:
    """Exact micrometres (square micrometres for an area) of every modelled rule."""
    deck = {rule.id: rule for rule in get_deck(pdk)}
    nominal = Fraction(str(get_nominal_dbu(pdk)))
    out: dict[_Rule, Fraction] = {}
    for metal in family.metals:
        for rule in (
            metal.width,
            metal.space,
            metal.wide,
            *metal.enclosures,
            metal.area,
        ):
            if rule.value is not None:
                out[rule] = Fraction(rule.value)
            else:
                out[rule] = _deck_value(rule, deck, nominal, square=rule is metal.area)
        if metal.holes is not None:
            out[metal.holes] = _deck_value(metal.holes, deck, nominal, square=True)
    for rule in (family.via_size, family.via_space, *family.grids):
        out[rule] = _deck_value(rule, deck, nominal, grid=rule in family.grids)
    return out


def _round_up(value: int, step: int) -> int:
    return value + (-value % step)


def _aligned_width(minimum: int, step: int, via: int) -> int:
    """Smallest width whose two edges share the fixed cut's centre lattice."""
    width = _round_up(minimum, step)
    # The lower edge is centre - width // 2 for both wires and cuts. Adding
    # one grid step switches the parity of the span in manufacturing steps.
    if (width // 2 - via // 2) % step:
        width += step
    return width


def _widths(
    raw: object, roles: Mapping[str, str], minimums: dict[str, int], step: int, via: int
) -> dict[str, int]:
    """Requested wire widths by role; absent metals fall back to the rule minimum."""
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise RowError(
            "invalid_width", "wire_width_dbu must map a layer name to a DBU width"
        )
    out: dict[str, int] = {}
    for layer, value in raw.items():
        role = roles.get(layer) if isinstance(layer, str) else None
        if role not in _METALS:
            raise RowError(
                "unsupported_layer",
                f"wire_width_dbu layer {layer!r} is not one of {sorted(roles)}",
            )
        if (
            type(value) is not int
            or value < minimums[role]
            or _aligned_width(value, step, via) != value
        ):
            raise RowError(
                "invalid_width",
                f"wire_width_dbu[{layer!r}] must be an integer DBU width of at "
                f"least {minimums[role]} whose edges align with the fixed cut "
                "on the manufacturing grid",
            )
        out[role] = value
    return out


def _refs(
    family: RowRuleFamily,
    values: dict[_Rule, Fraction],
    dbu: Fraction,
    variant: str,
    layers: dict[str, LayerRules],
    via: int,
    via_space: int,
) -> list[RuleRef]:
    refs: list[RuleRef] = []

    def add(rule: _Rule, value_dbu: int, threshold_um: float | None = None) -> None:
        refs.append(
            RuleRef(
                id=rule.id,
                value_um=float(values[rule]),
                value_dbu=value_dbu,
                threshold_um=threshold_um,
                deck=rule.deck,
                source=rule.source,
                variant=variant,
                note=rule.note,
            )
        )

    for role, metal in zip(_METALS, family.metals, strict=True):
        add(metal.width, to_dbu(values[metal.width], dbu))
        add(metal.space, layers[role].space)
        add(metal.wide, layers[role].wide_space, float(Fraction(metal.wide_threshold)))
        for rule in metal.enclosures:
            add(rule, to_dbu(values[rule], dbu))
        add(metal.area, to_dbu(values[metal.area], dbu * dbu))
        if metal.holes:
            add(metal.holes, layers[role].hole_area)
    add(family.via_size, via)
    add(family.via_space, via_space)
    for rule in family.grids:
        add(rule, (values[rule] / dbu).numerator)
    return refs


def resolve_row_rules(
    family: RowRuleFamily,
    pdk: str,
    dbu: Fraction,
    variant: str,
    names: Mapping[str, str],
    roles: Mapping[str, str],
    wire_width_dbu: object,
) -> ResolvedRules:
    """Resolve ``family`` for one row: its rules in DBU of ``dbu`` um per unit.

    ``variant`` is only recorded on the citations; the caller checks it against
    the family. ``names`` maps the roles ``m1``, ``m2`` and ``via`` to the
    deck's layer names and ``roles`` the reverse. ``wire_width_dbu`` optionally
    overrides the wire width per layer name. Raise :class:`RowError` with
    ``unsupported_scale``, ``deck_rule_mismatch``, ``unsupported_layer`` or
    ``invalid_width``.
    """
    values = _values(family, pdk)
    via_um = values[family.via_size]
    # For a reduced grid/DBU ratio p/q, on-grid integer vertices are multiples of p.
    step = math.lcm(*((values[r] / dbu).numerator for r in family.grids))
    if via_um % (step * dbu):
        raise RowError(
            "unsupported_scale",
            f"{family.via_size.id} fixes the via at {float(via_um):g} um, which is "
            f"not representable on the manufacturing grid at dbu_um={float(dbu):g}",
        )
    via = int(via_um / dbu)
    via_space = to_dbu(values[family.via_space], dbu)
    minimums = {
        role: _aligned_width(to_dbu(values[metal.width], dbu), step, via)
        for role, metal in zip(_METALS, family.metals, strict=True)
    }
    requested = _widths(wire_width_dbu, roles, minimums, step, via)
    layers = {}
    for role, metal in zip(_METALS, family.metals, strict=True):
        width = requested.get(role, minimums[role])
        enclosure = max(to_dbu(values[r], dbu) for r in metal.enclosures)
        holes = values[metal.holes] if metal.holes else Fraction(0)
        layers[role] = LayerRules(
            name=names[role],
            width=width,
            space=to_dbu(values[metal.space], dbu),
            wide_space=to_dbu(values[metal.wide], dbu),
            wide_threshold=Fraction(metal.wide_threshold) / dbu,
            pad=max(width, via + 2 * _round_up(enclosure, step)),
            area=to_dbu(values[metal.area], dbu * dbu),
            min_width=to_dbu(values[metal.width], dbu),
            hole_area=to_dbu(holes, dbu * dbu),
        )
    pitch = max(
        via + via_space,
        *(layer.pad + layer.gap(layer.pad) for layer in layers.values()),
    )
    return ResolvedRules(
        layers,
        via,
        via_space,
        _round_up(pitch, step),
        step,
        _refs(family, values, dbu, variant, layers, via, via_space),
    )
