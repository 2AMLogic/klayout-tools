This block's `output/layout.json` is a real, layout-derived record
(issue #896) — not a placeholder.

It is ingested from the public
[`2AMLogic/sky130-bandgap`](https://github.com/2AMLogic/sky130-bandgap)
canary repo by [`../../scripts/ingest-canary.py`](../../scripts/ingest-canary.py)
(issue #62) — a bandgap voltage reference on sky130, designed end-to-end by
AI agents, still with a DRAFT (not yet ratified) target spec, but with a
real routed core layout: `status: "ok"`, with `layer_count`/`cell_count`/
`instance_count` and a `renders.overview` thumbnail derived from the
source repo's own committed, routed GDS —
`layout/bandgap-core/reports/LATEST` → `bandgap_core_routed.gds` (the
current run as of `source.ref`; `source.path` in `layout.json` records the
exact file). That run's `klt lvs` verdict is clean (`status=match,
mismatch_count=0`; area is over the ratified budget pending DR-007,
proposed not ratified — see that repo's own record for the full
acceptance-criteria scoreboard). `layout_file` is staged into
`output/bandgap_core_routed.gds` and `downloadable` is `true`. The draft
target-spec table (`spec_summary`, from the source repo's `README.md`) and
real `ngspice` device-characterization results from its `sim/` evidence
trail (`signals`, sourced from that repo's own simulation records, not a
fresh `klt sim` run against this repo) are both still present alongside
the layout data. See [`../README.md`](../README.md) for the field-level
documentation and
[`../../scripts/ingest-canary.py`](../../scripts/ingest-canary.py)'s
module docstring for how each field is derived.

Re-running `python scripts/ingest-canary.py --repo 2AMLogic/sky130-bandgap`
refreshes this file from the source repo's current state (still gated on
that repo staying public) — as its layout advances (a new routed run, a
design change), this is the repeatable way to pick it up; no separate
refresh mechanism exists or is needed. **Caveat (issue #1122):**
`ingest-canary.py` rewrites `layout.json` from scratch on every run and
does not know about the `schematic` field below — re-running the ingest
will silently drop it, and it needs to be re-added by hand (or by a future
enhancement to `ingest-canary.py` that isn't in scope here) after any
refresh.

## `schematic.svg` (issue #1122 / #1121)

`output/schematic.svg` is a headless `xschem --svg` export of this repo's
design-of-record analog schematic, `design/bandgap_core.sch` in
[`2AMLogic/sky130-bandgap`](https://github.com/2AMLogic/sky130-bandgap)
@ `31d8167d37d021ed0c54681f39d058770f29f0db`, staged per issue #1121's
convention (`layout.json`'s `schematic.path`/`schematic.provenance`,
picked up by `site/scripts/copy-renders.mjs` and rendered by
`DetailPage.tsx`'s "Schematic" section). Since the file is loaded via a
plain `<img>` tag (not inlined into the page), it cannot inherit the host
page's CSS/`currentColor` — it is self-contained instead: one ink color by
default (reads on a light background, e.g. GitHub's raw SVG viewer) that
switches to a light-on-dark palette under `@media
(prefers-color-scheme: dark)`. Full export provenance and the
post-processing diff are recorded in the SVG's own leading `<!-- ... -->`
comment; the short caption shown on the site itself is `layout.json`'s
`schematic.provenance` string. Only decorative, non-electrical content was
removed for the export (the two embedded `code_shown.sym`
parameter/documentation text blocks and the sheet header comment); every
symbol, wire, and label is unchanged from the source file.

Device-count spot-check against `design/bandgap_core.sch` at that commit: 8
non-pin/non-comment `C {...}` instances — `MPOUT`, `MPAMP`
(`sky130_fd_pr__pfet_g5v0d10v5`), `R2A`, `R2B`, `R1`
(`sky130_fd_pr__res_high_po`), `Q1`, `Q2` (`sky130_fd_pr__pnp_05v5_*`), and
`XAMP` (`design/error_amp.sym`, drawn as a black box — its internals are a
separate sub-block, out of scope per issue #1122's "top-level schematic is
the MVP" decision) — matches the diagram exactly.

## Known DRC findings (issue #10427)

Since #10413 the curated sky130 deck enforces the contact-enclosure rules
li.5, licon.7 and m1.5 (`src/klayout_tools/decks/sky130_cuts.py`), and the
staged `output/bandgap_core_routed.gds` fails all three. Measured 2026-12-27
on klt `5d846376c2bc` (KLayout 0.30.14, deck `sky130`, content hash
`sha256:1895f3f68f1e08a73075095dacb45f20ceb70d302f4ca7a48e309172a0a537ac`)
with `klt drc blocks/sky130-bandgap/output/bandgap_core_routed.gds --deck
sky130 --format json`: exit 3, 2860 findings over 13 rules, and all three rule
ids in `coverage.rules_checked`. The full deck, not a rule subset, produced
the counts below.

- Staged GDS sha256: `sha256:311c0f14cdd85aa5255018c590cbe755e31fd1ac81e04895d6302fea2146aae9`
  (`provenance.input.content_hash` of that report).
- Upstream identity: `2AMLogic/sky130-bandgap` @
  `4759dddd613ca18535a45d005ac5ae47110684d4`, path
  `layout/bandgap-core/reports/20260923-070209-dbd57a9/bandgap_core_routed.gds`,
  git blob `c22d32f8a16309d4c30fddfb9911cda3d1721174`, the blob GitHub serves
  for that path at that revision.

| Rule | Findings | Where, and what is short |
| --- | ---: | --- |
| `li1.enclosing_adjacent.licon1.1` (li.5) | 70 | A 0.17 µm licon at the end of a 0.24 µm wide li1 run in the `diff_pair` cells: 0.035 µm of li1 on both long sides and on the end. |
| `met1.enclosing_adjacent.mcon.1` (m1.5) | 323 | A 0.17 µm mcon in the met1 of `bandgap_core_bus` with 0.035 µm of met1 on at least two adjacent whole sides: typically both long sides of a 0.24 µm wide run plus a wire end (319 cuts), elsewhere two sides at a corner (4). |
| `tap.enclosing_adjacent.licon.1` (licon.7) | 54 | A 0.22 µm licon in a 0.42 µm wide arm of the isolated tap ring in the `diff_pair` cells: 0.10 µm of tap on the two sides across the arm, where a pair of opposite edges needs 0.12 µm. The cut is 0.22 µm, not the 0.17 µm licon.1 size (each one is also among this layout's 669 `licon1.width.1` findings), so its other two sides never pair as the clearing pair the source expression forms from edges 0.17 µm apart. |

The other 2413 findings are `licon1.width.1` 669, `poly_rs.enclosed.rpm.1`
628 (rpm.3, tracked in #10377), `licon1.ongrid.1` 264, `mcon.ongrid.1` 240,
`poly.endcap.diff.1` 219, `rpm.width.1` 201, `met1.ongrid.1` 130,
`li1.ongrid.1` 24, `via.ongrid.1` 20 and `met2.ongrid.1` 18. The LVS-clean
verdict above is not a DRC claim.

**Why these are accepted here.** The mirror is not this repo's to edit: a
fix applied to the staged GDS would be undone by the next `ingest-canary.py`
run, and the geometry is what the rules prohibit, so per
[`docs/cli/drc.md`](../../docs/cli/drc.md#verifying-zero-new-findings-for-a-require_containment-opt-in-issue-6174)
the fix belongs upstream in the canary repo, not in a waiver here.
Upstream's default branch still carries it: at
`fd862ced767a442e78ee0e1a1b676d88448fed25` (2026-12-27) the same path is the
same blob, still the newest committed routed GDS (`reports/LATEST` names
`20261215-112700-c25182b6`, which commits no GDS), so there is nothing newer
to refresh to. The plain containment rules `li1.enclosing.licon1.1`,
`met1.enclosing.mcon.1` and `tap.enclosing.licon.1` report zero findings on
this file: every flagged cut is fully covered, and only the two-edge margin
is short. No gate in this repo requires a mirrored layout to be clean; the
counts above are this block's documented findings until the upstream generator
is corrected and the mirror is re-ingested, which #10377 tracks for its own
rule on this same file.

`tests/test_gallery_block_drc_findings.py` re-hashes the staged file and
re-runs these three rules against it. A refresh or a deck change that moves a
count fails there until this section is re-measured. See
[`../README.md`](../README.md#known-drc-findings-on-mirrored-layouts-issue-10427)
for the record's format.
