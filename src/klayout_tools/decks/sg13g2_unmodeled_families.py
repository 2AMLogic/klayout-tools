"""sg13g2 curated-deck disclosure registry: the DRM rule families the deck
does not model (issue #9998).

:mod:`.sg13g2_unmodeled` lists the pad/latch-up, BEOL and Cont-endcap ids the
curated deck does not transcribe. This sibling completes that deck-static list
with the remaining families of IHP-Open-PDK v0.3.0's layout rules (``SG13G2
Layout Rules`` rev. 0.4, 2024-12-19, ``ihp-sg13g2/libs.doc/doc/
SG13G2_os_layout_rules.pdf``) that the deck neither modelled nor named, so a
``clean`` verdict says what it did not evaluate. Nothing here is enforced:
every id is a statement about the deck, listed whatever the stream draws.

Every id below is an ``.output(...)`` category string (for ``density.drc``, the
rule-name argument of ``output_*_density_violation``) of one of the four
runsets under ``ihp-sg13g2/libs.tech/klayout/tech/drc/rule_decks/`` of the
release tarball ``scripts/fetch-ihp-sg13g2.sh`` pins (commit
``_IHP_OPEN_PDK_COMMIT`` in :mod:`.sg13g2`), spelled exactly as the runset
emits it -- including the mixed ``.<abbrev>``/``_<abbrev>`` separators of the
metal-slit runsets -- and read against its DRM table and the
``sg13g2_tech_default.json`` key the rule takes its threshold from:

- ``main`` -- ``ihp-sg13g2.drc``'s ``feol/``/``beol/`` tables, the runset every
  transcribed rule in ``DECK`` cites;
- ``density.drc`` -- global and windowed density rules (``run_drc.py`` runs it
  unless ``--no_density``);
- ``sg13g2_maximal.drc`` -- the PDK's "extra" rule set (run unless
  ``--disable_extra_rules``; its README marks it unverified);
- ``antenna.drc`` -- run only with ``--antenna`` (DRM 7.1: "Antenna rule
  checking must be switched on separately").

Where the PDK's own flow makes a rule conditional, the family's comment says
so: ``unless PRECHECK_DRC`` (outside the ``--precheck_drc`` subset),
recommended-only (``if RECOMMENDED``), ``$fillerRules``-gated, or marked "not
checked" by the DRM. Remove an id here when its rule is added.
"""

from __future__ import annotations

#: 5.1 NWell, ``feol/5_1_nwell.drc``: 1.80 um between NWell regions of
#: *different nets* (``drc_rules['NW_b1']``). ``DECK``'s ``nwell.space.1`` is
#: the same-net ``NW.b`` minimum; ``NW.b1`` compares net labels
#: (``nwell_nets.space(..., props_ne)``), which this engine has no net-aware
#: spacing check for. It also stays in ``UNCHECKED_RULES``, so a stream that
#: draws NWell keeps its per-layout warning under
#: ``coverage.unchecked_rules``; this entry makes the omission deck-static
#: like every other id here. Connectivity rule, skipped by the precheck set.
_NET_AWARE_WELL_UNMODELED_RULES: tuple[str, ...] = ("NW.b1",)

#: 5.6 Activ:filler.
#: - ``feol/5_6_activfiller.drc`` (main): ``AFil.c1`` space to Activ, and
#:   outside the precheck set ``AFil.c`` space to Cont/GatPoly, ``AFil.d``
#:   space to NWell/nBuLay, ``AFil.e`` space to TRANS, ``AFil.j`` nSD:block
#:   and SalBlock enclosure of Activ:filler inside PWell:block.
#: - ``density.drc``: ``AFil.g``/``AFil.g1`` min/max global Activ density
#:   (35 % / 55 %), ``AFil.g2``/``AFil.g3`` min/max Activ coverage ratio in
#:   any 800 x 800 um2 window (25 % / 65 %).
#: - ``sg13g2_maximal.drc`` (``$fillerRules``): ``AFil.a`` max width 5.00,
#:   ``AFil.a1`` min width 1.00, ``AFil.b`` min space 0.42, ``AFil.i`` space
#:   to PWell:block edges 1.50.
_ACTIV_FILLER_UNMODELED_RULES: tuple[str, ...] = (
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

#: 5.7 ThickGateOxide: ``TGO.a``/``TGO.b`` ThickGateOx extension over Activ
#: (0.27 um) and its space to Activ outside the thick-oxide region,
#: ``TGO.c``/``TGO.d`` the same for GatPoly over Activ (0.34 um) and ``TGO.e``
#: ThickGateOx space (0.86 um) exist only in ``sg13g2_maximal.drc``;
#: ``TGO.f`` min. ThickGateOx width (0.86 um) is
#: ``feol/5_7_thickgateox.drc`` (main). This is the DRC residue
#: ``UNMODELED_VOLTAGE_MARKERS`` still warns about: ``DECK`` applies the
#: general-case thresholds to geometry inside ThickGateOx.
_THICK_GATE_OXIDE_UNMODELED_RULES: tuple[str, ...] = (
    "TGO.a",
    "TGO.b",
    "TGO.c",
    "TGO.d",
    "TGO.e",
    "TGO.f",
)

#: 5.8 GatPoly, ``sg13g2_maximal.drc``: GatPoly width for the 3.3 V channel
#: lengths, 0.45 um for the NFET (``Gat.a3``) and 0.40 um for the PFET
#: (``Gat.a4``), scoped to GatPoly over Activ inside ThickGateOx. ``DECK``'s
#: ``gatpoly.width.1`` is only the general ``Gat.a`` floor of 0.13 um.
_HV_GATE_LENGTH_UNMODELED_RULES: tuple[str, ...] = (
    "Gat.a3",
    "Gat.a4",
)

#: 5.9 GatPoly:filler. ``feol/5_9_gatpolyfiller.drc`` (main): ``GFil.d``
#: space to Activ/GatPoly/Cont/pSD/nSD:block/SalBlock, and outside the
#: precheck set ``GFil.e`` space to NWell/nBuLay and ``GFil.i`` max
#: GatPoly:nofill area. ``density.drc``: ``GFil.g`` min. global GatPoly
#: density (15 %). ``sg13g2_maximal.drc`` (``$fillerRules``): ``GFil.a``
#: max width 5.00, ``GFil.b`` min width 0.70, ``GFil.c`` min space 0.80,
#: ``GFil.f`` space to TRANS 1.10, ``GFil.j`` extension over Activ:filler.
_GATPOLY_FILLER_UNMODELED_RULES: tuple[str, ...] = (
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

#: 5.22 TopMetal1 and 5.25 TopMetal2. ``density.drc``: ``TM1.c``/``TM1.d``
#: and ``TM2.c``/``TM2.d`` min/max global TopMetal1/TopMetal2 density
#: (25 % / 70 %), whole-chip ratios no per-polygon ``DrcRule`` expresses.
#: ``beol/5_25_topmetal2.drc`` (main, recommended-only and outside the
#: precheck set): ``TM2.bR``, 5 um space between TopMetal2 lines when one is
#: wider than 5.0 um over a parallel run longer than 50 um (not checked
#: within IND). ``DECK``'s ``topmetal2.space.1`` checks only ``TM2.b``'s
#: plain minimum.
_TOP_METAL_UNMODELED_RULES: tuple[str, ...] = (
    "TM1.c",
    "TM1.d",
    "TM2.bR",
    "TM2.c",
    "TM2.d",
)

#: 5.23 TopMetal1:filler. ``beol/5_23_topmetal1filler.drc`` (main):
#: ``TM1Fil.c`` space to TopMetal1, and outside the precheck set ``TM1Fil.a1``
#: max width 10. ``sg13g2_maximal.drc`` (``$fillerRules``): ``TM1Fil.a`` min
#: width 5.00, ``TM1Fil.b`` min space 3.00, ``TM1Fil.d`` space to TRANS 4.90.
_TOPMETAL1_FILLER_UNMODELED_RULES: tuple[str, ...] = (
    "TM1Fil.a",
    "TM1Fil.a1",
    "TM1Fil.b",
    "TM1Fil.c",
    "TM1Fil.d",
)

#: 5.26 TopMetal2:filler, the same split as TopMetal1:filler in
#: ``beol/5_26_topmetal2filler.drc`` and ``sg13g2_maximal.drc``.
_TOPMETAL2_FILLER_UNMODELED_RULES: tuple[str, ...] = (
    "TM2Fil.a",
    "TM2Fil.a1",
    "TM2Fil.b",
    "TM2Fil.c",
    "TM2Fil.d",
)

#: 5.27 Passiv, ``beol/5_27_passiv.drc`` (main): ``Pas.a`` min. Passiv width
#: 2.10 um, ``Pas.b`` min. Passiv space or notch 3.50 um, and outside the
#: precheck set ``Pas.c`` min. TopMetal2 enclosure of Passiv openings 2.10 um
#: (not checked outside the seal ring). Passiv (9/0) is outside the curated
#: layer set: the deck gives it no rule at all.
_PASSIV_UNMODELED_RULES: tuple[str, ...] = (
    "Pas.a",
    "Pas.b",
    "Pas.c",
)

#: 6.10 Sealring. The ring is drawn on EdgeSeal (39/0), outside the curated
#: layer set. DRM note 1 marks ``Seal.k`` and ``Seal.m`` "Not checked during
#: DRC"; the v0.3.0 runset emits both outside the precheck set, so both are
#: listed. The nine EdgeSeal layers of ``Seal.a``/``Seal.b``/``Seal.f`` are
#: Activ, pSD, Metal1-Metal5, TopMetal1 and TopMetal2. ``Seal.b_*`` follows
#: the runset's lowercase suffixes (``seal_b_names`` in
#: ``beol/6_10_sealring.drc``); the PDK's own ``docs/main_rules.md`` table
#: capitalizes them (``Seal.b_Activ``), the same nine rules.
#: - ``beol/6_10_sealring.drc`` (main): ``Seal.l`` no structures outside the
#:   seal ring boundary, ``Seal.n`` seal ring enclosed by an unbroken Passiv
#:   ring; outside the precheck set ``Seal.b_<layer>`` min. Activ space to
#:   EdgeSeal-<layer> (4.90 um), ``Seal.k`` min. 45-degree corner length
#:   (21 um) and ``Seal.m`` one seal ring per chip.
#: - ``sg13g2_maximal.drc``: ``Seal.a_<layer>`` min. EdgeSeal-<layer> width
#:   (3.50 um), ``Seal.c`` Cont ring width (0.16 um), ``Seal.c1.Via1``-
#:   ``Seal.c1.Via4`` via ring width (0.19 um), ``Seal.c2``/``Seal.c3``
#:   TopVia1/TopVia2 ring width (0.42/0.90 um), ``Seal.d.*`` min.
#:   EdgeSeal-Activ enclosure of each ring (1.30 um), ``Seal.e`` min. Passiv
#:   ring width outside the seal ring (4.20 um) and ``Seal.f.<layer>``
#:   Passiv ring space to EdgeSeal-<layer> (1.00 um).
_SEALRING_UNMODELED_RULES: tuple[str, ...] = (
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

#: 7.1 Antenna Rules, ``antenna.drc`` only: per-net ratios of accumulated
#: conductor area to connected gate area, which this engine has no net-aware
#: check for. ``Ant.a`` GatPoly over field oxide to connected Gate area
#: (200) and ``Ant.c`` Cont area to connected Gate area (20); ``Ant.b_<met>``
#: and ``Ant.e_<met>`` cumulative Metal1..TopMetal2 area to connected Gate
#: area without (200) and with (20000) a protection diode; ``Ant.d_<via>`` and
#: ``Ant.f_<via>`` the same for cumulative Via1..TopVia2 area (20 / 500);
#: ``Ant.g`` protection diode size (0.16 um2), ``Ant.h`` dantenna in NWell
#: not allowed, ``Ant.i`` dpantenna in PWell not allowed.
_ANTENNA_UNMODELED_RULES: tuple[str, ...] = (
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

#: 7.3 Metal Slits, per metal M1-M5, TM1 and TM2. ``sg13g2_maximal.drc``:
#: ``Slt.a.<M>`` min. slit width (2.80 um), ``Slt.b.<M>`` max. slit width
#: (20 um), ``Slt.c.<M>`` max. metal width without a slit (30 um),
#: ``Slt.e.<M>`` no slits on pads, ``Slt.f.<M>`` min. enclosure of the slit
#: (1.00 um), ``Slt.g.M5``/``Slt.g.TM1`` slit space to MIM (0.60 um),
#: ``Slt.h1`` Metal1:slit space to Cont and Via1 (0.30 um),
#: ``Slt.h2.M2``-``Slt.h2.M5`` slit space to the vias below and above
#: (0.30 um), ``Slt.h3`` TopMetal1:slit space to TopVia1/TopVia2 (1.00 um)
#: and ``Slt.h4`` TopMetal2:slit space to TopVia2 (1.00 um).
#: ``beol/7_3_metalslits.drc`` (main, outside the precheck set):
#: ``Slt.e1_<M>`` no slit on MIM. ``density.drc`` (outside the precheck
#: set): ``Slt.i_<M>`` min. slit density for plates bigger than 35 x 35 um2
#: (6 %). The runset separator differs on purpose: ``.`` in the maximal
#: runset, ``_`` in the other two. DRM ``Slt.e2`` (no slits required inside
#: IND) has no v0.3.0 runset counterpart and is not listed.
_METAL_SLITS_UNMODELED_RULES: tuple[str, ...] = (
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

#: Every DRM family above, sorted; :mod:`.sg13g2_unmodeled` folds it into the
#: deck's single ``UNMODELED_RULES`` list.
DRM_FAMILY_UNMODELED_RULES: tuple[str, ...] = tuple(
    sorted(
        _NET_AWARE_WELL_UNMODELED_RULES
        + _ACTIV_FILLER_UNMODELED_RULES
        + _THICK_GATE_OXIDE_UNMODELED_RULES
        + _HV_GATE_LENGTH_UNMODELED_RULES
        + _GATPOLY_FILLER_UNMODELED_RULES
        + _TOP_METAL_UNMODELED_RULES
        + _TOPMETAL1_FILLER_UNMODELED_RULES
        + _TOPMETAL2_FILLER_UNMODELED_RULES
        + _PASSIV_UNMODELED_RULES
        + _SEALRING_UNMODELED_RULES
        + _ANTENNA_UNMODELED_RULES
        + _METAL_SLITS_UNMODELED_RULES
    )
)
