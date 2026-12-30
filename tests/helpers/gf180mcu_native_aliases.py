"""Native gf180mcu DRC output id -> deck rule id aliases (issue #10165).

The runset spells some rules the curated deck transcribes under a different
id: ``metal.rb``/``via.rb`` number their outputs (``M1.1``, ``V2.2a``) where
the deck's ``provenance`` cites the DRM's parameterised id (``Mn.1``,
``Vn.2a``), and ``comp.rb``/``nwell.rb``/``poly2.rb`` suffix the 3.3V column
of a rule the deck cites by its bare DRM id (``DF.4d_LV`` for ``DF.4d``).
``tests/test_drc_gf180mcu_unmodeled_vs_native.py`` credits a snapshot id
through this map instead of ``UNMODELED_RULES``. Each target must exist in
``DECK``.

An alias is allowed only where the deck rule evaluates the same quantity at
the same threshold on the same drawn layer as the native rule, so every
violation the native rule reports is one the deck reports too. The native
rule may narrow the population -- by markers, nets or a voltage selector --
and the deck then over-reports there; it never under-reports. A native rule
whose population is a *derived* layer is not aliased: ``DF.4d_LV`` checks
NCOMP (COMP inside Nplus), which ``nwell.enclosing.comp.1`` approximates with
all of COMP, so it stays listed, as ``ct.1`` does for sky130. So does every
rule the deck approximates with a looser threshold or without the native
context (``V1.2b``'s 4x4 via array, ``V1.3c``'s end-of-line).
"""

from __future__ import annotations

#: Native output id -> deck rule id.
NATIVE_ALIASES: dict[str, str] = {
    # ``metal.rb`` ``M#{idx}.1`` / ``M#{idx}.2a``: minimum Metaln width and
    # spacing, the rules ``metal{n}.width.1`` / ``metal{n}.space.1`` cite as
    # ``Mn.1`` / ``Mn.2a`` at the same 0.23/0.28 um. ``M1.1`` skips the 3.3V
    # SRAM region (``S.M1.1_LV`` there, listed); the deck checks all Metal1.
    **{f"M{n}.1": f"metal{n}.width.1" for n in range(1, 6)},
    **{f"M{n}.2a": f"metal{n}.space.1" for n in range(1, 6)},
    # ``via.rb`` ``V#{idx}.1`` / ``V#{idx}.2a``: the fixed 0.26 um via size
    # and spacing, cited as ``Vn.1`` / ``Vn.2a``. No ``V5.*`` on the 5LM stack.
    **{f"V{n}.1": f"via{n}.width.1" for n in range(1, 5)},
    **{f"V{n}.2a": f"via{n}.space.1" for n in range(1, 5)},
    # ``nwell.rb``: Nwell space between equi-potential wells, 0.6 um, outside
    # YMTP_MK and the 5V selectors. ``nwell.space.1`` checks the same 0.6 um
    # on every Nwell pair; the different-potential ``NW.2b_LV`` (1.4 um) is
    # listed.
    "NW.2a_LV": "nwell.space.1",
    # ``poly2.rb``: interconnect width outside PLFUSE, 0.18 um, on the 3.3V
    # poly2 population. ``poly2.width.1`` checks 0.18 um on all Poly2.
    "PL.1_LV": "poly2.width.1",
    # ``poly2.rb``: field Poly2 to related COMP, the same statement and value
    # as ``PL.5a`` (unrelated COMP), which ``poly2.separation.comp{,.mv}.1``
    # cite.
    "PL.5b_LV": "poly2.separation.comp.1",
    "PL.5b_MV": "poly2.separation.comp.mv.1",
}
