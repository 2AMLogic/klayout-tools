"""gf180mcu DRC rule provenance builders (size-split from `gf180mcu.py`).

The :class:`RuleProvenance` repo/commit pins and source paths every gf180mcu
DRC rule cites, and the three builders that assemble them; moved here so the
deck module stays within its file-size ratchet (issue #11308). The companion
of :mod:`.gf180mcu_lvs_provenance`, which holds the extraction deck's pins.
:mod:`.gf180mcu` imports the builders, and the sibling rule modules receive
them as callables rather than importing either module back.

Provenance: listed in ``gf180mcu.DRC_RULE_SOURCES``, so
``provenance.deck.content_hash`` covers this module together with
``decks/gf180mcu.py`` (#6741).
"""

from __future__ import annotations

from . import RuleProvenance

# `RuleProvenance.source_repo`/`.commit` shared by every gf180mcu width/space
# rule's provenance below (issue #747, piloted on this deck's 26 width/space
# rules only) -- the same `google/gf180mcu-pdk` DRM repo/commit the deck
# module's (`gf180mcu.py`) own top-of-file provenance note already cites for
# every rule transcribed from the published DRM tables (as opposed to the nine
# `CO.*`/`Vn.*` conductor-over-cut enclosure rules re-derived from a
# *different* repo/commit, `globalfoundries-pdk-libs-gf180mcu_fd_pv` -- as
# of issue #1110 that set includes the four width/space `Comp` voltage-split
# rules alongside the nine `CO.*`/`Vn.*` enclosure rules, so it is no longer
# true that "none of those are width/space checks"; those four use
# `_gf180mcu_klayout_deck_provenance` below instead of this constant pair).
_GF180MCU_PDK_REPO = "google/gf180mcu-pdk"
_GF180MCU_PDK_COMMIT = "de3240d"

# DRM section (`DrcRule.scope`, issue #566) -> the numeric CSV table under
# `docs/physical_verification/design_manual/tables_clear/` this deck's
# width/space rule values were transcribed from, per the deck module's own
# section/table citation list. "9.1 Bond Pad" and "10.7 DRC_BJT Mark Layer"
# (issue #904, Epic #711 Phase 3a) extend this to the two DRM sections that
# citation list already names (`tables_clear/29_BondPad1_70.csv`,
# `tables_clear/38_DRC_BJT_103.csv`) but that had no `_GF180MCU_DRM_CSV`
# entry yet -- needed to backfill
# `pad.enclosing.metal5.1`/`bjt.separation.comp.1`'s provenance below.
_DRM_TABLES_DIR = "docs/physical_verification/design_manual/tables_clear"
_GF180MCU_DRM_CSV: dict[str, str] = {
    "7.4 Nwell": f"{_DRM_TABLES_DIR}/13_Nwell31.csv",
    "7.5 Comp": f"{_DRM_TABLES_DIR}/14_COMP33_1.csv",
    "7.7 Poly2": f"{_DRM_TABLES_DIR}/16_Poly2_42.csv",
    "7.8 Nplus": f"{_DRM_TABLES_DIR}/17_Nplus_44.csv",
    "7.9 Pplus": f"{_DRM_TABLES_DIR}/18_Pplus_48.csv",
    "7.12 Contact": f"{_DRM_TABLES_DIR}/21_Contact_56.csv",
    "7.13 Metaln": f"{_DRM_TABLES_DIR}/22_Metaln_58.csv",
    "7.14 Vian": f"{_DRM_TABLES_DIR}/23_Vian_59.csv",
    "7.15 MetalTop": f"{_DRM_TABLES_DIR}/24_MetalTop_61.csv",
    "10.4.2 MIM Option B": f"{_DRM_TABLES_DIR}/35_MIM2_88.csv",
    "9.1 Bond Pad": f"{_DRM_TABLES_DIR}/29_BondPad1_70.csv",
    "10.7 DRC_BJT Mark Layer": f"{_DRM_TABLES_DIR}/38_DRC_BJT_103.csv",
}


def _gf180mcu_provenance(scope: str, rule_id: str) -> RuleProvenance:
    """Build a :class:`RuleProvenance` for a DRM-table-sourced gf180mcu
    rule -- `source_path` from `scope`'s own DRM section via
    `_GF180MCU_DRM_CSV`, everything else shared across the whole deck (see
    the module-level constants above). Originally scoped to the 26
    width/space rules piloted by issue #747; issue #904 (Epic #711 Phase 3a)
    reuses it unchanged for the DRM-table-sourced subset of the deck's
    remaining enclosing/separation rules (the other subset -- the nine
    `CO.*`/`Vn.*` conductor-over-cut rules re-derived from *executable* rule
    -deck code rather than a DRM table, plus the four `Comp` voltage-split
    rules issue #1110 re-derived the same way -- uses
    `_gf180mcu_klayout_deck_provenance` below instead)."""
    return RuleProvenance(
        source_repo=_GF180MCU_PDK_REPO,
        source_path=_GF180MCU_DRM_CSV[scope],
        rule_id=rule_id,
        commit=_GF180MCU_PDK_COMMIT,
    )


# `RuleProvenance` for the nine `CO.*`/`Vn.*` conductor-over-cut enclosure
# rules re-derived from *executable* rule-deck code (issue #551's own
# "CO.*/Vn.* re-derivation note", a few lines below) rather than from the DRM
# tables `_gf180mcu_provenance` above cites -- issue #904 (Epic #711 Phase
# 3a) backfills these nine rules' `provenance`. `source_repo` is the same
# companion KLayout-runnable DRC deck the module docstring's own top-of-file
# "Provenance note" paragraph already names
# (`google/globalfoundries-pdk-libs-gf180mcu_fd_pv`); `commit` is the
# specific `ciel enable --pdk gf180mcu` pin the re-derivation note itself cites
# for these nine rules -- *not* the `999a6ff` DRC-only snapshot the
# top-of-file note describes for the bulk of this deck's width/space/
# enclosure transcription (that snapshot predates these nine rules, per the
# re-derivation note's own "unlike the 999a6ff DRC-only snapshot" wording).
_GF180MCU_KLAYOUT_DRC_DECK_REPO = "google/globalfoundries-pdk-libs-gf180mcu_fd_pv"
_GF180MCU_KLAYOUT_DRC_DECK_COMMIT = "f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7"


def _gf180mcu_klayout_deck_provenance(source_file: str, rule_id: str) -> RuleProvenance:
    """Build a :class:`RuleProvenance` for a rule re-derived from the real,
    executable `libs.tech/klayout/tech/drc/rule_decks/*.rb` rather than a DRM
    table: the nine `CO.*`/`Vn.*` conductor-over-cut enclosure rules
    (issue #551's re-derivation note, `{contact,via}.rb`) and the four `Comp`
    voltage-split rules (issue #1110, `comp.rb` -- the
    only published statement of *how* the DRM's `_LV`/`_MV` threshold
    columns are selected). `source_file` is the bare file stem (e.g.
    `"contact"`, `"via"`, `"comp"`)."""
    return RuleProvenance(
        source_repo=_GF180MCU_KLAYOUT_DRC_DECK_REPO,
        source_path=f"libs.tech/klayout/tech/drc/rule_decks/{source_file}.rb",
        rule_id=rule_id,
        commit=_GF180MCU_KLAYOUT_DRC_DECK_COMMIT,
    )


def _df13_provenance(rule_id: str) -> RuleProvenance:
    return RuleProvenance(
        source_repo="fossi-foundation/globalfoundries-pdk-libs-gf180mcu_fd_pv",
        source_path="klayout/drc/rule_decks/comp.rb",
        rule_id=rule_id,
        commit="0626045aeebcb94ea1bd45c8a537fb17e6fd9f37",
    )
