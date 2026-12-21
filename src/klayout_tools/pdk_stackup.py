"""Normalized PDK cross-section/stackup dump (``klt pdk stackup``, issue #1609).

A GDSII/OASIS file is 2D: it carries ``(layer, datatype)`` polygons and no z
axis at all. Every external E&M/field-solver handoff therefore needs a second
input — the process **stackup**: each conductor's elevation above the
substrate and thickness, each dielectric's z-range and relative permittivity,
and each metal's sheet resistance/conductivity. This module is that input,
keyed by resolved PDK variant, and it is what
``docs/design/em-field-sim-spike.md``'s open question ("where the sky130
stackup table itself lives as a ``klt``-owned asset ... or a new ``klt pdk
stackup`` subcommand") asked for.

Curated vs. derived: why this is not a pure live parse
------------------------------------------------------

``klt pdk em-limits`` (:func:`klayout_tools.pdk_em.em_limits`) is a pure live
parse of the install's tech LEFs, and deliberately owns no table — the
install's own files are the only place its data is stated. That is **not**
true here. Verified against a real ``volare``-fetched ``sky130A``
(``open_pdks f6eeac7``): the tech LEFs
(``libs.ref/*/techlef/*__{min,nom,max}.tlef``) carry ``THICKNESS``,
``RESISTANCE RPERSQ`` (routing layers), and ``RESISTANCE`` (per-cut, via
layers) — but carry **no elevation and no dielectric constant at all**. The
``CAPACITANCE CPERSQDIST``/``EDGECAPACITANCE`` values they do carry already
bake geometry and permittivity together into per-unit-area/edge coefficients,
which a field solver cannot consume as an ε_r.

So this module layers two sources, and says per field which is which:

- **Derived, live, per run** — ``thickness_um``, ``sheet_resistance_ohm_per_sq``
  (routing layers), ``via_resistance_ohm`` (cut layers), read out of the
  resolved install's own tech LEFs via
  :func:`klayout_tools.lef_header.parse_lef_header`, using the same family-wide tech-LEF
  enumeration (:func:`klayout_tools.pdk_em.discover_tech_lefs`) ``em_limits`` uses.
  These are **corner-dependent** in real installs (sky130's ``met1`` sheet resistance is
  0.105/0.125/0.145 Ω/□ at min/nom/max), hence the ``corner`` argument.
- **Curated, checked in here** — ``z0_um``/``z1_um`` elevation and dielectric
  ``permittivity``, which no tech LEF states. Each curated entry cites the
  published, open, non-NDA'd source it was transcribed from (see
  :data:`_SKY130_STACKUP`).

Per-variant, not per-family (issue #10063)
------------------------------------------

A family prefix is not one stack. open_pdks builds ``sky130A`` and ``sky130B``
with different BEOLs (``sky130B`` adds the ReRAM module, thickening ``via1`` from
0.27 to 0.565 µm and lifting met2-met5 by 0.295 µm), and the four gf180mcu
variants ship 3, 4, 5 and 5 routing metals. So the curated geometry is keyed by
**resolved variant** first: :data:`_VARIANT_STACKUPS` maps each of the six curated
variants to the table transcribed from that variant's own
``libs.tech/magic/<variant>.tech``. A same-family name with no table of its own -- an
install literally named ``sky130`` or ``gf180mcu``, or a future ``sky130C`` -- falls
back to the family's default table (:data:`_STACKUPS`: ``sky130A``'s and
``gf180mcuD``'s geometry), exactly as every variant was resolved before, and the
report says so in ``warnings``. The family level is kept for
:func:`supported_families`, the uncurated-family error message and :func:`substrate`,
which is the same for every variant of a family.

An install whose family has no curated table entry raises
:class:`PdkStackupError` rather than emitting a partial stack — a stackup with no z
axis is not a usable field-solver input, and emitting one silently would be worse.
"""

from __future__ import annotations

import math
from typing import Any

from ._text import read_text as _read_text
from .lef_header import parse_lef_header
from .pdk import PdkNotFoundError, find_pdk
from .pdk_em import discover_tech_lefs

__all__ = [
    "PdkStackupError",
    "PdkNotFoundError",
    "DEFAULT_CORNER",
    "DEFAULT_THICKNESS_SOURCE",
    "THICKNESS_SOURCES",
    "supported_families",
    "stackup",
]

#: Default parasitic corner. Mirrors :data:`klayout_tools.pdk._NOMINAL_TECH_LEF_CORNER`
#: -- an open_pdks tech LEF's ``min``/``nom``/``max`` suffix names a *parasitic*
#: corner (routing-layer resistance/capacitance), so the nominal one is the
#: right default for a geometry+RC dump.
DEFAULT_CORNER = "nom"

#: Accepted ``thickness`` arguments, and the default.
#:
#: ``"curated"`` (default) reports the curated stack's own film thicknesses,
#: which are contiguous by construction (``z1_um`` of each level is exactly
#: the ``z0_um`` of the next). ``"tech-lef"`` reports the install's own
#: declared ``THICKNESS`` instead. They are two different published numbers
#: for the same physical film -- open_pdks states sky130's ``met1`` as 0.36 um
#: in its magic elevation table (the 3D-extraction geometry) and 0.35 um in
#: its tech LEFs (the P&R RC-estimation value) -- and mixing the tech LEF's
#: thickness into the curated elevation grid opens ~10 nm gaps between each
#: metal and the via above it, which a field solver would mesh as an open
#: circuit. Hence the default: a gap-free stack is the safer thing to hand a
#: solver, and the tech-LEF reading is never hidden (it is always reported as
#: ``lef_thickness_um``, whichever mode is selected) or unavailable (this
#: flag selects it).
THICKNESS_SOURCES = ("curated", "tech-lef")
DEFAULT_THICKNESS_SOURCE = "curated"

#: Vacuum permittivity in attofarads per micrometre (8.854e-12 F/m = 8.854
#: aF/um). Used only by the ε_r corroboration arithmetic quoted in
#: :data:`_SKY130_STACKUP`'s source notes, kept here so the check in
#: ``tests/test_pdk_stackup.py`` can re-derive it rather than trusting prose.
VACUUM_PERMITTIVITY_AF_PER_UM = 8.8541878128

#: Tolerance for calling two tech LEFs' values for the same field "equal".
#: Same rationale as :data:`klayout_tools.pdk_em._EM_VALUE_ABS_TOL`.
_VALUE_ABS_TOL = 1e-9

#: Tolerance for "the curated stack thickness and the tech LEF's declared
#: ``THICKNESS`` agree". Deliberately loose (1 nm) -- these are two different
#: published numbers for the same physical film (sky130's ``met1`` is 0.36 um
#: in open_pdks' magic tech file vs. 0.35 um in its tech LEFs), and the point
#: of the check is to *surface* that spread as a warning, not to hide it.
_THICKNESS_ABS_TOL = 1e-9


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
#: ``4500`` at ``sky130A.tech`` line 5133), but this module derives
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
#: :func:`_measure_tech_lefs` keys on the tech LEF's own layer name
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
#: agree with GF's on C). :func:`_reduce` reports the minimum across the
#: libraries with its usual "disagree on THICKNESS" warning, so on such an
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

#: Every curated family, keyed by family name, with the table that an
#: install named exactly after the family and any other same-family variant
#: without a table of its own resolve to. Adding a family is a pure data
#: change plus its own provenance block -- no logic below is family-specific.
_STACKUPS: dict[str, dict[str, Any]] = {
    "gf180mcu": _GF180MCU_STACKUP,
    "sky130": _SKY130_STACKUP,
}

#: Every table with a specific resolved variant's own geometry, keyed by
#: case-folded variant name (issue #10063). Built from each table's own
#: ``variant`` -- the one place a curated variant is declared -- so adding a
#: variant is its table plus its provenance block, and
#: :func:`_resolve_table` needs no list of its own.
_VARIANT_STACKUPS: dict[str, dict[str, Any]] = {
    table["variant"].lower(): table
    for table in (
        _SKY130_STACKUP,
        _SKY130B_STACKUP,
        _GF180MCUA_STACKUP,
        _GF180MCUB_STACKUP,
        _GF180MCUC_STACKUP,
        _GF180MCU_STACKUP,
    )
}


class PdkStackupError(Exception):
    """Raised when a PDK install resolves but no curated stackup covers it.

    Deliberately distinct from :class:`klayout_tools.pdk.PdkNotFoundError`:
    "there is no PDK here" and "there is a PDK here, but this repo has not
    curated its cross-section" are different problems with different fixes,
    even though both surface as the same exit code 1 error envelope.
    """


def supported_families() -> list[str]:
    """Every PDK family a curated stackup table exists for, sorted."""
    return sorted(_STACKUPS)


def _resolve_family(variant: str) -> dict[str, Any]:
    """Map a resolved variant name (``sky130A``) to its curated **family**
    table -- the family's default geometry.

    Matching is by documented variant prefix rather than an exhaustive
    variant list so a same-family name without a table of its own (a future
    ``sky130C``, an install literally named ``gf180mcu``) is still covered
    by that family's default table without a code change, while a genuinely
    different process (``ihp-sg13g2``) still fails loudly. It is the
    *fallback* behind :func:`_resolve_table`: a variant with its own table
    (``sky130B``, ``gf180mcuA``) must never reach it, because a family
    prefix is not one stack (issue #10063).
    """
    lowered = variant.lower()
    for table in _STACKUPS.values():
        if any(lowered.startswith(prefix) for prefix in table["variant_prefixes"]):
            return table
    raise PdkStackupError(
        f"no curated stackup for PDK variant '{variant}': this repo curates"
        f" cross-section data (elevation, dielectric permittivity) per PDK"
        f" family, and tech LEFs do not carry those fields, so an uncurated"
        f" variant cannot be reported at all. Curated families:"
        f" {', '.join(supported_families())}"
    )


def _resolve_table(variant: str) -> dict[str, Any]:
    """Map a resolved variant name to the curated table that covers it.

    A variant with a table transcribed from its own files (the six entries
    of :data:`_VARIANT_STACKUPS`, matched case-folded) gets that table;
    every other name falls back to its family's default table through
    :func:`_resolve_family`. The caller tells the two apart with
    :func:`_variant_table`, so the fallback is reported, never silent.
    """
    return _variant_table(variant) or _resolve_family(variant)


def _variant_table(variant: str) -> dict[str, Any] | None:
    """The curated table for exactly this resolved variant, else ``None``."""
    return _VARIANT_STACKUPS.get(variant.lower())


def substrate(variant: str) -> dict[str, Any]:
    """The curated substrate entry for ``variant``'s PDK family, plus the
    ``family`` name it was resolved from (issue #2561).

    Exactly the ``substrate`` block :func:`stackup` reports, reachable
    **without a PDK install**: every field in it (resistivity, elevation,
    permittivity, and the ``source`` prose that qualifies each) is curated
    in this module, none is measured from tech LEFs, so a caller that needs
    only the substrate -- e.g.
    :mod:`klayout_tools.substrate_resistance`'s closed-form spreading
    estimate, which needs ``resistivity_ohm_cm`` and the wafer thickness but
    no BEOL geometry at all -- must not be forced to resolve a ``PDK_ROOT``
    and re-measure the whole stack to get it.

    ``variant`` may be a full variant name (``"sky130A"``) or a bare family
    name (``"sky130"``); both resolve through :func:`_resolve_table`, and
    since every variant table of a family carries that family's substrate
    block, the result depends only on the family. An uncurated family raises
    the same :class:`PdkStackupError`.
    """
    table = _resolve_table(variant)
    return {"family": table["family"], **table["substrate"]}


def _measure_tech_lefs(
    sources: list[dict[str, str]],
) -> dict[str, list[dict[str, Any]]]:
    """Parse every tech LEF in ``sources``, keyed by LEF layer name.

    Each value is one entry per source that declared the layer, carrying the
    live-derived fields this module reports: ``thickness_um``,
    ``resistance_rpersq`` (routing layers) and ``resistance_ohms`` (per cut,
    via layers).
    """
    measured: dict[str, list[dict[str, Any]]] = {}
    for source in sources:
        text = _read_text(source["tech_lef"])
        if text is None:
            continue
        for layer in parse_lef_header(text)["layers"]:
            measured.setdefault(layer["name"], []).append(
                {
                    "cell_library": source["cell_library"],
                    "corner": source["corner"],
                    "tech_lef": source["tech_lef"],
                    "thickness_um": layer["thickness_um"],
                    "resistance_rpersq": layer["resistance_rpersq"],
                    "resistance_ohms": layer["resistance_ohms"],
                }
            )
    return measured


def _reduce(
    entries: list[dict[str, Any]], field: str, *, pick: str
) -> tuple[float | None, bool | None]:
    """Reduce one live-derived field across every tech LEF that declared it.

    Returns ``(value, agrees)``. ``agrees`` is ``None`` when no source
    declared the field at all, ``True`` when every source that did agrees
    within :data:`_VALUE_ABS_TOL`, else ``False``.

    When sources within one corner disagree, ``pick`` selects the **more
    resistive** (pessimistic) reading, so a disagreement never silently
    flatters the resulting electrical model: ``"min"`` for a thickness (a
    thinner film is more resistive), ``"max"`` for a resistance. This mirrors
    :func:`klayout_tools.pdk_em._summarize_em_field`'s ``conservative`` pick,
    which likewise resolves cross-library disagreement in the safe direction
    rather than by file ordering. The disagreement itself is always reported
    (``agrees``, plus a top-level warning), never only papered over.
    """
    present = [entry[field] for entry in entries if entry[field] is not None]
    if not present:
        return None, None
    agrees = all(
        math.isclose(value, present[0], abs_tol=_VALUE_ABS_TOL) for value in present
    )
    return (min(present) if pick == "min" else max(present)), agrees


def _conductivity(
    sheet_resistance_ohm_per_sq: float | None, thickness_um: float | None
) -> float | None:
    """Bulk conductivity in S/m from a sheet resistance and the **emitted**
    thickness: ``sigma = 1 / (R_s * t)``.

    Deliberately paired with the ``thickness_um`` this command emits (not with
    the tech LEF's own declared thickness, when the two differ): a field
    solver meshes the emitted geometry, so pairing sigma with the emitted
    thickness is what makes the solved sheet resistance reproduce the PDK's
    own ``RESISTANCE RPERSQ``. ``None`` when either input is missing or zero.
    """
    if not sheet_resistance_ohm_per_sq or not thickness_um:
        return None
    return 1.0 / (sheet_resistance_ohm_per_sq * thickness_um * 1e-6)


def stackup(
    variant: str | None = None,
    root: str | None = None,
    corner: str = DEFAULT_CORNER,
    thickness: str = DEFAULT_THICKNESS_SOURCE,
) -> dict[str, Any]:
    """Report a resolved PDK variant's cross-section/stackup (issue #1609).

    Resolves one PDK install/variant exactly as :func:`klayout_tools.pdk.find_pdk`
    does (same ``variant``/``root`` arguments, same :class:`PdkNotFoundError`
    when nothing resolves), selects the curated table for **that variant**
    (:func:`_resolve_table`: an exact variant such as ``sky130B`` or
    ``gf180mcuA`` gets the table transcribed from its own magic tech file;
    any other same-family name falls back to the family's default and a
    warning says so -- issue #10063), and overlays the live-derived
    electrical fields read out of the same resolved install's own tech LEFs
    at the requested parasitic ``corner``. Curated geometry and live LEF
    overlay therefore always come from the one resolved variant.

    A bare ``sky130`` or ``gf180mcu`` ``variant`` is an install *name*, not
    an alias: it needs an install with exactly that resolved name and raises
    :class:`PdkNotFoundError` otherwise, including against a ``root`` that
    holds only suffixed variants. The variant selection itself (explicit
    ``variant``, then ``$PDK``, then the first variant in sorted order at
    the first matching root) is :func:`klayout_tools.pdk.find_pdk`'s and is
    not changed here.

    Returns a dict matching the documented JSON schema (``docs/cli/pdk.md``)::

        {
            "schema_version": 1,
            "pdk": <variant name>,
            "root": <absolute install root>,
            "family": <curated family name>,
            "corner": <requested parasitic corner>,
            "thickness_source": "curated" | "tech-lef",  # requested
            "available_corners": [<corner>, ...],
            "curated_source": {"description": str, "references": [str, ...]},
            "sources": [{"cell_library", "corner", "tech_lef"}, ...],
            "substrate": {
                "name", "material", "z0_um", "z1_um", "resistivity_ohm_cm",
                "permittivity", "loss_tangent", "source"
            },
            "conductors": [
                {
                    "name", "kind", "material", "lef_layer", "gds_layer",
                    "z0_um", "z1_um", "thickness_um", "thickness_source",
                    "curated_thickness_um", "lef_thickness_um",
                    "sheet_resistance_ohm_per_sq", "via_resistance_ohm",
                    "conductivity_S_per_m", "agrees"
                },
                ...
            ],
            "dielectrics": [
                {"name", "material", "z0_um", "z1_um", "thickness_um",
                 "permittivity", "loss_tangent", "note"},
                ...
            ],
            "warnings": [str, ...],
        }

    ``conductors``/``dielectrics`` are both emitted in ascending-z order, and
    ``dielectrics`` is a contiguous partition of z from the substrate surface
    (``z0_um == 0``) to the top of the stack -- the passivation for sky130,
    the variant's top metal for gf180mcu -- with conductors embedded inside
    those slabs (see :data:`_SKY130_STACKUP`).

    ``thickness`` selects which of the two published film thicknesses drives
    the emitted geometry (``thickness_um`` and therefore ``z1_um``) --
    ``"curated"`` (default, gap-free) or ``"tech-lef"`` (the install's own
    declared ``THICKNESS``); see :data:`THICKNESS_SOURCES` for why the
    default is the curated one. Both readings are always reported
    (``curated_thickness_um``/``lef_thickness_um``) whichever is selected,
    and a disagreement between them is always warned about, so neither is
    ever hidden. ``thickness_source`` reports which one the emitted geometry
    actually used -- requesting ``"tech-lef"`` for a layer no tech LEF
    declares a ``THICKNESS`` for falls back to ``"curated"`` rather than
    emitting a null-thickness layer.

    Raises :class:`PdkNotFoundError` when no install resolves,
    :class:`PdkStackupError` when one resolves but its family has no curated
    table, and :class:`ValueError` for an unknown ``thickness`` argument.
    """
    if thickness not in THICKNESS_SOURCES:
        raise ValueError(
            f"unknown thickness source '{thickness}':"
            f" expected one of {', '.join(THICKNESS_SOURCES)}"
        )
    info = find_pdk(variant=variant, root=root)
    table = _resolve_table(info["variant"])

    libs_ref = info["assets"]["libs_ref"]
    all_sources = discover_tech_lefs(libs_ref) if libs_ref is not None else []
    available_corners = sorted({source["corner"] for source in all_sources})
    sources = [source for source in all_sources if source["corner"] == corner]

    warnings: list[str] = []
    if _variant_table(info["variant"]) is None:
        warnings.append(
            f"no curated table for variant '{info['variant']}': reporting the"
            f" {table['family']} family default geometry, transcribed from"
            f" {table.get('variant', table['family'])}; its metal inventory and"
            f" elevations may not match this variant"
        )
    if not all_sources:
        warnings.append(
            "no tech LEF found under this install's libs.ref: thickness and"
            " resistance fall back to the curated table and conductivity is"
            " unavailable"
        )
    elif not sources:
        warnings.append(
            f"no tech LEF for corner '{corner}' (available:"
            f" {', '.join(available_corners)}): thickness and resistance fall"
            f" back to the curated table and conductivity is unavailable"
        )

    measured = _measure_tech_lefs(sources)

    conductors: list[dict[str, Any]] = []
    for name, kind, lef_layer, gds_layer, material, z0, curated_t in table[
        "conductors"
    ]:
        entries = measured.get(lef_layer, []) if lef_layer else []
        lef_thickness, thickness_agrees = _reduce(entries, "thickness_um", pick="min")
        sheet_resistance, resistance_agrees = _reduce(
            entries, "resistance_rpersq", pick="max"
        )
        via_resistance, via_agrees = _reduce(entries, "resistance_ohms", pick="max")

        if thickness == "tech-lef" and lef_thickness is not None:
            effective_t, thickness_source = lef_thickness, "tech-lef"
        else:
            effective_t, thickness_source = curated_t, "curated"

        if lef_thickness is not None and not math.isclose(
            lef_thickness, curated_t, abs_tol=_THICKNESS_ABS_TOL
        ):
            warnings.append(
                f"{name}: tech LEF THICKNESS {lef_thickness:g} um differs from"
                f" the curated stack thickness {curated_t:g} um"
                + (
                    "; z1_um follows the tech LEF, so this level is not flush"
                    " with the next curated z0_um"
                    if thickness_source == "tech-lef"
                    else "; z1_um follows the curated (gap-free) value"
                )
            )
        for field, agrees in (
            ("THICKNESS", thickness_agrees),
            ("RESISTANCE RPERSQ", resistance_agrees),
            ("RESISTANCE", via_agrees),
        ):
            if agrees is False:
                warnings.append(
                    f"{name}: tech LEFs at corner '{corner}' disagree on"
                    f" {field}; the more resistive value is reported"
                )

        conductors.append(
            {
                "name": name,
                "kind": kind,
                "material": material,
                "lef_layer": lef_layer,
                "gds_layer": gds_layer,
                "z0_um": z0,
                "z1_um": z0 + effective_t,
                "thickness_um": effective_t,
                "thickness_source": thickness_source,
                "curated_thickness_um": curated_t,
                "lef_thickness_um": lef_thickness,
                "sheet_resistance_ohm_per_sq": sheet_resistance,
                "via_resistance_ohm": via_resistance,
                "conductivity_S_per_m": _conductivity(sheet_resistance, effective_t),
                "agrees": {
                    "thickness_um": thickness_agrees,
                    "sheet_resistance_ohm_per_sq": resistance_agrees,
                    "via_resistance_ohm": via_agrees,
                },
            }
        )

    dielectrics = [
        {
            "name": name,
            "material": material,
            "z0_um": z0,
            "z1_um": z1,
            "thickness_um": z1 - z0,
            "permittivity": permittivity,
            "loss_tangent": None,
            "note": note,
        }
        for name, material, z0, z1, permittivity, note in table["dielectrics"]
    ]

    return {
        "schema_version": 1,
        "pdk": info["variant"],
        "root": info["root"],
        "family": table["family"],
        "corner": corner,
        "thickness_source": thickness,
        "available_corners": available_corners,
        "curated_source": {
            "description": table["description"],
            "references": list(table["references"]),
        },
        "sources": sources,
        "substrate": dict(table["substrate"]),
        "conductors": conductors,
        "dielectrics": dielectrics,
        "warnings": warnings,
    }
