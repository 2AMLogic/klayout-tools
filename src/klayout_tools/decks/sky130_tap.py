"""sky130 taps: the well-tie enclosure rule and the latch-up / ESD record.

Two things live here, both kept out of :mod:`.sky130` (per-file size ratchet):

- ``difftap.10``, the well-tie well-enclosure rule (issue #9037). That module
  applies :func:`apply_well_tap_rule` to ``DECK`` with a single line. The
  provenance builder is passed in, so this module never imports
  :mod:`.sky130` back.
- The latch-up and ESD record (issue #10385): the names of the five
  ``areaid`` markers of that rule class (:data:`LATCHUP_MARKER_NAMES`), and
  what the deck decided about the rules themselves (:data:`LATCHUP_NOTES`).
  The deck checks **no** tap-distance, guard-ring or ESD rule; the notes say
  why, and what would have to be published to change that.

The module is listed in ``sky130.DRC_RULE_SOURCES``, so the rule, the marker
names and the recorded decisions are all inside the deck identity (see
:mod:`.sky130_offgrid` for that contract).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from . import DerivedLayer, DrcRule, RuleProvenance

# --------------------------------------------------------------------------- #
# Latch-up and ESD (issue #10385)
# --------------------------------------------------------------------------- #
#
# The sky130 design-rule manual is not open. Two open sources describe this
# rule class, and neither is a KLayout runset rule that could be transcribed:
#
# - Magic's tech file, open_pdks `f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7`,
#   `sky130A/libs.tech/magic/sky130A.tech` (line numbers below are that
#   file's).
# - The published rule documentation, `fossi-foundation/skywater-pdk`
#   `docs/rules/`: `layers/table-c4b-layer-description.csv` (last changed in
#   `0acfbf84e845`), `layers/table-c3-device-lvs-other.csv` (`56e133c2c87c`),
#   `assumptions.rst` (`2c69332cadaa`) and `periphery/periphery.csv`
#   (`9039be3779b9`).
#
# The open runsets `sky130A_mr.drc` and `sky130A.lydrc` of the same install
# declare the five marker layers below and read none of them in a rule, and
# contain no latch-up or ESD rule. The published W11 table separately gives
# the ESD tap enclosure rule hvntm.7 (periphery.csv line 1356, use P at line 62).

#: The latch-up and ESD area markers, named as the published layer table
#: (`table-c4b-layer-description.csv`) names them, so `klt layers --deck
#: sky130` and `klt deck rules` `layer_table` can say a stream carries one.
#: Look a marker up by its numeric pair, never by name: the same table also
#: spells the seal-ring row (81/1) `areaid.sl`, and the runsets call 81/7
#: `areaid_sw`. The deck names 81/7 only.
#:
#: - `areaid.ld`: "6um tap to diff rule will not be checked in this region".
#:   Magic's `LOWTAPDENSITY` (L1389-1398, GDS 81/14 at L4012).
#: - `areaid.sf` / `areaid.sl`: source/drain diffusion and taps, and wells,
#:   "intended to be connected to signal pad", including through a poly
#:   resistor. `areaid.sr`: the same nodes connected metallically, to be used
#:   with one of the other two. All three have the use "LATCHUP".
#: - `areaid.ed`: "Surrounds any diffusion or ESD nwell tap connected to a
#:   signal pad". Magic's `ESDID` (GDS 81/19).
#:
#: `sky130.MARKER_BLIND_LAYERS` lists all five: no DRC rule of this deck
#: reads one, so drawing one changes no `klt drc` result. (Device recognition
#: in `klt extract` does read 81/19; that is not a layout-rule check.)
LATCHUP_MARKER_NAMES: dict[tuple[int, int], str] = {
    (81, 6): "areaid.sf",
    (81, 7): "areaid.sl",
    (81, 8): "areaid.sr",
    (81, 14): "areaid.ld",
    (81, 19): "areaid.ed",
}

#: The deck's recorded decisions on the latch-up and ESD rule classes,
#: surfaced on every sky130 report as ``coverage.unmodeled_notes`` (see
#: :mod:`.unmodeled_notes`). The W11 note lists the published rule id.
#: For the gaps without an id, ``disposition`` is the decision, ``reason`` its
#: grounds, ``missing`` the inputs that would reopen it and ``markers`` the
#: marker layers of the class, as ``"<layer>/<datatype>"``.
#:
#: ``latchup_tap_distance`` -- **deferred**. What the open sources fix:
#:
#: - Magic checks three rules under `variants (full)` (L4320-4325): n-diffusion
#:   outside every n-well and deep n-well must lie inside `ptap_reach`
#:   (L1521-1568, its label "LU.2"), n-diffusion inside a deep n-well inside
#:   `dptap_reach` (L1603-1662, "LU.2.1"), and p-diffusion inside `ntap_reach`
#:   (L1570-1601, "LU.3"). Each reach is grown from the LI contact of a tap in
#:   fixed steps totalling 14.915 um and clipped to its well region after
#:   every step. A tap counts only with a contact on it (`tap_missing_licon`,
#:   L1718-1723, "licon.16"). `LU.*` are Magic's labels, not published ids.
#: - The layer table documents a second, tighter rule and its waiver: a 6 um
#:   tap-to-diffusion rule that is not checked inside `areaid.ld`. Magic's own
#:   comment agrees ("to check 15um distance to taps (otherwise 6um is
#:   used)").
#:
#: What they do not fix is the 6 um rule itself: its reference geometry (tap
#: edge, contact edge or contact centre), its distance metric (Magic's stepped
#: square grow, a Euclidean reach or another) and whether a subject exactly at
#: the limit passes. Magic cannot stand in for it: it derives `LOWTAPDENSITY`
#: as the top-cell bounding box shrunk by 250 um and lists it under `ignore`
#: (L2362), so no Magic rule reads the marker and 15 um is applied everywhere.
#: A transcription of that check would therefore report nothing for diffusion
#: 6 to 15 um from a tap outside `areaid.ld`, which the published rule
#: forbids; and a 6 um limit chosen here would be a guess at those three
#: details. Neither is shipped. `klt tap-distance` measures the distance for
#: a caller who supplies the bound.
#:
#: ``guard_ring_esd`` -- **blocked on source**. `table-c3-device-lvs-other.csv`
#: defines twelve device classes whose use is "Latch up rules", several of
#: them "within a double tap guardrings", and gives no ring width, contact
#: pitch or clearance. `assumptions.rst` (Table 3e) names three criteria
#: (NPNWLU 0.23 um, XNWESD 0.04 um, XNWPTS 0.06 um) with no rule that applies
#: them, `areaid.ed` refers to "special poly/tap exemption rules per LFL" that
#: are not published, and `periphery.csv` defers one check to "the latchup
#: run", which is not among the open runsets.
LATCHUP_NOTES: tuple[dict[str, Any], ...] = (
    {
        "topic": "latchup_tap_distance",
        "rules": (),
        "disposition": "deferred",
        "markers": ("81/14",),
        "missing": ("reference_geometry", "distance_metric", "boundary_inequality"),
        "description": (
            "The curated sky130 deck checks no latch-up tap-distance rule. A "
            "clean verdict says nothing about how far diffusion is from a "
            "tap, and areaid.ld (81/14) changes no result."
        ),
        "reason": (
            "Deferred. The published layer table documents a 6 um "
            "tap-to-diffusion rule that is not checked inside areaid.ld, but "
            "no open source gives that rule's reference geometry, distance "
            "metric or boundary inequality. Magic's tech file, the only "
            "executable open check, applies 15 um throughout the layout in "
            "its full DRC variant and ignores the marker, so transcribing "
            "it alone would report nothing for "
            "diffusion between 6 and 15 um from a tap outside areaid.ld. Use "
            "klt tap-distance to measure against a bound you supply."
        ),
    },
    {
        "topic": "guard_ring_esd",
        "rules": (),
        "disposition": "blocked_on_source",
        "markers": ("81/6", "81/7", "81/8", "81/19"),
        "missing": (
            "design_rule_manual_latchup_section",
            "design_rule_manual_esd_section",
            "latchup_run",
        ),
        "description": (
            "Guard-ring dimensions and the remaining ESD criteria lack published "
            "checks. A clean verdict with areaid.sf (81/6), areaid.sl (81/7), "
            "areaid.sr (81/8) or areaid.ed (81/19) establishes neither "
            "guard-ring construction nor ESD compliance."
        ),
        "reason": (
            "Guard-ring width, contact pitch and clearance are unpublished. "
            "The open sources do not specify how to apply NPNWLU, XNWESD "
            "or XNWPTS. The outstanding inputs for these checks are the "
            "latch-up and ESD sections of the design-rule manual and the "
            "latch-up run the periphery rules refer to."
        ),
    },
    {
        "topic": "esd_nwell_tap_enclosure",
        "rules": ("hvntm.7",),
        "description": (
            "The curated sky130 deck does not check hvntm.7. W10 defines "
            "ESD_nwell_tap within areaid.ed as an n+ tap coincident with its n-well, "
            "with n+ diffusion abutting both along every edge. W11 (use code P) "
            "requires at least 0.000 um of hvntm enclosure of that tap only "
            "inside hvi in the periphery outside areaid.ce (81/2). Coincident "
            "edges pass there, and any part of the tap protruding outside hvntm fails."
        ),
    },
)


def well_tap_rule(provenance: Callable[[str, str], RuleProvenance]) -> DrcRule:
    """``tap.enclosed.nwell.1``: Nwell must enclose an n+ tap by 0.18um."""
    return DrcRule(
        id="tap.enclosed.nwell.1",
        description="minimum nwell enclosure of an n+ tap (tap over nsdm)",
        layer=(65, 44),  # tap.drawing (reporting identity; region is derived)
        other_layer=(64, 20),  # nwell.drawing
        check="enclosed",
        threshold_dbu=180,  # 0.18 um
        # sky130.lydrc rule "difftap.10":
        #   nwell.enclosing(tap.not(uhvi).and(nsdm), 0.18, euclidian)
        # -> "difftap.10 : min. n+tap enclosure by nwell : 0.18um"
        # (open-pdks f6eeac7d, `sky130A/libs.tech/klayout/drc/sky130A.lydrc`
        # -- the installed name of the source repo's sky130.lydrc). A well
        # tie is an n+ tap -- `tap` under `nsdm` -- and Nwell must extend
        # 0.18um past it on every side.
        # Not transcribed literally; both deviations are strict:
        # - `DerivedLayer(mode="overlapping")` selects the whole `tap`
        #   polygons that share area with `nsdm`, where the source clips tap
        #   to nsdm. The two agree wherever nsdm covers the tap (n/psdm.5b
        #   asks 0.125um of enclosure); a tap only partly under its nsdm is
        #   measured whole here, on its covered part there.
        # - `tap.not(uhvi)`: taps inside the ultra-high-voltage marker
        #   (74/22) are exempt upstream. The exemption is not modelled, so
        #   those taps are held to the same 0.18um.
        # A tap no nsdm covers and a tap in psdm are outside the derived
        # region; an n+ tap that touches no Nwell (a substrate tie) never
        # interacts with the enclosing layer. None of the three is flagged --
        # which is why a `sky130_fd_sc_hd` cell, which draws no `tap` at all,
        # leaves the rule skipped. The p+ counterpart (difftap.8), the tap
        # spacing rules difftap.9/.11 and the compound implant rules stay in
        # UNMODELED_RULES. Upstream the line sits in the deck's
        # `if FEOL ... end` block, which ships `FEOL = false`.
        derived_layer=DerivedLayer(
            base=(65, 44),  # tap.drawing
            sized_by_um=0.0,
            intersect_with=(93, 44),  # nsdm.drawing
            mode="overlapping",
        ),
        scope="difftap",  # sky130.lydrc "difftap.*" rule-id family (#566)
        provenance=provenance("sky130/klayout/sky130.lydrc", "difftap.10"),
    )


def apply_well_tap_rule(
    deck: list[DrcRule], provenance: Callable[[str, str], RuleProvenance]
) -> None:
    """Insert ``tap.enclosed.nwell.1`` right after ``nwell.space.1``."""
    at = next(i for i, r in enumerate(deck) if r.id == "nwell.space.1")
    deck.insert(at + 1, well_tap_rule(provenance))
