"""Plain minimum area, width and spacing of ASAP7's routed metals (#9447).

ASAP7's DRC is a KLayout DRC-DSL script (:data:`asap7_rules.DECK_PATH`), not
a curated :class:`~klayout_tools.decks.rules.DrcRule` table: ``get_deck``
raises for ``asap7`` and ``klt drc`` judges the family with the script
alone. A consumer that resolves a layer's own thresholds through the curated
decks therefore finds nothing for ASAP7, and ``klt place-and-route``'s
``min_area_repair`` pass was one: it answered ``status: "skipped"`` for
every ASAP7 block although the script states a plain ``*.A.1``
minimum-area rule for M1-M3 (Table 3.12.1) and M8-M9 (Table 3.18.2).

:data:`PLAIN_LIMITS` transcribes those area floors -- with the width and
spacing floors the same metals state, because the repair sizes a patch with
all three -- in the database unit the deck is drawn in. It is a look-aside
table for consumers that cannot read the DSL, not a second deck:
``deck_provides`` still reports no ``curated_drc`` for ``asap7``, and
``klt deck`` never lists these entries as rules. It is not the script's
reader either: ``tests/test_asap7_plain_limits.py`` parses the
``*.A.1`` / ``*.W.1`` / ``*.S.*`` lines and fails when this table drifts
from them, so a threshold edited in the deck without a matching edit here
is a red test rather than a silently mis-sized repair.

Width and spacing are carried rather than area alone because the repair
pass's patch checks are only as strict as those two numbers: at zero they
accept a patch one database unit wide and one database unit from a
neighbour, which would trade the area violation for ``*.W.1`` and ``*.S.*``
ones. :class:`Asap7PlainLimit` therefore refuses to be built without a
positive value for each.

M4-M7 are routed metals with no ``*.A.1`` rule in the script (Tables
3.14.1-3.14.2 / 3.16.1-3.16.2 state width, spacing and grid rules only), so
they have no entry and the pass leaves them alone.

Source: ASAP7 PDK Design Rule Manual, PDK Release 1p7, as transcribed into
``asap7.drc`` (:data:`asap7_rules.DRM_SOURCE`). The DRM is cited, not
copied.
"""

from __future__ import annotations

from dataclasses import dataclass

#: The database unit the deck's thresholds are drawn in (``asap7.lyt``, and
#: the deck header's "DRAWING SCALE" note): 0.25 nm, fine enough that every
#: DRM value below is a whole number of database units.
NOMINAL_DBU_UM = 0.00025


@dataclass(frozen=True)
class Asap7PlainLimit:
    """One routed metal's plain minimum area, width and spacing.

    ``area_rule`` is the deck's ``*.A.1`` category and ``table`` the DRM
    table it comes from; the min-area repair reports a patch under that id.
    ``width_dbu`` is the metal's ``*.W.1`` minimum width. ``space_dbu`` is
    the largest of its ``*.S.*`` thresholds: those are conditioned on the
    facing edges' lengths, and only the largest clears every class. All
    three values are in database units of :data:`NOMINAL_DBU_UM`.
    """

    layer: tuple[int, int]
    area_rule: str
    table: str
    area_dbu2: int
    width_dbu: int
    space_dbu: int

    def __post_init__(self) -> None:
        if min(self.area_dbu2, self.width_dbu, self.space_dbu) <= 0:
            raise ValueError(
                f"{self.area_rule}: a plain limit needs a positive area, width and "
                "spacing floor -- the min-area repair cannot size a safe patch "
                "without all three"
            )


def _nm(value: float) -> int:
    return round(value * 1.0e-3 / NOMINAL_DBU_UM)


def _nm2(value: float) -> int:
    return round(value * 1.0e-6 / (NOMINAL_DBU_UM * NOMINAL_DBU_UM))


#: The plain limits, in deck order: the GDS ``(layer, datatype)`` the deck's
#: own ``input`` line reads the metal on, then its ``*.A.1`` rule. M1-M3
#: (Table 3.12.1): area 504 nm^2, ``*.W.1`` 18 nm, ``*.S.1``-``*.S.6`` 18 /
#: 25 / 27 / 31 / 31 / 20 nm. M8-M9 (Table 3.18.2): area 7520 nm^2,
#: ``*.W.1`` 40 nm, ``*.S.1``-``*.S.3`` 40 / 43 / 46 nm.
PLAIN_LIMITS: tuple[Asap7PlainLimit, ...] = (
    Asap7PlainLimit((19, 0), "M1.A.1", "Table 3.12.1", _nm2(504), _nm(18), _nm(31)),
    Asap7PlainLimit((20, 0), "M2.A.1", "Table 3.12.1", _nm2(504), _nm(18), _nm(31)),
    Asap7PlainLimit((30, 0), "M3.A.1", "Table 3.12.1", _nm2(504), _nm(18), _nm(31)),
    Asap7PlainLimit((80, 0), "M8.A.1", "Table 3.18.2", _nm2(7520), _nm(40), _nm(46)),
    Asap7PlainLimit((90, 0), "M9.A.1", "Table 3.18.2", _nm2(7520), _nm(40), _nm(46)),
)
