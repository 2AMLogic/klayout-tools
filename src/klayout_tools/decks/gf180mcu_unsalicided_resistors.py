"""gf180mcu's other three unsalicided resistors -- `npolyf_u`, `nplus_u` and
`pplus_u` (issue #9403).

`res_extraction.lvs` at `f6eeac7` extracts five SAB-marked `RES_MK` classes
outside DNWELL. :mod:`.gf180mcu` declares `ppolyf_u` and its high-sheet-rho
siblings; :data:`UNSALICIDED_RESISTORS` is the remaining three, spliced into
that deck's ``resistors`` beside ``ppolyf_u``. A size-split: the primary
module sits at its file-size ceiling, and this one never imports it back.

Provenance: this module is listed in ``gf180mcu.DRC_RULE_SOURCES``, so
``provenance.deck.content_hash`` covers the device declarations made here.
"""

from __future__ import annotations

from . import ResistorDevice
from .extraction_resistor_well import ResistorWell
from .gf180mcu_lvs_provenance import _gf180mcu_lvs_provenance

# `rule_decks/res_extraction.lvs` at `f6eeac7`, read from the same real
# fetched `gf180mcuB` install `gf180mcu.py`'s own resistor notes cite:
#
#     nplus_exclude = nwell | dualgate | resistor | poly2 | pplus | res_exclude
#     nplus_u_layer = ncomp & sab & res_mk - dnwell - nplus_exclude
#     extract_devices(resistor_with_bulk('nplus_u', 60, BResistor),
#                     { 'R' => nplus_u_layer, 'C' => nplus_cont, 'W' => sub })
#
#     pplus_exclude = lvpwell | dualgate | poly2 | nplus | resistor | res_exclude
#     pplus_u_layer = pcomp & nwell & sab & res_mk - dnwell - pplus_exclude
#     extract_devices(resistor_with_bulk('pplus_u', 185, BResistor),
#                     { 'R' => pplus_u_layer, 'C' => pplus_cont, 'W' => nwell_con })
#
#     poly_exclude  = comp | res_exclude
#     npoly_exclude = poly_exclude | pplus | resistor
#     npolyf_u_sub_layer   = nplus & poly2 & sab & res_mk
#                            - dnwell - npoly_exclude - nwell
#     npolyf_u_nwell_layer = nplus & poly2 & sab & res_mk
#                            - dnwell - npoly_exclude & nwell
#     extract_devices(resistor_with_bulk('npolyf_u', 310, BResistor),
#                     { 'R' => npolyf_u_sub_layer, 'C' => poly2_con, 'W' => sub })
#
# with `general_derivations.lvs`: `ncomp = comp.and(nplus)`, `pcomp =
# comp.and(pplus)`, `ntap = ncomp.and(nwell).not(res_mk)`, `nwell_con =
# nwell.not(res_mk)`, `poly2_con = poly2.not(res_mk).not(plfuse)`; and
# `general_connections.lvs`: `connect(nwell_con, ntap)`, `connect(ntap,
# contact)`.
#
# Sheet resistances cross-checked against two further sources in the same
# install. The magic technology file `libs.tech/magic/gf180mcuB.tech` reads
# `resist (rnd)/active 60000`, `resist (rpd)/active 185000` and `resist
# (rnp)/active 310000` (milliohms per square) for `device rsubcircuit nplus_u
# rnd *ndiff allpsub`, `pplus_u rpd *pdiff allnwell` and `npolyf_u rnp *poly
# allnwell,allpsub`; and `libs.tech/ngspice/sm141064.ngspice` declares
# `.subckt nplus_u 1 2 3 r_length=l r_width=w` (likewise `pplus_u`,
# `npolyf_u` -- three pins, the `ppolyf_u` convention `pdk_models.py` binds)
# with `.param rsh_nplus_u=60` / `rsh_pplus_u=185` / `rsh_npolyf_u=310`.
#
# Approximations relative to that derivation, in `ppolyf_u`'s own spirit:
#
# - `res_exclude` (esd, fusewindow_d, polyfuse, diode_mk, drc_bjt, nat,
#   mos_cap_mk, esd_mk, lvs_source, efuse_mk, plfuse, mvsd, mvpsd,
#   ldmos_xtor, schottky_diode) is **not** modelled, exactly as for
#   `ppolyf_u`: a body also carrying one of them extracts as its class here.
#   Every other `*_exclude` member is a layer this deck already reads, kept
#   as a plain `excludes` subtraction (upstream's `.not(...)` clips the same
#   way).
# - Terminals are the body conductor minus every recognised body, not
#   upstream's implant-split `nplus_cont`/`pplus_cont` (`ncomp`/`pcomp`): a
#   diffusion resistor's heads carry the body's implant, so the two differ
#   only for an abutting diffusion of the other doping, which no correct
#   drawing has.
# - `npolyf_u` keeps ONE entry with `bulk_to_substrate=True`, so a body over
#   Nwell reports `w` on the substrate where the runset gives `nwell_con` --
#   `ppolyf_u`'s own documented approximation for the identical `_sub` /
#   `_nwell` split (value and name are the same either way).
# - `pplus_u` has no substrate form (`'W' => nwell_con` alone), so its bulk
#   is not approximated: `well` declares the whole body inside Nwell and `w`
#   is the Nwell conductor joined to its contacted n+ tie (`ntap`). The
#   requirement is judged per whole body (the #8355 DNWELL idiom): the runset
#   clips a body that crosses the well edge and `pplus_cont` (`.inside(nwell)`)
#   leaves that fragment one head short, so it extracts nothing there and
#   nothing here -- not a shorter resistor whose second head is the part of
#   the bar outside the well.
# - All three declare `terminal_enclosure_um=0.22`, the #5889 field. SB.10
#   (`poly2.enclosing.sab.1`) for the poly body and SB.7 for the diffusion
#   ones (`sab.rb`: `sab.enclosed(comp_sab, 0.22.um, euclidian)`, "COMP
#   extension beyond related salicide block") each mandate a 220 nm conductor
#   band around SAB, which would else wrap the body and merge the two heads
#   into one terminal. See `ResistorDevice.terminal_enclosure_um` and
#   `docs/cli/extract.md`, "Drawn resistors".
# - Not modelled, and excluded rather than guessed: the `_dw` (DNWELL)
#   variants, which `CONSIDER_DN_DW_FEATURES` folds onto these names, a
#   Dualgate-marked body (in both diffusion `*_exclude` sets), and the
#   salicided `_s` classes, which lack SAB.

_RES_EXTRACTION = "libs.tech/klayout/tech/lvs/rule_decks/res_extraction.lvs"

# Nwell (21/0) and its contacted n-tie, `general_derivations.lvs`'s
# `ntap = ncomp.and(nwell).not(res_mk)`; a tie a Poly2 gate crosses is a MOS
# source/channel/drain, not a tap (the `_DNWELL_INSIDE` idiom, #8355).
_NWELL_INSIDE = ResistorWell(
    (21, 0),
    inside=True,
    tap_requires=((22, 0), (32, 0)),  # Comp, Nplus
    tap_excludes=((110, 5),),  # RES_MK
    tap_not_interacting=((30, 0),),  # Poly2
)

UNSALICIDED_RESISTORS: tuple[ResistorDevice, ...] = (
    ResistorDevice(
        name="npolyf_u",  # gf180mcu_fd_pr__npolyf_u
        body=(30, 0),  # Poly2
        marker=(110, 5),  # RES_MK
        sheet_rho_ohm_sq=310.0,  # res_extraction.lvs / magic `rnp`, see above
        requires=(
            (32, 0),  # Nplus -- n+ doped poly (vs. Pplus's ppolyf_u)
            (49, 0),  # SAB   -- unsalicided (vs. npolyf_s, 6.8 ohm/sq)
        ),
        excludes=(
            (22, 0),  # Comp   -- a marked gate is a transistor
            (31, 0),  # Pplus  -> ppolyf_u, not this one
            (62, 0),  # Resistor -> ppolyf_u_{1k,2k,3k} high-sheet-rho poly
            (12, 0),  # DNWELL -> the `_dw` (deep-nwell) device variant
        ),
        bulk_to_substrate=True,  # upstream extracts it with 'W' => sub
        terminal_enclosure_um=0.22,
        provenance=_gf180mcu_lvs_provenance(
            _RES_EXTRACTION, "gf180mcu_fd_pr__npolyf_u"
        ),
    ),
    ResistorDevice(
        name="nplus_u",  # gf180mcu_fd_pr__nplus_u
        body=(22, 0),  # Comp -- n+ diffusion (`ncomp`), a deck conductor
        marker=(110, 5),  # RES_MK
        sheet_rho_ohm_sq=60.0,  # res_extraction.lvs / magic `rnd`, see above
        requires=(
            (32, 0),  # Nplus -- `ncomp = comp.and(nplus)`
            (49, 0),  # SAB   -- unsalicided (vs. nplus_s, 6.3 ohm/sq)
        ),
        excludes=(
            (21, 0),  # Nwell    -- n+ inside Nwell is a well tie, not this
            (55, 0),  # Dualgate -- in `nplus_exclude`; no MV flavour is modelled
            (62, 0),  # Resistor
            (30, 0),  # Poly2    -- a marked gate is a transistor
            (31, 0),  # Pplus
            (12, 0),  # DNWELL   -> the `_dw` (deep-nwell) device variant
        ),
        bulk_to_substrate=True,  # upstream extracts it with 'W' => sub
        terminal_enclosure_um=0.22,  # SB.7: COMP enclosing SAB, see above
        provenance=_gf180mcu_lvs_provenance(_RES_EXTRACTION, "gf180mcu_fd_pr__nplus_u"),
    ),
    ResistorDevice(
        name="pplus_u",  # gf180mcu_fd_pr__pplus_u
        body=(22, 0),  # Comp -- p+ diffusion (`pcomp`), a deck conductor
        marker=(110, 5),  # RES_MK
        sheet_rho_ohm_sq=185.0,  # res_extraction.lvs / magic `rpd`, see above
        requires=(
            (31, 0),  # Pplus -- `pcomp = comp.and(pplus)`
            (49, 0),  # SAB   -- unsalicided (vs. pplus_s, 7 ohm/sq)
        ),
        excludes=(
            (204, 0),  # LVPWELL  -> the `_dw` (deep-nwell) device variant
            (55, 0),  # Dualgate -- in `pplus_exclude`; no MV flavour is modelled
            (30, 0),  # Poly2    -- a marked gate is a transistor
            (32, 0),  # Nplus    -> nplus_u, or a well tie
            (62, 0),  # Resistor
            (12, 0),  # DNWELL   -> the `_dw` (deep-nwell) device variant
        ),
        well=_NWELL_INSIDE,  # whole body inside Nwell; 'W' => nwell_con
        terminal_enclosure_um=0.22,  # SB.7: COMP enclosing SAB, see above
        provenance=_gf180mcu_lvs_provenance(_RES_EXTRACTION, "gf180mcu_fd_pr__pplus_u"),
    ),
)
