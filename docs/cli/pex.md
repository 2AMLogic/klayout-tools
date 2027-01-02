# `klt pex`

Extract a lumped-RC **parasitic-annotated** netlist from a routed layout,
re-run one or more schematic testbenches against it per corner, and report a
**per-corner, per-spec-row schematic-vs-extracted delta** — a measured,
explainable degradation on every spec row, not a bare "post-layout OK".
Phase 1a of [Epic #709](https://github.com/2AMLogic/klayout-tools/issues/709)
("PEX-aware post-layout sim flow for klt").

```
klt pex <layout> <testbench>... --deck sky130|gf180mcu|sg13g2 [-o|--output <netlist.spice>] [--top <cell>]... [--pdk <variant>] [--pdk-root <root>] [--outdir <dir>] [--backend <backend>] [--max-units-per-job <n>] [--max-concurrent-jobs <n>] [--hosts <n>] [--resume] [--wait-for-capacity <seconds>] [--submit-only | --attach <pex-submit.json>] [--envelope-out <envelope.json>] [--deck-option <key>=<value>]... [--pins <a,b,...>] [--rename-declared-pins] [--tie-declared-pins] [--top-cell-pins] [--def-pins <routed.def>] [--pin-source-cells <cell>[,<cell>...]] [--label-layer <role>=<layer>/<datatype>]... [--device-model <class>=<subckt>]... [--tie-net <extracted-net>=<schematic-net>]... [--critical-net <net>]... [--critical-net-pattern <glob>]... [--critical-net-all] [--critical-net-exclude <glob>]... [--distributed-rc] [--resistance-graph [--resistance-graph-r-cut <ohms>] [--resistance-network] [--resistance-graph-max-terminals <n>] [--resistance-graph-max-cells <n>] [--resistance-graph-max-nodes <n>] [--resistance-graph-max-edges <n>] [--resistance-graph-max-net-seconds <s>]] [--no-progress] [--parasitic-variant <variant>]... [--substrate-tie-ohms <ohms>] [--parasitics-file <coeff.json>] [--resistance-temperature-c <c> --resistance-tempco-file <tempco.json>] [--mom-rlc-net <net>] [--mom-rlc-resistance-ohm <r>] [--mom-rlc-capacitance-ff <c>] [--mom-rlc-inductance-nh <l>] [--bind-pins-by-name] [--flatten-schematic] [--device-equivalence <model>:<expr>]... [--device-only-leg] [--extract-only] [--dry-run] [--format text|json]
klt pex --check <report.json> [--format text|json]
klt pex <layout> --deck <deck> --measure-command <command> --reference-netlist <schematic.spice> [--measure-timeout-s <seconds>] [<every flag above>]
klt pex <layout> --deck <deck> --extract-only [--reference-netlist <schematic.spice>] [<every flag above>]
klt pex <layout> <testbench>... --engine klayout-runset --deck-file <runset.lvs> [--deck <curated>] [--parasitics-file <coeff.json>] [--deck-var <name>=<value>]... [--device-param <class>:<param>=<name>[:<suffix>]]... [--runset-timeout <seconds>] [--device-model <class>=<subckt>]... [--measure-command ... | --extract-only] [--flatten-schematic] [--reference-netlist <schematic.spice>] [--device-equivalence <model>:<expr>]...
```

- `<layout>` — path to a GDSII (`.gds`) or OASIS (`.oas`) routed layout
  stream. Same auto-detection as `klt extract`/`klt drc`.
- `<testbench>...` — one or more `klt sim` request JSON files (see
  [`sim.md`](sim.md)), each already converged against the schematic-level
  design (e.g. an S5 sizing testbench). Re-run **completely unmodified** for
  the schematic-side leg of each delta row; re-pointed at the extracted
  netlist (see "The DUT `.include` swap" below) for the extracted-side leg,
  with any `extracted_nets` mapping applied (see "Comparing a DUT-internal
  net under its extracted name" below).
  Every testbench body must carry **exactly one** `.include`/`.inc` directive
  (none and more than one are both hard errors), and every testbench must
  include the *same* schematic DUT file — `klt pex` reports one
  `reference_netlist` for the whole run. **Required unless
  `--measure-command` (or `--extract-only`) is given**; the three are
  mutually exclusive.
- `--measure-command` — measure both legs with a caller-supplied command
  instead of with `klt sim` testbenches (issue #2478). For a spec row no
  single `.meas` card can express. Requires `--reference-netlist`; mutually
  exclusive with `<testbench>`. See "Measuring with a caller-supplied
  command" below for the full contract.
- `--reference-netlist` — the schematic DUT netlist the schematic-side
  measurement is taken on, and the `reference_netlist` this run reports.
  **Required with `--measure-command`**, and **optionally accepted with
  `--extract-only`** (issue #5477), where nothing is measured and it buys
  the three diagnostics read off the netlists' text: `model_mismatch`, the
  device-set comparison that names a device family the resolved deck has no
  class for, `instance_params_not_carried` (issue #8196), which names
  the call-site parameters this file sets that the extracted cards leave at
  the subcircuit's own default, and `device_delta` (issue #9409), which
  names the shared parameter *values* the two netlists' cards disagree on.
  **Rejected in
  testbench mode**: there the schematic DUT is whatever every testbench
  `.include`s, which is an observation rather than a caller's claim. In
  every mode the file must itself plausibly *be* a DUT (issue #1255, Gap 1).
- `--measure-timeout-s` — wall-clock cap on **one** `--measure-command`
  invocation (there are two per run, one per side). Default `1800`, the same
  cap [`signoff.md`](signoff.md) puts on a command-backed evidence entry.
  Requires `--measure-command`.
- `--device-equivalence <model>:<expr>` — repeatable, once per model. In
  `device_delta`, compare that model's cards through a model-effective rule
  — plain arithmetic over the card's own parameters, e.g.
  `sky130_fd_pr__nfet_01v8:w*l` — instead of parameter by parameter, so two
  cards with different raw parameters that are one device under the rule
  read `equal`. A malformed or non-arithmetic expression is exit `2`. See
  ["Device parameter values that differ"](#device-parameter-values-that-differ-device_delta)
  below.
- `--deck` — required (except for a bare `--attach`; optional under `--engine klayout-runset`, where giving it selects the merged route of issue #6606; optional with `--parasitics-file`, which brings the deck, issue #11236), passed through to `klt extract --parasitics`.
- `--engine`, `--deck-file`, `--deck-var`, `--device-param`, `--runset-timeout` —
  select and drive the runset-engine route (issue #6559); same spelling and
  validation as [`klt extract`](extract.md)'s. See
  ["Runset engine"](#runset-engine-a-device-family-only-the-pdk-runset-recognises---engine-klayout-runset)
  below, including what that route gives you only with `--deck`: **parasitics**.
- `--output` / `-o` — path to write the extracted SPICE netlist. Same default
  as `klt extract`: `<layout>` with its extension replaced by `.spice`, next
  to the input — **except under `--extract-only`**, where an omitted `-o`
  writes `<outdir>/<layout-stem>_pex.spice` instead, so a committed
  `klt extract` netlist beside the layout is never overwritten (see
  `--extract-only` below, issue #10369).
  `-o` is always the *netlist*, never the JSON envelope (`--format json`
  writes the envelope to stdout); to keep the envelope in a file use
  `--envelope-out`.
- `--envelope-out PATH` — also write the JSON envelope to `PATH` whatever
  `--format` is: the success / `submitted` report, or the error envelope on
  failure (byte-identical to what `--format json` emits on stdout / stderr).
  A path that cannot be written is an exit-`1` error. The envelope is staged
  as a sibling temporary file and renamed into place, so `PATH`'s parent
  directory must be writable; a failed write preserves the previous file.
  Additive ([#4692](https://github.com/2AMLogic/klayout-tools/issues/4692)).
- `--top` / `--pdk` / `--pdk-root` — passed through to `klt extract`; see
  [`extract.md`](extract.md). **`--top` is repeatable**
  ([#5494](https://github.com/2AMLogic/klayout-tools/issues/5494)): give it
  twice or more and every named cell is extracted on its own and the results
  are concatenated into the one `-o` netlist, so one graded run can extract
  every drawn cell a testbench instantiates. See "Several drawn tops in one
  run (`--top A --top B`)" below for the contract, the `tops` field, and the
  flags that mode refuses. A repeated cell name is a usage error.
- `--outdir` — overrides where this command writes its own generated
  artifacts: the extracted-side testbench body/request copies (see below),
  each `klt sim` call's own `options.keep_artifacts` output, namespaced
  per testbench and per side as `<outdir>/<NN-testbench-stem>/schematic/` /
  `.../extracted/`, and — under `--extract-only` with no `-o` — the
  extracted netlist itself, as `<outdir>/<layout-stem>_pex.spice`
  (issue #10369). Defaults to a `.klt/pex/` directory next to `<layout>`
  (the same "next to the input" convention `klt render`/`klt sim` already
  use).
- `--backend` — execution backend passed through to every `klt sim` call
  (schematic and extracted side, every testbench). See
  [`sim.md`](sim.md#execution-backends). Defaults to `local`, or each
  testbench's own `backend` field.
- `--max-units-per-job`, `--max-concurrent-jobs` — backend `batch` sharding,
  same semantics as the `klt sim` flags of the same name
  ([`sim.md`](sim.md)), applied to each `klt sim` call separately (the
  schematic side and the extracted side of every testbench are two jobs, each
  of which must fit the fleet's whole-job ceiling on its own). Omitted, each
  testbench request's own `batch` block applies, unchanged
  ([#4616](https://github.com/2AMLogic/klayout-tools/issues/4616)).
- `--hosts`, `--resume` — PEX forwards these Batch options to each testbench's
  schematic, extracted and device-only legs. `--hosts N` shards each leg's
  simulation units across hosts.
  **Recovery.** After a client interruption or a launch timeout on a blocking
  run, repeat the command with the same inputs and `--outdir`, adding
  `--resume`. Each leg reads its own record from
  `<outdir>/<testbench>/<leg>/`. A matching `batch-receipt.json` lets a
  single-job leg reuse its recorded job while the job and its output are
  available. A sharded leg uses its matching `batch-shards.json` to reattach
  to recorded jobs. If the extracted launch timed out, a resume can recover
  the completed schematic measurements. While the extracted launch remains
  unconfirmed, PEX reports `batch_launch_unknown` and retains the job ID. Once its
  result is available, repeat `--resume` to compare both legs without another
  paid launch. See the [Batch receipt recovery rules](sim.md#submit-receipt-and-client-termination-3065).

  An interrupted `--attach` keeps every
  leg's `batch-shards.json`; they are removed only after the whole attach
  succeeds -- that is, only when every leg of the manifest was collected with
  no failure, no lost shard and no corner that never ran
  ([#10804](https://github.com/2AMLogic/klayout-tools/issues/10804)). An
  attach keeps **all** the maps, those of the legs that did collect included,
  when a leg raised, came back with lost shards (`unfinished[]`), was never
  attempted (a device-only leg behind an extracted leg that failed) or has a
  corner that never ran: its shard was still running at the poll timeout
  (`batch_poll_timeout`) or stuck after a Spot interruption
  (`batch_job_interrupted`), or the shard's job failed or timed out
  (`batch_job_failed`, `batch_job_timeout`). Such a leg returns error corners
  instead of raising. After a poll timeout or an interruption the leg is
  listed in `unfinished[]` with exactly those corners
  ([#10811](https://github.com/2AMLogic/klayout-tools/issues/10811)), since
  its job may still be running: a schematic or extracted corner then shows
  as an `error` `delta[]` row too, a device-only one only as
  `device_only_status: "error"`; `status` and the exit code are the same as
  without the entry. To continue an `--attach` run, re-run the same
  `--attach` while a listed corner's job may still finish, that is while its
  `testbenches[].sides.<side>.corners[].diagnostics[]` carry
  `batch_poll_timeout` or `batch_job_interrupted` (and give up after a bound
  of your own: neither promises that the job will finish). It collects what
  has finished in the meantime, and `--resume` is refused with `--attach`
  (`pex_async_unsupported`). Do not loop until `unfinished[]` is empty: a
  `lost_shard` can be permanent, and is then listed on every attach. To
  continue a blocking run, re-run with `--resume`. A repeated `--attach` runs
  every leg again, and a leg whose map is gone cannot be collected; a shard
  whose job no longer exists or has failed stays that way.
  Under `options.require_pdk_match`
  ([`sim.md`](sim.md#requiring-a-pdk-revision-match)) the maps are kept the
  same way when the check withholds a leg's collected results: every corner
  is an `error` carrying `pdk_stamp_mismatch` or `pdk_stamp_not_comparable`,
  though its shard jobs ran
  ([#10812](https://github.com/2AMLogic/klayout-tools/issues/10812)). Such a
  leg shows as `error` `delta[]` rows too and `unfinished[]` does not list it,
  and a repeated `--attach` collects every leg once it reads a matching stamp.
  For a gated run without a `models.pdk_expect` pin, correct the host stamp
  and repeat `klt pex --attach` with the same manifest. When the host stamp
  is the only change, each leg whose map recorded the submit-time PDK
  requirement collects its existing jobs and grades them against the current
  stamp. If an older map lacks that requirement, the changed fingerprint
  still produces `resume_fingerprint_mismatch`. Use the job IDs in the kept
  map with `klt sim --attach <job id>` on that leg's request and output directory.
  For a non-blocking run use `--submit-only` / `--attach MANIFEST` below.
  The manifest identifies every leg of the run.
- `--wait-for-capacity SECONDS` — with backend `batch`, wait up to SECONDS
  (>= 0) for fleet capacity when a launch is refused (`batch_no_capacity` /
  `batch_concurrency_cap`), re-launching with jittered backoff; same semantics
  as `klt sim --wait-for-capacity`. Forwarded to every `klt sim` call
  (schematic, extracted and device-only legs) and overrides each testbench
  request's `batch.capacity_wait_s`. A negative value or a non-`batch`
  backend is refused before anything is extracted. Accepted and ignored
  under `--attach` (nothing is launched), so the collect command can be the
  submit command verbatim ([#5683](https://github.com/2AMLogic/klayout-tools/issues/5683)).
  Omitted, behavior is
  unchanged ([#5280](https://github.com/2AMLogic/klayout-tools/issues/5280)).
  To change how long the client waits for **one paid launch command**, set
  `batch.launch_timeout_s` in the testbench JSON (for example,
  `{"batch": {"launch_timeout_s": 1800}}`). This request-only limit defaults
  to 900 seconds. `--wait-for-capacity` governs retries after a capacity
  refusal, and `--timeout-s` limits the simulator time per corner. Changing
  only `batch.launch_timeout_s` preserves the job identity on `--resume`.
- `--submit-only`, `--attach MANIFEST` — asynchronous batch runs, the pex
  counterpart of `klt sim --submit-only` / `--attach`
  ([#4619](https://github.com/2AMLogic/klayout-tools/issues/4619)).
  `--submit-only` extracts as usual, then submits every testbench's schematic
  and extracted `klt sim` leg (`run_sim(submit_only=True)`, honoring the
  sharding flags above, including `--hosts N`, [#5281](https://github.com/2AMLogic/klayout-tools/issues/5281)) without polling, writes `<outdir>/pex-submit.json`,
  and exits 0 with a `submitted` payload instead of a report:
  `{schema_version: 1, status: "submitted", manifest_path, leg_count, legs[]}`,
  each leg `{testbench, side, sharded, attach, unit_count}` (`attach` is the
  leg's job id, or its `batch-shards.json` path when sharded). The manifest
  adds `extracted_netlist_sha256` and each testbench's `request_sha256`.
  With `--device-only-leg`
  ([#9558](https://github.com/2AMLogic/klayout-tools/issues/9558)) the
  parasitic-free third leg is a third `klt sim` leg per testbench —
  `side: "device-only"`, submitted after the extracted leg and counted in
  `leg_count` (three per testbench) — so a three-leg run no longer has to
  block for the whole fleet wait.
  `--attach MANIFEST` re-runs the *same* `klt pex` command: extraction and
  diagnostics run again, but each leg collects its recorded job(s)
  (`run_sim(attach_job_id=...)`) and the normal pex report is built by the
  same delta builder, so `delta[]` pairs schematic and extracted results by
  corner exactly as a blocking run does, and carries the `device_only_*`
  fields of a run submitted with `--device-only-leg`. A failed extracted leg
  on attach is reported as error rows as in a blocking run; a failed
  device-only leg is reported exactly as in a blocking run too — its fields
  `null`, `backend_failure` under `side: "device-only"`, one stderr line and
  exit `4`
  ([#10787](https://github.com/2AMLogic/klayout-tools/issues/10787)).
  Either keeps every leg's `batch-shards.json` for a repeated `--attach`
  (**Recovery** under `--hosts`, `--resume` above).
  The manifest and the attach command must agree on `--device-only-leg`.
  Refusals, by name:
  `pex_async_unsupported` for `--submit-only` with `--attach`, a non-`batch`
  backend, `--resume`, `--measure-command` or `--extract-only`;
  `pex_manifest_invalid` for an unreadable manifest;
  `pex_attach_leg_missing` for a leg the manifest lacks;
  `pex_manifest_incomplete` for an `--attach` of a manifest whose submit was
  interrupted, or that was submitted without a leg this attach requests —
  `--device-only-leg` against a two-leg manifest (in both cases the error
  names the missing legs);
  `resume_fingerprint_mismatch` when the extracted netlist or a testbench
  request changed since the submit, or when the manifest records a leg this
  command does not request — a three-leg manifest attached without
  `--device-only-leg`, which would silently drop that leg. A static
  pre-flight diagnostic that would
  skip the extracted leg (`flat_dut_mismatch`, `pin_count_mismatch`,
  `pin_order_mismatch`) is refused up front under `--submit-only` with that
  name as the error `code` ([#4696](https://github.com/2AMLogic/klayout-tools/issues/4696)):
  no leg is submitted and no manifest is written, and `complete: true` is never
  written unless every leg is recorded.
  **Bare `--attach`**
  ([#4692](https://github.com/2AMLogic/klayout-tools/issues/4692)):
  a schema-2 `--submit-only` manifest also records the invocation's `request`
  (layout, testbenches, `--deck` and every flag that shapes the run, paths
  made absolute). `klt pex --attach pex-submit.json` with no layout, `--deck`
  or testbenches rebuilds the run from it, from any working directory. Any
  positional or `--deck` given alongside `--attach` keeps the original
  behaviour (inputs re-given, hashes verified). A `--top` typed on a bare
  `--attach` must be the recorded list, in the same order, or the attach is
  refused with `resume_fingerprint_mismatch` and no leg is collected
  ([#11583](https://github.com/2AMLogic/klayout-tools/issues/11583)); when the
  submit recorded no `--top`, the typed one is judged by the netlist hash.
  Likewise an `--unmapped-net-resistance` typed on a bare `--attach` must be
  the submitted form (`shielding` when the submit gave none, or predates the
  option), else `resume_fingerprint_mismatch`: collecting another form takes a
  new submit. It is refused by name if the submitted run was not the merged
  runset route. A manifest recording any value other than the two forms (or
  none: a missing key or `null`) is refused with `pex_manifest_invalid`,
  typed flag or not
  ([#12071](https://github.com/2AMLogic/klayout-tools/issues/12071)).
  A manifest written before
  schema 2 has no `request`: a bare `--attach` of it fails with
  `pex_manifest_no_request`. Without `--attach`, layout and `--deck` stay
  required (exit `2`). Per-invocation plumbing is **not** part of `request`
  and is never taken from a manifest, even if one carries it: `--format`,
  `--submit-only`, `--attach` itself, `--envelope-out`, and `--dry-run`
  (issue #5464) always come from the command line you just typed, as does
  `--no-progress` (issue #11256).
  **Incremental manifest and re-running a submit**
  ([#4686](https://github.com/2AMLogic/klayout-tools/issues/4686)):
  `pex-submit.json` is rewritten atomically after every leg is submitted, with
  `"complete": false` until the last leg is in (then `true`), so a caller cut
  off mid-submit still leaves a record of the jobs already running. Re-run the
  *same* `klt pex --submit-only` command to finish: legs already in the
  manifest are skipped (no new job), the rest are submitted, and a sharded leg
  reuses its `batch-shards.json` -- `launched`/`collected` shards are left
  alone, a `submitted` shard is launched under its recorded job id, and no
  shard that already has an id is given a new one. A shard whose launch was
  in progress when the earlier run stopped (`launching`, outcome unknown) is
  not launched again, to avoid billing it twice; if it has a `job.json` but
  never publishes a `status.json`, `--attach` (and `--resume`) stops waiting
  after 600 s (`_LAUNCHING_UNSTARTED_LIMIT_S`, [#9100](https://github.com/2AMLogic/klayout-tools/issues/9100))
  instead of `batch.poll_timeout_s`, reporting its units unrun
  (`batch_poll_timeout`, same as a poll timeout) while collecting the other
  shards (`--resume` on a retained shard map then harvests completed shards and
  re-submits the unrun units). A manifest or shard map written for different inputs is
  refused (`resume_fingerprint_mismatch`; submit into a fresh `--outdir`
  instead). The legs a re-run expects follow its own `--device-only-leg`
  ([#9558](https://github.com/2AMLogic/klayout-tools/issues/9558)): a manifest
  that already records a device-only leg is refused
  (`resume_fingerprint_mismatch`) when the re-run drops the flag, while a
  re-run that adds the flag — over an interrupted submit or a finished
  two-leg manifest alike — keeps every recorded leg and submits only the
  device-only ones.
- `--deck-option` — repeatable `<key>=<value>`, passed through verbatim to
  `klt extract --deck-option` (issue #1558); see
  [`extract.md`](extract.md)'s "Selecting a shared-geometry resistor
  flavour" / "Selecting a shared-geometry MiM capacitor density flavour"
  sections. Selects a caller-visible flavour of a deck's
  shared-geometry device family — today gf180mcu's `poly_res` (`1k`
  (default) / `2k` / `3k`) and `mim_cap` (`cap_mim_1f0_m4m5_noshield` /
  `cap_mim_1f5_m4m5_noshield` / `cap_mim_2f0_m4m5_noshield` (default)),
  where one drawn geometry has several PDK-offered interpretations the
  layout alone cannot distinguish. **Without it, a design that commits to a
  non-default flavour is silently extracted against the deck's default
  one** — no warning, and every `delta[]` row is then computed from the
  wrong parasitics. An unrecognised key or value is a clean error (exit 1),
  not a silently-kept default. Off by default — byte-identical to before
  this flag existed. The fully resolved mapping — including the options the
  deck applied by default, flagged as such in
  `provenance.deck.options_explicit` (issue #2394) — is recorded in
  `provenance.deck.options`, so a committed record pins exactly which
  flavour a run resolved, not only which one it was told to.
- `--pins` — comma-separated declared pin set (e.g. `'A,B,VDD,VSS'`),
  passed through to `klt extract --pins` (issue #1558); see
  [`extract.md`](extract.md). Every
  named net not in this set keeps its name but is demoted to an internal
  node instead of being promoted to a top-level pin. This is the flag that
  resolves a `pin_count_mismatch` (below) caused by flat extraction
  promoting more top-level pins — a body/substrate tap, say — than the
  schematic DUT declares. Off by default — every named net still promotes
  to a pin, byte-identical to before this flag existed.
- `--rename-declared-pins` — passed through to `klt extract
  --rename-declared-pins` (issue #2854); see
  [`extract.md`](extract.md)'s "Renaming promoted pins to their declared
  name" section. Renames each surviving promoted pin net whose component
  labels contain exactly one `--pins` name to that name, so the extracted
  DUT's `.SUBCKT` header carries the canonical interface names the
  schematic DUT declares — required whenever a boundary net carries extra
  drawn labels and its declared name is only one component of KLayout's
  joined net name. Requires `--pins`. Off by default — byte-identical to
  before this flag existed. The effective value is echoed as
  `extraction.rename_declared_pins`.
- `--tie-declared-pins` — passed through to `klt extract
  --tie-declared-pins` (issue #4383); see [`extract.md`](extract.md). Declared
  pins that extraction joins into one net (a ground and a body pin, say) are
  tied back to every declared name, so the extracted `.SUBCKT` keeps the
  schematic's pin count instead of every delta row failing with
  `pin_count_mismatch`. Requires `--pins`. Off by default — byte-identical.
  With `--resistance-network`, pins labelled at different positions get the
  route resistance instead of the tie (issue #10720).
  Echoed as `extraction.tie_declared_pins`. `extraction.pdk` records the PDK
  install the extraction read (`variant`, `root` as `{path, scope}`,
  `version`; `null` without `--pdk`), so a run with two installs of one
  variant shows which was used.
- `--top-cell-pins` — passed through to `klt extract --top-cell-pins`
  (issue #291; issue #9556 added the passthrough): only labels drawn
  directly in the top cell promote to top-level pins; one drawn inside an
  instanced sub-cell keeps its net name but stays internal. A per-cell-depth
  filter, so on a composed block whose port labels all live in a sub-cell it
  demotes every pin — use `--pin-source-cells` there. Off by default —
  byte-identical to before this flag existed. Echoed as
  `extraction.top_cell_pins`. See "Choosing which net becomes a pin"
  below.
- `--def-pins <routed.def>` — derive the declared pin set from this routed
  DEF file's own `PINS` section (issue #1390; issue #9556 added the
  passthrough), passed through to `klt extract --def-pins`: every promoted
  net none of whose comma-joined component labels is in that set is kept
  internal, the same reconciliation `--pins` applies — and `--def-pins`
  alone is a declared set for `--rename-declared-pins`/`--tie-declared-pins`,
  which otherwise require `--pins`. The path is read from the working
  directory, as on `klt extract`, and is recorded absolute in a
  `--submit-only` manifest; a file with no parseable `PINS` section is an
  error (exit 1), never a silent "declare no pins". Applied before
  `--pin-source-cells`, which can only further restrict it. Off by default
  — byte-identical to before this flag existed. The derived names are
  echoed as `extraction.def_pins`.
- `--pin-source-cells <cell>[,<cell>...]` — comma-separated cell name(s)
  whose own drawn pin labels declare the top-level pins (issue #1513; issue
  #9556 added the passthrough), passed through to `klt extract
  --pin-source-cells`: each label is resolved to its real net by probing
  its own position, and every promoted pin not reached from the named cells
  is demoted. The control a composed block needs when `--pins` over-promotes
  a placed macro's own label that spells a port name. Applied after
  `--pins`/`--def-pins`, so it can only further restrict. A blank list is
  an error (exit 1). Off by default — byte-identical to before this flag
  existed. Echoed as `extraction.pin_source_cells`.
- `--schematic-top NAME` selects the subcircuit called by the testbench when
  its name differs from the layout cell. For example,
  `--top LAYOUT_RES --schematic-top RES` keeps `RES` callable on the schematic
  leg and retargets its instances to `LAYOUT_RES` in the extracted testbench
  copy. The two interfaces still need matching positional pins. This works
  with schematic flattening enabled or disabled. An unresolved binding
  reports both names before either leg runs.
  Use spaces between the pins of a schematic `.subckt` header for
  portable simulation. The binding check recognizes comma-separated pins,
  but the unflattened schematic leg passes the original file to ngspice.
  The same `.subckt RES RA,RB` resistor deck gave different voltages in
  ngspice 42 and 46, including when run directly.
- `--bind-pins-by-name` — bind the DUT's ports by name instead of by
  position, tying an unmodelled substrate port to node `0` (issue #11157);
  see ["Binding the DUT's ports by name"](#binding-the-duts-ports-by-name---bind-pins-by-name).
  Off by default.
- `--flatten-schematic` — flatten the schematic DUT to PDK leaf devices
  before the schematic-side run (issue #2889) — the `klt pex` counterpart of
  `klt lvs`'s `options.flatten_reference`. Off by default — byte-identical
  to before this flag existed. See "Flattening a hierarchical schematic DUT
  (`--flatten-schematic`)" below.
- `--device-only-leg` — measure a parasitic-free third leg (issue #3298) and
  split each `delta[]` row into a device-representation part and a parasitic
  part. Off by default — byte-identical to before this flag existed. With
  `--measure-command` the command is run a third time on the parasitic-free
  netlist (`$KLT_PEX_SIDE=device-only`, issue #4293). Under `--submit-only` /
  `--attach` the third leg is submitted and collected like the other two
  (issue #9558). A third leg that fails is reported rather than silently
  reduced to `null` fields: a `backend_failure` record with
  `side: "device-only"`, one stderr line and exit `4`
  ([#10787](https://github.com/2AMLogic/klayout-tools/issues/10787)). See
  "Separating device representation from parasitics (`--device-only-leg`)"
  below.
- `--extract-only` — extract and report, with no measurement leg (issue
  #3739). No testbench, `--measure-command` or placeholder measurement is
  needed, so nothing fake lands in `delta[]`. The response carries
  `extraction`, `body_bias` and `provenance` exactly as a graded run does,
  plus `testbenches: []`, `delta: []`, `measurement.mode: "extract-only"`
  (`command`/`timeout_s`/`sides` null) and `status: "not_checked"`
  (`coverage.nothing_checked_reasons: ["no_delta_rows"]`, exit 4 — see
  "`coverage`" below), so it is distinguishable from a graded run and `klt
  signoff` cannot cite it as comparison evidence. `reference_netlist` is
  `{"path": null, "scope": "absent"}` and `reference_netlist_sha256`,
  `pin_count_mismatch`, `flat_dut_mismatch`, `pin_order_mismatch`,
  `model_mismatch`, `instance_params_not_carried` and `device_delta` are
  `null`: there is no schematic side. Combining it with
  a testbench, `--measure-command`, `--measure-timeout-s`,
  `--device-only-leg` or `--flatten-schematic` is exit 1 (error envelope).
  Off by default — without it, naming no testbench still fails with "at
  least one testbench request is required".
  **Where the netlist goes** (issue
  [#10369](https://github.com/2AMLogic/klayout-tools/issues/10369)): with
  `-o` omitted, the extracted netlist is written to
  `<outdir>/<layout-stem>_pex.spice` — `--outdir` when given, else a
  `.klt/pex/` directory beside the layout — and the report's `netlist`
  names it. It is *not* written to `<layout>.spice`, the path a committed
  `klt extract -o <layout>.spice` signoff netlist conventionally occupies:
  an extraction-only netlist carries only the pins `--pins` declared, so
  landing it there silently replaced the signoff artifact and dropped its
  label-promoted pins. The `_pex` stem keeps the two files apart even when
  `--outdir` is the layout's own directory, and re-running the same command
  regenerates its own artifact. An explicit `-o` is written exactly where it
  points, as in every other mode, and `klt extract`'s own default is
  unchanged.
- `--extract-only --reference-netlist <schematic.spice>` — the one
  combination `--extract-only` accepts (issue #5477), and the only way to
  learn from an extraction-only envelope that the extraction is **missing a
  whole device family**. It measures nothing: it buys the three diagnostics
  computed from the two netlists' own text rather than from any measured
  leg — [`model_mismatch`](#a-device-model-divergence-invalidates-the-comparison-too-model_mismatch)
  (the per-model `M`/`X`/`Q`/`D` instance multiset),
  [`instance_params_not_carried`](#reference-call-site-parameters-the-extracted-cards-leave-out-instance_params_not_carried),
  which is then `{}` or names the symbol-derived parameters every extracted
  card lacks, and [`device_delta`](#device-parameter-values-that-differ-device_delta),
  which is then `[]` or names the shared parameter values the two netlists
  disagree on. A device family the
  resolved `--deck` declares no class for extracts as **nothing at all** —
  not a zero-valued placeholder, not a warning — so `extraction.device_count`
  and a clean `klt lvs` can both look right while the netlist is a different
  circuit from the schematic. `extraction.unsupported_devices` (issue #2919)
  only sees a family whose deck declares an `UnsupportedDeviceMarker` layer
  the layout draws on; a family whose recognition region the PDK *derives*
  (e.g. `pnp_mk = ptap_holes.not(pnp_exclude)` for IHP sg13cmos5l's
  `pnpMPA`) draws no such marker and stays invisible to it. Naming the
  schematic netlist makes the divergence reportable — `kind: "model_set"`
  with the missing model in `reference_only` — in an envelope whose
  `delta[]` is not yet runnable. With it, `reference_netlist` and
  `reference_netlist_sha256` report that file; `measurement.mode` stays
  `"extract-only"`, `delta` stays `[]`, `status` stays `"not_checked"`
  (exit 4), and the three measurement-leg diagnostics
  (`pin_count_mismatch`, `flat_dut_mismatch`, `pin_order_mismatch`) stay
  `null` — each describes the testbench `X...`-line reuse this mode never
  does. The reference must still plausibly *be* a DUT (the Gap-1 check of
  issue #1255): a parameter/corner file is exit 1. **Item-7 consequence**
  (`docs/design-evidence-tiers.md`): running the comparison later, against
  an extraction with a non-`null` `model_mismatch`, produces a `delta[]`
  that compares two different circuits rather than a parasitic effect —
  and, for a `model_set` finding, `status: "not_checked"` rather than a
  pass (issue #9443). Checking it in `--extract-only` is how you find that
  out before paying for the simulation legs.
- `--tie-net` — repeatable `<extracted-net>=<schematic-net>` (issue #4245).
  Merges one reported-unbiased well/body net of the extracted netlist into a
  schematic net before the extracted leg is simulated, so the leg is
  physically meaningful without a hand-rolled `--measure-command`. See
  "Tying an unbiased body net (`--tie-net`)" below.
- `--label-layer` — repeatable `<role>=<layer>/<datatype>`, passed through
  to `klt extract --label-layer` (issue #2686); see
  [`extract.md`](extract.md)'s "Overriding a deck's label layers" section.
  Re-points one label role (`well`, `poly`, `metal<i>` — 0-based,
  index-aligned with the deck's metal stack) at the GDS purpose this layout
  actually wrote its net/pin names on, *replacing* the deck's own pair for
  that role; `<role>=none` reads no label layer for that role at all, and a
  later entry for the same role wins. **Without it, a layout whose names sit
  on a text purpose the deck does not read extracts with no promoted
  top-level pins**, so the extracted-side DUT cannot bind to the
  testbench's `X` line. For example, an IHP stream labelled on `Metal1.text`
  (8/25) under `sg13cmos5l` (whose default is `Metal1.pin`, 8/2):

  ```bash
  klt pex routed.gds tb.json --deck sg13cmos5l \
    --label-layer metal0=8/25 --label-layer metal1=10/25
  ```

  A malformed entry (no `=`, a blank role, a value that is neither `none`
  nor `LAYER/DATATYPE`) or a role the deck has no slot for is a clean error
  (exit 1). Only name text moves — connectivity and device recognition are
  untouched. Off by default — byte-identical to before this flag existed.
  The applied mapping is echoed as `extraction.label_layers` (`null` when
  the flag was never given; a cleared role is `null` inside the object).
- `--device-model` — repeatable `<class>=<subckt>`, passed through to `klt
  extract --device-model` (issue #4234); see [`extract.md`](extract.md).
  Under `--pdk`, writes a bipolar class with no curated PDK binding (gf180mcu's
  `bjt`) as an `X` call to the named subcircuit, so the extracted netlist
  loads in ngspice instead of failing with `could not find a valid
  modelname`. An unknown or already-curated class is a clean error (exit 1).
  Off by default — byte-identical to before this flag existed. Echoed as
  `extraction.device_models` (`null` when not given).
- `--critical-net` — repeatable, passed through to `klt extract
  --critical-net` (issue #976, Epic #709 Phase 2a). Scopes the lateral
  (same-layer, sidewall) coupling-capacitance pass onto these net names, on
  top of Phase 1's always-on vertical-overlap coupling (issue #760) -- so
  the re-simulated extracted-side testbench (and the resulting `delta[]`
  rows) reflect it. Off by default -- byte-identical to before this feature
  existed. See [`extract.md`](extract.md)'s "Lateral (same-layer, sidewall)
  coupling capacitance for critical nets" section. Under `--engine
  klayout-runset` it is honoured on the merged route with `--deck` or
  `--parasitics-file` (issue #11075). The lateral pass runs on the parasitic leg, and
  each pair it finds is carried onto the runset nodes through the net
  correspondence. The selectors resolve against **curated** net names -- a
  matched named runset net keeps its own name, which may differ -- and
  `extraction.lateral_coupling` says whether the deck can model the pass at
  all. A plain runset leg refuses it; see the ["Runset
  engine"](#runset-engine-a-device-family-only-the-pdk-runset-recognises---engine-klayout-runset)
  section.
- `--critical-net-pattern GLOB` / `--critical-net-all` /
  `--critical-net-exclude GLOB` — glob and all-nets forms of
  `--critical-net`, passed through to `klt extract` (issue #2974; see
  [`extract.md`](extract.md)'s "Many nets" paragraph).
  `extraction.critical_nets` echoes the resolved concrete names.
- `--resistance-graph` / `--resistance-graph-r-cut OHM` /
  `--resistance-graph-max-{terminals,cells,nodes,edges} N` — passed through to
  `klt extract --resistance-graph` / `--resistance-graph-r-cut` (issue #4037)
  and its four size caps (issue #6964; for the time budget see
  `--resistance-graph-max-net-seconds` below), with the
  same validation errors (r-cut requires the graph flag; r-cut must be finite
  and `>= 0`, `0` = ideal via; a cap is a positive integer and requires the
  graph flag), surfaced as `PexError` (`--dry-run` checks them too). Unlike `klt
  extract`, which keeps the legacy per-level series sum in its netlist, `klt
  pex` writes each net's terminal-aware `selected_resistance_ohm` as that net's
  lumped R wherever `resistance_source` is `graph`. **With the graph flag
  alone, a solved multi-terminal graph reports pair resistances but the
  netlist still uses the legacy series sum.** A graph scalar requires a
  solved pair with two distinct endpoints. A landing without a curated
  resistance keeps the legacy value. An explicit `--mom-rlc-resistance-ohm` override
  also takes precedence.
  When `--resistance-graph-r-cut` is omitted, each landing uses its nominal
  deck resistance where available. See the `--resistance-graph` section in
  [extract.md](extract.md) for the resolution order (#6917).
  Graph resistance accounts for strapped and via-stitched parallel paths in
  the extracted simulation (#2458). The legacy value sums all fragments in
  series, including branches carrying no DC current such as MOS gate stubs.
  On a tree-routed net this can overstate the resistance between two
  current-carrying terminals. The echoed `terminals` and
  `pair_resistance_ohm` give the graph resistance between named terminals
  (#5894), including individual pairs on nets with three or more terminals.
  Each echoed entry also carries `terminal_details[]` (where every terminal
  sits: a drawn resistor's `resistor_body_edge` or `resistor_contacted_end`),
  the `pair_sheet_resistance_ohm` / `pair_cut_resistance_ohm` parts of every
  pair and `selected_resistance_split_ohm` (issue #11573; see
  [`extract.md`](extract.md)'s "Drawn-resistor terminal convention"), and the
  echo gains `resistor_terminal` `{default, card_end_term}` when some
  resistor terminal sits at a contacted end.
  Combining the graph with `--distributed-rc` raises `PexError` because the
  ladder uses the legacy scalar. Off by default -- the netlist and JSON
  report are byte-identical
  to a run without the flags. Echoed under `extraction.resistance_graph`.

  A few large nets can dominate graph runtime. On 2026-12-23, a single-CPU
  run of `klt extract --deck gf180mcu --parasitics` on the GF180 comparator
  took 3.3 s for 20 nets, 92.3 s with `--resistance-graph`, and 66.7 s
  with the graph limited to `vdd`. To restrict the graph pass, use
  `klt extract --parasitics-net NET` or `--parasitics-net-pattern GLOB`.
  `klt pex` currently has no equivalent flag.
- `--resistance-network` (issue #6899) — requires `--resistance-graph`.
  Network mode can write a **Kron-reduced terminal network** for a solved
  graph with three or more ports or two ports with shared diffusion.
  Device faces or diffusion contacts owned by the same card terminal share
  its potential. Over the terminal cap that ownership is resolved before the
  graph is built, so the contacts and faces one card terminal owns count as
  one terminal (issue #10135, see the cap flags below). For parallel MOS
  fingers this preserves the extracted device count and widths. Other
  one-sided landings stay in the graph as internal nodes with zero
  injected current.
  A uniquely located promoted pin keeps its own node on a grouped net, even
  when the net has only two owned gate faces and no extra landing. The emitted
  resistors reproduce the effective resistances between the retained terminals
  with those ties applied.
  Card terminals exactly 0 ohm apart in the solved graph, such as the drain
  of one parallel MOS finger and the source of the next on a shared diffusion
  stripe, are written on **one shared node** (issue #10576). So is a card
  terminal 0 ohm from the pin, which then stays on the net itself. A net
  that is a single node throughout has `network.resistor_count` `0`.
  On a deck that does not model the diffusion as a conductor (sky130), the
  region two abutting fingers share has contacts that both cards own (issue
  #12535). Its contacts share one potential, as one card terminal's contacts
  do, and both cards are written on that node: two fingers on a shared drain
  write one resistor from the pin to the node holding both, so the shared
  path carries both fingers' current. Over the terminal cap the region counts
  as one terminal. The sharing is verified against the extracted diffusion
  polygons, including across threshold flavours of the same polarity.
  A contact that several cards claim for any other reason, such as
  one landing on two separate active islands, still has conflicting owners.
  A `device@` face that is alone on its conductor is left out when its card
  terminal has another face on the conductor holding all the other ports,
  for example gate poly past the channel. The connected face then represents
  the card terminal. `pair_resistance_ohm` keeps the `null` pairs and
  `diagnostics` keeps `terminals_disconnected`. Any other disconnected
  group, including a lone `via@` contact, keeps the legacy star with
  `pair_resistance_unavailable`.
  Capacitance to ground splits equally among the emitted nodes.
  A MiM capacitor plate attaches where its own geometry meets a modelled
  conductor, as a `plate@x,y` terminal its card owns (issue #10577): over
  the plate overlap on the `bottom_plate` metal, or where the
  `top_plate_via` cuts on the top plate land on `top_plate_via_metal`. The
  plate's card node is that attachment, never a nearby landing. A plate
  with no such attachment, or one attachment shared by two cards, keeps the
  legacy star with `terminal_mismatch` on a solved graph, on a two-terminal
  net too.
  Ambiguous ownership or pin placement keeps the legacy star with
  `terminal_mismatch`. Card terminals on one shared diffusion region are not
  ambiguous; a port with several owners for any other reason is. Unsupported
  and over-cap graphs and explicit overrides retain their fallback reasons.
  Two-terminal graphs continue to supply a scalar when selected. The one
  exception is a two-port graph with a shared region, such as the region and
  the pin: several card terminals sit on one port, so it reports
  `fallback_reason` `shared_diffusion_region` beside `network.written`
  `reduced`, and without network mode it keeps the star. If both ports are
  contacts on one internal shared region, the network has one node and
  zero resistors.

  **Several pin labels on one net** (issue #10720). Without network mode a
  net with two labels is written as one pin, such as `AIN|PAD`, and a
  testbench reads 0 ohm between them. In network mode each label that is
  drawn at a position of its own becomes a `.SUBCKT` pin at that position,
  with the solved route resistance to the net's other pins and devices. A
  wire with no device on it is written the same way:

  ```
  .SUBCKT tiny AIN PAD
  RAIN_PAD_g0 AIN PAD 4.3425
  ```

  - The first pin (by name) takes the place of the joined pin. The others
    follow the existing ports, so `nets[].pin_index` still matches. **This
    changes the pin count**: the schematic DUT needs the same ports. Use
    `--pins` to set the order.
  - Only labels that the pin-promotion flags admit become pins. `--pins PAD`
    keeps one pin, still named `AIN|PAD`. The same holds for `--def-pins`,
    `--top-cell-pins` and `--pin-source-cells`.
  - Labels at the same position, or on the same cross section of the wire,
    share one pin (`BOND|PAD`).
  - A label on metal exactly as wide as it is tall (a square bond pad) has no
    cross section and attaches at a point. The split checks every terminal
    pair, including device terminals, against lower and upper resistance bounds
    for a centred 0.5 µm square probe. A voltage solve at mesh corners gives
    the lower bound and a current solve through cell centres gives the upper
    bound. If a probe edge falls between layout units, the two solves round the
    square outward and inward, respectively. Every connected pair must be
    within 30 % of both bounds, and all meshes must fit their budgets. All
    solves must agree on which paths are open. An isolated device face can
    be left out when its terminal has another connected face. A 60 µm pad
    with a 2 × 100 µm wire gives 5.02 Ω against bounds of 4.684–4.704 Ω
    (issue #10739).
  - With `--tie-declared-pins`, the route resistance replaces the 1 µΩ tie.
    A declared pin without a position of its own keeps its tie.
  - Coupling capacitance attaches to the first pin.

  If the labels of a net cannot all be separate pins, the net is written
  exactly as before, and **the resistance between those labels is not in the
  netlist**. Every net with two or more admitted labels reports which case
  applied, in `network.pin_labels`: `{labels, separate_pins, reason, pins}`.
  `reason` is `null` for separate pins, otherwise one of these or a
  `network.fallback_reason` value:

  | `reason` | Meaning |
  | --- | --- |
  | `repeated_label` | A name is drawn at more than one position, or two names differ only in letter case. |
  | `coincident_labels` | All the labels are at one position, or two pins would be 0 Ω apart (issue #10576). |
  | `unplaced_label` | A name in the joined pin is not drawn on the net (a DEF, LVS or substrate name), or a label has no single cross section on a solved conductor. |
  | `spreading_mesh_reduced` | The candidate or reference mesh for a point-attached label was cut back to fit its cell or graph budget. |
  | `point_label_spreading` | The probe bounds cannot verify a solved pair within 30 %. For example, a 19 µm route reads 1.376 Ω against bounds of 1.039–1.059 Ω. |
  | `point_probe_unavailable` | The layout grid cannot fit a distinct probe, the probe extends outside the conductor, or writing the split would short device ports whose paths were checked separately. |
  | `name_unavailable` | Another net already carries the name, or the name contains `.`. |
  | `subcircuit_pins` | The net also connects to an abstracted cell. |

  A graph solve failure keeps its `fallback_reason`, such as `graph_too_large`
  or `pair_resistance_unavailable`. A refused split keeps any declared-pin ties.

  `asap7` extraction keeps the joined pin and reports no `pin_labels`.

  Read `extraction.resistance_graph.graph_derived_nets` and `legacy_nets`
  for coverage. Their sum is the number of entries in
  `extraction.resistance_graph.nets[]`, one per net with a graph result,
  including skipped and unsupported graphs. With the graph flag alone
  the counts use `resistance_source`. With network mode they use
  `network.written`. Both `reduced` and `scalar` count as graph-derived,
  even when a reduced net's scalar diagnostic says `legacy`.
  `network.resistor_count` gives the number of reduced resistors and
  `network.fallback_reason` explains a legacy network, including
  `mom_rlc_override` and `parasitic_variant`. The scalar's own
  `fallback_reason` explains its selection. For multiple tops the combined
  report counts every top's entries and each `tops[].extraction` carries
  that top's counts.
  `extraction.model.resistance_network` states the
  mode, so a `klt signoff --manifest` item-7 citation can tell a
  graph-derived network extraction from a series-sum one. Inherits the
  `--resistance-graph`/`--distributed-rc` refusal, and refused under
  `--engine klayout-runset` (both runset shapes re-emit lumped per-net
  networks). Off by default -- byte-identical to before the flag existed.

- `--resistance-graph-max-terminals N` (default 64, terminals per net),
  `--resistance-graph-max-cells N` (default 4096, mesh cells per merged
  polygon), `--resistance-graph-max-nodes N` (default 5000, nodes per net) and
  `--resistance-graph-max-edges N` (default 20000, edges per net) raise the
  resistance-graph builder's caps, so a power rail with 65 or more terminals
  or a poured polygon needing more than 4096 mesh cells can take a
  graph-derived R instead of `fallback_reason: graph_too_large` (issue #6964;
  see [`extract.md`](extract.md)'s "Raising the build caps" paragraph). Each
  changes only its own limit and costs time and output size, not a different
  model: a polygon's cell count grows with the product of its x and y cut
  lines (and each cell is a node), a mesh of `n` pieces has about `2 n`
  in-plane edges, and the terminal matrix is `T x T` from `sum(T_c - 1)`
  injections per net over its terminal-bearing components (64 for a
  65-terminal rail, 1 for a two-terminal net), all answered from one
  factorisation of the net's graph. A net whose raw ports exceed
  the terminal cap is first re-counted with the one-sided MOS contacts and
  device faces owned by each card terminal counted once, so a contacted parallel-finger
  net that reduces to its cards is admitted under the cap with a matrix sized
  to those terminals (issue #10135; see [`extract.md`](extract.md)'s "The
  terminal cap counts contacts and faces per card terminal" paragraph for the refused
  cases). A refused net names that count as `adjusted_terminals` in its
  `diagnostics`, or says why it cannot (`adjusted_terminals_reason`, issue
  #11991). A net with hundreds of card terminals needs all four caps raised in
  one run, because the terminal cap is checked first; see [`extract.md`](extract.md)'s
  "Choosing caps for a net with hundreds of card terminals" paragraph for the
  values, measured run times, resistor counts and the use of
  `--resistance-graph-max-net-seconds`. Whenever any of the four was given,
  `extraction.resistance_graph.caps`
  records all four effective values;
  with none given that member is absent and the report is byte-identical to a
  run without the flags.
- `--resistance-graph-max-net-seconds SECONDS` (no default) — a wall-time
  budget for each net's graph build and solve, passed through to `klt extract`
  (issue #11175). With `--resistance-network` it also covers the reduction and
  verification of the net's network. A net that runs out keeps the legacy R and reports
  `fallback_reason: graph_time_budget_exceeded`; the other nets are still
  solved. **Which nets run out can vary between hosts.** The value is echoed as
  `extraction.resistance_graph.caps.max_net_seconds`, only when given. See
  [`extract.md`](extract.md)'s "Bounding run time per net" paragraph.
  A `--submit-only` manifest records which nets ran out, as
  `graph_time_budget_skips` (`[top cell, cluster id]` pairs). `--attach` and a
  re-run of the same submit repeat those choices without reading the clock, so
  a faster or slower host extracts the netlist the jobs were submitted for. An
  `--attach` that fails before the manifest is verified puts the netlists
  already on disk back.
  With `--resistance-graph`, and only when stderr is not a TTY, a long
  extraction also prints `klt extract`'s heartbeat, prefixed `klt pex:` and
  naming the net the graph is on. A short run, and any run without the graph
  flag, prints nothing new.
- `--no-progress` (issue #11256) turns that heartbeat off -- the spelling
  `klt extract` uses, for a caller that redirects stderr and reads it as one
  document: with the heartbeat on, a long run that fails puts heartbeat lines
  ahead of the JSON error envelope, and redirecting stderr away discards the
  envelope too. PEX diagnostics and the error envelope still reach stderr, and
  exit status and results are unchanged. Without `--resistance-graph` it
  changes nothing. Like `--format`, it is per-invocation plumbing: a
  `--submit-only` manifest does not record it, and a bare `--attach` takes it
  from the command line.
- `--distributed-rc` — passed through to `klt extract --distributed-rc`
  (issue #977, Epic #709 Phase 2b); requires `--critical-net`. Replaces the
  single-lumped-star R/C model with a distributed, multi-segment ladder for
  every `--critical-net`-named net that has 2 or more device terminals -- so
  the re-simulated extracted-side testbench (and the resulting `delta[]`
  rows) reflect the finer-grained model. Off by default -- byte-identical to
  before this feature existed. See [`extract.md`](extract.md)'s "Distributed
  (multi-segment) RC ladder for critical nets" section.
- `--deck-option parasitic_corner=NAME` selects the extracted interconnect
  coefficients. For example, `klt pex layout.gds --deck gf180mcu --extract-only
  --deck-option parasitic_corner=hrlc` uses high resistance and low capacitance.
  GF180MCU and sky130 also support `hrhc`, `lrhc`, `lrlc` and the default
  `nominal`; other decks accept `nominal` only.
  The extraction provenance and dry-run plan record the choice.
  [Extraction corner definitions](extract.md#selecting-an-interconnect-corner-gf180mcu-sky130)
- `--parasitic-variant` (issue #3056) — passed through to `klt extract
  --parasitic-variant` (`drop-r:NET|*`, `drop-r-body:NET|*`,
  `drop-c-ground:NET|*`, `drop-c-coupling`; repeatable) to drop parasitic
  elements and attribute a failing delta row (`drop-r-body` also serves the
  near-floating-body ngspice transient workaround, issue #7317). Echoed as
  `extraction.parasitic_variant` (present only when given). See
  [`extract.md`](extract.md)'s `--parasitic-variant` section.
- `--substrate-tie-ohms` — passed through to `klt extract
  --substrate-tie-ohms` (issue #3089): the substrate DC-tie resistance (default
  `1e12`, substrate capacitively floating in transient; `0` = hard tie). See
  [`extract.md`](extract.md)'s "Substrate tie value" section. On a multi-top
  run every extracted top carries its own tie card, so a bench that joins
  their `vsubs` sees `R / N` for `N` instantiated extracted cells — see
  "Several drawn tops in one run (`--top A --top B`)" below (issue #5997).
- `--parasitics-file` (issue #11236) — passed through to `klt extract
  --parasitics-file`: a JSON file whose R/C coefficient tables replace the
  deck's curated ones, so a process with no curated deck gets a parasitic
  delta from its own numbers. Without `--deck` the file's `layers` block is
  the deck (`extraction.deck` is `null` and `provenance.deck` pins the file).
  Under `--engine klayout-runset`, `--deck` or this flag selects the merged
  route. The file's ground and overlap terms attach to the runset
  devices. Same-layer and cross-layer sidewalls require `--critical-net*`,
  which selects nets on the parasitic leg. Echoed as `extraction.coefficient_file`
  (`{name, path, sha256}`, present only when the flag was given). The file
  format, its strictness rules and the deck-less refusals (`--pdk`,
  `--deck-option` keys other than `parasitic_corner`) are
  [`extract.md`](extract.md)'s, "Parasitic coefficients from a file".
- `--resistance-temperature-c` / `--resistance-tempco-file` (issue #12122) —
  given together, passed through to `klt extract --parasitics`: every sheet
  and via/contact resistance of the extracted leg is evaluated at that
  temperature from the caller's per-layer coefficients, before the resistance
  graph and `--resistance-network` are solved. Set it to the temperature the
  testbench simulates at: the written resistors carry no `tc1`/`tc2`, so one
  run holds at one temperature, and a corner grid over temperature needs one
  `klt pex` run per temperature. The schematic leg is not touched. Echoed as
  `extraction.resistance_temperature`. If any roles have no coefficient, one
  run-level warning names all the roles held at reference, including on a dry
  run. The file format, range and refusals are described in [`extract.md`](extract.md#parasitic-resistance-at-a-temperature---resistance-temperature-c-issue-12122).
- `--mom-rlc-net` / `--mom-rlc-resistance-ohm` / `--mom-rlc-capacitance-ff` /
  `--mom-rlc-inductance-nh` — passed through to `klt extract --mom-rlc-net`
  (issue #988, Epic #709 Phase 3a). Substitutes a caller-supplied,
  directly-solved R/L/C for one named net -- e.g. the output of a separate
  [`klt mom`](mom.md) run against that net's real geometry -- in place of
  this extraction's own Phase 1/2 lumped-RC/coupling-C value for that net,
  so the re-simulated extracted-side testbench (and the resulting `delta[]`
  rows) reflect a MoM-grade parasitic on exactly the net a caller has
  singled out as critical. `--mom-rlc-net` requires at least one of the
  other three; `--mom-rlc-inductance-nh` is purely additive (there is no
  inductance term in the default model to replace). Off by default --
  byte-identical to before this feature existed. See
  [`extract.md`](extract.md)'s "Substitute a caller-supplied `klt mom` R/L/C
  for a critical net" section.
- `--dry-run` — validate the invocation and print its expansion without
  extracting or simulating anything (issue #5464), the `klt pex`
  counterpart of [`sim.md`](sim.md)'s `klt sim --dry-run` (issue #3064).
  Exits `0` when everything it can check is valid, `1` with the normal
  error envelope otherwise. Refused with `--submit-only` / `--attach`, the
  same pair `klt sim --dry-run` refuses -- including the **bare** `--attach
  MANIFEST --dry-run` form, which is refused before anything is collected or
  written (`--dry-run` is never recorded in a manifest and never taken from
  one; see "Bare `--attach`" above). See "Validating an invocation
  without running it (`--dry-run`)" below.
- `--check <report.json>` — **re-verify a finished report's recorded inputs
  without running anything** (issue #10806): re-hash the layout, each
  testbench's request, netlist and schematic netlist, the reference netlist
  and any `--parasitics-file` against the working tree and compare each with
  the digest the report recorded (no engine, PDK or network). Takes the report as its own
  argument: no `<layout>`, `<testbench>` or `--deck`. Exits `0` match, `3`
  drifted, `1` unreadable report, and writes nothing. The `klt pex`
  counterpart of [`sim.md`](sim.md)'s `klt sim --check` (issue #5821). See
  "Re-verifying a committed report (`--check`)" below.
- `--format` — `text` (default, a human-readable pass/fail summary) or
  `json` (this command's own JSON envelope, see below).

## What it does

1. **Extract.** Runs `klt extract <layout> --deck <deck> --parasitics`
   (`src/klayout_tools/extract.py`'s `run_extract`, `parasitics=True`
   always) — the same first-order lumped-RC extraction `klt extract
   --parasitics` already ships (one series R per net terminal plus one
   ground C per net, from the deck's curated sheet-resistance/capacitance
   table; issue #760's vertical-overlap coupling capacitance included). `klt
   pex` has no schematic-equivalent-only mode — use `klt extract` directly
   for that.
2. **Re-simulate, per testbench, both sides.** For each `<testbench>`:
   - **Schematic side** — `klt sim <testbench>` exactly as authored, no
     modification at all (AC #2: "reusing the existing testbench
     conventions, no parallel testbench format").
   - **Extracted side** — a generated copy of the testbench's `netlist` body
     with its `.include`/`.inc` DUT reference re-pointed at the freshly
     extracted netlist (see "The DUT `.include` swap" below), run via `klt
     sim` with `netlist_source: "extracted"` set — the same field
     [`sim.md`](sim.md#post-layout-verification-netlist_source) already
     defines for exactly this purpose, not a parallel mechanism.
3. **Diff.** Every `(corner_id, measurement name)` pair present in the
   extracted-side response's `corners[]` is matched against the
   schematic-side response's corresponding corner/measurement and emitted as
   one `delta[]` row — see "Response" below.

## The DUT `.include` swap

Request-relative `options.osdi_preload` paths use the testbench request's
directory on every simulation leg, including when `--outdir` moves the
generated requests. The executing host resolves literal `$PDK_ROOT/` and
`${PDK_ROOT}/` entries using the same rules as `klt sim`.

A `klt sim` request's `netlist` field is one file with no built-in
distinction between "the DUT" and "the stimulus" (see
[`sim.md`](sim.md#netlist-convention-a-circuit-body-not-a-full-deck)).
[`extract.md`](extract.md#verified-compatible-with-klt-sims-netlist-convention)
documents the resolution already in use for a `klt extract`-produced
netlist: *"a thin testbench `.include`s the extracted file, instantiates the
`.subckt`, and adds the sources, and that testbench is the `klt sim`
`netlist`."*

`klt pex` leans on that same convention for the schematic side too — each
`<testbench>`'s `netlist` file is expected to `.include`/`.inc` a separate
schematic-equivalent DUT file (hand-written, or generator-produced, sharing
the extracted netlist's `.SUBCKT <top> <pins...> ... .ENDS <top>` interface)
rather than inlining the DUT's own devices directly:

```spice
* testbench.spice
.include "schematic_dut.spice"
.model res_generic_po r
Vdd RA 0 DC 1.8
Xres RA RB RES
Rload RB 0 1k
```

For the extracted-side run, `klt pex` rewrites *only* that one
`.include`/`.inc` line to point at the extraction's own written netlist —
every source, load, `.model` card, and measurement in the testbench is
byte-identical between the two runs. That rewritten line always names an
**absolute path** to the extracted netlist (issue #1525), regardless of
whether `-o`/`--outdir` were themselves given as relative or absolute paths:
each `klt sim` corner runs `ngspice -b` from a corner-scoped working
directory nested under `--outdir`, which resolves a relative `.include`
against *that* directory rather than the original invocation's `cwd` — an
absolute extracted-netlist path sidesteps that mismatch entirely. A
testbench with no `.include`/`.inc`
directive at all has no single swap point this command can use without also
parsing/rewriting device cards, which is out of scope — it is refused up
front with a clear error, not partially run.

### Exactly one `.include`/`.inc` line is required

A testbench body carrying **two or more** `.include`/`.inc` directives is
likewise refused up front (exit `1`), with an error naming every matched
line and its 1-based line number:

```
testbench netlist has 2 `.include`/`.inc` directives (line 2: `.include
"design.ngspice"`; line 3: `.include "schematic_dut.spice"`) -- klt pex swaps
exactly one of them for the extracted netlist and cannot tell which one is
the DUT ...
```

Which of several included files is "the DUT" is not inferable from the
directive alone. A testbench that also includes, say, a PDK's global
switch-parameter file (gf180mcu's `design.ngspice`) ahead of its DUT is
entirely legitimate ngspice — but before this was an error, `klt pex`
swapped the **first** matching line, silently re-pointing that file at the
extracted netlist, leaving the real schematic DUT in place on both sides,
and reporting the wrong `reference_netlist` (issue #1030).

Keep exactly one `.include`/`.inc` line: it is the swap point. Do **not**
fold another included file into that DUT netlist. The line is replaced by
the extracted netlist for the extracted-side run, so anything folded into
the schematic DUT file is present on the schematic side only — a PDK
switch-parameter file (needed by the corner `.lib` sections on both sides)
would then be missing from the extracted run, which fails with errors such
as `Undefined parameter`. Content both legs need must instead be inlined
into the testbench body (for example as a `.param` card). If that is not
possible, the testbench cannot be represented by the current request shape.

### Several drawn cells in one testbench: which route to use

A testbench may instantiate **two or more drawn cells that are separate tops
in the layout** — the common shape being a link bench: a driver cell, a
declared channel model and a receiver cell in one netlist, measuring an
end-to-end quantity such as an eye opening, an edge-to-edge delay or a
crossing level. No single `--top` below the full array covers such a bench.

**The first-class route is a repeatable `--top`**
([#5494](https://github.com/2AMLogic/klayout-tools/issues/5494)): `--top A
--top B` extracts each cell on its own, concatenates the results into the one
`-o` netlist, and re-points the testbench's single DUT `.include` at that
combined file — so the exactly-one-`.include` rule above is untouched and one
envelope discloses every extracted cell. See ["Several drawn tops in one
run"](#several-drawn-tops-in-one-run---top-a---top-b) for the contract, the
`tops` field and the flags that mode refuses.

Three other routes remain, and are the ones to reach for when the bench needs a
flag multi-top refuses:

- **One end extracted, the other schematic.** Extract the driver and leave
  the receiver schematic, then the reverse. Each run is a legitimate
  measurement of *that end's* parasitics, and is reported as such. The two
  one-ended deltas do **not** compose into the both-ends figure — parasitic
  effects at the two ends interact through the channel, so their separately
  measured deltas are not additive.
- **Extract a top that contains both.** If a cell above the two exists, name
  it `--top`. The cost scales with that containing top, not with the two
  cells the bench uses: for an array, that is the whole array (thousands of
  devices across a full corner matrix of a long transient) for no additional
  row coverage, since the per-cell extractions already match LVS. It is
  nonetheless **the** route for a `mixed-signal` block's item-7 claim, which
  needs what crosses the boundary: declare the placed digital cell with
  [`--digital-in-place`](#a-switching-digital-block-beside-the-analog-cell---digital-in-place).
- **Compose `--extract-only` with `--measure-command` across two runs.** This
  also produces a both-ends-extracted leg, at the cost of moving deck
  construction to your harness, and is the route when the bench needs
  `--measure-command` (which a multi-top run refuses). See immediately below.

#### A both-ends-extracted leg via `--extract-only` + `--measure-command`

`--extract-only` and `--measure-command` are mutually exclusive *within one
run* (combining them is exit `1`). Across **two** runs they compose:

1. **Run 1** — `klt pex <cell-B-layout> --deck <deck> --extract-only -o
   b_extracted.spice`. This extracts the second cell and writes a usable
   parasitic-annotated netlist, with no measurement leg and nothing fake in
   `delta[]` (`status: "not_checked"`, exit `4` — see `--extract-only` above).
2. **Run 2** — `klt pex <cell-A-layout> --deck <deck> --measure-command
   '<harness>' --reference-netlist a_schematic.spice`. The harness builds the
   whole link deck itself from the path it is handed, and picks the second
   cell per leg by reading `$KLT_PEX_SIDE`: schematic B when the side is
   `schematic`, run 1's `b_extracted.spice` when it is `extracted`.

Because `klt pex` hands the harness only a netlist path and compares whatever
the two legs report, the resulting `delta[]` row is a genuine
both-ends-schematic vs. both-ends-extracted comparison, computed by `klt pex`
itself (the caller supplies the measurement, never the comparison — see
"What this mode does *not* loosen").

**The caveat is a disclosure gap, and it is the reason this is a workaround
rather than the feature.** Run 2's envelope describes **only its own
`--top`**: `extraction` (including `device_count`/`net_count`),
`body_bias`, `provenance` and `layout` all cover cell A alone, and
`model_mismatch` compares cell A's two netlists only. Cell B's extraction is
disclosed nowhere in that envelope — its only record is run 1's own
`--extract-only` envelope, which a reader must be pointed at separately.
Keeping the two legs' decks comparable is likewise the harness's
responsibility, not this command's (`pin_count_mismatch`,
`flat_dut_mismatch` and `pin_order_mismatch` are always `null` in
`--measure-command` mode).

That disclosure gap is exactly what the repeatable `--top` above closes: a
multi-top run reports every extracted cell in one envelope (`tops[]`). Prefer
it unless the bench needs one of the flags that mode refuses.

### That one line must plausibly name the DUT

Even with exactly one `.include`/`.inc` line, that file must itself
plausibly *be* a DUT (issue #1255). A testbench whose sole `.include`
happens to name a shared corner/parameter file — for example, because the
testbench's own DUT is netlisted as discrete device-level primitives
written directly in the testbench body (to break a feedback loop a
black-box DUT doesn't expose a port for), leaving only an unrelated
`.include` in the file — used to be silently swapped in as if it were the
DUT: the run completed with `status: "pass"`, `reference_netlist` naming a
file that was not the DUT at all, and an empty (or spurious) `delta[]` — a
vacuous pass, not an error. This is now a hard, up-front error (exit `1`),
before either side ever simulates:

```
testbench 'testbench.json': its single `.include`/`.inc` directive names
'/abs/path/design.ngspice', but that file declares no `.SUBCKT` and no
circuit element of its own -- it parses as parameter/model/corner-file
content only, so it cannot be the DUT klt pex is meant to swap for the
extracted netlist (issue #1255). ...
```

The check is deliberately permissive about *how* the DUT is written: both a
`.SUBCKT`-wrapped file and a flat file (bare device cards, no wrapper — see
"Flat schematic DUT vs `.SUBCKT`-wrapped extraction" below) pass it; only a
file with no circuit content at all — pure `.param`/`.model`/`.lib`/comment
lines — is rejected. If the DUT's own devices are written directly in the
testbench body instead of `.include`d as a separate file, `klt pex` cannot
re-point at the extracted netlist without also rewriting those device
cards, which is out of scope: rewrite the testbench so its single
`.include`/`.inc` line names the schematic DUT file itself.

### The pin lists must match: `pin_count_mismatch`

Because the testbench's own `X...` instantiation line is reused
byte-identically on both sides, the schematic DUT's `.SUBCKT <top>
<pins...>` header and the extracted netlist's must declare the **same number
of pins**. When they do not — the common case being a deck whose extraction
promotes a device-body/substrate-tap net (or any other physical net a
hand-written schematic subcircuit never models) to a top-level pin — a
strict-enough ngspice would refuse the extracted-side deck outright:

```
Too few parameters for subcircuit type "res" (instance: xxres)
    Simulation interrupted due to error!
```

`klt pex` never actually needs ngspice to say so, though: it detects the
mismatch **statically and pre-flight**, comparing the schematic DUT's and
the extracted netlist's `.SUBCKT` headers for the specific subcircuit `klt
extract` wrapped its output in, *before* either side ever simulates (issue
#1041) — the same comparison ngspice's own elaboration would otherwise make,
done in Python instead of relying on the engine to make and report it. This
is **engine-independent**: it fires identically whatever ngspice version is
installed, rather than depending on the engine actually rejecting the
mismatched deck (see "Detection is engine-independent" below for why that
distinction matters). It reports the mismatch **by name** rather than
leaving it buried in a per-corner `ngspice.log` artifact (issue #1030). The
run is not aborted: the JSON report is still emitted, with

- one `delta[]` row per schematic-side `(corner, measurement)` carrying
  `extracted_value: null`, `delta_pct: null`, `status: "error"` — so a
  caller still gets a per-corner report of exactly which rows have no
  trustworthy extracted value, and the extracted-side simulation is skipped
  entirely for every testbench (it cannot produce a trustworthy value
  either way), and
- a top-level `pin_count_mismatch` block naming both sides' netlists, their
  `.SUBCKT` pin lists and counts, and a `detail` sentence:

```json
"pin_count_mismatch": {
  "subcircuit": "RES",
  "schematic": {
    "netlist": "/abs/path/schematic_dut.spice",
    "subcircuit": "RES",
    "pin_count": 2,
    "pins": ["RA", "RB"]
  },
  "extracted": {
    "netlist": "/abs/path/top.spice",
    "subcircuit": "RES",
    "pin_count": 3,
    "pins": ["RA", "RB", "VSUBS"]
  },
  "ngspice_message": null,
  "detail": "the extracted netlist declares `.SUBCKT RES` with 3 pins (RA, RB, VSUBS) but the schematic DUT declares 2 (RA, RB) -- ..."
}
```

The exit code is `4` (a `delta[]` row errored), not `1` — the command ran,
it just has no trustworthy extracted-side value to report. `--format text`
prints the same block. On every run whose extracted side actually
simulated, `pin_count_mismatch` is `null`.

**A reactive fallback remains for what the static check cannot see.** The
pre-flight comparison above is scoped to the *instantiated* subcircuit
(`klt extract`'s own top-cell name) specifically, so it never false-positives
on an unrelated helper `.SUBCKT` of a different pin count elsewhere in
either netlist — but it also cannot catch a mismatch it has no name to
compare, e.g. the schematic DUT declaring its subcircuit under a name the
extracted netlist does not share, or an unreadable header. For those cases,
`klt pex` still falls back to inferring the mismatch reactively, from
ngspice's own refusal once an extracted-side run has already come back with
no measured value at all (issue #1030's original detection) — carrying
ngspice's own line (`ngspice_message`, non-`null` in that case) when the
corner kept its log artifact via `options.keep_artifacts`. Either path
populates the same `pin_count_mismatch` shape, so a caller does not need to
know which one fired; only `ngspice_message` tells you (`null` when the
pre-flight check caught it, ngspice's own text when the reactive fallback
did). The reactive fallback is gated on "nothing at all came back", so a
passing (or merely limit-failing) run can never pick up a false-positive
diagnostic from it.

**Detection is engine-independent.** Because the pre-flight check compares
the two `.SUBCKT` headers directly rather than waiting for ngspice to reject
the deck, behaviour is identical on every ngspice version — including
ngspice 42 (what Debian/Ubuntu `apt` currently ships, `42+ds-3build1`,
including in this repo's CI), which is measurably laxer than ngspice 46 and
silently accepts many pin-count mismatches instead of rejecting them (an
extra pin, or fewer pins than declared), simulating to completion with the
extra/missing terminals left dangling. Before this pre-flight check existed,
that meant a `status: "pass"` with `pin_count_mismatch: null` and **silently
wrong** extracted values on exactly the ngspice version most users and CI
actually run — the pre-flight check closes that gap by never depending on
ngspice's own strictness in the first place.

**Fixing a real mismatch is the caller's job, for now.** Give the schematic
subcircuit the same pin list as the extracted one, or extract with a
`--top` cell whose interface matches. A general bridging mechanism (a
caller-supplied `--pin-map`, or an explicitly-named wrapper subcircuit —
compare `klt lvs`'s [`hints.equivalent_pins`](lvs.md)) is deliberately out
of scope here: this reports the mismatch, it does not paper over it.

### Choosing which net becomes a pin

`--pins` names the port set, but flat extraction decides *which net a
promoted pin is* by string: a promoted net matches `--pins` when **any one**
of its comma-joined component labels is in the set. That is the right
behaviour for a body tap the schematic never modelled, and the wrong one for
a block composed by `klt gen-compose` from pre-verified macros, whose top's
port labels are drawn in the compose-created routing sub-cell while the
placed macros bring their own pin labels along. When one of those macro
labels spells a top-level port name on a net that is not that port,
`klt pex top.gds tb.json --deck sky130 --top top --pins <the ports>` writes a
`.SUBCKT` with **more** pins than were declared — the macro's net is promoted
too — and every `delta[]` row returns `error` with `pin_count_mismatch`
(issue #9556). With `--rename-declared-pins` the extra net is refused the
declared name with a `declared_pin_rename_collision` warning and keeps its
joined name; without it the supply nets come out under the macros' own
labels (`VDD|vdda`, `GND|vssa`).

Three more controls decide the same question, each forwarded to the DUT
extraction with the syntax and semantics it has on
[`extract.md`](extract.md), and each echoed under `extraction`:

| Control | Which net is a pin | Use it when |
| --- | --- | --- |
| `--top-cell-pins` ([#291](https://github.com/2AMLogic/klayout-tools/issues/291)) | Only labels drawn directly in the top cell. | A hand-drawn top; **not** a composition, whose labels necessarily sit one level down. |
| `--def-pins <routed.def>` ([#1390](https://github.com/2AMLogic/klayout-tools/issues/1390)) | The DEF `PINS` section's names, matched per net like `--pins`. | A `klt place-and-route` layout that has that DEF. |
| `--pin-source-cells <cell>[,<cell>...]` ([#1513](https://github.com/2AMLogic/klayout-tools/issues/1513)) | Labels whose own cell is named, resolved by probing each label's position rather than by its string. | A composed block with no governing DEF — the case above. |

So the block above is bound by:

```bash
klt pex top.gds tb.json --deck sky130 --top top \
  --pins <the ports> --rename-declared-pins --pin-source-cells <the ROUTE cell>
```

which writes the `.SUBCKT` with exactly the declared pins — the extraction
the block's LVS report was graded on. `--pin-source-cells` applies after
`--pins`/`--def-pins`, so it can only further restrict; an unknown cell name
is not an error, it demotes **every** pin (extraction's own warning, which
`klt pex` does not carry — the resulting zero-pin `pin_count_mismatch` is
the symptom). The `--device-only-leg` extraction receives the same
controls, so its `.SUBCKT` declares the same interface. Under
`--engine klayout-runset` every one of the three is refused by name — see
["Runset engine"](#runset-engine-a-device-family-only-the-pdk-runset-recognises---engine-klayout-runset).

### Flat schematic DUT vs `.SUBCKT`-wrapped extraction: `flat_dut_mismatch`

`pin_count_mismatch` above assumes the schematic DUT itself declares a
`.SUBCKT` header — it compares two interfaces. A schematic DUT netlisted
**flat** (no `.SUBCKT`/`.ENDS` wrapper at all — e.g. because an EDA tool
netlisted it as a standalone top-level schematic, with the testbench
relying on the DUT's own internal nodes being ordinary top-level nets) is a
different, adjacent condition (issue #1255, Gap 2): `klt extract`'s output
is **always** `.SUBCKT`-wrapped, so swapping a flat schematic `.include`
for the wrapped extracted netlist silently disconnects every testbench
source/probe from the DUT — `klt pex` only re-points the `.include`/`.inc`
line, it never adds an `X...` instantiation of the newly-wrapped
subcircuit.

Like `pin_count_mismatch`'s own pre-flight check, this runs once, from the
two netlists' own text, *before* either side ever simulates — unlike
`pin_count_mismatch`'s *reactive fallback* (only ever consulted once an
extracted-side simulation attempt has already come back with nothing
measured), which cannot apply here at all: the flat schematic DUT declares
no `.SUBCKT` interface for the pre-flight check (or the fallback) to compare
in the first place, so a flat-vs-wrapped mismatch needs its own proactive
check. That matters because a flat-vs-wrapped mismatch does not reliably
fail loudly — a testbench with no `.ic`/similar card referencing the
now-disconnected nodes may simply simulate the disconnected fixture to
completion and report a plausible-looking but physically meaningless number
for a measurement that happens to be well-defined on the stimulus side
alone, exactly the failure mode `pin_count_mismatch`'s reactive fallback's
"nothing measured came back" gate cannot catch.

When it fires, the extracted side is never even attempted (so
`pin_count_mismatch` stays `null` — the two diagnostics are mutually
exclusive), and the report carries the same per-corner `delta[]` shape as a
`pin_count_mismatch` run (`extracted_value: null`, `status: "error"`) plus
a top-level `flat_dut_mismatch` block, in the same shape as
`pin_count_mismatch` (`subcircuit`, `schematic`/`extracted` per-side detail,
`ngspice_message` — always `null` here, since no engine is ever invoked —
and `detail`):

```json
"flat_dut_mismatch": {
  "subcircuit": "RES",
  "schematic": {
    "netlist": "/abs/path/flat_dut.spice",
    "subcircuit": null,
    "pin_count": null,
    "pins": null
  },
  "extracted": {
    "netlist": "/abs/path/top.spice",
    "subcircuit": "RES",
    "pin_count": 2,
    "pins": ["RA", "RB"]
  },
  "ngspice_message": null,
  "detail": "the schematic DUT (...) declares no `.SUBCKT` at all -- ..."
}
```

Exit code `4`, same as `pin_count_mismatch`. With `--flatten-schematic` a
fragment DUT is wrapped for you (see "Flattening a hierarchical schematic
DUT"); otherwise fix by wrapping the schematic
DUT in a matching `.SUBCKT ... .ENDS` (with the same top-level pin list
`klt extract` produces), so the testbench's own instantiation line can be
reused unmodified on both sides — the same convention `pin_count_mismatch`
already requires.

### Pin order must match: `pin_order_mismatch`

The testbench's positional `X...` line is reused on both legs, so the
*order* of the pins matters as well as their count. `klt extract` writes its
`.SUBCKT <top>` header deterministically (real ports first, then parasitic
references, each alphabetical, then any pins `--tie-declared-pins` or
`--resistance-network` adds); a schematic DUT declares pins in symbol
order. When both headers declare the top subcircuit with the same number of
pins and the same pin set (compared case-insensitively) but a different
sequence, `pin_count_mismatch` and `flat_dut_mismatch` are both `null` and
the extracted leg would otherwise simulate with signals on the wrong pins and
report meaningless deltas.

`klt pex` detects this statically, before either leg simulates, and reports
a top-level `pin_order_mismatch` block in the same shape as
`pin_count_mismatch` (`subcircuit`, `schematic`/`extracted` per-side detail
with `pins` in declared order, `ngspice_message` — always `null`, no engine
is invoked — and `detail`). It is mutually exclusive with `pin_count_mismatch`
and `flat_dut_mismatch`, and always `null` in `--measure-command` mode.

**Exit behaviour.** Identical to its siblings: the extracted leg is skipped,
`delta[]` rows carry `extracted_value: null` and `status: "error"`, the
report `status` is `"error"`, and the exit code is `4`. Each row's
`error` names the extracted side, the `execute` stage, the
`pin_order_mismatch` code, and the diagnostic's `detail`. Fix by wrapping the
schematic DUT in a `.SUBCKT` that declares the pins in the extracted order
(shown in the block), so one instantiation line is valid for both legs — or
pass [`--bind-pins-by-name`](#binding-the-duts-ports-by-name---bind-pins-by-name),
which reorders the simulated copy of the extracted header for you. Without
that flag `klt pex` binds by position and reorders nothing.

## Binding the DUT's ports by name (`--bind-pins-by-name`)

`klt extract` orders the extracted `.SUBCKT` header by its own rule, adds the
parasitic substrate reference (`vsubs`) as a port, and may reorder the header
when a layout change alters connectivity. `--bind-pins-by-name` (issue #11157)
lets one testbench, written in the **schematic's** port order, drive both legs:

```console
$ klt pex layout.gds tb.json --deck asap7 --top inv --bind-pins-by-name
```

Each extracted leg (the `--device-only-leg` one included) simulates a copy of
its netlist, `<outdir>/dut.<side>-dut.by-name.spice`, whose top `.SUBCKT`
header lists the schematic DUT's ports, by name (case-insensitively), in the
schematic's order. Only the header changes, so node names and hierarchy paths
(`xdut.<net>`) are the same as without the flag. The schematic subcircuit is
the one named by the layout top, or by `--schematic-top`.

**The substrate reference.** A substrate net of this extraction (`vsubs`, or a
`vsubs_iso<n>` variant) that is a port of the extracted netlist and not of the
schematic is taken out of the header and tied to **node `0`** inside the
subcircuit, by an `R<net>_portbind <net> 0 0.001` card (the hard-tie resistance
`--substrate-tie-ohms 0` writes). No schematic or testbench edit is needed. The
tie is hard: for such a port it overrides the resistance in
`extraction.substrate_dc_tie`, so `--substrate-tie-ohms` has no practical
effect on it. To drive the substrate yourself, declare `vsubs` as a port of the
schematic DUT: it is then bound by name like any other, and the extracted leg's
substrate follows the node your instance line connects to it (a `vsubs` port is
never also declared `.GLOBAL`, issue #11838 — but a testbench that declares
`.global vsubs` itself overrides the port). On ASAP7 the NMOS body is `vsubs`, so this
tie is also the NMOS body bias: with it, NMOS bodies sit at 0 V.

**Everything else must match.** Any other port present on only one side, a
port name repeated on one side, or a schematic DUT with no `.subckt <top>` of
its own (a flat fragment, which has no port names) fails the run before either
leg simulates, with `error.code: "pin_name_mismatch"` naming the ports on each
side. Names are compared against the netlist the extracted leg simulates: on
ASAP7 the BSIM-CMG adaptation spells KLayout's `VDD$1` as `VDD_1`.

Under the flag `pin_count_mismatch`, `pin_order_mismatch` and
`flat_dut_mismatch` compare the bound copy, so a binding that succeeds leaves
them `null`. The report adds `port_binding`, describing the parasitic
extracted leg: `{mode: "name", subcircuit, schematic_pins, extracted_pins,
grounded_ports}`. It is absent without the flag. `netlist` and
`extraction.netlist_sha256` still identify the extraction as written.

The flag needs testbench mode and a single `--top`. `--dry-run` checks that the
schematic DUT declares the subcircuit and lists `bind_pins_by_name` in
`not_checked[]`, because the port sets need the extracted header. A
`--submit-only` manifest records the flag, and `--attach` with a different
setting is refused (`resume_fingerprint_mismatch`).

## Several drawn tops in one run (`--top A --top B`)

`--top` is repeatable
([#5494](https://github.com/2AMLogic/klayout-tools/issues/5494)). With two or
more values this command extracts **each top on its own** and concatenates
the results into the one `-o` netlist, which therefore defines a `.SUBCKT`
per top. The testbench's single DUT `.include` is re-pointed at that one
combined file, so the testbench's own unmodified `X...` lines instantiate
each cell by name on both legs.

**What this is for.** A link bench instantiates two or more cells that are
*separate tops in the layout* — a driver cell and a receiver cell, say, with
a declared channel model between them. There is no single `--top` below the
full array that covers both, so before this mode a both-ends-extracted leg
could not be produced at all: a caller had two one-ended runs, whose deltas
do not compose into the both-ends number, or an array-sized extraction paying
array-sized simulation for two cells' worth of coverage. The row
([`design-evidence-tiers.md`](../design-evidence-tiers.md) item 7, post-layout
verification) was a declared gap rather than a measured number.

```bash
klt pex link.gds link-bench.json --deck sky130 \
  --top driver_cell --top receiver_cell \
  -o link-extracted.spice --format json
```

### What a multi-top run requires

- **The schematic DUT must declare a `.SUBCKT` for every `--top`.** The one
  `.include`d DUT file is swapped for the one combined extracted netlist, so
  a `--top` the schematic does not model would leave the schematic leg
  instantiating an undeclared subcircuit while the extracted leg ran fine —
  a comparison between a broken deck and a working one. A missing one is an
  exit-`1` error naming the cell, raised **before any simulation** (and
  before the flat-schematic-DUT diagnostic, whose "declares no `.SUBCKT` at
  all" message is strictly less actionable here).
- **The exactly-one-`.include` rule is untouched** (#1030, #2871). One
  `.include`, one swap point, one `reference_netlist` — the "which include is
  the DUT" ambiguity never reopens. Several `.include` lines matched to tops
  by `.SUBCKT` name was considered and rejected: it relaxes that rule to gain
  nothing the combined file does not already give.
- Each curated extraction must be flat. A FinFET top that retains a device
  hierarchy requires a single-top run.
- **Each `--top` must name a different cell.** A repeated name is a usage
  error (case-insensitively — ngspice is case-insensitive about subcircuit
  names): extracting one cell twice would write two identical `.SUBCKT`
  blocks into the combined netlist and double-count its devices and nets.

### What it does *not* do

**Each top is extracted independently — no parasitics are modelled *between*
tops.** Inter-cell routing capacitance, coupling between a driver's output
net and a receiver's input net, and any shared-supply IR interaction across
the two extractions are all absent, exactly as they would be from two
separate single-top runs. This mode makes the both-ends leg *possible*; it
does not make it a full-array extraction. If the inter-cell interconnect
matters for the row you are measuring, extract the enclosing cell as a single
top instead.

Each top's extraction is otherwise *identical* to what a single-top run with
the same flags would produce: same deck, same PDK, same `--pins`,
`--top-cell-pins`, `--def-pins`, `--pin-source-cells` (each applies to every
top, issue #9556), `--critical-net*`, `--distributed-rc`, `--label-layer`,
`--device-model`, `--deck-option`, `--substrate-tie-ohms`, `--parasitic-variant`
and `--resistance-graph*` treatment, same synthesized substrate DC reference
(issue #1263, one per extraction). `--pins` applies to every top as the
per-net membership set it already is, so **the union of the tops' pin names
is the natural value**: each top keeps its own declared pins promoted and
demotes its own extra labelled nets. A declared name matching no promoted net
in a given top's extraction produces that extraction's ordinary warning, not
an error.

**The substrate DC tie is one resistor per extracted top, and they sit in
parallel** (issue #5997). The "one per extraction" reference above is an
`Rvsubs_dctie vsubs 0 <R>` card *inside* each top's `.SUBCKT`, with `R` the
`--substrate-tie-ohms` value. Concatenating keeps every tie card as written
(see "The combined netlist" below), and every top's substrate reference is
either the one global `vsubs` or a port the testbench connects there, so the
combined netlist carries no single substrate tie of its own: a testbench gets
**one `<R>` tie per *instantiated* extracted cell**, all on the same `vsubs`.
For a positive
`R`, `N > 0` live instances and no other substrate DC path, the bench sees
`R / N` — and `N` is the number of `X...` instances the bench draws, not the
number of `--top` flags. Measured in ngspice 47 on a `--top RESA --top RESB`
run with `--substrate-tie-ohms 1e6`: the current into a 1 V `vsubs` was 1 µA
with `RESA` alone or `RESB` alone, 2 µA with one `RESA` and one `RESB` or
with two `RESA`, and 3 µA with two `RESA` and one `RESB`. This is the
single-top contract unchanged — one tie per instantiated cell; what the mode
adds is the further cells whose ties join the same `vsubs`. At the default
`1e12` it is immaterial (a DC reference only, issue #1263); a caller who sets
`--substrate-tie-ohms` deliberately to model a real tie should expect `R / N`
for the bench's own `N`.

### The combined netlist

Written by `klt pex` itself (not by `klt extract`), to `-o` — or to the same
default a single-top run uses, `<layout>` with its extension replaced by
`.spice`. Each top's own extraction is staged first, under
`<outdir>/tops/<NN>-<cell>.spice` (ordinal-prefixed in `--top` order), and
the combined file is written **only once every extraction has succeeded** —
so a failed extraction names the top that failed and leaves `-o` untouched,
never half-written.

The same text is also written to `<outdir>/extracted-dut.combined.spice`, and that
copy is what the run itself reads, hashes and simulates
([#11583](https://github.com/2AMLogic/klayout-tools/issues/11583)). The run
holds a lock on its `--outdir`, not on `-o`: runs with different `--outdir`s
and no `-o` all publish to the same `<layout>.spice`, which then holds the
netlist of whichever wrote last. The report's `netlist` names `-o` and
`extraction.netlist_sha256` identifies the bytes this run simulated; the
pin and DUT mismatch blocks name the copy.

The combined file is the per-top files concatenated in `--top` order, with
these edits:

- A `klt pex` title comment on line 1 naming the mode and the tops. SPICE
  reads line 1 as the deck title whatever it holds, and `klt extract`'s own
  output already opens with a comment line.
- A **repeated `.GLOBAL` card is commented out** rather than emitted twice.
  Each extraction emits one for the synthesized substrate identities that are
  not its ports (issue #1503), so two extractions of the same PDK can repeat
  the identical card. The first occurrence is kept; a later card declaring a *different*
  net set is new information and is kept too. The dropped card is left in the
  file as a comment saying so, so the artifact is self-describing. (ngspice
  47 does in fact accept the repeated card; the de-duplication is kept as
  engine-independent hygiene, and is covered by its own test.)
- A substrate name that is **global in one top and a port of another** would
  give the port top's port no effect: `.GLOBAL` covers the whole deck and
  ngspice resolves it ahead of a formal port. The port is renamed in the
  subcircuit that lists it (issue #11838), at node positions only:

  ```spice
  .SUBCKT INV A VGND VPB VPWR Y Y$1 vsubs__port
  Rvsubs_dctie vsubs__port 0 1e+12
  ```

  Instance lines bind positionally, and no card is added, so every top behaves
  as it does when extracted alone, whatever `--substrate-tie-ohms` says. A
  testbench drives or ties top-level `vsubs` for the port-less top, and
  connects the port top's last pin to whatever node it chooses. Cell names are
  never renamed. `--bind-pins-by-name` does not apply to a multi-`--top` run,
  and `pin_order_mismatch` uses the writer's per-subcircuit rename map to
  compare renamed ports under their original names. Literal port names
  ending in `__port` keep their spelling in the comparison.
  `extraction.substrate_dc_tie` then reads `node_scope: "mixed"`, each
  `nets[].scope` says which is which, and a renamed port's entry adds
  `deck_node` (`"vsubs__port"`). When the tops agree (all ports, or all
  global) nothing is renamed.

### Pre-flight diagnostics run once per top

`pin_count_mismatch`, `flat_dut_mismatch` and `pin_order_mismatch` are
computed **per `--top`**, against the combined netlist. They already take the
subcircuit as an argument, so each check is scoped to one top's header and
cannot false-positive on another's. The same mutual exclusion holds per top as
for a single-top run, and a firing diagnostic skips the extracted leg and
exits `4` exactly as it does for one top.

### The `tops` field, and what the singular fields mean

The response gains **one additive field, `tops`**:

- `null` on a zero- or one-`--top` run. Every other field is unchanged there —
  which is what keeps this additive under
  [`json-contract.md`](../json-contract.md): no existing field changes type or
  meaning, and a reader that does not know about `tops` is unaffected.
- On a multi-top run, one block per `--top` **in `--top` order**:
  `{top, netlist, extraction, body_bias, pin_count_mismatch,
  flat_dut_mismatch, pin_order_mismatch, provenance}`. Each sub-block is in
  the same shape as the top-level field of that name, built by the same code,
  so anything that can read the top level can read one of these. `netlist` is
  that top's own staged extraction, not the combined file.

The existing **singular** fields keep describing *the combined netlist the
extracted leg actually simulated*, and are reduced so they **never read
cleaner than the worst top**:

| Field | On a multi-top run |
| --- | --- |
| `netlist`, `extraction.netlist_sha256` | The combined file. |
| `extraction.device_count`, `extraction.net_count` | Sums over every top. |
| `extraction.substrate_dc_tie` | Each staged extraction contributes its `nets[]` entries in `--top` order. |
| `extraction.parasitic_integrity` | Counters summed, `nets[]` concatenated in `--top` order. Two tops can each own a net of the same name (a supply), so same-named entries can appear twice — `tops[]` is where a net is attributed to its extraction. |
| `body_bias` | `status` is `"unbiased"` if **any** top's is, with the `unbiased_*` entries concatenated in `--top` order. `klt signoff` quotes this block verbatim into its item-7 citation, so losing a second top's floating-body disclosure here is exactly the failure this rule prevents. A `--engine klayout-runset` leg is reduced the same way from each top's own verdict (issue #11088): `unbiased` if any top's is, otherwise `not_assessed` if any top's is — never cleaner than the worst top. |
| `extraction.unsupported_devices` | Concatenated in `--top` order (issue #5523). Unlike its `device_classes` neighbour this is **not** a flag or deck echo — `klt extract` computes it per extracted cell from the marker geometry *that cell* draws — so a clean first top must not hide a flagged second one: the combined netlist really is missing that top's devices. Entries carry no `--top` key; `tops[]` is where one is attributed. |
| `extraction.critical_nets` | Normally the `--critical-net` request echoed back, identical for every top, and then passed through verbatim. With `--critical-net-pattern` / `--critical-net-all` (issue #2974) the echo is the set the pattern *resolved to against that top's nets*, which differs per top — so the combined field is their **union, first occurrence in `--top` order** (issue #5523), naming every net scoped as critical anywhere in the combined netlist. Per-top resolutions are in `tops[]`. |
| `pin_count_mismatch`, `flat_dut_mismatch`, `pin_order_mismatch` | The **first firing** top's block (each already names its own `subcircuit`), `null` only when no top fires. The field keeps its existing meaning: non-`null` still means the extracted leg was skipped. |
| `model_mismatch` | Unchanged in shape — it compares what the reference file and the combined file *contain*. |
| `instance_params_not_carried` | Unchanged in shape — the reference file's call-site parameters the **combined** file's cards of each shared model do not carry. |
| `device_delta` | Unchanged in shape — the reference file's cards against the **combined** file's, with every `--top`'s cards in the extracted side so a second top's values are never left out of the count. |
| The remaining `extraction` echo fields, `provenance` | The first top's. These are this run's own inputs — same layout stream, deck, PDK and flags for every top. Per-top copies are in `tops[]`. |

### Flags refused with two or more `--top`

Each of these is a usage error (exit `1`, `error.code:
"pex_multi_top_unsupported"`) naming the flag, raised **before any
extraction**:

| Flag | Why |
| --- | --- |
| `--flatten-schematic` | Flattens the schematic DUT against one named top cell's extracted interface. |
| `--device-only-leg` | The parasitic-free third leg extracts one top cell. |
| `--tie-net` | Its net names are valid for one extraction only. |
| `--tie-declared-pins` | Its interaction with one shared `--pins` set across several tops' differing interfaces is undefined. |
| `--mom-rlc-net` | Substitutes an R/L/C for one net of one extraction. |
| `--measure-command` | A caller-supplied command measures one netlist per side. |
| `--extract-only` | Reports an extraction with no schematic side, so the per-top `.SUBCKT` pre-flight this mode is built on has nothing to check against. |
| `--schematic-top` | Binds one schematic subcircuit name to one layout top. |
| `--bind-pins-by-name` | Binds one schematic subcircuit's ports to one layout top. |
| `--engine klayout-runset` | Each extraction can emit shared child circuit definitions. Concatenating those netlists can redefine a subcircuit. |
| `--digital-in-place` | Its boundary-path disclosure describes one extraction holding both blocks; between independently extracted tops nothing is modelled. Refused by the declaration itself (see ["A switching digital block beside the analog cell"](#a-switching-digital-block-beside-the-analog-cell---digital-in-place)), so without the `pex_multi_top_unsupported` code. |

These are **refusals, not designs**: each flag is single-top by construction,
and inventing a per-top syntax for every one of them would make this mode's
contract several times larger than the capability it adds. Support for any
individual flag is additive later — file an issue if a real bench needs one.
Every other flag passes through to every top unchanged.

### Recovering a batch run

`--hosts`/`--resume` and `--submit-only`/`--attach` apply to a multi-top run
exactly as to a single-top one
([#11583](https://github.com/2AMLogic/klayout-tools/issues/11583)): a sharded
leg that lost shards is re-run with the same command plus `--resume`, which
re-attaches to the recorded jobs and submits only the lost units; a
`--submit-only` run's manifest is collected by `--attach`, bare or with the
original arguments. Two things carry the `--top` list:

- **The extracted leg's identity is the combined netlist.** A sharded leg's
  resume fingerprint content-hashes every `.include`d file of its deck
  ([#8395](https://github.com/2AMLogic/klayout-tools/issues/8395)), and the
  extracted leg's DUT `.include` names the run's own copy of the combined
  netlist, `<outdir>/extracted-dut.combined.spice` — so a retained
  shard map or completion record written for one `--top` list is refused for
  another's with `resume_fingerprint_mismatch` (nothing of the first list's
  is reused; delete the map or drop `--resume`). Re-extracting the same
  layout with the same `--top` list, in the same order, gives a
  byte-identical combined netlist, so `--resume` and `--attach` accept their
  own run. The schematic leg's inputs do not depend on the list, so its own
  finished results are reused either way.
- **The manifest records `top` as the list.** It lives in the schema-2
  `request` block, so a bare `--attach` restores every top in order; the
  manifest's `extracted_netlist_sha256` is the combined netlist's, so an
  `--attach` whose `--top` list is not the submitted one is refused with
  `resume_fingerprint_mismatch` like any other changed input. That holds for a
  bare `--attach` with `--top` typed on it too.

## A switching digital block beside the analog cell (`--digital-in-place`)

For a `mixed-signal` block, T1 item 7's analog claim is "post-layout
re-verified with the digital block in place": the analog partition's spec
suite re-run on parasitics extracted with the routed digital partition
placed, **while the digital logic switches**
([`../design-evidence-tiers.md`](../design-evidence-tiers.md), T1 item 7).
Before [#10244](https://github.com/2AMLogic/klayout-tools/issues/10244) no
`klt` verb produced that evidence, and a block manifest could only record the
shortfall as a declared gap (#9559). This option produces it, and adds no
extraction engine: it is the *enclosing top* route of ["Several drawn cells
in one testbench"](#several-drawn-cells-in-one-testbench-which-route-to-use)
above, with a declaration the report can be read on. A worked example is
[`examples/signoff/digital-in-place/`](../../examples/signoff/digital-in-place/).

**Geometry: one `--top`.** Place the analog cell and the routed digital cell
under one enclosing cell and name that cell `--top` (a single-top stream
resolves it). One extraction then holds both blocks' nets, so what crosses
the boundary is in the extracted netlist as the parasitic model has it. A
repeated `--top` is refused: nothing is modelled between tops.

**Stimulus: one testbench, both legs.** The schematic DUT declares the
enclosing top's pins and contains both blocks, and the testbench drives the
digital inputs. `klt pex` re-points exactly one `.include` as it always does;
nothing is injected into the extracted leg alone. The digital inputs
therefore switch on the schematic leg too — that leg has no placed digital
neighbour to compare against — and `digital_in_place.stimulus.legs` says what
each leg was given rather than leaving it to be inferred.

**The declaration.**

```bash
klt pex mixed.gds bench.json --deck sky130 --top MIXED_TOP \
    --digital-in-place INV --digital-switch-source Vclk --digital-switch-source Vdata
```

- `--digital-in-place CELL` names the routed digital cell placed under
  `--top`. Supply this option once. A repeated declaration is a usage error.
- `--digital-switch-source NAME` (repeatable, once per source) names the
  testbench `V`-source cards that switch it. Names are case-insensitive and
  the leading `V` may be omitted (`Vclk` or `clk`). Repeated names identify
  one source, reported with its first spelling. Each bench must define
  the source once at unconditional top level. Subcircuits (including ngspice
  `.macro` definitions), library sections and control blocks have their own scope. A conditional definition
  of the named source is refused. Inline comments end at each physical line
  before `+` continuations are joined.

Refused with exit `1` **before extraction**:

- one flag without the other, or a blank cell or source name;
- two or more `--top` values; `--measure-command` (no testbench carries the
  stimulus); `--extract-only` (no leg runs); `--engine klayout-runset`
  **without** `--deck` — a plain runset leg carries no parasitics, so there
  is no boundary path to disclose. The merged route (`--deck <curated>`,
  ["Runset engine"](#runset-engine-a-device-family-only-the-pdk-runset-recognises---engine-klayout-runset))
  attaches the curated parasitic network and carries the declaration, and
  its block describes the cards that merge actually wrote
  (["On the merged runset leg"](#on-the-merged-runset-leg-issue-11089) below);
- `CELL` not instantiated under the extracted top — read off the layout
  hierarchy, every element of an array instance counted — or naming the top
  itself: the digital block has to be *placed in* the extracted layout, which
  is the first thing the claim asserts;
- a testbench whose request states no readable transient stop time
  ([#10445](https://github.com/2AMLogic/klayout-tools/issues/10445)): **every**
  testbench of a declared run has to be a transient one — a scalar `tran`
  analysis whose stop time is a plain, finite, positive number (see "The
  transient stop time" below). An `ac`, `dc` or `op` request holds a `PULSE`
  card at its initial value, and `analysis_steps`, `commands` and `decks`
  requests state no single window to hold a first edge against, so the bench
  cannot be shown to switch. The message names the request;
- a named source missing from **any** testbench, or carried there without a
  `PULSE` or `PWL` function (`DC`, `AC`, `SIN`, a bare value, a `{...}`
  expression). The claim covers the whole analog suite, so one bench that
  left the digital block quiescent would make the report overstate it;
- a `PULSE` or `PWL` card that provably never switches during the run
  ([#10301](https://github.com/2AMLogic/klayout-tools/issues/10301)):

  | Card | Refused because |
  | --- | --- |
  | `PULSE(0 0 2n ...)`, `PULSE(1.8 1.8 ...)` | its two levels are equal |
  | `PULSE(0)` | it names one level |
  | `PWL(0 0 100n 0)` | every value is equal (or it names fewer than two points) |
  | `PULSE(0 1.8 900n ...)` with `tran 0.05n 200n` | its delay is at or past the transient stop time |
  | `PWL(0 0 250n 0 251n 1.8)` with `tran 0.05n 200n` | it holds its first value until a time at or past the stop time (a `td=` is added) |

  A delay **equal** to the stop time is refused: the edge would begin as the
  run ends. The message names the bench, the reason and the card.

**The transient stop time.** The first-edge rows above compare against the
request's own window: a scalar `analysis` of kind `tran`, whose second
`args` token is the stop time. When `analysis_overrides` give some corners
another window, the **longest** declared window is the bound, so a refused
card is static in every corner. A request with no single readable window —
any other analysis kind, `analysis_steps`, a `commands` / `decks` request, a
stop time (base or overridden) that is not a plain, finite, positive number —
states no stop time, and a declared run **refuses it**, naming the request
([#10445](https://github.com/2AMLogic/klayout-tools/issues/10445)): its
cards would get the level checks only, and a first edge past the end of the
run would go unnoticed. Before #10445 such a bench was accepted, with
`tran_stop_s: null` on its cards.

**What is not evaluated.** Only a *provably* static card is refused. A level
or a time that is not a plain SPICE number — `{vdd}`, `'2*t'`, a bare
parameter name — is never evaluated, so the card passes on the field that
carries one: `PULSE(0 {vdd} {delay})` is accepted whatever `vdd` and `delay`
resolve to. The one exception is two identically written levels
(`PULSE({vdd} {vdd} ...)`), which are one value whatever it is.

**What the check proves — and does not.** A time-varying source on a digital
input is a declaration with a static check. `klt pex` reads the cards; it
does not measure that the logic toggled, and every report says so in
`stimulus.verification: "source_cards_only"`. These are the limits of that
value:

- **The source's nodes are not read.** A named source that drives a node
  which never reaches the declared cell — a floating node, or a pin that
  goes to the analog cell alone — passes the check. The extraction is flat
  and its netlist names no cell, so nothing here can trace a testbench node
  to `CELL`. The card is quoted in the report, nodes included, so a reader
  can hold it against the DUT's pins.
- **The declared cell is not known to be digital.** Any cell placed under
  the top is accepted, the analog cell included. The manifest says which one
  it expects: `digital_in_place_cell` on the `klt signoff` entry (below).
- **Expressions are not evaluated**, as above, and a card is not followed
  past its first edge: one edge inside the run is enough.

**Every bench has to be transient.** An analysis that is not transient never
switches a source: in an `ac`, `dc` or `op` request a `PULSE` card sits at
its initial value for the whole run, so such a bench would leave the digital
block quiescent while the report listed it under `stimulus.cards[]` like a
switching one. Since [#10445](https://github.com/2AMLogic/klayout-tools/issues/10445)
a declared run refuses it, in a run and in `--dry-run` alike, before
anything extracts; the same refusal covers a request with no single readable
window. A report saved before then may carry `tran_stop_s: null` on a
card, which is how a reader tells.

**Mixed suites: two runs.** An analog suite commonly carries benches that
are not transient — an AC sweep, an operating point, a `dc` transfer curve —
or a step sequence, and none of them can sit in a declared run. Split the
suite, each half an ordinary `klt pex` invocation on the same layout and
`--top`:

1. **The declared run**, over the transient benches alone, each a scalar
   `tran` request with a readable stop time:

   ```bash
   klt pex mixed.gds tran_bench.json ... --deck sky130 --top MIXED_TOP \
       --digital-in-place INV --digital-switch-source Vclk
   ```

   This report makes the digital-in-place claim, and every card in it
   carries a numeric `tran_stop_s`.
2. **A second run without the declaration**, over the remaining analyses:

   ```bash
   klt pex mixed.gds ac_bench.json op_bench.json ... --deck sky130 \
       --top MIXED_TOP
   ```

   It is an ordinary post-layout report: `digital_in_place` is `null` and no
   card is held to a stop time. The declaration is checked per bench, so the
   two cannot be combined into one declared run.

Cite both reports for item 7 as a per-cell list, with `require_digital_in_place`
(and `digital_in_place_cell`) on the declared report's member only: the
opt-in is read per member, so the other member grades on its own verdict.
A declared-gap row for item 7, if the manifest carried one, is retired once
the declared run is cited: it would keep item 7 `unmet` / `partial_coverage`
beside the coupled report.
[`signoff.md`](signoff.md#item-7-a-coupled-run-grades-the-digital-in-place-claim-issue-10244)
has the manifest shape and how the two members grade.

**What the report says.** The additive `digital_in_place` block — `null`
when nothing was declared, every other field then byte-identical to before
this option existed:

```json
{
  "digital_in_place": {
    "top": "MIXED_TOP",
    "cell": "INV",
    "instance_count": 1,
    "stimulus": {
      "sources": ["Vclk", "Vdata"],
      "cards": [
        {"testbench": 0, "source": "Vclk", "card": "Vclk clk 0 PULSE(0 1.8 2n 0.5n 0.5n 40n 80n)", "tran_stop_s": 2e-07},
        {"testbench": 0, "source": "Vdata", "card": "Vdata din 0 PULSE(0 1.8 2n 0.5n 0.5n 20n 40n)", "tran_stop_s": 2e-07}
      ],
      "legs": ["schematic", "extracted"],
      "verification": "source_cards_only"
    },
    "boundary_paths": {
      "inter_block_coupling": {"modelled": true, "lateral": false, "scope": "..."},
      "shared_supply_ground": {"modelled": false, "distributed_rc": false, "scope": "..."},
      "substrate": {"modelled": false, "scope": "...", "dc_tie": {"resistance_ohm": 1e12, "...": "..."}}
    }
  }
}
```

| Field | Type | Description |
| --- | --- | --- |
| `top` | string | The enclosing top this run extracted — the cell `--top` named, or the stream's sole top. |
| `cell` | string | The declared digital cell, as `--digital-in-place` named it. |
| `instance_count` | integer | How many times that cell is placed under `top`, every element of an array instance counted. Never `0`: the run refused otherwise. |
| `stimulus.sources` | array\<string\> | The declared source names, in declaration order, deduplicated. |
| `stimulus.cards` | array\<object\> | One `{testbench, source, card, tran_stop_s}` per declared source per testbench, in `<testbench>` order then declaration order; `testbench` is the 0-based index into the report's `testbenches[]`, `card` the source's SPICE card verbatim (`+` continuations joined, comments removed). |
| `stimulus.cards[].tran_stop_s` | number \| null | Issue #10301 (additive). The transient stop time, in seconds, the card's first edge was compared with: the longest window that testbench's request declares. A number on every card of a report written since #10445, which refuses a bench whose request states no readable window (see "The transient stop time" above). `null` only on a report saved before then for such a bench, whose card's levels alone were checked. `klt signoff` re-applies the first-edge check with it. |
| `stimulus.legs` | array\<string\> | On a passing run, the legs that returned simulation reports for every testbench. Includes `schematic` and `extracted`, plus `device-only` when that optional leg also returned a report for each bench. |
| `stimulus.planned_legs` | array\<string\> | On a failed or incomplete run, replaces `legs` and lists the requested legs. A preflight failure can skip the extracted simulation. |
| `stimulus.verification` | string | Always `"source_cards_only"`: the cards were checked, the logic was not observed to toggle. |
| `boundary_paths` | object | One entry per path that crosses the block boundary, **as the current parasitic model has it** — `modelled` says whether the extracted netlist carries that path, and `scope` says how far. On the curated engine the coupling and supply scopes quote `PARASITIC_MODEL_SCOPE` (`extraction.model`) rather than restating it, so this block cannot describe a different model than the extraction it rode in on. On a merged runset leg each entry describes the cards that merge actually wrote — see ["On the merged runset leg"](#on-the-merged-runset-leg-issue-11089). |
| `boundary_paths.inter_block_coupling` | object | Curated engine: `modelled: true`: one extraction holds both blocks' nets, so vertical-overlap coupling between any two of them is computed unconditionally. `lateral` is `true` when a critical-net selector matches a net in the emitted parasitic network and the deck provides lateral coupling coefficients. It describes the scope of the lateral pass. The geometry determines whether any pair contributes a capacitor. |
| `boundary_paths.inter_block_coupling.coverage` | object | Merged runset leg only (issue #11089): `{complete, matched_nets, unmatched_runset_net_count, unmatched_curated_island_count, omitted_couplings[]}` — how much of the curated network the merge carried. `omitted_couplings[]` is `extraction.net_correspondence.omitted_couplings` verbatim. |
| `boundary_paths.shared_supply_ground` | object | Curated engine: `modelled: false`: every net carries its own first-order series R, but each tap's R ends at the net's hub, which for a supply or ground pin is held by the testbench's ideal source. The two blocks' taps share no impedance, so supply noise the digital block makes does not reach the analog block. `distributed_rc` is `true` when extraction emitted a distributed ladder for a selected net. An unmatched name or a selection with only lumped models gives `false`. The ladder orders taps by a device-placement proxy, and the run does not establish that it shares a segment between the blocks. |
| `boundary_paths.substrate` | object | Curated engine: `modelled: false`: one synthesized substrate net with a DC tie per extraction — no substrate network between the blocks' taps. Every net's ground capacitance returns to that one node, so at the default shunt, where it floats in transient, it **does** couple the blocks: a common-node artifact of the model, not a substrate prediction (see `--substrate-tie-ohms`). `dc_tie` is `klt extract`'s own `parasitics.substrate_dc_tie` block (`{resistance_ohm, mode, nets[], node_scope}`), or `null` when the engine supplied none. A substrate network is a separate capability. |

A declared run also adds `extraction.top`, the cell the run extracted, which
`klt signoff` holds `digital_in_place.top` to.

### On the merged runset leg (issue #11089)

`--engine klayout-runset --deck
<curated>` attaches the curated deck's parasitic network to the runset
devices through the net correspondence, so it has boundary paths to disclose
— but not the curated engine's network, and the block says so rather than
quoting a model the leg did not write. Each entry is read off the
`extraction.net_correspondence` block the merge published:

| Field | Merged-leg value |
| --- | --- |
| `boundary_paths.inter_block_coupling` | `modelled` is `true` exactly when the leg carries the **whole** curated network — every curated parasitic island matched (`unmatched_curated_clusters` empty) and no coupling row dropped (`omitted_couplings` empty). Anything left out makes it `false`: an unmatched net carries no parasitics at all, so nothing couples to or from it. This block currently reports `lateral: false` even when the merged leg carries sidewall coupling. See `extraction.lateral_coupling` for the selected pass and the written netlist for its capacitors. `scope` describes the curated vertical-overlap coupling carried between matched nets, one capacitor between two nets' capacitor hubs per curated coupling row whose two labels each resolve to one matched net. |
| `boundary_paths.inter_block_coupling.coverage` | `complete` agrees with `modelled`. `matched_nets` counts the correspondence's `matched[]` rows; `unmatched_runset_net_count` the runset nets it listed unmatched (a runset net with no curated counterpart — a body cluster, say — is counted here and is **not** by itself a loss: the curated leg modelled nothing for it); `unmatched_curated_island_count` the curated parasitic islands left unattached; `omitted_couplings[]` each dropped coupling row with its `curated_nets` and `reason` (`ambiguous_label`, `unmatched_endpoint`). |
| `boundary_paths.shared_supply_ground` | `modelled: false`, `distributed_rc: false` (`--distributed-rc` is refused on this route). `scope`: per matched net, a star over the runset device terminals the terminal join mapped — each mapped terminal on its own leg node (`<net>__kltt<i>`) with one series `R` carrying the curated star's own per-terminal value (for a [group of parallel units](#parallel-units-pair-as-a-group), its even share) back to the net, which is the hub — so on a supply or ground net each tap's leg `R` ends at the hub the testbench's ideal source holds, and the taps share no impedance. In a star, an unmapped terminal stays on the net's node. A net with positive sheet resistance and no mappable terminal gets one lumped `R` between the net's node and its capacitor hub under the default `--unmapped-net-resistance shielding`; under `unwritten` it gets no `R` and no separate hub, and its capacitors stay on the net's node. `extraction.net_correspondence.series_resistance[]` says which form each net got. |
| `boundary_paths.substrate` | `modelled: false`. `scope`: one substrate return node carrying every matched net's ground capacitance — the runset's own substrate net where the correspondence matched it, otherwise a separate global node with the deck's DC tie to SPICE ground — with no substrate network between the blocks' taps. `dc_tie` is the writer's own `extraction.net_correspondence.substrate_return`, `{curated, runset, node, tie_resistance_ohm}`: the node the capacitors return to and the tie written on it. `null` when the leg wrote no ground capacitor and so no tie. |

`klt signoff` compares each quoted `scope` for exact text. Issue #12071
reworded the merged `shared_supply_ground.scope`; a merged report saved before
it (its `net_correspondence` has no `shielding_resistance_nets`) still grades
against the previous text, byte for byte.

Partial coverage is disclosed, never graded: a merge that left islands or
couplings out still writes the block, with `coverage` naming what is missing
beside a `modelled: false` coupling entry. The one merged leg that makes no
claim is the one that attached **nothing** — a declared run whose
correspondence matched no net is refused once the extraction has shown it,
before any leg simulates, with the unmatched and disagreement counts in the
message and the merged leg's netlist (a valid parasitic-free one) already
written:

```
klt pex: --digital-in-place: the merged runset leg attached no parasitic card
(30 runset net(s) unmatched, 6 disagreement(s)) -- with no parasitics no
boundary path between the blocks is modelled, so the digital-in-place claim
cannot be made; re-run without --digital-in-place for the device-level
comparison, whose report lists the nets in extraction.net_correspondence
```

`--format text` prints `coverage=` beside the coupling entry on this route
(`(coverage=complete)`, or `(coverage=partial (… runset nets unmatched, …
curated islands unmatched, … couplings omitted))`); a curated-engine run
prints none, as before.

`--format text` prints a `digital_in_place:` line naming the cell, its
instance count, the sources, the legs and `verification`, and a
`boundary_paths:` line naming each path as `modelled` or `not_modelled`, with
the reach of the `lateral` and `distributed_rc` passes (`off` or
`critical_nets_only`), so the courtesy output cannot be read as the full
coupled claim. The block is reported beside `status`, never folded into it: a
run whose `delta[]` rows fail still reports `fail`.

**`--dry-run`** makes the same declaration refusals, the placement check and
the switching-card check — the per-bench transient window included, and
static cards against the same stop time — since all of them are engine-free;
its report gains no `digital_in_place` field.

**`klt signoff`** quotes the block verbatim on an item-7 `pex` citation and
renders it as a `digital in place:` text line. An analog partition's item 7
grades `met` on a passing report that carries the block when the manifest
entry sets `require_digital_in_place`, and `unmet` /
`digital_not_in_place` on a passing report of the analog cell alone; without
the opt-in every manifest grades exactly as before. The entry may also name
the cell it expects (`digital_in_place_cell`), and a report declaring another
one — `--digital-in-place` pointed at the analog cell, say — is
`digital_not_in_place` too. See
[`signoff.md`](signoff.md#item-7-a-coupled-run-grades-the-digital-in-place-claim-issue-10244).

## The extracted side carries its own substrate DC reference (issue #1263)

The extraction `klt pex` runs is `--parasitics`, so every net's ground
capacitance hangs off the deck's *synthesized* substrate net (`vsubs`, plus
any `<substrate_net>_iso<n>` isolated-region variant). Nothing in a layout
can label that net, so nothing used to give it a defined DC value: an
extracted-side leg whose testbench did not hand-author a tie hit ngspice's
`Warning: singular matrix:  check node x<dut>.vsubs`, and the
gmin/source-stepping recovery that followed could return a non-reproducible
operating point rather than failing loudly.

Comparison and `--extract-only` JSON reports include
`extraction.substrate_dc_tie` when the extraction engine supplies tie metadata.
Each `nets[]` entry identifies the substrate `net` and resistor `device`.
The block's `reference_node` is SPICE ground (`"0"`), and `resistance_ohm`
is the value written in each resistor card. The default 1e12 Ω shunt provides
a DC path while allowing substrate motion during a transient. A zero-ohm
request reports `mode: "hard"` with the 0.001 Ω floor. An explicit positive
0.001 Ω request reports `mode: "shunt"`. An empty `nets` list records zero
written ties. An absent block means the engine supplied no tie metadata. The
block is forwarded from `klt extract`'s own `parasitics.substrate_dc_tie`, so it
also carries `node_scope` and `nets[].scope`, which say whether each tied net is
a `.SUBCKT` port or is declared SPICE-global (issue #11838; `node_scope` is
`"port"`, `"global"` or `"mixed"`); see the `substrate_dc_tie` sub-field table in
[`extract.md`](extract.md) for the forwarded fields.

`klt extract --parasitics` now emits one `R<net>_dctie <net> 0 1e+12` shunt
per synthesized substrate net **inside the extracted `.SUBCKT` body** — see
[`extract.md`](extract.md#substrate-dc-reference-issue-1263-node-scope-issue-1503). Because the
tie lives in the extracted artifact rather than in `klt pex`'s
testbench-assembly step, both legs behave predictably and nothing in this
command's own contract changes:

- **The `.include` swap is still the only edit `klt pex` makes.** Every
  source, load, `.model` card, and measurement in the testbench remains
  byte-identical between the two runs; `klt pex` adds no card of its own.
- **Both `pin_count_mismatch` and `flat_dut_mismatch` are unaffected.** The
  tie is a body card, not a pin: the extracted `.SUBCKT` header, its pin
  list, and its pin count are exactly what they were before, so both
  diagnostics compare the same interfaces they always did.
- **The schematic side never sees it.** The tie exists only in the
  extraction, so the schematic leg's `delta[].schematic_value` is unchanged
  by definition — and on the extracted side a 1 Tohm leak to ground is below
  every simulator tolerance for a node that already has a DC path, so an
  extracted leg that converged before converges to the same numbers now.
- **A testbench that already ties the substrate keeps working.** The default
  is idempotent with a hand-authored `.global vsubs` / `Vsubs vsubs 0 DC 0`
  / `.options rshunt=1e12`; there is nothing to remove, unless you want a
  `vsubs` *port* to decide the substrate node — a `.global vsubs` overrides
  the port (issue #11838). Keep an explicit
  `Vvsubs vsubs 0 DC 0` where the *measurement* needs the substrate held at a
  real 0 V **AC** reference (any coupling-capacitance delta does) — 1 Tohm
  anchors the DC solve, it is not a low impedance. This repo's own
  coupling-canary fixtures in `tests/test_pex.py` keep theirs for exactly
  that reason.

## Unbiased device bodies invalidate the comparison (issue #1983)

A PMOS device's body terminal extracts onto a **floating, anonymous net** (a
KLayout-synthesized `$5`-style name) whenever no well tie — drawn or derived
— reaches that device's `nwell` island. Per
[`extract.md`](extract.md#coverage), that net has **no DC bias path at all**,
which makes a full-circuit resimulation of the extracted netlist
"physically wrong, not merely imprecise": ngspice converges and produces
numbers, and those numbers are not comparable to a schematic-level
netlist's.

`klt pex`'s entire output *is* such a resimulation, compared row-by-row
against a schematic leg — so this condition does not merely reduce a
`delta[]` row's precision, it invalidates the comparison the row reports. And
a `klt pex` report is the artifact
[`design-evidence-tiers.md`](../design-evidence-tiers.md) item 7 (post-layout
verification — the item with the strictest citation rule in the checklist) is
cited from, while never carrying the extraction's own JSON. A reader of a
committed `klt pex` record therefore had no way to tell a post-layout number
measured on a properly-biased netlist from one measured on a floating-body
netlist.

The `body_bias` block states it:

```json
"body_bias": {
  "status": "unbiased",
  "unbiased_device_count": 3,
  "unbiased_nets": ["\\$5", "\\$7"],
  "unbiased_pmos_body_nets": [
    {"device": "$1", "net": "\\$5"},
    {"device": "$2", "net": "\\$5"},
    {"device": "$3", "net": "\\$7"}
  ]
}
```

It is reduced from the extraction this command drove itself (`klt extract`'s
`unbiased_pmos_body_nets[]`, issue #555) — nothing here re-derives the
condition, and the entries are carried through verbatim, same field name and
same `('device', 'net')` shape, so a reader who knows one artifact already
knows the other.

A `--engine klayout-runset` leg has no such array: its block is read off the
runset's own netlist, for every MOS body of either polarity, by the DC-path
rule under ["Runset engine"](#runset-engine-a-device-family-only-the-pdk-runset-recognises---engine-klayout-runset); a third verdict there,
`"not_assessed"`, says where that netlist could not decide (issue #11088).

**Reported, not enforced.** `status` is untouched: a run whose deltas all met
tolerance still reports `status: "pass"` with `body_bias.status: "unbiased"`,
and the exit code is unchanged. Whether an unbiased body should invalidate a
*claim* is a policy question for the consumer of the evidence — `klt signoff`
surfaces it on item 7's citation (`citation.body_bias`, see
[`signoff.md`](signoff.md)) without grading on it, and
[`design-evidence-tiers.md`](../design-evidence-tiers.md) item 7 states the
condition a `pex` citation is only valid under. Grading on it here would
retroactively fail every design on a PDK whose deck has no well-tap
mechanism, which is a separate decision from making the condition visible.

### Tying an unbiased body net (`--tie-net`)

Issue #4245. For a layout that cannot be relabelled, `--tie-net
'<extracted-net>=<schematic-net>'` (repeatable) merges the named
reported-unbiased net into a schematic net in the extracted netlist every
simulated leg reads:

```bash
klt pex amp.gds tb.json --deck sky130 --tie-net '\$5=VDD'
```

- `<extracted-net>` must be one of an untied run's `body_bias.unbiased_nets`.
  Any other name, or a layout with no unbiased net, is an error in the usual
  envelope error shape (`error.code: "invalid_tie_net"`) that lists the valid
  names; a malformed pair (no `=`, an empty half, one extracted net tied to two
  different schematic nets) is rejected the same way. This confines the flag
  to floating bodies — it cannot rewrite arbitrary nets.
- Several extracted nets may be tied to one schematic net.
- Anonymous names (`\$5`) are synthesized by KLayout and can change when the
  layout changes, so a declared tie is **per extraction**: re-read
  `unbiased_nets` after re-laying-out.
- `extraction.netlist_sha256` is the digest of the netlist as rewritten by the
  tie, so it always matches the file `netlist.path` points at.
- Without the flag the output is byte-identical to a run that never had it.

The tie is disclosed, not hidden. `body_bias` gains an additive `tied[]`:

```json
"body_bias": {
  "status": "tied",
  "unbiased_device_count": 3,
  "unbiased_nets": ["\\$5", "\\$7"],
  "unbiased_pmos_body_nets": [ ... ],
  "tied": [
    {"extracted_net": "\\$5", "schematic_net": "VDD", "source": "declared"},
    {"extracted_net": "\\$7", "schematic_net": "VDD", "source": "declared"}
  ]
}
```

`unbiased_pmos_body_nets` keeps reporting what the layout drew; ties are
additive. `status` stays `"unbiased"` while any unbiased net is left untied,
and is `"tied"` — never `"biased"` — once every one is tied, so an item-7
citation can tell "tied by declaration" (`source: "declared"`) from a drawn
tap (`"biased"`). The *reported, not enforced* policy above is unchanged:
`status` and the exit code do not depend on `body_bias`.

**Check first: a well label may be enough.** If the layout can be relabelled,
a text label on the deck's well label layer (`--label-layer well=<l>/<d>`; on
sky130 `nwell.pin`, 64/5) names the well net, which then drops out of
`unbiased_pmos_body_nets[]` with no `--tie-net` at all. Verified (issue
#4245) on the sky130 deck with a tap-less inverter: without a label the PMOS
body is the anonymous `\$8` and is reported unbiased; with an `nwell.pin`
label it is the named net and `unbiased_pmos_body_nets` is empty. Decks with no
well label layer (gf180mcu, per `extract.md`) cannot use this route, which is
what `--tie-net` is for.

**A clean run says so positively.** `status: "biased"` with a zero count is
emitted for a run that checked and found every body biased — distinct from a
pre-#1983 record that never reported it at all, where the field is simply
absent.

## A device-model divergence invalidates the comparison too: `model_mismatch`

`pin_count_mismatch`/`flat_dut_mismatch` (above) both compare the top-level
`.SUBCKT` **interface** each side's testbench-facing wrapper declares — its
pin list. Neither one looks at what is *inside* that interface: which
concrete device model each side's `M`/`X`/`Q`/`D` device cards actually
instantiate. A layout drawn with **no voltage-domain marker geometry**
always extracts onto a PDK family's *default* MOS flavour (`klt extract
--pdk`'s documented fallback — e.g. sky130's thin-oxide
`sky130_fd_pr__nfet_01v8`), while a reference (schematic) netlist naming a
different flavour — a thick-oxide/high-voltage variant such as
`sky130_fd_pr__nfet_g5v0` — is *topologically* identical: same device count,
same connectivity, same top-level pin list. `pin_count_mismatch` and
`flat_dut_mismatch` are both `null` for exactly this reason — yet the two
netlists are electrically unrelated, so every `delta[]` row this run
produces compares two different physical devices, not a parasitic effect.
Before this diagnostic existed, the only way to notice was reading the
extracted `.spice` snapshot by hand and comparing model tokens (issue
#2402).

A reference that is a thin `.subckt` wrapper around `.include`/`.inc` cards
is tallied through those includes (resolved relative to the including file;
nested and cyclic includes terminate). An `X` call to a device recognised by
the deck’s model bindings, instantiated by the extraction, or defined in one
of the PDK’s own device libraries counts once.
Cards inside that device’s definition and its private helpers are excluded.
For example, a call to `sky130_fd_pr__nfet_01v8` in each leg still matches
when the reference includes the PDK definition containing an internal
`sky130_fd_pr__nfet_01v8__model` card. If an include cannot be read and the
reference tally is empty, `detail` says so instead of asserting a model-set
divergence.

A sky130 fixed-width poly resistor wrapper is resolved before this comparison;
see ["Fixed-width precision poly
resistors"](#fixed-width-precision-poly-resistors-model_selections).

`model_mismatch` compares the **multiset** of device model/`.subckt` names
the reference and extracted netlists' `M`/`X`/`Q`/`D` cards instantiate —
the same instance count per model matters too, not just which names appear,
so a device silently dropped or duplicated on one side is caught the same
way a substituted flavour is:

```json
"model_mismatch": {
  "kind": "model_set",
  "reference_only": ["sky130_fd_pr__nfet_g5v0"],
  "extracted_only": ["sky130_fd_pr__nfet_01v8"],
  "counts": {
    "reference": {"sky130_fd_pr__nfet_g5v0": 2},
    "extracted": {"sky130_fd_pr__nfet_01v8": 2}
  },
  "detail": "the reference (schematic) and extracted netlists instantiate different device models/`.subckt`s ..."
}
```

`reference_only`/`extracted_only` name every model that appears on one side
and not the other (by instance count, case-insensitively — ngspice itself is
case-insensitive about model/subcircuit names); `counts` echoes each side's
full per-model instance count so a caller can see a same-name-different-count
divergence too, even though that case leaves both list fields empty. `null`
when the two multisets agree exactly.

`kind` (issue #3054, additive) tells the two non-`null` cases apart without
re-deriving the set difference: `"model_set"` when `reference_only` or
`extracted_only` is non-empty (a wrong model flavour — the case above, and a
real reason to distrust `delta[]`), `"count_only"` when the model sets are
identical and only the instance counts differ. A `count_only` `detail` is
neutral: the usual cause is finger/multiplier decomposition (the layout draws
several fingers, the schematic has one instance with `nf`/`m` or none), which
`klt lvs` has already reconciled. It does not by itself make `delta[]`
unrelated, though representation effects (fingering, AS/AD) are folded into
`delta[]` alongside the parasitics. A hierarchical reference keeps the
hierarchy-artifact wording for either kind.

**A `model_set` finding qualifies the aggregate (issue #9443).** A completed
comparison whose two legs instantiate different model sets is not
established as a parasitic comparison, so it cannot report a passing
`status`. When `model_mismatch.kind` is `"model_set"` and the report carries
`delta[]` rows:

- a `status` that no measurement failure or error produced — `"pass"`, or
  `"pass_partial"` beside a skipped testbench — becomes `"not_checked"`, and
  the exit code is `4`;
- `"fail"` (exit `3`) and `"error"` (exit `4`) keep precedence: a real
  measurement outcome is never replaced;
- `warnings[]` gains one run-level entry naming the models only one side
  instantiates and why `delta[]` is not established as a parasitic
  comparison. It is appended after any entry already there (the `--deck
  asap7` fidelity warning), and `--format text` prints each entry as a
  `warning:` line directly under `status:`.

Nothing else moves. Every `delta[]` row keeps its own `status`, values and
`delta_pct`, and `passed`/`failed`/`errored`, `coverage` and `model_mismatch`
itself are what the same measurements would report without the finding, so
a deliberate cross-flavour comparison can still be run and read — under
`not_checked`, not `pass`. The rule sits where every measured report is
assembled, so it is the same in testbench mode (with or without
`--device-only-leg`), `--measure-command` mode, multi-top runs and a
collected `--attach` run. A `--submit-only` run still reports `"submitted"`,
and `--extract-only` is unchanged: it has no `delta[]`, stays `not_checked`
for that reason, and adds no warning.

A `count_only` finding does not qualify the run, and neither does `null`:
both are graded on their measurements exactly as before.

This reverses the rule the diagnostic shipped with (issue #2402: "reported,
not enforced", the `body_bias` precedent). Before #9443 such a run reported
`status: "pass"`, exit `0`, with `warnings` absent. Automation that compares
flavours on purpose must now read the rows under `not_checked`; automation
that gated on `pass` now stops at a comparison it could not have trusted.

Unlike `pin_count_mismatch`/`flat_dut_mismatch`, this diagnostic **never
skips the extracted-side simulation** — the two `.SUBCKT` interfaces still
match, so the simulation itself runs and converges; it is the *result* that
is not comparable to the schematic leg (see [`signoff.md`](signoff.md) and
[`design-evidence-tiers.md`](../design-evidence-tiers.md) item 7, which
accepts only a `pass`).

**Caveat: a hierarchical reference netlist is a known false-positive
shape.** `klt extract`'s curated engine writes a flat netlist, by design
([`extract.md`](extract.md)'s "Extraction is flat, not hierarchical" note,
issue #1085 — the same mismatch `klt lvs`'s `options.flatten_reference`
exists to fix), while `--engine klayout-runset` may write a hierarchical
one, which `model_mismatch` then counts by what it instantiates from the
extracted top (see the ["Runset engine" section
below](#runset-engine-a-device-family-only-the-pdk-runset-recognises---engine-klayout-runset)).
If the reference (schematic) netlist is instead hierarchical — a leaf
`.subckt` plus one or more `X`-card instance calls of it — a device nested
inside that leaf is counted once per *definition* by this comparison, not
once per physical *instance*, while a flat extracted side counts once per
instance. That can produce the same divergent multiset a genuine
device-flavour swap would, without the two sides actually naming different
devices. `model_mismatch`'s `detail` names this explicitly (rather than
asserting the two sides are electrically unrelated) whenever the reference
netlist is hierarchical. The hierarchy is read through the same resolvable
`.include`s the model counts are, so a user-defined design cell in a file the
schematic DUT includes is recognised exactly like one defined in the DUT
file itself. The rerun advice names only design cells. PDK device definitions
can stay in the model library, including a device `klt extract` never
produces, such as `sky130_fd_pr__esd_nfet_g5v0d10v5` (issue #10493). A
library is recognised by its location in an open_pdks install:
`libs.tech/ngspice`, `libs.tech/combined`, `libs.tech/xyce` or
`libs.ref/<name>_pr`. Standard, IO and SRAM cells under `libs.ref` are
circuits and still count as hierarchy, and so does an unbound device in a
model file copied out of the install. Treat a hierarchical-shaped `detail` as
inconclusive on its own and take the hierarchy out before discarding the
run's `delta[]` evidence. An inconclusive `model_set` finding is qualified
like any other (`status: "not_checked"`, exit `4`), and both its `detail`
and its `warnings[]` entry say the reference is hierarchical and name the
rerun this run's own shape accepts:

| Run | Rerun the `detail` and the warning name |
| --- | --- |
| One `--top`, the design cell defined in the schematic DUT file | Re-run with `--flatten-schematic` (below). |
| One `--top`, the design cell defined in a file the DUT `.include`s | `--flatten-schematic` inlines only definitions in the DUT file itself and would leave that call in place (listed under `schematic_flatten.external_subckts`). Move the named definition into the DUT file, then re-run with `--flatten-schematic`. |
| Two or more `--top` values | `--flatten-schematic` is refused there (`pex_multi_top_unsupported`, see ["Flags refused with two or more `--top`"](#flags-refused-with-two-or-more---top)). Re-run with a schematic DUT whose `--top` subcircuits instantiate their leaf devices directly, or compare each hierarchical top in its own single-`--top` run with `--flatten-schematic` and a testbench that instantiates only that top (moving an included definition into the DUT file first, as above). |

The rerun compares leaf devices: when its model sets match,
`model_mismatch` is `null` and the run is graded on its measurements.

**Available without a measurement leg (issue #5477).** `model_mismatch` is
the only one of this command's netlist diagnostics that reads the two
netlists' *text* rather than anything a leg produced, so `klt pex
--extract-only --reference-netlist <schematic.spice>` computes it with no
testbench and no `--measure-command` at all (every other `--extract-only`
conflict is unchanged). That matters most for the condition this section
cannot otherwise reach: a device family the resolved `--deck` declares **no
class for** is not warned about, not emitted as a placeholder and not
counted — the devices are simply *absent* from the extracted netlist.
`extraction.unsupported_devices` (issue #2919) catches this only when the
deck declares an `UnsupportedDeviceMarker` layer and the layout draws on it;
a family whose recognition region the PDK *derives* from other layers (IHP
sg13cmos5l's `pnpMPA`, where `pnp_mk = ptap_holes.not(pnp_exclude)`) draws
no marker and leaves `unsupported_devices` empty. Comparing against the
schematic netlist is the deck-agnostic signal that does catch it: the
missing model appears in `reference_only` with `kind: "model_set"`.

**The item-7 consequence, stated plainly.**
[`design-evidence-tiers.md`](../design-evidence-tiers.md) item 7 accepts only
a `klt pex` report, and [`signoff.md`](signoff.md) enforces that. A `delta[]`
computed over an extraction that is missing a device family compares **two
different circuits**, not a parasitic effect — and because the `.SUBCKT`
interfaces still match, the extracted leg converges and reports plausible
numbers. `model_mismatch` is the field that says so. Check it in
`--extract-only` first, before paying for the simulation legs, on any block
whose schematic instantiates a device class you have not confirmed the deck
declares (`extraction.device_classes`, below).

**What `klt signoff` does with a `model_set` finding.** Item 7 refuses a
report that says `status: "pass"` beside one, with reason
`model_set_mismatch` (issue #10462). A `pass` a `klt` wrote before #9443
graded the run does not become citable because it was committed early: the
rows compared two different circuits. Re-run `klt pex` rather than cite it.
A `count_only` finding changes nothing there, exactly as here.

## Fixed-width precision poly resistors: `model_selections`

A sky130 schematic names a precision poly resistor by its width-specific
wrapper, for example `sky130_fd_pr__res_xhigh_po_1p41`. `klt extract --pdk`
writes every width as the generic parent, `sky130_fd_pr__res_xhigh_po`, with
`l=` and `w=`. `klt pex` closes that gap itself (issue #12224): no flag is
needed.

**The rule.** An extracted generic card is rewritten to call a wrapper, and its
`w=` is dropped, when all of these hold:

- the deck is `sky130` (extraction with `--pdk`, so the card is an `X` call);
- the schematic DUT (or `--reference-netlist`), read through its `.include`s
  and design cells, instantiates that wrapper (with `--flatten-schematic`, the
  flattened DUT the solver sees), and does not define the wrapper itself;
- every call of that wrapper leaves `w` alone or states the nominal width (a
  different or non-literal `w` on the call rules the pair out);
- the extracted device is the same flavor (`high` or `xhigh`) and its width is
  exactly the wrapper's: 0.35, 0.69, 1.41, 2.85 or 5.73 um;
- the schematic does not also call that generic parent at the same width.

With two or more `--top` values, each top is matched against the calls under
its own schematic `.subckt` only.

Nodes, their order (including the bulk terminal) and `l=` are unchanged; only
the model name and `w=` are touched. The rewrite applies to every netlist the
run writes (the simulated one, the device-only leg's, a multi-top run's per-top
and `-o` files), so every diagnostic and both legs see the same names. The legs
simulate and hash a netlist under the run's artifact root; `-o`, which runs
with other `--outdir`s can share, is replaced atomically with the finished
bytes and never read back. The report discloses the rewrite:

```json
"model_selections": [
  {
    "extracted_model": "sky130_fd_pr__res_xhigh_po",
    "selected_model": "sky130_fd_pr__res_xhigh_po_1p41",
    "width_um": 1.41,
    "cards": 1
  }
]
```

The field is absent when no card was rewritten.

**What stays a `model_set` finding** (so `not_checked`, exit `4`, on passing
rows): a drawn width that is not the named wrapper's, the other precision poly
flavor, an unrelated model, a wrapper call that overrides `w`, a top whose own
schematic names another wrapper, and a schematic that spells one width both
ways. A schematic generic card whose `w` is not a literal number (`w={wres}`) could be
any width, so no wrapper of its flavor is selected; write the width literally.

**Schematics that call the generic parent** need nothing: without a wrapper in
the reference, extraction is left exactly as `klt extract` wrote it.

**Limits.**

- `klt extract` alone is unchanged, and so is `--extract-only` without
  `--reference-netlist`. A hand-run comparison of two netlists is not rewritten.
- `mult`/`m` are not restored from the schematic;
  [`instance_params_not_carried`](#reference-call-site-parameters-the-extracted-cards-leave-out-instance_params_not_carried)
  lists them. In the `libs.tech/combined` model, `mult` only scales mismatch
  terms; it is not a parallel multiplier.
- Instance counts are compared as for any model. Two wrappers whose counts are
  swapped between schematic and layout are a `count_only` finding, which is
  disclosed but does not change `status`.

**Why a rewrite and not an equivalence between the two names.** Whether a
wrapper equals the generic parent at that width depends on which sky130A
library the testbench loads (open_pdks `f6eeac7dad08`):

| Library | Wrapper definition | `l=6`, `w=1.41`, `tt`, 0.1 V: wrapper vs generic |
| --- | --- | --- |
| `libs.tech/combined` (`rescap/sky130_fd_pr__model__res.model.spice`) | `.subckt …_1p41 r0 r1 sub mult=1 l=1` containing only `x0 r0 r1 sub sky130_fd_pr__res_xhigh_po l=l w=1.41 mult=mult` | identical (xhigh 8911 ohm, high 1660 ohm) |
| `libs.tech/ngspice` (`libs.ref/sky130_fd_pr/spice/…_1p41.model.spice`) | a separately fitted per-width model, `.subckt …_1p41 r0 r1 b` | differs (xhigh 8742 vs 8911 ohm, high 1642 vs 1626 ohm) |

Calling the wrapper on both legs is correct under either. Both define the
terminals as two resistor ends then the substrate, and take `l` in bare
micrometres. All ten wrappers accept the rewritten card in both libraries.

Regression tests: `uv run pytest tests/test_pex_model_selection.py` (the
simulated cases need `ngspice`; their models are synthetic).

## Reference call-site parameters the extracted cards leave out: `instance_params_not_carried`

`model_mismatch` names a device *model* the two legs disagree on, and is
`null` when both legs instantiate the same models the same number of times
— which is exactly the shape issue #8196 lands in. A schematic symbol
writes call-site parameters onto a device card that the PDK subcircuit
declares with a *default*: on sky130 `nrd`/`nrs` (and `sa`/`sb`/`sd`),
computed by the symbol from `W`. The extractor measures geometry — it
writes exactly `L`/`W`/`AS`/`AD`/`PS`/`PD` on a bound MOS `X` card,
`L`/`W` on a bound resistor/capacitor/diode and nothing on a bound bipolar
(`pdk_models.py`'s writer), because nothing in the layout measures a series
resistance. So the extracted leg simulates every such device at the
subcircuit's own default while the reference leg simulates it at the
symbol's override: the two differ in a non-parasitic instance parameter with
`model_mismatch: null`, and a reader of `delta[]` could not learn from the
report that part of a delta was a parameter default rather than wiring.

`instance_params_not_carried` (issue #8196, additive top-level field) is
the set difference, **by parameter name only**, over the leaf device models
*both* netlists instantiate:

```json
"instance_params_not_carried": {
  "sky130_fd_pr__nfet_01v8": ["nrd", "nrs"]
}
```

- **Scope.** Every `M`/`X`/`Q`/`D`/`N` card on each side. A model present
  on both sides — matched case-insensitively, keyed by the reference's
  spelling — is compared; a model only one side instantiates stays
  `model_mismatch`'s to report (`reference_only`/`extracted_only`) and is
  never a key here. In the example the PFET is shared too and carries
  nothing extra on the reference, so it is omitted.
- **Each value.** That model's reference-card call-site parameter names
  — lowercased, taken over all of its reference cards — that no extracted
  card of that model carries, sorted. A reference `ad=0.29` matches an
  extracted `AD=0.29`; no PDK- or BSIM-specific parameter list is
  hardcoded, and no *value* is compared or `.param` expression evaluated.
- **`{}`** when every parameter on every shared model is carried;
  **`null`** when no reference netlist was supplied (a bare
  `--extract-only`).
- **Hierarchy and spelling.** The reference's `.include`/`.inc` cards are
  read through, and an `X` call targeting a locally defined `.subckt` is a
  hierarchy edge — never a leaf model — on both sides; the extracted side is
  expanded from the extracted top exactly as `model_mismatch`'s is for a
  hierarchical `klayout-runset` netlist (next section). Every
  `name=value` spelling the shared tokenizer folds is read (`PARAMS:`,
  `{...}`, quoted and parenthesised values, spaces around `=`); a
  parameterless `X` card — a `klayout-runset` extraction without
  `--device-param`, or a bound bipolar — has an empty parameter set, so
  every reference parameter on that model is named.

**Reported, not enforced — the same precedent as `body_bias`.** It never
changes `status`, `delta[]`, `coverage`, `extraction` or the exit code, in
any mode: testbench,
`--measure-command`, `--flatten-schematic` (which reads the flattened DUT
the schematic leg ran, so a symbol parameter nested in a leaf cell is still
found), multi-top (against the combined netlist), `--attach`/`--submit-only`
and `--extract-only`, under both `--engine klayout` and
`--engine klayout-runset`. `klt signoff`'s item-7 grading does not read
it. It is how a `delta[]` reader
tells "parasitic **plus** a parameter default" from "parasitic": if a
block's schematic writes `nrd`/`nrs`, expect part of every delta on that
model to be that default rather than wiring.

Not asked, and not done: *carrying* such parameters onto the extracted
cards. They are not measured quantities, so there is nothing for
`--device-param` (a `klayout-runset` option naming a *measured* KLayout
parameter) to name — the contract is disclosure, not carriage. For the
**measured** parameters a runset `X` card does not carry, see
`extraction.params_not_carried` in the runset section below: a different
field, on a different scope, which cannot name a parameter nothing
measures.

`--format text` prints one line, and only when the field is non-empty:

```
instance_params_not_carried: sky130_fd_pr__nfet_01v8(nrd, nrs)
```

## Device parameter values that differ: `device_delta`

`model_mismatch` compares device model *names* and instance counts, and
`instance_params_not_carried` compares parameter *names*. Neither reads a
value, so two cards of one model and count are a match — `model_mismatch:
null`, `instance_params_not_carried: {}` — whatever their parameters say,
and the two are electrically the same device only if the PDK model's rule
relating their parameters makes them so, which nothing checked. A device
whose *drawn geometry* and whose *schematic card* follow different
conventions under the compact model (a gate the layout draws wide and
short, the schematic card writes narrow and long) is well-formed on each
side, carries the same parameter names, and surfaces only as an unexplained
`delta[]` row.

`device_delta` (issue #9409, additive top-level field) is the missing value
comparison: per leaf device model *both* netlists instantiate, each shared
parameter's values on each side, as a list of entries

```json
"device_delta": [
  {
    "model": "sky130_fd_pr__nfet_01v8",
    "parameter": "w",
    "reference": ["1", "2"],
    "extracted": ["1", "1.5"],
    "status": "differs"
  }
]
```

- **Scope.** `instance_params_not_carried`'s exactly: every `M`/`X`/`Q`/`D`/`N`
  card on each side, models matched case-insensitively and keyed by the
  reference's spelling, the reference's `.include`s read through, an `X` call
  targeting a locally defined `.subckt` a hierarchy edge on both sides, the
  extracted side expanded from the extracted top. A parameter only one side
  carries is **not** compared here (that is `instance_params_not_carried`'s
  report) and a model only one side instantiates is never a key (that is
  `model_mismatch`'s).
- **No instance pairing.** Devices have no stable name correspondence across
  the legs — `X$1` is an extraction's own numbering — so a parameter is
  compared as a *multiset* of values over the model's cards, never per
  instance name: the same values in another card order agree, and a repeated
  value is a difference. `reference`/`extracted` list each side's values as
  written on its cards, numerics first in ascending order; `parameter` is
  lowercased.
- **Values.** A value is read as a plain SPICE number once its outer
  `{...}`, `(...)` or quotes come off, with the shared suffix table —
  `0.15u` and `150n` are one value, `1meg` and `1m` are not. Anything else
  (a `.param` reference, `int(...)`, a product) makes the entry
  `status: "unevaluated"`, with the text as written and **no value guessed**:
  if any card on either side cannot be read, no verdict is given for that
  parameter.
- **`status`.** `"equal"` when the two multisets agree; `"differs"` when they
  do not — including whenever the model's card counts differ, since each
  value multiset differs with them (`model_mismatch` names the count as
  `kind: "count_only"`); `"unevaluated"` as above. Only `equal` parameters
  are omitted, so `[]` means every shared parameter value on every shared
  model agrees.
- **`null`** when no reference netlist was supplied (a bare `--extract-only`).

**`--device-equivalence <model>:<expr>` — comparing through the model's
rule.** Parameter by parameter cannot decide the case this field exists
for: the raw `w` and `l` are *expected* to differ when two conventions
describe one device. The repeatable flag declares the model-effective rule
for one model, and that model's cards are then compared **through it**
instead — one entry whose `parameter` is the expression and whose
`reference`/`extracted` are its numeric value per card:

```
klt pex inv.gds --deck sky130 --extract-only --reference-netlist schematic.spice \
  --device-equivalence sky130_fd_pr__nfet_01v8:w*l
```

A schematic NFET at `L=0.8 W=0.5` against the layout's `L=0.4 W=1` is
`differs` twice over parameter by parameter, and one device at `w*l`:

```json
"device_delta": [
  {"model": "sky130_fd_pr__nfet_01v8", "parameter": "w*l",
   "reference": [0.4], "extracted": [0.4], "status": "equal"}
]
```

- A hooked model gets **exactly one** entry — its raw `w`/`l` differences
  are the premise, not a finding — and every other model is still compared
  parameter by parameter. A model named twice is a usage error; a hooked
  model only one netlist instantiates emits nothing, as for any one-sided
  model.
- `<expr>` is plain arithmetic over the card's own parameters and nothing
  else: parameter names (case-insensitive), numbers with SPICE suffixes,
  `+ - * / **` and parentheses, with Python's precedence (`-w**2` is
  `-(w**2)`, `2**3**2` is `2**9`). A restricted parser evaluates it — never
  `eval`: no calls, no attribute access, no comparison or boolean operators.
  Arithmetic with no finite result (a division by zero, an overflow, a
  fractional power of a negative base) is `null` for that card, and the
  entry `unevaluated`, never an error.
- A malformed or non-arithmetic expression (`nfet:w;l`,
  `nfet:__import__('os')`, a missing `:`) is a **usage error**: exit `2`
  with the documented error envelope (`error.code:
  "pex_device_equivalence_invalid"`), refused inside the command before any
  file is read — and the same coded `PexError` for a library caller of
  `run_pex`.

**Reported, not enforced — the same precedent as
`instance_params_not_carried`.** `device_delta` never changes `status`,
`delta[]`, `coverage`, `extraction` or the exit code, in any mode:
testbench, `--measure-command`, `--flatten-schematic` (it reads the
flattened DUT the schematic leg ran, so a value set on a device nested in a
leaf cell is still compared), multi-top (every `--top`'s cards are the
extracted side against the one reference file, so a second top's cards are
never left out of the count), `--attach`/`--submit-only` and
`--extract-only`, under both `--engine klayout` and
`--engine klayout-runset`. `klt signoff`'s item-7 grading does not read it.

Not asked, and not done: `model_mismatch: null` keeps meaning "same models,
same counts", not "same model-effective value" — redefining it would break
a JSON field, and `device_delta` is the discriminating signal instead.
Neither *carrying* a parameter onto the extracted cards nor attributing a
`delta[]` row to one device is attempted here; the latter needs
simulation-side sensitivity, a separate concern.

`--format text` prints one line per entry, and only when the field is
non-empty:

```
device_delta: sky130_fd_pr__nfet_01v8.w  [differs]  reference=[1, 2]  extracted=[1, 1.5]
```

## Runset engine: a device family only the PDK runset recognises (`--engine klayout-runset`)

A block whose core device family only the PDK's own KLayout LVS runset
recognises (IHP's `pnpMPA` on `sg13cmos5l`; the curated `--deck` has no class
for it) used to have no honest `klt pex` route: every `delta[]` row compared
two different circuits. `--engine klayout-runset` extracts the leg through
`klt extract --engine klayout-runset` instead
([`extract.md`](extract.md), "Engine"), so the device set is the right one:

```
klt pex pnpMPA.gds --engine klayout-runset --deck-file sg13cmos5l.lvs \
    --top pnpMPA_lvs --extract-only --format json
```

**Without either `--deck` or `--parasitics-file`, this is a device-level extraction with no parasitics —
and a report from that route does not satisfy T1 item 7: `klt signoff`
refuses it (`unmet`, reason `no_parasitics`).**
[`design-evidence-tiers.md`](../design-evidence-tiers.md) item 7 is parasitic
verification; a parasitic-free runset leg has no R/C cards, so its `delta[]`
is a device-representation delta. **`--deck <curated>` (issue #6606) is the
route that closes the gap**: it additionally runs that curated deck with
parasitics and joins the two extractions by a measured geometric net
correspondence
([`../design/runset-pex-net-correspondence.md`](../design/runset-pex-net-correspondence.md)
records the decision and the refuted alternatives), attaching the curated
parasitic network to the runset devices:

```
klt pex pnpMPA.gds --engine klayout-runset --deck-file sg13cmos5l.lvs \
    --deck sg13cmos5l --top pnpMPA_lvs --extract-only --format json
```

**A via landing pad under its neighbors** (issue #12276). An unnamed pad that
the metals above and below also cover has one metal's exact outline but
several candidate roles. When its probes on every candidate role reach the one
curated net that the rest of the runset net reaches, the choice of metal makes
no difference: the net is matched and no gap is listed. If any of them misses
or reaches another net, the `ambiguous_layer` gap stays.

A derived resistor terminal strip under a landing pad can cover part of a
metal island already identified on the same runset net. When the entire
strip lies on that net's metal and has a single possible metal role, the
existing metal probes establish its coverage. A strip on a different
cluster, an overhang or an ambiguous metal role still leaves a gap.

**Inductor conductors** (issue #12242). The IHP runset takes a winding metal's
conductor as that metal minus the `IND` marker, so an unnamed layer may also
identify a metal by reproducing the complete islands of what the marker of one
of the `--deck`'s inductor entries leaves. The pins on winding metal inside the
marker are the inductor's terminals, not routing: they are not probed and
leave no gap.

<a id="a-source-layer-that-repeats-a-conductor-issue-11907"></a>
**A source layer that repeats a conductor** (issue #11907). A runset often
saves a conductor on an unnamed layer (`m0 = m0 & m0`, or any other derived
layer), and the correspondence then identifies it by geometry alone. A second
source layer/datatype with exactly the same islands, such as a purpose or
mask-assignment copy of a metal on another datatype, fits equally well. The
comparison cannot tell which of the two the runset read, so the nets on that
layer receive no parasitics. Each such `incomplete_geometry[]` entry names
every fitting pair in `coincident_layers` (`["102/0", "102/7"]`), and
`warnings` says which nets were withheld for them. If that leaves a `--pins`
port without a unique match, the run is refused instead (exit 1,
`merged_pin_unresolved`), and the error itself names the pin, the runset
net(s), the fitting pairs and the remedy below (issue #12176). A pin no such
net's probes reach is unaffected.

If the runset does not read one of those pairs, declare that in the
`--parasitics-file` (with or without `--deck`):

```json
"correspondence_ignore_layers": ["102/7"]
```

The correspondence then leaves the listed pairs out of the comparison, and
`extraction.net_correspondence.correspondence_ignore_layers` records them.
The declaration is your statement about the runset, which `klt` cannot check
from unnamed layers, so list only pairs you know it never reads. It changes
nothing else: split, merge and probe-coverage checks still withhold unsafe
pairings. A pair the extraction deck reads cannot be listed, and a run whose
runset database connects a listed pair to the circuit's nets, as shapes or as
text labels, is refused. An absent layer name or a layer nobody mentioned is
never taken as such a statement. Without the declaration, the other way out is
a runset that keeps the conductor's stream layer/datatype (connect the
`input(...)` layer itself, not a layer derived from it).

**`--parasitics-file` without `--deck`** (issue #11236) is the same merged
route with the coefficient file as the parasitic leg's deck: its `layers`
block names the conductors the correspondence probes and its tables supply
every attached R and C, so a process with no curated deck gets a parasitic
delta from its own numbers. The file's ground and overlap terms attach.
Both `metal_sidewalls` and `cross_layer_sidewalls` require the critical-net
selection described below. A file-backed merged leg supports `--digital-in-place`
when it attaches a parasitic network.

**Runset-only resistor and capacitor terminals.** Putting sheet resistance
between a port and a device terminal requires an eligible counterpart for
that terminal on the parasitic leg. The coefficient file supplies no resistor
or capacitor device definitions. On a matched net with positive sheet R,
`extraction.net_correspondence.series_resistance[].unmapped_terminals`
reports `no_curated_terminal` when the parasitic leg has no same-named
terminal on that net. If no terminal gets a leg, the topology is `shielding`
by default, or `unwritten` under `--unmapped-net-resistance unwritten`
(below). On a port net, the passive stays directly connected to the port.
Under `shielding` the written R runs from the port to a separate hub for
the ground capacitor and any coupling capacitors between matched nets;
under `unwritten` no R is written and the capacitors hang on the port
itself.

An internal wire joining two runset-only passives can also be lost *before*
terminal mapping. With `--pins IN,OUT`, a middle wire with no device terminal
or subcircuit pin on the parasitic leg can be purged even if labelled `MID`.
A probe that misses the purged cluster appears as `unresolved_probe` in
`extraction.net_correspondence.incomplete_geometry[]`. The runset device
cards still share the middle node, but the merge attaches no R or C to it.

The writer attaches each matched curated cluster to one runset node. An
extracted SG13G2 substrate tap can identify that node for a two-fragment
merge, as described below. Unresolved splits and merges appear in
`extraction.net_correspondence.disagreements`. The corresponding
`unmatched_runset_nets` and `unmatched_curated_nets` receive no cards.
The leg's `delta[]` covers the network actually written. `parasitics_carried` is
`true` exactly when at least one parasitic card attached — on a layout the
curated deck cannot read (labels off its `.pin` layers, PCell vias the pip
`klayout.db` engine cannot resolve — IHP's own `pnpMPA` testcase is the
measured example) the merged run honestly degenerates to the device-only
leg and item 7 still refuses it.

**`--digital-in-place` on this engine.** A plain runset leg has no parasitics
and is refused by name. The merged route carries the declaration: it has a
network to disclose, so a `mixed-signal` block whose devices only the runset
recognises can make the analog item-7 claim
([`design-evidence-tiers.md`](../design-evidence-tiers.md), T1 item 7). The
block's `boundary_paths` describe the cards the merge actually wrote — the
star or lumped R topology, the one substrate return node and its tie, and how
much of the curated network the correspondence carried — rather than quoting
the curated engine's model; see
["On the merged runset leg"](#on-the-merged-runset-leg-issue-11089). A merged
leg that attached no card at all is refused before any leg simulates, since
there is then nothing to disclose.

**Flags.** `--deck-file <runset.lvs>` is required under the engine and a usage
error (exit 2) under any other; `--deck-var`, `--device-param` and
`--runset-timeout` are runset-only and likewise usage errors otherwise (the
spelling, validation and error text are `klt extract`'s own).
`--device-model` is honoured. `--deck` under this engine is the merged
route above (it selects the curated *parasitic* deck and is never forwarded
to the runset extraction itself); without the engine it is the curated-deck
selector as always. `--label-layer` is honoured by the merged route's
curated leg (it is how a layout labelled off the deck's own `.pin` layers
still names its nets). A plain runset leg refuses it. `--device-param`
matters: without it every `X` card is parameter-free and the devices
simulate at the PDK subcircuit's own defaults, so a delta over them is not
a delta over the drawn sizes — it is the only way measured parameters reach
the cards (issue #5513).

**Top ports on a merged leg.** Use `--pins RP,RN` to expose declared
curated pin-layer labels on the runset's top subcircuit. Each requested
label must identify a distinct curated net with a unique runset match.
The header lists their final curated SPICE names in alphabetical order
(`.SUBCKT RES RN RP` in this example). Use the same order in the schematic
DUT. `--rename-declared-pins` also applies the curated extractor's
single-alias rename before the join. The ordered
`extraction.net_correspondence.declared_ports` rows record the declaration,
the curated name and cluster, and the original runset node and cluster.
A missing pin, a split net, an unresolved correspondence or a conflicting
node name produces `merged_pin_unresolved` before simulation. Omitting
`--pins` uses the top interface written by the runset.

On a planar extraction deck, if no net carries a missing pin's name, the
error lists the label layers the curated leg read, by role, and where the
layout draws that text.
Put the label on the pin's conductor on a listed layer, or read its layer
with `--label-layer <role>=<layer>/<datatype>` (role `poly` for a text on a
gate line, e.g. `--label-layer poly=5/25`). The flag **replaces** that role's
label layer rather than adding to it, so names drawn only on the replaced
layer are no longer read.

A net with no metal (a bare poly gate line) can be a port on a merged leg
(issue #11841). With nothing in the metal stack to probe, the
correspondence probes the runset net on its **own poly layer**, strictly
inside the poly it draws and outside the diffusion (the deck's active
layer), and binds the port when that layer is identified and the match is
unique. Device layers are never probed — the channel zone under a gate bar
belongs to the substrate and source/drain clusters — so a source or drain
net is never merged with or matched to the gate. The poly layer is
identified by its GDS layer/datatype or, for an anonymous runset layer, by
reproducing the complete islands of the source poly and of no other source
layer. A layer that merely lies inside the poly mask (a derived gate strip)
is not guessed at. A second source layer with exactly the poly islands
leaves poly ambiguous until
[`correspondence_ignore_layers`](#a-source-layer-that-repeats-a-conductor-issue-11907)
sets the copy aside. The join is not limited to ports: every metal-less net
it matches also receives the curated leg's parasitic cards for that net.
When the poly layer cannot be identified, or the runset's poly does not
agree with the source, the net stays unmatched and the leg refuses the pin
with `merged_pin_unresolved`: `no unique runset correspondence: no probe
reached this net from the runset side …` — the cause, and no
`--label-layer` hint, because the label was read. Every refusal happens before
simulation and leaves an existing output file untouched; whether the port's
net receives parasitic cards is the curated leg's own parasitics for it. A
runset that leaves a gate's poly apart from its contact now has that gate
reported as a **merge** (the poly bar and the gate metal each reach the
curated gate net) rather than matched through the metal alone.

<a id="runset-nets-that-reached-an-unresolved-pin-issue-12348"></a>
**Runset nets that reached an unresolved pin** (issue #12348). When probes
reach a pin but establish no unique match (a split or a merge, for example),
the error lists each of the runset nets those probes came from, once, sorted
by name:

```text
merged PEX pin 'A': no unique runset correspondence. Runset nets whose probes reached this pin: \$1, \$10
```

Inspect these nets in the runset's LVS database. The list is evidence, not a
binding: it includes a net whose only probe to reach the pin was a tentative
one, on an unidentified layer. `\$10` is the SPICE spelling of the database's
unnamed net `$10` (JSON escapes the backslash as `\\$10`). A name this leg
respells is followed by the name the database carries, such as
`XB_vb1 ('XB.vb1' in the runset database)`. If one of the listed nets is also
withheld by
[coincident source layers](#a-source-layer-that-repeats-a-conductor-issue-11907),
the error names those layers and the remedy before the list.

Merged port binding requires per-net label positions. With a FinFET deck
such as ASAP7, the error reports that these positions are unavailable.

**SG13G2 rails with a substrate tap.** With `--deck sg13g2`, two runset
nets can reach one measured curated cluster because the runset extracts a `ptap1`
between the contact and the substrate. Both fragments must have complete
probe coverage of just that cluster, with no third fragment reaching it.
The selected runset circuit must contain a two-terminal resistor-class
`ptap1` whose `TIE` and `WELL` connect those exact nets. Parallel taps must
agree on which end is the rail. The writer keeps the device, assigns the
cluster once to the `TIE` rail, and leaves `WELL` as a separate node.
To expose the rail, declare its drawn runset name. The label must uniquely
identify the rail side of the tap. Without a bridging tap this merge stays
unresolved and declaring a port on it gives `merged_pin_unresolved`.

The two-contact fixture runs from the repository root with standalone KLayout,
ngspice and IHP-Open-PDK v0.3.0 installed under `$PDK_ROOT`.

```bash
fixture=tests/fixtures/pex_substrate_tap
deck="$PDK_ROOT/ihp-sg13g2/libs.tech/klayout/tech/lvs/sg13g2.lvs"
klt pex "$fixture/tap.gds" "$fixture/bench.json" --top TAPS \
    --engine klayout-runset --deck-file "$deck" --deck-var run_mode=deep \
    --deck sg13g2 --pins VSS --rename-declared-pins --outdir port \
    -o port.spice --format json > port.json
```

The bench drives the rail through 1 MΩ with the capacitor return at AC
ground. At 1 GHz it measures 1 V on the device-only schematic and about
0.25018 V on the extracted rail (exit 0). For extraction alone, replace
`"$fixture/bench.json"` with `--extract-only` (exit 4, `not_checked`).

In `port.json`, `extraction.parasitics_carried` is true.
`extraction.net_correspondence.declared_ports[0]` binds `VSS` to the
runset rail. Its `retained_tap` field, also on the `matched[]` row, records
the tap class, instance names, body node and body cluster ID. These
`port.spice` cards show the port, tap endpoints and single R/C branch.

```spice
.SUBCKT TAPS VSS
X$1 VSS SUB ptap1
RVSS_plr VSS VSS__kltph 0.9533
CVSS_plc VSS__kltph vsubs 6.15935e-16
```

`klt extract "$fixture/tap.gds" --top TAPS --deck sg13g2 --parasitics --pins VSS --rename-declared-pins --no-netlist --format json`
reports 0.9533 Ω and 0.615935 fF in `parasitics.nets[]` for `VSS`.
The separate `Rvsubs_dctie` card supplies the DC return.

**Refused by name, never silently ignored.** Every option that only makes sense
with a richer curated parasitic model is refused with the flag spelled out
(`engine 'klayout-runset' cannot honour --critical-net, --distributed-rc …`),
exit 1. A **plain** runset leg refuses all of them, `--critical-net*`
included: it has no parasitics for the lateral pass to add to. The **merged**
route, which serves the curated deck's default lumped model, refuses
`--distributed-rc` (it needs `--critical-net` to name its nets, and both
runset shapes re-emit a lumped per-net network, never a ladder),
`--resistance-graph*`, `--resistance-network` (both runset shapes re-emit
lumped per-net networks; issue #6899), `--mom-rlc-*`, `--parasitic-variant`,
`--substrate-tie-ohms`, `--deck-option`, `--tie-declared-pins`,
`--top-cell-pins`, `--def-pins`, `--pin-source-cells` (issue #9556: a plain
runset leg has no curated pin promotion to steer, and a merged leg's ports
are fixed by "Top ports on a merged leg" above — a control applied to its
curated side could not reach them), `--pdk`, `--pdk-root` (the same table
`klt extract` refuses them from), plus `--label-layer`, `--pins` and
`--rename-declared-pins` on a plain runset leg, `--device-only-leg` (the runset
leg *is* already the parasitic-free one) and `--tie-net` (it ties nets the
curated deck reports as unbiased PMOS bodies, which this engine never
computes). `--digital-in-place` is refused on a plain leg (it
has no boundary path to disclose; the merged route carries the declaration).
`--dry-run` is refused too: its preflight
models the curated deck and parasitics; use `--extract-only` to exercise the
extraction without a measurement leg. `--backend batch` is **not** refused:
`klt extract` refuses it because that verb would ship the extraction off-host,
where the standalone `klayout` binary is not, but `klt pex --backend` only
reaches the `klt sim` legs — the extraction always runs here (both legs of
the merged route included).

**`--critical-net*` on the merged route** (issue #11075). The merged route is
the one runset shape that honours `--critical-net`, `--critical-net-pattern`,
`--critical-net-all` and `--critical-net-exclude`. The lateral (same-layer,
sidewall) pass runs on the **curated** leg, so a pair of parallel wires on one
level gets the lateral term in its coupling capacitor on the runset nodes:

```
klt pex route.gds --engine klayout-runset --deck-file pdk.lvs \
    --deck sg13g2 --critical-net VIC --extract-only --format json
```

The selectors resolve against **curated** net names, never runset ones: a
matched named runset net keeps its own name in the leg
([`../design/runset-pex-net-correspondence.md`](../design/runset-pex-net-correspondence.md)),
which can differ from the curated label the pass was scoped by. Each pair the
pass finds is carried like any vertical pair, so one whose endpoint the
correspondence cannot place is listed in
`extraction.net_correspondence.omitted_couplings` (`unmatched_endpoint` or
`ambiguous_label`) and gets no card. A selector that matches no net is
reported in `warnings`, in `klt extract`'s own words, and adds nothing.

`--critical-net probe:<name>` is refused on this route before extraction:
`klt pex` takes no `--probe`, and the probes the correspondence generates
internally are not selectable. `literal:<name>` names a net whose own label
starts with `probe:`. This route takes one `--top` (see ["Flags refused with
two or more `--top`"](#flags-refused-with-two-or-more---top)).

**What the envelope says.** Additive `extraction` fields, present **only** under
this engine (a default-engine envelope is byte-identical to one produced before
the route existed; `schema_version` stays `2`):

| Field | Meaning |
|---|---|
| `extraction.engine` | `"klayout-runset"`. |
| `extraction.parasitics_carried` | `false` for a plain runset leg (no R/C cards). For a merged leg (`--deck`, issue #6606): `true` exactly when the net correspondence attached at least one parasitic card; `klt signoff` refuses a `false` for item 7 (`no_parasitics`). |
| `extraction.net_correspondence` | Merged legs only. Each `matched[]` row gives the runset node and `runset_cluster_id`, plus the curated label and `cluster_id` (the curated parasitic row’s `net_id`). `unmatched_runset_nets` and `unmatched_curated_nets` list names. `unmatched_curated_clusters[]` identifies each unmatched parasitic island by `{curated, cluster_id}`. Split disagreements include `curated_cluster_ids` in the same order as `curated_nets`. Merge disagreements include the curated `cluster_id`. `incomplete_geometry[]` names each affected `runset_net` and the reason (`ambiguous_layer`, `unidentified_layer`, `no_interior_probe`, `unresolved_probe` or `coordinate_mismatch`). Layer-specific entries also give the runset database's `layer_index` and `candidate_roles`, plus `coincident_layers` (source `layer/datatype` strings) when two or more stream layers fit the unnamed runset layer exactly ([see above](#a-source-layer-that-repeats-a-conductor-issue-11907)). These nets receive no parasitic cards. The block also gives `probe_count`, `deck` and `attached_card_count` (the cards written, less any zero-valued coupling capacitor: a coupling the curated report rounds to zero still has its card, but carries nothing), and `correspondence_ignore_layers` when the parasitics file declares any. |
| `extraction.net_correspondence.series_resistance` | Merged legs only ([#11528](https://github.com/2AMLogic/klayout-tools/issues/11528)). One row per matched net that the curated leg reports, in `matched[]` order: `{runset, runset_cluster_id, curated, cluster_id, resistance_ohm, topology, hub, written_resistance_ohm, unwritten_resistance_ohm, legs[], unmapped_terminals[]}`. `topology` is `"star"` when the net’s R was written over its runset device terminals, `"shielding"` when nothing mapped and the net kept one lumped R between its node and its capacitor hub (the default; no signal crosses it at DC, but in AC and transient analysis it screens the net’s own capacitance — see [the form of a net nothing mapped](#a-net-no-terminal-of-which-could-be-mapped---unmapped-net-resistance)), `"unwritten"` when nothing mapped and `--unmapped-net-resistance unwritten` left the R out with the capacitors on the net’s own node ([#12071](https://github.com/2AMLogic/klayout-tools/issues/12071)), `"none"` when the curated net carries no series R. `hub` is the node the ground capacitor (and any coupling capacitor) hangs on — the net itself under `"star"` and `"unwritten"`, `<net>__kltph` under `"shielding"`. `legs[]` is one `{device, terminal, node, resistance_ohm, curated_device, curated_terminal}` per mapped terminal: the runset `devices[]` name and terminal key, the leg node it was moved to (`<net>__kltt<i>`, `i` its index in the curated net’s `terminals[]`), and the curated star’s own per-terminal value, written as `R<net>_plt<i>`. A leg of a [group of parallel units](#parallel-units-pair-as-a-group) ([#11908](https://github.com/2AMLogic/klayout-tools/issues/11908)) also carries `group`: `{resistance_rule, resistance_ohm, curated_devices[], runset_devices[]}`. Its `resistance_rule` is `"even_share"`: the leg’s `resistance_ohm` is `group.resistance_ohm` (the sum of the curated legs of `curated_devices[]` on this net and terminal) divided by the number of `runset_devices[]`, and `curated_device` only names the leg slot, not the device this unit is. A leg without `group` was paired uniquely. `written_resistance_ohm` is the R the netlist carries for the net and `unwritten_resistance_ohm` the curated star’s leg R left out. `unmapped_terminals[]` identifies each unmapped terminal and gives the reason: `{"side": "runset", device, terminal, reason, candidates[]}` for a runset device terminal (`no_curated_terminal`: the curated star gives the net no terminal of that name; `no_resistance`: every same-named curated terminal carries no leg resistance (a `drop-r`-style variant, which this route refuses, is the only way the curated star makes one); `device_mismatch`: the runset device disagrees with every same-named curated terminal on a matched net, or declares a different terminal set; `ambiguous_device`: a pairing fits but none can be singled out, and the devices do not move as [groups that pair](#parallel-units-pair-as-a-group); the row's [`ambiguity`](#why-a-terminal-is-ambiguous_device) says why; `card_mismatch`: the device’s `X` card does not carry the nodes the report names, so it was left as written; `child_circuit_pin`: an `X` instance of another circuit, whose terminal sits inside a child circuit the join does not enter), and `{"side": "curated", device, terminal, resistance_ohm, reason, candidates[]}` for a curated star leg with no runset terminal (`no_runset_terminal`, `device_mismatch`, `ambiguous_device`). `candidates[]` names the other side’s same-named terminals, whether or not the evidence allows them. An `ambiguous_device` row on either side also carries [`ambiguity`](#why-a-terminal-is-ambiguous_device) ([#12072](https://github.com/2AMLogic/klayout-tools/issues/12072)). Under `star`, an unmapped curated leg contributes to `unwritten_resistance_ohm`. Under `shielding`, the full net resistance is written on the capacitor branch. Under `unwritten`, `written_resistance_ohm` is `0` and `unwritten_resistance_ohm` is the whole `resistance_ohm`. |
| `extraction.net_correspondence.shielding_resistance_nets` | Merged legs only ([#12071](https://github.com/2AMLogic/klayout-tools/issues/12071)). The written node names of every matched net the netlist keeps in the `shielding` form with a positive ground or coupling capacitor written to its hub, in the order the merge wrote them; `[]` when none. A non-empty list is what the run’s `warnings[]` entry about the form names: the R screens those nets’ capacitance in AC and transient analysis. A `shielding` net with no capacitor on its hub screens nothing and is not listed; its `series_resistance[]` row still says `shielding`. Nets with no `series_resistance[]` row (no runset `devices[]` to join on) appear here too. |
| `extraction.params_not_carried` | `{class: [PARAM, …]}` — the measured parameters the `X` cards do **not** carry, per device class, copied from `klt extract`'s own `params_not_carried`. `{}` once every parameter is declared with `--device-param`. |
| `extraction.device_counts` | `{class: count}` — what the runset recognised, so a reader sees a family is present (or absent) without the extract JSON. Counted over the **instantiated hierarchy**, not the selected circuit alone: a hierarchical runset's top often holds no device itself (its devices sit in called cells), and the selected circuit's own count would read `{}` for a design full of them. Equal to `klt extract`'s `device_counts` for a flat runset, and to its `instantiated_device_counts` always. |
| `extraction.device_count` | The total of `extraction.device_counts` — under this engine it replaces the echo of `klt extract`'s selected-circuit `device_count`, so the two never disagree. |
| `extraction.extra_circuits` | `[circuit, …]` — the circuits the runset wrote besides the selected one; `[]` for a flat runset. A non-empty list is how a reader knows the extraction is hierarchical and that `extraction.net_count` still describes the selected circuit alone (nets inside a called cell are not summed: a net is not a per-instance quantity). |
| `extraction.critical_nets` | Merged leg only, and only under a `--critical-net*` selector (issue #11075): the request echoed back, or the resolved **curated** names for the pattern/all forms — the same echo the default engine reports. `[]` otherwise, as on a plain runset leg. There is no union across tops here: `--engine klayout-runset` refuses two or more `--top` values. |
| `extraction.lateral_coupling` | Merged leg only, and only under a `--critical-net*` selector (issue #11075): `klt extract`'s own capability signal for the lateral pass — `"computed"` when the curated deck has a `metal_sidewalls` coefficient, `"unmodelled"` when it has none (`sg13cmos5l`), so a zero coupling capacitor is distinguishable from a deck that cannot model one. Requested-ness, not matched-ness. Absent otherwise, so an envelope without a selector is unchanged. |

`extraction.deck` is `null` and `extraction.model` is `null` on a plain
runset leg (no curated deck ran); on a merged leg `extraction.deck` is the
curated deck's name and `extraction.model` is the curated model with its
`resistance` entry replaced by the merged leg's own statement of what it
wrote (the star over mapped terminals, the fallback form, and that contact
and via resistance is not included; [#11528](https://github.com/2AMLogic/klayout-tools/issues/11528)).
`extraction.parasitic_integrity` is `null` because the merged network has no
integrity assessment. `provenance.runset` carries the
runset's `deck_file`, `content_hash` and `klayout_application_version`
either way — and `provenance.klayout_version` is that same application
version, with the pip wheel in `provenance.klayout_module_version` (issue #9670:
the extraction's block is copied through, and `klt extract --engine
klayout-runset` follows the #5660 rule `klt drc --engine klayout` does; a
report written earlier recorded the wheel in `klayout_version`) — and
`provenance.deck` is likewise the **runset's**
`{name, content_hash, released}` block — its `name` is the runset file's
basename and its hash equals `provenance.runset.content_hash`. On a merged
leg only, `provenance.curated_deck` pins the deck the R/C cards came
from (issue #9391): `{name, content_hash, released}`, the block a
default-engine report puts at `provenance.deck` — the curated deck's, or the
coefficient file's own block when `--parasitics-file` stood in for `--deck`
(issue #11236) — so both deck versions that shaped the report are pinned.
`extraction.coefficient_file` names that file when one was given. A plain runset leg and a default-engine report
carry no `curated_deck` key. The merged leg's own netlist header names the
deck and the match counts, and its written cards are the curated lumped model
carried onto the runset devices ([#11528](https://github.com/2AMLogic/klayout-tools/issues/11528)):
per matched net, a star over the device terminals the terminal join mapped
(one series `R` per mapped terminal, carrying the curated star's own
per-terminal value, from the terminal's leg node `<net>__kltt<i>` back to the
net, which is the hub), a ground `C` on the hub, matched coupling between
hubs, and the substrate DC tie; a net no terminal of which could be mapped
gets one of two forms
([below](#a-net-no-terminal-of-which-could-be-mapped---unmapped-net-resistance)):
one lumped series `R` between the net's node and a `<net>__kltph` hub
holding the capacitors, which no signal crosses at DC, or — under
`--unmapped-net-resistance unwritten` — no `R` and the capacitors on the
net's own node. The join is by evidence — same terminal name, same
device terminal set, and agreement on every terminal whose net the
correspondence matched — and never by name or order, so a terminal that
cannot be placed unambiguously stays on its original node, except for
[parallel units that pair as a group](#parallel-units-pair-as-a-group). Its row in
`extraction.net_correspondence.series_resistance[]` gives the reason.
Contact and via (cut)
resistance is not included: the legs come from the sheet resistance of the
net's conductor fragments only, and `extraction.model.resistance` says so in
this leg's own words rather than the curated star's (`cut_landings[]` is a
`klt extract` field this route does not emit). See
[`../design/runset-pex-net-correspondence.md`](../design/runset-pex-net-correspondence.md).
The merged extraction publishes the SPICE file after both extractions and the
merge succeed. A coordinate mismatch with the source geometry withholds all
matches. A metal fragment without an interior grid point also withholds all
matches because the fragment could share a curated cluster with another net.

Renames and parasitic cards apply only inside the selected subcircuit.
When a runset label needs a different SPICE spelling or collides with another
node, `runset_node_renames[]` records its `original` label, `runset_cluster_id`
and resulting `node`. Geometry matching uses the cluster ID for every spelling.
Each same-labelled island retains its own R/C values. Gate-sidewall pairs
identify endpoints by cluster ID, including coupled substrate references.
Other curated coupling rows identify endpoints by label. The writer records
each skipped pair in `omitted_couplings[]` with its two `curated_nets` and a reason of
`ambiguous_label` or `unmatched_endpoint`.

When ground capacitors are written, `substrate_return` records their actual
SPICE `node`, the `curated` substrate name, its original `runset` match and
`tie_resistance_ohm`. A null `runset` means the caps return to a separate
substrate node with a DC tie to SPICE ground. Its connection to a runset
device body is unverified. The signoff citation carries this disclosure.

**`body_bias` is assessed on this route too** (issue #11088), from the
runset's own `devices[]`/`nets[]`: this engine has no curated floating-body
check to reuse, so before #11088 the block could only say `"not_assessed"`.
The rule is a **DC bias path**. For every MOS device of either polarity (a
device with a `g` terminal; a bipolar's `b` is its base, not a body), its `b`
net is biased when it carries a name, or reaches a named net through devices
whose KLayout class conducts DC — `resistor`, `resistor_with_bulk` or
`inductor` in `klt extract`'s `device_class_kinds`, i.e. a well or substrate
tap the runset extracted as a device (IHP's labelled `ntap1`/`ptap1`) or a
resistor. Every transistor, a capacitor and a junction diode block one. An
unlabelled tap is never a device: the runset joins it to its rail by
connectivity, so the body already sits on the named rail net. A well the
runset left anonymous therefore reads `biased` when a tap device joins it to
a labelled rail, and `unbiased` when nothing does.

- `biased` / `unbiased` are measured, with `unbiased_device_count`,
  `unbiased_nets` and `unbiased_pmos_body_nets` shaped as for a curated leg.
  Under this engine they cover **every** MOS body of either polarity, not
  PMOS alone: the key keeps the block's shared shape, so
  `unbiased_device_count` is not a PMOS-only count either.
- `not_assessed` means looked, and the netlist does not carry enough to
  decide. Counts are `null` and an additive `reason` names the limit:
  `devices_not_reported` (no `devices[]` in the report),
  `hierarchical_netlist` (the runset wrote devices outside the selected
  circuit, whose bodies `devices[]` does not describe — re-run the runset
  flat, for `sg13cmos5l.lvs` with `--deck-var run_mode=flat`, to assess
  them), or `unknown_device_class` (a body net with no path reaches a device
  whose class the report does not type). A floating body found in the
  selected circuit still reads `unbiased` beside either limit — a known
  defect outranks an unknown — and the counts then describe the selected
  circuit alone.

Nets are reported as the written netlist spells them, so on a merged leg an
anonymous well that adopted a curated label, or was bound to a declared
port, is a named net and reads `biased`.

**`model_mismatch` carries over** — in delta mode (reference netlist vs the
runset-extracted leg) and in `--extract-only --reference-netlist`. This is the
disclosure that matters most here: runset recognition is sensitive to mask
idioms the curated deck ignores (a deliberate n+ implant marker ring on
`nsd_drw`/`nsd_block` empties `bjt_derivations.lvs`'s `pnp_b` derivation, so a
stream can be invisible to *both* engines at once). A family the runset fails
to recognise shows up as a non-null `model_mismatch` with the family in
`reference_only`, rather than being silently compared — and, in delta mode,
an otherwise passing run then reports `status: "not_checked"` with a
`warnings[]` entry (issue #9443). The runset's cards are
`X` calls onto the class name, with any `--device-param` `name=value` words
trailing — which the comparison ignores, as for every `X` card.

**`instance_params_not_carried` carries over the same way** (issue #8196):
the same top-level field, computed against the runset leg. Without
`--device-param` the `X` cards carry no parameter at all, so every
call-site parameter the reference sets on a shared class is named — for
`X1 A B C D NMOS W=1 L=1 NRD=0.5` against a parameterless `NMOS` card,
`{"NMOS": ["l", "nrd", "w"]}`. That is not the runset's
`extraction.params_not_carried` (above), which names the *measured*
KLayout parameters the cards lack by class and is a function of the runset
alone; this one names what the *reference* writes, which that field cannot
know.

**`device_delta` carries over too** (issue #9409): the `--device-param`
values the runset cards do carry are compared by value against the
reference's, per shared class. Without `--device-param` the cards carry no
parameter at all, so nothing is shared and the field is `[]` — the
omissions are `instance_params_not_carried`'s to name.

**A hierarchical runset is compared by what it instantiates.** A runset that
does not flatten (KLayout's `deep` directive, or sub-cells it keeps) writes
every circuit it produced, so the extracted netlist holds `X` calls into
locally defined `.subckt`s. The extracted side of `model_mismatch` expands
those calls from the selected top: an `X` card whose target is defined in the
same file is a hierarchy edge, not a device, and contributes what its target
instantiates once per call. The cell name is therefore never reported as an
`extracted_only` family, and a device inside a cell called twice counts twice —
so the same layout compared against the *flat* output of the same runset
reports `model_mismatch: null`, while a genuinely missing family or a wrong
instance count is still named. A flat extraction (every curated-deck output,
and a runset's default flat mode) is counted by the plain card scan exactly as
before. Only the **extracted** side is expanded: a hierarchical *reference*
still counts a nested device once per definition (the caveat above), and a
reference's `.include`d PDK subcircuits are never expanded into their
internals.

**`klt signoff`.** An item-7 `pex` citation (and the aggregation-mode `detail`)
carries the same three disclosure fields as `pex_extraction` — `engine`,
`parasitics_carried`, `params_not_carried` — beside `body_bias`; absent for a
curated-deck run. Reported, not graded on. The text rendering of item 7 prints
both beside the citation: a `pex extraction:` line (`engine=klayout-runset,
parasitics_carried=false, …` and what that means for the `delta[]` rows) and a
`body bias:` line, which on this route reads as a curated leg's for a
`biased`/`unbiased` verdict (issue #11088). A `not_assessed` verdict reports
**no count** — the counts are `null` (the signoff `body_bias` block carries
`null` for `unbiased_device_count` and `unbiased_nets` alike), so nothing is
rendered as a measured `0`.

**`--attach`.** A `--submit-only` manifest records the engine arguments in its
`request` (`--deck-file` as an absolute path), so a bare `--attach` rebuilds the
same runset invocation.

### Parallel units pair as a group

On the merged leg, N parallel units with the same nets on every terminal give
N × N pairings, and no evidence picks one
([#11908](https://github.com/2AMLogic/klayout-tools/issues/11908)). They are
paired as a group instead:

- Within one extraction, devices form a group when they have the same class,
  the same `params` (junction geometry `as_um2`/`ad_um2`/`ps_um`/`pd_um`
  apart, which differs between the end and inner units of an array), the same
  terminal set, and every terminal on the same net cluster. A dangling
  terminal, or one whose net cannot be identified (a name on several nets with
  no curated star leg to name the cluster), keeps its device out of any group.
- A curated group pairs with a runset group only when the pairings the join
  allows, taken over all matched nets together, connect those two groups to
  each other and to no other device, and both hold the same number of units.
  Units reported combined by one engine, a missing unit, or two device models
  on the same nets are therefore still refused.
- Each unit of a paired group takes an **even share** of the group's curated
  leg R, per net and terminal, so the net's written R is the sum of the curated
  legs. The curated star weights each leg by position, and connectivity does
  not say which unit is where, so no unit is given another's individual value.
  A terminal moves only when every unit of both groups has it on the net.

Class names and parameters are compared within each extraction only: the two
engines name device classes their own way. Fingers that read source and drain
mirrored differ in a terminal net, so they form groups of their own.

### Why a terminal is `ambiguous_device`

Each such row carries `ambiguity`
([#12072](https://github.com/2AMLogic/klayout-tools/issues/12072)), which
describes the set of [groups](#parallel-units-pair-as-a-group) that the allowed
pairings link to the row's device, over all matched nets:

```json
{
  "cause": "multiple_partner_groups",
  "curated_groups": [["A1", "A2", "A3"], ["A4"]],
  "runset_groups": [["$2", "$4", "$6"], ["$8"]],
  "unverified_nets": [
    {"side": "curated", "net": "X", "cluster_id": 7, "reason": "unmatched_net"}
  ]
}
```

- `curated_groups[]` / `runset_groups[]` are the devices the join could not
  tell apart. Devices in one inner list are interchangeable within that
  extraction. A list of one can also be a device with a dangling terminal or
  a net that cannot be identified.
- `cause` is one of:

  | `cause` | Meaning |
  |---|---|
  | `multiple_partner_groups` | More than one group on at least one side is linked, so no group has one exclusive partner. |
  | `group_size_mismatch` | One group on each side, with different device counts (a unit missing or reported combined, or some units' terminals disagreeing with the other extraction). |
  | `group_not_whole` | One group on each side, with equal counts, but on this net and terminal they cannot move as a whole (for example a curated unit has no leg with resistance there). |

- `unverified_nets[]` names the nets that could not check one of these devices
  against another: `{side, net, cluster_id, reason}`. `unmatched_net` is a
  curated net the correspondence left unmatched, listed when one side's devices
  sit on different nets on that terminal. `ambiguous_label` is a name on
  several nets of the `side` extraction (`cluster_id` is `null`). A net that
  all of a side's devices share is not listed when it is merely unmatched.

To resolve a refusal, start with `unverified_nets[]`: a net that becomes
matched, or uniquely labelled, is checked again. Parameters such as `w_um` are
**not** compared between the two extractions, so units that differ only in size
on the same nets (`multiple_partner_groups` with an empty `unverified_nets[]`)
stay refused; only a difference in the nets they reach separates them.

### A net no terminal of which could be mapped (`--unmapped-net-resistance`)

When the terminal join maps no terminal of a matched net that carries series
R, nothing says where that R would go, and the merged leg writes one of two
forms for it ([#12071](https://github.com/2AMLogic/klayout-tools/issues/12071)):

- `shielding` — **the default**, and the only form before #12071. One lumped
  `R` from the net's node, where every terminal stays, to a fresh
  `<net>__kltph` hub that holds the ground capacitor and any coupling
  capacitor. No signal crosses the R at DC, so it puts no extracted R in a
  signal path. But in AC and transient analysis the capacitors' current does
  cross it. For a capacitance C to AC ground, above 1 / (2 π R C) the R
  screens it, and the net loads its driver as R rather than as C. With
  R = 30 kΩ and C = 100 fF that corner is about 53 MHz. What a coupling
  capacitance presents also depends on its other end, whose own R, if it has
  one, is in series: 100 fF between two such 30 kΩ nets, with the other net
  held at AC ground, loads the driver as about 60 kΩ well above a corner near
  27 MHz, and with both ends driven in phase it draws no current in either
  form. A large or overstated lumped R can therefore make a loop or an edge
  look *less* loaded than no R at all, which is optimistic for stability and
  delay.
- `unwritten` — under `--unmapped-net-resistance unwritten`. No `R` and no
  hub: the ground capacitor hangs on the net's own node, every coupling
  capacitor that involves the net attaches to that node (each exactly once,
  including one between two such nets), and the net's `series_resistance[]`
  row reports the R as not written: `topology` `"unwritten"`,
  `written_resistance_ohm` `0`, `unwritten_resistance_ohm` equal to
  `resistance_ohm`, `hub` the net itself. No extracted R then screens the
  net's capacitance: a capacitance to AC ground loads the driver in full at
  every frequency, where the `shielding` form loads it as R above the corner.
  What a coupling capacitance presents still depends on how the net at its
  other end moves and on any R between it and its driver. Like `shielding`,
  the form claims no wire delay for the net. Nets with mapped terminals are
  written as a star either way; port names and order do not change.

```
klt pex block.gds --engine klayout-runset --deck-file pdk.lvs --deck sky130 \
    --unmapped-net-resistance unwritten --extract-only --format json
```

Whichever form was written, the report says so. `series_resistance[]` gives
the `topology` per matched net (a net with no runset `devices[]` to join on
publishes no row), `extraction.net_correspondence.shielding_resistance_nets`
lists the written node names of every net whose capacitance the `shielding`
form screens (a positive ground or coupling capacitor sits on its hub), and
whenever that list is non-empty the run carries one `warnings[]` entry that
names those nets and states the AC effect, so a reader of a report cannot
mistake the form for a signal-path R. Under `unwritten` — or when every net
mapped a terminal, carries no R, or has no capacitor behind its R — the list
is empty and the warning is absent. A merged leg whose only parasitic cards are these capacitors still
counts them (`attached_card_count`, `extraction.parasitics_carried`).

The flag is the merged route's alone: `--engine klayout-runset` with `--deck`
or `--parasitics-file`. On the curated engine, on a plain runset leg and
with `--dry-run` it is refused by name before anything is read, as a flag
naming a form no other route writes would otherwise be silently dropped.

The choice between the two is the caller's. `shielding` remains the default
because switching it would change the simulated result of every run that has
such a net, and a baseline measured against it should move deliberately: a
loop or an edge whose stability or delay was measured in the `shielding` form
is worth re-measuring under `unwritten`, where no extracted R screens the
net's capacitance.

## ASAP7: the extracted legs are adapted to BSIM-CMG automatically (issue #5128)

ngspice runs ASAP7's BSIM-CMG only through OSDI, which needs `N` cards, while
`klt extract --deck asap7` writes `M` cards. With `--deck asap7`, `klt pex`
writes an adapted copy of the extracted netlist (and of the `--device-only-leg`
netlist) under the work directory using
`klayout_tools.asap7_bsimcmg.adapt_extracted_netlist` — the same rewrite
[`klt sim`](sim.md) documents — and points the extracted leg's DUT `.include`
at that copy. The raw extracted netlist, `netlist`, `--tie-net` rewrite and
`extraction.netlist_sha256` stay on the unadapted `M`-card file.
`extraction.netlist_adaptation` names the adaptation applied. `*` comment
lines pass through the adaptation verbatim, so a `* Generated by …`
provenance header from the extracted netlist lands unchanged in the adapted
copy: the adapted bytes are the adapter's output, not its authorship claim.
The adapted copy is a work-dir artefact derived from the unadapted netlist,
whose digest is `extraction.netlist_sha256`. A card the adaptation refuses
(e.g. one carrying `NF=`/`AS=`/`AD=`) fails the run with a `PexError` naming
the card.

### The schematic leg is adapted too (issue #11157)

In testbench mode the schematic DUT may be written with `M` cards carrying
`NFIN=`. `klt pex` writes an adapted copy
(`<outdir>/dut.schematic-dut.asap7-osdi.spice`) and runs the schematic leg on a
DUT-swapped copy of each testbench that includes it. Your files are not
modified, and `reference_netlist`, `testbenches[].schematic_netlist` and their
hashes still describe the original. A DUT that already uses `N` cards (no `M`
card) is run as written, with no copy.

The schematic rewrite is narrower than the extracted one, because the file is
hand-written:

- only `M` cards change (`M<name>` becomes `N<name>`, so a probe of a device's
  internal quantity is spelled `@n.…` rather than `@m.…`); every other line is
  copied, except that a relative `.include`/`.lib <path>` is made absolute
  against the DUT's own directory;
- `W=` and a `PARAMS:` separator are dropped; every other token is kept, so
  `m=` still multiplies, and a parameter BSIM-CMG does not know is refused by
  ngspice rather than ignored;
- a card without `NFIN=`, or with `NF=`/`FINGERS=`/`AS=`/`AD=`/`PS=`/`PD=`,
  fails the run with a `PexError` naming the schematic file and line;
- only the DUT file itself is rewritten: an `M` card carrying `NFIN=` in a file
  it `.include`s is refused by name. `--flatten-schematic` inlines definitions
  held in the DUT file, and the flattened copy is then adapted.

`--dry-run` makes the same refusals (except under `--flatten-schematic`, whose
flattened file it does not build). Other decks are not adapted. The netlist
diagnostics (`model_mismatch`, `device_delta`, …) still compare the DUT as
written, or as flattened.

## Separating device representation from parasitics (`--device-only-leg`)

**`delta[]` against a literal schematic is not a pure parasitic delta.** The
extraction carries the *drawn* devices — units and fingers as separate
instances, each with its own AS/AD/PS/PD diffusion geometry, plus dummies —
while a schematic commonly writes one lumped instance (`ng=1`, full width).
Compact models do not treat those as the same device (narrow-width effects,
diffusion geometry, current-mirror ratios set by fingers of different unit
widths), so `delta[]` mixes representation effects with parasitic ones.
Whenever [`model_mismatch`](#a-device-model-divergence-invalidates-the-comparison-too-model_mismatch)
reports instance-count differences, read `delta[]` with that in mind; in one
observed use the representation step alone moved quiescent current by about
25 % and DC gain by about 8 %.

`--device-only-leg` (issue #3298) isolates the two. It re-runs the same
extraction with parasitics off — the same extracted devices and diffusion
geometry, no `R`/`C` cards and no `<net>__tN` star nodes; nothing is parsed
or stripped from the parasitic netlist, so no internal node naming is
depended on — writes it beside the extracted netlist as
`<name>.device-only<ext>`, and re-runs every testbench against it as a third
`klt sim` leg. Each `delta[]` row then adds:

- `device_only_value` — the measurement on the parasitic-free leg;
- `representation_delta_pct` — device-only vs schematic (representation and
  geometry effects), by the `delta_pct` rule;
- `parasitic_delta_pct` — extracted vs device-only (the parasitics alone), by
  the `delta_pct` rule with `device_only_value` as the base;
- `device_only_status` — `"skipped"` for a schematic-only observation. Otherwise
  it records that leg's own measurement status, or `"error"` when the leg produced no result.

For positive-valued measurements the parts reconcile:
`(1 + representation/100) * (1 + parasitic/100) == 1 + delta_pct/100`, within
rounding. A part is `null` when a value it needs is missing or its base is
exactly `0`.

**A failed device-only leg is reported**
([#10787](https://github.com/2AMLogic/klayout-tools/issues/10787)). Whether
the leg raised (`SimError`, e.g. a batch launch refused with
`batch_no_capacity`) or returned a report whose corners errored, each
`delta[]` row that should have carried a device-only value keeps its own
`status` and `delta_pct` — the schematic-versus-extracted comparison stays
valid, and the report's `status` still grades only those two legs — but:

- the row's device-only fields are `null` and `device_only_status` is
  `"error"`;
- a leg that raised is named in [`backend_failure`](#top-level-fields) as
  `{testbench, side: "device-only", message, code}`; an extracted-side failure
  keeps precedence over it, whichever testbench each came from;
- `testbenches[].sides.device_only` carries the leg's evidence when it
  returned a report (see "Per-side execution evidence"), and is `null` when
  it did not;
- lost device-only shards, and a device-only job still running at the poll
  timeout or after a Spot interruption ([#10811](https://github.com/2AMLogic/klayout-tools/issues/10811)),
  are listed in `unfinished[]` with `side: "device-only"`;
- one line on stderr names the failure and its cause, in either format;
- the exit code is `4`.

Rows whose device-only leg was never expected to run — a schematic-only
observation, `device_only_status: "skipped"` — do not cause that exit `4`.
The same row rule applies to `--measure-command` runs, so a command that
returns no device-only value exits `4` as well.

The top level adds `device_only_netlist` (`{path, scope}`),
`device_only_netlist_sha256`, `device_card_count` and `device_cards_match` —
whether the device cards (everything but `R`/`C`) equal the parasitic
extraction's once its star nodes are mapped back to their nets. A net whose
label is drawn on several disconnected nets takes part like any other: its
star nodes are named after the deck's own node for that net (`NAME$1__t0` on
the second of two nets labelled `NAME`, issue #9557), which maps back to
`NAME$1`. `false` means the leg is not purely device-only; treat the split as
unreliable and inspect both netlists. Without the flag none of these fields
exist.

**Asynchronous runs** (issue #9558). `--submit-only --device-only-leg`
submits the third leg like the other two and records it in `pex-submit.json`
as `side: "device-only"` — three legs per testbench, `leg_count` included —
and `--attach` collects it into the same `delta[]` split a blocking run
builds. Give `--attach` the flags the submit was given; a bare `--attach`
takes `--device-only-leg` from the manifest's recorded `request`. A manifest
and a command that disagree on the flag are refused rather than one leg
being simulated on the spot or silently dropped: `--device-only-leg` against
a two-leg manifest is `pex_manifest_incomplete`, a three-leg manifest
attached without the flag is `resume_fingerprint_mismatch`. A device-only
leg that fails to collect on attach is reported exactly as a failed blocking
simulation is (#10787): `backend_failure` under `side: "device-only"`, one
stderr line and exit `4`, while `status` and the other legs' values are
unchanged. A leg that cannot be *submitted* still fails the `--submit-only`
run (exit `1`), as it does for every leg.

## Flattening a hierarchical schematic DUT (`--flatten-schematic`)

`klt pex` swaps only the testbench's single DUT `.include`, so the
schematic leg runs whatever that file contains — normally a hierarchical
netlist (user subcircuits instantiated from the top subcircuit), while the
extracted leg is flat for the curated deck (`--engine klayout-runset` may
write a hierarchical one). Besides the `model_mismatch` false positive
above, that leaves every caller with a hierarchical design writing its own
flattener. `--flatten-schematic` (issue #2889) does it once, up front:

1. The one resolved schematic DUT is flattened by `klayout_tools.spice_flatten`
   (SPICE text in, SPICE text out — not KLayout's in-process
   `Netlist.flatten()`, so the result stays a simulable deck) and written to
   `<outdir>/schematic-dut.flat.spice`. A relative `.include`/`.inc`/`.lib
   <path>` inside the DUT file is rewritten to an absolute path against the
   DUT's own directory, since the copy no longer sits next to it.
2. Each testbench's schematic-side run uses a DUT-swapped copy
   (`<outdir>/<label>.schematic-request.json` +
   `<label>.schematic-dut-testbench.spice`) whose `.include` names that file
   by absolute path; every other request field, including its own
   `netlist_source`, is unchanged. In `--measure-command` mode the command is
   handed the flattened netlist for the schematic side instead.
3. `flat_dut_mismatch`, `pin_count_mismatch` and `model_mismatch` compare
   the flattened netlist against the extraction.
   `reference_netlist`/`reference_netlist_sha256` and
   `testbenches[].schematic_netlist*` still name the caller's own DUT file.

Flattening rules:

- **Inlined:** every `X` card whose target is a `.subckt` defined in the DUT
  file, recursively. **Kept:** each root `.subckt` (one nothing else
  instantiates) plus the extracted top cell, with its header verbatim;
  file-level cards outside any `.subckt` stay where they are.
- **Leaf devices:** an `X` target with no definition in the file (a PDK
  primitive such as `sky130_fd_pr__nfet_01v8`, defined by the model library
  the testbench loads) is emitted as-is. SPICE text alone cannot tell a PDK
  primitive from a missing user subcircuit, so every such name is listed in
  `schematic_flatten.external_subckts` — check it for anything that is not a
  PDK device. The flattener only sees subcircuits defined in the DUT file
  itself: one pulled in through the DUT's own `.include`/`.lib` is not read,
  so it stays an unflattened `X` call, appears in `external_subckts`, and
  (if nothing else was inlined) the run reports `already_flat: true`.
  (Departure from the issue's acceptance criteria, accepted in review: an
  undefined `X` target is kept as an external leaf rather than failing with
  `undefined_subckt`, because sky130 MOS devices are themselves `X` calls to
  PDK-library subcircuits.)
- **Names:** an inlined device `R1` reached through instances `X1` → `X2`
  becomes `R.X1.X2.R1` (the leading element letter is kept); an internal node
  `mid` becomes `X1.X2.mid`; pins map to the caller's nodes. Ground (`0`,
  `gnd`) and `.global` nets are never renamed.
- **Parameters:** header defaults, overridden by the instance's
  `name=value` arguments (evaluated in the caller's scope), then body
  `.param` cards, are substituted into the inlined cards' `name=value`
  values and `{...}`/`'...'` expressions. As in ngspice, scoping is
  hierarchical: a nested subcircuit also sees every parameter resolved on
  its enclosing instances (its own defaults and arguments shadow them). A
  root subcircuit's own parameters stay for ngspice to bind. An instance `m=` (when the subcircuit declares no
  `m` parameter) is pushed down onto every inlined device.
- **`.model` cards** inside an inlined subcircuit are hoisted to the
  enclosing root, de-duplicated.
- **Errors, never a partial flatten.** A recursion cycle, an `X` call whose
  node count differs from the subcircuit's pin count, a card the flattener
  cannot rename safely (a `B` source, polynomial `E`/`G`, transmission
  line, `.ic`/`.nodeset`/`.include` inside a subcircuit, an `m=` multiplier
  over a source), or unbalanced `.subckt`/`.ends` fail the run before
  anything simulates, with `error.code` `schematic_flatten_cycle`,
  `schematic_flatten_pin_count_mismatch`, `schematic_flatten_unsupported_card`,
  `schematic_flatten_wrapper_pin_unconnected` or `schematic_flatten_malformed`.

The response reports it: `flatten_schematic: true` and

```json
"schematic_flatten": {
  "netlist": { "path": ".klt/pex/schematic-dut.flat.spice", "scope": "repo" },
  "netlist_sha256": "sha256:<64 hex>",
  "subckts": ["BUF"],
  "inlined_instances": 2,
  "inlined_subckts": ["INV"],
  "external_subckts": ["sky130_fd_pr__nfet_01v8", "sky130_fd_pr__pfet_01v8"],
  "already_flat": false,
  "wrapper": null
}
```

A DUT netlisted as a *fragment* (devices at file level, helper cells as
`.subckt`s, no `.subckt <top>`) is wrapped automatically: its file-level
element cards and `.model`/`.param` cards move into a synthesized
`.subckt <top> <pins> ... .ends`, with `<pins>` taken from the extracted
netlist's own header (so the order always matches) and `wrapper` reporting
`{"synthesized": true, "pins": [...]}`. A wrapper pin with no net of that
name in the fragment fails before anything simulates with
`error.code` `schematic_flatten_wrapper_pin_unconnected`. A DUT that already
defines `.subckt <top>` is unchanged (`wrapper: null`).

An already-flat DUT is still copied, run and reported (`already_flat:
true`, `inlined_instances: 0`). Without the flag, `flatten_schematic` is
`false` and `schematic_flatten` is `null`.

## The extracted network's own integrity report (issue #2764)

`klt pex` re-simulates the netlist the extraction wrote, so a defect in the
*emitted* RC network — a distributed ladder split into islands, a near-zero
resistor bridging two nets, a NaN-valued R, a ground capacitor that no
longer sums back to its net's declared total — would otherwise surface only
as a confusing `delta[]` row. `klt extract --parasitics` already validates
the network it emits; this command carries those diagnostics through as
`extraction.parasitic_integrity`, so a committed pex record is
self-describing about the health of the network its numbers were measured
on.

The block is `null` for a runset leg (including a merged leg) and for an
extraction report predating issue #2764.
Otherwise it is `klt extract`'s own integrity summary verbatim (check
settings and aggregate counts — see [`extract.md`](extract.md)'s "Parasitic
network integrity" for the field list and the model limits), plus a `nets`
array re-attached from the extraction's `parasitics.nets[]` entries in that
same order: one `{"net", "net_id", "rc_model", "integrity"}` entry per net,
each `integrity` payload byte-identical to what `klt extract` inlines on
the corresponding `parasitics.nets[]` entry. The same `open` /
`islands` / `orphan_nodes` / `suspicious_resistors` / `short_candidates` /
`capacitance` / `poly_dominance` statuses, the same threshold and
tolerances — extract and pex show the same diagnostics.

**These checks validate the generated RC model and cannot certify geometric
opens or shorts.** A `pass` says the emitted network is well-formed, not
that the layout is; see `extract.md`'s model-limits note. And like
`body_bias`, the block is **reported, never folded into
`status`** — whether a finding should invalidate a comparison is a policy
decision for the evidence consumer, not one this command makes on the
caller's behalf.

## Measuring with a caller-supplied command (`--measure-command`)

Everything above describes this command's original (and still default) input
contract: a routed layout plus one or more `klt sim` request JSON
testbenches. That contract composes badly with one specific, real class of
block ([issue #2478](https://github.com/2AMLogic/klayout-tools/issues/2478)).
A `klt sim` request's `measurements[]` entries are *verbatim `.meas` cards*
([`sim.md`](sim.md)) — there is no caller-side post-processing hook — so a
spec row whose figure is not expressible as one `.meas` card cannot be driven
through `klt pex` at all.

Measurement shapes that are generic to analog blocks, not to any one design,
and that `.meas` cannot express:

- a **threshold crossing** that has to be *located* by a rule the caller
  applies across sample points or across separate runs (first crossing after
  a named edge, sign-corrected per sweep point, "unresolved" as a
  first-class outcome) rather than by one `.meas ... WHEN` card;
- a statistic computed **across a Monte Carlo family** and then rescaled by a
  gain fitted from a calibration sweep run alongside it;
- a measurement taken on a **derived netlist** — e.g. a loop-broken
  sub-model assembled from a subset of the DUT's own device lines to make a
  small-signal analysis well-posed. This one is doubly blocked by the
  testbench contract: the derived file does not exist until the harness
  builds it, so no `.include` swap can re-point at it;
- an **injection-based** measurement whose stimulus sources are placed at
  nodes derived from the DUT's own device lines, then inverted by an
  estimator the caller owns.

Because [`signoff.md`](signoff.md#item-7-is-kind-restricted-per-block-kind)'s
T1 item 7 ("Post-layout verification") accepts only a `pex`-kind envelope for
an analog partition, such a block could not cite item 7 **at all** — however
much real, committed, reproducible post-layout evidence it had. The invariant
issue #871 established is *"item 7 requires a real, disclosed
schematic-vs-extracted comparison"*, not *"item 7 requires that the
comparison was measured by `klt sim`"*.

`--measure-command` closes that without weakening the invariant. Instead of a
testbench set you supply **one command**, and `klt pex` runs it **twice**:

```sh
klt pex 06-layout.gds --deck sky130 --outdir runs/threshold-grid \
  --measure-command 'uv run python3 threshold_crossing_probe.py' \
  --reference-netlist 07-reference.spice \
  --format json
```

1. **Extract** — unchanged: `klt extract --parasitics` on `<layout>`, driven
   by this command, with every `--deck-option`/`--pins`/`--critical-net`/
   `--distributed-rc`/`--mom-rlc-*` flag working exactly as above.
2. **Measure the schematic leg** — run the command with
   `--reference-netlist`'s path.
3. **Measure the extracted leg** — run the *same* command with the
   freshly-extracted netlist's path.
4. **Diff** — every `(corner_id, name)` pair the extracted leg reported is
   matched against the schematic leg's and emitted as one `delta[]` row, by
   exactly the same rules testbench mode uses.

### How the command is invoked

- **Argv, never a shell.** The string is split with shell *quoting* rules
  (`shlex.split`) once, up front, and then executed directly — no shell, no
  glob expansion, no metacharacter interpretation. An unbalanced quote is a
  clean exit-1 error, not a surprise at run time.
- **The netlist is the final argument.** `klt pex` appends the path of the
  netlist under measurement to the argv you gave. Your own words are never
  rewritten (there is no placeholder token to remember).
- **…and is in the environment too**, so a harness can read it whichever way
  suits it:

  | Variable | Value |
  |---|---|
  | `KLT_PEX_SIDE` | `schematic` or `extracted`; `device-only` for the third run `--device-only-leg` adds (issue #4293) |
  | `KLT_PEX_NETLIST` | the same path passed as the final argument, absolute |
  | `KLT_PEX_ARTIFACTS_DIR` | a per-side directory under this run's `--outdir` (`<outdir>/measure/<side>/`), absolute, created before the command runs — for whatever decks/logs/raw files the harness wants to keep. `klt pex` keeps the command's own stderr there too, as `klt-measure-stderr.log`, a name klt reserves in this directory (issue #10124) |
  | `KLT_PEX_BACKEND` | the `--backend` value (`local`/`batch`/…), set **only** when `klt pex` was given `--backend`; the same value is also exported as `KLT_SIM_BACKEND` so a child `klt sim` obeys it. Absent otherwise — the host's inherited `$KLT_SIM_BACKEND` default applies unchanged |
  | `KLT_OUTDIR_LOCK_INHERIT` | the canonical path of `$KLT_PEX_ARTIFACTS_DIR`; a nested `klt` (e.g. `klt sim` on a request under that directory, default `-o`) treats that directory and its descendants as already owned by this run instead of failing with `outdir_locked` (additive, #3291) |

  Both path variables are absolute, no matter how `--outdir` and `-o` are
  spelled. Before writing either into a deck you keep, see
  [A kept deck names its DUT relative to the deck
  itself](#a-kept-deck-names-its-dut-relative-to-the-deck-itself).

- **The command's stderr is passed through and kept** (issue #10124):
  - *Forwarded live, best effort.* Progress appears on `klt pex`'s own stderr as
    `[<side>] <line>` while the command is still running, so a long run shows
    its progress. A line ends at `\n`, `\r\n` or a lone `\r` (so `\r`
    progress shows as it happens), and bytes that are not UTF-8 are shown as
    U+FFFD. Overlong lines are split into bounded, side-prefixed pieces as
    they arrive. If the reader slows down or pauses, klt may drop progress to
    keep draining the command's stderr and writing the full per-side log.
    A closed reader also leaves the measurement result and log intact.
    On timeout, forwarding stops before klt reports the error, even if a
    descendant still holds the command's stderr pipe open. A paused reader
    must resume reading to receive the error envelope.
  - *Kept verbatim.* The exact bytes the command wrote to stderr, with no
    decoding or newline translation, are saved as
    `$KLT_PEX_ARTIFACTS_DIR/klt-measure-stderr.log` whether the command
    succeeded or not. klt reserves that filename in the directory; a harness
    keeps its own logs under other names. Each invocation rewrites the file,
    so after a retry it holds the latest attempt's stderr only; a harness that
    wants earlier attempts' output keeps its own copy. The file is a verbatim
    capture: anything the harness prints (environment dumps, licence banners,
    credentials) is written to disk under `--outdir`, so check it before
    attaching that directory to a public issue. The error envelope carries no
    more of it than the bounded tail below.
  - *Stdout is untouched* — it carries the measurement document alone.
  - *Under `--format json`, a failed run's stderr is the forwarded lines
    followed by the error envelope*, not the envelope alone. Every forwarded
    line starts with `[`, so the envelope is the trailing JSON object that
    starts at column 0 (see [JSON contract → Error
    shape](../json-contract.md#error-shape)).
- **A non-zero exit, an unrunnable command, a timeout, or stdout that is not
  valid JSON is a hard error** (exit `1`). Non-zero exits and invalid JSON
  include up to ten nonblank lines from the command's stderr when available.
  A timeout reports the per-side deadline. An unmeasured leg is never quietly
  turned into `"error"` delta rows that would read like a real, failed
  comparison.

### The measurement document (the command's stdout)

Each invocation prints one JSON object on stdout:

```json
{
  "corners": [
    {
      "corner_id": "tt/1.800V/27C",
      "measurements": [
        { "name": "t_cross", "value": 1.24e-9, "status": "pass" }
      ]
    }
  ]
}
```

That is deliberately a **subset of `klt sim`'s own response shape**, not a
new vocabulary: every other key, at any level, is ignored, so a real `klt
sim` response (`schema_version`, `provenance`, per-corner `artifacts` and
all) validates unchanged and can be piped straight through by a harness that
only needs post-processing on *some* of its rows.

| Field | Type | Rule |
|---|---|---|
| `corners` | array\<object\> | Required, non-empty. |
| `corners[].corner_id` | string | Required, non-empty, unique in the document. Any string — it is matched between the two legs, never parsed. |
| `corners[].measurements` | array\<object\> | Required, non-empty. |
| `…measurements[].name` | string | Required, non-empty, unique within its corner. Becomes the `delta[]` row's `spec_row`. |
| `…measurements[].value` | number \| null | Required. A finite number, or `null` for the caller's own **"unresolved"** outcome. `null` renders an `"error"` delta row — never a fabricated pass. `NaN`/`Infinity`, booleans and strings are refused. |
| `…measurements[].status` | string | Optional, one of `"pass"`/`"fail"`/`"error"`. Omitted ⇒ `"error"` for a `null` value, `"pass"` otherwise. A caller that owns its own limits states them; a caller with none gets the same "measured, therefore comparable" default `klt sim` gives an unlimited measurement. |
| `…measurements[].message` | string | Optional, non-empty (issue #4555). Why the measurement has no value (e.g. a `.meas` threshold never crossed). Copied into `delta[].error.message` when the row errors on this side, with `stage: "execute"`; ignored on `pass`/`fail` measurements. A non-string or blank value is a hard error. |

Any violation of the table is a hard error (exit `1`) naming the offending
path (e.g. `corners[0].measurements[2].value`), for the same reason a failed
invocation is: a malformed document from one leg would otherwise be
indistinguishable from a real measurement failure.

### What this mode does *not* loosen

- **The caller supplies the measurement, never the comparison.** `klt pex`
  picks both netlists, runs the command against each, and computes every
  `delta[]` row itself. There is no way to hand it a finished delta set.
- **Extraction is still this command's own**, so `extraction` (including
  `extraction.model`), `body_bias` and `provenance` are derived from a real
  `--parasitics` extraction of your real layout, exactly as in testbench
  mode. The disclosures that give item 7 its teeth
  ([issue #1983](https://github.com/2AMLogic/klayout-tools/issues/1983)) are
  not weakened by a byte.
- **The mode is disclosed**, in the `measurement` block of the response (see
  the schema below): `mode`, the argv verbatim, the timeout in force, and —
  per side — the exact netlist measured, the command's exit status there, and
  how many corners/rows it reported. A reader of a committed record can tell
  an externally-measured post-layout comparison from a `klt sim`-measured
  one, and re-run it.
- **A hand-rolled envelope is still not evidence.** The opt-in `generic`
  envelope remains item 8 only ([`signoff.md`](signoff.md)); a `"kind":
  "generic"` document asserting that a post-layout comparison happened still
  renders `"unmet"`/`"wrong_kind"` for item 7.

### Two diagnostics are inapplicable here

`pin_count_mismatch`, `flat_dut_mismatch` and `pin_order_mismatch` are always `null` in this mode.
Both exist because testbench mode re-runs the testbench's **own unmodified
`X...` instantiation line** against both netlists, so a pin-list or
flat-vs-wrapped difference silently breaks the extracted-side deck. A
caller-supplied command builds each side's deck itself from the path it is
handed, so neither the premise nor the consequence holds — reporting them
anyway would be a false alarm, and (worse) would skip an extracted-side
measurement the harness is perfectly able to take. This is the flip side of
the contract: in this mode, keeping the two sides' decks comparable is the
harness's responsibility, not this command's.

`model_mismatch` **is** still computed: it compares what the two netlists
*contain* (their `M`/`X`/`Q`/`D` device cards), which is independent of how
either side was measured, and a `model_set` finding qualifies a passing
`status` here exactly as in testbench mode (issue #9443). So are
`instance_params_not_carried` and `device_delta`, from the same two files.

The `--reference-netlist` file must itself plausibly *be* a DUT — the same
"declares a `.SUBCKT` or a circuit element of its own" check testbench mode
applies to its `.include` target
([issue #1255](https://github.com/2AMLogic/klayout-tools/issues/1255), Gap 1)
— so a parameter/corner file named by mistake is a clean error rather than a
vacuous pass.

### Running a corner grid from the command

The command inherits `klt pex`'s environment, so on a host that sets
`$KLT_SIM_BACKEND=batch` a child `klt sim` already routes a multi-unit request
(corners / Monte Carlo) to the batch fleet. A harness that measures a PVT grid
should therefore express it as a `klt sim` request and call `klt sim` — not
hand-roll `ngspice` loops on the invoking host. An explicit
`klt pex --backend X` reaches the child as `$KLT_PEX_BACKEND` and
`$KLT_SIM_BACKEND` (the flag wins over a pre-set `$KLT_SIM_BACKEND`, matching
`klt sim`'s `--backend` > env precedence); a harness that must refuse or route
differently can read `$KLT_PEX_BACKEND`.

- The two legs run **sequentially**, so batch wall time is two grid
  submissions back to back.
- A child `klt sim` can write under `$KLT_PEX_ARTIFACTS_DIR` using the
  inherited output-directory lock. Give each request its own directory
  there to keep its simulator output separate.

### Retrying an interrupted measurement grid

Repeat the same `klt pex` command with the same `--outdir`. In the example
above, run it again from the same working directory so `runs/threshold-grid`
resolves to the same absolute path. Without `--outdir`, the root is
`.klt/pex/` beside the layout. Give unrelated runs separate output roots,
especially when several layouts share a directory.

PEX starts the harness again for each leg it reaches. Each invocation gets
the same absolute `KLT_PEX_ARTIFACTS_DIR` for that leg, including any files
the harness saved before a failure. The directories are
`<outdir>/measure/schematic/`, `<outdir>/measure/extracted/`, and, with
`--device-only-leg`, `<outdir>/measure/device-only/`. The harness decides
which requests it can reuse. `klt pex` rewrites its own
`klt-measure-stderr.log` there on each invocation, so a failed attempt's
stderr is replaced by the retry's. The native batch flags `--resume`,
`--submit-only`, and `--attach` manage PEX's own testbench submissions.

A Python harness can use the netlist contents and request inputs to name
each checkpoint.

```python
import hashlib
import json
import os
from pathlib import Path

directory = Path(os.environ["KLT_PEX_ARTIFACTS_DIR"])
netlist = Path(os.environ["KLT_PEX_NETLIST"])
netlist_digest = hashlib.sha256(netlist.read_bytes()).hexdigest()


def checkpoint_for(request, config):
    inputs = [os.environ["KLT_PEX_SIDE"], netlist_digest, request, config]
    encoded = json.dumps(inputs, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return directory / (hashlib.sha256(encoded.encode()).hexdigest() + ".json")
```

1. Include the full request in the key (corner, stimulus, limits) and all
   other inputs that affect the result in `config`, such as the harness and
   simulator versions, seed, and content digests of included decks and model
   files. A change to any of these gives that request a new filename.
2. Load the checkpoint for the current key. Reuse it only if it parses and
   contains a complete, valid result for the expected corner and measurement
   names. Treat a missing, truncated, or invalid record as a request to run.
3. After the request completes and its result validates, write the record to
   a temporary file in the same directory, close it, then publish it with
   `os.replace(temp_path, checkpoint)`. An interruption before the rename
   leaves no partial result at the checkpoint filename.
4. On success, print **one complete measurement document** for the leg,
   combining reused and fresh results. This also applies when every request
   was a cache hit. If a request cannot finish, exit nonzero. PEX reports
   the command failure, and the completed checkpoints are ready for retry.

### Portability note: `.include`d files travel off-host

Because deck construction is the harness's job in this mode, one
portability property is worth stating outright: if your harness generates a
`klt sim` request of its own, an `.include`/`.inc` in that request's netlist
**does** survive the trip to an off-host backend. `klt sim`'s `remote`/`batch`
backends — which a multi-unit request reaches by default on any host that sets
`$KLT_SIM_BACKEND` — stage the netlist's whole resolved include closure
alongside it and rewrite each directive to the staged, job-relative name
([issue #2485](https://github.com/2AMLogic/klayout-tools/issues/2485); see
[`sim.md`](sim.md) → "Off-host backends stage the netlist's `.include`
closure" for the exact rules, including which includes are deliberately left
for the executing host to resolve).

Before that fix, only the request's *own* netlist file was staged, so an
`.include` naming a path on the submitting host resolved nowhere on the
executing one — and failed in the quietest possible way: every corner came
back `"unavailable_measurement"`, the harness still exited `0`, and `klt pex`
rendered a full set of `"error"` delta rows that read like a real, failed
comparison. The same trap caught **testbench mode**, whose contract mandates
an `.include`d DUT, on any off-host-defaulted host. Both are fixed at the
transport, so neither mode needs a workaround now; an include that resolves
nowhere on the submitting host is refused at submit time with a named error
instead. (`examples/design-pipeline/12-pex-external.probe.py` inlines the
netlist it is handed — that still works, and is still the simplest thing a
harness can do.)

### A kept deck names its DUT relative to the deck itself

Both variables a harness uses to locate its inputs are absolute, no matter
how the caller spelled `--outdir` and `-o`: `$KLT_PEX_ARTIFACTS_DIR` is
`<outdir>/measure/<side>/` under the absolute `--outdir`, and
`$KLT_PEX_NETLIST` — like the netlist passed as the final argument — is an
absolute path
([#10874](https://github.com/2AMLogic/klayout-tools/issues/10874)). A harness
that writes either into the deck it keeps has put the submitting client's
directory into a **hashed input**: on every backend the child `klt sim`
report pins the deck by `environment.netlist_sha256` and
`provenance.input.content_hash` (the same digest), and lists the deck and
each included file in `environment.netlist_closure` with a digest of its
bytes as written on disk. The path cannot be redacted afterwards without
breaking those digests, so a committed deck of that shape either carries the
client's absolute path or no longer verifies. (The report's own path fields
are not the concern: `netlist` and every `environment.netlist_closure[].path`
already render as `{path, scope}` — a repository-relative path inside the
checkout, `path: null` otherwise; issues #9187 and #9226.)

Use the two variables to *find* the files, then spell the include target
relative to the **deck's own directory** — not the invoking working directory
and not the per-corner directory the engine runs in ([`sim.md`](sim.md) →
"Relative includes resolve beside the netlist"):

| The DUT file | Where it goes | Target written in the deck |
|---|---|---|
| Self-contained: no `.include` of its own | Copied beside the deck | `.include "dut.spice"` |
| Any DUT, one that `.include`s files of its own included; both inside the folder you keep (see below) | Left where it is | `os.path.relpath(os.path.realpath(netlist), start=os.path.realpath(deck.parent))` |

A copy keeps the kept directory self-contained, but only the top file
travels. A DUT with `.include`s of its own should stay where those relative
targets resolve — name it by relative path instead (`netlist` is
`$KLT_PEX_NETLIST`, `deck` the deck file): a lone copy leaves them nowhere,
and an off-host submit is refused with a named error.

```text
<outdir>/measure/<side>/            $KLT_PEX_ARTIFACTS_DIR
├── klt-measure-stderr.log          klt's own (a reserved name)
└── op-point/                       a directory of the harness's own
    ├── deck.spice                  .include "dut.spice"
    ├── dut.spice                   $KLT_PEX_NETLIST, copied byte for byte
    ├── request.json                "netlist": "deck.spice"
    └── sim/report.json             the child klt sim report (-o run / "sim")
```

```python
import json
import os
import shutil
from pathlib import Path

run = Path(os.path.realpath(os.environ["KLT_PEX_ARTIFACTS_DIR"])) / "op-point"
run.mkdir(parents=True, exist_ok=True)

shutil.copyfile(os.environ["KLT_PEX_NETLIST"], run / "dut.spice")

deck = run / "deck.spice"
deck.write_text(
    '.include "dut.spice"\nVdd vdd 0 1.8\nXdut in out vdd 0 my_block\n.op\n'
)

request = run / "request.json"
request.write_text(
    json.dumps(
        {
            "netlist": "deck.spice",  # relative to this request file
            "analysis": {"kind": "op"},
            "measurements": [{"name": "vout", "expr": "v(out)", "unit": "V"}],
        },
        indent=2,
    )
)
```

To leave the netlist where it is, write a relative path instead:

```python
target = os.path.relpath(
    os.path.realpath(os.environ["KLT_PEX_NETLIST"]), start=os.path.realpath(deck.parent)
)
```

That is `../../../extracted.spice` for the deck above and a netlist at the
`--outdir` root, and it resolves there because the path is relative to the
deck's own directory. The request's `netlist` resolves the same way, against
the request file's directory.

Real paths matter on both ends, and are why `run` above is built from one.
ngspice follows `..` through the real folders, while `klt sim`, collecting
the include closure it hashes and stages, removes `..` from the spelled
path. The two agree only when neither the deck's folder nor the target goes
through a symlink, as a `--outdir` under a linked folder otherwise would.

**Use the relative form only inside the folder you keep.** The target climbs
until the deck's folder and the netlist meet, then names every folder down to
the netlist. So it is free of the client's directory only when both lie, by
their real paths, inside the one folder you share or commit. When they do not
(an `--outdir` on a scratch disk, or one linked into another tree), the
target climbs out and spells the rest of the client's path, as in
`../../../../home/<name>/<project>/07-reference.spice`. Then copy the netlist
beside the deck (the first form). For a netlist with `.include`s of its own,
run `klt pex` again with `--outdir`, `-o` and `--reference-netlist` all inside
that folder.

Then run the request, building `-o` from `run`:

```python
import subprocess

done = subprocess.run(
    ["klt", "sim", str(request), "--format", "json", "-o", str(run / "sim")],
    stdout=subprocess.PIPE,  # the command's own stdout is the measurement document
    text=True,
)
report = json.loads(done.stdout)
```

`klt sim` takes a relative `-o` against its working directory, and the command
runs in the caller's, not in `$KLT_PEX_ARTIFACTS_DIR`. A bare
`-o op-point/sim` therefore writes under the caller's folder, where the
extracted leg overwrites the schematic leg's report. For corner grids, see
[Running a corner grid from the
command](#running-a-corner-grid-from-the-command).

**What the off-host backends do with it.** Nothing changes for the harness.
On `batch` (and `remote`) the submitting host's `klt sim` resolves the
relative target against the deck's directory exactly as a local run does,
uploads the DUT into the job beside the deck's staged copy (`inputs/` on
`batch`; a DUT's own includes travel too, each resolved against *its*
directory), and rewrites the directive in **that copy** to the flat,
job-relative name generated from the file's basename — `dut.spice` here. The
runner opens the staged copy and reads the include by its staged name, so
nothing that executes off-host depends on a path of the submitting host, and
the deck on the submitting host is not modified. An include that resolves
nowhere on the submitting host refuses the submit with a named error. The
rules and limits:
[`sim.md`](sim.md#off-host-backends-stage-the-netlists-include-closure).

**What that buys the kept record.** The deck is hashed before any rewrite:
`environment.netlist_sha256`, `provenance.input.content_hash` and
`environment.netlist_closure[0].sha256` are digests of the deck as it lies on
disk, and `[1].sha256` of the DUT — never of the rewritten copy the job ran. A
deck with no client path in it (the copied form, or the relative form under
the condition above) can be committed or shared byte for byte and still
verify: `klt sim --check <outdir>/measure/<side>/op-point/sim/report.json`
re-hashes the closure from the paths the report recorded when the directory
sits in its checkout, or from files you name with
`--netlist-at <index>=<path>` when it does not
(`--netlist-at 0=.../deck.spice --netlist-at 1=.../dut.spice`); a plain
`sha256sum deck.spice` against `environment.netlist_closure[0].sha256` does it
too.

A byte-for-byte copy carries the digest of the netlist that leg measured —
the `klt pex` report's `extraction.netlist_sha256` for the extracted leg,
and `reference_netlist_sha256` for the schematic leg unless
`--flatten-schematic` handed the command the flattened copy — which ties the
kept `dut.spice` to the leg. `measurement.command` in the `klt pex` report
echoes the `--measure-command` argv verbatim, so spell that without a client
path as well (`uv run python3 probe.py`, as above).

## Oscillators: a `crossings` measurement is delta'd on its `value`

Issue [#6913](https://github.com/2AMLogic/klayout-tools/issues/6913). A
`measurements[].crossings` entry in a testbench request is compared like any
other measurement: each `delta[]` row's `schematic_value` /
`extracted_value` are that side's entry **`value`**, and `delta_pct` is
computed from the two. There is no special crossings handling — which is
exactly why the *graded quantity* matters: by default a transient crossings
entry's `value` is the **crossing count**, a quantised edge number that also
carries start-up bias, so an oscillator would be delta'd on "177 vs 139
edges" instead of its frequency.

The fix lives in the request, not in `klt pex`: declare
`crossings.value_from` (see [`sim.md`](sim.md) → "Grading a reduction
(`crossings.value_from`)") and both sides' `value` becomes the selected
reduction — `"period.mean"` in seconds, or `"frequency"` = `1/period.mean`
in Hz — so `delta_pct` is a real schematic-vs-extracted frequency shift.
Exclude start-up with the existing `from` window:

```json
{
  "name": "f_ro1",
  "unit": "Hz",
  "crossings": {
    "signal": "v(ro1)",
    "level": 0.9,
    "edge": "rise",
    "from": "200n",
    "value_from": "frequency"
  }
}
```

A side with too few edges for the reduction (a non-oscillating extracted
cell reporting 0 or 1 edges, for instance) is an ordinary `status: "error"`
`klt sim` measurement — its diagnostic message starts with the stable
`[crossings_insufficient_edges]` token — so the `delta[]` row is an **error
row** blaming that side (`error.side`), `delta_pct: null`: distinguishable
from a small value, never a frequency that quietly passes a floor.

`klt pex` itself needed no code change for this (the delta reads `value` as
of #2872's per-side evidence), and no `schema_version` bump: `value_from` is
an additive request field into the existing `value` slot. It first ships in
`klt` v0.9.3, and is a mandatory runner feature on the `batch` backend — an
older fleet runner is refused pre-launch instead of returning counts.

## Scope-mismatch note (resolved by this issue, #801)

Issue #871 (Phase 2b of epic #706, merged before this command existed) taught
`klt signoff`'s envelope-kind detector a **provisional, Curator-proposed**
`pex` shape ahead of this command's own definition (see
[`signoff.md`](signoff.md#item-7-is-kind-restricted-per-block-kind)) — its own
worked examples show `klt pex extracted.spice schematic.spice --format json`,
i.e. **two already-produced netlists** as input. This command's actual
Acceptance Criteria (and Epic #709's Phase 1a goal) instead take a **routed
layout plus a testbench set** as input, since `klt pex` must run extraction
itself, not merely diff two netlists someone already produced and simulated.
This document (and the shipped command) follow that AC; the response
*shape* nonetheless matches the provisional envelope exactly (`delta[]` +
`reference_netlist` + the fields below), so `klt signoff`'s existing
recognition logic needed no change.

## Validating an invocation without running it (`--dry-run`)

`klt sim --dry-run` ([`sim.md`](sim.md), issue #3064) gives a committed
`klt sim` request a cold-start check that costs well under a second.
`klt pex --dry-run` (issue #5464) is the same contract for a committed
post-layout invocation: **validate and print the expansion, extract
nothing, simulate nothing, write nothing.**

Before it existed, a committed `klt pex` invocation could only be checked
by paying for a full extraction plus both simulation legs. The obvious
workaround — running `klt sim --dry-run` on the pex testbench request —
validates the measurement request alone and skips everything `klt pex`
itself adds: deck / `--deck-option` / `--top` resolution, the
flag-combination rules, and the testbench-to-DUT pairing.

```console
$ klt pex layout.gds tb.json --deck sky130 --dry-run
klt pex --dry-run: valid (1 testbench(es), legs=schematic+extracted, 6 unit(s) per leg)
  not checked: extraction
  not checked: netlist_diagnostics
  not checked: extracted_leg_preflight
```

### What it checks

In `run_pex`'s own order, and through the very same helpers the real run
calls — so a dry run's error message *is* the real run's error message for
the same input, rather than a lookalike that can drift:

1. **The pre-extraction flag refusals.** Async flags (`--submit-only` /
   `--attach` / `--resume` / backend), `--wait-for-capacity`, the
   measure-mode rules (`<testbench>` vs `--measure-command` vs
   `--extract-only`, and every flag each of them forbids),
   `--resistance-graph` with `--distributed-rc`, a `--digital-in-place`
   declaration the run could not carry (issue #10244), and — when `--top` is
   given more than once (issue #5511) — duplicate `--top` rejection plus the
   shared multi-top flag refusals above. The output-directory lock is the
   one thing deliberately **not** taken (see below).
2. **The extraction preflight** — every check `klt extract --parasitics`
   makes before its engine starts: PDK and device-model binding resolution,
   the parasitics deck, the `run_extract` argument rules, then the layout
   file checks, `--deck` / `--deck-option` / `--label-layer` resolution, the
   layout read, `--top` resolution (once per `--top` in `--top` order on a
   multi-top run, naming the missing or failing top), the per-deck option
   refusals (a FinFET deck's of `--top-cell-pins` / `--def-pins` /
   `--pin-source-cells` included, issue #9556), and `--rename-declared-pins`
   / `--tie-declared-pins` needing a declared pin set (`--pins` or
   `--def-pins`). `--pin-source-cells` and `--def-pins` are parsed with
   `klt extract`'s own parsers, so a blank cell list or a DEF with no
   `PINS` section is the real run's error. Reading the stream to resolve
   `--top` is in scope: it is a file read, not an extraction. A
   `--digital-in-place` cell's placement under that top is counted on the
   same read (issue #10244).
3. **The per-testbench DUT resolution** that a real run only reaches *after*
   extraction has already been paid for: the request loads, its body netlist
   exists, the body carries exactly one `.include`/`.inc`, that target
   plausibly declares a circuit, and every testbench agrees on one schematic
   DUT — plus, under `--digital-in-place`, that every testbench's request is
   a scalar `tran` with a readable stop time (issue #10445) and drives every
   declared switching source with a `PULSE`/`PWL` card that changes value
   before that stop time (issue #10301) — plus, when two or
   more `--top` values are given (issue #5511), that
   the schematic DUT declares a `.SUBCKT` for every `--top`. In
   `--measure-command` mode, and in `--extract-only` mode with an explicit
   `--reference-netlist` (issue #5477), the same "does it declare a circuit"
   check on `--reference-netlist` instead.
4. **One nested `klt sim --dry-run` per testbench**, with the same backend
   and shard arguments the schematic leg would pass. Its report is embedded
   verbatim as that testbench's `sim` field.

Every entry in `legs` expands to that same unit list: the extracted-side
(and `--device-only-leg`) requests are deep copies of the testbench request
with the DUT netlist swapped, model paths rebased and `netlist_source` set,
so the corner / Monte Carlo expansion is identical on every leg.

### What it writes: nothing

No netlist at `-o`, no `.klt/pex/` or `--outdir` tree, no `--envelope-out`
file, and the output-directory lock (see "Output-directory ownership"
below) is never taken — so a dry run can be issued against a directory a
real run is holding. A *validation failure* still rides the normal error
envelope, including the `--envelope-out` mirror every other `klt pex`
failure writes, so a caller watching that file sees why the invocation was
refused.

### What it cannot check: `not_checked[]`

A dry run reports what it did not look at rather than implying it passed.
Each entry is a fixed string code:

| Code | Why a dry run cannot see it |
|---|---|
| `extraction` | Always present. Anything needing the extracted netlist: whether a `--critical-net` / `--mom-rlc-net` name resolves to a real net, whether the label roles the deck reads are actually present in the layout, and (on a multi-top run) whether each `--top` extracts flat without retaining a device hierarchy. |
| `netlist_diagnostics` | Always present. `pin_count_mismatch`, `pin_order_mismatch`, `flat_dut_mismatch`, `model_mismatch`, `instance_params_not_carried` and `device_delta` all compare the extracted netlist's own `.SUBCKT` text against the schematic DUT's. |
| `extracted_leg_preflight` | Always present. The extracted-side `klt sim` staging runs against a DUT-swapped request pointing at a netlist that does not exist yet. Dry-running it against a placeholder would validate a file the real run will never use. |
| `tie_nets` | With `--tie-net`. Each pair names a net of *this extraction's* `body_bias.unbiased_nets`. |
| `measure_command` | With `--measure-command`. The command is deliberately not executed. |
| `flatten_schematic` | With `--flatten-schematic`. The flattener runs against the resolved schematic DUT at run time. |
| `bind_pins_by_name` | With `--bind-pins-by-name`. The port sets can only be compared with the extracted netlist's header. |

### The report

Additive to the `klt pex` envelope — same `schema_version`, no bump. Path
fields use the same `{path, scope}` shape the full report uses.

| Field | Type | Meaning |
|---|---|---|
| `dry_run` | bool | Always `true`. Absent from a real run's report. |
| `status` | string | Always `"valid"` — a dry run that reaches a report passed every check it made. A failure is an error envelope, exit 1. |
| `layout` | object | `{path, scope}` — the layout this invocation would extract. |
| `deck` | string | The `--deck` value, resolved. |
| `top` | string | The resolved top cell name (`--top`, or the stream's single top cell; on a multi-top dry run, the first resolved `--top`). |
| `tops` | array\|null | `null` on a zero- or one-`--top` dry run. With two or more `--top` values (issue #5511), one `{"top": "<resolved cell name>"}` object per `--top` in `--top` order. |
| `deck_options` | object | The **fully resolved** deck-option mapping, including keys the deck defaulted — the same mapping `provenance.deck.options` records on a real run. `{}` for a deck with no selectable options. |
| `parasitics_file` | object | Issue #11236 (optional): present only with `--parasitics-file`; the validated file's `{name, path, sha256}`, the same record the real run's `extraction.coefficient_file` carries. A file the real run would refuse fails the dry run with that message. `deck` is `null` when no `--deck` was given. |
| `resistance_temperature` | object | Issue #12122 (optional): present only with `--resistance-temperature-c`; the block the real run's `extraction.resistance_temperature` carries. A request the real run would refuse fails the dry run with that message. |
| `declared_pins` | array\|null | `--pins`, sorted; `null` when the flag was not given. |
| `top_cell_pins` | `true` | Issue #9556 (optional): present only with `--top-cell-pins`. |
| `def_pins` | array | Issue #9556 (optional): present only with `--def-pins`; the DEF `PINS` names it declared, sorted — the same value `extraction.def_pins` carries on a real run. |
| `pin_source_cells` | array | Issue #9556 (optional): present only with `--pin-source-cells`; the cell names, sorted. |
| `legs` | array | The measurement legs this invocation would run: `["schematic", "extracted"]`, plus `"device-only"` with `--device-only-leg`. Empty for `--extract-only`, which measures nothing. |
| `reference_netlist` | object | `{path, scope}` — the one schematic DUT, as resolved: every testbench's `.include` target, or `--reference-netlist` in `--measure-command` mode and in `--extract-only` mode (issue #5477; validated and reported the same way the real run does, issue #8156). `{path: null, scope: "absent"}` for a bare `--extract-only`. |
| `testbenches` | array | One entry per testbench: `request` and `schematic_netlist` (both `{path, scope}`), plus `sim` — the nested `klt sim --dry-run` report, unmodified. Empty for `--extract-only` and `--measure-command`. |
| `not_checked` | array | The codes above, in table order. |

### The other two input modes

- **`--extract-only`** — `testbenches` is `[]` and `legs` is `[]`: only the
  extraction-side checks run, because that is all the real run would do. An
  explicit `--reference-netlist` is resolved and checked to declare a circuit
  exactly as in `--measure-command` mode, and reported in `reference_netlist`
  (a missing or circuit-less file is exit 1, the real run's message, before
  anything is extracted); without one, `reference_netlist` is
  `{path: null, scope: "absent"}`.
- **`--measure-command`** — `--reference-netlist` is resolved and checked to
  declare a circuit, and the command is **not** executed. `measure_command`
  is listed in `not_checked`.

### Text output

One summary line (`klt pex --dry-run: valid (...)` with the testbench count,
the planned legs and the per-leg unit count), then one `  not checked: <code>`
line per entry. As everywhere else, the text form is a courtesy; the JSON is
the contract.

## Re-verifying a committed report (`--check`)

A `klt pex` report is committed as evidence, and evidence goes stale: the
layout is re-routed, a testbench request is edited, and the committed
`delta[]` rows never move. The report already records what it was computed
from -- the layout hash and the schematic-side content identities of issue
#2875 -- but nothing re-read them: the digests were write-only here, and the
only reader sat inside `klt signoff`'s item-7 citation grading. `klt pex
--check` (issue #10806) is the reader half, and the `klt pex` counterpart of
[`sim.md`](sim.md)'s `klt sim --check` (issue #5821):

```console
$ klt pex --check evidence/pex.json
report: evidence/pex.json
status: match
  [OK] provenance.input.content_hash
  [OK] testbenches[0].request
  [OK] testbenches[0].netlist
  [OK] testbenches[0].schematic_netlist
  [OK] reference_netlist
  not checked: nested_includes
  not checked: deck
  not checked: def_pins
  not checked: extracted_netlist
  not checked: request_files
```

**No engine, PDK or network** -- only hashing over files the report already
names. `<report.json>` is the check's own argument: no `<layout>`,
`<testbench>` or `--deck` is needed or read, and nothing is written (no
netlist at `-o`, no `--outdir` tree, no output-directory lock; `--envelope-out`
is refused rather than left unwritten). A `.json.gz` report is read
gzip-transparent.

### What is compared

One `checks[]` row per recorded identity, in this order, each the recorded
SHA-256 digest against the file re-hashed now:

| `checks[].field` | Recorded under | File |
| --- | --- | --- |
| `provenance.input.content_hash` | the extraction's own input hash | `layout` |
| `testbenches[i].request` | `request_sha256` | `testbenches[i].request` -- the request JSON |
| `testbenches[i].netlist` | `netlist_sha256` | `testbenches[i].netlist` -- the simulation body |
| `testbenches[i].schematic_netlist` | `schematic_netlist_sha256` | `testbenches[i].schematic_netlist` -- the DUT, the original file (also under `--flatten-schematic`) |
| `reference_netlist` | `reference_netlist_sha256` | `reference_netlist` |
| `extraction.coefficient_file.sha256` | `extraction.coefficient_file.sha256` | `extraction.coefficient_file.path` -- the `--parasitics-file` |
| `extraction.resistance_temperature.coefficient_file.sha256` | the same key | `extraction.resistance_temperature.coefficient_file.path` -- the `--resistance-tempco-file` |

Each of the last two rows is present only when the report names that file
(issues #11236 and #12122). Its digest is the bare hex `sha256sum` prints, with no `sha256:`
prefix, the same form `klt extract --check` compares.

The netlist side is the same enumeration `klt signoff` item 7 re-hashes
(`pex_inputs` on a `met` citation), so the two never disagree about which
inputs a report names. Each path resolves the way every `--check` reads a
committed echo: a `{path, scope: "repo"}` field against the checkout
containing **the report** (evidence committed beside its inputs verifies
from any clone), a bare path string (a report from before issue #1261) from
the working directory.

### Never a silent pass

`status` is `match` -- exit `0` -- only when **every** row matches. A row is
a non-match when:

- **the file hashes differently now.** `actual` is the new digest, and the
  row's `field` names the input (`testbenches[0].request`), so an edited
  layout, request, body or DUT is drift with the input named;
- **the input cannot be located.** A deleted file is `actual: null` with an
  `input_not_found` block naming where it was looked for (and the file
  itself, when it still sits beside the report). A path the run redacted as
  `{path: null, scope: "external"}`, or recorded as `absent`, keeps its
  digest but names nothing to re-hash: that row is a non-match whose `error`
  says so. Nothing is accepted on a name or a claim;
- **the file is there but cannot be read** (no read permission, say). The row
  is `actual: null` and its `error` carries the operating system's message;
- **`testbenches` cannot be read.** Only an `--extract-only` or
  `--measure-command` report may have no testbench. In any other mode, a
  missing or unknown one included, an absent or empty list is a non-matching
  row with `field: "testbenches"`. In every mode, a value that is not a list
  is that same row, and an entry that is not an object is
  `testbenches[i]`;
- **`testbenches` has lost an entry.** `coverage.testbenches` records how
  many entries the run wrote, one without a `delta[]` row included, so in
  every mode a list shorter than that count adds that same non-matching
  `testbenches` row, as does a recorded value that is not a count.
  `delta[].testbench` rows naming more distinct testbenches than the list
  holds add it too. Those names are all there is for a report without the
  count: there, a removed entry that no `delta[]` row names, or one whose
  request shares a file stem with another's, leaves no trace;
- **the report records no digest for an input its mode should carry.** A
  report with no `provenance.input.content_hash`, or a pre-#2875 envelope
  with no `*_sha256`, is `drifted` with `expected: null` on each owed row and
  an `error` saying what is missing -- "nothing recorded" is "cannot confirm
  this reproduces", never "assume it does". Which inputs are owed is read
  from the report itself: every `testbenches[]` entry owes all three, and
  `reference_netlist` is owed unless the run had none.

An *input* digest the report does record (the rows of the table above) is
always compared, whatever its mode. Digests of the run's own output netlists
(`extraction.netlist_sha256`, `device_only_netlist_sha256`,
`schematic_flatten.netlist_sha256`) are not compared; `not_checked` names
those files.

### `--extract-only` and `--measure-command` reports

Both record `testbenches: []`, so both are checked on the identities they do
record:

- an `--extract-only` run given no `--reference-netlist` records
  `reference_netlist` as `{path: null, scope: "absent"}` with a `null`
  digest -- legitimately, since nothing was compared -- so only the layout is
  checked, and an unchanged layout is a `match`. Given one, the reference is
  an input like any other and is checked;
- a `--measure-command` run must be given `--reference-netlist`, so a `null`
  or absent `reference_netlist_sha256` there is a non-match.

### What a `match` does not cover: `not_checked[]`

`match` means every input identity listed above still re-hashes to its recorded
value. It is not a statement that the run would reproduce. The payload's additive `not_checked`
list names what was not compared, as fixed codes:

| Code | When | Why |
| --- | --- | --- |
| `nested_includes` | always | A file reached only through a netlist's own `.include`/`.inc`/`.lib` lines -- a model file the DUT includes, a corner library the body `.lib`s -- is **not recorded** by `klt pex`, and so is not checked: editing one leaves `status: match`. `klt sim` records its whole include closure for exactly this reason; `klt pex` hashes the three files per testbench above and no deeper. |
| `deck` | always | `provenance.deck` (and `provenance.runset`) pin the extraction method. They are properties of the installed `klt` and PDK rather than working-tree inputs, and are not re-hashed here -- unlike `klt extract --check`, which does compare its deck ([`extract.md`](extract.md)). A `--deck-file` runset is not re-hashed either, even one kept in the working tree. A `--parasitics-file` is compared, in its own `extraction.coefficient_file.sha256` row. |
| `def_pins` | always | The `--def-pins` file decides which pins the extracted netlist declares. The report echoes the names derived from it (`extraction.def_pins`) but records neither the file nor its digest, so an edit to it leaves `status: match`. |
| `extracted_netlist` | always | The netlist the report names in `netlist` is the run's output, not one of its inputs, and is not re-hashed, although `extraction.netlist_sha256` records its digest; nor are the per-top netlists under `tops[]`. Editing, replacing or deleting it leaves `status: match`. |
| `request_files` | `measurement.mode` is neither `"command"` nor `"extract-only"` | The request JSON is hashed, and so is the body its `netlist` names, but no other file the request names is recorded -- the model library of `models.lib`, `models.param_file` or an `options.osdi_preload` library, for example. With `options.stage_model_inputs`, `testbenches[].sides.<side>.environment.staged_model_inputs[]` does record a `source_sha256` per staged model file, but no path to re-hash it from, so those digests are not compared either. |
| `device_only_netlist` | the report names a `device_only_netlist` (`--device-only-leg`) | The parasitic-free netlist is an output of the run; neither it nor `device_only_netlist_sha256` is compared. |
| `flattened_schematic` | the report records a `schematic_flatten` (`--flatten-schematic`) | The flattened DUT is an output of the run; neither `schematic_flatten.netlist` nor its `netlist_sha256` is compared. The original DUT it was made from is checked. |
| `measure_command` | `measurement.mode` is `"command"` | The command is echoed in `measurement.command` and never hashed or run. Its *inputs* (the layout and the reference netlist) are checked; the command's own code, and anything it reads beyond those two files, is not. |

The list covers files. The installed `klt`, KLayout and simulator versions
are not compared either: `match` does not say that the tools installed now
would reproduce the report's numbers.

`--format text` prints one `  not checked: <code>` line per entry.

### The payload

```json
{
  "schema_version": 1,
  "mode": "check",
  "report": "evidence/pex.json",
  "status": "match",
  "checks": [
    {
      "field": "provenance.input.content_hash",
      "expected": "sha256:<hex, as the report recorded it>",
      "actual": "sha256:<hex, re-hashed now>",
      "match": true
    },
    { "field": "testbenches[0].request", "...": "..." },
    { "field": "testbenches[0].netlist", "...": "..." },
    { "field": "testbenches[0].schematic_netlist", "...": "..." },
    { "field": "reference_netlist", "...": "..." }
  ],
  "not_checked": ["nested_includes", "deck", "def_pins", "extracted_netlist", "request_files"]
}
```

The shared `--check` payload ([`drc.md`](drc.md), [`lvs.md`](lvs.md),
[`extract.md`](extract.md), [`sim.md`](sim.md)): `schema_version` `1`,
`mode: "check"`, `report` as given, `status` `match` or `drifted`, and
`checks[]` -- the layout row first, then `testbenches[]` in order, then
`reference_netlist`, then the coefficient file when the report names one. `not_checked` is additive to that shape and belongs to
this verb alone. A non-matching row carries the same
`expected`/`actual`/`match` triple plus, where they apply, the shared
`input_not_found` diagnostic (`path`, `resolved`, `hint`) and an `error`
string for a digest that cannot be confirmed: the file cannot be read, or the
report names no file, records no digest or has no readable `testbenches`.
`--format text` prints each as `error: <field>: <message>`.

### Exit codes

`0` is `status: "match"` and `3` is `status: "drifted"` -- the same two codes
a run's `pass`/`fail` use, read under the `--check` vocabulary. `1` is a
report that cannot be read (missing, a directory, or not a JSON object) and
rides the normal error envelope; `4` never occurs. Giving `<layout>`,
`<testbench>`, `-o`, `--envelope-out`, `--attach`, `--submit-only`, `--resume`,
`--dry-run` or `--unmapped-net-resistance` alongside `--check` is a usage error
(`2`) naming the flag.

### As an item-8 `envelope_checks` command

`klt signoff --attest 8` requires a freshness command per cited envelope,
and recognition alone is not one: for a cited `klt pex` report, this is it.

```json
"envelope_checks": {
  "evidence/pex-gain.json": {"argv": ["klt", "pex", "--check", "evidence/pex-gain.json"]},
  "evidence/sim-gain.json": {"argv": ["klt", "sim", "--check", "evidence/sim-gain.json"]}
}
```

An input `--check` cannot locate is `drifted` (exit `3`), never a pass: a
freshness command must fail closed, so a redacted or missing input never
reads as fresh.

## JSON schema (the contract)

**JSON is the API.** Human-readable text output is a courtesy; the schema
below is the stable contract, subject to the same rules as every other `klt`
verb — see [`json-contract.md`](../json-contract.md) for the envelope
(`schema_version`, error shape, exit codes) shared across all commands.

**Schematic-side content identity (issue #2875, additive; `schema_version`
stays `2`).** `provenance.input.content_hash` and `extraction.netlist_sha256`
identify the layout and the extracted netlist only. Every `delta[]` row also
depends on the schematic side, so each is content-addressed separately — one
digest per role, never a combined hash — as `sha256:<64 lowercase hex>` of the
file's exact bytes, computed at the existing resolution points before either
side simulates:

| Field | Bytes covered |
| ----- | ------------- |
| `testbenches[].request_sha256` | The request JSON file given as `<testbench>` (stimulus corner list, `.meas` cards, models). |
| `testbenches[].netlist_sha256` | The simulation body file the request's `netlist` names (resolved request-dir-relative). |
| `testbenches[].schematic_netlist_sha256` | The single DUT file that body `.include`s — the file the extracted-side run swaps out. Two testbenches sharing a DUT carry the same value. |
| `reference_netlist_sha256` | `reference_netlist`: the shared DUT, or `--reference-netlist` in `--measure-command` mode (where `testbenches` is empty and the extracted leg stays bound by `extraction.netlist_sha256`) or in `--extract-only` mode (issue #5477 — where no leg runs at all and the file is compared, not simulated). `null` for a bare `--extract-only`. |

Digests stay present when the matching path is redacted as `scope:
"external"`. Each `testbenches[]` entry has the same keys whether or not its
extracted side ran (diagnostic/partial runs included). Paths resolve as
before (request-dir-relative body, body-dir-relative DUT include). Legacy
envelopes lack these fields and remain readable; `klt signoff` item 7
verifies them when present ([`signoff.md`](signoff.md)), and `klt pex
--check <report>` re-hashes every one of them, naming the field that moved
(see "Re-verifying a committed report (`--check`)").

**Per-side execution evidence (issue #2872 / #2876, additive; `schema_version`
stays `2`).** `delta[]` keeps only values, so a row with `null` on both sides
cannot say *why*. Each `testbenches[]` entry therefore also carries:

| Field | Meaning |
| ----- | ------- |
| `testbenches[].sides.schematic` / `.extracted` / `.device_only` | The side's `klt sim` evidence, or `null` when that side was never simulated (e.g. the extracted side skipped by a pin-count/flat-DUT mismatch). `.device_only` exists only with `--device-only-leg` ([#10787](https://github.com/2AMLogic/klayout-tools/issues/10787)): it is `null` when that leg raised or did not run, and otherwise carries the leg's own `environment` (including `remote`) and per-corner `diagnostics[]`, so a leg that returned errored corners keeps its evidence like the other sides. |
| `sides.<side>.environment` | The subset of that run's `klt sim` `environment` that identifies where it ran and which model files it was sent: `engine`, `engine_version`, `ngspice_binary`, `engine_host`, `remote` and `staged_model_inputs`, each copied only when `klt sim` reported it (`client_ngspice_binary` is copied the same way but no longer reported by an off-host `klt sim` run, see [#9187](https://github.com/2AMLogic/klayout-tools/issues/9187)). `remote` is present only when the off-host backend that ran (`remote` or `batch`) filled `environment.remote`, and carries whatever that backend reports there (for `batch`, its `job_id`; see [`sim.md`](sim.md)). A local run has no `remote` key; nothing is fabricated. `staged_model_inputs` (issue #10713) is the full list `klt sim` reports, present only when `options.stage_model_inputs` staged model files for an off-host run. Its `source_sha256` ties a library that staging rewrote back to the original file, which `remote.runner_model_inputs` cannot do because it has only the digest of the rewritten bytes. |
| `sides.<side>.corners[]` | One record per corner, keyed by `corner_id` within its testbench: `corner_id`, `status` (the sim corner status), `diagnostics[]` and `produced_value`. |
| `corners[].diagnostics[]` | The `klt sim` diagnostic objects, copied unchanged (e.g. `batch_job_failed` with `runner_code`). `klt pex` keeps no allow-list of codes; unknown codes and optional keys pass through. |
| `corners[].produced_value` | `true` when any measurement of that corner on that side has a non-null `value`. |
| `testbenches[].nothing_simulated_corners` | `corner_id`s where **neither** side produced a non-null measurement, derived from the schematic and extracted sides' corner records (not from `delta[]`). Such a corner is an execution failure: nothing was simulated, so it says nothing about the extracted netlist. `[]` when the extracted side did not run. The device-only side never takes part. |

A one-sided failure (schematic `produced_value: true`, extracted `false`) is
**not** listed in `nothing_simulated_corners`: the schematic side worked and
the extracted side did not, which is a genuine pex finding. These fields do
not change `delta[]`, `coverage`, `status` or the exit code. Side data is
per testbench entry and per `corner_id`, so repeated corner or measurement
names across testbenches never collide. `--measure-command` runs have no
`testbenches[]` and so no `sides`.

**Input-path fields report `{path, scope}`, never a raw path string
(`schema_version` `2`, issue #1261).** `layout`/`netlist`/`reference_netlist`
and each `testbenches[]` entry's `request`/`schematic_netlist` are
normalised via `env_provenance.repo_relative_path` — the same primitive and
shape [`env-provenance.md`](env-provenance.md) documents. A committed
evidence record wraps a `klt pex` response unmodified
(`docs/design/sim-evidence-discipline-spike.md`), so an absolute path in one
of these fields used to leak the run's own filesystem layout (author's home
directory, a Loom worktree number) into every such record; this shape makes
that structurally impossible instead of relying on every caller to remember
to scrub it. `pin_count_mismatch`/`flat_dut_mismatch`'s own nested `netlist`
fields are **not** normalised (out of this issue's scope) and stay raw
strings — see `docs/cli/env-provenance.md`'s `{path, scope}` table for the
full `repo`/`external`/`absent` scope meanings.

```json
{
  "schema_version": 2,
  "status": "pass",
  "layout": { "path": "top.gds", "scope": "repo" },
  "netlist": { "path": "top.spice", "scope": "repo" },
  "reference_netlist": { "path": null, "scope": "absent" },
  "extraction": {
    "deck": "sky130",
    "netlist_adaptation": null,
    "device_count": 1,
    "net_count": 2,
    "netlist_sha256": "71d273ab...",
    "model": {
      "capacitance": "net-to-ground for every net's own ...",
      "coupling": "vertical overlap (crossover) unconditionally, plus lateral (same-layer, sidewall) coupling for `--critical-net`-named nets ...",
      "resistance": "single lumped series resistance per net ...",
      "frequency": "quasi-static -- one frequency-independent R and C per net ..."
    },
    "critical_nets": [],
    "distributed_rc": false,
    "mom_rlc_override": null,
    "label_layers": null,
    "device_models": null,
    "device_classes": ["nfet", "pfet", "pnp", "sky130_fd_pr__model__cap_mim", "sky130_fd_pr__model__cap_mim_m4", "resistor", "diode_pw2nd_05v5", "diode_pw2nd_05v5_lvt", "diode_pw2nd_05v5_nvt", "diode_pw2nd_11v0", "diode_pd2nw_05v5", "diode_pd2nw_05v5_lvt", "diode_pd2nw_05v5_hvt", "diode_pd2nw_11v0"],
    "unsupported_devices": [],
    "substrate_dc_tie": {
      "resistance_ohm": 1000000000000.0,
      "mode": "shunt",
      "nets": [{ "net": "vsubs", "device": "Rvsubs_dctie", "scope": "global" }],
      "node_scope": "global",
      "reference_node": "0"
    },
    "parasitic_integrity": {
      "short_threshold_ohm": 1.0,
      "cap_tolerance": { "absolute_ff": 1e-06, "relative": 1e-09 },
      "max_detail_items": 20,
      "nets_checked": 2,
      "nets_with_findings": 0,
      "open_nets": 0,
      "island_components": 0,
      "orphan_nodes": 0,
      "suspicious_resistors": 0,
      "short_candidates": 0,
      "capacitance_mismatches": 0,
      "poly_dominant_nets": 0,
      "nets": [
        {
          "net": "RB",
          "net_id": 3,
          "rc_model": "lumped",
          "integrity": {
            "open": {
              "status": "not_applicable",
              "reason": "lumped model: terminal legs attach to the hub by construction; no distributed segments to check connectivity over",
              "disconnected_count": 0,
              "disconnected_terminals": [],
              "details_truncated": false
            },
            "islands": { "count": 0, "details": [], "details_truncated": false, "reason": null },
            "orphan_nodes": { "count": 0, "details": [], "details_truncated": false, "reason": null },
            "suspicious_resistors": { "count": 0, "details": [], "details_truncated": false, "reason": null },
            "short_candidates": { "count": 0, "details": [], "details_truncated": false, "reason": null },
            "capacitance": {
              "status": "pass",
              "declared_ff": 2.45871,
              "computed_ff": 2.45871,
              "delta_ff": 0.0,
              "reason": null,
              "tolerance": { "absolute_ff": 1e-06, "relative": 1e-09 }
            },
            "poly_dominance": {
              "status": "pass",
              "cause": null,
              "poly_resistance_ohm": 0.0,
              "metal_resistance_ohm": 125.7,
              "poly_dead_end_ohm": null,
              "gate_terminal_count": 0,
              "non_gate_terminal_count": 2,
              "non_gate_terminals": ["$1.D", "$2.A"],
              "details_truncated": false,
              "reason": null
            }
          }
        }
      ]
    }
  },
  "measurement": {
    "mode": "testbench",
    "command": null,
    "timeout_s": null,
    "sides": null
  },
  "reference_netlist_sha256": "sha256:77d0...",
  "testbenches": [
    {
      "request": { "path": "gain-tb.json", "scope": "repo" },
      "request_sha256": "sha256:9f2c...",
      "netlist": { "path": "gain-tb.spice", "scope": "repo" },
      "netlist_sha256": "sha256:41ab...",
      "schematic_netlist": { "path": null, "scope": "external" },
      "schematic_netlist_sha256": "sha256:77d0...",
      "corner_count": 3,
      "measurement_names": ["gain_db"]
    }
  ],
  "corner_count": 3,
  "delta": [
    {
      "spec_row": "gain_db",
      "testbench": "gain",
      "measurement": "gain_db",
      "corner_id": "tt/1.800V/27C",
      "schematic_value": 42.1,
      "extracted_value": 41.6,
      "delta_pct": -1.19,
      "status": "pass"
    }
  ],
  "passed": 3,
  "failed": 0,
  "errored": 0,
  "coverage": {
    "testbenches": 1,
    "delta_rows": 3,
    "corners_compared": 3,
    "nothing_checked": false,
    "nothing_checked_reasons": []
  },
  "pin_count_mismatch": null,
  "pin_order_mismatch": null,
  "backend_failure": null,
  "unfinished": [],
  "flat_dut_mismatch": null,
  "model_mismatch": null,
  "instance_params_not_carried": {},
  "device_delta": [],
  "flatten_schematic": false,
  "schematic_flatten": null,
  "provenance": {
    "klt_version": "0.4.2",
    "klayout_version": "0.30.10",
    "pdk": { "name": "sky130A", "source": "volare", "version": "<stamp>" },
    "deck": { "name": "sky130", "content_hash": "sha256:<hex>", "released": true },
    "input": { "content_hash": "sha256:<hex>", "role": "layout" }
  }
}
```

**Which repository, and when a field is `external` (issue #9457).** The
repository is the one containing the layout (its nearest `.git` ancestor),
and each *input* field asks git about its own path, exactly as `klt sim`
does for its request (issues #9454, #9460 — see
[`json-contract.md`](../json-contract.md), "Which checkout is "the checkout
containing the request file""): a path the repository excludes reports
`{"path": null, "scope": "external"}`. A `.git`-less copy of a checkout
staged under an unrelated repository (a sandbox at
`<repo>/loom-nt/<id>/<run>/baseline/`) is therefore wholly `external`,
rather than `repo`-scoped to that repository with the sandbox prefix --
naming nothing in the checkout the report is committed into. The netlists
this run *writes* (`netlist`, `schematic_flatten.netlist`,
`device_only_netlist`, each multi-top `tops[].netlist`) and the whole `measurement.sides` block are outputs
and follow the layout's directory instead, so the default `.klt/pex/`
artifacts directory, ignored by convention, keeps its handle in an ordinary
checkout.

### Top-level fields

| Field               | Type              | Description                                                                          |
| ------------------- | ----------------- | -------------------------------------------------------------------------------------- |
| `schema_version`    | integer           | Version of this command's JSON shape (`2` as of issue #1261's `{path, scope}` path-normalization change, per `docs/json-contract.md`).      |
| `status`             | string            | Aggregate: `"pass"`, `"fail"`, `"error"`, or `"not_checked"`. Precedence: `error` > `fail` > `not_checked` > `pass` — mirrors `klt sim`. `not_checked` has two causes: no actual comparison ran (see "`coverage`" below), or — issue #9443 — the comparisons ran and none failed or errored, but `model_mismatch.kind` is `"model_set"`, so the two legs are not established as the same devices; `warnings` then says so. |
| `layout`             | object            | `{path, scope}` — `<layout>` normalised via `env_provenance.repo_relative_path` (issue #1261): `scope: "repo"` with a repo-relative `path` when `<layout>` sits inside the invocation's repo, else `{"path": null, "scope": "external"}`. The absolute path is never echoed. |
| `netlist`            | object            | `{path, scope}` — the extracted (parasitic-annotated) netlist `klt extract` wrote, normalised the same way as `layout`, except that as an *output* it follows the layout's directory rather than its own ignore status (issue #9457; see "Which repository, and when a field is `external`" above). Under `--extract-only` with no `-o` it is the PEX artifact `<outdir>/<layout-stem>_pex.spice`, never the conventional `<layout>.spice` (issue #10369); `extraction.netlist_sha256` is its hash. |
| `reference_netlist`  | object            | `{path, scope}` — the schematic DUT file every testbench `.include`d (see "The DUT `.include` swap" above), normalised the same way as `layout`. `{path: null, scope: "absent"}` for a bare `--extract-only` (issue #3739), which has no schematic side — or the caller's own `--reference-netlist` when `--extract-only` is given one (issue #5477), which still measures nothing and is used only to compute `model_mismatch` and `instance_params_not_carried`. |
| `simulation_timeout_s` | number | Present when `--timeout-s SECONDS` overrides each testbench corner's simulator timeout. Applies to schematic, extracted and optional device-only legs, including batch submit and attach. The source testbench is unchanged. |
| `extraction` | object | `deck`, `netlist_adaptation` (issue #5128 — the simulator adaptation applied to the extracted and `--device-only-leg` legs' DUT netlist: `"asap7_bsimcmg.adapt_extracted_netlist"` for `--deck asap7`, `null` otherwise; the schematic DUT's own `M`-card rewrite, issue #11157, is not named here; see the asap7 section above), `device_count`, `net_count`, `netlist_sha256` (echoed from `klt extract`'s own report — on a multi-top run, issue #5494, the counts are sums over every `--top` and the hash identifies the combined netlist), `model` (`extract_base.py`'s `PARASITIC_MODEL_SCOPE`, verbatim — what the extracted side's R/C model does and does not account for; additively gains a `resistance_network` key when `--resistance-network` was given, issue #6899), `critical_nets` (issue #976 — the `--critical-net` request echoed back, `[]` when the flag was never given; on a multi-top run, issue #5523, a plain echo passes through verbatim while a `--critical-net-pattern`/`--critical-net-all` resolution is the union of every top's in `--top` order), `distributed_rc` (issue #977 — `true` only when `--distributed-rc` was given, `false` otherwise), `parasitic_variant` (issue #3056 — the `--parasitic-variant` request echoed back; present only when the flag was given), `mom_rlc_override` (issue #988 — `null` unless `--mom-rlc-net` was given, in which case `klt extract`'s own substitution report; see [`extract.md`](extract.md)'s "Substitute a caller-supplied `klt mom` R/L/C for a critical net" section for the field list), `coefficient_file` (issue #11236 — present only with `--parasitics-file`: `klt extract`'s own `parasitics.coefficient_file` record `{name, path, sha256}` naming the file whose tables produced the R and C; `deck` is `null` when no `--deck` was given), `resistance_temperature` (issue #12122 — present only with `--resistance-temperature-c`: `klt extract`'s own `parasitics.resistance_temperature` block, naming the reference and applied temperatures, each role's coefficients and resistance, and the roles held at their reference value), `label_layers` (issue #2686 — `null` unless `--label-layer` was given, in which case `klt extract`'s own `label_layers` echo: `{"<role>": [layer, datatype] \| null}`, sorted by role, `null` for a role cleared with `none`), `device_models` (issue #4234 — `null` unless `--device-model` was given, in which case the applied `{"<class>": "<subckt>"}` mapping), `top_cell_pins` / `def_pins` / `pin_source_cells` (issue #9556 — the echo of the three pin-promotion controls, **one key per control given and none otherwise**: `true` for `--top-cell-pins`; the sorted DEF `PINS` names `--def-pins` derived; the sorted `--pin-source-cells` cell names. Every top is extracted with the same flags, so the top-level block and each `tops[]` entry carry the same values), `device_classes` and `unsupported_devices` (issue #5477 — `klt extract`'s own device-coverage disclosure, forwarded verbatim in every mode: the device classes the resolved deck can recognise at all (issue #221), and the deck-declared `UnsupportedDeviceMarker` geometry the layout draws on (issue #2919, `[]` when there is none; computed per extracted cell, so on a multi-top run, issue #5523, every top's entries are concatenated in `--top` order rather than the first top's standing for the combined netlist). Neither can see a family the deck declares no class for **and** whose recognition region the PDK derives rather than drawing a marker for — for that, see `model_mismatch` and `--extract-only --reference-netlist` above), `substrate_dc_tie` (issue #7066 — comparison and `--extract-only` reports from the curated engine only, never a runset leg: `klt extract`'s own `parasitics.substrate_dc_tie` block forwarded plus `reference_node`, the SPICE ground node `"0"`, i.e. `{resistance_ohm, mode, nets[], node_scope, reference_node}`; `resistance_ohm` is the value written on every tie card (`1e12` by default), `mode` is `"shunt"` for a positive `--substrate-tie-ohms` (the default included) or `"hard"` for `0` (then `resistance_ohm` is the 0.001 Ω floor), each `nets[]` entry is `{net, device}` — the substrate node name and the emitted resistor card's instance name — and `node_scope` is always `"global"`. `nets: []` records zero written ties, whereas an absent key means the engine supplied no tie metadata; see "The extracted side carries its own substrate DC reference" above and the `substrate_dc_tie` sub-field table in [`extract.md`](extract.md)), `resistance_graph` (issue #4037 — present only with `--resistance-graph`: `{r_cut_ohm, resistance_network, caps, graph_derived_nets, legacy_nets, nets[]}` — `resistance_network` (issue #6899) is present and `true` only with `--resistance-network`, `caps` records all four effective build limits when any `--resistance-graph-max-*` option was given, and each `nets[]` entry is `{net, net_id, resistance_source, selected_resistance_ohm, legacy_resistance_ohm, fallback_reason, terminals, pair_resistance_ohm, diagnostics}` and, additively under `--resistance-network`, a `network` block `{written, resistor_count, fallback_reason}` (plus `pin_labels` on a net with two or more pin labels, issue #10720) naming which network the netlist actually carries for that net (`reduced` — the Kron-reduced terminal network, `resistor_count` pair resistors; `scalar` — the two-terminal `selected_resistance_ohm`; `legacy` — with the #5747 vocabulary plus `terminal_mismatch`, `mom_rlc_override`, `parasitic_variant`) and `legacy_star_comparison`, copied from the extract report. For a written `legacy` net with every graph pair solved, it gives `{terminal_pair, max_pair_resistance_ohm, legacy_resistance_ohm}` (the two terminal names, their effective resistance, and the whole-net series sum). It is `null` for a skipped, unsupported or partially solved graph, and for a written `scalar` or `reduced` network. `diagnostics` (issue #10135) is `klt extract`'s per-net `resistance_graph.diagnostics` verbatim, `[{code, message, detail}]` with the structured `detail` (`[]` for a graph that produced none), so a `graph_too_large` net names the cap it hit and, for the terminal cap, `raw_terminals` and `adjusted_terminals` (`null` when ownership or connectivity cannot be verified, with `adjusted_terminals_reason` `conflicting_owners`, `build_limit` (plus `adjusted_terminals_limits`) or `unsupported_geometry`, issue #11991), and a `terminals_disconnected` net says so; `resistance_source` says which value the extracted netlist's lumped R used, and `fallback_reason` (issue #5747, additive) says why it was not the graph value: `null` when `resistance_source` is `graph`, otherwise the first diagnostic `code` of an `unsupported` graph (e.g. `via_resistance_unknown`, `graph_too_large`, `unsupported_geometry`) or else `klt extract`'s `resistance_source_reason` (`terminal_count_not_two`, `graph_status_skipped`, `pair_resistance_unavailable`, `terminal_mismatch`, `shared_diffusion_region`) — never `null` for a `legacy` net), and `parasitic_integrity` (issue #2764 — the extraction's own per-net parasitic RC network integrity diagnostics; see below — on a multi-top run its counters are summed and its `nets[]` concatenated in `--top` order). The `terminals` list and full `pair_resistance_ohm` matrix come directly from the extraction graph (#5894), so the resistance between two named terminals is available on nets with three or more terminals. Pins the extraction method alongside `provenance.deck`'s content-hash version pin. **Runset engine only** (issue #6559, additive): `engine`, `parasitics_carried` (whether cards were attached), `params_not_carried`, `device_counts` and `extra_circuits`, plus `lateral_coupling` on a merged leg given a `--critical-net*` selector (issue #11075) — see "Runset engine" above; `deck` and `model` are `null` on a plain runset leg, and `device_count`/`device_counts` there count the instantiated hierarchy rather than the selected circuit alone. |
| `tops`               | array\<object\> \| null | Issue #5494 (additive). `null` on a zero- or one-`--top` run — every other field is then unchanged. On a multi-top run (`--top A --top B`), one block per `--top` **in `--top` order**: `top`, `netlist` (`{path, scope}` of that top's own staged extraction, not the combined file), `extraction`, `body_bias`, `pin_count_mismatch`, `flat_dut_mismatch`, `pin_order_mismatch` and `provenance` — each in the same shape as the top-level field of that name. The singular fields above and below then describe the *combined* netlist the extracted leg simulated, reduced so they never read cleaner than the worst top (summed counts, `body_bias.status: "unbiased"` if any top's is, the first firing top's mismatch block). See "Several drawn tops in one run" above. |
| `body_bias` | object | Issue #1983 (additive field). Whether the extracted netlist this run re-simulated actually had a **DC bias path for every device body**: `status` (`"biased"`/`"unbiased"`, or `"tied"` when every unbiased net was declared tied with `--tie-net`, or `"not_assessed"` when the leg's netlist could not decide every body — a `--engine klayout-runset` leg, issues #6559/#11088 — with `null` counts and an additive `reason` naming the limit), `unbiased_device_count`, `unbiased_nets` (the distinct synthesized net names, sorted), and `unbiased_pmos_body_nets` (`klt extract`'s own `{"device", "net"}` entries, verbatim; on a runset leg every unbiased MOS body of either polarity, read off the runset's own `devices[]` by the DC-path rule), and — only with `--tie-net` (issue #4245) — `tied[]` (`{extracted_net, schematic_net, source: "declared"}`). See "Unbiased device bodies invalidate the comparison" above. Reduced from the extraction this command drove itself; it never changes `status`. On a multi-top run (issue #5494) `status` is `"unbiased"` if **any** `--top`'s is, with every top's `unbiased_*` entries concatenated in `--top` order; per-top verdicts are in `tops[]`. A runset leg's combined verdict is reduced from the per-top ones the same way (issue #11088), so a `not_assessed` top never disappears into a `biased` total. |
| `digital_in_place` | object \| null | Issue #10244 (additive field). `null` unless `--digital-in-place CELL` with `--digital-switch-source NAME` declared a placed, switching digital block under the single `--top`. Otherwise `{top, cell, instance_count, stimulus: {sources, cards[], legs, verification}, boundary_paths: {inter_block_coupling, shared_supply_ground, substrate}}` — that the digital cell was in the extracted layout (counted off the hierarchy), the switching source cards verbatim (each beside `tran_stop_s`, the transient stop time its first edge was checked against — issue #10301), the legs they ran on (requested legs in `planned_legs` for a failed or incomplete run), and a modelled / not-modelled entry per boundary path as the parasitic model has it (`shared_supply_ground` and `substrate` are never modelled; on a merged runset leg the entries describe the cards the merge wrote and the coupling entry carries `coverage` — issue #11089). A declared run also adds `extraction.top`. `stimulus.verification` is always `"source_cards_only"`: the cards were checked, the logic was not observed to toggle. Reported beside `status`, never folded into it. See "A switching digital block beside the analog cell" above. |
| `measurement`        | object            | Issue #2478 (additive field, always present). How this run's two legs were measured, so a reader of a committed record never has to infer it from the presence/absence of `testbenches[]`. `mode` is `"testbench"` (the default path — `command`/`timeout_s`/`sides` are then all `null`) `"command"` (a caller-supplied `--measure-command` produced both legs) or `"extract-only"` (issue #3739: `--extract-only` measured nothing — `testbenches` and `delta` are empty, `status` is `not_checked`, and `command`/`timeout_s`/`sides` are `null`). For `"command"`: `command` is the argv **list** verbatim (never a shell string — it is never run through a shell), `timeout_s` the per-invocation cap in force, and `sides` an object keyed `schematic`/`extracted`, each carrying `netlist` (`{path, scope}`, the exact netlist that side was measured on), `exit_status`, `corner_count` and `measurement_names`. See "Measuring with a caller-supplied command" above. |
| `testbenches`        | array\<object\>   | One entry per `<testbench>`: `request` (`{path, scope}` — the `<testbench>` argument, normalised the same way as `layout`; issue #1261), `request_sha256`, `netlist` (`{path, scope}` — the simulation body the request names), `netlist_sha256`, `schematic_netlist` (`{path, scope}` — the resolved DUT path it `.include`d, normalised the same way), `schematic_netlist_sha256`, `corner_count`, `measurement_names`, and the issue #2872 `sides` / `nothing_simulated_corners` execution evidence (see "Per-side execution evidence" below). The `*_sha256` fields are the issue #2875 content identities, see "Schematic-side content identity" below. Informational — the full per-corner detail lives in `delta[]`. **Empty (`[]`) for a `--measure-command` run**, which has no testbenches at all; `measurement.sides` carries the equivalent per-leg detail there. |
| `reference_netlist_sha256` | string | Issue #2875 (additive). `sha256:<64 lowercase hex>` of the exact bytes of `reference_netlist` — the schematic DUT (testbench mode) or `--reference-netlist` (`--measure-command` mode). `null` only if the file was unreadable. |
| `corner_count`       | integer           | Number of distinct `corner_id` values across every `delta[]` row.                       |
| `delta`              | array\<object\>   | One entry per `(testbench, corner, spec row)` — see "`delta[]` entries" below.          |
| `passed`/`failed`/`errored` | integer    | `delta[]` row counts by `status`. Issue #6990: a `"skipped"` row (a schematic-only observation, `sides: "schematic"`, that did not error on the schematic side) is counted in none of the three; it is reported under `coverage.inapplicable` with reason `schematic_only_measurement` instead. |
| `schematic_failed`   | integer           | Issue #2989 (additive). Count of `delta[]` rows whose `schematic_status` is `"fail"`. Reported, not enforced: it never feeds `status`, `coverage` or the exit code, so a response can read `pass` while this is non-zero — check it when the limits are a contract both sides must meet. |
| `coverage`           | object            | Issue #1996 (additive field). What this `status` was actually compared over: `testbenches`, `delta_rows`, `corners_compared`, plus the shared `nothing_checked`/`nothing_checked_reasons` roll-up. See "`coverage`: an empty `delta[]` is not a pass" below. |
| `pin_count_mismatch` | object \| null    | `null` on every run whose extracted side simulated (issue #1030 — additive field). Non-`null` names the schematic/extracted top-level pin-list mismatch that made the extracted-side deck unrunnable: `subcircuit`, a `schematic` and an `extracted` object (each `netlist`, `subcircuit`, `pin_count`, `pins` — `null` pin data when the header could not be read), `ngspice_message` (ngspice's own line, `null` when no per-corner log was kept), and a human-readable `detail`. See "The pin lists must match" above. |
| `backend_failure`    | object \| null    | `null` unless a `klt sim` call raised something other than a pin-count mismatch (issue #2990 — additive field): an extracted-side call, e.g. a batch-fleet capacity refusal, or — with `--device-only-leg` — the device-only leg's call ([#10787](https://github.com/2AMLogic/klayout-tools/issues/10787)). Non-`null` is `{testbench, side, message, code}` (`side` is `"extracted"` or `"device-only"`; `code` is the underlying `SimError.code`, e.g. `batch_no_capacity`, or `null`). An extracted-side failure is the one recorded whichever testbench order the failures arrived in; without one it is the first device-only failure. For `side: "extracted"` the run does **not** abort: that testbench's `delta[]` rows are `status: "error"` with the schematic value intact and `extracted_value: null`, and its `testbenches[].sides.schematic` evidence (including a remote job id) is kept, so only the extracted side needs re-running. For `side: "device-only"` that testbench's rows keep their own `status` and `delta_pct` with `device_only_status: "error"`, and the exit code is `4`. A caller can retry mechanically on `code`. A schematic-side failure still aborts (nothing completed), but its error envelope now carries `error.code` too. |
| `unfinished`         | array             | `[]` when every sim leg finished (issue #5282 — additive field). A sharded Batch leg with lost shards or a credential failure during dispatch, or a Batch leg whose job may still be running after a poll timeout or a Spot interruption — the schematic, the extracted or, with `--device-only-leg` ([#10787](https://github.com/2AMLogic/klayout-tools/issues/10787)), the device-only leg — contributes one `{testbench, side, corner_ids, unfinished_shards, resumable, shard_map}` entry. `corner_ids` lists exactly the corners whose diagnostics carry `lost_shard` or `batch_launch_credentials`, or `batch_poll_timeout` (the poll gave up) or `batch_job_interrupted` (a Spot interruption left the job unobserved), in a blocking and an `--attach` run alike ([#10811](https://github.com/2AMLogic/klayout-tools/issues/10811)); a leg whose only failures are `batch_job_failed` or `batch_job_timeout` gets no entry. Their `delta[]` rows have `status: "error"` (for a device-only entry, `device_only_status: "error"` instead, the row's own `status` unchanged, and the exit code is `4`); `status` and the exit code do not read this field. `unfinished_shards`, `resumable`, and `shard_map` come from `klt sim`'s own `environment.remote` data (`shard_map` repo-relative when the shard map lies inside a git repo, absolute otherwise): a sharded leg reports `resumable: true` and its `shard_map`. A single-job leg (no `--hosts`) has no shard map. With no retained state (a run without `--resume`) it reports `resumable: false`, `shard_map: null`; a run with `--resume`, the first one included, keeps a checkpoint and reports `resumable: true` with that leg's `checkpoint.json` as `shard_map`. A checkpoint is read by `--resume` only: `--attach` accepts a `batch-shards.json` or a job id, not a `checkpoint.json`. `false`/`null` does not mean the work is lost: the leg's job id is `testbenches[].sides.<side>.environment.remote.job_id` (`<side>` is `schematic`, `extracted` or `device_only`; an entry's `side: "device-only"` is the `device_only` key), and `klt sim --attach <job id>` on that leg's request and output directory collects it. Corners that finished keep their ordinary `delta[]` rows. To continue a blocking run, re-run with `--resume` (same `-o`/`--outdir`): a shard job still running is polled, completed shards re-attach from the shard map instead of being paid for again, and only outstanding shards are re-dispatched. To continue an `--attach` run, re-run the same `--attach` while a listed corner carries `batch_poll_timeout` or `batch_job_interrupted` (see "Recovery" under `--hosts`, `--resume`); `unfinished` need not ever become `[]`, since a `lost_shard` can be permanent. `--resume` is refused with `--attach` (`pex_async_unsupported`). |
| `flat_dut_mismatch`  | object \| null    | `null` unless the schematic DUT is netlisted flat (no `.SUBCKT` wrapper) against a `.SUBCKT`-wrapped extraction (issue #1255, Gap 2 — additive field). Same shape as `pin_count_mismatch` (`subcircuit`, `schematic`/`extracted` objects, `ngspice_message` — always `null` here, no engine is ever invoked — and `detail`); mutually exclusive with `pin_count_mismatch` (the extracted side is never attempted when this fires). See "Flat schematic DUT vs `.SUBCKT`-wrapped extraction" above. |
| `pin_order_mismatch` | object \| null    | `null` unless both sides declare the top subcircuit with the same pin set in a different order (issue #2890 — additive field). Same shape as `flat_dut_mismatch` (`ngspice_message` always `null`); mutually exclusive with `pin_count_mismatch`/`flat_dut_mismatch`; `null` in `--measure-command` mode. The extracted leg is skipped and the run exits `4`. See "Pin order must match" above. |
| `model_mismatch`     | object \| null    | `null` when the reference (schematic) and extracted netlists' `M`/`X`/`Q`/`D` device cards instantiate the same models/`.subckt`s the same number of times (issue #2402 — additive field). Non-`null` names the divergence: `kind` (`model_set` or `count_only`, issue #3054), `reference_only`/`extracted_only` (model names unique to one side, by instance count), `counts` (each side's full per-model instance count), and a human-readable `detail`. Unlike `pin_count_mismatch`/`flat_dut_mismatch`, computed unconditionally (independent of whether the top-level pin lists match) and never skips the extracted-side simulation. Issue #9443: `kind: "model_set"` on a report with `delta[]` rows turns an otherwise passing `status` into `"not_checked"` (exit 4) and adds a `warnings` entry, leaving the rows, `delta[]` and `coverage` as measured; `"fail"`/`"error"` keep precedence and `count_only` changes nothing. Issue #5477: also computed in `--extract-only` mode whenever `--reference-netlist` is given (it compares the two netlists' text, so it needs no measurement leg), which is how an extraction missing a whole device family is named at all; `null` in `--extract-only` without a reference. See "A device-model divergence invalidates the comparison too" above. |
| `model_selections`   | array             | Issue #12224 (additive; absent unless at least one card was rewritten). One `{extracted_model, selected_model, width_um, cards}` entry per fixed-width resistor wrapper the extracted cards were rewritten to call, because the schematic calls it. See "Fixed-width precision poly resistors" above. |
| `instance_params_not_carried` | object \| null    | `null` when no reference netlist was supplied (issue #8196 — additive top-level field, in every mode and under both engines). Otherwise `{model: [param, ...]}`: for each leaf device model (`M`/`X`/`Q`/`D`/`N` cards) the reference and extracted netlists *both* instantiate — matched case-insensitively, keyed by the reference's spelling, sorted — the sorted lowercased call-site parameter names the reference cards set that the extracted cards of that model do not; a model with nothing left out is omitted, so `{}` means every reference parameter on a shared model is carried. Values are never compared. It is the disclosure `model_mismatch` cannot make when both legs instantiate the same models: a schematic symbol's `nrd`/`nrs` sits at the PDK subcircuit's own default on the extracted leg, so part of `delta[]` is a parameter default, not parasitics. Models only one side instantiates stay in `model_mismatch`. Reported, never enforced: it never changes `status`, `delta[]`, `coverage`, `extraction` or the exit code, and `klt signoff` does not read it. See "Reference call-site parameters the extracted cards leave out" above. |
| `device_delta` | array \| null    | `null` when no reference netlist was supplied (issue #9409 — additive top-level field, in every mode and under both engines). Otherwise one entry per shared leaf model parameter whose values do not agree: `{model, parameter, reference, extracted, status}`. `model` (the reference's spelling) and `parameter` (lowercased) name the comparison; `reference`/`extracted` list each side's values **as written** on that model's cards, compared as a multiset and never per instance name; `status` is `"differs"` (the multisets differ — including whenever the model's card counts differ) or `"unevaluated"` (a value on either side is not a plain SPICE number once its outer `{}`/`()`/quotes come off; nothing is guessed). Parameters only one side carries stay in `instance_params_not_carried`, models only one side instantiates stay in `model_mismatch`, and `equal` parameters are omitted, so `[]` means every shared value agrees. With `--device-equivalence <model>:<expr>` that model gets exactly one entry instead: `parameter` is the expression, `reference`/`extracted` its numeric value per card (`null` where a card could not evaluate it), `status` `"equal"`, `"differs"` or `"unevaluated"`. Reported, never enforced: it never changes `status`, `delta[]`, `coverage`, `extraction` or the exit code, and `klt signoff` does not read it. See "Device parameter values that differ" above. |
| `flatten_schematic`  | boolean           | Issue #2889 (additive, always present). Echo of `--flatten-schematic` — `false` when not given. |
| `schematic_flatten`  | object \| null    | Issue #2889 (additive). `null` unless `--flatten-schematic` was given. Otherwise the flattened schematic DUT the schematic leg ran: `netlist` (`{path, scope}`), `netlist_sha256` (`sha256:<hex>` of its exact bytes), `subckts` (root `.subckt` names kept), `inlined_instances`, `inlined_subckts`, `external_subckts` (undefined `X` targets kept as leaf devices — audit these) and `already_flat`, `wrapper` (`null`, or `{synthesized, pins}` when a fragment DUT was wrapped in `.subckt <top>`). See "Flattening a hierarchical schematic DUT" above. |
| `device_only_netlist` | object            | Issue #3298 (additive, `--device-only-leg` only — absent otherwise). `{path, scope}` of the parasitic-free extraction the third leg ran. |
| `device_only_netlist_sha256` | string \| null | Issue #3298 (additive, `--device-only-leg` only). `sha256:<hex>` of its exact bytes. |
| `device_card_count`  | integer           | Issue #3298 (additive, `--device-only-leg` only). Device cards (non-`R`/`C`) in the device-only netlist. |
| `device_cards_match` | boolean           | Issue #3298 (additive, `--device-only-leg` only). `true` when those cards equal the parasitic extraction's with star nodes mapped back to their nets — a label drawn on several nets included, since each star node is named after its own net's deck node (issue #9557); `false` means the leg is not purely device-only. |
| `warnings`           | array\<string\>   | Run-level warnings (additive; **present only when non-empty**, so a report with nothing to warn about is unchanged). Issue #5203: `--deck asap7` adds one run-level entry stating the measured coupled-wiring fidelity gap: covered range (ASAP7 M2/M4, pitch 1x-4x LEF, same-level parallel neighbours, 0.36 um run, 10 kohm driver, 1 ps edge), delay error -87.8% to -97.8%, energy error -92.6% to -99.0%, "lower bound", and a pointer to `docs/design/asap7-parallel-line-fidelity.md`. It is a statement about the deck, not a per-net classification; it never changes `status` or the exit code. Issue #9443: a measured report whose `model_mismatch.kind` is `"model_set"` appends one entry after it, naming the models only one side instantiates, why `delta[]` is not established as a parasitic comparison, what `status` reports as a result, and — for a hierarchical reference — the rerun that takes the hierarchy out of the comparison: `--flatten-schematic` for a single-`--top` run whose design cell is defined in the schematic DUT file, moving the definition into that file first when the DUT only `.include`s it, and, on a run with two or more `--top` values (which refuse that flag), a schematic DUT whose tops instantiate leaf devices directly or one single-`--top` run per hierarchical top. That entry accompanies the `not_checked` qualification described under `model_mismatch`. Issue #11075: a merged runset leg (`--engine klayout-runset --deck <curated>`) given a `--critical-net*` selector appends the curated leg's warnings about that selection -- a selector matching no net, or a deck with no lateral coupling coefficient -- in `klt extract`'s own words; no other extraction warning is carried, so every other envelope is unchanged. `--format text` prints every entry as a `warning:` line under `status:`. |
| `provenance`         | object            | The extraction's own shared reproducibility block (`klt_version`, `klayout_version`, `pdk`, `deck`, `input`) — see [`json-contract.md`](../json-contract.md#shared-provenance-block). `deck` pins the extraction deck (name + `sha256:` content hash — the "deck version" this report pins); `input` pins `<layout>`. Under the runset engine the block also carries `runset`, and `deck` is the **runset's** block; a merged leg (`--deck`) adds `curated_deck`, the curated deck's `{name, content_hash, released}` pin (issue #9391) — see ["Runset engine"](#runset-engine-a-device-family-only-the-pdk-runset-recognises---engine-klayout-runset). |

For a hierarchical curated FinFET extraction, `extraction.device_count_scope`
is `"selected_circuit"`: `device_count` counts devices directly in that circuit.
`instantiated_device_counts` gives the count by device class across the selected
hierarchy, including repeated placements, and `instantiated_device_count` gives
their total. Flat curated extractions and non-FinFET decks omit these census fields.

### `delta[]` entries

| Field             | Type            | Description                                                                          |
| ----------------- | --------------- | --------------------------------------------------------------------------------------- |
| `spec_row`        | string          | The measurement name, from the testbench's own `measurements[].name` (see [`sim.md`](sim.md)) — or, for a `--measure-command` run, from the measurement document's own `measurements[].name`. When more than one `<testbench>` is given, prefixed `<testbench file stem>.<name>` to disambiguate reused measurement names across testbenches; bare `<name>` for a single testbench, and for a `--measure-command` run (there is exactly one measurement pair). Its form depends on how many testbenches the run was given, so key on `testbench` + `measurement` instead. |
| `testbench`       | string \| null  | The owning testbench request's **filename stem** (the same string the multi-testbench `spec_row` prefix uses), on every row regardless of how many testbenches the run was given, so a one-testbench report is self-describing. It is the stem, not the request path: `testbenches[].request.path` is `null` for an external-scope request, the stem never is. `null` for a `--measure-command` run, which has no testbench file (the key is present, not omitted). Two requests sharing a stem in different directories share a value. |
| `measurement`     | string          | The bare measurement name (`measurements[].name`), never prefixed. For a testbench run, `spec_row == measurement` with one testbench and `spec_row == "<testbench>.<measurement>"` with several; `(testbench, measurement, corner_id)` is the invocation-independent key for a row. |
| `corner_id`       | string          | `klt sim`'s own corner id (`<process>/<supply>V/<temp>C`, see [`sim.md`](sim.md#corners-entries)) — identical on both sides, since the extracted-side request differs from the schematic-side one *only* in its `.include`d DUT file. |
| `schematic_value` | number \| null  | The measurement's value on the schematic-side run, or `null` if that corner/measurement was missing or itself errored. |
| `extracted_value` | number \| null  | The measurement's value on the extracted-side run, or `null` if it was unextractable (a `klt sim` `"error"`-status measurement). |
| `delta_pct`       | number \| null  | `100 * (extracted_value - schematic_value) / abs(schematic_value)`, rounded to 3 decimals; `null` when either value is missing or `schematic_value` is exactly `0`. |
| `status`          | string          | `"pass"`, `"fail"`, `"error"`, or `"skipped"` for a schematic-only observation — mirrors the **extracted-side** measurement's own `klt sim` status (the side item 7 actually grades) against its declared `measurements[].limits`, except `"error"` also covers a missing/errored schematic-side value (no trustworthy delta to report). Issue #3620: an optional measurement that is `"absent"` on exactly one side (a figure lost — or newly appearing — after parasitics) is also `"error"` (`delta_pct: null`, `error` blames the absent side); `"absent"` on both sides is `"pass"`. Never a delta-magnitude threshold of its own — the same measurement `limits` a caller already declared, not a second, undocumented tolerance. |
| `schematic_status` | string         | Issue #2989 (additive). The schematic-side measurement's own `klt sim` limit status: `"pass"`, `"fail"`, `"error"` (also when the schematic measurement is missing), or `"absent"` (issue #3620: an optional measurement with no value). Does not affect `status`. |
| `extracted_status` | string         | Issue #2989 (additive). The extracted-side measurement's own `klt sim` limit status (may be `"absent"`, see `schematic_status`); `"skipped"` for a schematic-only observation, or `"error"` when an expected extracted response is missing. |
| `error`           | object          | Issue #3062 (additive). Present **only** on `status: "error"` rows (absent on `pass`/`fail`), naming why the row has no trustworthy value: `side` (`"schematic"` or `"extracted"`), `stage` (`"submit"`, `"execute"`, `"collect"`, `"parse"` or `"unknown"` — `"unknown"` when the source code maps to no stage, never guessed), `message`, and `code` when the source has one (e.g. `batch_job_failed`, `batch_no_capacity`). When a static diagnostic skips the extracted leg, `stage` is `"execute"`, `code` is `pin_count_mismatch`, `flat_dut_mismatch`, or `pin_order_mismatch`, and `message` carries that diagnostic's `detail`. PEX reads that side's corner `diagnostics[]` and normally uses the first error. When all error-severity entries have code `measurement`, `singular_matrix`, or `nonconvergence`, an optional measurement absent on just one side uses its own `measurement_absent` diagnostic if available. In the same circumstance, an ngspice-confirmed window miss (`ngspice reported: out of interval`) selects the row's own `measurement` entry if available, otherwise the window-miss entry. A genuine solver abort, such as `analysis_aborted`, retains the first error (issue #7904). When the side never returned a report, PEX uses the recorded failure. `remote` is a reference to the side's remote job(s), present only when that side's `environment.remote` names at least one usable job id (issue #9142): `{"job_id": "<id>"}` for a single job, or `{"job_ids": [...]}` for a sharded leg — one slot per `fleet[]` shard in fleet order, `null` where a shard was lost or reports no usable job id. The row never repeats the job record: the side's full `environment.remote` (instance, `worker_environment`, …) appears once per leg at `testbenches[].sides.<side>.environment.remote`. In `--measure-command` mode, when the blamed side has no diagnostics, `message` is that side's measurement-document `message` and `stage` is `"execute"` (issue #4555). The side's full evidence stays under `testbenches[].sides.<side>.corners[]` for the same `corner_id`. When a measurement's `extracted_nets` target is not a net of the extracted netlist, the row it is given instead has `side: "extracted"`, `stage: "execute"`, code `extracted_net_missing` and a message naming the net (issue #9560). |
| `device_only_value` | number \| null | Issue #3298 (additive, `--device-only-leg` only). The measurement on the parasitic-free third leg; `null` when that leg produced nothing for this row. |
| `representation_delta_pct` | number \| null | Issue #3298 (additive, `--device-only-leg` only). `delta_pct`'s rule applied to `schematic_value` → `device_only_value`: the device-representation/geometry part of `delta_pct`. |
| `parasitic_delta_pct` | number \| null | Issue #3298 (additive, `--device-only-leg` only). `delta_pct`'s rule applied to `device_only_value` → `extracted_value`: the parasitic part of `delta_pct`. |
| `device_only_status` | string | Issue #3298 (additive, `--device-only-leg` only). `"skipped"` for a schematic-only observation. Otherwise the device-only measurement's own `klt sim` status, or `"error"` when an expected result is missing. A row with `"error"` makes the exit code `4` whatever the row's own `status` says ([#10787](https://github.com/2AMLogic/klayout-tools/issues/10787)); `"skipped"` and a valued `"fail"` do not. |
| `extracted_nets` | object | Issue #9560 (additive). Present only on a row whose measurement declares `extracted_nets` (see "Comparing a DUT-internal net under its extracted name" below): `nets` (the declared `{<schematic net>: <extracted net name>}`), `schematic` (the measurement's `spice` card or `expr` as written, which the schematic leg ran) and `extracted` (the same text with every `<DUT instance>.<schematic net>` token rewritten, which the extracted and device-only legs ran). It says which node each side was measured on. |

When the exit code is `4` because rows errored and at least one row carries an
`error`, one line is also printed to **stderr** (both `--format json` and
`--format text`; stdout is unchanged): the errored-row count, and the first
cause's side, stage, code and message. A `SimError` that aborts the run
(exit `1`) now keeps its `code` (e.g. `batch_no_capacity`) as the error
envelope's `error.code`.

When rows have `device_only_status: "error"`
([#10787](https://github.com/2AMLogic/klayout-tools/issues/10787)), one
further line is printed the same way, beside the one above when both apply:
how many `delta[]` rows lack a trustworthy device-only value, and the cause —
the `backend_failure` record's testbench, stage, code and message when the
device-only leg raised; else the first diagnostic of an errored corner in
`testbenches[].sides.device_only`, with its corner and testbench; else a
statement that none was recorded.

### Schematic-only measurements

An internal schematic node can disappear during extraction. Add `"sides": "schematic"` to its testbench measurement to retain the observation at each corner. An `intermediate: true` expression only defines a vector for later measurements, so it cannot declare `sides`.

```json
{"name": "vref", "spice": ".meas tran vref FIND v(xdut.vref) AT=1u", "sides": "schematic"}
```

Step-scoped probes retain their usual `<step>.<name>` identity. PEX runs this probe on the schematic. It omits the probe from the extracted and optional device-only requests. Each delta row preserves the schematic value and limit status. The extracted value and percentage delta are null. The extracted status is `"skipped"`, as is `device_only_status` with `--device-only-leg`. A successful observation has row status `"skipped"`. A schematic error names its side and gives the row status `"error"`. A schematic limit failure still contributes to `schematic_failed`.

The intentionally unrequested comparison appears in `coverage.inapplicable` with reason `schematic_only_measurement`. A passing portable comparison alongside these probes yields `pass` and exit 0. A run containing only successful schematic probes yields `not_checked` and exit 4. Omitting `sides` compares the measurement on both legs. A standalone `klt sim` run still measures the probe.

### Comparing a DUT-internal net under its extracted name: `extracted_nets`

`sides: "schematic"` keeps the observation and drops the comparison. To compare an internal net on both legs, map its schematic name to the name extraction gave it. Extraction names a net by its labels, joined with `|` when several cells label one net, and `$N` when none does, so the extracted name usually differs from the schematic one.

```json
{"name": "vmid", "spice": ".meas tran vmid FIND v(xres.mid) AT=1u", "extracted_nets": {"mid": "INB|OUTA"}}
```

On the extracted and optional device-only legs, each `xres.mid` token of that measurement's `spice` card or `expr` becomes `xres.INB|OUTA`. The schematic leg runs the expression as written. The DUT instance is a testbench `X` card calling a circuit of the `.include`d DUT file, so the same node name inside any other instance is left alone. A key may reach below the DUT instance: `"xsub.out1"` rewrites `xres.xsub.out1`.

Each delta row of a mapped measurement carries an additive `extracted_nets` object: `nets` (the map), `schematic` (the text as written) and `extracted` (the rewritten text the extracted leg ran). A standalone `klt sim` run ignores the field and measures the expression as written.

A mapped name that is not a net of the extracted netlist yields one row per corner with `status: "error"`, `error.side: "extracted"`, `error.stage: "execute"` and `error.code: "extracted_net_missing"`, naming the net. The measurement is left off that leg and these rows are built from that check, so the error names the net itself rather than reporting whatever the engine says about an unknown node. The device-only leg applies the same rule to its own netlist, which costs that row its device-only fields — `device_only_status: "error"` — and the exit code (`4`, [#10787](https://github.com/2AMLogic/klayout-tools/issues/10787)); the row's own `status` is unchanged.

The following are refused before extraction (exit `1`):

- A `$N` or `\$N` target. Extraction synthesizes anonymous names per run, so they do not survive to the next extraction. Use `"sides": "schematic"`, or give the net a pin label and declare that label in `--pins`.
- `extracted_nets` together with `sides`. Nothing runs on the extracted leg to map.
- `extracted_nets` on an `intermediate` expression. An intermediate is never reported, so a mapped net missing from the extracted netlist would have no row to error. Reference the node in a reported measurement instead.
- A measurement with neither `spice` nor `expr`. The structured measurement forms name their signals in fields a net map does not rewrite.
- A key the text does not reference as `<DUT instance>.<key>`. The message names the DUT instances the testbench does declare, which tells a misspelled net from a map declared on the wrong measurement.

A `|`-joined name is addressable from a `spice` card only: ngspice's expression language cannot name `v(A|B)`, so keep such a measurement on a `.meas` card.

### `coverage`: an empty `delta[]` is not a pass

The [common v1 coverage contract](../coverage-contract.md) accompanies the
existing `testbenches`, `delta_rows` and `corners_compared` coverage counters.
`checked` names actual `(corner, spec_row)` comparisons with pass/fail
results. Error rows are `unavailable_comparison` skips; a testbench with no
corners or measurements is a `no_comparison_pairs` skip.

A comparison with identical values still produces a checked row and can
pass. An empty `delta` is known zero (`no_delta_rows`): without another
failure/error it now returns `status: "not_checked"`, exit 4. Error rows can
also leave zero actual comparisons, but the aggregate remains `error` with
exit 4. The legacy counters continue to include all delta rows, so a row
count alone must not be treated as proof of comparison.

Model comparability is a second, independent qualification (issue #9443).
A `model_set` [`model_mismatch`](#a-device-model-divergence-invalidates-the-comparison-too-model_mismatch)
on a report with `delta[]` rows turns an otherwise passing `status` into
`"not_checked"`, exit 4, and adds a `warnings[]` entry. It does not edit
this block: `checked` still names the comparisons that ran, and
`nothing_checked` stays `false`, so `status: "not_checked"` beside
`nothing_checked: false` means the pairs were measured but the two legs are
not established as the same devices.

`klt signoff` refuses zero, unknown or malformed common coverage. Partial
comparisons remain disclosed for the Phase 2 success policy.

## Output-directory ownership

**Output-directory ownership (issue #2770).** `klt pex` owns its artifact
root (`--outdir`, default `.klt/pex/` next to the layout) for the whole run.
A second cooperating run on the same directory (any relative or symlink
alias of it) -- or on an ancestor or descendant of it -- fails immediately
with error code `outdir_locked`: exit `1`, empty stdout, the standard error
envelope on stderr, and nothing under the directory modified. The
per-testbench `klt sim` runs on `<outdir>/<testbench>/schematic|extracted`
inherit that ownership, and an independent `klt sim`/`klt pex` aimed at one
of those child directories is refused while the run is active. A killed or
crashed run releases ownership automatically; a leftover owner record never
blocks the next run. A `--measure-command` harness is the one child process
that inherits ownership: `klt pex` exports `KLT_OUTDIR_LOCK_INHERIT` (the
canonical `$KLT_PEX_ARTIFACTS_DIR`), so a nested `klt sim` whose output
directory is that directory or a descendant -- including the default
`.klt/sim/` beside a request written there -- runs without `outdir_locked`.
Only descendants are covered: an ancestor or sibling of it is still refused,
and a harness that fans out parallel `klt sim`s into the same directory loses
the guard among themselves. Pass `klt sim -o <dir>` to a distinct directory
per parallel run. `outdir_lock_unavailable` (same exit/streams) means
locking itself is not possible here. Full policy, library exceptions and
platform scope: [json-contract.md](../json-contract.md) "Output-directory
ownership".

## Exit codes

| Exit code | Meaning                                                                                     |
| --------- | -------------------------------------------------------------------------------------------- |
| `0`       | At least one actual comparison ran, every `delta[]` row passed, and `model_mismatch` is not a `model_set` finding.                   |
| `1`       | Failed to run at all — bad layout/testbench, unresolvable deck/PDK, a testbench with no `.include`/`.inc` DUT reference **or more than one** or one that does not plausibly name the DUT (issue #1255, Gap 1), testbenches disagreeing on their schematic DUT, or an extraction/simulation failure. For a `--measure-command` run (issue #2478): also a mis-combined invocation (`--measure-command` with a `<testbench>`, or without `--reference-netlist`; `--reference-netlist`/`--measure-timeout-s` without `--measure-command`), a `--reference-netlist` that is missing or is not a DUT, and any measurement-command failure — unrunnable, non-zero exit, timeout, non-JSON stdout, or a malformed measurement document. With `--flatten-schematic` (issue #2889): a schematic DUT the flattener refuses (cycle, `X`-call pin-count mismatch, unsupported card, unbalanced `.subckt`), classified as `error.code` `schematic_flatten_*`. Documented error shape on stderr (`--format json`). |
| `3`       | Ran successfully; at least one `delta[]` row's `status` is `"fail"`.                           |
| `4`       | No actual comparison ran (`status: "not_checked"`), or at least one `delta[]` row's `status` is `"error"` — including a schematic/extracted pin-list mismatch, which reports a named `pin_count_mismatch` block here rather than aborting with exit `1`, and a flat-schematic-DUT-vs-`.SUBCKT`-wrapped-extraction mismatch, which reports a named `flat_dut_mismatch` block the same way (issue #1255, Gap 2), and a same-pins-different-order mismatch, which reports a named `pin_order_mismatch` block the same way (issue #2890), and an extracted-side backend failure, which reports a named `backend_failure` field (issue #2990) — or, with `--device-only-leg`, a `delta[]` row that should carry a device-only value has `device_only_status: "error"` (issue #10787): the row's own `status`, `delta_pct` and the report's `status` are unchanged, so this can be the only reason a run that reads `pass` or `fail` does not exit `0`/`3`; a `backend_failure` field with `side: "device-only"` names a leg that raised. Also `status: "not_checked"` when every row passed but the two legs instantiate different device model sets (`model_mismatch.kind: "model_set"`, issue #9443): `warnings` names the models, and the rows and `delta[]` are kept. |

(`2` is reserved for usage errors, as with every other `klt` subcommand:
argparse's own, and the one `klt pex` detects itself — a malformed or
non-arithmetic `--device-equivalence` expression is refused with the
documented error envelope, `error.code: "pex_device_equivalence_invalid"`,
before any file is read (issue #9409). Exit codes `3`/`4` mirror `klt sim`'s
own precedent — see [`sim.md`](sim.md#exit-codes).)

**Gate on `status`, not the exit code.** These codes are additive — a
future release may add a new one above `4` — and the exit code is only a
shortcut derived from the payload's own `status` field, which is
authoritative. See [`docs/json-contract.md`](../json-contract.md#exit-codes)'s
"Exit codes" section.

Under `--check` the table does not apply: no run happened. `0` is
`status: "match"`, `3` is `status: "drifted"` (an edited, unlocatable or
unrecorded input), `1` a report that cannot be read, and `2` a run argument
given alongside `--check`. See "Re-verifying a committed report (`--check`)".

## Relationship to `klt signoff`'s post-layout item

`klt signoff`'s tier-verdict mode (`--manifest`, Epic #706) grades T1 item 7
("Post-layout verification") only against a citation that classifies as kind
`"pex"` — see [`signoff.md`](signoff.md#item-7-is-kind-restricted-per-block-kind).
This command's `--format json` output classifies as that kind (a top-level
`delta[]` list plus `reference_netlist`) and passes item 7 on `status:
"pass"`, exactly as that document describes.

**A `--measure-command` run is graded identically** (issue #2478). It emits
the same envelope — same `delta[]`, same `reference_netlist`, same
`extraction`/`body_bias`/`provenance` — so it classifies as `pex` and grades
`"met"` with no change to item 7's kind restriction, and no new envelope
kind. That is the point: the restriction exists so a clean DRC cannot
masquerade as a post-layout re-simulation, not so that a block with a genuine
post-layout re-simulation is locked out for using a measurement `klt sim`'s
request schema cannot express.

**A `--digital-in-place` run carries the mixed-signal claim** (issue
#10244). Its envelope is the same `pex` envelope with the additive
`digital_in_place` block, so it classifies and grades as above with no
change to item 7's kind restriction. `klt signoff` quotes the block on the
citation, and an analog partition's item-7 entry may set
`require_digital_in_place` so that a passing `pex` report *without* the
block, including an undeclared enclosing-top run, renders `unmet` /
`digital_not_in_place` instead of `met`. Without the opt-in nothing changes.
Every testbench of such a run is a transient one (issue #10445), so a mixed
suite is a declared run over its transient benches beside an ordinary run
for the rest, cited together with the opt-in on the declared report alone.
See [`signoff.md`](signoff.md#item-7-a-coupled-run-grades-the-digital-in-place-claim-issue-10244).

**An item-8 `envelope_checks` command has a `klt pex` form** (issue #10806).
`klt signoff --attest 8` refuses an inventory until every cited envelope
names a command that fails when it is stale. For a `klt pex` report that
command is `klt pex --check <report>` (see "Re-verifying a committed report
(`--check`)" above), as `klt sim --check` is for a simulation report. Item 7
and `--check` read a report's schematic-side digests through one enumeration,
so they cannot disagree about which inputs a report names. Where an input
cannot be located, `--check` reports `drifted` and exits `3`: a freshness
command must fail closed, so a redacted or missing input never reads as
fresh.

## Relationship to Epic #709's later phases

This command's report pins its extraction method (`extraction.model`) and
deck version (`provenance.deck`) so [#802](https://github.com/2AMLogic/klayout-tools/issues/802)
(Phase 1b) can store it under the append-only `sim/` evidence convention
without re-deriving provenance, and so
[#803](https://github.com/2AMLogic/klayout-tools/issues/803) (Phase 1c) can
cite it as the T1 improvement proof on one canary. Coupling capacitance
beyond issue #760's vertical-overlap case is Phase 2a scope
([#976](https://github.com/2AMLogic/klayout-tools/issues/976)) — landed as
the `--critical-net` flag above, opt-in and scoped to a caller-declared net
set (not run unconditionally across the whole layout, the way vertical
coupling is). Distributed RC is Phase 2b scope
([#977](https://github.com/2AMLogic/klayout-tools/issues/977)) — landed as
the `--distributed-rc` flag above, opt-in and scoped to the same
`--critical-net` set. Feeding a real `klt mom` (Method-of-Moments, Epic
#701) R/L/C for a chosen critical net into this command's own extracted
netlist is Phase 3a scope
([#988](https://github.com/2AMLogic/klayout-tools/issues/988)) — landed as
the `--mom-rlc-net`/`--mom-rlc-resistance-ohm`/`--mom-rlc-capacitance-ff`/
`--mom-rlc-inductance-nh` flags above, opt-in and scoped to one named net at
a time, substituting into (rather than merely reporting alongside) that
net's Phase 1/2 value — so the `delta[]` report can be produced against a
MoM-grade parasitic for that net. See [`extract.md`](extract.md)'s
"Substitute a caller-supplied `klt mom` R/L/C for a critical net" section
for the full substitution mechanics.

**Phase 2a's own measurable-delta proof.** The `sky130-ota-5t` canary above
is DC-only by construction (every measurement point is an ideal-voltage-
source-driven net hub, `delta_pct: 0.0` "measured, not assumed" per its own
[README](../../examples/design-pipeline/README.md#s10-pex-delta-proof-epic-709-phase-1c-803)),
so it has no current/charge-carrying, high-impedance node for a coupling-
capacitance delta to show up on — extending it is not this issue's proof
vehicle. Instead, `tests/test_pex.py`'s
`test_run_pex_critical_net_lateral_coupling_canary` is a real, ngspice-driven
`klt pex` run on a purpose-built two-net high-impedance-node fixture (the
exact net class Epic #709 Phase 2's own text names): `--critical-net` off
reports `extracted_value: 0.0` on the victim net (Phase 1's baseline,
unchanged by this issue); `--critical-net VIC` on the identical layout and
testbench reports a real, nonzero, reproducible coupling voltage — a
measurable, explainable delta re-derived from a real simulation on every CI
run, rather than a one-off hand-captured evidence blob.

**Phase 2b's own measurable-delta proof
([#977](https://github.com/2AMLogic/klayout-tools/issues/977)).**
`tests/test_pex.py`'s `test_run_pex_distributed_rc_canary` is a real,
ngspice-driven `klt pex` run on a purpose-built fixture: two sky130 poly
resistors joined head-to-tail by a long (500 um) li1 run, so the internal
node between them (`MID`) is a genuine high-impedance routed net with real
interconnect R/C of its own (~11 kohm / ~53 fF) — exactly the net class
Epic #709 Phase 2's own text names ("high-impedance nodes", "a PLL loop
filter"). A fast (10 ps rise) step reaches `MID` through either 1 resistor
hop (`--critical-net MID` alone, Phase 2a's own baseline model: `MID`'s
entire capacitance sits at one star hub) or 2 (`--critical-net MID
--distributed-rc`: `MID`'s capacitance splits across its own ladder node and
its neighbour's, an extra pole the star cannot represent). Same testbench,
geometry, and schematic reference, same net-level R/C totals either way —
the identical early-sample-point measurement moves by a real, reproducible
amount purely because `--distributed-rc` changes *where* that R/C sits
along the net, not *how much* of it exists.

## Evidence discipline: records, supersession, and pinning are repo-owned

Like `klt sim`, `klt pex` is a stateless, single-invocation command:
`provenance` and `extraction` pin the inputs and method a *given* run used
(layout content hash, extraction deck + content hash, the R/C model scope
note) but nothing persists across runs, chains one run to the next, or
enforces a policy from a previous run's result. That scope decision — and
how a caller should fold a `klt pex` delta report into the same append-only
`sim/` evidence convention `klt sim` already uses (record wrapper,
supersession chains, pinning, subset-reason, spread checks) — is decided in
[`docs/design/sim-evidence-discipline-spike.md`](../design/sim-evidence-discipline-spike.md).
Short version: a `klt pex` record sits alongside the schematic-only `klt
sim` record for the same `<block>/<corner-scope-slug>`, distinguished
structurally by the presence of `result.delta` rather than a new
wrapper-level field, and pins `extraction.model` +
`provenance.deck` as its extraction-method/deck-version pin
(`extraction_pin` in the wrapper) — so a later extraction-method change
(e.g. a Phase 2 lumped-RC → coupling-C upgrade) mints a new record via the
convention's existing `supersedes` chain rather than overwriting history.
