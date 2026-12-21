"""Curated sky130 BEOL stackup tables for ``klt pdk stackup`` (issues #1609, #10063).

The data half of :mod:`klayout_tools.pdk_stackup`, kept in a module of its own
so each family's transcribed provenance sits beside its numbers and no file
outgrows the per-file size ratchet (``scripts/check_file_size_baseline.py``).
Two tables, one per curated resolved variant: :data:`_SKY130_STACKUP`
(``sky130A``, also the family default) and :data:`_SKY130B_STACKUP` (the
ReRAM build). :mod:`klayout_tools.pdk_stackup` registers them and owns every
resolution and live-derivation rule; this module is data only.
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

#: sky130A BEOL stack-up -- and the sky130 family default.
#:
#: **Elevation/thickness source** — ``libs.tech/magic/sky130A.tech``, the
#: ``height <types> <z0> <thickness>`` stanza of the ``cifoutput``-adjacent 3D
#: section (lines 5051-5069 of the ``open_pdks f6eeac7`` build). This is the
#: ``sky130A`` table: it is also what an install literally named ``sky130``
#: and any other same-family variant without a table of its own resolve to.
#: It is *not* sky130B's stack -- that variant's ``-DRERAM`` build has its
#: own, different stanza (:data:`_SKY130B_STACKUP`, issue #10063).
#: open_pdks is efabless's own published, Apache-2.0, non-NDA sky130
#: distribution, and this is the elevation table magic itself uses for 3D
#: extraction, so it is the authoritative open statement of the sky130 z
#: axis. Transcribed verbatim:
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
_SKY130_STACKUP: dict[str, Any] = {
    "family": "sky130",
    # The resolved variant whose own files this table was transcribed from.
    "variant": "sky130A",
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

#: sky130B BEOL stack-up (issue #10063): sky130A with the ReRAM module.
#:
#: open_pdks builds ``sky130B`` with ``-DRERAM`` (upstream
#: ``sky130/Makefile.in``; the define itself is not part of the installed
#: tree), which inserts the ReRAM between met1 and met2 (magic ``reram``,
#: ``calma RERAM 201 20`` at ``sky130B.tech`` line 4045). That is a
#: physically different BEOL from sky130A's, and until issue #10063 this
#: module reported sky130A's elevations for it.
#:
#: **Elevation/thickness source** — ``sky130B/libs.tech/magic/sky130B.tech``,
#: the same ``height <types> <z0> <thickness>`` stanza, lines 5078-5096 of
#: the ``open_pdks f6eeac7`` build (re-verified 2026-12-21 against a real
#: ciel-fetched ``sky130B``). Transcribed verbatim:
#:
#:     height allli   0.9361 0.10     height v3     3.9261 0.39
#:     height mcon    1.0361 0.34     height allm4  4.3161 0.845
#:     height allm1   1.3761 0.36     height v4     5.1611 0.505
#:     height v1      1.7361 0.565    height allm5  5.6661 1.26
#:     height allm2   2.3011 0.36
#:     height v2      2.6611 0.42
#:     height allm3   3.0811 0.845
#:
#: Against :data:`_SKY130_STACKUP`: ``li1``/``mcon``/``met1`` are identical,
#: ``v1`` keeps its z0 (1.7361) but is 0.565 um thick instead of 0.27, and
#: ``allm2``..``allm5``/``v2``..``v4`` are lifted by exactly that 0.295 um
#: with unchanged thicknesses (asserted pairwise in
#: ``tests/test_pdk_stackup.py``). The stanza's MIM-capacitor entries move
#: by the same 0.295 um (``mimcap`` 2.4661 -> 2.7611), which corroborates
#: the shift; they are not routing layers and are not transcribed. Contiguous
#: by construction, like sky130A's.
#:
#: **Dielectric names/materials source** — the film names and order of
#: ``sky130B/libs.tech/klayout/tech/xsect/sky130.xs``, with one caveat that
#: matters here: that script is byte-identical to sky130A's (``diff`` clean
#: at ``f6eeac7``) and still states ``ild3_thickness = 0.27 + m1_thickness``
#: -- the ReRAM-era via1 is **not** modelled in the XSection script. So the
#: slab *boundaries* below come from the magic ``height`` stanza alone, and
#: the script supplies only names and order. The ReRAM module itself is not
#: a routing layer of this stack and is not modelled.
#:
#: **GDS layer/datatype source** — ``sky130B/libs.tech/klayout/tech/sky130B.map``,
#: byte-identical to ``sky130A.map`` (``diff`` clean at ``f6eeac7``), so the
#: mapping is the one :data:`_SKY130_STACKUP` cites.
#:
#: **Permittivity source** — the family's 3.9, corroborated against
#: ``sky130B.tech``'s own ``defaultareacap`` coefficients (its first
#: "Nominal capacitances" block, lines 5331-5469) at sky130B's own
#: elevations:
#:
#:     defaultareacap allli  locali  36.99  @ z0 0.9361  ->  ε_r = 3.91
#:     defaultareacap allm1  metal1  25.78  @ z0 1.3761  ->  ε_r = 4.01
#:     defaultareacap allm2  metal2  14.73  @ z0 2.3011  ->  ε_r = 3.83
#:     defaultareacap allm3  metal3  11.19  @ z0 3.0811  ->  ε_r = 3.89
#:     defaultareacap allm4  metal4   7.84  @ z0 4.3161  ->  ε_r = 3.82
#:     defaultareacap allm5  metal5   5.99  @ z0 5.6661  ->  ε_r = 3.83
#:
#: (``ε_r = C_area · z0 / ε0``; re-derived in ``tests/test_pdk_stackup.py``.)
#: Read against sky130A's elevations, the same coefficients imply an ε_r
#: 6.8-14.4% below 3.9, so they corroborate the 0.295 um shift itself.
#: The passivation nitride's ε_r and every loss tangent stay ``null`` for
#: the reasons :data:`_SKY130_STACKUP` gives.
#:
#: **Not curated here: via1 resistance.** sky130B doubles via1's per-cut
#: resistance in its magic tech file (``contact m2c 9000``, line 5160, vs
#: ``4500`` at ``sky130A.tech`` line 5133), but ``klayout_tools.pdk_stackup`` derives
#: ``via_resistance_ohm`` live from the tech LEFs -- and there the doubling
#: is a *corner*: ``sky130_fd_sc_hd__nom.tlef`` states ``RESISTANCE 4.50``
#: (line 138, identical to sky130A's) while
#: ``sky130_fd_sc_hd__rram__nom.tlef`` states ``9.00`` (line 138).
#: ``--corner rram__nom`` reports it. No resistance is transcribed into
#: this table.
_SKY130B_STACKUP: dict[str, Any] = {
    "family": "sky130",
    "variant": "sky130B",
    "description": (
        "sky130B BEOL stack-up (local interconnect through met5, ReRAM via1)"
    ),
    "variant_prefixes": ("sky130",),
    "references": [
        "open_pdks f6eeac7 <PDK_ROOT>/sky130B/libs.tech/magic/sky130B.tech"
        " -- `height <types> <z0_um> <thickness_um>` stanza, lines 5078-5096"
        " (elevation, thickness) and the first `defaultareacap` block, lines"
        " 5331-5469 (permittivity corroboration)",
        "open_pdks f6eeac7 <PDK_ROOT>/sky130B/libs.tech/klayout/tech/xsect/sky130.xs"
        " -- process section (dielectric film names/order only; the script is"
        " byte-identical to sky130A's and does not model the ReRAM via1)",
        "open_pdks f6eeac7 <PDK_ROOT>/sky130B/libs.tech/klayout/tech/sky130B.map"
        " -- GDS layer/datatype per routing and cut layer (byte-identical to"
        " sky130A.map)",
    ],
    # z = 0 is the top of the silicon substrate; every elevation below is in
    # micrometres above that origin, the same as _SKY130_STACKUP.
    "substrate": _SKY130_STACKUP["substrate"],
    # (name, kind, lef_layer, gds_layer, material, z0_um, thickness_um)
    "conductors": [
        ("li1", "conductor", "li1", "67/20", "titanium nitride", 0.9361, 0.10),
        ("mcon", "via", "mcon", "67/44", "tungsten", 1.0361, 0.34),
        ("met1", "conductor", "met1", "68/20", "aluminium", 1.3761, 0.36),
        ("via", "via", "via", "68/44", "tungsten", 1.7361, 0.565),
        ("met2", "conductor", "met2", "69/20", "aluminium", 2.3011, 0.36),
        ("via2", "via", "via2", "69/44", "tungsten", 2.6611, 0.42),
        ("met3", "conductor", "met3", "70/20", "aluminium", 3.0811, 0.845),
        ("via3", "via", "via3", "70/44", "tungsten", 3.9261, 0.39),
        ("met4", "conductor", "met4", "71/20", "aluminium", 4.3161, 0.845),
        ("via4", "via", "via4", "71/44", "tungsten", 5.1611, 0.505),
        ("met5", "conductor", "met5", "72/20", "aluminium", 5.6661, 1.26),
    ],
    # (name, material, z0_um, z1_um, permittivity, note)
    #
    # The same slab sequence as _SKY130_STACKUP, shifted from ild3 up: each
    # boundary is the `height` z0 of the conductor that starts there.
    "dielectrics": [
        ("pmd", "borophosphosilicate glass (BPSG)", 0.0, 0.9361, 3.9, None),
        ("ild2", "silicon dioxide", 0.9361, 1.3761, 3.9, None),
        (
            "ild3",
            "silicon dioxide",
            1.3761,
            2.3011,
            3.9,
            "spans met1 (1.3761-1.7361) and the 0.565 um ReRAM-era via1"
            " (1.7361-2.3011), so it is 0.925 um thick where sky130A's ild3"
            " is 0.63 um; the boundary is the magic `height` stanza's"
            " `allm2` z0, not the XSection script's ild3_thickness (see the"
            " curated-table provenance note)",
        ),
        ("ild4", "silicon dioxide", 2.3011, 3.0811, 3.9, None),
        ("ild5", "silicon dioxide", 3.0811, 4.3161, 3.9, None),
        ("ild6", "silicon dioxide", 4.3161, 5.6661, 3.9, None),
        (
            "passivation",
            "silicon nitride",
            5.6661,
            7.5261,
            None,
            "spans the met5 level (5.6661-6.9261) plus the 0.6 um nitride"
            " overcoat above it -- _SKY130_STACKUP's `passivation` slab"
            " lifted 0.295 um with the met5 beneath it, with the same"
            " conformal-deposit approximation and the same unstated"
            " permittivity",
        ),
    ],
}
