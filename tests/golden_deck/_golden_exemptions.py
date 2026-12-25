"""Markers a golden fixture needs so that rules *other* than the one under
test stay quiet on it. Split out of :mod:`generate_golden_deck` (per-file size
ratchet), which applies them to every fixture it emits.
"""

from __future__ import annotations

from typing import Any

from klayout_tools.decks import DrcRule

#: gf180mcu's `comp.coverage.1` (DF.12, issue #3587) flags any `Comp` not under
#: an implant, so every other rule's bare-`Comp` fixture would trip it and no
#: longer be "clean for the whole deck". The Schottky-diode marker is DF.12's
#: own whole-polygon exemption and is read by no other rule, so drawing it over
#: such a fixture's `Comp` leaves that fixture's rule under test unaffected.
_COMP_LAYER = (22, 0)
_COMP_COVERAGE_RULE_ID = "comp.coverage.1"
_SCHOTTKY_MARKER_LAYER = (241, 0)
_SCHOTTKY_PAD_DBU = 100


def _exempt_comp_from_df12(*fixtures: dict[str, Any]) -> None:
    for fixture in fixtures:
        comps = [
            shape["box"]
            for shape in fixture["shapes"]
            if tuple(shape["layer"]) == _COMP_LAYER
        ]
        already = any(
            tuple(shape["layer"]) == _SCHOTTKY_MARKER_LAYER
            for shape in fixture["shapes"]
        )
        if not comps or already:  # idempotent: hand-authored fixtures are shared
            continue
        pad = _SCHOTTKY_PAD_DBU
        fixture["shapes"].append(
            {
                "layer": list(_SCHOTTKY_MARKER_LAYER),
                "box": [
                    min(c[0] for c in comps) - pad,
                    min(c[1] for c in comps) - pad,
                    max(c[2] for c in comps) + pad,
                    max(c[3] for c in comps) + pad,
                ],
            }
        )


#: gf180mcu's `DF.13_LV`/`DF.14_LV` tap-distance rules (`check="tap_distance"`,
#: issue #3607) flag any implanted `Comp` with no tap within reach, so an
#: implanted-`Comp` fixture authored for another rule would trip them and stop
#: being "clean for the whole deck". `v5_xtor` is the rules' own LV exclusion
#: marker and is read by no other rule, so drawing it over such a fixture's
#: `Comp` removes it from their LV active region without touching the rule
#: under test.
_V5_XTOR_MARKER_LAYER = (112, 1)
_IMPLANT_LAYERS = ((32, 0), (31, 0))


def _exempt_comp_from_tap_distance(
    rule: DrcRule, deck_rules: list[DrcRule], *fixtures: dict[str, Any]
) -> None:
    if rule.check == "tap_distance" or not any(
        r.check == "tap_distance" for r in deck_rules
    ):
        return
    for fixture in fixtures:
        layers = [tuple(shape["layer"]) for shape in fixture["shapes"]]
        if _V5_XTOR_MARKER_LAYER in layers or not any(
            layer in layers for layer in _IMPLANT_LAYERS
        ):
            continue  # idempotent; unimplanted Comp is never active
        comps = [
            shape["box"]
            for shape in fixture["shapes"]
            if tuple(shape["layer"]) == _COMP_LAYER
        ]
        if not comps:
            continue
        pad = _SCHOTTKY_PAD_DBU
        fixture["shapes"].append(
            {
                "layer": list(_V5_XTOR_MARKER_LAYER),
                "box": [
                    min(c[0] for c in comps) - pad,
                    min(c[1] for c in comps) - pad,
                    max(c[2] for c in comps) + pad,
                    max(c[3] for c in comps) + pad,
                ],
            }
        )


#: gf180mcu's `GR.11` (issue #11142) flags any `GUARD_RING_MK` shape with no
#: `Pad` on it, so every other rule's marker-drawing fixture would trip it. A
#: Pad inset inside the marker leaves the rule under test unaffected.
_GR11_RULE_ID = "guard_ring_mk.interacting.pad.1"
_GUARD_RING_MK_LAYER = (167, 5)
_PAD_LAYER = (37, 0)
_PAD_INSET_DBU = 500


def _exempt_guard_ring_from_gr11(
    deck_rules: list[DrcRule], *fixtures: dict[str, Any]
) -> None:
    if not any(r.id == _GR11_RULE_ID for r in deck_rules):
        return
    for fixture in fixtures:
        layers = [tuple(shape["layer"]) for shape in fixture["shapes"]]
        if _PAD_LAYER in layers:  # idempotent; hand-authored pads are kept
            continue
        inset = _PAD_INSET_DBU
        fixture["shapes"] += [
            {
                "layer": list(_PAD_LAYER),
                "box": [x0 + inset, y0 + inset, x1 - inset, y1 - inset],
            }
            for x0, y0, x1, y1 in (
                shape["box"]
                for shape in fixture["shapes"]
                if tuple(shape["layer"]) == _GUARD_RING_MK_LAYER
            )
        ]
