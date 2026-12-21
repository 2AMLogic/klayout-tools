"""Fixture model decks for the ``klt pdk corners`` tests in ``tests/test_pdk.py``.

The gf180mcu and sky130 decks moved here verbatim (issue #10180) so that
file stays inside its ``file-size-baseline.json`` ceiling; the SG13G2 decks
are new with that issue.
"""

from helpers.pdk_install_fixtures import make_install
from klayout_tools import pdk

#: A minimal gf180mcu-shaped ngspice deck exercising every skew path this
#: command classifies, modeled on the real shape verified against a
#: gf180mcuD volare install (2026-08-05, see the issue's own worked
#: example): `mos` skews via a different named model per corner (`skewed`);
#: `bjt`/`diode`/`mimcap` skew via `.param` overrides on an unchanged shared
#: model (`param`); `res_ff`/`res_ss` deliberately restate the *same*
#: `rsh=60` value `res_typical` uses -- a family present at a non-typical
#: corner that never actually moved, the specific "leaves a family at
#: typical" bug this command exists to catch (`complete: False` at `ff`/
#: `ss`). `fs`/`sf` define only the `mos` family (matching the real deck),
#: leaving every other family unlisted at those corners.
GF180MCU_FIXTURE_DECK = """\
.LIB typical
 .lib 'sm141064.ngspice' nfet_03v3_t
.ENDL
*
.LIB ff
 .lib 'sm141064.ngspice' nfet_03v3_f
.ENDL
*
.LIB ss
 .lib 'sm141064.ngspice' nfet_03v3_s
.ENDL
*
.LIB fs
 .lib 'sm141064.ngspice' nfet_03v3_fs
.ENDL
*
.LIB sf
 .lib 'sm141064.ngspice' nfet_03v3_sf
.ENDL
*
.LIB bjt_typical
.param
+isa=1
.lib 'sm141064.ngspice' bjt_mc
.ENDL
*
.LIB bjt_ff
.param
+isa=1.2
.lib 'sm141064.ngspice' bjt_mc
.ENDL
*
.LIB bjt_ss
.param
+isa=0.8
.lib 'sm141064.ngspice' bjt_mc
.ENDL
*
.LIB diode_typical
.param jsa=1
.lib 'sm141064.ngspice' dio
.ENDL
*
.LIB diode_ff
.param jsa=1.15
.lib 'sm141064.ngspice' dio
.ENDL
*
.LIB diode_ss
.param jsa=0.85
.lib 'sm141064.ngspice' dio
.ENDL
*
.LIB res_typical
.param rsh=60
.lib 'sm141064.ngspice' res
.ENDL
*
.lib res_ff
.param rsh=60
.lib 'sm141064.ngspice' res
.ENDL
*
.LIB res_ss
.param rsh=60
.lib 'sm141064.ngspice' res
.ENDL
*
.LIB mimcap_typical
.param mim_corner=1
.lib 'sm141064_mim.ngspice' cap_mim_new
.ENDL
*
.LIB mimcap_ff
.param mim_corner=0.9
.lib 'sm141064_mim.ngspice' cap_mim_new
.ENDL
*
.LIB mimcap_ss
.param mim_corner=1.1
.lib 'sm141064_mim.ngspice' cap_mim_new
.ENDL
*
.lib moscap_typical
.param cap_corner=1
.lib 'sm141064.ngspice' moscap
.ENDL
*
.lib moscap_ff
.param cap_corner=0.9
.lib 'sm141064.ngspice' moscap
.ENDL
*
.lib moscap_ss
.param cap_corner=1.1
.lib 'sm141064.ngspice' moscap
.ENDL
"""

#: A minimal sky130-shaped ngspice deck reproducing the real, live-verified
#: finding (2026-08-05, sky130A via volare) that sky130's own `.lib <corner>`
#: sections leave one of the two axes at typical depending on which corner
#: family they actually vary: `ss` (a MOSFET process corner) skews `mos` but
#: leaves `resistor_cap` bound to the exact same `r+c/res_typical...` include
#: (and identical `mc_mm_switch` boilerplate param) as `tt` -- the silent-
#: typical bug, caught here as `complete: False`. `ll` is the mirror case
#: (skews `resistor_cap`, leaves `mos` at typical). `mc` has neither a
#: `corners/` nor an `r+c/` include at all (a Monte-Carlo switch corner, not
#: a process corner), so both families report ``section: null``.
SKY130_FIXTURE_DECK = """\
.lib tt
.param mc_mm_switch=0
.include "corners/tt.spice"
.include "r+c/res_typical__cap_typical.spice"
.endl tt

.lib ss
.param mc_mm_switch=0
.include "corners/ss.spice"
.include "r+c/res_typical__cap_typical.spice"
.endl ss

.lib ll
.param mc_mm_switch=0
.include "corners/tt.spice"
.include "r+c/res_low__cap_low.spice"
.endl ll

.lib mc
.param mc_pr_switch=1
.include "parameters/montecarlo.spice"
.endl mc
"""

#: Small SG13G2-shaped corner decks, one per device family and keyed by deck
#: filename, in the shape of IHP-Open-PDK v0.3.0's
#: ``libs.tech/ngspice/models/corner*.lib`` (read 2026-12-21): both MOS decks
#: declare the same ``mos_tt``/``mos_ss`` names, every other deck has names of
#: its own, includes are bare except in the diode deck (quoted, with trailing
#: blanks after its section names), and ``_mismatch`` sections swap the model
#: file while keeping the corner's ``.param`` values. Two sections depart from
#: the real deck on purpose, to reach classifications it never produces:
#: ``cap_wcs`` includes a different model file (``skewed``), and ``dio_ff``
#: restates ``dio_tt`` (a non-typical name that never moved, ``typical``).
SG13G2_FIXTURE_DECKS = {
    "cornerMOSlv.lib": """\
* Typical
.LIB mos_tt
  .param sg13g2_lv_nmos_vfbo = 1.0
  .include sg13g2_moslv_mod.lib
.ENDL mos_tt
.LIB mos_tt_mismatch
  .param sg13g2_lv_nmos_vfbo = 1.0
  .include sg13g2_moslv_mismatch.lib
  .include sg13g2_moslv_mod_mismatch.lib
.ENDL mos_tt_mismatch
.LIB mos_ss
  .param sg13g2_lv_nmos_vfbo = 1.02
  .include sg13g2_moslv_mod.lib
.ENDL mos_ss
.LIB mos_ss_mismatch
  .param sg13g2_lv_nmos_vfbo = 1.02
  .include sg13g2_moslv_mismatch.lib
  .include sg13g2_moslv_mod_mismatch.lib
.ENDL mos_ss_mismatch
""",
    "cornerMOShv.lib": """\
.LIB mos_tt
  .param sg13g2_hv_nmos_vfbo = 1.0
  .include sg13g2_moshv_mod.lib
  .include sg13g2_svaricaphv_mod.lib
.ENDL mos_tt
.LIB mos_ss
  .param sg13g2_hv_nmos_vfbo = 1.03
  .include sg13g2_moshv_mod.lib
  .include sg13g2_svaricaphv_mod.lib
.ENDL mos_ss
""",
    "cornerRES.lib": """\
.LIB res_typ
  .param rsh_rhigh = 1360
.include resistors_mod.lib
.ENDL res_typ
.LIB res_bcs
  .param rsh_rhigh = 1020
.include resistors_mod.lib
.ENDL res_bcs
""",
    "cornerCAP.lib": """\
.LIB cap_typ
.param cap_carea = 1.5E-15
.include capacitors_mod.lib
.ENDL cap_typ
.LIB cap_wcs
.param cap_carea = 1.5E-15
.include capacitors_mod_wcs.lib
.ENDL cap_wcs
""",
    "cornerHBT.lib": """\
.LIB hbt_typ
.param vbic_is = 1.0
.include sg13g2_hbt_mod.lib
.ENDL hbt_typ
.LIB hbt_wcs
.param vbic_is = 1.2
.include sg13g2_hbt_mod.lib
.ENDL hbt_wcs
""",
    "cornerDIO.lib": (
        ".LIB dio_tt    \n"
        "  .param schottky_nbl1_is      = 1.28\n"
        '  .include "diodes.lib"\n'
        ".ENDL dio_tt  \n"
        ".LIB dio_ss   \n"
        "  .param schottky_nbl1_is      = 0.85\n"
        '  .include "diodes.lib"\n'
        ".ENDL dio_ss  \n"
        ".LIB dio_ff  \n"
        "  .param schottky_nbl1_is = 1.28\n"
        "  .include 'diodes.lib'\n"
        ".ENDL dio_ff\n"
    ),
}


def write_sg13g2_corner_decks(variant_dir, decks=None):
    """Write ``decks`` (default :data:`SG13G2_FIXTURE_DECKS`) as
    ``libs.tech/ngspice/models/<filename>`` under ``variant_dir`` and return
    that ``models`` directory."""
    models = variant_dir / "libs.tech" / "ngspice" / "models"
    models.mkdir(parents=True, exist_ok=True)
    chosen = SG13G2_FIXTURE_DECKS if decks is None else decks
    for filename, content in chosen.items():
        (models / filename).write_text(content, encoding="utf-8")
    return models


def sg13g2_corner_report(root, decks=None):
    """`list_corners` for an ``ihp-sg13g2`` install under ``root`` holding
    ``decks``: the report, its corners keyed by name, and the models dir."""
    variant_dir = make_install(root, "ihp-sg13g2", assets=("ngspice",))
    models = write_sg13g2_corner_decks(variant_dir, decks)
    report = pdk.list_corners(root=str(root), variant="ihp-sg13g2")
    return report, {c["corner"]: c for c in report["corners"]}, models


def bound_skews(corner):
    """``{family: skew}`` for the families ``corner`` selects a section of."""
    return {s["family"]: s["skew"] for s in corner["sections"] if s["section"]}
