"""sky130 curated-deck off-grid / corner-angle rules (issue #2642).

Pure move, no behaviour change to DRC verdicts: split out of :mod:`.sky130` to
keep that module under its file-size ceiling. ``sky130`` re-exports the public
names and calls :func:`offgrid_rules` with its own provenance factory (passed
in, so this module never imports :mod:`.sky130` back).

Provenance: this module is listed in ``sky130.DRC_RULE_SOURCES``, so
``provenance.deck.content_hash`` covers it together with ``decks/sky130.py``
and the 77 rules built here stay inside the deck identity (see "PROVENANCE"
below; #6741).
"""

from __future__ import annotations

from collections.abc import Callable

from . import DrcRule, RuleProvenance
from .sky130_cuts import INSIDE_EN_UHVI, OUTSIDE_EN_UHVI
from .sky130_unmodeled import native_output_id

# ---------------------------------------------------------------------------
# Manufacturing-grid / corner-angle rules -- the source deck's own `OFFGRID`
# rule group (issue #2642)
# ---------------------------------------------------------------------------
#
# `sky130.lydrc` declares three rule groups it can run, as plain Ruby locals
# near the top of the script:
#
#     FEOL    = false # front-end-of-line checks
#     BEOL    = true # back-end-of-line checks
#     OFFGRID = true # manufacturing grid/angle checks
#
# -- i.e. the grid/angle group is **on by default** in the deck a foundry
# signs off against, and (unlike `FEOL`) is not one of the groups that ships
# switched off. Until this issue the curated deck transcribed nothing from it
# at all, on any layer: `klt drc`'s "clean" verdict was silent about a defect
# class the real deck actively flags, and the only way to notice was to
# cross-check a `klt precheck --grid-um 0.005` census (a separate,
# deck-independent, caller-supplied check -- see `docs/cli/precheck.md`)
# against a clean `klt drc` run on the same layout.
#
# The group's body is one or two calls per drawn layer:
#
#     dnwell.ongrid(0.005).output("dnwell_OFFGRID", "x.1b : OFFGRID vertex on dnwell")
#     dnwell.with_angle(0 .. 45).output("dnwell_angle",
#                                    "x.3a : non 45 degree angle dnwell")
#
# so the transcription below is a table with one row per source-deck layer,
# in the source block's own line order, rather than ~77 near-identical
# `DrcRule(...)` literals: a row-per-source-line table can be diffed directly
# against that contiguous section of the upstream file, which is the property
# that makes a transcription of this size reviewable. The rules it builds are
# ordinary `DrcRule` entries that `sky130` appends to its `DECK`
# (`DECK += offgrid_rules(...)`).
#
# PROVENANCE -- these rules are **inside** `provenance.deck.content_hash`, but
# only because `sky130.py` names this module in its literal `DRC_RULE_SOURCES`
# tuple (#6741; see `docs/cli/deck.md`). The table lives in this sibling module
# only to keep `sky130.py` under its file-size ceiling (issue #5737), and the
# hash covers `decks/sky130.py` plus the siblings that tuple lists: dropping
# `"sky130_offgrid"` from it would make all 77 rules built here (38 `grid_um` +
# 39 angle, of the deck's 161) invisible to the deck identity, so editing this
# file -- `OFFGRID_GRID_UM`, a row, an angle limit -- would leave the hash
# byte-identical. `tests/test_deck_hash.py` pins the listing.
#
# Grid: **0.005um for every checked layer**, verbatim -- the source block
# passes the same literal `0.005` to all 38 `ongrid` calls, with no per-layer
# variation to get wrong. Expressed as `grid_um` (a real physical distance
# rescaled against the layout's own dbu), not `threshold_dbu`; see that
# field's docstring in `decks/rules.py`.
#
# Angle: two published limits, per layer, under two official rule ids --
# `x.3a` ("non 45 degree angle <layer>", `with_angle(0 .. 45)`) on the
# implant/well/metal layers, and `x.2` ("non 90 degree angle <layer>",
# `with_angle(0 .. 90)`) on poly, the cut/via layers, and `mf`. What the
# upstream primitive actually enforces is a *minimum interior corner angle*,
# not "every edge lies on a multiple of 45 degrees" -- see
# `DrcRule.angle_limit_deg` and `drc.py`'s `_run_angle_check` for the
# verified semantics. This deck transcribes the primitive and the value the
# source deck uses, and documents the gap, rather than "correcting" the rule
# into something whose verdict is no longer comparable to the PDK deck's own.
#
# One marker-scoped pair and one deliberate deviation:
#
# 1. `diff`/`tap` angle: the source deck does not apply one limit to these
#    two layers. It splits each by a *three-input derived* layer --
#
#        diff.not(areaid_en.and(uhvi)).with_angle(0 .. 90) -> "x.2"
#        diff.and(areaid_en.and(uhvi)).with_angle(0 .. 45) -> "x.2c"
#
#    -- i.e. 90 degrees outside the extended-drain/ultra-high-voltage marker
#    intersection and 45 degrees inside it. `DerivedLayer` combines exactly
#    two drawn layers, so the split is a named `layer_selection` instead
#    (`sky130_cuts.en_uhvi_scope`, the same clip): each row below is the
#    outside half, `<stem>.angle.1` at 90 degrees, and `_EN_UHVI_SPLIT_STEMS`
#    adds the inside half, `<stem>.angle.2` at 45 degrees (issue #10366;
#    before it both layers carried the 45-degree floor everywhere, so a
#    corner between 45 and 90 degrees outside the marker passed). A layout
#    drawing neither marker has an empty inside region, and that rule is
#    graded inapplicable. These four rules are also the only ones in this
#    group left `voltage_independent=False`: their source rule genuinely
#    publishes two columns (issue #552/#2369). Every other row here publishes
#    a single value for every layer and voltage domain, which is what
#    `voltage_independent=True` asserts.
#
#    Limit of the primitive, not of the split: `with_angle` bounds the
#    interior *corner* angle, so a 45-degree chamfer (135-degree corners) is
#    not selected at a 90-degree limit, here or in the source runsets. Magic
#    rejects the 45-degree *edge* itself; that is not modelled.
#
# 2. `areaid_re` (areaid.rfdiode, 81/125) is checked `ongrid` but has **no
#    `with_angle` call in the OFFGRID block at all** -- the one layer in the
#    block with a grid check and no angle check. Its angle constraint lives
#    in the `FEOL` block instead, as a differently-identified rule
#    (`areaid_re.with_angle(0 .. 90).output("rfdiode.1", ...)`), which this
#    deck does not transcribe. So its row below carries `None` for the angle
#    limit and this deck emits no `areaid_re.angle.*` rule: an absence copied
#    from the source, not an omission by oversight.
#
# Layers the OFFGRID block checks *neither* grid nor angle on are recorded in
# `OFFGRID_UNCHECKED_LAYERS` below rather than left to inference.

#: The manufacturing grid every `ongrid` call in `sky130.lydrc`'s OFFGRID
#: block passes, in micrometres (`layer.ongrid(0.005)`, 38 call sites, one
#: literal). Also the grid a caller would pass to `klt precheck --grid-um`
#: for this PDK.
OFFGRID_GRID_UM = 0.005

#: One row per layer `sky130.lydrc`'s `if OFFGRID ... end` block checks, in
#: that block's own line order:
#: ``(rule-id stem, (layer, datatype), angle limit in degrees or None,
#: official angle rule id)``. The stem is this deck's own layer naming (so
#: `m1` -> `met1`, matching `met1.width.1` et al.); the trailing comment on
#: each row is the source deck's own variable name where it differs. An
#: angle limit of `None` means the source block emits no `with_angle` call
#: for that layer (see note 2 above).
_OFFGRID_ROWS: tuple[tuple[str, tuple[int, int], float | None, str], ...] = (
    ("dnwell", (64, 18), 45.0, "x.3a"),
    ("nwell", (64, 20), 45.0, "x.3a"),
    ("pwbm", (19, 44), 45.0, "x.3a"),
    ("pwde", (124, 20), 45.0, "x.3a"),
    ("hvtp", (78, 44), 45.0, "x.3a"),
    ("hvtr", (18, 20), 45.0, "x.3a"),
    ("lvtn", (125, 44), 45.0, "x.3a"),
    ("ncm", (92, 44), 45.0, "x.3a"),
    # `x.2` outside `areaid_en & uhvi`; the `x.2c` half is
    # `_EN_UHVI_SPLIT_STEMS` -- see note 1.
    ("diff", (65, 20), 90.0, "x.2"),
    ("tap", (65, 44), 90.0, "x.2"),
    ("tunm", (80, 20), 45.0, "x.3a"),
    ("poly", (66, 20), 90.0, "x.2"),
    ("rpm", (86, 20), 45.0, "x.3a"),
    ("npc", (95, 20), 45.0, "x.3a"),
    ("nsdm", (93, 44), 45.0, "x.3a"),
    ("psdm", (94, 20), 45.0, "x.3a"),
    ("licon1", (66, 44), 90.0, "x.2"),  # source deck: `licon`
    ("li1", (67, 20), 45.0, "x.3a"),  # source deck: `li`
    ("mcon", (67, 44), 90.0, "x.2"),
    ("vpp", (82, 64), 45.0, "x.3a"),  # lyt layer-map: `capacitor.drawing`
    ("met1", (68, 20), 45.0, "x.3a"),  # source deck: `m1`
    ("via", (68, 44), 90.0, "x.2"),
    ("met2", (69, 20), 45.0, "x.3a"),  # source deck: `m2`
    ("via2", (69, 44), 90.0, "x.2"),
    ("met3", (70, 20), 45.0, "x.3a"),  # source deck: `m3`
    ("via3", (70, 44), 90.0, "x.2"),
    ("nsm", (61, 20), 45.0, "x.3a"),
    ("met4", (71, 20), 45.0, "x.3a"),  # source deck: `m4`
    ("via4", (71, 44), 90.0, "x.2"),
    ("met5", (72, 20), 45.0, "x.3a"),  # source deck: `m5`
    ("pad", (76, 20), 45.0, "x.3a"),
    ("mf", (76, 44), 90.0, "x.2"),  # lyt layer-map: `target.drawing`
    ("hvi", (75, 20), 45.0, "x.3a"),
    ("hvntm", (125, 20), 45.0, "x.3a"),
    ("vhvi", (74, 21), 45.0, "x.3a"),
    ("uhvi", (74, 22), 45.0, "x.3a"),
    ("pwell_rs", (64, 13), 45.0, "x.3a"),  # lyt layer-map: `pwell.res`
    # Grid-checked, angle-unchecked in the OFFGRID block -- see note 2.
    ("areaid_re", (81, 125), None, ""),
)

#: Stems whose row is only the outside half of the source block's
#: `areaid_en & uhvi` split (note 1): each also gets `<stem>.angle.2`, the
#: inside half, at `_EN_UHVI_INSIDE_LIMIT_DEG` under `x.2c`.
_EN_UHVI_SPLIT_STEMS: frozenset[str] = frozenset({"diff", "tap"})
_EN_UHVI_INSIDE_LIMIT_DEG = 45.0

#: Layers the source deck defines and this curated deck otherwise models, but
#: which `sky130.lydrc`'s OFFGRID block checks **neither** grid nor angle on
#: -- recorded so a reader can tell a transcribed absence from an untranscribed
#: one (issue #2642's own "never silently default" requirement). Verified by
#: reading every call in that block: the names below appear nowhere in it.
#:
#: The two MiM-capacitor top-plate marks are the interesting case, and exactly
#: the "a layer is exempted while everything that contacts it is checked"
#: shape the issue describes: `capm`/`capm2` carry width/space/enclosure rules
#: in this deck (`capm.width.1`, ...) and sit directly on top of `via3`/`via4`
#: and `met3`/`met4`, every one of which *is* grid- and angle-checked. So a
#: layout whose MiM top plate is off-grid stays clean here, not because this
#: deck declined to transcribe the rule but because the source deck declines
#: to make it.
OFFGRID_UNCHECKED_LAYERS: dict[tuple[int, int], str] = {
    (89, 44): "capm.drawing -- no ongrid/with_angle call in the OFFGRID block",
    (97, 44): "capm2.drawing (source deck `cap2m`) -- likewise unchecked",
    (82, 44): "pnp.drawing -- device-recognition mark, not a patterned layer",
    (66, 13): "poly.res (poly_rs) -- no ongrid/with_angle call in the OFFGRID block",
    (79, 20): "urpm.drawing -- no ongrid/with_angle call in the OFFGRID block",
}


#: Magic's edge-direction rules for the rows above whose corner bound is a
#: different check: ``stem -> (Magic rule id, edge-direction step in degrees,
#: Magic layer list)``. The
#: `angles` statements of open_pdks `f6eeac7d`'s `sky130A.tech`, one row per
#: layer they cover.
#:
#: Disclosed, not enforced (issue #10417): this group transcribes
#: `sky130.lydrc`, so the rows stay corner bounds and their verdicts stay
#: comparable to both KLayout runsets (see "Angle:" above). An
#: `edge_orientation` rule at the Magic step would add findings neither
#: runset reports. `coreli` (local interconnect inside SRAM cells, step 45) is
#: a Magic-only alias of li1 and has no row.
_MAGIC_ANGLE_STATEMENTS: dict[str, tuple[str, int, str]] = {
    "diff": ("x.2", 90, "allactive"),
    "tap": ("x.2", 90, "allactive"),
    "li1": ("x.2", 90, "*locali,rli"),
    "poly": ("x.2", 90, "allpoly,polyfill"),
    "met1": ("x.3a", 45, "allm1,m1fill"),
    "met2": ("x.3a", 45, "allm2"),
    "met3": ("x.3a", 45, "allm3"),
    "met4": ("x.3a", 45, "allm4"),
    "met5": ("x.3a", 45, "allm5"),
}


def native_offgrid_aliases() -> dict[str, str]:
    """Native ``sky130A.lydrc`` OFFGRID output ids -> implementing deck rule (#5254).

    The deck cites the official ``x.1b``/``x.2*``/``x.3a`` rule id in
    ``provenance.rule_id``, but the native ``.output()`` id is
    ``<layer>_OFFGRID`` / ``<layer>_angle``, so the native-vs-deck coverage diff
    (``tests/test_drc_sky130_unmodeled_vs_native.py``) needs this map to see the
    rule as implemented. Derived from ``_OFFGRID_ROWS``, never
    hand-listed.
    """
    return {
        **{f"{stem}_OFFGRID": f"{stem}.ongrid.1" for stem, *_ in _OFFGRID_ROWS},
        **{
            f"{stem}_angle": f"{stem}.angle.1"
            for stem, _layer, limit, _rid in _OFFGRID_ROWS
            if limit is not None
        },
    }


def _orientation_gap(
    stem: str, layer: tuple[int, int], angle_limit_deg: float, klayout_rule: str
) -> list[dict[str, str]] | None:
    """Disclose the Magic edge-direction rule a corner-bound row leaves unchecked."""
    statement = _MAGIC_ANGLE_STATEMENTS.get(stem)
    if statement is None:
        return None
    magic_rule, magic_step, magic_layers = statement
    return [
        {
            "class": "edge_orientation",
            "description": (
                f"Only the {angle_limit_deg:g}-degree corner bound ran on "
                f"{stem} ({layer[0]}/{layer[1]}). "
                f"sky130A_mr.drc uses polygon corner checks for {klayout_rule}. "
                f"Magic sky130A.tech {magic_rule} checks {magic_step}-degree "
                f"edge directions (`angles {magic_layers} {magic_step}`), "
                "which this rule leaves unchecked."
            ),
        }
    ]


def offgrid_rules(
    provenance: Callable[[str, str], RuleProvenance],
) -> list[DrcRule]:
    """Build the `DrcRule` entries for `_OFFGRID_ROWS` (issue #2642).

    One `"ongrid"` rule per row, plus one `"angle"` rule for every row whose
    source line emits a `with_angle` call. Every value comes from the table
    above or from `OFFGRID_GRID_UM`; nothing is inferred here.
    """
    rules: list[DrcRule] = []
    for stem, layer, angle_limit_deg, angle_rule_id in _OFFGRID_ROWS:
        rid = native_output_id(stem, "OFFGRID", "x.1b")
        rules.append(
            DrcRule(
                id=f"{stem}.ongrid.1",
                description=(
                    f"{stem} vertices must be on the "
                    f"{OFFGRID_GRID_UM}um manufacturing grid"
                ),
                layer=layer,
                check="ongrid",
                threshold_dbu=0,  # unused by "ongrid" -- see grid_um
                grid_um=OFFGRID_GRID_UM,
                # sky130.lydrc OFFGRID block: `<layer>.ongrid(0.005)`
                # -> "x.1b : OFFGRID vertex on <layer>"
                scope="x",  # sky130.lydrc "x.*" rule-id family (#566)
                provenance=provenance("sky130/klayout/sky130.lydrc", rid),
                # One grid for every layer and every voltage domain: the
                # source block has no second column to have misread (#2369).
                voltage_independent=True,
            )
        )
        if angle_limit_deg is None:
            continue
        if stem not in _EN_UHVI_SPLIT_STEMS:
            rules.append(
                _angle_rule(provenance, stem, layer, angle_limit_deg, angle_rule_id)
            )
            continue
        rules.append(
            _angle_rule(
                provenance, stem, layer, angle_limit_deg, angle_rule_id, OUTSIDE_EN_UHVI
            )
        )
        rules.append(
            _angle_rule(
                provenance,
                stem,
                layer,
                _EN_UHVI_INSIDE_LIMIT_DEG,
                "x.2c",
                INSIDE_EN_UHVI,
            )
        )
    return rules


def _angle_rule(
    provenance: Callable[[str, str], RuleProvenance],
    stem: str,
    layer: tuple[int, int],
    angle_limit_deg: float,
    angle_rule_id: str,
    selection: str | None = None,
) -> DrcRule:
    """One `"angle"` rule; ``selection`` is the `areaid_en & uhvi` half of a
    split row (note 1 above), `None` for a row checked everywhere."""
    where = {
        None: "",
        OUTSIDE_EN_UHVI: " outside areaid_en & uhvi",
        INSIDE_EN_UHVI: " inside areaid_en & uhvi",
    }[selection]
    return DrcRule(
        id=f"{stem}.angle.{2 if selection == INSIDE_EN_UHVI else 1}",
        description=(
            f"minimum {angle_limit_deg:g}-degree interior corner angle on {stem}{where}"
        ),
        layer=layer,
        check="angle",
        threshold_dbu=0,  # unused by "angle" -- see angle_limit_deg
        angle_limit_deg=angle_limit_deg,
        layer_selection=selection,
        approximations=_orientation_gap(
            stem, layer, angle_limit_deg, angle_rule_id + where
        ),
        # sky130.lydrc OFFGRID block:
        # `<layer>.with_angle(0 .. <limit>)`
        # -> "<rule id> : non <limit> degree angle <layer>"
        scope="x",  # sky130.lydrc "x.*" rule-id family (#566)
        provenance=provenance(
            "sky130/klayout/sky130.lydrc",
            native_output_id(stem, "angle", angle_rule_id),
        ),
        # The split rows are the two columns of one source rule (note 1
        # above) -- the only rows here that keep the conservative default.
        voltage_independent=selection is None,
    )
