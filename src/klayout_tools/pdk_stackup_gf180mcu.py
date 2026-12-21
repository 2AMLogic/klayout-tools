"""Curated gf180mcu BEOL stackup tables for ``klt pdk stackup`` (issues #1616, #10063).

The data half of :mod:`klayout_tools.pdk_stackup`, kept in a module of its own
so each family's transcribed provenance sits beside its numbers and no file
outgrows the per-file size ratchet (``scripts/check_file_size_baseline.py``).
Four tables, one per curated resolved variant: :data:`_GF180MCUA_STACKUP`
(3 metals), :data:`_GF180MCUB_STACKUP` (4), :data:`_GF180MCUC_STACKUP` (5) and
:data:`_GF180MCU_STACKUP` (``gf180mcuD``, 5, also the family default).
:mod:`klayout_tools.pdk_stackup` registers them and owns every resolution and
live-derivation rule; this module is data only.
"""

from __future__ import annotations

from typing import Any

# --------------------------------------------------------------------------- #
# Curated data table.
#
# PROVENANCE RULE (CLAUDE.md, "Open PDKs only"): every number below is
# transcribed from a file the open PDK itself ships, or from a value stated
# in SkyWater/Google/efabless's own published open documentation. Nothing
# here is NDA'd, and nothing here is guessed -- each entry names its source.
# --------------------------------------------------------------------------- #

#: gf180mcuD BEOL stack-up (issue #1616) -- and the gf180mcu family default.
#:
#: **Elevation/thickness source** — ``libs.tech/magic/gf180mcuD.tech``
#: (verified against a real ``volare``-fetched ``gf180mcuD``). This is
#: GlobalFoundries/Google's own published, Apache-2.0, non-NDA gf180mcu
#: distribution -- the same open_pdks tree ``_SKY130_STACKUP`` cites -- and
#: this is the elevation table magic itself uses for 3D extraction, so it is
#: the authoritative open statement of the gf180mcu z axis. Transcribed
#: verbatim (lines 3279-3287 of the ``open_pdks f6eeac7`` build; re-verified
#: 2026-10-16, identical ``height`` stanzas to the prior ``c6d73a3`` build):
#:
#: This is the ``gf180mcuD`` table. ``gf180mcuC``'s ``height`` block is
#: identical to it (:data:`_GF180MCUC_STACKUP` cites C's own file), but
#: ``gf180mcuA`` and ``gf180mcuB`` stop at ``allm3`` and ``allm4`` and have
#: their own tables -- the stanza is *not* common to all four variants
#: (issue #10063). An install literally named ``gf180mcu``, and any other
#: same-family variant without a table of its own, resolve to this one.
#:
#:     height allm1  1.23  0.55      height allm4  4.68  0.55
#:     height via    1.78  0.60      height via4   5.23  0.60
#:     height allm2  2.38  0.55      height allm5  5.83  1.0025
#:     height via2   2.93  0.60
#:     height allm3  3.53  0.55
#:     height via3   4.08  0.60
#:
#: Contiguous by construction, exactly like sky130's stanza (asserted in
#: ``tests/test_pdk_stackup.py``). Unlike sky130, gf180mcu has **no
#: local-interconnect layer** (no ``li1``/``mcon`` equivalent -- the FEOL
#: contact ``pc`` lands directly on poly/diffusion, not on a separate
#: interconnect level) and its five metal levels are a uniform 0.55 um
#: (met5 excepted, at 1.0025 um) rather than sky130's thin/thick split, so
#: this is a different stack shape, not a mechanical renumbering of
#: sky130's.
#:
#: **Dielectric names/materials source** -- **not independently confirmed**.
#: This install ships no KLayout XSection script analogous to sky130's
#: ``libs.tech/klayout/tech/xsect/sky130.xs`` (searched the full
#: ``libs.tech`` tree of a real volare-fetched gf180mcuD: no ``.xs``, no
#: ``.lyt``/``.lyp`` naming interlayer dielectric films). The slab
#: boundaries below are therefore induced purely from the ``height``
#: stanza's own contiguity (each conductor's z-range sits inside exactly
#: one slab, asserted in ``tests/test_pdk_stackup.py``, same as sky130),
#: but the film *material* name is a generic "silicon dioxide" BEOL
#: interlayer dielectric assumption for a conventional (non-low-k) 180 nm
#: process -- not a name transcribed from a gf180mcu-specific published
#: source, unlike sky130's xs-script-cited "borophosphosilicate glass"/
#: "silicon nitride". No open gf180mcu source states a passivation/overglass
#: thickness above met5 either (the ``height`` stanza's last BEOL entry is
#: met5 itself), so -- unlike sky130's ``passivation`` slab -- the top
#: dielectric here (``ild6``) stops at the top of met5 rather than
#: extending over an unstated overcoat.
#:
#: **GDS layer/datatype source** -- ``libs.tech/magic/gf180mcuD-GDS.tech``
#: (the ``calma <LAYER> <layer> <datatype>`` statements of open_pdks' own
#: magic-to-GDS layer map; gf180mcu ships no ``klayout/`` layer map
#: analogous to sky130's ``sky130A.map``, so this is the closest open,
#: non-NDA'd, install-native source): ``METAL1 34/0``, ``VIA1 35/0``,
#: ``METAL2 36/0``, ``VIA2 38/0``, ``METAL3 42/0``, ``VIA3 40/0``,
#: ``METAL4 46/0``, ``VIA4 41/0``, ``METAL5 81/0``.
#:
#: **Tech-LEF layer names** -- ``libs.ref/<cell_library>/techlef/*.tlef``
#: names its routing/cut layers ``Metal1``..``Metal5``/``Via1``..``Via4``
#: (mixed case, verified against a real ``gf180mcu_fd_sc_mcu9t5v0__nom.tlef``)
#: -- the ``lef_layer`` values below match that case exactly, since
#: ``pdk_stackup_conductors._measure_tech_lefs`` keys on the tech LEF's own layer name
#: verbatim.
#:
#: **Permittivity source** -- corroborated the same way ``_SKY130_STACKUP``'s
#: 3.9 is: against this same install's own ``gf180mcuD.tech``
#: ``defaultareacap`` coefficients (the first, unconditioned ``variants ()``
#: "Nominal capacitances" block, not the ``(hrhc),(lrhc)``/``(hrlc),(lrlc)``
#: corner-specific blocks later in the same file), which are stated in
#: aF/um^2 to the substrate/well plane and therefore satisfy
#: ``C_area = ε0·ε_r / z0``:
#:
#:     defaultareacap allm1 metal1 29.304  @ z0 1.23  ->  ε_r = 4.07
#:     defaultareacap allm2 metal2 15.016  @ z0 2.38  ->  ε_r = 4.04
#:     defaultareacap allm3 metal3 10.094  @ z0 3.53  ->  ε_r = 4.02
#:     defaultareacap allm4 metal4  7.602  @ z0 4.68  ->  ε_r = 4.02
#:     defaultareacap allm5 metal5  5.798  @ z0 5.83  ->  ε_r = 3.82
#:
#: (``ε_r = C_area · z0 / ε0`` with ε0 = 8.854 aF/um, re-derived in
#: ``tests/test_pdk_stackup.py``.) All five agree to within 7% of 4.0, the
#: nominal relative permittivity of a conventional (non-low-k) SiO2-based
#: BEOL interlayer dielectric -- gf180mcu is a different, older process node
#: than sky130 and this is a different (higher) nominal ε_r than sky130's
#: 3.9, not a copy of it. No open gf180mcu source states the loss tangent of
#: any dielectric, so ``loss_tangent`` is ``null`` throughout, same as
#: sky130.
#:
#: **Deliberately out of scope** -- FEOL conductors (poly and below): the
#: magic ``height`` stanza's FEOL entries (``dnwell``/``nwell,pwell``/
#: ``alldiff``/``allpoly``/``alldiffcont``/``pc``) share the same
#: origin-inconsistency problem sky130's FEOL entries have (see
#: ``_SKY130_STACKUP``'s own "Deliberately out of scope" note) -- they are
#: not transcribed here.
#
#: Dielectric notes shared by the gf180mcu variant tables (issue #10063):
#: the same pre-metal-dielectric caveat at the bottom of every variant's
#: stack, and the same "ends at the top metal, no invented overcoat" rule
#: for the five-metal top slab that ``gf180mcuC`` and ``gf180mcuD`` share.
_GF180MCU_PMD_NOTE = (
    "material name is a generic pre-metal-dielectric assumption --"
    " no XSection script or comparable open gf180mcu source states"
    " it (see the curated-table provenance note)"
)
_GF180MCU_MET5_SLAB_NOTE = (
    "spans only the met5 level (5.83-6.8325); unlike"
    " _SKY130_STACKUP's top `passivation` slab, this does not"
    " extend over a passivation/overglass overcoat -- no open"
    " gf180mcu source states one's thickness, and this module never"
    " invents an unstated elevation"
)

_GF180MCU_STACKUP: dict[str, Any] = {
    "family": "gf180mcu",
    # The resolved variant whose own files this table was transcribed from.
    "variant": "gf180mcuD",
    "description": (
        "gf180mcu BEOL stack-up (metal1 through metal5, no local interconnect)"
    ),
    "variant_prefixes": ("gf180mcu",),
    "references": [
        "open_pdks <PDK_ROOT>/<variant>/libs.tech/magic/<variant>.tech"
        " -- `height <types> <z0_um> <thickness_um>` stanza (elevation,"
        " thickness) and the first (unconditioned) `variants ()`"
        " `defaultareacap` block (permittivity corroboration)",
        "open_pdks <PDK_ROOT>/<variant>/libs.tech/magic/<variant>-GDS.tech"
        " -- `calma <LAYER> <layer> <datatype>` statements (GDS"
        " layer/datatype per routing and cut layer); gf180mcu ships no"
        " KLayout XSection script analogous to sky130's `xsect/sky130.xs`,"
        " so dielectric film material names are a generic BEOL-oxide"
        " assumption, not independently confirmed per layer (see the"
        " per-entry dielectric notes)",
    ],
    # z = 0 is the top of the silicon substrate; every elevation below is in
    # micrometres above it -- the same origin convention _SKY130_STACKUP
    # uses, and the one open_pdks' magic `height` stanza itself uses.
    "substrate": {
        "name": "substrate",
        "material": "silicon",
        "z0_um": -725.0,
        "z1_um": 0.0,
        "resistivity_ohm_cm": 10.0,
        "permittivity": 11.9,
        "loss_tangent": None,
        "source": (
            "permittivity: relative permittivity of crystalline silicon at"
            " 300 K (textbook value, not gf180mcu-specific). z1_um = 0 is"
            " this module's elevation origin, the top of the substrate,"
            " matching the origin open_pdks' magic tech file uses for its"
            " BEOL `height` entries. resistivity_ohm_cm: no open gf180mcu"
            " source states a doping or resistivity figure -- this repo's"
            " cached open_pdks gf180mcuD `libs.tech` tree (magic tech file,"
            " GDS layer map, KLayout LVS docs) was searched and states none."
            " 10 ohm-cm is therefore a textbook typical value for lightly-"
            " doped p-type bulk CMOS silicon, the same order of magnitude"
            " used for _SKY130_STACKUP's entry above; NOT gf180mcu-specific."
            " Unlike sky130, no public statement of an epi-vs-bulk-only"
            " wafer structure was found for gf180mcu, so this figure makes"
            " no epi-specific claim. z0_um: -725 is the SEMI M1 nominal"
            " thickness of a 200 mm silicon wafer (725 +/- 20 um) -- the"
            " wafer size 180 nm-class nodes predominantly used before the"
            " industry's shift to 300 mm. This is the *physical* wafer"
            " thickness, not a spreading-resistance model's 'effective'"
            " depth: for die-scale tap spacings (tens to hundreds of"
            " micrometres) most of this depth carries negligible current,"
            " so a future closed-form estimator or field solver should"
            " treat this figure as an upper bound and pick its own"
            " effective depth, not consume it directly -- deliberately left"
            " as an open modeling question (issue #2560) rather than an"
            " invented precise 'effective' number"
        ),
    },
    # (name, kind, lef_layer, gds_layer, material, z0_um, thickness_um)
    "conductors": [
        ("met1", "conductor", "Metal1", "34/0", "aluminium", 1.23, 0.55),
        ("via1", "via", "Via1", "35/0", "tungsten", 1.78, 0.60),
        ("met2", "conductor", "Metal2", "36/0", "aluminium", 2.38, 0.55),
        ("via2", "via", "Via2", "38/0", "tungsten", 2.93, 0.60),
        ("met3", "conductor", "Metal3", "42/0", "aluminium", 3.53, 0.55),
        ("via3", "via", "Via3", "40/0", "tungsten", 4.08, 0.60),
        ("met4", "conductor", "Metal4", "46/0", "aluminium", 4.68, 0.55),
        ("via4", "via", "Via4", "41/0", "tungsten", 5.23, 0.60),
        ("met5", "conductor", "Metal5", "81/0", "aluminium", 5.83, 1.0025),
    ],
    # (name, material, z0_um, z1_um, permittivity, note)
    #
    # A contiguous z partition from the substrate surface to the top of
    # met5. Conductors are *embedded in* these slabs, same invariant
    # _SKY130_STACKUP's dielectrics satisfy (asserted in
    # tests/test_pdk_stackup.py).
    "dielectrics": [
        ("pmd", "silicon dioxide", 0.0, 1.23, 4.0, _GF180MCU_PMD_NOTE),
        ("ild2", "silicon dioxide", 1.23, 2.38, 4.0, None),
        ("ild3", "silicon dioxide", 2.38, 3.53, 4.0, None),
        ("ild4", "silicon dioxide", 3.53, 4.68, 4.0, None),
        ("ild5", "silicon dioxide", 4.68, 5.83, 4.0, None),
        ("ild6", "silicon dioxide", 5.83, 6.8325, 4.0, _GF180MCU_MET5_SLAB_NOTE),
    ],
}

#: gf180mcuA (3 metal levels), gf180mcuB (4) and gf180mcuC (5) BEOL
#: stack-ups (issue #10063).
#:
#: The four open_pdks gf180mcu variants do not share one BEOL: A stops at
#: ``Metal3``, B at ``Metal4``, and C and D both reach ``Metal5``. Their
#: magic ``height`` stanzas are prefixes of one another -- the same
#: ``allm1 1.23 0.55`` / ``via 1.78 0.60`` figures throughout, one more
#: metal+via pair per variant -- and each table below is transcribed from
#: its own variant's file:
#:
#: ============  ======  ======================================
#: variant       metals  ``libs.tech/magic/<variant>.tech``
#: ============  ======  ======================================
#: ``gf180mcuA``  3       lines 3030-3034
#: ``gf180mcuB``  4       lines 3118-3124
#: ``gf180mcuC``  5       lines 3279-3287
#: ``gf180mcuD``  5       lines 3279-3287 (:data:`_GF180MCU_STACKUP`)
#: ============  ======  ======================================
#:
#: (open_pdks ``f6eeac7`` build, re-verified 2026-12-21 against real
#: ciel-fetched installs; C's and D's ``height`` blocks are ``diff``-clean
#: against each other.) Until issue #10063 every variant was reported with
#: D's five-metal table, emitting ``met4``/``met5`` levels that do not exist
#: in gf180mcuA or gf180mcuB.
#:
#: **Which routing layers exist** is read from the ``height`` stanza and the
#: tech-LEF inventory, never from the GDS layer map: every variant's
#: ``<variant>-GDS.tech`` carries the same ``calma`` statements at lines
#: 379-411 (all four files ``diff``-clean against D's), upper metals
#: included, so the map alone cannot tell A from D.
#:
#: **Dielectrics** -- the same rule as :data:`_GF180MCU_STACKUP` (boundaries
#: induced from the stanza's own contiguity; ``ildN`` spans ``met(N-1)`` and
#: the via above it). For A and B the top slab is therefore ``ild4``
#: (3.53-4.08) and ``ild5`` (4.68-5.23): the stack ends at the top curated
#: conductor, with no via above it and no invented overcoat.
#:
#: **Top-metal thickness, magic vs. tech LEF** -- the two published numbers
#: disagree on every variant, most sharply on A, and the split is the one
#: :data:`THICKNESS_SOURCES` describes:
#:
#: ===========  ======  ==================  ===============================
#: variant      magic   nominal tech LEF   ``..._mcu7t5v0__nom.tlef`` line
#: ===========  ======  ==================  ===============================
#: gf180mcuA    0.55    3.035 (``Metal3``)  201
#: gf180mcuB    0.55    1.19  (``Metal4``)  254
#: gf180mcuC    1.0025  0.99  (``Metal5``)  307
#: gf180mcuD    1.0025  1.19  (``Metal5``)  306
#: ===========  ======  ==================  ===============================
#:
#: (``libs.ref/gf180mcu_fd_sc_mcu7t5v0/techlef/``; ``Metal1``-``Metal(N-1)``
#: are ``THICKNESS 0.54`` in every variant.) The magic value is the curated
#: one -- it is the elevation-grid geometry -- and the LEF's is reported as
#: ``lef_thickness_um`` with the existing curated-vs-LEF mismatch warning,
#: or selected with ``--thickness tech-lef``. Nothing else is
#: variant-specific: permittivity (4.0) is corroborated per variant against
#: that variant's own ``defaultareacap`` rows, and the substrate is the
#: family's.
#:
#: Those LEF figures are the GlobalFoundries standard-cell libraries'
#: (``gf180mcu_fd_sc_mcu7t5v0`` and ``..._mcu9t5v0`` agree on all four
#: variants). A real install also ships the OSU libraries
#: (``gf180mcu_osu_sc_gp9t3v3``/``gp12t3v3``), whose tech LEFs state 0.54
#: for A's ``Metal3`` and B's ``Metal4`` and 0.99 for D's ``Metal5`` (they
#: agree with GF's on C). ``pdk_stackup_conductors._reduce`` reports the minimum
#: across the libraries with its usual "disagree on THICKNESS" warning, so on such an
#: install a top metal's ``lef_thickness_um`` is the lower of the two
#: readings, not the foundry figure alone -- the existing cross-library
#: rule, unchanged, and the reason the mismatch with the curated magic
#: thickness must stay a warning rather than an error.
_GF180MCUA_STACKUP: dict[str, Any] = {
    "family": "gf180mcu",
    "variant": "gf180mcuA",
    "description": (
        "gf180mcuA BEOL stack-up (metal1 through metal3, no local interconnect)"
    ),
    "variant_prefixes": ("gf180mcu",),
    "references": [
        "open_pdks f6eeac7 <PDK_ROOT>/gf180mcuA/libs.tech/magic/gf180mcuA.tech"
        " -- `height <types> <z0_um> <thickness_um>` stanza, lines 3030-3034"
        " (elevation, thickness) and the first (unconditioned) `variants ()`"
        " `defaultareacap` block, lines 3252-3291 (permittivity corroboration)",
        "open_pdks f6eeac7 <PDK_ROOT>/gf180mcuA/libs.tech/magic/gf180mcuA-GDS.tech"
        " -- `calma <LAYER> <layer> <datatype>` statements, lines 379-411 (GDS"
        " layer/datatype per routing and cut layer); the map is common to every"
        " gf180mcu variant, so the three-metal inventory comes from the"
        " `height` stanza, not from it; no KLayout XSection script exists, so"
        " dielectric material names are a generic BEOL-oxide assumption (see"
        " _GF180MCU_STACKUP)",
        "open_pdks f6eeac7 <PDK_ROOT>/gf180mcuA/libs.ref/gf180mcu_fd_sc_mcu7t5v0/"
        "techlef/gf180mcu_fd_sc_mcu7t5v0__nom.tlef -- Metal3 THICKNESS 3.035,"
        " line 201 (live-derived as lef_thickness_um, not curated)",
    ],
    "substrate": _GF180MCU_STACKUP["substrate"],
    "conductors": [
        ("met1", "conductor", "Metal1", "34/0", "aluminium", 1.23, 0.55),
        ("via1", "via", "Via1", "35/0", "tungsten", 1.78, 0.60),
        ("met2", "conductor", "Metal2", "36/0", "aluminium", 2.38, 0.55),
        ("via2", "via", "Via2", "38/0", "tungsten", 2.93, 0.60),
        ("met3", "conductor", "Metal3", "42/0", "aluminium", 3.53, 0.55),
    ],
    "dielectrics": [
        ("pmd", "silicon dioxide", 0.0, 1.23, 4.0, _GF180MCU_PMD_NOTE),
        ("ild2", "silicon dioxide", 1.23, 2.38, 4.0, None),
        ("ild3", "silicon dioxide", 2.38, 3.53, 4.0, None),
        (
            "ild4",
            "silicon dioxide",
            3.53,
            4.08,
            4.0,
            "spans only the met3 level (3.53-4.08): gf180mcuA's top metal, with"
            " no via above it because the variant's `height` stanza ends at"
            " `allm3`. Unlike _SKY130_STACKUP's top `passivation` slab it does"
            " not extend over a passivation/overglass overcoat -- no open"
            " gf180mcu source states one's thickness",
        ),
    ],
}

_GF180MCUB_STACKUP: dict[str, Any] = {
    "family": "gf180mcu",
    "variant": "gf180mcuB",
    "description": (
        "gf180mcuB BEOL stack-up (metal1 through metal4, no local interconnect)"
    ),
    "variant_prefixes": ("gf180mcu",),
    "references": [
        "open_pdks f6eeac7 <PDK_ROOT>/gf180mcuB/libs.tech/magic/gf180mcuB.tech"
        " -- `height <types> <z0_um> <thickness_um>` stanza, lines 3118-3124"
        " (elevation, thickness) and the first (unconditioned) `variants ()`"
        " `defaultareacap` block, lines 3350-3417 (permittivity corroboration)",
        "open_pdks f6eeac7 <PDK_ROOT>/gf180mcuB/libs.tech/magic/gf180mcuB-GDS.tech"
        " -- `calma <LAYER> <layer> <datatype>` statements, lines 379-411 (GDS"
        " layer/datatype per routing and cut layer); the map is common to every"
        " gf180mcu variant, so the four-metal inventory comes from the"
        " `height` stanza, not from it; no KLayout XSection script exists, so"
        " dielectric material names are a generic BEOL-oxide assumption (see"
        " _GF180MCU_STACKUP)",
        "open_pdks f6eeac7 <PDK_ROOT>/gf180mcuB/libs.ref/gf180mcu_fd_sc_mcu7t5v0/"
        "techlef/gf180mcu_fd_sc_mcu7t5v0__nom.tlef -- Metal4 THICKNESS 1.19,"
        " line 254 (live-derived as lef_thickness_um, not curated)",
    ],
    "substrate": _GF180MCU_STACKUP["substrate"],
    "conductors": [
        ("met1", "conductor", "Metal1", "34/0", "aluminium", 1.23, 0.55),
        ("via1", "via", "Via1", "35/0", "tungsten", 1.78, 0.60),
        ("met2", "conductor", "Metal2", "36/0", "aluminium", 2.38, 0.55),
        ("via2", "via", "Via2", "38/0", "tungsten", 2.93, 0.60),
        ("met3", "conductor", "Metal3", "42/0", "aluminium", 3.53, 0.55),
        ("via3", "via", "Via3", "40/0", "tungsten", 4.08, 0.60),
        ("met4", "conductor", "Metal4", "46/0", "aluminium", 4.68, 0.55),
    ],
    "dielectrics": [
        ("pmd", "silicon dioxide", 0.0, 1.23, 4.0, _GF180MCU_PMD_NOTE),
        ("ild2", "silicon dioxide", 1.23, 2.38, 4.0, None),
        ("ild3", "silicon dioxide", 2.38, 3.53, 4.0, None),
        ("ild4", "silicon dioxide", 3.53, 4.68, 4.0, None),
        (
            "ild5",
            "silicon dioxide",
            4.68,
            5.23,
            4.0,
            "spans only the met4 level (4.68-5.23): gf180mcuB's top metal, with"
            " no via above it because the variant's `height` stanza ends at"
            " `allm4`. Unlike _SKY130_STACKUP's top `passivation` slab it does"
            " not extend over a passivation/overglass overcoat -- no open"
            " gf180mcu source states one's thickness",
        ),
    ],
}

_GF180MCUC_STACKUP: dict[str, Any] = {
    "family": "gf180mcu",
    "variant": "gf180mcuC",
    "description": (
        "gf180mcuC BEOL stack-up (metal1 through metal5, no local interconnect)"
    ),
    "variant_prefixes": ("gf180mcu",),
    "references": [
        "open_pdks f6eeac7 <PDK_ROOT>/gf180mcuC/libs.tech/magic/gf180mcuC.tech"
        " -- `height <types> <z0_um> <thickness_um>` stanza, lines 3279-3287"
        " (elevation, thickness) and the first (unconditioned) `variants ()`"
        " `defaultareacap` block, lines 3521-3622 (permittivity corroboration)",
        "open_pdks f6eeac7 <PDK_ROOT>/gf180mcuC/libs.tech/magic/gf180mcuC-GDS.tech"
        " -- `calma <LAYER> <layer> <datatype>` statements, lines 379-411 (GDS"
        " layer/datatype per routing and cut layer); no KLayout XSection script"
        " exists, so dielectric material names are a generic BEOL-oxide"
        " assumption (see _GF180MCU_STACKUP)",
        "open_pdks f6eeac7 <PDK_ROOT>/gf180mcuC/libs.ref/gf180mcu_fd_sc_mcu7t5v0/"
        "techlef/gf180mcu_fd_sc_mcu7t5v0__nom.tlef -- Metal5 THICKNESS 0.99,"
        " line 307 (live-derived as lef_thickness_um, not curated)",
    ],
    # C's `height` block is identical to D's, so the curated geometry is too;
    # the two variants differ only in the tech-LEF top-metal thickness, which
    # is live-derived from each install's own LEF.
    "substrate": _GF180MCU_STACKUP["substrate"],
    "conductors": [
        ("met1", "conductor", "Metal1", "34/0", "aluminium", 1.23, 0.55),
        ("via1", "via", "Via1", "35/0", "tungsten", 1.78, 0.60),
        ("met2", "conductor", "Metal2", "36/0", "aluminium", 2.38, 0.55),
        ("via2", "via", "Via2", "38/0", "tungsten", 2.93, 0.60),
        ("met3", "conductor", "Metal3", "42/0", "aluminium", 3.53, 0.55),
        ("via3", "via", "Via3", "40/0", "tungsten", 4.08, 0.60),
        ("met4", "conductor", "Metal4", "46/0", "aluminium", 4.68, 0.55),
        ("via4", "via", "Via4", "41/0", "tungsten", 5.23, 0.60),
        ("met5", "conductor", "Metal5", "81/0", "aluminium", 5.83, 1.0025),
    ],
    "dielectrics": [
        ("pmd", "silicon dioxide", 0.0, 1.23, 4.0, _GF180MCU_PMD_NOTE),
        ("ild2", "silicon dioxide", 1.23, 2.38, 4.0, None),
        ("ild3", "silicon dioxide", 2.38, 3.53, 4.0, None),
        ("ild4", "silicon dioxide", 3.53, 4.68, 4.0, None),
        ("ild5", "silicon dioxide", 4.68, 5.83, 4.0, None),
        ("ild6", "silicon dioxide", 5.83, 6.8325, 4.0, _GF180MCU_MET5_SLAB_NOTE),
    ],
}
