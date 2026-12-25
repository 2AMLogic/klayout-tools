"""gf180mcu's guard-ring (`GR.*`) rules and derived-region ESD rule --
`rule_decks/guard_ring.rb` and `rule_decks/esd.rb` (issues #3792, #11142).

The `ESD.*` rules that read drawn layers as they are stay in :mod:`.gf180mcu`.
That module calls :func:`esd_gr_rules` with its own provenance builder (passed
in, so this module never imports :mod:`.gf180mcu` back).

Transcribed:

- `GR.2`: `<layer>.separation(guard_ring_mk, 10um)` for COMP, Nwell, Poly2 and
  Metal1-Metal5/MetalTop (moved here from :mod:`.gf180mcu` unchanged).
- `ESD.3a`: `esd.separation(ncomp, 0.6um)`, with `ncomp = comp.and(nplus)`
  (`generic_layers.rb`). Separation is symmetric, so the derived NCOMP is the
  rule's primary region and ESD its `other_layer`.
- `GR.4`: `metal.not_outside(guard_ring_mk).width(12um)`, one rule per metal
  level (Metal1-Metal5 and MetalTop, as for `GR.2`). The runset gates the
  levels of both rules on the stack depth; a level the stream does not draw is
  simply inapplicable here.
- `GR.6`: `comp.not_outside(guard_ring_mk).width(16um)`.
- `GR.11`: `guard_ring_mk.not_interacting(pad)`. Every marker shape no Pad
  shape interacts with is a violation, expressed as an `"area"` rule with a
  maximum area of zero. A stream with no Pad layer at all is still checked. The
  runset registers this under `guard_ring_wedge`, which its default
  `decks=all` selection runs.

`not_outside` selects the whole polygons that share area with the marker, which
is `DerivedLayer`'s `"overlapping"` mode: a shape that only touches the marker
is not selected by either.

The rest of the two files is in `UNTRANSCRIBED_RULES`
(:mod:`.gf180mcu_untranscribed`) with its reason.

Provenance: this module is listed in ``gf180mcu.DRC_RULE_SOURCES``, so
``provenance.deck.content_hash`` covers it together with
``decks/gf180mcu.py`` and the rules built here stay inside the deck identity
(#6741).
"""

from __future__ import annotations

from collections.abc import Callable

from . import DerivedLayer, DrcRule, RuleProvenance

_COMP = (22, 0)  # Comp
_NPLUS = (32, 0)  # Nplus
_PAD = (37, 0)  # Pad
_ESD = (24, 0)  # ESD
_GUARD_RING_MK = (167, 5)  # GUARD_RING_MK

_ESD_PROVENANCE_FILE = "esd"
_GR_PROVENANCE_FILE = "guard_ring"

_METALS = (
    ("metal1", "Metal1", (34, 0)),
    ("metal2", "Metal2", (36, 0)),
    ("metal3", "Metal3", (42, 0)),
    ("metal4", "Metal4", (46, 0)),
    ("metal5", "Metal5", (81, 0)),
    ("metaltop", "MetalTop", (53, 0)),
)


def _on_guard_ring(layer: tuple[int, int]) -> DerivedLayer:
    """Whole `layer` polygons sharing area with `GUARD_RING_MK`."""
    return DerivedLayer(
        base=layer,
        sized_by_um=0.0,  # unsized marker, as in the PDK's own deck
        intersect_with=_GUARD_RING_MK,
        mode="overlapping",
    )


def esd_gr_rules(provenance: Callable[[str, str], RuleProvenance]) -> list[DrcRule]:
    """`GR.2` (per layer), `ESD.3a`, `GR.4` (per metal level), `GR.6` and
    `GR.11`."""
    rules = [
        DrcRule(
            id=f"{stem}.separation.guard_ring_mk.1",
            description=f"minimum {name} spacing to GUARD_RING_MK",
            layer=layer,
            other_layer=_GUARD_RING_MK,
            check="separation",
            threshold_dbu=10_000,  # 10 um
            # guard_ring.rb "GR.2": `<layer>.separation(guard_ring_mk, 10.um)`
            scope="GR",
            provenance=provenance(_GR_PROVENANCE_FILE, "GR.2"),
            voltage_independent=True,
        )
        for stem, name, layer in (
            ("comp", "Comp", _COMP),
            ("nwell", "Nwell", (21, 0)),
            ("poly2", "Poly2", (30, 0)),
            *_METALS,
        )
    ]
    rules.append(
        DrcRule(
            id="esd.separation.ncomp.1",
            description="minimum ESD implant spacing to NCOMP (COMP inside Nplus)",
            layer=_COMP,
            other_layer=_ESD,
            check="separation",
            threshold_dbu=600,  # 0.6 um
            # NCOMP = `Comp AND Nplus`: the default mode clips the `Comp`
            # shapes that touch `Nplus` to the unsized `Nplus` outline.
            derived_layer=DerivedLayer(
                base=_NPLUS, sized_by_um=0.0, intersect_with=_COMP
            ),
            # esd.rb "ESD.3a": `esd.separation(ncomp, 0.6.um, euclidian)`
            scope="ESD",
            provenance=provenance(_ESD_PROVENANCE_FILE, "ESD.3a"),
            voltage_independent=True,
        )
    )
    rules += [
        DrcRule(
            id=f"{stem}.width.guard_ring_mk.1",
            description=f"minimum {name} width on GUARD_RING_MK",
            layer=layer,
            check="width",
            threshold_dbu=12_000,  # 12 um
            derived_layer=_on_guard_ring(layer),
            # guard_ring.rb "GR.4":
            # `<metal>.not_outside(guard_ring_mk).width(12.um)`
            scope="GR",
            provenance=provenance(_GR_PROVENANCE_FILE, "GR.4"),
            voltage_independent=True,
        )
        for stem, name, layer in _METALS
    ]
    rules += [
        DrcRule(
            id="comp.width.guard_ring_mk.1",
            description="minimum COMP width on GUARD_RING_MK",
            layer=_COMP,
            check="width",
            threshold_dbu=16_000,  # 16 um
            derived_layer=_on_guard_ring(_COMP),
            # guard_ring.rb "GR.6": `comp.not_outside(guard_ring_mk).width(16.um)`
            scope="GR",
            provenance=provenance(_GR_PROVENANCE_FILE, "GR.6"),
            voltage_independent=True,
        ),
        DrcRule(
            id="guard_ring_mk.interacting.pad.1",
            description="GUARD_RING_MK must carry a Pad opening",
            layer=_GUARD_RING_MK,
            check="area",
            threshold_dbu=0,  # unused by "area" -- see area_max_dbu2
            area_max_dbu2=0,  # any selected polygon at all is a violation
            derived_layer=DerivedLayer(
                base=_GUARD_RING_MK,
                sized_by_um=0.0,
                intersect_with=_PAD,
                mode="not_interacting",
            ),
            # guard_ring.rb "GR.11": `guard_ring_mk.not_interacting(pad)`
            scope="GR",
            provenance=provenance(_GR_PROVENANCE_FILE, "GR.11"),
            voltage_independent=True,
        ),
    ]
    return rules
