"""gf180mcu's gate-geometry rules between Poly2 and COMP (issue #12046):
``PL.4`` (Poly2 end cap), ``PL.5a``/``PL.5b`` (field Poly2 to COMP space) and
``DF.6`` (COMP extension beyond the gate).

Each is a literal transcription of the statement in the foundry's
``rule_decks/poly2.rb`` / ``comp.rb``::

    comp_pl.enclosed(poly_pl_xv, 0.22.um, euclidian)                 # PL.4
    poly_pl_xv.separation(comp_pl, 0.1.um | 0.3.um, euclidian)       # PL.5a/5b
    comp_xv.and(df6_comp).enclosing(df6_poly, 0.24.um | 0.4.um, ...) # DF.6

All three measure facing edges, including coincident ones, so a gate stripe
ending flush with the COMP edge is reported by both ``PL.4`` and ``DF.6``.

Each rule ships as a 3.3V / 5V-6V pair split by ``Dualgate``, on the layer the
runset splits: Poly2 for ``PL.4``/``PL.5``, COMP for ``DF.6``. ``PL.5a``
(unrelated COMP) and ``PL.5b`` (related COMP) are the same statement with the
same values, so one rule pair covers both; the ``PL.5b`` ids are credited in
``tests/helpers/gf180mcu_native_aliases.py``.

Marker exclusions. ``otp_mk``, ``ymtp_mk``, ``mvsd`` and ``mvpsd`` are
subtracted from both operands of every rule, and ``DF.6`` also subtracts
``sramcore``, as the runset does. 5V/6V ``PL.5`` then keeps the remaining
Poly2 polygons ``outside`` ``sramcore``. The rules that apply *inside* those
markers (``O.*``, ``Y.*``, ``S.*``, ``MDN.*``/``MDP.*``) are separate ids.

Known differences from the runset:

- ``mvsd``/``mvpsd`` (10V LDMOS), COMP only: a whole COMP polygon touching
  either marker is skipped, as ``comp.width.mv.1`` does, so the part of it
  outside the marker is not checked. The runset (f6eeac7d) instead clips COMP
  at the marker too, which leaves coincident edges along it and reports
  ``PL.4_MV`` and ``DF.6_MV`` on the PDK's own ``{n,p}fet_10v0_asym`` PCells;
  the later upstream runset drops those findings. Poly2 is clipped, as there.
- ``V5_XTOR`` is not read: geometry touching it outside ``Dualgate`` is
  checked at 3.3V, where the runset checks neither column.
- ``DF.6`` selects gate COMP by overlap with drawn Poly2; the runset's
  ``tgate`` also subtracts ``res_mk``.

Like :mod:`.gf180mcu_contact`, :mod:`.gf180mcu` calls :func:`gate_rules` with
its own provenance builder, so this module never imports it back.

Provenance: this module is listed in ``gf180mcu.DRC_RULE_SOURCES``, so
``provenance.deck.content_hash`` covers it together with
``decks/gf180mcu.py`` (#6741).
"""

from __future__ import annotations

from collections.abc import Callable

from . import DerivedLayer, DrcRule, RuleProvenance

_COMP, _POLY2, _DUALGATE, _SRAMCORE = (22, 0), (30, 0), (55, 0), (108, 5)
_OTP_MK, _YMTP_MK, _MVSD, _MVPSD = (173, 5), (86, 17), (210, 0), (11, 39)

#: 10V LDMOS drain markers: COMP touching one is skipped whole.
_LDMOS_MARKERS = (_MVSD, _MVPSD)
#: The runset's ``.not(otp_mk).not(ymtp_mk).not(mvsd).not(mvpsd)`` on both
#: ``PL.4``/``PL.5`` operands.
_PL_EXCLUDED = (_OTP_MK, _YMTP_MK, *_LDMOS_MARKERS)
#: ``DF.6``'s ``df6_exclude``, which adds ``sramcore``.
_DF6_EXCLUDED = (*_PL_EXCLUDED, _SRAMCORE)

#: ``PL.4``/``PL.5``'s COMP operand (``comp_pl``): unsplit by voltage.
_COMP_PL = DerivedLayer(
    base=_COMP,
    sized_by_um=0.0,
    mode="not_interacting",  # no `intersect_with`: selects all of `base`
    context_layers=_LDMOS_MARKERS,
    context="far",
    subtract=_PL_EXCLUDED,
)


def _by_dualgate(
    base: tuple[int, int],
    mv: bool,
    subtract: tuple[tuple[int, int], ...],
    context_layers: tuple[tuple[int, int], ...] = (),
    context: str | None = None,
    context2_layers: tuple[tuple[int, int], ...] = (),
    context2: str | None = None,
    outside_layers: tuple[tuple[int, int], ...] = (),
) -> DerivedLayer:
    """``base`` polygons of one voltage column (``overlapping`` ``Dualgate``
    for 5V/6V, not touching it for 3.3V), minus ``subtract``, then split by
    the optional ``DerivedLayer`` context stages; ``outside_layers`` selects
    among what the subtraction leaves."""
    return DerivedLayer(
        base=base,
        sized_by_um=0.0,  # unsized marker, as in the PDK's own deck
        intersect_with=_DUALGATE,
        mode="overlapping" if mv else "not_interacting",
        context_layers=context_layers,
        context=context,
        context2_layers=context2_layers,
        context2=context2,
        subtract=subtract,
        outside_layers=outside_layers,
    )


def gate_rules(
    provenance: Callable[[str, str], RuleProvenance],
) -> list[DrcRule]:
    """``PL.4``, ``PL.5a``/``PL.5b`` and ``DF.6``, each at 3.3V then 5V/6V."""
    rules: list[DrcRule] = []
    for mv, infix, column, suffix, space_dbu, overhang_dbu in (
        (False, "", "outside Dualgate (3.3V)", "LV", 100, 240),
        (True, ".mv", "inside Dualgate (5V/6V)", "MV", 300, 400),
    ):
        rules += [
            DrcRule(
                id=f"poly2.endcap.comp{infix}.1",
                description=(f"minimum Poly2 end cap: extension beyond COMP {column}"),
                layer=_COMP,  # the enclosed side, as the runset writes it
                check="enclosed",  # the other side is `other_derived_layer`
                threshold_dbu=220,  # 0.22 um in both columns
                # The runset has no escape term: COMP outside Poly2 is the
                # source/drain, not a violation.
                report_escapes=False,
                derived_layer=_COMP_PL,
                other_derived_layer=_by_dualgate(_POLY2, mv, _PL_EXCLUDED),
                scope="7.7 Poly2",
                provenance=provenance("poly2", f"PL.4_{suffix}"),
            ),
            DrcRule(
                id=f"poly2.separation.comp{infix}.1",
                description=f"minimum field Poly2 spacing to COMP {column}",
                layer=_POLY2,
                check="separation",  # the other side is `other_derived_layer`
                threshold_dbu=space_dbu,  # PL.5a and PL.5b
                derived_layer=_by_dualgate(
                    _POLY2,
                    mv,
                    _PL_EXCLUDED,
                    # `poly_pl_mv.outside(sramcore)`, 5V/6V only.
                    outside_layers=(_SRAMCORE,) if mv else (),
                ),
                other_derived_layer=_COMP_PL,
                scope="7.7 Poly2",
                provenance=provenance("poly2", f"PL.5a_{suffix}"),
            ),
            DrcRule(
                id=f"comp.enclosing.poly2{infix}.1",
                description=f"minimum COMP extension beyond gate {column}",
                layer=_COMP,
                other_layer=_POLY2,
                check="enclosing",
                threshold_dbu=overhang_dbu,
                # The runset has no escape term: the end cap leaves COMP.
                report_escapes=False,
                # `comp.interacting(tgate)`: only COMP carrying a gate, so
                # Poly2 that merely abuts a COMP is left to PL.5.
                derived_layer=_by_dualgate(
                    _COMP,
                    mv,
                    _DF6_EXCLUDED,
                    context_layers=(_POLY2,),
                    context="overlapping",
                    context2_layers=_LDMOS_MARKERS,
                    context2="far",
                ),
                other_layer_subtract=_DF6_EXCLUDED,
                scope="7.5 Comp",
                provenance=provenance("comp", f"DF.6_{suffix}"),
            ),
        ]
    return rules
