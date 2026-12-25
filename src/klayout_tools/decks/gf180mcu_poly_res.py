"""gf180mcu's high-sheet poly-resistor (``HRES.*``) rules --
``rule_decks/hres.rb`` (issue #11185).

The extraction deck already recognised the device
(:mod:`.gf180mcu_unsalicided_resistors`), so until #11185 a high-sheet
resistor breaking its implant or overlap rules passed DRC and LVS alike.

All twelve ids the runset emits are transcribed, with ``check="poly_res"``:
the engine (:mod:`klayout_tools.drc_poly_res`) evaluates each statement as the
runset writes it. It selects a body by ``Poly2``, ``SAB``, ``RES_MK`` and
``Resistor``, **not** by ``Pplus`` as the runset does; that module's docstring
lists the three statements (``HRES.7``, ``HRES.9``, ``HRES.10``) that
therefore report more than the runset. ``HRES.11`` is not a DRC check (the
runset says so) and emits no id. As in the runset, a body needs ``SAB`` inside
``DNWELL`` too, although ``klt extract`` recognises a ``DNWELL`` body without
it.

Like :mod:`.gf180mcu_sab`, :mod:`.gf180mcu` calls :func:`poly_res_rules` with
its own provenance builder, so this module never imports it back.

Provenance: this module is listed in ``gf180mcu.DRC_RULE_SOURCES``, so
``provenance.deck.content_hash`` covers it together with
``decks/gf180mcu.py`` and the rules built here stay inside the deck identity
(#6741); ``tests/test_deck_hash.py`` pins the listing.
"""

from __future__ import annotations

from collections.abc import Callable

from ..drc_poly_res import CHECK, PolyResSpec
from . import DrcRule, RuleProvenance

_POLY2 = (30, 0)
_SAB = (49, 0)
_RES_MK = (110, 5)
_RESISTOR = (62, 0)
_PPLUS = (31, 0)
_COMP = (22, 0)
_CONTACT = (33, 0)
_HRES_PROVENANCE_FILE = "hres"
_SCOPE = "HRES"

#: (runset id, deck id, reporting layer, distance in um, description), in the
#: runset's own order.
_HRES_RULES: tuple[tuple[str, str, tuple[int, int], float, str], ...] = (
    (
        "HRES.1",
        "hres.space.resistor.1",
        _RESISTOR,
        0.4,
        "minimum spacing of the Resistor markers of high-sheet poly resistors",
    ),
    (
        "HRES.2",
        "hres.width.poly2.1",
        _POLY2,
        1.0,
        "minimum width of a high-sheet poly resistor",
    ),
    (
        "HRES.3",
        "hres.space.poly2.1",
        _POLY2,
        0.4,
        "minimum spacing of high-sheet poly resistors",
    ),
    (
        "HRES.4",
        "hres.enclosing.resistor.poly2.1",
        _POLY2,
        0.4,
        "minimum Resistor marker overlap of a high-sheet poly resistor",
    ),
    (
        "HRES.5",
        "hres.separation.poly2.1",
        _RESISTOR,
        0.3,
        "minimum Resistor marker spacing to unrelated Poly2 (without SAB)",
    ),
    (
        "HRES.6",
        "hres.separation.comp.1",
        _RESISTOR,
        0.3,
        "minimum Resistor marker spacing to COMP",
    ),
    (
        "HRES.7",
        "hres.enclosing.pplus.contact.1",
        _CONTACT,
        0.2,
        "minimum Pplus overlap of a contact on a high-sheet poly resistor",
    ),
    (
        "HRES.8",
        "hres.separation.sab.contact.1",
        _CONTACT,
        0.22,
        "minimum SAB spacing to a contact on a high-sheet poly resistor",
    ),
    (
        "HRES.9",
        "hres.enclosing.sab.poly2.1",
        _SAB,
        0.28,
        "minimum SAB overlap of a high-sheet poly resistor across its width",
    ),
    (
        "HRES.10",
        "hres.overlap.pplus.sab.1",
        _SAB,
        0.1,
        "Pplus overlap of SAB on a high-sheet poly resistor (exactly 0.1um)",
    ),
    (
        "HRES.12a",
        "hres.coverage.res_mk.1",
        _RES_MK,
        0.0,  # a coincidence rule, with no distance of its own
        "RES_MK must coincide with the high-sheet body between its Pplus heads",
    ),
    (
        "HRES.12b",
        "hres.space.res_mk.1",
        _RES_MK,
        20.0,
        "minimum spacing from a large RES_MK (over 15000um^2, both sides over "
        "80um) to another RES_MK",
    ),
)


def poly_res_rules(
    provenance: Callable[[str, str], RuleProvenance],
) -> list[DrcRule]:
    """The twelve ``hres.rb`` rules, in the runset's own order."""
    return [
        DrcRule(
            id=rule_id,
            description=description,
            layer=layer,
            check=CHECK,
            threshold_dbu=round(distance_um * 1000),
            region_spec=PolyResSpec(
                statement=runset_id,
                distance_um=distance_um,
                poly2=_POLY2,
                sab=_SAB,
                res_mk=_RES_MK,
                resistor=_RESISTOR,
                pplus=_PPLUS,
                comp=_COMP,
                contact=_CONTACT,
                min_area_um2=15000.001,
                min_length_um=80.001,
            ),
            scope=_SCOPE,
            provenance=provenance(_HRES_PROVENANCE_FILE, runset_id),
            # One value column, no `dualgate` term in the runset.
            voltage_independent=True,
        )
        for runset_id, rule_id, layer, distance_um, description in _HRES_RULES
    ]
