# Design-evidence tiers

A block's maturity is a claim about **evidence, not effort**: what has been
demonstrated, with which tools, and by whom. This doc defines a four-tier
evidence ladder for blocks designed with this toolkit, and the concrete
artifact checklist a block repo must satisfy at each tier. Tiers are graded
**per block per PDK** — the same design can sit at different tiers on
different nodes.

The ladder exists so that "this block is done" is never a vibe. A tier claim
is checkable: every requirement below names an artifact that either exists,
is fresh, and passes — or doesn't.

> **This file is runtime tool data, not only prose.** `klt signoff
> --manifest`/`--fleet` parse the ladder table and the T1 checklist below
> mechanically (`klayout_tools/design_evidence_tiers.py`), and every built
> wheel bundles a copy of this file as package data so a packaged install can
> read it without a source checkout (issue #1050). Restructuring either
> section — not merely rewording it — changes what `klt signoff` reports; see
> [`docs/cli/signoff.md`](cli/signoff.md)'s "Where the tier doc comes from".

## The ladder

| Tier | Claim | Demonstrated by |
|---|---|---|
| **T1 — sim-validated** | Designed and simulation-validated with open tools | Open-source DRC/LVS/simulation evidence, complete and passing (checklist below) |
| **T2 — signoff-validated** | Validated on commercial signoff tools | T1, plus DRC/LVS signoff and simulation on commercial tools with the foundry's own decks |
| **T3 — silicon-validated** | Fabricated and measured | T2, plus a tapeout on that PDK with measured parts and a published sim-to-measurement correlation |
| **T4 — production-validated** | Proven in an external user's silicon | An external project containing the block reached working silicon — only a user of the block can demonstrate this |

This toolkit's closed loop targets T1; T2+ require tools and fab access
outside its scope, and are defined here only so T1 claims are honest about
what they are not.

### Relationship to the everyblock catalog

This ladder is the same four rungs as the `2AMLogic/product` repo's everyblock
catalog, under commercial vocabulary:

| this repo | everyblock catalog | claim |
|---|---|---|
| T1 | bronze | sim-validated (open tools) |
| T2 | silver | signoff-validated (commercial decks) |
| T3 | gold | silicon-validated (measured) |
| T4 | platinum | production-validated (external user's silicon) |

`product/everyblock/tiers.md` is the commercial-side definition of the ladder;
`product/everyblock/grants.md` is the authoritative record of whether a given
block is actually *at* bronze/silver/gold/platinum on a given PDK. The T1
checklist below is the concrete, checkable expansion of the catalog's
one-line "bronze" evidence column — engineering tracks progress against it in
each canary's "gap to T1" issue, but this repo's checklist does not itself
grant a tier; `grants.md` does. Whether the internal (T1-T4) and external
(bronze/silver/gold/platinum) vocabularies stay split by audience, or
converge on one name, is a proposed-but-pending operator decision recorded as
OPEN in `product/everyblock/tiers.md`.

## T1 checklist — what "sim-validated" requires

Every item names the artifact and the pass condition. "Fresh" means the
artifact's provenance (input hashes, netlist/layout revision) matches the
block's current sources — a passing report against last week's netlist is
evidence of nothing.

**Not every item has a tool behind it.** Items 3-7 each name a `klt` verb
that can mechanically grade them, and item 8 has a purpose-built generic
evidence envelope — but items **1**, **2**, **9**, and **10** are claims
about what a repository contains. For those four, the evidence the tool can
read is an **artifact-anchored generic envelope** (issue #2718). The
envelope declares the item it attests (`"t1_item": <id>`) and pins the
audited artifact by path and content hash, and the manifest pins the same
hash. The row is `met` only when the artifact still re-hashes to that value.
The artifact per item:

- item 1: the design-source inventory;
- item 2: the committed layout stream — tracked in git, or held in the
  artifact store under the store-verification rule item 2 states below;
- item 9: the testbench inventory;
- item 10: the repo-hygiene inventory (repo-owned files only, not
  Loom/Repo-Skills resync-managed paths; listed files must be stable by
  construction — living status belongs in an uninventoried file, not a
  hygiene path; re-attesting is an owner action — see `docs/cli/signoff.md`
  "Item 10: what belongs in a hygiene inventory").

For items 1, 9 and 10 that envelope is **tool-produced**, not hand-rolled:
`klt signoff --attest {1,9,10} --inventory <file>` (issue #2844) reads a
versioned inventory and derives `status` from item-specific mechanical
checks it records in the envelope — item 1, every source and derived
netlist exists and each derived netlist passes its declared freshness check
(e.g. `klt netlist --check`); item 9, every testbench exists, the declared
cold-start invocation succeeds, and the PDK revision and tool versions are
pinned; item 10, every hygiene artifact exists and every declared CI/audit
command succeeds. `--check` re-attests and fails on any drift of the
inventory, an inventoried file, or a check outcome. A passing native
envelope (a clean DRC report, say) **no longer satisfies items 1, 9 or
10**. Item 2 still accepts one, for compatibility; its citation carries no
`artifact_binding`, which marks it as a cited pass the tool could not judge
for relevance. See [`docs/cli/signoff.md`](cli/signoff.md)'s "Items 1, 2,
9, and 10" and "Attesting items 1, 9 and 10".

Where the claim is about a set of files (item 1's sources plus the derived
netlist; item 9's or 10's several files), the envelope may bind the set with
`provenance.input.paths` (issue #3044) so that editing any member turns the
row stale; see [`docs/cli/signoff.md`](cli/signoff.md).

For items 1 and 2, whose artifacts are usually *generated* (a netlist from
its schematic, a stream from its generator), the attestation may also carry
a regeneration claim (issue #2887): the generator command and the hash the
attester's CI got by re-running it. The tool never runs the generator. It
checks only that the claimed hash equals the bound artifact's, and renders
`stale_artifact` when they differ, which means the committed artifact is not
what its generator produces. This states freshness in the manifest instead
of in a separate CI gate, but the regeneration itself remains the
attester's word.

### What a T1 claim is scoped to

**T1 is block-scoped.** Every item is evidence about *this block*, at its
own boundary, on its own. Nothing in the checklist says anything about the
chip the block is later integrated into, or about conditions imposed on the
block from outside that boundary — supply quality at its pins, the
integrating design's floorplan, a neighbour's injected noise. A block at T1
is a block whose own artifacts are complete, fresh, and passing; it is not a
certificate that a design containing it will work.

**T1 is toolchain-scoped.** Each item is graded by the open-source tools it
names, at those tools' actual current coverage. An item is satisfied when
those tools report clean — which is not the same claim as "no defect of this
class exists in this block". A deck with rule-free layers (item 3), a
compare whose `power_connectivity` came back `unchecked` (item 4), a corner
set the cited run itself declared (item 5): every verdict is bounded by the
question the tool actually asked. **A defect class that no `klt` verb
detects — or that a verb detects but `klt signoff` cannot read as a failing
check — is outside every T1 item by construction, and a T1 claim asserts
nothing about it.** This is why "Coverage honesty" is a verification rule
below, and why items 3 and 4 require their coverage gaps to be disclosed
*with* the claim rather than folded silently into a pass.

### Block kind

A T1 claim states the block's **kind**: `analog`, `digital`, or
`mixed-signal`. The kind determines which column of items 1, 2, 5, 7, and 11
applies — items 3, 4, 6, 8, 9, and 10 are kind-independent and apply as
written to every block.

- **Analog** blocks satisfy the *Analog* column only.
- **Digital** blocks satisfy the *Digital* column only. Nothing in the
  Analog column (schematic capture, PVT corner sweeps, Monte Carlo) is
  applicable or required — a digital block is not held to analog artifacts
  it has no reason to produce.
  - **Full-custom digital sub-case.** A digital partition is not always
    RTL/synthesis by construction: where no compatible open standard-cell
    library exists for the PDK/voltage combination in use, every logic gate
    may instead be hand-captured as a schematic and verified via SPICE + PVT
    sweep, exactly like an analog partition — no RTL, no synthesis step.
    Items 1, 2, and 5 below spell out the full-custom substitute artifact
    inline, as a **sub-case of the Digital column** rather than a third
    column or a new block `kind` (issue #1190) — the same choice #636
    made for the Analog/Digital split itself stays the load-bearing
    structure, so neither `klt signoff`'s parser
    (`design_evidence_tiers.py`'s `_COLUMN_BULLET`, which hardcodes exactly
    the two labels `Analog`/`Digital`) nor its manifest `kind` enum
    (`analog`/`digital`/`mixed-signal`, `signoff.py`'s `_BLOCK_KINDS`) needs
    to change — a full-custom digital block still declares `kind: "digital"`
    and is graded the same way any other digital block is. Item 2's rule
    for when a layout stream counts as committed (tracked in git, or a
    store-verified artifact manifest entry) is stated once, in a note
    under that item, and covers a full-custom layout exactly as it covers
    an analog or a routed one; what stays specific to the sub-case is the
    artifact — a hand-drawn layout, reproducibly generated or with
    documented provenance, never P&R output. Item 7 needs no
    separate full-custom text either: a digital block's item 7 accepts a
    `klt pex` citation *or* the RTL-flow artifact the Digital column itself
    names (issue #1959 — see
    [`docs/cli/signoff.md`](cli/signoff.md)'s "Item 7 is kind-restricted"
    section), so a full-custom partition's own post-layout re-simulation
    against its drawn layout satisfies it exactly like the Analog column's
    item 7 does, with no full-custom-specific wording needed here.
- **Mixed-signal** blocks partition into analog and digital sub-blocks
  within the same repo and satisfy **both** columns, one per partition. The
  claim must state the partition boundary explicitly (which nets/pins/cells
  belong to which side) so a reviewer can tell which evidence covers which
  silicon. A block manifest states it in its optional `partition_boundary`
  field (issue #2278 — `{"analog": "...", "digital": "..."}`), which `klt
  signoff --manifest` echoes onto the report and onto every row of the
  partition it names, so the statement travels with the evidence instead of
  living only in a prose file a reader has to find and trust is current. It
  is **reported, not graded**: `klt signoff` cannot check free text against
  silicon, so a manifest that declares nothing still grades identically —
  what it loses is a reviewer's ability to answer this paragraph's question
  from the report alone. See
  [`docs/cli/signoff.md`](cli/signoff.md)'s "The declared partition
  boundary" section for the field's exact rules.

1. **Design sources**
   - *Analog* — committed schematic sources (or generator) plus the
     netlist derived from them, regenerated on design change.
   - *Digital* — committed RTL sources plus the synthesized gate-level
     netlist derived from them, regenerated on design change. For a
     hand-captured full-custom digital partition (no RTL, no synthesis
     step — see "Full-custom digital sub-case" above), this item is
     satisfied instead by the Analog column's artifact: committed
     schematic sources (or generator) plus the netlist derived from them,
     regenerated on design change, with every logic gate captured as a
     schematic exactly like an analog partition's.
2. **Layout**
   - *Analog* — committed GDS/OASIS, reproducibly generated or with
     documented provenance.
   - *Digital* — committed routed GDS/OASIS from place-and-route,
     reproducibly generated from the gate-level netlist (P&R script/flow
     committed, not a one-off hand edit). For the same full-custom
     sub-case, this item is satisfied instead by the Analog column's
     artifact: committed GDS/OASIS, reproducibly generated or with
     documented provenance — hand-drawn layout, not P&R output.
   - **"Committed" means one thing in all three cases** — an analog
     layout, a routed digital layout and a full-custom digital layout.
     Either the stream is tracked in git, or it is held in the artifact
     store (`docs/cli/artifact.md`) and named by an entry of an artifact
     manifest that is tracked in git, **with evidence that a store-backed
     `klt artifact verify MANIFEST` run reported `ok` for that same entry
     and SHA-256**. Store-backed means run without `--local`: the run
     fetched the entry from the store and re-hashed it, so the store
     supplied those bytes at verification time. A result for another
     entry or another SHA-256, any status other than `ok`, a run that
     ended before it checked the entry, and no result at all do not
     qualify. None of the following is that evidence either: the manifest
     entry on its own; a manifest that parses or passes schema
     validation; a `klt artifact verify --local` result, which reads
     local files and never contacts the store (run without a selector it
     exits `0` with the layout `absent` when another listed file, such as
     a committed summary, matches, and it reports `ok` for a matching
     local copy that was never uploaded); a regenerated file that matches
     the entry, on its own; a copy of the stream published elsewhere,
     such as a release asset. Every other requirement of this item
     applies to a stored stream unchanged. **The store-verification
     evidence is claimant-supplied and reviewer-checked, not
     tool-graded**: `klt signoff` reads no `klt artifact verify` result,
     and this checklist does not define how one is recorded (both are
     tracked in issue #12439). What the tool mints and grades for this
     item is unchanged; see [`docs/cli/signoff.md`](cli/signoff.md)'s
     "What counts as a committed stream".
   - **Reproducibility is shown separately from storage.** For a stored
     stream, "reproducibly generated" is checked offline: regenerate the
     file and compare its SHA-256 with the manifest entry's `sha256`. The
     entry records a raw-byte digest, so this is a byte-for-byte
     comparison: a regeneration that differs only in its write timestamp
     or record order does not match (`docs/json-contract.md`,
     "Stream-stability contract"). A match shows that the generator
     reproduces the bytes the entry names. It does not show that the
     store holds them, and a store verification does not show that the
     stream can be regenerated, so a stored stream claimed as
     reproducibly generated needs both.
3. **DRC clean** — latest `klt drc` JSON report: `status: clean`, fresh,
   with the deck identified (content hash). Known deck coverage gaps
   (rule-free layers, skipped rules) must be enumerated in the claim, not
   hidden behind "clean" — a clean verdict from a deck with undisclosed
   holes is a false claim. The report already states its own gaps, so the
   disclosure is those fields quoted from the cited envelope's `coverage`
   block (`docs/cli/drc.md`), not prose written from memory:
   `coverage.layers_in_stream_without_rules` (layers drawn in this stream
   that the deck has no rule for), `coverage.rules_skipped` (rules the deck
   carries but this run did not evaluate), and `coverage.deck_scope` (which
   chapters of the foundry DRM the deck transcribes at all). A claim that
   leaves a non-empty `layers_in_stream_without_rules` or `rules_skipped`
   unstated, or that never states the `deck_scope` its "clean" was measured
   inside, has not satisfied this item however clean the `status` is.
   **This disclosure is claimant-enforced, not tool-enforced**: `klt
   signoff` grades item 3 on `status: "clean"` alone — a deck with rule-free
   drawn layers or skipped rules grades `met` exactly like a fully-covering
   one. Since #2002 it does *report* all three fields (item 3's citation
   carries a `coverage` block quoting them verbatim, `docs/cli/signoff.md` →
   "DRC coverage is reported, not graded"), so a reviewer no longer has to
   re-open the DRC envelope to find them — but reporting is not enforcing:
   nothing compares them against what the claim actually disclosed, so a
   `met` verdict from `klt signoff` is still not evidence that the gaps were
   disclosed. A reviewer must read the reported `coverage` against the claim
   themselves. **Opt-in exception (#5789)**: a manifest that sets
   `require_coverage_disclosure: true` and enumerates its gaps on item 3's
   evidence entry (`coverage_disclosed`) has the comparison graded — a
   declaration that is not set-equal to the reported coverage renders the
   item `unmet` / `coverage_undisclosed`. `require_full_coverage_disclosure`
   (#10182) widens that comparison to the deck's `unmodeled_rules` and
   `approximated_rules` as well, which this item's text does not name. The
   default remains claimant-enforced; the tool-enforced form is something a
   project opts into per manifest. **Confidential decks** (operator ruling
   2026-12-24, #11001): a project whose deck is under a confidentiality
   agreement may not commit those names, and satisfies this item with the
   redacted disclosure form instead — per coverage field, a count and a
   salted SHA-256 digest of the entries, declared under the manifest key
   `redact_coverage_names` — which `klt signoff` grades by count and digest
   and marks as redacted in its report. The claimant keeps the full list
   (the private `klt drc` report) and shows it, with the salt, to every
   reviewer entitled to the deck; the public record states the size of each
   gap and no name, and cannot be checked against names without them
   (`docs/cli/signoff.md` → "DRC coverage is reported, not graded").
   **Disclosed exception for unmodified foundry cells** (operator ruling
   2026-10-28): DRC violations inside an unmodified foundry-library cell
   (a stock I/O pad, a foundry SRAM macro) do not block `met`, provided all
   three of these hold: (1) the same violations — same rules, same counts —
   reproduce when the unmodified PDK cell is checked alone, with none of the
   block's own geometry; (2) the exception is pinned to the stock cell by
   content hash and names its rules and counts, and lapses if the cell or the
   counts change; (3) the T1 claim lists every such exception, and says
   nothing about the internals of those cells. `klt signoff` grades this from
   a `foundry_cell_exceptions` list on the item 3 evidence entry
   (`docs/cli/signoff.md` → "Foundry-cell DRC exceptions") and lists each
   applied exception in item 3's citation. A stock cell the block places
   more than once is one exception that also names that placement count
   (`instances`); the counts it names are the cell's own, checked alone, and
   the block's counts must be that multiple of them. A report capped by
   `--max-violations` (`violations_truncated: true`) cannot carry the
   exception: only its first N violations are serialized, so the dropped
   ones cannot be checked against the excepted cells, and the item stays
   `unmet` (`violations_truncated`) until an uncapped report is cited.
4. **LVS clean** — latest LVS report (or, per cell, a list of reports — all must
   pass) `status: match`, fresh, engine named,
   checked against the netlist from item 1 (schematic netlist for analog,
   synthesized/routed gate-level netlist for digital), **and that same
   report's `power_connectivity.status` not `"mismatch"`**. Those are two
   verdicts, not one: `klt lvs`'s top-level `status` is the *signal*-
   connectivity compare's own result, and since issue #1952 the
   power/ground half is reported beside it in its own `power_connectivity`
   block (`docs/cli/lvs.md` → "Power/ground connectivity"). `klt signoff`
   already grades this item on both — an `lvs`-kind check passes only on
   `status == "match"` **and** `power_connectivity.status != "mismatch"`
   (issue #1965) — so a claim resting on `status: match` alone is weaker
   than the tool that grades it. What the check verifies is
   per-standard-cell-instance *pin-to-net* correctness: on every abstracted
   instance, each pin the PDK library declares power/ground must reach the
   net the caller declared (`options.power_connectivity.expected_nets`), or
   the net of the power domain an `options.power_connectivity.domains`
   entry claims it for (issue #8996), or, absent a declaration, the same net
   every other instance's same-named pin reaches; a disagreement renders
   `power.inconsistent_pin_net` / `power.unexpected_pin_net`, a declared
   domain sharing its net with the instances outside it renders
   `power.merged_domains`, and a pin on no net at all renders
   `power.unconnected_pin`. **The check's reach is narrower than "the power
   grid is verified", and a claim must not say otherwise.** A
   `power_connectivity.status` of `"unchecked"` — every `reference.form`
   other than `gate-level-verilog`, an explicit `options.power_connectivity:
   false`, or a layout whose instances declare no PG pins at all — means the
   question was never asked; this item and `klt signoff` both read it as
   "does not apply here", never as "verified", so a fleet policy of "re-run
   LVS, look for `match`" is not by itself power-connectivity evidence
   (#1985). A fourth `unchecked` case existed on the route that document
   itself steers routed digital blocks through — `gate-level-verilog` **on a
   FinFET deck** (issue #4462), where the stub-form pin-to-net check does not
   apply. Since issue #5757 that route no longer stops at `unchecked`: after
   the compare, the verdict is *derived* from the expanded-cell compare —
   `"match"` when the compare matched and a requested supply net
   (`options.supply_nets`, the same allowlist that scopes
   supply-fragmentation findings) is proven on a matched
   `net_correspondence` row, with the `reason` naming the derivation and
   exactly the supplies the compare proved — and stays `"unchecked"` when
   the compare mismatched, the check was opted out, the allowlist is empty
   (`options.supply_nets: []` proves nothing), or no requested supply net
   pairs (a reference whose expanded rails float on internal nets under
   other names proves nothing about the top-level grid) — and, since
   issue #11263, when a cell beneath the reference top holds no device,
   its own or through its sub-calls, and declares a pin that is neither a
   rail pin nor an entry of that allowlist: a hard macro's pins took no
   part in the compare, so the `reason` names each such cell and all of
   its pins instead. A derived
   `"match"` is this item's
   `"match"` for every purpose below, including item 11's requirement. And
   even where it does run it is *not* a geometric rail/grid
   continuity check: whether a rail is an unbroken annulus, and whether the
   grid carries the current, stay `klt ring-check`, `klt power`, and the DRC
   deck's business — see "Power/IR-drop + EM evidence" below for what is and
   is not covered. Warnings-only mismatches must be listed with the claim.
   A second, independent engine's concurring verdict (#343) strengthens this
   from "one toolchain agrees with itself" to a cross-checked result.
   **PDK-runset path (issue #2870, operator ruling of 2026-10-08).** For
   device families the PDK's own open KLayout LVS runset recognises and the
   curated extraction deck does not, a `klt lvs` report with
   `"engine": "klayout-runset"` is accepted evidence for this item, on four
   conditions: (1) the runset is the PDK's own at a pinned revision — `klt
   signoff` checks `provenance.runset.content_hash` against a signoff-side
   allowlist (`signoff_runset.PINNED_RUNSETS`, hash → PDK revision), not against
   a field the block declares, and the runset file named by the report must
   still re-hash to that value; (2) the report is a `klt` envelope with the
   same `--check` re-hash guarantees as a curated-deck report (layout hash,
   reference netlist hash, plus the runset hash); (3) the report names its
   engine, and `klt signoff` carries `engine` and the runset hash distinctly in
   the check detail and the `met` citation; (4) every device is recognised —
   a `device_census` whose per-class layout and reference counts differ
   (compared case-insensitively; issue #6902), a report without the
   reference-source device evidence (`device_census.reference_source`,
   emitted by `klt lvs` since #6902 — a pre-#6902 report fails closed), or a
   source class with too few converted devices after accounting for
   documented runset renames on the affected cards, is a failure
   (`runset_unrecognised_device`), never a warning, even when `status` reads
   `match`. Classes the runset declares with zero instances anywhere are not
   graded — `coverage.declared_not_recognized` is disclosure only (issue
   #6902: no real block instantiates every class a PDK runset declares; the
   2026-10-08 ruling itself — every device recognised, nothing dropped — is
   unchanged). A report from a runset that is not in the allowlist is refused
   `runset_not_pinned`; one whose runset file changed since the run,
   `runset_hash_mismatch`. **This does not change** the default: curated decks
   stay the route wherever they recognise every device in the block, and a
   block may not choose the runset to avoid a curated-deck finding. The
   allowlist (`signoff_runset.PINNED_RUNSETS`, listed by
   `klt signoff --describe-grader` under `pinned_runsets`) holds the SG13G2,
   SG13CMOS5L, gf180mcu and sky130 `*.lvs` runsets as of 2026-11-21.
   **Adding an entry** is a reviewed trust decision, never a copy of a hash
   from a report: fetch the PDK's runset file from its upstream repo at a
   named commit, `sha256` it (the same digest `_provenance.sha256_file`
   records), and add one entry recording `pdk`, `revision`, `repo`, `commit`,
   `path` and `reviewed_by`. The digest covers the top-level runset file only,
   so the `commit` is what fixes the `rule_decks/` it includes. A PDK whose
   runset cannot be fetched or run at a verifiable commit is left unpinned.
5. **Full corner verification vs a ratified spec**
   - *Analog* — PVT corner-matrix simulation results covering every spec
     row at its bound corners, with per-row pass/fail and the binding
     corner recorded. A spec needing several testbenches cites several
     `klt sim` envelopes, optionally naming the rows each covers and
     declaring the full row set; the item is met only when every cited
     envelope passes and every declared row is covered, and rows no
     envelope can express are declared gaps that keep it unmet.
     A row defined by an analytical/linear-model run may instead cite a
     committed `model-run` envelope (same per-row coverage rule: a
     passing measurement with a recognised, non-null `min`/`max` bound;
     `klt` does not execute the model).
   - *Digital* — multi-corner static timing analysis (setup and hold
     across the PVT corner set) plus a bit-exact functional test suite,
     with per-corner and per-test pass/fail recorded. For the full-custom
     sub-case, this item is satisfied instead by PVT corner-matrix SPICE
     simulation covering every spec row (the Analog column's artifact),
     plus an explicit per-corner timing-margin metric measured directly in
     that same sweep — a SPICE-measured analog of STA setup/hold margin,
     e.g. a derived arrival-time-vs-required-time delta recorded per PVT
     point — as the full-custom substitute for the STA requirement above (`klt
     signoff` grades it via a `timing_margin` spec row, see
     [`docs/cli/signoff.md`](cli/signoff.md), "Full-custom digital needs a
     measured timing margin").
     The machine-checkable evidence for the RTL-flow artifacts is a `klt
     sta` JSON report run across the declared corner set (`pdk.corners`,
     `docs/cli/sta.md`) and a `klt functional-verification` JSON report
     (`docs/cli/functional-verification.md`); `klt signoff`'s tier-verdict
     mode recognises both as first-class evidence kinds (#1959), so a
     digital block no longer has to produce a `klt sim` corner sweep it has
     no reason to run. An `sta` citation counts as passing only when every
     corner it reports is `timing_status: "constrained"` with non-negative
     setup and hold slack — the corner set graded is the one the cited run
     itself declared.
   - Both require the spec table itself to be ratified — verdicts against
     a draft spec are provisional by construction.
6. **Statistical claims carry Monte Carlo evidence** — any accuracy,
   offset, or matching spec row is statistical; a corner matrix (or STA
   corner sweep) cannot validate it. This applies to whichever spec rows
   are actually statistical, regardless of block kind — most digital spec
   rows (functional correctness, Fmax, timing closure) are not, and a
   block whose spec has no statistical row must say so explicitly rather
   than omit the item. Where it does apply, MC runs need a recorded seed,
   sample count, a deterministic negative control, and results combined
   with (not instead of) process corners (#344). A `klt yield` JSON report
   — a yield estimate with its confidence interval, sample-size verdict, and
   Cpk/sigma-to-spec against the row's own limits — is the machine-checkable
   evidence for this item (`klt signoff`'s tier-verdict mode grades it the
   same way it grades the deterministic items above). **The campaign's own
   self-report is a grading input, not just a footnote** (issue #2467): a
   cited report whose `sample_size.verdict` is `insufficient` on any
   measurement renders `unmet` with `reason: "undersized_sample"`, and one
   whose declared negative control did not show the seeded degradation
   renders `unmet` with `reason: "negative_control_not_detected"` — the
   report's passing `status` answers only "did every declared `target_yield`
   hold", which a campaign declaring none can never fail. A campaign that
   declared **no** negative control at all is still `met`, but says so:
   `citation.yield_campaign.negative_control` reads `"not_declared"`, since
   `klt yield` itself treats that as a warning rather than a failure and
   whether it is acceptable for a given spec row is the claimant's call. See
   [`cli/signoff.md`](cli/signoff.md)'s "Campaign discipline on item 6".
   **This item's evidence
   verb needs the `yield` extra.** Unlike every other T1 item's
   evidence verb (`drc`, `lvs`, `extract`, `sim`, `pex`, `sta`,
   `functional-verification`, `erc`, `place-and-route`), `klt yield`
   requires the Rust extension `klt-yield-native>=0.2.0,<0.3`. Install it
   with `pip install --upgrade 'klayout-tools[yield]'`. Regenerate evidence
   that relied on count entries or per-corner sigma limits with the 0.1.0
   wheel, which could silently ignore them. A bare
   `pip install klayout-tools` and the git-pinned form do not include it. A
   consumer on another platform (Linux aarch64, Windows, Intel macOS) needs a
   repo checkout with a Rust toolchain; see
   `docs/cli/yield.md`'s "What the extra does and does not reach" callout and
   `docs/releasing-native.md`.
   **When "not applicable" is legitimate** (issue #2865): a block whose
   ratified spec has *no* statistical row passes this item by a recorded
   "not applicable", not by a waiver at grant time and not by inventing a
   statistical claim. That holds only when the spec is ratified, a committed
   statement accounts for every spec row with the reason its row class is
   not statistical (for example "timing rows are corner-bounded by STA at the
   PDK's characterised corners"), and both are bound by content hash so
   editing either invalidates the claim. Any accuracy, offset, matching or
   yield row is statistical by definition: a spec carrying one — or a sigma,
   yield, Cpk or `3σ`-style bound — cannot use the outcome and needs `klt
   yield` evidence for that row. The outcome is available to a digital
   partition only; an analog partition (including the analog half of a
   mixed-signal block) always requires Monte Carlo evidence. `klt signoff`
   reports it as `not_applicable`, never as `met`.
   For a mixed-signal block sharing one ratified spec, `spec_rows."6.digital"`
   scopes this statement and scan to the digital rows. Every spec row must be
   assigned under `6.digital` or `6.analog`. A statistical row assigned to the
   digital partition still prevents this outcome. Analog rows are graded
   independently against their yield evidence.
   **Analog partitions** (issue #4183, operator ruling 2026-10-28): this
   restriction is intentional. Analog performance is inherently statistical
   (offset, mismatch, bias spread), so an analog spec with no statistical row
   is a gap in the spec, not a block with no variation; the grader is not
   relaxed and there is no analog-keyed `not_applicable` form. A
   mixed-signal block's analog partition that uses `not_applicable` renders
   `unmet` with `reason: not_applicable_wrong_partition`, even when the
   statement covers every spec row. It discharges item 6 one of two ways:
   - **Add the missing statistical row(s)** to the block's spec through a
     decision record the operator ratifies, then supply Monte Carlo evidence
     (`klt yield`) for them. Where the PDK has no mismatch models, assumed
     mismatch is acceptable, labelled as such in the evidence.
   - **Declare item 6 a gap** for the analog partition.
   The digital partition of the same block may still use `not_applicable`.
   **Declared gaps keep blocking T1** (issue #5858, operator ruling
   2026-11-17): a settled, hash-justified gap does *not* satisfy the roll-up,
   on any item or partition. `_T1_SATISFIED_STATUSES` is not widened and
   ruling #4183 above is untouched, so `tier: "T1"` still means every
   *applicable* row is evidenced. A gap is not a permanent state: a row that
   cannot be evidenced today is a statement about today's tools and inputs,
   and a request to build what is missing, either a klayout-tools feature or a
   new EDA project. A declared gap therefore names the open issue that would
   close it, and a gap with no such link is a signoff finding. A row that is
   unevidenceable for a reason no tool could ever fix is a different case,
   closer to `not_applicable`, and goes back to the operator rather than being
   declared a gap. The hash-justified declaration and the separate count and
   listing of declared gaps belong to #5599.
   **Several statistical rows, only some evidenced** (issue #2908): item 6
   is a claim about *every* statistical row, so a manifest may declare the
   row set under `spec_rows."6"` and cite one `klt yield` report per row set
   (`rows` on each citation). Item 6 grades `met` only when every declared
   row is covered by a passing citation against a ratified target. A row with
   no citation (`uncovered_rows`), a row declared a `gap` (`declared_gaps` —
   pending work that a named issue should close, never a permanent pass;
   issue #5599 adds a justified form carrying a hash-bound rationale
   artifact and the issue that would close the gap, and an operator ruling
   on #5858, 2026-11-17 settled that a gap keeps blocking T1), or a row
   declared `ratified: false` (`unratified_rows`, evidence against a
   proposed limit is provisional) grades `unmet` / `partial_coverage`, never
   `met`. Without a declaration the item grades as before; a
   `not_applicable` entry contradicts a declared row set and is
   `invalid_evidence`.
7. **Post-layout verification**
   - *Analog* — the spec suite re-run against the netlist extracted from
     the layout, not only the drawn schematic (#252). Parasitic extraction
     has landed (#217, `klt extract --parasitics`); a `klt pex` report's
     `extraction.model` field is the machine-checkable statement of what the
     extracted netlist's lumped-RC model does and does not account for
     (quasi-static, vertical-overlap coupling only, issue #760 — see
     `docs/cli/pex.md` → "Top-level fields"). A `klt pex` JSON report — the
     per-corner, per-spec-row schematic-vs-extracted delta — is the
     machine-checkable evidence for this item, and the *only* evidence `klt
     signoff`'s tier-verdict mode accepts for it: unlike every other item,
     item 7 rejects a passing citation of any other kind, since a clean DRC
     or a pre-layout schematic sim proves nothing about post-layout
     behaviour (#871). `klt pex` (Epic #709, issue #801) is implemented —
     see `docs/cli/pex.md` for its full contract and `docs/cli/signoff.md`'s
     "Item 7 is kind-restricted" section for how `klt signoff` binds to it.
     Epic #709 Phase 1c (#803) is the first end-to-end proof of this item on
     a real analog canary (`blocks/sky130-ota-5t` /
     `examples/design-pipeline/`, see that directory's README "S10 pex delta
     proof" section) — every `delta[]` row is explainable directly from the
     extracted netlist's own added R/C, not merely reported, including the
     (measured, not assumed) no-degradation rows that canary's current
     topology produces. For a block whose core device family only the PDK's
     own LVS runset recognises (the case `klt pex --engine
     klayout-runset` exists for, #6559), the citation must carry parasitics:
     `klt signoff` refuses a `parasitics_carried: false` leg with
     `no_parasitics` (#6606) — the merged route (`klt pex --engine
     klayout-runset --deck <curated>`, which attaches the curated deck's
     parasitics to the runset devices through the measured geometric net
     correspondence of
     `docs/design/runset-pex-net-correspondence.md`) is the runset-engine
     shape that grades. The report's two legs must also be the same devices:
     `klt signoff` refuses a report that says `pass` beside a `model_set`
     `model_mismatch` (#10462) with `model_set_mismatch`, because the
     schematic and extracted netlists instantiated different device models
     and every `delta[]` row compared two circuits, not a parasitic effect.
     #9443 makes `klt pex` report such a run `not_checked` itself; the
     remedy is to re-run it once both legs carry the same models.
   - *Digital* — the functional test suite re-run against the post-route
     gate-level netlist with back-annotated SDF timing, not only the
     pre-layout RTL/gate simulation. The machine-checkable evidence is a
     `klt functional-verification` JSON report from an SDF-annotated run
     (`options.sdf`, `docs/cli/functional-verification.md`) — its
     `environment.sdf` block is `null` on an ordinary zero-delay run and an
     object with `annotated: true` on an annotated one, so the two are never
     mistakable for each other from the JSON alone. `klt signoff` accepts
     exactly that report, or a `klt pex` report (the full-custom sub-case's
     own post-layout artifact), for a digital block's item 7 (#1959); an
     unannotated regression renders `not_post_layout`, and a `klt sta` run —
     even a SPEF-annotated one — is item 5's timing evidence, not this
     item's functional re-simulation, so it renders `wrong_kind`.
   - A `klt pex` citation is only as good as the **device-body bias** of the
     netlist it ran on (#1983). A device body left on an anonymous,
     deck-synthesized net has no DC bias path at all, which makes a
     resimulation of that extracted netlist *physically wrong, not merely
     imprecise* (`docs/cli/extract.md` → "Coverage") — the run converges and
     reports numbers, and those numbers are not comparable to the schematic
     leg they are being diffed against. A `klt pex` report states the
     condition in its own `body_bias` block (`docs/cli/pex.md`), and `klt
     signoff` surfaces it verbatim on this item's citation
     (`citation.body_bias`). **It does not grade on it**: an item-7 citation
     whose `body_bias.status` is `"unbiased"` still renders `met`, because
     the condition is a deck-coverage property some PDKs produce on every
     layout they extract, not a defect this command can adjudicate. So a
     claim citing item 7 must read that field and state whether its
     post-layout numbers were measured on a properly-biased netlist —
     claimant-enforced, exactly like item 3's DRC-coverage disclosure. The
     same discipline applies upstream at item 4: `klt lvs`'s
     `body_verification` block says whether the compare verified the body
     ties at all, and `"unchecked"` (a pre-extracted netlist) is not
     `"verified"`.
    - For a `mixed-signal` block the Analog column's claim is read with the
      digital partition in place: the analog partition's spec suite re-run
      on parasitics extracted with the routed digital partition placed,
      while the digital logic switches. A `klt pex` of the analog cell alone
      does not make that claim. `klt pex --digital-in-place` (#10244) does:
      one enclosing top holding both blocks, a testbench that switches the
      digital inputs, and a report whose `digital_in_place` block states the
      placement, the stimulus and which boundary paths the model covered
      (neither a shared supply or ground path between the blocks nor the
      substrate is modelled) — a declaration with a static check on the
      source cards, not a measurement that the logic toggled.
      `klt signoff` quotes that block on an analog item-7 citation and,
      under the entry's `require_digital_in_place`, grades the coupled
      report `met` and an analog-only one `unmet` /
      `digital_not_in_place`. The entry names the digital cell it expects
      (`digital_in_place_cell`), since `klt pex` accepts any placed cell;
      a report declaring another one, or quoting a source card that never
      switches during the run, is `digital_not_in_place` too, and the
      opt-in is read on a `mixed-signal` block only (#10301). The static
      check does not read the nodes a source drives, so that a named source
      reaches the digital cell remains the claimant's to show.
      A block whose stream does not yet have the
      digital neighbour placed records the shortfall as a declared gap
      beside its `klt pex` citation (a `spec_rows."7"` row in the gap forms
      item 5 uses), and `klt signoff` keeps item 7 `unmet` /
      `partial_coverage`, naming both the cited report and the gap. The
      declaration **records** the missing claim and never satisfies it
      (#9559; see [`docs/cli/signoff.md`](cli/signoff.md)'s "Item 7: a
      declared gap records the claim it cannot make" section).
8. **Characterization report** — one aggregated, current artifact
   summarizing per-spec-row performance across conditions, with the
   evidence record each verdict rests on (#309 tracks the aggregation
   tool). For a digital or mixed-signal digital partition this includes
   Fmax, area, and power across the corner set, not just functional
   pass/fail. Unlike every other T1 item, this one names no specific `klt`
   verb for its evidence, which may be a hand-assembled record (e.g. a
   committed Markdown characterization report) rather than one `klt` verb's
   own JSON output. `klt signoff --attest 8 --inventory FILE` (issue #4311)
   produces the generic envelope mechanically — report present, each spec row
   cited, each cited envelope present and passing its own `--check`, and for a
   digital partition Fmax/area/power bound per corner — and a met citation
   discloses whether the tool produced it; a bare hand-written envelope still
   grades. `klt signoff
   --manifest` grades it via an opt-in **generic evidence envelope**
   (`"kind": "generic"`, issue #1152) — a minimal, hand-rolled JSON wrapper
   asserting `status: "pass"|"fail"` for whatever record backs it. Item 8
   is the only T1 item that accepts a *bare* generic envelope. Items 1, 2,
   9 and 10 accept only the artifact-anchored form (issue #2718), and items
   3–7 and 11 reject the generic kind entirely: see `docs/cli/signoff.md`'s
   "Generic evidence (opt-in, non-`klt`-native)" section for the envelope
   shape. The full opt-in kind -> item mapping (including kinds
   whose scope is currently empty) is published by `klt signoff
   --describe-grader` and the `klt signoff --help` epilog.
9. **Testbenches shipped** — every claimed measurement's testbench
   committed, with a documented cold-start invocation a third party can
   run; pinned PDK revision.
10. **Repo hygiene** — a README stating what the block is, its spec table,
    and how to reproduce every result; a license; CI that at minimum
    keeps the harness and evidence formats valid.
11. **Power delivery (structural)**
    - *Analog* — the `klt erc` supply evidence below, plus an LVS report
      (item 4's own) whose reference actually carried the supply nets, so
      the supplies were part of the compare rather than absent from it:
      every declared supply net appears in that report's
      `net_correspondence` paired to a reference-side net. A SPICE
      reference satisfies this by construction; a signal-only
      `gate-level-verilog` reference does not, which is why the Digital
      column asks for `power_connectivity` instead.
      **That pairing check is not independent of the compare's own verdict**
      (issue #2495), and a claimant should read it as a participation test,
      not as a second opinion. `net_correspondence` lists only the nets the
      comparer *matched*, so for a SPICE reference — which declares its
      supplies by construction — "every declared supply appears paired" is
      implied by any `match` and destroyed by any `mismatch`, including one
      with no bearing on a rail: a restated device parameter or a moved
      signal-net connection collapses the pairing along with everything
      else. This item's LVS half is therefore **gated on item 4 passing**:
      an analog block cannot reach `met` here while its compare is
      mismatched, however complete its `klt erc` supply evidence is, because
      no reading of a mismatched compare can say the supplies took part in
      it. What the report does distinguish is *which half* is missing —
      `klt signoff` renders `lvs_did_not_pass` (not the plain
      `check_failed`) when the ERC supply evidence is complete and
      continuous and only the LVS half is unavailable, naming in
      `detail.power_delivery` the supplies the ERC run did prove. A set
      citing only the `erc` or only the `lvs` part renders
      `power_delivery_parts_missing` (not `wrong_kind`), naming the absent
      part and crediting the supplies a resolved ERC spec proved. Produce
      the ERC supply spec anyway — it is the half that survives an unrelated
      LVS defect, and it is what makes the distinction visible.
      A `klayout-runset` report (item 4's PDK-runset path) can be this LVS
      half under the same pin and re-hash conditions: the engine lists the
      nets its compare paired in `net_correspondence` (issue #2870), so the
      supply-pairing test above reads the same way, with the same
      "participation test, not a second opinion" caveat. An unpinned or
      modified runset renders `runset_not_pinned` / `runset_hash_mismatch`
      here too.
    - *Digital* — the `klt erc` supply evidence below, plus the routed
      artifact having actually been produced with a power grid, plus item
      4's power/ground verdict having actually run. Concretely: the `klt
      place-and-route` response's `power.pdn` is `true` with a
      `power.tapcell_master` named (`docs/cli/place-and-route.md` → "Power
      delivery") — or, for a library documented tapless (`sg13g2_stdcell`),
      `power.tapless: true` with the master `null`, which the citation
      records (a null master without `tapless` is `no_tapcell_master`, not
      `no_pdn`) — every `power.straps[].layer` is covered by the cited
      `klt erc` spec's own stackup, and that same LVS report's
      `power_connectivity.status` is `"match"` — `"unchecked"` does **not**
      satisfy this item, unlike item 4 itself, where it means "the question
      does not apply here". On the FinFET `gate-level-verilog` route the
      `"match"` is the verdict derived from the expanded-cell compare
      (issue #5757; the compare matched, a requested supply net —
      `options.supply_nets` — paired in `net_correspondence`, and no
      device-less cell beneath the reference top declares a pin the
      compare could not grade, issue #11263) — it
      satisfies this item exactly as a
      stub-form `"match"` does, and the report's own `reason` says which
      form it took. For a hand-captured full-custom digital
      partition (no RTL, no synthesis, no P&R — see "Full-custom digital
      sub-case" above), this item is satisfied instead by the Analog
      column's artifacts, exactly as items 1, 2, and 5 are: there is no
      `klt place-and-route` response to cite, and the hand-drawn block's
      SPICE-reference LVS already carries its supplies. A block that a
      standalone OpenROAD script routed need not re-route to obtain the
      response: `klt place-and-route --from-def <routed.def> --gds
      <committed.gds> --erc-spec <supply-spec>` measures the same PDN facts from the committed
      routing (`power.pdn`, the placed `tapcell_master` or `tapless`, the
      strap layers) and checks the DEF against that GDS. Each credited
      supply needs a drawn strap beyond the via pads, joined through a drawn
      via cut to the grid in the committed stream, on the conductor the
      `--erc-spec` labels name for that supply.
      That response satisfies the Digital column only when `klt signoff` can tie
      it to the layout the other citations checked — the GDS it was compared
      against must be the stream the ERC and LVS reports hashed — so a DEF
      paired with an unrelated or differently routed GDS, or an ERC/LVS
      citation for another stream or top cell, leaves the item unmet
      (`def_gds_mismatch`), as does a declared supply with no measured grid
      (`no_pdn`; see
      `docs/cli/place-and-route.md` → "T1 item-11 evidence from a committed
      routed DEF").
    - Both columns rest on the same `klt erc` **supply spec** run
      (`docs/cli/erc.md`): a spec declaring every supply as a `nets[]`
      entry with `"kind": "supply"`, a stackup covering the layers the
      supply is routed on, and the `ties[]` declarations for the
      well/substrate taps. Every declared supply must resolve to exactly
      **one** electrical island — or, when the entry declares
      `nets[].islands` (issue #2400), to exactly that declared count of
      deliberately separate domains, so a legitimately multi-domain
      supply (one library PG pin name on independent islands) can satisfy
      this item instead of being unreachable by construction — with no
      `erc.unconnected_net` and no
      `erc.supply_short` naming it. A spec whose supplies include a
      **deliberate tie between two names** (a sub-block port name and the
      assembly's name for one node) declares it with
      `nets[].same_net_as` (issue #2463): the tie then grades as a pass
      instead of a permanent `erc.supply_short`, and its *absence* —
      `erc.expected_short_missing` naming a declared supply — blocks this
      item in the short's place, so declaring the tie converts a false
      blocking finding into a real check rather than into no evidence.
      **Supplies that share a substrate body are graded too** (issue
      #5346): an `erc.supply_short` with `via: "substrate"` blocks this item
      like a metal one, and a cited run that *disclosed* the substrate path
      undecidable (`erc_coverage.inapplicable[erc.supply_short]`, reason
      `substrate_isolation_undecidable`) is `unmet` with the same-named
      reason and its `missing` list in `detail.power_delivery`; only an
      evaluated-clean run (`erc.supply_short.substrate` in `checked`) is
      `met`.
      **The severed-rail half of "exactly one island" is gradeable too,
      where the spec declares the roles a supply owns** (issue #2524).
      `erc.unconnected_net` counts islands *carrying the declared label*,
      so a single-label supply rail severed into a labelled piece and an
      unlabelled orphan grades clean (`docs/cli/erc.md` →
      "`erc.unconnected_net` counts labelled islands, not conductor
      islands") — the ordinary shape for hand-built or generated analog,
      where the label names a port rather than annotating every rail
      segment. Before this rule existed, a met item 11 on such a block
      rested on a negative the evidence could not actually state. A supply
      that declares `nets[].roles` (issue #2510) turns the measurement on,
      and conductor on those owned roles reachable from no label is
      `erc.unlabelled_conductor`, which blocks this item under the same
      declared-name filter `erc.unconnected_net` uses. The **negative** is
      what a met item now carries: `power_delivery.supply_unlabelled_islands`
      names each declared supply that owns its roles and that net's
      `nets[].unlabelled_islands` — all `0` for a met item — so a grader can
      see the clean verdict was measured over the whole conductor, not only
      over what carried a label. It is `{}` for a cited run whose supplies
      declared no `roles` (and for every pre-#2510 envelope): the honest
      "not measured", never a fabricated zero, so "checked, and it is zero"
      stays distinguishable from "nobody asked". **Declaring `nets[].roles`
      is therefore optional but strictly better evidence** — and where an
      owned role legitimately carries unlabelled fill or a floating shield,
      `nets[].unlabelled_allowed_boxes` declares that away with the carve-out
      echoed in `provenance.net_exclusions`, rather than forcing the role to
      be left unowned and the severed-rail question unasked.
      The run must also report zero
      `erc.missing_tie`, from a tie the run actually *checked*: a `ties[]`
      entry `klt erc` reports as degenerate (`erc_coverage.skipped[]`,
      reason `degenerate_tap_declaration`, issue #2199,
      `degenerate_well_assertion`, issue #2255,
      `degenerate_well_selection`, issue #2339, `empty_well_region`,
      issue #2377 — a drawn `well_layer` with no geometry at all in the
      stream — or `degenerate_connect_target`, issue #7419 — a
      through-less tie whose `connect_to` role touches none of its tap
      sites, so it cannot pass by construction) returns zero for a
      reason that has nothing to do with taps, and renders
      `supply_spec_incomplete` rather than a met item — the same rule that
      already rejects a spec declaring no `ties[]` at all. **A stream with
      no distinguishing implant/marker layer at all** — common for
      generated/full-custom analog whose implants are derived downstream,
      see `docs/cli/erc.md`'s #2199 section — can still declare a checked
      tie via `ties[].tap_boxes` (issue #2234): a caller-asserted list of
      tap-geometry boxes, graded under its own
      `erc_coverage.checked_by_assertion` classification and held to the
      same degenerate/falsifiability test as every other narrowing form.
      **A block sitting in a native substrate** — NMOS-in-bulk, with no
      *drawn* well/tub layer anywhere in the stream — can likewise declare
      its substrate tie with `ties[].well_layer: null` +
      `ties[].well_boxes` (issue #2255), asserting the substrate region
      rather than naming one. Before that, one half of this item was
      unreachable by construction for such a block: `well_layer` required
      drawn geometry, and a `ties_disclosure` describes only *undeclared*
      work, so a design that declared its n-well tie could not even
      disclose the missing substrate half. It reaches **met** on the same
      terms as a drawn-well tie, because the assertion is falsifiable and
      `klt erc` falsifies it where it can: each asserted polygon must
      independently hold a tap that reaches the declared net, and an
      asserted region indistinguishable from the whole top-cell extent is
      skipped as `degenerate_well_assertion` (which this item already
      refuses to read as a clean missing-tie verdict, via the same gate
      that catches a degenerate tap). What a grader gains is the
      provenance, not a weaker bar: a met citation's
      `power_delivery.ties_checked_by_well_assertion` names which ties
      rested on the caller's word about the well side, beside
      `ties_checked_by_assertion`, which names those whose tap region or
      net did (`ties[].tap_boxes`, issue #2234, or `ties[].anchor`, issue
      #9067) — two distinct claims, reported distinctly, so "the well
      itself was the caller's word" never hides inside "a tap box or a net
      was asserted".
      **A block whose one drawn tub layer carries two differently-biased
      well classes** — device-body wells on one rail beside a vertical
      bipolar's base tub on the other, ordinary for a bandgap/bias block on
      any PDK with a single n-tub layer — reaches **met** by declaring each
      class as its own `ties[]` entry, scoped by
      `ties[].well_requires`/`well_excludes` (issue #2339). Before that,
      this item was unreachable by construction for such a block in the
      opposite way to the native-substrate case: each entry graded *every*
      shape of the shared `well_layer` against its own single `net`, so
      whichever class was not declared reported a false `erc.missing_tie`
      — the layout demonstrably correct, no single report able to say so,
      and `supply_spec_disclosed_tool_limitation` (unmet) the best a
      careful spec could reach. A selection narrows *drawn* geometry, so it
      earns no assertion list and no weaker bar: it is graded as an
      ordinary geometrically-derived pass, and a declared selection that
      kept every shape of the layer or none of them is skipped as
      `degenerate_well_selection` — caught by the same gate, which matches
      on the `erc.missing_tie:` work-identity prefix rather than on the
      reason token.
      **…and when no drawn layer separates those two classes** — a PDK with
      a single n-tub layer and no per-class marker, ordinary in analog bias,
      charge-pump and level-shifter circuits — the selection above has
      nothing to name, and every route (one unselected entry, a selection
      built from a layer present in both classes or in neither, or
      `well_boxes` beside a drawn well) ended in a false finding or skipped
      work. Such a block reaches **met** by scoping each class with
      `ties[].well_requires_boxes`/`well_excludes_boxes` (issue #2540): the
      same selection, expressed in literal micrometre boxes instead of a
      marker layer — the well-side counterpart of `tap_boxes`. The well is
      still drawn and still measured, and each selected shape is still
      independently graded, so the bar is unchanged: the same
      `degenerate_well_selection` skip catches a box selection that kept
      every shape of the layer or none of them. What differs from the
      marker form is the provenance, and it is stated: because *which
      shapes belong to this entry* rests on the caller's word, the tie is
      named in the met citation's
      `power_delivery.ties_checked_by_well_assertion` beside the
      native-substrate form. That list therefore answers one question —
      "did the well side of this verdict rest on the caller's word?" — with
      a marker-layer selection (the stream draws its own partition) staying
      out of it.
      When a stream genuinely cannot express a tap at all, a top-level
      `ties_disclosure` declares that explicitly; the item still renders
      `supply_spec_disclosed_unexpressible` rather than a met item — a
      disclosure proves nothing about the tap's actual connectivity — but
      that reason is distinguishable from a spec that omitted `ties[]`
      without ever considering the question. **A second obstacle is
      disclosable the same way** (issue #2247): `ties_disclosure.kind:
      "tool_limitation"` says the tap *is* expressible, but the `klt` build
      this evidence had to be produced on cannot grade a declared tie
      safely — the reported instance being issue #2169, where a declared
      tie on an affected build joins the well/tap regions into the primary
      connectivity graph and reports a false `erc.supply_short` on any
      routed design. The item renders
      `supply_spec_disclosed_tool_limitation`: a third reason, still
      **unmet** on the same principle (a disclosure is the caller's word
      about their toolchain, never a computed `erc.missing_tie` result),
      but kept distinct because the remedy differs — re-run against a
      build whose tie extraction is isolated and declare the tie, rather
      than go looking for a tap that is already drawn. The report's own
      `provenance.klt_version` is what a grader checks to see whether a
      disclosed tool limitation applies to the run in front of them.
      So the three zero-`ties[]` states this item can render are
      mechanically distinguishable: `supply_spec_incomplete` (nobody asked
      the question), `supply_spec_disclosed_unexpressible` (no tap to
      name), and `supply_spec_disclosed_tool_limitation` (a tap, and a
      build that cannot be trusted to grade it).
      **A disclosure now reaches a partial declaration too** (issue #2541).
      All three states above describe a spec declaring *zero* ties, because
      the disclosure's reason token was recorded only against the
      entirely-undeclared `erc.missing_tie` work — so a spec that declared
      the one well class it could express and honestly could not express
      the other produced an `erc_coverage` byte-identical to one that
      declared the same tie and never considered the second class, and
      declaring real, checkable work made the record *less* machine-readable
      than declaring nothing. `ties_disclosure.undeclared_classes` names
      those classes, and `klt erc` records one
      `erc.missing_tie:["<class>"]` **inapplicable** entry per name carrying
      the same disclosed reason token. The declared class is graded
      exactly as before — a partial declaration is not downgraded, and its
      checked tie still carries this item on its own terms — and the
      disclosed class is still the caller's word, so it establishes
      nothing; what it establishes is *legibility*, which is the whole
      point of the disclosure vocabulary.
      **An asserted substrate region must be re-measured, not trusted**
      (issue #2427): when a cited tie rests on `well_boxes`, quote that
      tie's `erc_coverage.well_assertion_coverage` entry
      (`uncovered_tap_area_um2` / `uncovered_tap_fraction`). Zero
      `erc.missing_tie` covers only what the assertion covers; tap geometry
      outside it was never examined, and a non-zero uncovered fraction means
      the assertion no longer spans the drawn device contacts. Both figures
      are over the substrate side of the `tap_layer` — the geometry outside
      every drawn well a sibling tie declares (issue #9344) — so a block
      with a drawn n-well beside its asserted substrate carries none of the
      well-side diffusion in either number. Reporting
      only — `klt signoff` does not grade it.
      **The spec's own coverage of the layout must be disclosed, not
      assumed** (issue #2389), on the same principle item 3 applies to a
      DRC deck's rule-free layers: `klt erc` scopes its connectivity model
      down to the layers the cited spec declares, so a clean supply read is
      only as wide as that declaration, and a spec is a committed artifact
      graded against a layout that gets re-routed under it. The report
      states its own gap — quote
      `erc_coverage.layers_in_stream_without_declaration` (the layers this
      stream draws that the spec declares nowhere) from the cited envelope,
      alongside `provenance.deck`, which says whether that list was narrowed
      to a curated deck's routing stack or is the unfiltered drawn-layer
      list. A claim that leaves a non-empty
      `layers_in_stream_without_declaration` unstated has not satisfied this
      item however clean `erc_status` is: a rail that *moved* onto an
      undeclared level reports loudly as extra `erc.unconnected_net`
      islands, but one that merely *gained* routing there while staying
      connected through the declared stack reports clean from a model
      narrower than the layout. **This disclosure is claimant-enforced, not
      tool-enforced**, exactly as item 3's is: `klt signoff` grades this
      item on the rules below, and a spec with undeclared drawn layers
      grades the same as a fully-declaring one — the field is reported so
      the claimant can quote it, not so the tool can refuse on it.
      Those are the
      rules this item grades, not the
      report's overall `status`: an antenna verdict or a floating-gate
      finding is a real defect, but it is not this item's subject and does
      not block it (#1994). IR-drop and EM (`klt power`) stay deliberately
      **outside** this item — see "Power/IR-drop + EM evidence" below. This
      item is the *structural* question ("is the supply connected to what it
      powers"), not the *analysis* question ("how far does it droop, and
      does any segment exceed its EM limit"). **Caveat (issue #2180)**:
      `erc.unconnected_net` can be a false positive for a declared supply
      whose real continuity in silicon runs through diffusion/well material
      outside the declared `stackup` — see `docs/cli/erc.md`'s "Known
      false-positive: diffusion/well continuity is not modeled" section. A
      grader who sees a multi-island `erc.unconnected_net` finding on a
      guard-ring/well-tap-strapped supply should not treat it as a confirmed
      power-delivery defect on its own — cross-check against an
      independent, device-aware LVS run first (and confirm that LVS deck's
      own connectivity setup does not join nets by label alone, e.g. via a
      bare `connect_implicit('*')` rule, before trusting a "match" verdict
      as that independent check). **Caveat (issue #2183)**: the mirror-image
      false positive applies to `erc.supply_short`. `klt erc` traces
      conductor geometry with no device recognition, so a drawn device body
      on a declared role — a poly resistor, a poly fuse, a MiM/MOM
      capacitor plate — reads as a wire. A block that deliberately spans
      its two supplies through such a device (a power-on-reset divider, a
      brown-out detector, a supply-referenced bias string) therefore
      reports an `erc.supply_short` that is an artifact of the declaration,
      not a power-delivery defect. **Declare those bodies in the spec's
      `devices[]` array** — see `docs/cli/erc.md`'s "Device bodies are not
      wires" section — and the item becomes gradeable for such a block. A
      grader seeing an `erc.supply_short` on a supply-sensing analog block
      should check the cited report's `provenance.devices` (empty, or
      missing the bodies on the conducting path) before reading the finding
      as a real short. **`--deck` (issue #2204) removes the need for
      hand-declaration for a device a curated extraction deck already knows
      about**: running the same supply-spec check with `--deck <name>`
      (e.g. `gf180mcu`/`sky130`) auto-carves out every deck-recognised
      `ResistorDevice`/`CapacitorDevice` body whose conducting-body layer
      matches a declared `stackup`/`vias` role, echoed in
      `provenance.devices` exactly as a hand-declared entry is (plus
      `source: "deck"`) — see `docs/cli/erc.md`'s "Deck-driven
      device-marker auto-detection". A run without `--deck`, or whose
      device is not yet covered by any curated deck's `resistors`/
      `capacitors` tables, still needs the explicit `devices[]` declaration
      above; a grader should check `provenance.deck` alongside
      `provenance.devices` before treating a clean `erc.supply_short` read
      as covered by auto-detection rather than a hand-declaration that
      happens to be present.
    - **Port accessibility — PROVISIONAL, not yet in force** (issue #2839;
      operator ruling 2AMLogic/product#134, amendment text drafted in
      2AMLogic/product PR #168 and awaiting the two-key ratification). Every
      supply the cited `klt erc` spec declares must be published as an
      **edge-accessible boundary port** and named in a **machine-readable
      abstract**: (1) a `klt socket-check` envelope whose `power_ports`
      facts show, for each declared supply, a `POWER`/`GROUND` pin of that
      name with drawn conductor under its label lying within the edge band
      of a counted outline edge with a clear approach channel (no other
      conductor on its layer between it and the edge), on an allowed layer;
      and (2) a `klt lef-abstract` envelope whose LEF carries a `PIN` of the
      same name with `USE POWER`/`USE GROUND` matching the port, a drawn
      `PORT` on the same layer touching the port, and a `SIZE` equal to the
      outline. Parameters, with their provisional defaults, are set per
      block in the `klt signoff` manifest's `power_ports` object: the edge
      band (`edge_band_um`, default `0` — the port must touch the outline;
      the draft proposes one minimum metal pitch), the counted edges (all
      four), and the allowed layers (default: any layer that resolves to a
      LEF routing layer, the draft's recommendation). Until ratification
      `klt signoff` grades this clause only for a block that opts in
      (`power_ports.required: true`, or port evidence cited in item 11's
      list), after the ERC/LVS rules above are proven, rendering
      `power_port_unproven`, `no_edge_power_port`,
      `power_port_interior_only`, `power_port_layer_disallowed`,
      `lef_power_pin_missing` or `lef_power_pin_mismatch` when it fails —
      see `docs/cli/signoff.md` → "Item 11 port accessibility". Not graded
      yet: one port per declared island of a multi-island supply.

## Power/IR-drop + EM evidence (not yet a T1 item)

**Power delivery asks two questions, and only one of them is deferred
here.** There is an *analysis* question — how far does the supply droop
under load, and does any segment exceed its EM current-density limit — and a
*structural* question — is the supply actually connected to what it powers.
This section defers the analysis question only. An earlier revision of it
called power-grid evidence "orthogonal to the DRC/LVS/corner/Monte-Carlo/
post-layout checklist"; that was true of the analysis question and wrong
about the structural one, which is item 11's own subject matter (and, for
per-cell-instance pin-to-net correctness, item 4's — `power_connectivity`,
issues #1952/#1965). Read nothing in this section as deferring the
structural question.

`klt power` (Epic #712, issues #844/#845/#846 —
[`docs/cli/power.md`](cli/power.md)) reports a routed design's static
IR-drop map (`worst_case_droop_mv`) and a per-net electromigration (EM)
current-density verdict (`em_verdict`). **No T1 item above sets an IR-drop
or EM bound**, and extending the itemized T1 list to add one is a separate,
larger decision this doc does not make yet. Note that no new item is needed
for a block whose *own ratified spec* carries a droop or current-density
row: item 5 ("every spec row, per-row pass/fail") already makes such a row
binding through machinery that exists — the same mechanism the
"Area-efficiency spec convention" section below relies on.

**What the structural question is covered by, and how that changed.** Item
4's `power_connectivity` covers per-cell-instance pin-to-net correctness, and
only for a `gate-level-verilog` compare (see item 4 for its exact reach and
for what `"unchecked"` does and does not mean). It does not cover geometric
rail/grid continuity, and on its own it never required a power grid to exist
at all: a routed digital block with zero straps and zero PDN vias was caught
only to the extent that verdict caught it — which is not at all when it is
`"unchecked"`, and never on the grounds of the missing grid itself. Whether
the checklist should gain an item requiring a connected power delivery
network was a live question this doc deliberately did not settle, because
adding one changes `t1_item_count` and therefore what every existing T1
claim means, which made it an operator decision rather than a tooling one
(#1982). **That decision was taken — approved 2026-09-17 (#2025) — and is
item 11 above.** The structural question is now graded directly, per block
kind, from a `klt erc` supply-spec run (plus, for an RTL-flow digital block,
the `klt place-and-route` response's own `power` block and item 4's
`power_connectivity` verdict). Item 4 continues to mean exactly what it
always meant; item 11 is what a claim's "the supply reaches what it powers"
statement now rests on.

`klt signoff` (issue #1321, Phase 2 of epic #712) recognises a `klt power`
JSON envelope as a `"power"`-kind check **in envelope-aggregation mode
only** (`klt signoff drc.json ... power.json`) — passing on
`em_verdict.status: "pass"` — so a `klt power` run at least counts toward a
signoff bundle's own pass/fail verdict even though it satisfies no T1
checklist item yet. `--manifest`/`--fleet` tier-verdict mode does not accept
a `"power"`-kind citation for any item (including item 8): see
[`docs/cli/signoff.md`](cli/signoff.md)'s "No T1 item accepts `power`
evidence" section.

## Area-efficiency spec convention (AREA-EFF)

An absolute area bound alone cannot tell **area a block needs** from **area
a block wastes** — a block can pass every T1 item while sprawling (the
premise `klt economy`, issue #1012, was built on: agent-produced layouts
are correct-but-sprawling by default, and area is unit cost). This section
defines a second, companion spec row that answers the efficiency question
an `Area` row cannot, so a decision to loosen an area bound can turn on
*whether the area is well spent*, not only on how much of it there is.

### Two spec rows per block

- **`Area`** — absolute bbox area ≤ X mm². Ratified, customer-facing,
  revisable through the normal DR process. This is the row canary READMEs
  already carry (see "Where a ratified spec lives" below).
- **`Area-Eff`** — layout efficiency: a small composite metric backed
  entirely by fields `klt economy` (issue #1012, `docs/cli/economy.md`)
  already reports, checked in one command via `klt economy`'s
  `--area-eff-*` flags (`docs/cli/economy.md`'s "AREA-EFF bounds-check
  block" section documents the exact request/response shape):
  - **Hard bounds on unambiguous waste** — no analog-legitimacy defense
    (guard ring, matching symmetry, isolation spacing) applies to any of
    these:
    - `dead_margins_um` (`--area-eff-max-dead-margin-um`) — a per-edge cap
      on empty bands at the block's own bbox edges.
    - `bbox_tightness` (`--area-eff-require-bbox-tightness`) — must equal
      `1.0`: the bbox must not extend past the drawn content at all.
    - `largest_empty_regions` (`--area-eff-max-empty-region-fraction`) — no
      single disjoint empty region above a set fraction of the bbox area.
  - **Calibrated bound**: `utilization` (`--area-eff-min-utilization`) ≥ a
    per-block-kind floor. Unlike the checks above, this one is *not* a
    fixed rule for every block — see "Hard bounds vs. a calibrated bound"
    below.
  - **Where a comparable design exists**: `klt economy`'s existing
    `--reference-area-um2` ratio (a general area comparison, not
    AREA-EFF-specific) can additionally be cited against a hand-designed
    reference.
  - **Judgment layer**: an `economy-review` skill
    (`.claude/skills/economy-review/SKILL.md`) verdict of `pass` — the
    rubric distinguishes guard rings / matching symmetry / isolation
    spacing from genuine waste, the reason the metrics above can't stand
    alone as automatic gates.

### Hard bounds vs. a calibrated bound

**Goodhart cuts both ways here.** A utilization floor alone pressures
cramming, which trades against matching and DRC margin — the opposite
failure from sprawl. That is why only the unambiguous-waste metrics
(`dead_margins_um`, `bbox_tightness`, `largest_empty_regions`) get hard,
one-size-fits-every-block bounds, while `utilization` gets a calibrated,
block-kind-dependent floor with the `economy-review` skill's rubric
verdict as the judgment layer that catches what a bare number can't (a
floorplan that is tight everywhere but shaped wrong, or legitimately
sparse for a documented reason).

Per-block-kind utilization floors are seeded from the `economy-review`
skill's own rubric table (`.claude/skills/economy-review/SKILL.md`,
calibrated against two real canaries — see "Calibration evidence" below),
not invented here. Only the digital row carries a named hard floor today;
the analog/mixed-signal rows carry a typical range (and, for matched
pairs, a soft "flag, not automatic fail" threshold) rather than a single
number, precisely because a wrong floor there is the cramming-vs-matching
Goodhart failure this section exists to avoid — an `Area-Eff` row for one
of those kinds should set `--area-eff-min-utilization` from the *typical
range's own low end* only when the block's own evidence (an `economy-review`
verdict, or prior fab data) supports it, not by default:

| Block kind | `--area-eff-min-utilization` | Typical range |
|---|---|---|
| Digital standard-cell rows | 0.70 (named floor) | ≥ 0.85 typical |
| Analog matched pairs / current mirrors | no named floor — below ~0.25 is a flag, not an automatic fail | 0.35–0.55 typical |
| Analog isolation-heavy (bandgap, LDO, references) | no named floor | 0.30–0.50 typical |
| Mixed-signal top-level integration | no named floor | 0.40–0.65 typical |

A ratified `Area`-row budget always overrides these ranges when one exists
— they are a starting point for setting an `Area-Eff` row's own bound, not
a substitute for one. Do not restate the derivation of any of these ranges
here; the `economy-review` skill's `SKILL.md` is their source of truth and
this table only mirrors it for convenience at the point an `Area-Eff` row
is being drafted.

### Calibration evidence

The floors above were cross-checked against real `klt economy` output
(issue #1086), not only the placeholder script that originally seeded
`SKILL.md`'s table:

- `blocks/sky130_fd_sc_hd__buf_4` (digital standard cell, known-tight):
  `klt economy` reports `utilization: 0.9397`, `dead_margins_um` all zero,
  `bbox_tightness: 1.0` — comfortably clears the 0.70 digital floor and
  every hard bound. See `evidence/economy-review/sky130_fd_sc_hd__buf_4/`.
- `blocks/sky130-bandgap` (analog, isolation-heavy, known-loose — its own
  `NOTE.md` documents the area budget was relaxed to fit the drawn layout):
  `klt economy` reports `utilization: 0.3805` (inside the 0.30–0.50
  isolation-heavy range on its own) but `dead_margins_um` of ~41 um on both
  left and right edges — exactly the case an `Area-Eff` row's hard bounds
  exist for: utilization alone would not flag this block, but an
  unambiguous-waste bound does. See
  `evidence/economy-review/sky130-bandgap/`.

Both records' `klt economy` numbers matched the placeholder script's
numbers that originally seeded `SKILL.md`'s table (to full float
precision, same input content hash) — the floors above did not need
revision, only confirmation against the shipped tool.

### Where a ratified spec lives

There is no in-repo JSON/table schema this repo owns for spec rows —
ratified specs live in each block's own canary repo README under a
`## Target specification (...)` heading, parsed by
`scripts/ingest-canary.py`'s `parse_spec_summary()` into
`spec_summary.rows[]` (keyed by slugified column headers —
`parameter`/`target`/`stretch`/`corner_binding` for the two current
canaries, not hardcoded so a future canary can add/drop columns) plus a
`status_note` from the heading's parenthetical (e.g. `"RATIFIED
2026-07-31, see issue #1 and #35"`).

The existing row-name convention is `Area` (not `AREA`) — an `Area-Eff` row
follows the same casing for consistency. `parse_spec_summary()` reads
column headers verbatim and does not match `parameter` cell values against
a fixed enum, so an `Area-Eff` row parses with no code change.

### How this binds

Once an `Area-Eff` row is in a block's ratified spec, T1 checklist item 5
above ("full corner verification vs a ratified spec — every spec row, per-
row pass/fail") makes it binding through machinery that already exists —
**no change to the T1 checklist or the tier ladder is needed.** The
`economy-review` skill's stance is unchanged by this: it "renders opinions,
nothing here blocks a merge by itself" — `Area-Eff` binds through a block's
*ratified spec*, not through a new lifecycle gate.

### Relationship to matching-and-floorplanning.md

`docs/design/matching-and-floorplanning.md`'s "Relationship to the #1013
layout-economy rubric" section already derives the numeric relationship
between Pelgrom-law matching requirements and legitimate matching-driven
area — that derivation is not repeated here. This section only names the
spec-row convention and the CLI mechanism that checks it; the sizing-time
question of *how much* area a specific matched structure legitimately
needs stays owned by that document.

## Provenance hygiene in evidence records

Every item above rests on committed artifacts, and T1 item 9 ("pinned PDK
revision") and the staleness rule below both push a harness to record *what
environment produced this result*. That recording is permanent and public:
evidence records are append-only by construction, and a record id embeds the
commit SHA it was taken at — so a record cannot be rewritten later without
destroying the verifiability that is the reason the evidence is published at
all. Whatever a harness writes into a record, it writes forever.

**The rule: an evidence record identifies the environment, never the
author or the machine.** Concretely:

- **Repo-relative paths only.** A path inside the block repo is recorded
  relative to the repo root. A path *outside* it — a PDK install, a scratch
  directory, a home directory — is recorded as being outside, and its
  absolute location is not recorded at all. An external input is pinned by
  **identity**, not location: the PDK name/version and the deck
  `content_hash` the shared `provenance` block already carries
  (`docs/json-contract.md`) reproduce a run; where the PDK happens to sit on
  one machine reproduces nothing.
- **A stable pseudonymous host id, not a hostname.** Correlating two records
  to the same machine is legitimately useful ("both failures came from one
  host"); naming that machine is not. Record `host-<8hex>` — a salted hash of
  the hostname, the same opaque-id shape the fleet's own lease records use.
- **No login/author field.** Git already records authorship, once, where a
  reader expects to find it. A record that repeats it is adding a second,
  unrevocable copy of an identifier to a public artifact for no evidentiary
  gain.

This is not hypothetical hygiene. A 2026-08 disclosure read-audit of the
public canary repos found ~3,937 committed evidence records carrying all
three — an absolute `/Users/<author>/…` PDK path, the dispatch host's name,
and the author's login — written **by design** by each canary's own harness,
so the count grew with every simulation run.

**The reference implementation is `klt env-provenance`**
([`docs/cli/env-provenance.md`](cli/env-provenance.md)): `emit` produces
exactly this shape, and its Python module
(`klayout_tools.env_provenance`) is importable, so a harness calls it instead
of collecting host/path metadata itself. It **refuses to emit** a payload
carrying a local identifier rather than minting a record that leaks one, and
its `scan` subcommand reports home-directory-shaped absolute paths in files
that already exist, so a regression is caught while it is still a diff.

**Records that already leak are not rewritten.** Rewriting them would break
every record id and every citation resting on it — a strictly worse outcome
than the disclosure. The rule binds the writer, from now on.

## Verification rules

- **Staleness is failure.** Every report is checked against current source
  revisions/hashes before it counts. Provenance blocks in klt JSON output
  (#335) exist for this. `klt signoff --manifest` applies the rule in two
  steps, and discloses how far it got: the manifest's pinned `content_hash`
  is *gated* against the cited envelope's self-reported
  `provenance.input.content_hash` (a mismatch renders the item `unmet`),
  and that self-report is then checked against the **artifact itself** by
  re-hashing the input the envelope names — reported per citation as
  `input_verified: true | false | null` (issue #2196). For a report that
  re-hashes the layout it ran on — a `klt drc`, `lvs`, `extract` or `erc`
  report, on every item that accepts it (items 2, 3, 4 and 11) — that answer
  is graded (issues #9705, #10181, #10212): a layout that no longer matches
  (`false`) renders the item `unmet` with `stale_evidence`, the
  stale-evidence case this rule names, while `true` and `null` keep the
  grade. The digital-flow reports are graded the same way (issue #10460), on
  items 5 and 7: a `klt sta` report whose DEF or netlist changed, and a `klt
  functional-verification` report one of whose recorded sources changed. For
  every other kind it is disclosure only. A `null` there means the
  freshness claim was only ever compared to another claim: two statements
  about a revision, neither of which is the revision. Committing evidence
  beside the artifact it names (so the path resolves from the repo) is what
  turns that `null` into a real check.
- **Coverage honesty.** A verdict's blind spots (deck holes, warning-level
  mismatches, uncombined evidence legs) are part of the claim and travel
  with it.
- **No claim without a testbench.** A spec row with no runnable bench
  checking it is unaddressed, whatever the prose says.
- **Downgrades are automatic.** Evidence going stale (design change without
  re-run) drops the block below the tier until re-established.

The `design-signoff` skill (`.claude/skills/design-signoff/`) turns this
checklist into a per-repo qualification report.
