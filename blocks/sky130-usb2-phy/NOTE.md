This block's `output/differential_driver.gds` is a byte-exact mirror of
`layout/analog/differential_driver/differential_driver.gds` in the public
[`2AMLogic/sky130-usb2-phy`](https://github.com/2AMLogic/sky130-usb2-phy)
canary repo (a USB 2.0 PHY on sky130), staged by
[`../../scripts/ingest-canary.py`](../../scripts/ingest-canary.py) at the
`source.ref` recorded in `output/layout.json`. It is one flat cell
(`differential_driver`), and `status: "ok"` there says only that the layout
metrics were extracted; it is not a DRC or LVS claim.

## Known DRC findings (issue #10427)

Since #10413 the curated sky130 deck enforces the contact-enclosure rules
li.5, licon.7 and m1.5 (`src/klayout_tools/decks/sky130_cuts.py`), and this
mirror fails one of them. Measured 2026-12-27 on klt `5d846376c2bc` (KLayout
0.30.14, deck `sky130`, content hash
`sha256:1895f3f68f1e08a73075095dacb45f20ceb70d302f4ca7a48e309172a0a537ac`)
with `klt drc blocks/sky130-usb2-phy/output/differential_driver.gds --deck
sky130 --format json`: exit 3, 4 findings, all on one rule, and all three rule
ids in `coverage.rules_checked`. The full deck, not a rule subset, produced
the counts below; the four licon.7 cuts are the layout's only findings in it.

- Staged GDS sha256: `sha256:2ae488493e6ebbd869207710d956e5507f35337927909f099b856f87a83a3bd0`
  (`provenance.input.content_hash` of that report).
- Upstream identity: `2AMLogic/sky130-usb2-phy` @
  `b24b8d7b640e020ab56db49f9ee0e4c60449a873`, path
  `layout/analog/differential_driver/differential_driver.gds`, git blob
  `572aecf150fd04edf28a110d4add5a90426ff0e7`, the blob GitHub serves for that
  path at that revision.

| Rule | Findings | Where, and what is short |
| --- | ---: | --- |
| `li1.enclosing_adjacent.licon1.1` (li.5) | 0 | None. |
| `met1.enclosing_adjacent.mcon.1` (m1.5) | 0 | None. |
| `tap.enclosing_adjacent.licon.1` (licon.7) | 4 | A 0.17 µm licon at the left corners of the two closed 0.29 µm wide tap rings of `differential_driver`, two per ring: 0.10 µm of tap from the ring's outer side and 0.06 µm from its outer end. Each cut is short on two adjacent sides, so neither pair of opposite edges clears. |

**Why these are accepted here.** The mirror is not this repo's to edit: a
fix applied to the staged GDS would be undone by the next `ingest-canary.py`
run, and the geometry is what the rule prohibits, so per
[`docs/cli/drc.md`](../../docs/cli/drc.md#verifying-zero-new-findings-for-a-require_containment-opt-in-issue-6174)
the fix belongs upstream in the canary repo, not in a waiver here.
Upstream's default branch still carries it: at
`abbeb1d8bc967362f5774f617674dbb4e8851ea3` (2026-12-27) the same path is a
newer blob (`50394d129ce2626df33fb91be89e20318ad90aa4`, last redrawn by
`8b2703abec` on 2026-11-22) that reports the same counts (li.5 0, m1.5 0,
licon.7 4), so refreshing the mirror would not clear it, and none is made for
this issue. The plain containment rule `tap.enclosing.licon.1` reports zero
findings on this file: each cut is fully inside its ring, and only the
two-edge margin is short. No gate in this repo requires a mirrored layout to
be clean; the count above is this block's documented finding until the
upstream generator is corrected and the mirror is re-ingested.

`tests/test_gallery_block_drc_findings.py` re-hashes the staged file and
re-runs these three rules against it. A refresh or a deck change that moves a
count fails there until this section is re-measured. See
[`../README.md`](../README.md#known-drc-findings-on-mirrored-layouts-issue-10427)
for the record's format.
