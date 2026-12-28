"""gf180mcu LVS device-recognition provenance (size-split from `gf180mcu.py`).

The `RuleProvenance` repo/commit pin and source path shared by
`gf180mcu.EXTRACTION_DECK`'s device entries; moved here so the deck module
stays within its file-size ratchet (issue #8334).
"""

from __future__ import annotations

from . import RuleProvenance

# `RuleProvenance` for `EXTRACTION_DECK`'s device-recognition entries (issue
# #904, Epic #711 Phase 3a -- the gf180mcu counterpart of sky130's own
# `_sky130_lvs_provenance`/issue #868). `source_repo`/`commit` are the same
# companion KLayout LVS deck repo/pin `gf180mcu.py`'s own resistor/capacitor/
# diode derivation comments already cite ("a real fetched PDK install:
# volare enable gf180mcu c6d73a35f524070e85faff4a6a9eef49553ebc2b") --
# distinct from `_GF180MCU_PDK_COMMIT` (`de3240d`), which pins the *DRM*
# repo `gf180mcu.py`'s DRC-side rules transcribe from, and from
# `_GF180MCU_KLAYOUT_DRC_DECK_COMMIT` (different repo *and*, since issue
# #3429, a different pin: the DRC-side re-derivation cites `f6eeac7` against
# the *DRC* rule decks, `klayout/tech/drc/...`, not the LVS ones below).
#
# **Re-pinned from `c6d73a3` to `f6eeac7` (issue #3540, 2026-10-16).** The LVS
# rule decks did not survive the #3429 re-pin unchanged (`libs.tech/klayout/lvs/
# rule_decks/` moved to `libs.tech/klayout/tech/lvs/rule_decks/`, poly resistors
# split into `*_sub`/`*_nwell` variants, the `metal1`/`metaltop` terminals became
# `*_con`), so every entry below was re-read against `f6eeac7`.
_GF180MCU_LVS_REPO = "google/globalfoundries-pdk-libs-gf180mcu_fd_pv"
# Re-pinned to open_pdks `f6eeac7` (issue #3540, child B of #3420): the LVS rule
# decks moved to `libs.tech/klayout/tech/lvs/rule_decks/` and were re-read there
# (entry-by-entry table: PR for #3540). Unlike `gf180mcu.py`'s derivation comments,
# which describe the `c6d73a3` tree they were originally transcribed from, every
# `source_path`/`rule_id` handed to `_gf180mcu_lvs_provenance` is verified
# against `f6eeac7`.
_GF180MCU_LVS_COMMIT = "f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7"


def _gf180mcu_lvs_provenance(source_path: str, rule_id: str) -> RuleProvenance:
    """Build a :class:`RuleProvenance` for a gf180mcu LVS device-recognition
    entry (issue #904) -- `source_repo`/`commit` shared across every
    `EXTRACTION_DECK` device entry (see the module-level constants above),
    `source_path`/`rule_id` (the official upstream device-class name, e.g.
    `"gf180mcu_fd_pr__ppolyf_u"`) per call."""
    return RuleProvenance(
        source_repo=_GF180MCU_LVS_REPO,
        source_path=source_path,
        rule_id=rule_id,
        commit=_GF180MCU_LVS_COMMIT,
    )


# The official KLayout LVS deck's own per-device-family file, following the
# naming convention of the sibling `res_`/`diode_`/`mimcap_` families, all under
# `libs.tech/klayout/tech/lvs/rule_decks/`. Verified against the real
# `mos_extraction.lvs` at `f6eeac7` (issue #3540): it holds the
# `extract_devices(mos4('nfet_03v3'|'pfet_03v3'|'nfet_06v0'|'pfet_06v0', ...))`
# calls these entries cite (previously inferred, lower-confidence).
_GF180MCU_MOS_LVS_SOURCE_PATH = (
    "libs.tech/klayout/tech/lvs/rule_decks/mos_extraction.lvs"
)
