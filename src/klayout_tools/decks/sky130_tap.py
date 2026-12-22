"""sky130's well-tie well-enclosure rule, ``difftap.10`` (issue #9037).

Kept out of :mod:`.sky130` (per-file size ratchet); that module applies
:func:`apply` to ``DECK`` with a single line. The provenance builder is
passed in, so this module never imports :mod:`.sky130` back. It is listed in
``sky130.DRC_RULE_SOURCES``, so the rule is inside the deck identity (see
:mod:`.sky130_offgrid` for that contract).
"""

from __future__ import annotations

from collections.abc import Callable

from . import DerivedLayer, DrcRule, RuleProvenance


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


def apply(
    deck: list[DrcRule], provenance: Callable[[str, str], RuleProvenance]
) -> None:
    """Insert ``tap.enclosed.nwell.1`` right after ``nwell.space.1``."""
    at = next(i for i, r in enumerate(deck) if r.id == "nwell.space.1")
    deck.insert(at + 1, well_tap_rule(provenance))
