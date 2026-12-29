"""gf180mcu's poly-resistor rules: the high-sheet ``HRES.*`` chapter
(``rule_decks/hres.rb``, issue #11185) and the two low-sheet chapters,
``PRES.*`` and ``LRES.*`` (``pres.rb`` and ``lres.rb``, issue #11191).

The extraction deck already recognised the devices
(:mod:`.gf180mcu_unsalicided_resistors`), so until these landed a poly
resistor breaking its implant or overlap rules passed DRC and LVS alike.

Every id the three runsets emit is transcribed, with ``check="poly_res"``: the
engine (:mod:`klayout_tools.drc_poly_res`) evaluates each statement as the
runset writes it. It selects a body by ``Poly2``, ``SAB``, ``RES_MK`` and
``Resistor``, **not** by the implant under check; that module's docstring
lists the statements that therefore report more than the runset. ``HRES.11``,
``PRES.8`` and ``LRES.8`` are not DRC checks (the runsets say so) and emit no
id. As in the runset, a high-sheet body needs ``SAB`` inside ``DNWELL`` too,
although ``klt extract`` recognises a ``DNWELL`` body without it.

``pres.rb`` and ``lres.rb`` write the same nine statements and differ only in
the implant that names them, so one table serves both.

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
_NPLUS = (32, 0)
_COMP = (22, 0)
_CONTACT = (33, 0)
_SCOPE = "HRES"
#: The two low-sheet chapters: (runset chapter, the implant naming it).
_LOW_SHEET_CHAPTERS = (("PRES", "Pplus"), ("LRES", "Nplus"))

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

#: The same rows for either low-sheet chapter. ``@`` is the chapter
#: (``PRES``/``LRES``) in a runset id and its lower case in a deck id; ``#``
#: is its implant (``Pplus``/``Nplus``), lower-cased in a deck id.
_LOW_SHEET_RULES: tuple[tuple[str, str, tuple[int, int], float, str], ...] = (
    (
        "@.1",
        "@.width.poly2.1",
        _POLY2,
        0.8,
        "minimum width of an unsalicided poly resistor",
    ),
    (
        "@.2",
        "@.space.poly2.1",
        _POLY2,
        0.4,
        "minimum spacing of unsalicided poly resistors",
    ),
    (
        "@.3",
        "@.separation.comp.1",
        _POLY2,
        0.6,
        "minimum space from an unsalicided poly resistor to COMP",
    ),
    (
        "@.4",
        "@.separation.poly2.1",
        _POLY2,
        0.6,
        "minimum space from an unsalicided poly resistor to Poly2 without SAB",
    ),
    (
        "@.5",
        "@.enclosing.#.poly2.1",
        _POLY2,
        0.3,
        "minimum # implant overlap of an unsalicided poly resistor",
    ),
    (
        "@.6",
        "@.enclosing.sab.poly2.1",
        _SAB,
        0.28,
        "minimum SAB overlap of an unsalicided poly resistor across its width",
    ),
    (
        "@.7",
        "@.separation.sab.contact.1",
        _CONTACT,
        0.22,
        "minimum SAB spacing to a contact on an unsalicided poly resistor",
    ),
    (
        "@.9a",
        "@.coverage.res_mk.1",
        _RES_MK,
        0.0,  # a coincidence rule, with no distance of its own
        "RES_MK must coincide with the # unsalicided poly resistor body",
    ),
    (
        "@.9b",
        "@.space.res_mk.1",
        _RES_MK,
        20.0,
        "minimum spacing from a large RES_MK (over 15000um^2, both sides over "
        "80um) to another RES_MK",
    ),
)


def _rule(
    provenance: Callable[[str, str], RuleProvenance],
    row: tuple[str, str, tuple[int, int], float, str],
    scope: str,
) -> DrcRule:
    runset_id, rule_id, layer, distance_um, description = row
    return DrcRule(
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
            nplus=_NPLUS,
            comp=_COMP,
            contact=_CONTACT,
            min_area_um2=15000.001,
            min_length_um=80.001,
        ),
        scope=scope,
        # The runset file is the chapter in lower case: `hres`, `pres`, `lres`.
        provenance=provenance(scope.lower(), runset_id),
        # One value column, no `dualgate` term in any of the three runsets.
        voltage_independent=True,
    )


def _spelled(
    row: tuple[str, str, tuple[int, int], float, str], chapter: str, implant: str
) -> tuple[str, str, tuple[int, int], float, str]:
    """One :data:`_LOW_SHEET_RULES` row spelled for a chapter."""
    runset_id, rule_id, layer, distance_um, description = row
    deck_chapter = chapter.lower()
    return (
        runset_id.replace("@", chapter),
        rule_id.replace("@", deck_chapter).replace("#", implant.lower()),
        layer,
        distance_um,
        description.replace("#", implant),
    )


def poly_res_rules(
    provenance: Callable[[str, str], RuleProvenance],
) -> list[DrcRule]:
    """The twelve ``hres.rb`` rules, then the nine of ``pres.rb`` and the nine
    of ``lres.rb``, each in its runset's own order."""
    rules = [_rule(provenance, row, _SCOPE) for row in _HRES_RULES]
    for chapter, implant in _LOW_SHEET_CHAPTERS:
        rules.extend(
            _rule(provenance, _spelled(row, chapter, implant), chapter)
            for row in _LOW_SHEET_RULES
        )
    return rules
