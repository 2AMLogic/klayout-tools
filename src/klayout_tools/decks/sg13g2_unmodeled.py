"""sg13g2 curated-deck unmodeled registries: the voltage-domain/device-marker
notes and the untranscribed-rule ids the deck reports so an omission is loud.

Split out of :mod:`.sg13g2` verbatim to keep that module under its file-size
ceiling (issue #5916's cut-containment work needed the headroom);
``sg13g2`` re-exports all three names, and every comment below that says
"this deck", "``DECK`` above" or "``EXTRACTION_DECK`` below" refers to
:mod:`.sg13g2`, whose definitions these registries annotate. The DRM rule
families issue #9998 disclosed live in :mod:`.sg13g2_unmodeled_families`.
"""

from .sg13g2_unmodeled_families import DRM_FAMILY_UNMODELED_RULES

# Voltage-domain marker layer this deck draws but does not *fully* model the
# DRC/extraction scoping of (issue #552's `decks.get_unmodeled_voltage_markers`,
# the same mechanism gf180mcu.py registers its own `Dualgate` marker under).
# sg13g2's `general_derivations.lvs` splits every MOS device recognition rule
# into a "-LV" (thin, default gate oxide) and "-HV" (thick gate oxide) pair
# keyed off `thickgateox_drw` (44/0, see `ngate_lv_base`/`ngate_hv_base` in
# that file): `ngate_lv_base = ngate.not(thickgateox_drw)`, `ngate_hv_base =
# ngate.and(thickgateox_drw)` (and the PMOS analogues).
#
# What issue #1231 closed: `EXTRACTION_DECK` below now declares one
# `mos_flavours` entry keyed on this same marker (see `MOSFlavour`'s own
# docstring in `decks/__init__.py`), so a transistor drawn inside ThickGateOx
# is recognised in its own extraction pass and binds the real
# `sg13_hv_nmos`/`sg13_hv_pmos` models under `--pdk` instead of silently
# taking the thin-oxide ("-LV") ones -- and `extract.py`'s own MOS
# `voltage_domain_warnings` stops firing for this marker (it only ever warned
# about that *MOS binding* gap). This mirrors exactly what #1111 did for
# gf180mcu's `Dualgate`.
#
# What is NOT modelled, and is what this entry still warns about: every DRC
# rule in `DECK` above applies the general-case FEOL thresholds regardless of
# ThickGateOx's presence -- sg13g2's own DRM scopes several FEOL rules to the
# thick-oxide domain (e.g. `Gat.a1`/`Gat.a2`'s channel-length-specific GatPoly
# widths, themselves compound `ngate`/`pgate` derivations of GatPoly, Activ,
# NWell *and* this marker -- see the module docstring's "Scope guard"), and
# none of that is transcribed here. So the registry entry stays, with its
# description narrowed to the DRC-rule residue.
UNMODELED_VOLTAGE_MARKERS: dict[tuple[int, int], str] = {
    (44, 0): (
        "ThickGateOx (44/0) marks sg13g2's thick-gate-oxide ('-HV') MOS "
        "voltage domain (see general_derivations.lvs's ngate_hv_base/"
        "pgate_hv_base). EXTRACTION_DECK models it for MOS device "
        "recognition/model binding (issue #1231: sg13_hv_nmos/sg13_hv_pmos "
        "under --pdk); this curated deck's DRC rules still apply the "
        "general-case ('-LV') thresholds to geometry regardless of "
        "ThickGateOx's presence (e.g. the Gat.a1/Gat.a2 channel-length-"
        "specific GatPoly widths, not transcribed in this deck yet)."
    ),
}

# Device-recognition marker layers this deck draws but has no native
# recognition for (issue #3858), surfaced as a `klt extract` `warnings[]`
# entry via `decks.get_unmodeled_device_markers` so the omission is loud
# rather than silent. Native recognition is declined, not forgotten:
# - `esd_extraction.lvs` builds the ESD diodes (`diodevdd_*`/`diodevss_*`) as
#   `bjt3(..., Esd3Term)` with *synthesized* terminals (`*_e.middle.sized(
#   0.499.um)`, `.extents` of derived regions) -- the same size-filtered,
#   per-instance dynamic-region gap that declined `schottky_nbl1` (#1234) and
#   the SiGe HBTs (#1232); they are not a `DiodeDevice` junction-overlap case.
# - the `nmoscl_2`/`nmoscl_4` clamps are keyed on a text label interacting
#   with `Recog.esd` plus a gate-count threshold; the extraction engine has no
#   text-label recognition predicate.
# - `scr1` has no LVS extraction upstream at all (it only appears in the
#   maximal DRC deck's exclusion terms), so "extracts as no device" matches
#   the PDK's own runset.
# Operator ruling #2864 routes such devices to the PDK's own runset-backed LVS
# (`klt lvs` `"klayout-runset"`).
UNMODELED_DEVICE_MARKERS: dict[tuple[int, int], str] = {
    (99, 30): (
        "Recog.esd (99/30) marks ESD structures (nmoscl_2/nmoscl_4 clamps, "
        "scr1, diodevdd_*/diodevss_* protection diodes); this deck has no "
        "native recognition for them, so they extract as no device. Use "
        "`klt lvs` with the 'klayout-runset' backend (the PDK's own LVS "
        "runset) to compare layouts containing them."
    ),
}

#: Official ``sg13g2_maximal.drc`` rule ids this curated deck does not
#: transcribe (issue #3854): the pad rules (``Pad.*``) and the latch-up rules
#: (``LU.*``). They need layers outside the curated set (``dfpad``, EdgeSeal)
#: and compound expressions ``DrcRule`` cannot evaluate. The ``*R`` pad ids
#: are the runset's recommended-only rules (``$recommendedRules``); these
#: ``LU.*`` ids are gated by ``$latchUpRules``. ESD structures have no rule id
#: in the runset (only ``Recog.esd`` device recognition, absent from
#: ``EXTRACTION_DECK``), so nothing ESD-related can be listed here.
#:
#: ``LU.b`` is the one latch-up id that runset does not define (issue
#: #12495). It is the whole of the main deck's ``feol/7_2_latchup.drc`` table
#: (DRM 7.2, ``unless PRECHECK_DRC``): max. space from any portion of N+Activ
#: inside PWell to a pSD-PWell tie, 20.00 um (``drc_rules['LU_b']``). The
#: runset grows the ties by that distance in 0.5 um octagon steps and reports
#: each N+Activ polygon the result does not reach. ``DrcRule``'s
#: ``"tap_distance"`` check reads gf180mcu's well and implant layers
#: (``TapDistanceSpec``) and no rule in ``DECK`` uses it, so an NFET row with
#: no substrate tie within 20 um reads ``clean``.
#: Remove an id here when its rule is added.
_PAD_LATCHUP_UNMODELED_RULES: tuple[str, ...] = (
    "LU.a",
    "LU.b",
    "LU.c",
    "LU.c1",
    "LU.d",
    "LU.d1",
    "Pad.a1",
    "Pad.aR",
    "Pad.bR",
    "Pad.d",
    "Pad.d1R",
    "Pad.dR",
    "Pad.gR",
    "Pad.jR",
    "Pad.kR",
)

#: BEOL rule ids of IHP-Open-PDK v0.3.0(``_IHP_OPEN_PDK_COMMIT`` in
#: :mod:`.sg13g2`; layout rules rev. 0.4, sections 5.16-5.20) that
#: ``_sg13g2_routing_beol_rules`` does not transcribe (issue #9209): the
#: ``.b1``/``.c``/``.c1``/``.d`` ids exist only in ``sg13g2_maximal.drc``, the
#: ``.e``/``.f`` ids in the ``beol/5_16_metal1.drc`` and ``5_17_metaln.drc``
#: tables. Each needs a predicate ``DrcRule`` cannot express, so a stream that
#: breaks it reads ``clean``:
#: - ``V1.b1``-``V4.b1``: arrays with more than 3 rows and more than 3
#:   columns require 0.29 um via spacing in at least one direction and
#:   the ordinary ``V*.b`` minimum of 0.22 um in the other.
#:   ``via*.space.1`` checks only the 0.22 um minimum.
#: - ``V1.c1``-``V4.c1``: 0.05 um lower-metal endcap enclosure of the via.
#: - ``M2.c``-``M5.c``: 0.005 um upper-metal enclosure of the via, and
#:   ``M2.c1``-``M5.c1``: its 0.05 um endcap. ``metal{n}.enclosing.via{n-1}.1``
#:   is a curated zero-margin landing check, not these.
#: - ``M1.d``-``M5.d``: min. metal area (0.09 um2 on Metal1, 0.144 um2 above).
#: - ``M1.e``-``M5.e`` and ``M1.f``-``M5.f``: space to a wider line over a long
#:   parallel run (0.22 / 0.24 um beyond 0.3 / 0.39 um width; 0.60 um beyond
#:   10 um); ``metal*.space.1`` checks only ``*.b``'s plain minimum.
#: Remove an id here when its rule is added.
_BEOL_UNMODELED_RULES: tuple[str, ...] = (
    "M1.d",
    "M1.e",
    "M1.f",
    "M2.c",
    "M2.c1",
    "M2.d",
    "M2.e",
    "M2.f",
    "M3.c",
    "M3.c1",
    "M3.d",
    "M3.e",
    "M3.f",
    "M4.c",
    "M4.c1",
    "M4.d",
    "M4.e",
    "M4.f",
    "M5.c",
    "M5.c1",
    "M5.d",
    "M5.e",
    "M5.f",
    "V1.b1",
    "V1.c1",
    "V2.b1",
    "V2.c1",
    "V3.b1",
    "V3.c1",
    "V4.b1",
    "V4.c1",
)

#: ``M1.c1`` -- min. Metal1 *endcap* enclosure of Cont, 0.05 um, from the same
#: v0.3.0 ``sg13g2_maximal.drc`` (``sg13g2_tech_default.json``:
#: ``drc_rules.M1_c1 == 0.05``), issue #9224:
#:     Cont_Nsram.ext_outside(EdgeSeal).drc(if_any(
#:       !rectangles,
#:       primary-secondary(Metal1_outside_EdgeSeal),
#:       ((enclosed(Metal1_outside_EdgeSeal, projection, whole_edges,
#:                  one_side_allowed, two_opposite_sides_allowed) < 0.05.um))))
#: -> "M1.c1 : Min. Metal1 endcap enclosure of Cont (For contacts at Metal1
#:    corners at least one side must be treated as an endcap and for the other
#:    sides rule M1.c can be applied.) = 0.05"
#: Not transcribed: the runset applies side-specific enclosure logic, which no
#: ``DrcRule`` check expresses -- a uniform 0.05 um ``enclosing`` would demand
#: the endcap on every side of every contact, a different (stricter)
#: condition than the corner rule. ``M1.c`` itself is 0.00, the condition
#: ``metal1.enclosing.cont.1`` in ``DECK`` enforces as its zero-margin
#: containment, so a Cont flush with two adjacent Metal1 edges -- no endcap on
#: either side -- reads ``clean``.
#: Remove the id here when its rule is added.
_CONT_ENDCAP_UNMODELED_RULES: tuple[str, ...] = ("M1.c1",)

#: Transistor rules of the same v0.3.0 ``sg13g2_maximal.drc`` that no rule in
#: ``DECK`` measures (issues #10705, #10737), with their
#: ``sg13g2_tech_default.json`` ``drc_rules`` values where one exists:
#: - ``Act.c``: min. Activ drain/source extension, 0.23 um.
#: - ``Cnt.f``: min. Cont on Activ space to GatPoly, 0.11 um.
#: - ``Cnt.j``: no Cont on GatPoly over Activ.
#: - ``Gat.c``: min. GatPoly extension over Activ (end cap), 0.18 um.
#: - ``Gat.f``: no 45-degree or 90-degree angle for GatPoly on Activ.
#: - ``pSD.i``: min. pSD enclosure of a PFET gate not inside ThickGateOx,
#:   0.30 um.
#: - ``pSD.i1``: the same for a PFET gate inside ThickGateOx, 0.40 um.
#: - ``pSD.j``: min. pSD space to an NFET gate not inside ThickGateOx, 0.30 um.
#: - ``pSD.j1``: the same for an NFET gate inside ThickGateOx, 0.40 um.
#: Remove an id here when its rule is added.
_DEVICE_UNMODELED_RULES: tuple[str, ...] = (
    "Act.c",
    "Cnt.f",
    "Cnt.j",
    "Gat.c",
    "Gat.f",
    "pSD.i",
    "pSD.i1",
    "pSD.j",
    "pSD.j1",
)

#: Everything this deck knowingly does not transcribe, listed sorted in
#: ``coverage.unmodeled_rules`` so a clean verdict is not read as covering it
#: (see ``decks.get_unmodeled_rules``): pad and latch-up #3854, BEOL #9209,
#: Cont endcap #9224, transistor rules #10705 and #10737, and the DRM rule
#: families of #9998 -- Passiv, seal ring, metal slits, antenna, ThickGateOxide,
#: 3.3 V gate lengths, net-aware well spacing, top-metal density and the
#: Activ/GatPoly/TopMetal fillers (:mod:`.sg13g2_unmodeled_families`).
#:
#: Not the whole remainder: the runset defines more ids than this deck checks
#: or lists, so ``klt drc`` reports the list as partial (issue #10737; the
#: registry of decks that say so is ``decks.unmodeled_notes``).
UNMODELED_RULES: tuple[str, ...] = tuple(
    sorted(
        _PAD_LATCHUP_UNMODELED_RULES
        + _BEOL_UNMODELED_RULES
        + _CONT_ENDCAP_UNMODELED_RULES
        + _DEVICE_UNMODELED_RULES
        + DRM_FAMILY_UNMODELED_RULES
    )
)
