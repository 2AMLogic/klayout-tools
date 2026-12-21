"""Curated sky130 and gf180mcu BEOL stack-up tables for ``klt pdk stackup``.

The data half of :mod:`klayout_tools.pdk_stackup`, split out under the
file-size ratchet when the IHP (:mod:`klayout_tools.pdk_stackup_ihp`) and
ASAP7 (:mod:`klayout_tools.pdk_stackup_asap7`) tables were added (issue
#10062): one provenance-annotated module per upstream PDK source, so each
family's numbers stay next to the arithmetic that corroborates them.
:mod:`klayout_tools.pdk_stackup` imports these tables and owns all logic;
nothing here is family-specific code -- these are literal transcriptions
from open_pdks' own published, Apache-2.0, non-NDA sky130/gf180mcu
distributions, and the ``#:`` blocks on each table say which file, which
stanza and which commit every number came from.

Pure data: this module imports nothing from :mod:`klayout_tools`.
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

#: sky130 BEOL stack-up.
#:
#: **Elevation/thickness source** — ``libs.tech/magic/sky130A.tech``, the
#: ``height <types> <z0> <thickness>`` stanza of the ``cifoutput``-adjacent 3D
#: section (lines 5043-5072 of the ``open_pdks f6eeac7`` build; the same
#: stanza is present in every open_pdks sky130A/sky130B build). open_pdks is
#: efabless's own published, Apache-2.0, non-NDA sky130 distribution, and this
#: is the elevation table magic itself uses for 3D extraction, so it is the
#: authoritative open statement of the sky130 z axis. Transcribed verbatim:
#:
#:     height allli   0.9361 0.10     height v3     3.6311 0.39
#:     height mcon    1.0361 0.34     height allm4  4.0211 0.845
#:     height allm1   1.3761 0.36     height v4     4.8661 0.505
#:     height v1      1.7361 0.27     height allm5  5.3711 1.26
#:     height allm2   2.0061 0.36
#:     height v2      2.3661 0.42
#:     height allm3   2.7861 0.845
#:
#: The stanza is contiguous by construction (``z0[n+1] == z0[n] + t[n]`` for
#: every adjacent pair above — asserted in ``tests/test_pdk_stackup.py``), so
#: the dielectric slab boundaries below are exactly the conductor boundaries;
#: no independent dielectric elevation had to be invented.
#:
#: **Dielectric names/materials source** —
#: ``libs.tech/klayout/tech/xsect/sky130.xs`` (the KLayout XSection process
#: script open_pdks ships for sky130), whose process section names the same
#: films in the same order: ``bpsg_thickness = 0.94`` (pre-metal dielectric,
#: with ``li_bottom = bpsg_thickness``), then ``ild2_thickness`` …
#: ``ild6_thickness`` between successive metals, then ``passv_thickness =
#: 0.6`` of passivation over the top metal. Its boundaries agree with the
#: magic table to within 5 nm (0.94 vs 0.9361, 1.37 vs 1.3761, 2.00 vs 2.0061,
#: 2.78 vs 2.7861, 4.015 vs 4.0211, 5.365 vs 5.3711); the magic values are
#: used here so one self-consistent coordinate system is emitted.
#:
#: **GDS layer/datatype source** — ``libs.tech/klayout/tech/sky130A.map``
#: (open_pdks' own LEF/DEF→GDS layer map) cross-checked against
#: ``libs.tech/klayout/d25/sky130.lyd25``: li1 67/20, mcon 67/44, met1 68/20,
#: via 68/44, met2 69/20, via2 69/44, met3 70/20, via3 70/44, met4 71/20,
#: via4 71/44, met5 72/20.
#:
#: **Permittivity source** — 3.9, the nominal relative permittivity of the
#: SiO₂-based interlayer dielectric of an aluminium BEOL. Corroborated against
#: this same install's own ``sky130A.tech`` parallel-plate area-capacitance
#: coefficients, which are stated in aF/um² to the substrate and therefore
#: satisfy ``C_area = ε0·ε_r / z0``:
#:
#:     defaultareacap allli  locali 36.99  @ z0 0.9361  ->  ε_r = 3.91
#:     defaultareacap allm1  metal1 25.78  @ z0 1.3761  ->  ε_r = 4.01
#:     defaultareacap allm2  metal2 17.50  @ z0 2.0061  ->  ε_r = 3.97
#:
#: (``ε_r = C_area · z0 / ε0`` with ε0 = 8.854 aF/um; re-derived in
#: ``tests/test_pdk_stackup.py`` so the claim is checked, not just asserted.)
#: The passivation nitride's ε_r is **not** published in any open sky130
#: source this repo can cite, so it is emitted as ``null`` rather than
#: guessed. No loss tangent is published for any sky130 dielectric, so
#: ``loss_tangent`` is ``null`` throughout.
#:
#: **Deliberately out of scope** — FEOL conductors (poly and below). The magic
#: ``height`` stanza's FEOL entries (``dnwell``/``nwell``/``alldiff``/
#: ``allpoly``) use an origin that is not consistent with its own BEOL
#: entries (they place poly's top at 0.5062 um while placing li1's bottom at
#: 0.9361 um above a substrate the BEOL entries put at 0), so transcribing
#: them into this one coordinate system would emit a stack that is wrong
#: rather than merely incomplete. The redistribution layer (magic
#: ``mrdlc``/``mrdl``) is likewise omitted: it is absent from both the tech
#: LEFs and ``sky130A.map``, so neither its electrical model nor its GDS
#: layer could be stated here.
SKY130_STACKUP: dict[str, Any] = {
    "family": "sky130",
    "description": "sky130 BEOL stack-up (local interconnect through met5)",
    "variant_prefixes": ("sky130",),
    "references": [
        "open_pdks <PDK_ROOT>/<variant>/libs.tech/magic/<variant>.tech"
        " -- `height <types> <z0_um> <thickness_um>` stanza (elevation,"
        " thickness) and `defaultareacap` coefficients (permittivity"
        " corroboration)",
        "open_pdks <PDK_ROOT>/<variant>/libs.tech/klayout/tech/xsect/sky130.xs"
        " -- process section (dielectric film names/order/thicknesses)",
        "open_pdks <PDK_ROOT>/<variant>/libs.tech/klayout/tech/<variant>.map"
        " -- GDS layer/datatype per routing and cut layer",
    ],
    # z = 0 is the top of the silicon substrate; every elevation below is in
    # micrometres above it.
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
            " 300 K (textbook value, not sky130-specific). z1_um = 0 is this"
            " module's elevation origin, the top of the substrate, matching"
            " the origin open_pdks' magic tech file uses for its BEOL"
            " `height` entries. resistivity_ohm_cm: no open sky130 source"
            " states a doping or resistivity figure -- this repo's cached"
            " open_pdks f6eeac7 `libs.tech` tree (SPICE models, the magic"
            " tech file, the KLayout XSection script) was searched"
            " exhaustively and states none; the `*psubjunction*` SPICE"
            " parameters near the substrate-diode models are"
            " junction-capacitance coefficients, not resistivity. 10 ohm-cm"
            " is therefore a textbook typical value for the lightly-doped"
            " p-type epitaxial layer of a modern bulk CMOS process (sky130"
            " is publicly documented as a p-substrate/p-epi process, and"
            " such epi layers are commonly quoted in the 1-20 ohm-cm range"
            " depending on epi recipe); NOT sky130-specific. It does not"
            " represent the heavily-doped P+ handle wafer beneath the epi"
            " (commonly ~0.01-0.02 ohm-cm, for latch-up immunity), a"
            " different, more heavily-doped region this single figure"
            " leaves unmodeled. z0_um: -725 is the SEMI M1 nominal thickness"
            " of a 200 mm silicon wafer (725 +/- 20 um) -- the wafer size"
            " 130 nm-class nodes predominantly used before the industry's"
            " shift to 300 mm. This is the *physical* wafer thickness, not a"
            " spreading-resistance model's 'effective' depth: for die-scale"
            " tap spacings (tens to hundreds of micrometres) most of this"
            " depth carries negligible current, so a future closed-form"
            " estimator or field solver should treat this figure as an"
            " upper bound and pick its own effective depth, not consume it"
            " directly -- deliberately left as an open modeling question"
            " (issue #2560) rather than an invented precise 'effective'"
            " number"
        ),
    },
    # (name, kind, lef_layer, gds_layer, material, z0_um, thickness_um)
    "conductors": [
        ("li1", "conductor", "li1", "67/20", "titanium nitride", 0.9361, 0.10),
        ("mcon", "via", "mcon", "67/44", "tungsten", 1.0361, 0.34),
        ("met1", "conductor", "met1", "68/20", "aluminium", 1.3761, 0.36),
        ("via", "via", "via", "68/44", "tungsten", 1.7361, 0.27),
        ("met2", "conductor", "met2", "69/20", "aluminium", 2.0061, 0.36),
        ("via2", "via", "via2", "69/44", "tungsten", 2.3661, 0.42),
        ("met3", "conductor", "met3", "70/20", "aluminium", 2.7861, 0.845),
        ("via3", "via", "via3", "70/44", "tungsten", 3.6311, 0.39),
        ("met4", "conductor", "met4", "71/20", "aluminium", 4.0211, 0.845),
        ("via4", "via", "via4", "71/44", "tungsten", 4.8661, 0.505),
        ("met5", "conductor", "met5", "72/20", "aluminium", 5.3711, 1.26),
    ],
    # (name, material, z0_um, z1_um, permittivity, note)
    #
    # A contiguous z partition from the substrate surface to the top of the
    # passivation. Conductors are *embedded in* these slabs (a conductor's
    # z-range lies inside exactly one slab), which is what a field solver
    # needs: the slab states what fills the space laterally between wires on
    # that level, not just between levels.
    "dielectrics": [
        ("pmd", "borophosphosilicate glass (BPSG)", 0.0, 0.9361, 3.9, None),
        ("ild2", "silicon dioxide", 0.9361, 1.3761, 3.9, None),
        ("ild3", "silicon dioxide", 1.3761, 2.0061, 3.9, None),
        ("ild4", "silicon dioxide", 2.0061, 2.7861, 3.9, None),
        ("ild5", "silicon dioxide", 2.7861, 4.0211, 3.9, None),
        ("ild6", "silicon dioxide", 4.0211, 5.3711, 3.9, None),
        (
            "passivation",
            "silicon nitride",
            5.3711,
            7.2311,
            None,
            "spans the met5 level (5.3711-6.6311) plus the 0.6 um nitride"
            " overcoat above it. sky130.xs deposits this nitride"
            " *conformally* over met5 (`deposit(passv_thickness,"
            " passv_thickness, mode: :square)`), so treating the whole level"
            " as one uniform slab is an approximation for widely-spaced top"
            " metal; its permittivity is null regardless, since no open"
            " sky130 source states one",
        ),
    ],
}

#: gf180mcu BEOL stack-up (issue #1616).
#:
#: **Elevation/thickness source** — ``libs.tech/magic/gf180mcuD.tech``
#: (verified against a real ``volare``-fetched ``gf180mcuD``; the same
#: filename pattern and ``height`` stanza is present, byte-for-byte on the
#: BEOL entries, in every open_pdks gf180mcuA/B/C/D build). This is
#: GlobalFoundries/Google's own published, Apache-2.0, non-NDA gf180mcu
#: distribution -- the same open_pdks tree ``SKY130_STACKUP`` cites -- and
#: this is the elevation table magic itself uses for 3D extraction, so it is
#: the authoritative open statement of the gf180mcu z axis. Transcribed
#: verbatim (lines 3279-3287 of the ``open_pdks f6eeac7`` build; re-verified
#: 2026-10-16, identical ``height`` stanzas to the prior ``c6d73a3`` build):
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
#: :func:`_measure_tech_lefs` keys on the tech LEF's own layer name
#: verbatim.
#:
#: **Permittivity source** -- corroborated the same way ``SKY130_STACKUP``'s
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
#: ``SKY130_STACKUP``'s own "Deliberately out of scope" note) -- they are
#: not transcribed here.
GF180MCU_STACKUP: dict[str, Any] = {
    "family": "gf180mcu",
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
        (
            "pmd",
            "silicon dioxide",
            0.0,
            1.23,
            4.0,
            "material name is a generic pre-metal-dielectric assumption --"
            " no XSection script or comparable open gf180mcu source states"
            " it (see the curated-table provenance note)",
        ),
        ("ild2", "silicon dioxide", 1.23, 2.38, 4.0, None),
        ("ild3", "silicon dioxide", 2.38, 3.53, 4.0, None),
        ("ild4", "silicon dioxide", 3.53, 4.68, 4.0, None),
        ("ild5", "silicon dioxide", 4.68, 5.83, 4.0, None),
        (
            "ild6",
            "silicon dioxide",
            5.83,
            6.8325,
            4.0,
            "spans only the met5 level (5.83-6.8325); unlike"
            " _SKY130_STACKUP's top `passivation` slab, this does not"
            " extend over a passivation/overglass overcoat -- no open"
            " gf180mcu source states one's thickness, and this module never"
            " invents an unstated elevation",
        ),
    ],
}
