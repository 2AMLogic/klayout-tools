This block's `output/osc_bank.gds` is a byte-exact mirror of
`layout/osc_bank.gds` in the public
[`2AMLogic/sky130-process-monitor`](https://github.com/2AMLogic/sky130-process-monitor)
canary repo (an oscillator-bank process/voltage/temperature monitor on
sky130), staged by [`../../scripts/ingest-canary.py`](../../scripts/ingest-canary.py)
at the `source.ref` recorded in `output/layout.json`. `spec_summary` there is
the source repo's target-spec table, and `status: "ok"` says only that the
layout metrics were extracted; it is not a DRC or LVS claim.

## Known DRC findings (issue #10427)

Since #10413 the curated sky130 deck enforces the contact-enclosure rules
li.5, licon.7 and m1.5 (`src/klayout_tools/decks/sky130_cuts.py`), and this
mirror fails all three. Measured 2026-12-27 on klt `5d846376c2bc` (KLayout
0.30.14, deck `sky130`, content hash
`sha256:1895f3f68f1e08a73075095dacb45f20ceb70d302f4ca7a48e309172a0a537ac`)
with `klt drc blocks/sky130-process-monitor/output/osc_bank.gds --deck sky130
--format json`: exit 3, 574 findings over four rules, and all three rule ids
in `coverage.rules_checked`. The full deck, not a rule subset, produced the
counts below.

- Staged GDS sha256: `sha256:625c8ff90f34c6fac7a88339d2c10ad5925da02e118eb6a15a6539c11e05bf29`
  (`provenance.input.content_hash` of that report).
- Upstream identity: `2AMLogic/sky130-process-monitor` @
  `f3d25cf028a9d03703945a4e91096a4425ef894d`, path `layout/osc_bank.gds`,
  git blob `bda8ad42378aa55a1cc62b3ac65d1c009090beff`, the blob GitHub serves
  for that path at that revision.

| Rule | Findings | Where, and what is short |
| --- | ---: | --- |
| `li1.enclosing_adjacent.licon1.1` (li.5) | 346 | A 0.17 µm licon with 0.04 µm of li1 on every short side: all four sides (268 cuts) or the end and both long sides of a 0.25 µm wide li1 run (78). `osc_nmos` 94, `osc_pmos` 94, `osc_wire` 94, `osc_subth` 64. |
| `met1.enclosing_adjacent.mcon.1` (m1.5) | 4 | A 0.17 µm mcon in `osc_hd` with 0.045 µm of met1 on three whole sides and over the two ends of the fourth (a met1 notch sits over the middle of that side). |
| `tap.enclosing_adjacent.licon.1` (licon.7) | 216 | A 0.17 µm licon centred in an isolated 0.34 µm tap square: 0.085 µm of tap on all four sides, where a pair of opposite edges needs 0.12 µm. `osc_nmos` 62, `osc_pmos` 62, `osc_wire` 62, `osc_subth` 30. |

The other 8 findings are `poly_rs.enclosed.rpm.1` (rpm.3), tracked in
#10377.

**Why these are accepted here.** The mirror is not this repo's to edit: a
fix applied to the staged GDS would be undone by the next `ingest-canary.py`
run, and the geometry is what the rules prohibit, so per
[`docs/cli/drc.md`](../../docs/cli/drc.md#verifying-zero-new-findings-for-a-require_containment-opt-in-issue-6174)
the fix belongs upstream in the canary repo, not in a waiver here.
Upstream's default branch still carries it: at
`82bb7a5c40b6ed95ab4ee1e47124832cec191f9c` (2026-12-27) `layout/osc_bank.gds`
is a newer blob (`5ef64e1a4781754ce4f889f4fe40dba4408eea2e`) that reports the
same counts (li.5 346, m1.5 4, licon.7 216), so refreshing the mirror would
not clear it, and none is made for this issue (a refresh of this file is
coupled to #10377's rpm.3 work). The plain containment rules
`li1.enclosing.licon1.1`, `met1.enclosing.mcon.1` and `tap.enclosing.licon.1`
report zero findings on this file: every flagged cut is fully covered, and
only the two-edge margin is short. No gate in this repo requires a mirrored
layout to be clean; the counts above are this block's documented findings
until the upstream generator is corrected and the mirror is re-ingested.

`tests/test_gallery_block_drc_findings.py` re-hashes the staged file and
re-runs these three rules against it. A refresh or a deck change that moves a
count fails there until this section is re-measured. See
[`../README.md`](../README.md#known-drc-findings-on-mirrored-layouts-issue-10427)
for the record's format.
