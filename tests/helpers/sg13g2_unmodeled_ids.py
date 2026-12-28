"""Independently enumerated sg13g2 unmodeled-rule ids (issue #9998).

The expected ``coverage.unmodeled_rules`` ids for the DRM rule families the
curated sg13g2 deck does not model, spelled out one by one from the IHP-Open-PDK
v0.3.0 release tarball (``scripts/fetch-ihp-sg13g2.sh``'s pinned tag) rather
than generated from the registry, so a typo in
``decks/sg13g2_unmodeled_families.py`` cannot be mirrored here. Each id is the
``.output(...)`` category string one of the four runsets under
``ihp-sg13g2/libs.tech/klayout/tech/drc/rule_decks/`` emits, spelled exactly as
emitted -- including the mixed ``.<abbrev>`` / ``_<abbrev>`` separators the
metal-slit runsets use and the lowercase ``Seal.b_*`` suffixes -- and each
family was read against its DRM table (SG13G2 Layout Rules rev. 0.4) and the
``sg13g2_tech_default.json`` key the rule reads its threshold from.
"""

from __future__ import annotations

#: DRM 5.27 Passiv, ``beol/5_27_passiv.drc`` (main runset).
SG13G2_PASSIV_UNMODELED_IDS = frozenset(
    (
        "Pas.a",
        "Pas.b",
        "Pas.c",
    )
)

#: DRM 6.10 Sealring. ``Seal.b_*`` and ``Seal.k``-``Seal.n`` are the main
#: runset's ``beol/6_10_sealring.drc``; ``Seal.a_*``, ``Seal.c``-``Seal.c3``,
#: ``Seal.d.*``, ``Seal.e`` and ``Seal.f.*`` exist only in
#: ``sg13g2_maximal.drc``. The nine EdgeSeal layers of ``Seal.a``/``Seal.b``/
#: ``Seal.f``: Activ, pSD, Metal1-Metal5, TopMetal1, TopMetal2.
SG13G2_SEALRING_UNMODELED_IDS = frozenset(
    (
        "Seal.a_Activ",
        "Seal.a_pSD",
        "Seal.a_Metal1",
        "Seal.a_Metal2",
        "Seal.a_Metal3",
        "Seal.a_Metal4",
        "Seal.a_Metal5",
        "Seal.a_TopMetal1",
        "Seal.a_TopMetal2",
        "Seal.b_activ",
        "Seal.b_psd",
        "Seal.b_metal1",
        "Seal.b_metal2",
        "Seal.b_metal3",
        "Seal.b_metal4",
        "Seal.b_metal5",
        "Seal.b_topmetal1",
        "Seal.b_topmetal2",
        "Seal.c",
        "Seal.c1.Via1",
        "Seal.c1.Via2",
        "Seal.c1.Via3",
        "Seal.c1.Via4",
        "Seal.c2",
        "Seal.c3",
        "Seal.d.Cont",
        "Seal.d.Via1",
        "Seal.d.Via2",
        "Seal.d.Via3",
        "Seal.d.Via4",
        "Seal.d.TopVia1",
        "Seal.d.TopVia2",
        "Seal.e",
        "Seal.f.Activ",
        "Seal.f.pSD",
        "Seal.f.Metal1",
        "Seal.f.Metal2",
        "Seal.f.Metal3",
        "Seal.f.Metal4",
        "Seal.f.Metal5",
        "Seal.f.TopMetal1",
        "Seal.f.TopMetal2",
        "Seal.k",
        "Seal.l",
        "Seal.m",
        "Seal.n",
    )
)

#: DRM 7.3 Metal Slits. ``Slt.a``-``Slt.h4`` are ``sg13g2_maximal.drc``;
#: ``Slt.e1_*`` is the main runset's ``beol/7_3_metalslits.drc``; ``Slt.i_*``
#: is ``density.drc``. Seven metals: M1-M5, TM1, TM2.
SG13G2_METAL_SLITS_UNMODELED_IDS = frozenset(
    (
        "Slt.a.M1",
        "Slt.a.M2",
        "Slt.a.M3",
        "Slt.a.M4",
        "Slt.a.M5",
        "Slt.a.TM1",
        "Slt.a.TM2",
        "Slt.b.M1",
        "Slt.b.M2",
        "Slt.b.M3",
        "Slt.b.M4",
        "Slt.b.M5",
        "Slt.b.TM1",
        "Slt.b.TM2",
        "Slt.c.M1",
        "Slt.c.M2",
        "Slt.c.M3",
        "Slt.c.M4",
        "Slt.c.M5",
        "Slt.c.TM1",
        "Slt.c.TM2",
        "Slt.e.M1",
        "Slt.e.M2",
        "Slt.e.M3",
        "Slt.e.M4",
        "Slt.e.M5",
        "Slt.e.TM1",
        "Slt.e.TM2",
        "Slt.e1_M1",
        "Slt.e1_M2",
        "Slt.e1_M3",
        "Slt.e1_M4",
        "Slt.e1_M5",
        "Slt.e1_TM1",
        "Slt.e1_TM2",
        "Slt.f.M1",
        "Slt.f.M2",
        "Slt.f.M3",
        "Slt.f.M4",
        "Slt.f.M5",
        "Slt.f.TM1",
        "Slt.f.TM2",
        "Slt.g.M5",
        "Slt.g.TM1",
        "Slt.h1",
        "Slt.h2.M2",
        "Slt.h2.M3",
        "Slt.h2.M4",
        "Slt.h2.M5",
        "Slt.h3",
        "Slt.h4",
        "Slt.i_M1",
        "Slt.i_M2",
        "Slt.i_M3",
        "Slt.i_M4",
        "Slt.i_M5",
        "Slt.i_TM1",
        "Slt.i_TM2",
    )
)

#: DRM 7.1 Antenna Rules, ``antenna.drc``. ``Ant.b``/``Ant.e`` run over the
#: seven metals Metal1-Metal5, TopMetal1, TopMetal2; ``Ant.d``/``Ant.f`` over
#: the six vias Via1-Via4, TopVia1, TopVia2.
SG13G2_ANTENNA_UNMODELED_IDS = frozenset(
    (
        "Ant.a",
        "Ant.b_Metal1",
        "Ant.b_Metal2",
        "Ant.b_Metal3",
        "Ant.b_Metal4",
        "Ant.b_Metal5",
        "Ant.b_TopMetal1",
        "Ant.b_TopMetal2",
        "Ant.c",
        "Ant.d_Via1",
        "Ant.d_Via2",
        "Ant.d_Via3",
        "Ant.d_Via4",
        "Ant.d_TopVia1",
        "Ant.d_TopVia2",
        "Ant.e_Metal1",
        "Ant.e_Metal2",
        "Ant.e_Metal3",
        "Ant.e_Metal4",
        "Ant.e_Metal5",
        "Ant.e_TopMetal1",
        "Ant.e_TopMetal2",
        "Ant.f_Via1",
        "Ant.f_Via2",
        "Ant.f_Via3",
        "Ant.f_Via4",
        "Ant.f_TopVia1",
        "Ant.f_TopVia2",
        "Ant.g",
        "Ant.h",
        "Ant.i",
    )
)

#: DRM 5.7 ThickGateOxide: ``TGO.a``-``TGO.e`` in ``sg13g2_maximal.drc``,
#: ``TGO.f`` in ``feol/5_7_thickgateox.drc``.
SG13G2_THICK_GATE_OXIDE_UNMODELED_IDS = frozenset(
    (
        "TGO.a",
        "TGO.b",
        "TGO.c",
        "TGO.d",
        "TGO.e",
        "TGO.f",
    )
)

#: DRM 5.8 GatPoly, ``sg13g2_maximal.drc``: the 3.3 V (ThickGateOx) channel
#: lengths.
SG13G2_HV_GATE_LENGTH_UNMODELED_IDS = frozenset(
    (
        "Gat.a3",
        "Gat.a4",
    )
)

#: DRM 5.1 NWell, ``feol/5_1_nwell.drc``: spacing between wells of different
#: nets. Also in the deck's ``UNCHECKED_RULES`` (per-layout warning).
SG13G2_NET_AWARE_WELL_UNMODELED_IDS = frozenset(("NW.b1",))

#: DRM 5.22/5.25 TopMetal1/TopMetal2: global density ``TM1.c``/``TM1.d``/
#: ``TM2.c``/``TM2.d`` from ``density.drc``, and the recommended-only wide-line
#: spacing ``TM2.bR`` from ``beol/5_25_topmetal2.drc``.
SG13G2_TOP_METAL_UNMODELED_IDS = frozenset(
    (
        "TM1.c",
        "TM1.d",
        "TM2.bR",
        "TM2.c",
        "TM2.d",
    )
)

#: DRM 5.6 Activ:filler: ``AFil.c1``/``AFil.c``/``AFil.d``/``AFil.e``/``AFil.j``
#: in ``feol/5_6_activfiller.drc``, ``AFil.g``-``AFil.g3`` global and windowed
#: density in ``density.drc``, ``AFil.a``/``AFil.a1``/``AFil.b``/``AFil.i`` in
#: ``sg13g2_maximal.drc``.
SG13G2_ACTIV_FILLER_UNMODELED_IDS = frozenset(
    (
        "AFil.a",
        "AFil.a1",
        "AFil.b",
        "AFil.c",
        "AFil.c1",
        "AFil.d",
        "AFil.e",
        "AFil.g",
        "AFil.g1",
        "AFil.g2",
        "AFil.g3",
        "AFil.i",
        "AFil.j",
    )
)

#: DRM 5.9 GatPoly:filler: ``GFil.d``/``GFil.e``/``GFil.i`` in
#: ``feol/5_9_gatpolyfiller.drc``, ``GFil.g`` in ``density.drc``, the rest in
#: ``sg13g2_maximal.drc``.
SG13G2_GATPOLY_FILLER_UNMODELED_IDS = frozenset(
    (
        "GFil.a",
        "GFil.b",
        "GFil.c",
        "GFil.d",
        "GFil.e",
        "GFil.f",
        "GFil.g",
        "GFil.i",
        "GFil.j",
    )
)

#: DRM 5.23 TopMetal1:filler: ``TM1Fil.c``/``TM1Fil.a1`` in
#: ``beol/5_23_topmetal1filler.drc``, ``TM1Fil.a``/``TM1Fil.b``/``TM1Fil.d``
#: in ``sg13g2_maximal.drc``.
SG13G2_TOPMETAL1_FILLER_UNMODELED_IDS = frozenset(
    (
        "TM1Fil.a",
        "TM1Fil.a1",
        "TM1Fil.b",
        "TM1Fil.c",
        "TM1Fil.d",
    )
)

#: DRM 5.26 TopMetal2:filler, same split as TopMetal1:filler.
SG13G2_TOPMETAL2_FILLER_UNMODELED_IDS = frozenset(
    (
        "TM2Fil.a",
        "TM2Fil.a1",
        "TM2Fil.b",
        "TM2Fil.c",
        "TM2Fil.d",
    )
)

#: Every family issue #9998 added, by DRM section in table order.
SG13G2_DRM_FAMILY_UNMODELED_IDS = (
    SG13G2_NET_AWARE_WELL_UNMODELED_IDS
    | SG13G2_ACTIV_FILLER_UNMODELED_IDS
    | SG13G2_THICK_GATE_OXIDE_UNMODELED_IDS
    | SG13G2_HV_GATE_LENGTH_UNMODELED_IDS
    | SG13G2_GATPOLY_FILLER_UNMODELED_IDS
    | SG13G2_TOP_METAL_UNMODELED_IDS
    | SG13G2_TOPMETAL1_FILLER_UNMODELED_IDS
    | SG13G2_TOPMETAL2_FILLER_UNMODELED_IDS
    | SG13G2_PASSIV_UNMODELED_IDS
    | SG13G2_SEALRING_UNMODELED_IDS
    | SG13G2_ANTENNA_UNMODELED_IDS
    | SG13G2_METAL_SLITS_UNMODELED_IDS
)
