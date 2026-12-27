"""`klt extract --parasitics` first-order lumped-RC coefficients for the
sky130 deck, and the interconnect corner styles of that table.

:data:`PARASITICS` is the nominal table; the comment above it carries the
provenance of every row. :data:`CORNER_STYLES` (issue #11273) are the four
interconnect corner styles ``--deck-option parasitic_corner=<style>``
selects, transcribed from the same public sky130 magic technology file and
pinned commit as the nominal table, so that a sky130 post-route timing check
or re-simulation can include a high-R or high-C (or low) interconnect leg;
before this the deck offered nominal coefficients only. Chosen over the
PDK's OpenRCX ``min``/``nom``/``max`` rulesets so every coefficient of this
deck, nominal and cornered alike, comes from the one file.
:func:`klayout_tools.decks.parasitics.corner_deck` applies a style. Nothing
here is calibrated to silicon (issue #216 "Non-goals").

Split out of :mod:`.sky130` (issue #11273) because the poly sheet-resistance
corners would have pushed that module past its file-size ratchet, the way
issue #5742 split :mod:`.gf180mcu`'s table into :mod:`.gf180mcu_parasitics`;
re-exported there so the `decks` registry and every `sky130.PARASITICS`
reader is unaffected.
"""

from __future__ import annotations

from .parasitics import (
    CornerCapacitances,
    CornerStyles,
    CutRC,
    LayerRC,
    ParasiticsDeck,
)

# --------------------------------------------------------------------------- #
# `klt extract --parasitics` first-order lumped-RC coefficients
# --------------------------------------------------------------------------- #
#
# Sourced, citable values transcribed from the *public* sky130 magic
# technology file `sky130/magic/sky130.tech` in fossi-foundation/open-pdks
# (GPLv3 -- the same upstream the DRC decks are transcribed from), nominal
# corner (the `variants (),(orig),(si)` block). Sheet resistances come from
# that file's `resist <layer> <milliohms per square>` entries; area/fringe
# capacitances from its `defaultareacap` (aF/um^2) and `defaultperimeter`
# (aF/um) entries -- the parallel-plate and fringe capacitance to the plane
# below. The .tech header credits SkyWater's public PEX/xRC/cap_models;
# nothing NDA'd. Values remain order-of-magnitude and uncalibrated-to-silicon:
# calibrating parasitic-extraction accuracy against silicon is an explicit
# non-goal of this first cut (issue #216 "Non-goals"). `metals` is
# index-aligned with ``sky130.EXTRACTION_DECK``'s `metals` stack: index 0 is
# li1 (local interconnect -- relatively high sheet R), index 1 is met1 (low
# sheet R), index 2 is met2 (issue #508's third connectivity level), indices
# 3-5 are met3/met4/met5 (issue #619's extension to the full li1-through-met5
# stack -- without these three entries, extending `EXTRACTION_DECK.metals`
# alone would have regressed sky130 from a fully-populated `PARASITICS.metals`
# table back into the same "metal level with no R/C coefficient" gap #547
# fixed for gf180mcu, silently zeroing out `--parasitics`'s R/C for any net
# routed on met3 or higher).
# Values expressed as (sheet ohms/square, area cap fF/um^2, fringe cap fF/um).
# This is the nominal table; the interconnect corner styles
# `--deck-option parasitic_corner=` selects follow it (`CORNER_STYLES`).
PARASITICS = ParasiticsDeck(
    # No diffusion role (issue #226): `klt extract`'s M cards already carry
    # AS/AD/PS/PD, and the SPICE device model turns those into junction
    # capacitance, so an area/perimeter cap term on the source/drain diffusion
    # here would double-count it. sky130.tech comments its own active-layer
    # cap out for the same reason (`# Rely on device models to capture *ndiff
    # area cap`).
    diffusion=None,
    # poly gate/interconnect. sheet: `resist (allpolynonres)/active`; perim from
    # sky130.tech `defaultperimeter` for poly (55.27 aF/um). The high/low sheet
    # resistances are the same row in sky130A.tech's `variants (hrhc),(hrlc)`
    # (55800, L5162) and `variants (lrhc),(lrlc)` (42200, L5210) blocks at the
    # pinned commit `cuts` below cites, read by `--deck-option
    # parasitic_corner=`; the corner capacitance rows are in `CORNER_STYLES`.
    poly=LayerRC(
        sheet_res_ohm_sq=48.2,
        sheet_res_high_ohm_sq=55.8,
        sheet_res_low_ohm_sq=42.2,
        cap_area_ff_um2=0.107,
        cap_perim_ff_um=0.05527,
    ),
    metals=(
        # li1 local interconnect. perim from `defaultperimeter` li1 (40.7 aF/um).
        LayerRC(
            sheet_res_ohm_sq=12.8,
            sheet_res_high_ohm_sq=17.0,
            sheet_res_low_ohm_sq=10.5,
            cap_area_ff_um2=0.037,
            cap_perim_ff_um=0.0407,
        ),
        # met1. area/perim from `defaultareacap`/`defaultperimeter` met1
        # (25.78 aF/um^2, 40.57 aF/um).
        LayerRC(
            sheet_res_ohm_sq=0.125,
            sheet_res_high_ohm_sq=0.145,
            sheet_res_low_ohm_sq=0.105,
            cap_area_ff_um2=0.02578,
            cap_perim_ff_um=0.04057,
        ),
        # met2 (issue #508). sheet: `resist (allm2)/metal2` in the same
        # nominal `variants (),(orig),(si)` block as met1 above (125
        # milliohms/sq = 0.125 ohm/sq, identical to met1's own value in that
        # block); area/perim from the matching nominal `defaultareacap`/
        # `defaultperimeter allm2 metal2` entries (17.5 aF/um^2, 37.76 aF/um).
        LayerRC(
            sheet_res_ohm_sq=0.125,
            sheet_res_high_ohm_sq=0.145,
            sheet_res_low_ohm_sq=0.105,
            cap_area_ff_um2=0.0175,
            cap_perim_ff_um=0.03776,
        ),
        # met3 (issue #619). sheet: `resist (allm3)/metal3` in the same
        # nominal `variants (),(orig),(si)` block as met1/met2 above (47
        # milliohms/sq = 0.047 ohm/sq); area/perim from the matching nominal,
        # non-RERAM `defaultareacap`/`defaultperimeter allm3 metal3` entries
        # (12.37 aF/um^2, 40.99 aF/um, the `#else (!RERAM)` branch met1/met2
        # above were transcribed from too).
        LayerRC(
            sheet_res_ohm_sq=0.047,
            sheet_res_high_ohm_sq=0.056,
            sheet_res_low_ohm_sq=0.038,
            cap_area_ff_um2=0.01237,
            cap_perim_ff_um=0.04099,
        ),
        # met4 (issue #619). sheet: `resist (allm4)/metal4`, same nominal
        # block and `#ifdef METAL5` guard sky130.tech wraps met4/met5 in (47
        # milliohms/sq = 0.047 ohm/sq, identical to met3's own value in that
        # block); area/perim from the matching nominal, non-RERAM
        # `defaultareacap`/`defaultperimeter allm4 metal4` entries (8.42
        # aF/um^2, 36.68 aF/um).
        LayerRC(
            sheet_res_ohm_sq=0.047,
            sheet_res_high_ohm_sq=0.056,
            sheet_res_low_ohm_sq=0.038,
            cap_area_ff_um2=0.00842,
            cap_perim_ff_um=0.03668,
        ),
        # met5 (issue #619). sheet: `resist (allm5)/metal5`, same nominal
        # block (29 milliohms/sq = 0.029 ohm/sq); area/perim from the
        # matching nominal, non-RERAM `defaultareacap`/`defaultperimeter
        # allm5 metal5` entries (6.32 aF/um^2, 38.85 aF/um).
        LayerRC(
            sheet_res_ohm_sq=0.029,
            sheet_res_high_ohm_sq=0.036,
            sheet_res_low_ohm_sq=0.021,
            cap_area_ff_um2=0.00632,
            cap_perim_ff_um=0.03885,
        ),
    ),
    # Per-cut via resistance and the interconnect-resistance corners (issue
    # #3053), from `sky130A.tech` at the pinned PDK commit
    # f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7. `contact` rows are milliohm
    # per cut, divided by 1000. Nominal: `variants (),(orig),(si)` block
    # (L5132-5138); high-R: `variants (hrhc),(hrlc)` (L5180-5186); low-R:
    # `variants (lrhc),(lrlc)` (L5228-5234). The high/low *metal* sheet
    # resistances on `metals` above are from L5166-5170 / L5214-5218 (li1 is
    # `allli`, L5165 / L5213; nominal L5117-5122); cuts differ per layer.
    # `lower_metal_index` is the level the cut lands on: mcon = li1->met1,
    # m2c = met1->met2, m3c = met2->met3, via3 = met3->met4, via4 =
    # met4->met5. Not curated: the diffusion contacts (`ndc`, `pdc`, ...),
    # `mimcc`/`mim2cc`, and `mrdlc` (RDL, outside this stack); the poly
    # contact is `poly_contact` below.
    cuts=(
        CutRC("mcon", 0, nominal_ohm=9.3, high_ohm=23.0, low_ohm=1.6),
        CutRC("m2c", 1, nominal_ohm=4.5, high_ohm=15.0, low_ohm=2.0),
        CutRC("m3c", 2, nominal_ohm=3.41, high_ohm=8.0, low_ohm=0.5),
        CutRC("via3", 3, nominal_ohm=3.41, high_ohm=8.0, low_ohm=0.5),
        CutRC("via4", 4, nominal_ohm=0.38, high_ohm=0.891, low_ohm=0.012),
    ),
    # The poly->li1 contact (licon, issue #6917): `contact pc,xpc` in the
    # same three corner blocks as `cuts` above -- nominal `152000` (L5131),
    # high-R `252000` (L5179), low-R `52000` (L5227), milliohm per cut /
    # 1000. A separate field, not a `cuts` row: `cuts` is keyed by
    # `lower_metal_index` between two metals, and poly is not one, so the
    # index is unused here.
    poly_contact=CutRC("pc", 0, nominal_ohm=152.0, high_ohm=252.0, low_ohm=52.0),
    # `defaultoverlap` vertical plate-coupling coefficients (issue #760,
    # Extract Stage 2a): entry `i` is the coefficient between `metals[i]`
    # (lower plate) and `metals[i+1]` (upper plate), so a fully-populated
    # table has `len(metals) - 1` = 5 entries for this li1+met1..met5 stack.
    #
    # Transcribed from sky130.tech's nominal `variants (),(orig),(si)` block
    # -- the same block `metals` above is sourced from, and the first of the
    # file's three corner blocks (the others being `variants (hrhc),(lrhc)`
    # and `variants (hrlc),(lrlc)`, the max/min-capacitance corners
    # `--deck-option parasitic_corner=` selects through `CORNER_STYLES`,
    # issue #11273). Only the `allmN metalN allmM metalM` / `allm1 metal1
    # allli locali` rows are used (conductor-over-conductor on *adjacent*
    # levels); the same block's `... nwell,pwell well` and `... allpolynonres
    # active` rows describe overlap onto the substrate/poly the existing
    # `cap_area_ff_um2` ground term already covers, and its non-adjacent rows
    # (e.g. `allm3 metal3 allm1 metal1`) are Stage 2's non-adjacent-level
    # extension, not this one. Magic states these in aF/um^2; divided by 1000
    # to fF/um^2, matching `cap_area_ff_um2`'s convention above.
    metal_overlaps=(
        # li1 (idx0) <-> met1 (idx1): `defaultoverlap allm1 metal1 allli
        # locali 114.20`.
        0.11420,
        # met1 (idx1) <-> met2 (idx2): `defaultoverlap allm2 metal2 allm1
        # metal1 133.86`.
        0.13386,
        # met2 (idx2) <-> met3 (idx3): `defaultoverlap allm3 metal3 allm2
        # metal2 86.19`.
        0.08619,
        # met3 (idx3) <-> met4 (idx4): `defaultoverlap allm4 metal4 allm3
        # metal3 84.03`.
        0.08403,
        # met4 (idx4) <-> met5 (idx5): `defaultoverlap allm5 metal5 allm4
        # metal4 68.33`.
        0.06833,
    ),
    # `defaultsidewall` lateral (same-layer) coupling coefficients (issue
    # #976, Epic #709 Phase 2a) -- entry `i` describes `metals[i]`'s own
    # same-layer coupling (unlike `metal_overlaps`' adjacent-*pair*
    # indexing), so this table has `len(metals)` = 6 entries for this
    # li1..met5 stack. First parameter only (aF/um, divided by 1000 to
    # fF/um to match `cap_perim_ff_um`'s convention); the second parameter's
    # exact magic semantics are an open question (roadmap open question #1),
    # deliberately not transcribed (see `metal_sidewall_lookback_um` below
    # for what this deck uses instead). Same nominal `variants (),(orig),
    # (si)` block `metal_overlaps` above is sourced from.
    metal_sidewalls=(
        # li1 (idx0): `defaultsidewall allli locali 25.5 0.14`.
        0.0255,
        # met1 (idx1): `defaultsidewall allm1 metal1 44 0.25`.
        0.044,
        # met2 (idx2): `defaultsidewall allm2 metal2 50 0.3`.
        0.050,
        # met3 (idx3): `defaultsidewall allm3 metal3 74.0 0.40`.
        0.074,
        # met4 (idx4): `defaultsidewall allm4 metal4 94.0 0.57`.
        0.094,
        # met5 (idx5): `defaultsidewall allm5 metal5 155 0.5`.
        0.155,
    ),
    # Lateral-coupling lookback distance per metal level (issue #976): **2x**
    # this deck's own same-layer minimum-spacing DRC rule for that level (see
    # `sky130.DECK`), not magic's own `defaultsidewall` second parameter (see
    # `metal_sidewalls`' comment above for why). Exactly the bare minimum
    # spacing was tried first and rejected: a `separation_check(d)` only
    # reports edges *closer than* `d`, so a 1x lookback can only fire on a
    # DRC-*illegal* layout -- measured directly on the routed `gcd` corpus
    # fixture (`tests/corpus/place_and_route/gcd.gds.gz`) via a raw
    # `Region.space_check` self-scan per layer: zero same-layer facing pairs
    # at 1x minimum spacing on every populated level (li1/met1/met2/met3/
    # met4) vs. thousands at 2x (li1: 0 -> 17 668, met1: 0 -> 7 793), i.e.
    # real detail-routed pitch sits at roughly double the bare minimum, not
    # at it. 2x is a round, empirically-grounded choice that captures
    # genuinely near-neighbour routing on a DRC-clean layout; it is not a
    # decode of magic's second parameter (still an open question), and a
    # narrower lookback model is a named follow-on, not this issue's scope.
    metal_sidewall_lookback_um=(
        0.34,  # li1 (idx0): 2x `li1.space.1` (0.17).
        0.28,  # met1 (idx1): 2x `met1.space.1` (0.14).
        0.28,  # met2 (idx2): 2x `met2.space.1` (0.14).
        0.6,  # met3 (idx3): 2x `met3.space.1` (0.3).
        0.6,  # met4 (idx4): 2x `met4.space.1` (0.3).
        3.2,  # met5 (idx5): 2x `met5.space.1` (1.6).
    ),
)

# sky130A.tech at open-pdks f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7 (Ciel
# install), the file and commit `PARASITICS` above cites. Resistance comes
# from `variants (hrhc),(hrlc)` (L5141-5188) and `variants (lrhc),(lrlc)`
# (L5189-5236): poly `resist (allpolynonres)/active` 55800 / 42200 (L5162 /
# L5210), li1 `resist (allli)/locali` 17000 / 10500 (L5165 / L5213), met1 to
# met5 `resist (allmN)/metalN` (L5166-5170 / L5214-5218), and the `contact`
# rows (L5179-5186 / L5227-5234). Capacitance comes from `variants
# (hrlc),(lrlc)`, "Minimum corner capacitances" (L5483-5700), and `variants
# (hrhc),(lrhc)`, "Maximum corner capacitances" (L5701-5916). Magic states
# aF/um^2 (area, overlap) and aF/um (fringe, sidewall); divided by 1000 to
# fF, the convention of the nominal table.
#
# Row order: poly (`*poly active`), li1 (`allli locali`), then met1 to met5
# (`allm1 metal1` .. `allm5 metal5`), matching `(poly, *metals)`; the five
# adjacent `defaultoverlap` pairs met1/li1 to met5/met4 (`metal_overlaps`
# order); the six `defaultsidewall` rows li1 to met5 (`metal_sidewalls`).
#
# Transcribed as published, uneven rows included rather than adjusted:
#   - high-C `defaultoverlap allm2 metal2 allm1 metal1` is 313.0 aF/um^2,
#     against 133.86 nominal and 80.4 low-C;
#   - the high-C `defaultsidewall` of every metal sits *below* its nominal
#     value (met1 37.6 against 44, met5 118.7 against 155) while li1's rises
#     above its nominal (28.7 against 25.5; its low-C row, 26.7, does too).
#
# Deliberately not transcribed: roles `PARASITICS` does not model -- the
# diffusion contacts (`ndc`, `pdc`, ...), non-adjacent and
# substrate/poly `defaultoverlap` rows, the poly `defaultsidewall`, and
# every `defaultsideoverlap` row.
_HIGH_C = CornerCapacitances(
    # `defaultareacap`: poly 155.0 (L5733), li1 49.7 (L5740), met1 35.7
    # (L5756), met2 23.5 (L5778), met3 16.3 (L5806), met4 10.7 (L5838), met5
    # 7.76 (L5875).
    area_ff_um2=(
        0.155,
        0.0497,
        0.0357,
        0.0235,
        0.0163,
        0.0107,
        0.00776,
    ),
    # `defaultperimeter`: poly 64.82 (L5734), li1 47.02 (L5741), met1 49.59
    # (L5757), met2 46.03 (L5779), met3 47.38 (L5807), met4 42.40 (L5839),
    # met5 44.91 (L5876).
    fringe_ff_um=(
        0.06482,
        0.04702,
        0.04959,
        0.04603,
        0.04738,
        0.0424,
        0.04491,
    ),
    # `defaultoverlap`: met1/li1 215.0 (L5771), met2/met1 313.0 (L5798),
    # met3/met2 131.0 (L5832), met4/met3 191.0 (L5869), met5/met4 115.0
    # (L5911).
    overlap_ff_um2=(0.215, 0.313, 0.131, 0.191, 0.115),
    # `defaultsidewall`: li1 28.7 (L5739), met1 37.6 (L5755), met2 40.2
    # (L5776), met3 60.6 (L5804), met4 65.4 (L5837), met5 118.7 (L5874).
    sidewall_ff_um=(0.0287, 0.0376, 0.0402, 0.0606, 0.0654, 0.1187),
)
_LOW_C = CornerCapacitances(
    # `defaultareacap`: poly 80.4 (L5515), li1 29.3 (L5522), met1 20.2
    # (L5538), met2 14.0 (L5560), met3 10.2 (L5588), met4 7.28 (L5620), met5
    # 5.56 (L5657).
    area_ff_um2=(
        0.0804,
        0.0293,
        0.0202,
        0.014,
        0.0102,
        0.00728,
        0.00556,
    ),
    # `defaultperimeter`: poly 48.83 (L5516), li1 35.69 (L5523), met1 34.41
    # (L5539), met2 32.60 (L5561), met3 36.05 (L5589), met4 32.39 (L5621),
    # met5 34.65 (L5658).
    fringe_ff_um=(
        0.04883,
        0.03569,
        0.03441,
        0.0326,
        0.03605,
        0.03239,
        0.03465,
    ),
    # `defaultoverlap`: met1/li1 77.2 (L5553), met2/met1 80.4 (L5580),
    # met3/met2 59.5 (L5614), met4/met3 57.6 (L5651), met5/met4 48.7 (L5693).
    overlap_ff_um2=(0.0772, 0.0804, 0.0595, 0.0576, 0.0487),
    # `defaultsidewall`: li1 26.7 (L5521), met1 35.6 (L5537), met2 37.61
    # (L5558), met3 52.0 (L5586), met4 53.7 (L5619), met5 81.5 (L5656).
    sidewall_ff_um=(0.0267, 0.0356, 0.03761, 0.052, 0.0537, 0.0815),
)

# The four styles `--deck-option parasitic_corner=` accepts for this deck
# beyond `nominal`, the same names and R/C grouping as gf180mcu (#8134);
# `parasitics.corner_deck` applies one to `PARASITICS`.
CORNER_STYLES: CornerStyles = {
    "hrhc": ("high", _HIGH_C),
    "hrlc": ("high", _LOW_C),
    "lrhc": ("low", _HIGH_C),
    "lrlc": ("low", _LOW_C),
}
