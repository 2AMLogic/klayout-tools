# `klt sim`

Run a SPICE process/voltage/temperature (PVT) corner matrix headlessly and
report per-corner measurement pass/fail as structured data.

```
klt sim <request.json> [-o|--outdir <dir>] [--report-out <path>] [--backend <name>] [--max-workers <n>] [--hosts <n>] [--max-units-per-job <n>] [--max-concurrent-jobs <n>] [--budget-s <seconds>] [--timeout-s <seconds>] [--resume] [--require-pdk-match] [--fail-fast-probe] [--fail-on-diagnostic <code>] [--dry-run] [--plot <dir>] [--op-lint [--op-lint-corner <corner_id>|all]] [--format text|json]
klt sim --check <report.json> [--root <dir>] [--netlist-at <index>=<path>] [--format text|json]
```

This is the build carried by the accepted spike,
[`docs/design/spice-corner-runner-spike.md`](../design/spice-corner-runner-spike.md)
— read it first for the engine survey and the reasoning behind the contract
shape below. This document is the shipped contract; where the two disagree,
this document (and the code) win.

- `<request.json>` — path to a request document (see "Request" below). A
  *reference*, not inline JSON on the command line — corner matrices and
  measurement lists get long fast.
- `--outdir` — override where per-corner logs/rawfiles are written when the
  request sets `options.keep_artifacts`. Defaults to a `.klt/sim/` directory
  next to the request file (the same "next to the input" convention as `klt
  render`'s default output directory). `-o` names a **directory**, never the
  report file, on every backend (including `--backend batch`): the report goes
  to stdout. Without `--report-out`, a completed single-request run
  ([#5776](https://github.com/2AMLogic/klayout-tools/issues/5776)) also
  writes the report envelope to `<outdir>/report.json` — the directory is
  created if missing, `--dry-run`/`--submit-only` write nothing, and a write
  failure exits 1 with the error envelope — so a finished run's evidence is
  on disk even when the caller forgot `--report-out`. `--report-out <path>`
  remains the way to choose another path (`.gz` included) and wins outright
  when both are given; a path directly inside `<outdir>` gets the directory
  created the same way
  ([#8908](https://github.com/2AMLogic/klayout-tools/issues/8908)).
- `--backend` — execution backend for the corner matrix, overriding the
  request's own `backend` field when given. See "Execution backends" below.
- `--max-workers` — worker-pool size for the `local-parallel` backend,
  overriding the request's own `options.max_workers` when given. Ignored by
  `local`. Capped by the host's `KLT_SIM_MAX_WORKERS`, when set (a larger
  value is clamped, not refused). On `batch` (one job, shards,
  `--submit-only`, `--batch-set` members) the resolved width is written into
  the staged request's `options.max_workers`, replacing the job's
  physical-core default ([#8348](https://github.com/2AMLogic/klayout-tools/issues/8348)).
  See "Execution backends" below.
- `--max-units-per-job` — backend `batch`: split the expanded unit list into
  batch jobs of at most this many units so no job outruns the fleet's
  whole-job ceiling; overrides `batch.max_units_per_job`. The cap applies to
  an explicit `remote.hosts > 1` too, which then runs as
  `max(remote.hosts, ceil(units / N))` jobs (see "Three budgets, and the
  fleet's whole-job ceiling"). **A split changes
  the report shape**: `environment.remote` becomes a `fleet[]` array -- one
  block per job, even with `remote.hosts: 1` -- so every per-job field
  (`job_id`, `instance_type`, `state`, `runner_klt_version`, ...) must be read
  from `fleet[]`; only the `job_ids` and `runner_compatibility` roll-ups sit at
  the top level (see "Fleet sharding" below). An explicit cap
  is honored even when a shard's serial upper bound exceeds the ceiling (a
  stderr warning says so). A `decks` request splits the same way (issue #5378):
  `ceil(len(decks)/N)` balanced contiguous slices, one batch job each, merged
  into one report in request order, with a shard map (`batch-shards.json`,
  plus `deck_slices[]`) written to the artifacts dir and
  `environment.remote.{split,shard_count,shard_map,shards[]}` in the report
  (`shard_map` repo-relative when the map lies inside a git repo, absolute
  otherwise, like every `shard_map` emission).
  A list that already fits submits one job and writes no shard map.
  `--submit-only` on a split deck list takes the
  [sharded form](#asynchronous-submit-status-and-cancel---submit-only---job-status---cancel-3073-4351)
  ([#9978](https://github.com/2AMLogic/klayout-tools/issues/9978)): it
  launches every slice, returns the receipt and the map's path, and exits;
  a fresh `klt sim <request> --attach <shard map> [--collect-partial]` then
  collects it (repeat the same `--max-units-per-job`, as for corner
  requests). The submit needs the effective `--max-concurrent-jobs` to be
  unset or at least the slice count (see the `batch.max_concurrent_jobs`
  row).
- `--max-concurrent-jobs` — backend `batch`, sharded runs (`remote.hosts > 1`
  or a split): keep at most this many shard jobs in flight at once and start
  the rest as earlier ones finish; overrides `batch.max_concurrent_jobs`.
  Unset submits every shard at once. Applies to a split `decks` request too. See the `batch.max_concurrent_jobs` row
  in the `batch.*` table.
- `--hosts` — shard the expanded corner/Monte-Carlo unit list across this
  many hosts and merge the per-shard reports, overriding the request's own
  `remote.hosts` field when given. Defaults to `1` (today's single-host
  behaviour, byte-identical). See "Fleet sharding" below.
- `--budget-s` — overall wall-clock budget in seconds for the whole sweep,
  overriding the request's own `options.wall_clock_budget_s` when given.
  Defaults to unbounded (today's behaviour). See "Wall-clock budget, orphan
  safety, and resume" below.
- `--timeout-s` — per-corner timeout in seconds, overriding the request's own
  `options.timeout_s` when given (issue #5036; must be `> 0`; corner requests
  only, rejected with `--batch-set`). Applied before the `batch` pre-submit
  job-ceiling assessment (`timeout_s` x units + 120 s vs. `max_job_seconds`),
  so lowering it legitimately silences the warning; the warning still fires
  whenever the bound truly exceeds the ceiling. No JSON field changes.
- `--resume` — resume from a matching on-disk checkpoint, skipping corners a
  prior interrupted run of this same request already completed, overriding
  the request's own `options.resume` when given. On a sharded `batch` run,
  `--resume` first harvests the retained shard map: shards whose remote jobs
  are already terminal (`done`) are collected and their units reused, and
  only the unlaunched/unfinished/failed ones are submitted again (see
  "Lost and interrupted shards are resumable too" below). A sharded run that
  already finished is re-reported from its local completion record
  (`batch-complete.json`) and submits nothing
  ([#8379](https://github.com/2AMLogic/klayout-tools/issues/8379)). On a resume the
  fleet size is capped at the number of outstanding units, so reusing units
  never trips the "hosts exceeds the number of units" refusal (a fresh run
  with `--hosts` above its unit count is still refused). See "Wall-clock
  budget, orphan safety, and resume" below.
- `--attach JOB_ID` — re-attach to an already-submitted `batch` job (the id
  `klt sim` prints on stderr at launch) instead of submitting a new one.
  Waits for it, bounded by `batch.poll_timeout_s`, and reports it without
  uploading or launching anything. A sharded run is re-attached through its
  shard map, `--attach <dir>/batch-shards.json`: the basename must be exactly
  `batch-shards.json` — a map under any other name is refused with
  `error.code: "batch_shard_manifest_filename"` before it is opened (see
  "Asynchronous submit, status and cancel"). See "Waiting, job id, and
  re-attaching" below.
- `--collect-partial` — with `--attach <batch-shards.json>`: read each shard's
  `status.json` once instead of waiting. Finished shards merge as in a plain
  attach; every other shard's units come back `lost_shard` and are listed in
  `environment.remote.unfinished_shards[]`. Refused without `--attach <shard
  map>` (except with `--batch-set`, where it applies per member). See "Collecting a partial result" below.
- `--fail-fast-probe` — before dispatching any real corner, run a short
  bounded `tran` calibration slice on the grid's first corner and abort the
  whole grid up front if the measured rate implies `options.timeout_s`
  cannot plausibly cover the full analysis window, overriding the
  request's own `options.fail_fast_probe` when given. See "Timeout-budget
  preflight" below.
- `--dry-run` — validate the request and report its expansion without
  simulating or submitting anything ([#3064](https://github.com/2AMLogic/klayout-tools/issues/3064)).
  It checks the request shape, Monte Carlo spec, measurement forms,
  model/OSDI resolution, the `stage_model_inputs` closure and the off-host
  PDK. On `batch`, malformed ceiling, split, concurrency, runner policy,
  capacity and job timing settings produce the submit path's error and exit 1
  even without fleet configuration.
  Parsing `batch.poll_interval_s` and `batch.poll_timeout_s` requires a
  provision script and bucket, so a dry run without them can report
  `status: "valid"` with a malformed polling value. When the configuration
  resolves, the dry run also checks the whole-job ceiling/split plan
  ([#5674](https://github.com/2AMLogic/klayout-tools/issues/5674),
  [#6437](https://github.com/2AMLogic/klayout-tools/issues/6437)). It then returns before
  the fail-fast probe, the output-directory lock and any backend, so no
  ngspice, SSH, S3 or EC2 is touched. A `decks` request is validated the same
  way ([#4543](https://github.com/2AMLogic/klayout-tools/issues/4543)): deck,
  input and include resolution, the off-host staging closure, and (on `batch`)
  the batch config and runner-support checks; its response has `mode: "decks"`,
  `dry_run: true`, `status: "valid"`, `engine`, `backend`, `unit_count`,
  `units[]` (`id`, `deck`, `outputs`), `staged_files[]` and `warnings[]` -- plus
  a top-level `diagnostics[]` on `batch` when the pre-launch check under
  `batch.runner_version_check: "warn"` finds a feature the fleet runner
  predates, as a corner dry-run reports it
  ([#9040](https://github.com/2AMLogic/klayout-tools/issues/9040)) -- and it
  is refused with `--submit-only` / `--attach`. `warnings[]` has one entry
  when the request pins `engine_version` and the backend is off-host: the
  plan cannot see that runner's engine, so the entry names the pin and says
  it is compared when the job is collected, by a blocking run or (on
  `batch`) `--attach` ([#9181](https://github.com/2AMLogic/klayout-tools/issues/9181));
  it is empty otherwise, and a `--format text` dry run prints it as a
  `warning:` line. The corner JSON response is the shared envelope
  with: `dry_run: true`, `status: "valid"`, `engine`, `backend` (resolved),
  `hosts`, `netlist`, `models_lib`, `unit_count`, `units[]` (`corner_id`
  and, for Monte Carlo, `sample_index`, `rndseed`, `process_seed`,
  `mismatch_seed` -- the values the real run derives), `monte_carlo`,
  `staged_files[]` (the staged model inputs, as in
  `environment.staged_model_inputs`), and `warnings[]` (unknown top-level
  request keys and unknown keys under `corners`; a warning only, never an
  error). On `batch`, when this host can resolve a batch configuration, the
  report also carries `job_ceiling` -- the submit path's own whole-job
  ceiling assessment, under the `environment.remote.job_ceiling` name and
  shape, including `split` / `effective_hosts` when a split mode is active
  ([#5674](https://github.com/2AMLogic/klayout-tools/issues/5674)) or when
  `remote.hosts` / `--hosts` shards the request (the bound is then the largest
  shard's, [#8011](https://github.com/2AMLogic/klayout-tools/issues/8011)); the planned job count it
  reports never redefines `hosts` (still the request's `remote.hosts`), and
  a `--format text` dry run prints a `batch plan:` line with the unit count
  and planned job count. `exclude` is a top-level request key, not a `corners` key: nested
  under `corners` it is ignored (and warned about), so the full crossed
  matrix runs.
- `--fail-on-diagnostic` — grade any corner that emitted this diagnostic
  `code` as `status: "inconclusive"` rather than `pass`/`fail` ("the solve
  did not convincingly converge", reported as a distinct claim from "the
  circuit missed its spec"), overriding the request's own
  `options.fail_on_diagnostic` when given. Repeatable. Matches on the code
  even when the recovered-stepping rule downgraded that diagnostic to
  `severity: "warning"` — which is the point. See "Grading a recovered
  diagnostic as inconclusive" below.
- `--report-out` — also write the report envelope to this path
  ([#2975](https://github.com/2AMLogic/klayout-tools/issues/2975)),
  byte-identical to `--format json` stdout. A path ending `.gz` is
  gzip-compressed with a zeroed header (identical results give identical
  bytes); anything else is plain indented JSON. A Monte Carlo campaign
  report runs to tens of MB indented but ~30x smaller gzipped, small enough
  to commit unmodified as evidence. Stdout and exit codes (0/3/4) are
  unaffected; an unwritable path exits 1 with the error envelope. `klt
  yield` and `klt signoff` accept the `.json.gz` file directly
  ([#5452](https://github.com/2AMLogic/klayout-tools/issues/5452)), so the
  compressed report is citable as manifest evidence with no decompressed
  second copy. Given together with `-o`, `--report-out` wins outright and
  no implicit `<outdir>/report.json` copy is written (see `--outdir`
  above). A path directly inside `-o` (`-o run --report-out
  run/report.json`) gets the same treatment as that implicit copy
  ([#8908](https://github.com/2AMLogic/klayout-tools/issues/8908)): a
  completed run creates `<outdir>` when missing, so a failed or interrupted
  run's envelope is saved where the caller asked instead of being lost
  behind a write error. Any other parent directory must already exist. The
  report is staged as a sibling temporary file and renamed into
  place, so the path's parent directory must be writable; a failed write
  preserves the previous file.
- `--plot` — write one self-contained, dependency-free waveform SVG per
  non-sweep signal per corner to this directory, forcing
  `options.waveforms`/`keep_artifacts` on for this run. See "Waveform
  plots" below.
- `--op-lint` — **run the per-device operating-point sanity lint instead of
  the corner sweep**, on the same request document: every MOS instance's
  off/triode region, wiring smells, and netlist hygiene. Run it first when a
  measurement misses. `--op-lint-corner` picks which corner to bias at (`all` tabulates the worst margin per corner). See
  "Operating-point lint" below.
- `--check <report.json>` (issue #5821) — **re-verify a finished report's
  netlist evidence without simulating** (no engine, network or PDK). Compares
  each `environment.netlist_closure` entry's recorded raw `sha256` against the
  file now on disk, and the recorded `environment.netlist_identity` against one
  recomputed with the writer's own normalization. Emits the shared `--check`
  payload (`schema_version`, `mode: "check"`, `report`, `status`, `checks[]`,
  `skipped[]`) plus `diagnosis`:

  | raw `sha256` | `netlist_identity` | `diagnosis` |
  |---|---|---|
  | all match | match | `intact` |
  | some mismatch | match | `cosmetic` (raw bytes moved, normalized text did not) |
  | some mismatch | mismatch | `electrical` (recorded measurements are stale) |
  | all match | mismatch | `normalization_changed` (the tool's normalization moved, not the netlist; see #5438) |
  | all match | not recorded | `intact` when the only unhashed entries are accepted on a PDK stamp (below); otherwise `indeterminate` |
  | some mismatch | not recorded | `indeterminate` (nothing to sort raw drift into cosmetic or electrical) |

  `cosmetic` is not always benign: usually it is a comment/whitespace/case
  edit, but a **repointed `.include`** also lands in this row, because
  normalization strips the include target — the identity cannot see it. The
  mismatching `netlist_closure` entry names the file that moved; check it.

  `skipped[]` lists entries that cannot be re-hashed — a host-resolved
  `{target, sha256: null}` include, a `scope: "external"`/`"absent"` entry
  (`path: null`). Any skipped entry other than a stamp-accepted one (below)
  prevents `status: "match"`. A report with `netlist_identity_error`/
  `netlist_closure_error`, no closure, or a closure file missing from the tree
  is `drifted`, never `match`. `--root` re-anchors `scope: "repo"` entries;
  otherwise they resolve from the report's own location. Exit `0` match, `3`
  drifted, `1` missing/unparseable report.

  **A PDK-root include is accepted on the report's PDK stamp** (issue #9462).
  A run that leaves an include to the executing host records no hash for it
  and no `netlist_identity` (the writer refuses a partial one), so `--check`
  could never get past `indeterminate`. An entry whose `unhashed_reason` is
  `pdk_root` — a path under the `models.pdk_root` the request forwarded — is
  accepted when the report records which PDK revision ran: the worker's own
  `environment.remote.worker_environment.pdk.stamp_sha256` (every
  `fleet[]` member under sharding, and every one must carry the same value —
  shards that ran against different PDK trees are not one revision, issue
  #9474) when the capture is `ok`, else the
  submitter's `provenance.pdk.version`, `commit` or `install`. Nothing is
  hashed. The `skipped[]` row stays, carrying `accepted_by: "pdk_stamp"` and
  a reason naming the stamp; the additive top-level `pdk_stamp` is
  `{"field", "value"}` for the stamp taken; and the identity row is
  `{"expected": null, "actual": null, "match": false, "status":
  "not_recorded"}` (`[NOT RECORDED]` in text) — a gap the diagnosis discloses,
  not drift. When every re-hashed entry matches, the verdict is then
  `status: "match"`, `intact`, exit `0`, and `note` says what it rests on. A
  variant name alone (`provenance.pdk.name` with no revision) is not a stamp.

  **A literal `$PDK_ROOT/` include is accepted on a worker stamp only** (issue
  #9468). An `env_var` entry whose `target` is `$PDK_ROOT/<relative>` or
  `${PDK_ROOT}/<relative>` — what `klt sim` records for a deck that spells the
  variable out, or for an include under the submitting host's own `$PDK_ROOT`
  that it rewrote to that form (see "PDK-root includes resolve on the
  runner") — is accepted exactly as a `pdk_root` one is (`accepted_by:
  "pdk_stamp"`, the same reason, `pdk_stamp` and `note`), but **only** on the
  worker's own stamp (`environment.remote.worker_environment.pdk.stamp_sha256`,
  or every `fleet[]` member under sharding, each with `capture: "ok"` and all
  carrying one value, issue #9474). The executing host expands `$PDK_ROOT`
  itself, so only a stamp it observed describes the tree that was read; the
  submitter's `provenance.pdk` describes a different host and never accepts
  it. With only that stamp, no stamp, or a capture that is not `ok`, the entry
  stays unjudged and the reason says no worker-observed stamp was recorded.

  `<relative>` must also stay **inside** the root: a stamp describes the tree
  under `$PDK_ROOT`, and nothing else. The path is normalized first, so a `..`
  that walks back out (`$PDK_ROOT/../x`, `$PDK_ROOT/a/../../x`,
  `$PDK_ROOT//../x`) is not accepted, nor is a `<relative>` that is the root
  itself (`$PDK_ROOT/`, `$PDK_ROOT/.`), nor a `<relative>` that contains a
  second `$` (`$PDK_ROOT/$VAR/x`) — the executing host expands that to
  anything. Any other `$VAR` target (`$HOME/...`, `$PDK_ROOTX/...`, a bare
  `$PDK_ROOT`) is never accepted. Each of those stays `indeterminate`, with
  the same reason as any other `env_var` entry.

  A `pdk_root` entry with no stamp, an `env_var` entry the rule above does not
  cover, a fleet whose workers recorded differing stamps (its `skipped[]`
  reason says they disagree; the submitter's `provenance.pdk` does not mask
  it, and this holds for a literal `$PDK_ROOT/` entry as much as a `pdk_root`
  one), or raw drift beside an accepted entry stays `indeterminate`, and an
  identity the run did not record but this tree can compute is still a
  non-match.

  `--netlist-at <index>=<path>` (issue #8865) re-hashes one closure entry at a
  file you name instead of its recorded path. Use it when the recorded path
  was a build location a clean checkout does not keep (`sim/build/...`, a
  batch working directory) and the repository committed a byte-identical
  snapshot beside the report — for a signoff manifest whose top deck is such
  an entry:

  ```sh
  klt sim --check evidence/report.json --netlist-at 0=evidence/netlist.spice
  ```

  `<index>` is the zero-based `environment.netlist_closure` index that
  `checks[].field` prints (`environment.netlist_closure[0].sha256` → `0`; the
  top deck is always entry 0). `<path>` resolves from the working directory
  (absolute paths work too). The trust model is unchanged: the report's own
  recorded `sha256` and `netlist_identity` are the only things compared
  against, and the named file feeds both — so a comment-only edit is still
  `cosmetic`, a circuit edit `electrical`, and a missing or unreadable file
  `indeterminate` naming the file it tried. Check-only and repeatable; the
  mapping always wins (the named file is hashed even when the recorded path
  still exists), closure order comes from the report rather than the flag
  order, and every entry without a mapping resolves exactly as above,
  `--root` included — a matching top deck cannot mask a changed include. A
  malformed or repeated selector, one for an index the report does not have,
  or one for an entry with no recorded `sha256` (a host-resolved include) is
  a usage error (exit `2`): with nothing recorded there is nothing to
  verify.

  `provenance.input.content_hash` stays **top-deck-only** (pinned equal to
  `environment.netlist_sha256`); the transitive `.include` set lives in
  `environment.netlist_closure`. `klt signoff --manifest` re-hashes that
  closure for a cited report and discloses drift in `citation.sim_closure`
  (issue #7860; see [`signoff.md`](signoff.md)).
- `--format` — `text` (default, a human-readable summary) or `json`.

## Engine

`ngspice -b` is invoked as a **subprocess, once per corner** — never
`libngspice`. Per the spike's "Invocation strategy": process-corner selection
needs a fresh `.lib` parse regardless, a hung engine must be killable without
taking down `klt`'s own process, and process fan-out is the whole parallelism
story for a future `max_parallel`. The JSON contract does not name the engine
in its *shape* — `request.engine` is a data field, not a code path.
`"ngspice"` is the reference path; `"xyce"` is implemented as a narrower
cross-validation oracle (below); any other value is an application error
(exit 1).

**Which ngspice binary is run (issue #2423).** The executable is resolved,
not hardcoded — first runnable candidate wins:

1. `options.ngspice_binary`, when given;
2. `$KLT_NGSPICE_BINARY`, when set;
3. `ngspice` on `$PATH`.

An explicitly-named binary (option or env var) that is not runnable is a
clear, actionable error naming which source named it — never a silent
fallback to the next source. That strictness applies on the submitting host
too, before any dispatch — an override naming a path only the runner has is
refused at submit, so name a path (or bare `PATH` name) valid on both
hosts. The runner re-resolves the override fresh from its own filesystem
and `$PATH`, so what actually executes is the runner's copy — reported back
as `environment.ngspice_binary` (alongside `engine_version`). The
submitter's own resolution is not recorded: a report is public evidence and
carries no path from the submitting machine
([#9187](https://github.com/2AMLogic/klayout-tools/issues/9187); before it
that path was kept as `environment.client_ngspice_binary`). The field is
`null` for `engine: "xyce"` (below), which this issue adds no override for.
Mirrors
`klt lvs`'s `options.netgen_binary`/`$KLT_NETGEN_BINARY`/
`environment.netgen_binary` (issue #2373). `klt sim` has no `--check`/
`--rerun` mode, so there is no drift-diff exclusion to add for this field.

**Pinning the simulator version (`engine_version`, issue #3041).** A request
may carry an optional `engine_version` string, `"MAJOR"` (e.g. `"44"`) or
`"MAJOR.MINOR"`, naming the build it requires. When set, `klt sim` compares it
with the engine it resolved and, on a mismatch, exits 1 *before simulating*
with `error.code: "engine_version_unmet"` naming required vs found. A version
that cannot be determined or parsed also fails (closed). On `local` and
`local-parallel` the engine is probed (`ngspice --version` / `Xyce -v`) up
front. `remote` and `batch` have no *submit-side* probe of the launched
instance, but the pin is not post-run-only either. `batch` first checks it
*before submitting*: the batch image pointer publishes the runner's
`ngspice_version`, and when **every** candidate image for the request's
`models.pdk`/`batch.region` carries one the pin excludes, `klt sim` refuses
with `engine_version_unmet` before any S3 write or launch (no job
provisioned, no instance started; issue #5851). The manifest is publication
metadata rather than a probe of the launched instance, so an image without
a readable `ngspice_version`, an unparseable one, or any one image that
satisfies the pin defers instead — and `remote`, which publishes no such
identity, is unchanged. Beyond that, the job command is a plain
`klt sim --backend local-parallel` on the runner, with the request
forwarded to the runner and the `engine_version` pin carried through
unchanged, so a runner whose `klt` knows the field (0.8.0 and
newer) enforces the pin there *before any corner simulates* and fails the
job with `engine_version_unmet`. The refusal surfaces through the normal
failed-job path — every unit of the job reports `batch_job_failed`, quoting
the runner's error, with `runner_code: "engine_version_unmet"` — and,
because the recovered `report.json` is an error envelope carrying no
`environment.engine_version`, the submit-side check below then also
fails closed with a top-level `engine_version_unmet`. That submit-side
comparison against the report's `environment.engine_version` stays as the
backstop: a pre-0.8.0 runner ignores the pin silently but reports no
version either, so it still fails closed after the run (never a
wrong-solver report), the default `batch.runner_version_check: enforce`
gate refuses such a version-skewed runner at submit, and everything the
pre-submit manifest check let through is still compared once the run
returns. Which of the two applies is decided by the backend that
*executes*, not the one first resolved: when a host-default off-host backend
steps back to `local` late — a single-unit run, or `options.resume`
recovering a local checkpoint — the pin is probed here up front, exactly as
`--backend local` does (issue #5500);
before that fix neither half ran and the pin passed silently.
Unset, behaviour is unchanged. The pin applies to
deck-list requests (see "Pre-composed decks") the same way — decks always run
on `ngspice`, and an off-host runner that reports no `engine_version` fails
closed — but `unsupported_analysis` does not, as decks have no `analysis`
block. On a deck list that submit-side comparison is made only where a
report was collected — a blocking run, or `--attach` on `batch`.
`--submit-only` returns its receipt and `--dry-run` its plan (listing the
deferred pin under `warnings[]`) without comparing a version neither document
carries, so a satisfiable pin no longer fails the submit after it has
launched the job ([#9181](https://github.com/2AMLogic/klayout-tools/issues/9181));
the pre-submit manifest check above still refuses both.

**Reading `the batch runner's report reported no ngspice version`
([#9700](https://github.com/2AMLogic/klayout-tools/issues/9700)).** That
top-level `engine_version_unmet` means the submit-side check had no
`environment.engine_version` to compare. This can happen when the engine
cannot report its version or when a runner refusal or crash prevents a normal
report. If recovery finds a runner error envelope, each unit's
`batch_job_failed` includes the message and exposes the envelope's
`error.code` as `runner_code` when present. Look for the envelope in the
job's `outputs/report.json` or `outputs/stderr.log`. If recovery finds no
envelope, check the exit code in the `batch_job_failed` diagnostic and read
`harness.log` under the job's S3 prefix.

On 2026-12-10, 46 shards across four requests failed within about 90 seconds
of launch ([#9649](https://github.com/2AMLogic/klayout-tools/issues/9649)).
The three inspected jobs used a `klayout-tools` 0.9.2 client against a runner
image carrying `klt` 0.10.0. They exited 87 with
`batch_runner_version_mismatch` after 9, 13 and 18 seconds, and all three
runner probes reported ngspice 47. A 0.9.2 client
reads no S3 image pointer and has no pre-submit pin check (that check first
ships in 0.10.0), so it launched every shard. A client that reads the pointer
refuses once, before any upload or launch: under the default
`runner_version_check: enforce` the `klt` skew gate runs first, then the pin
check, so a skewed client sees `batch_runner_version_mismatch` whatever its
pin says. An image whose pointer record has no readable `tools.ngspice`, and
an unreadable pointer, still defer to the runner. In a `--batch-set`, these
pointer-based gates run per member at its own submit, not in the preflight,
which stays a local check that never contacts the fleet: a refused member is
an `error` entry carrying its own `engine_version_unmet`, counted under
`refused` and `refused_codes`, with nothing uploaded for it.

**Pinning the PDK install root from the CLI (`--pdk-root`, issue #4758).**
`klt sim --pdk-root DIR request.json` behaves as if the request had
`models.pdk_root = DIR`: the flag wins over the request field, a relative `DIR`
resolves against the CWD (not the request directory), and the resolution takes
that root without the first-match-wins search, so the PDK ambiguity warning does
not fire. The pinned root shows in `provenance.pdk`. For a local ngspice
corner, klt expands `$PDK_ROOT` in the body’s include paths with the selected
install root and passes the same `PDK_ROOT` to the child process. This also
applies to a store selected by discovery. Corner requests and `--op-lint` accept the pin.
`decks`/`commands` requests, `--batch-set` and `--job-status`
refuse it. A nonexistent `DIR` fails with the usual PDK-not-found error.

**Pinning the PDK revision (`models.pdk_version`, issue #4046).** The
request's `models` block may carry an optional `models.pdk_version` string,
sibling of `models.pdk` / `models.pdk_root`, with the same value forms as
`klt pdk check --expect-version` (a hex SHA, an `open_pdks <sha>` stamp, or a
lambdapdk release; see [`pdk.md`](pdk.md) "Asserting a pin"). On `local` and
`local-parallel`, `klt sim` resolves the PDK exactly as `provenance.pdk` does
and compares the installed identity *before simulating*; a `mismatch`, an
`unknown` identity, a PDK that cannot be resolved, or a pin with neither
`models.pdk` nor `models.pdk_root` set exits 1 with
`error.code: "pdk_version_unmet"`. `remote` and `batch` reject the field with a
request error. Batch supports a separate worker stamp pin through
`models.pdk_expect.stamp_sha256` and `--require-pdk-match`.
That rejection is keyed on the backend that *executes*: when the off-host
backend is only a host default (`$KLT_SIM_BACKEND`) that a late yield steps
back to `local` — a single-unit run, or `options.resume` recovering a local
checkpoint — the pin is compared locally instead of refused (issue #5500),
so a host default cannot turn a
valid request into a refusal. An explicitly named `--backend` /
`request.backend` is still refused immediately, and a host-default run that
really does leave this host is refused before anything is submitted.
Unset, behaviour is unchanged.

**Supported analyses (issue #3041).** `analysis.kind` (and each
`analysis_steps[]` step) is a control-block analysis such as `op`, `dc`, `ac`,
`tran`, `noise`. Periodic small-signal/noise analyses — `pss`, `pnoise`,
`pac` — are **not implemented**; naming one exits 1 with
`error.code: "unsupported_analysis"` before anything runs. That code means the
capability is absent; `engine_version_unmet` means the tool is unavailable.

**Which machine ran it: `environment.engine_host` (issue #3110).** Every
report (corner and deck mode) carries `environment.engine_host`: `"local"`
or `"worker"` (`--backend remote`/`batch`). It says which machine every
`engine*` / `ngspice_binary` field describes. For a `"worker"` report,
`engine_version` is the worker's own, and `ngspice_binary` is the worker's
observed path (`environment.remote.worker_environment.simulator.selected_path`
when its `capture` is `"ok"`), or `null` when the worker did not report one
(a runner that predates #2834, the SSH `remote` backend, or a sharded run
whose members disagree). `engine_build` is the worker's too (issue
[#5566](https://github.com/2AMLogic/klayout-tools/issues/5566)) — see
"`engine_version` is the major version only" below. The submitting host's
own build probe is kept under `environment.client_engine_build` — present
only for off-host reports. Its resolved binary path is not recorded at all
([#9187](https://github.com/2AMLogic/klayout-tools/issues/9187); before it
that path was kept under `environment.client_ngspice_binary`). A local
report is unchanged apart from `engine_host: "local"`.

**`engine_version` is the major version only; `engine_build` records the
build (issue #3095).** `environment.engine_version` (e.g. `"46"`) says nothing
about how the binary was built, and two ngspice binaries of one major version
can differ in build options that change results — the observed example is FFT
linkage: one build zero-pads `fft` input to the next power of two, an
FFTW-linked build does not, so bin spacing and every value read from a fixed
bin differ. The `local` and `batch` backends can run different builds. So for
`engine: "ngspice"` the report also carries `environment.engine_build`,
probed once per sweep (not per corner) from the resolved binary:
`{version_banner, binary_sha256, probe, reason}`. `version_banner` is the
`<ngspice_binary> --version` output, control characters replaced and clipped
to 2000 characters (the worker capture's cap). A failed or timed-out probe
(10 s) never changes `status` or the exit code: `version_banner` is `null`,
`probe` is `"timeout"` or `"error"`, and `reason` says why. `engine_build` is
`null` for `engine: "xyce"`. Additive; `engine_version` and `ngspice_binary`
are unchanged.

**On an off-host report `engine_build` describes the worker** (issue
[#5566](https://github.com/2AMLogic/klayout-tools/issues/5566)), under the
same `engine_host` contract as `ngspice_binary`: `version_banner` is
`environment.remote.worker_environment.simulator.version_banner` when that
capture's `capture` is `"ok"` (a sharded run reports one only when every
member captured the same banner). A batch worker also hashes the executable it
selected. `binary_sha256` contains its lowercase SHA-256 when every member
captured the same valid digest. Older captures, missing hashes and mixed
digests yield `null`. When every member reports the same usable banner but two
observed hashes differ, `probe` is `"disagreement"` and `reason` names the
hash mismatch. With no usable worker banner, `version_banner` is
`null` and `probe`/`reason` say why (`"absent"` for a runner that predates
#2834 or the SSH `remote` backend, the worker's own `version_probe` code for
a probe that failed there, `"disagreement"` for sharded members that do not
agree, and `"error"` with every member's code named in `reason` when sharded
members each failed the probe for *different* reasons, issue
[#6260](https://github.com/2AMLogic/klayout-tools/issues/6260)) — never the
submitter's banner. `"absent"` therefore always means no worker probe code was
reported at all. The submitting host's probe is kept
verbatim under `environment.client_engine_build`, with the same four keys and
present only on off-host reports. `worker_environment.engine_build_comparison`
(below) compares the two for you: its `status` compares the banners, and when
both sides carry a valid `binary_sha256` it also carries `digest` — the same
binary or not, which a banner cannot say. A `local` report is unchanged: there
`engine_build` is the local probe and there is no `client_engine_build`.
Deck-list (`decks[]`) reports carry neither field.

#### Numeric reproducibility across hosts

A matching ngspice major version, version banner, and PDK snapshot do not
guarantee a fixed number of matching digits in `.meas` results. Even with
the same request and model inputs, different builds, linked numerical
libraries, and host floating-point behavior can change the values. Use the
batch worker's binary hash to identify its executable. Set absolute or
relative comparison tolerances appropriate to the measurement and the
circuit's requirements.

**ngspice's working directory, and `.spiceinit` compatibility mode (issue
#2520).** Every `ngspice`/`Xyce` subprocess this command spawns — per
corner, and for the two-pass fail-fast probe's own calibration slice — now
runs with `cwd` set to that run's own artifact directory (`corner_dir` under
`--outdir` when `options.keep_artifacts` is set, otherwise a private
`klt-sim-*` scratch directory that is removed once the corner finishes),
never the directory `klt sim` itself was invoked from. This matters because
ngspice reads a `.spiceinit` init file from its **current working
directory** (falling back to `$HOME`) before touching the corner's own deck
— the file where a compatibility mode such as `set ngbehavior=hsa` (needed
for vendor model decks written in HSPICE style) is set. Before this issue,
whether that mode was active depended on which directory happened to invoke
`klt`, and on whatever `$HOME/.spiceinit` (if any) existed on that host —
unreproducible, and invisible in the request document itself.

`options.ngspice_init` (array of strings, default unset) makes that mode a
property of the *request*: each string is written as one line of a
`.spiceinit` file inside the corner's own artifact directory before ngspice
runs, so `cwd=` now guarantees it is actually read.

```json
{ "options": { "ngspice_init": ["set ngbehavior=hsa"] } }
```

A batch worker runs with its own home directory. Declare any compatibility
mode your model library requires in `options.ngspice_init` so the worker
receives the same setting as the local run. When ngspice aborts during model
selection and the request has no init lines, local, remote, and batch reports
include `ngspice_model_selection_init_hint`. Corner mode puts the warning in
the report diagnostics. Raw-deck mode puts it in the affected unit's
`diagnostics` beside the original engine error. Check the model library's requirements
and compare the recorded init settings before retrying.

Unset (the default) writes no `.spiceinit` at all — behaviour is unchanged
from before this issue, modulo the `cwd=` fix itself (which only matters if
the invoking directory or `$HOME` happened to carry a `.spiceinit` of its
own). ngspice-only: the `xyce` engine has no equivalent init-file lookup, so
`options.ngspice_init` is accepted but has no effect when `engine: "xyce"`.

The option applies to **deck-list requests** too (see "Pre-composed decks"):
each unit's own directory gets the same `.spiceinit` before `ngspice -b`
runs there, on every backend — an off-host job forwards the option in its
worker request. A unit that itself stages a deck, input, or include named
`.spiceinit` while the option is set is rejected by name rather than
silently dropping one side. Note the file ngspice reads from its working
directory *replaces* `$HOME/.spiceinit` — ngspice does not merge the two —
so the requested lines must be complete, not mode-only additions to
whatever the host's own init file sets.

**What was in effect is recorded (issue
[#5648](https://github.com/2AMLogic/klayout-tools/issues/5648)).** A run-directory
`.spiceinit` *replaces* `$HOME/.spiceinit` rather than merging with it, and
klt also writes one on requests that declared nothing whenever it pins the
thread count (`options.threads_per_worker`, or `local-parallel` with more than
one worker and unit) — so the same request can read the host's ambient init on
`--backend local` and ignore it on `--backend local-parallel`. The report's
`environment.ngspice_init` is `{source, lines, sha256}` (`null` for xyce);
`source` is `"request"`, `"thread_pin"`, `"home"`, `"none"`, or `"runner"` for
`remote`/`batch` (resolved by the worker). The digest identifies the effective init file's bytes. Batch corner reports
with explicit `options.ngspice_init` emit the warning
`batch_ngspice_init_unverified`. Each entry in its `jobs` array identifies a
`job_id` and the zero-based `fleet_index` when sharded. A `request_identity`
of `digest_reported` means the worker reported the requested lines and their
digest. Missing, malformed or different evidence yields `unverified`.
The simulator's application of the file remains unverified for every job.
The observed worker values remain in `worker_environment.ngspice_init`.

Two stderr warnings (stdout JSON unaffected, silent when no
`$HOME/.spiceinit` exists): the run **inherits** an ambient `$HOME/.spiceinit`
(declare `options.ngspice_init` to make the request self-contained), or klt's
own `.spiceinit` **replaced** it rather than merging. Each names the file as
`~/.spiceinit`, never by its expanded path
([#8975](https://github.com/2AMLogic/klayout-tools/issues/8975)). A deck list
emits the **replaced** warning once on the executing host when klt generates
an init for a pending deck, whether from a thread pin or declared lines.
A fully resumed deck run is silent
([#9950](https://github.com/2AMLogic/klayout-tools/issues/9950)).

### Transient noise coverage (ngspice, [#2985](https://github.com/2AMLogic/klayout-tools/issues/2985))

On the **ngspice** engine a transient (`analysis.kind: "tran"`, or a `tran`
step of `analysis_steps[]`) contains **only the noise of explicit independent
sources** (`trnoise()` / `trrandom()` on `V*`/`I*` sources). ngspice generates
no device noise (BJT/HBT shot, terminal-resistance thermal, flicker; MOSFET
channel noise) and no resistor thermal noise during `.tran`, and there is no
periodic steady-state / periodic-noise analysis to fall back on (`pss` is a
compile-time experimental option, absent from typical builds). The only
intrinsic-noise analysis is the small-signal `.noise` / `.sp` family, which is
valid about one DC operating point — not for time-varying, switched or pumped
circuits. A transient-noise figure is therefore only as complete as the
sources the deck injects. This is an upstream engine limit; `klt sim` can only
disclose it.

Evidence (ngspice-46, `ngspice -b`; a BJT with `rb`/`kf` set plus two
resistors): `.tran` reports peak-to-peak 0 on every node and bit-identical
runs under different `setseed` values, while `.noise` on the same bias point
reports `onoise_total = 1.28e-02` V rms over 250 MHz – 500 GHz.

When the request runs a transient and the netlist (or its scanned `.include`
closure, including `.subckt` bodies) *declares* at least one
`trnoise`/`trrandom` source, `environment.transient_noise` is added:

```json
{"engine": "ngspice",
 "sources": [{"name": "vn", "kind": "trnoise"}],
 "intrinsic_device_noise": false,
 "intrinsic_resistor_noise": false,
 "reproducibility_note": "..."}
```

Names are lower-cased and sorted; "declared" is lexical (all-zero amplitudes
are still reported). If part of the closure could not be scanned,
`sources_not_scanned` lists it (never an error). Requests with no such source,
or with no transient, keep `environment` unchanged. Not claimed: the Xyce
engine's behaviour has not been verified for this finding, so the field is
never emitted for `engine: "xyce"`. See also "Monte Carlo sampling" below,
whose `unseeded_sources` disclosure scans the same sources.

The block always carries `reproducibility_note` (issue #5772) — on runs with
**no** `monte_carlo` block too, where the MC-scoped `unseeded_sources_note`
never reaches (that one is emitted only inside `environment.monte_carlo`,
with its stderr warning, and both are unchanged). The note is keyed on the
kinds actually found and states the measured replayability of each:
`trnoise` is not replayable through any known seeding route (see the #3957
section below); `trrandom` is replayable via a `.control` `setseed` command,
pinned when the request declares `options.transient_noise_seed` (same
section) and unpinned otherwise. A mixed netlist with a declared seed says
both — the seed never makes a `trnoise` stream reproducible. When the
request declares the seed, the block also echoes it as `seed`.

#### How a per-unit seed reaches a transient-noise stream (measured, [#3957](https://github.com/2AMLogic/klayout-tools/issues/3957))

**`trnoise` is not replayable through any of ngspice-42's seeding routes.**
Measured 2026-10-20 on a local `ngspice-42` with `ngspice -b` (deck:
`V1 n 0 dc 0 trnoise(1m 1u 0 0)` + `R1 n 0 1k`, `.tran 1u 200u`,
`.meas tran rm RMS v(n)`; each variant run twice with seed 1 and once with
seed 2):

| Seeding route | seed=1 run A | seed=1 run B | seed=2 |
| --- | --- | --- | --- |
| `.spiceinit` containing `setseed N` | 7.70e-04 | 8.63e-04 | 8.21e-04 |
| `setseed N` first in `.control` | 8.33e-04 | 9.26e-04 | 8.15e-04 |
| `.options seed=N` | 8.37e-04 | 8.28e-04 | 8.59e-04 |

The same seed gave a different RMS in every route. **Caveat: n=1 pair per
route, one ngspice build.** Measured 2026-11-15 on ngspice-47 (issue #5772):
the `.options seed=` and `.spiceinit` routes still do not pin `trnoise`
(three runs at a fixed `.options seed=42` gave three different point
samples), and a `rndseed` control command does not exist in ngspice-47 —
the real command name is `setseed`. So klt cannot promise independent,
replayable per-seed streams for `trnoise`, and deck-list requests have no
`seed` field: a seed written into a deck is just deck bytes (it keys
`--resume`, see "Resuming a deck run"), not a statement that the stream
replays. What the per-unit `rndseed` of Monte Carlo corner mode *does* cover
is `agauss`/`gauss`/`random()` sampling only (see "Monte Carlo sampling").

**`trrandom` IS replayable on ngspice-47 — but only via `setseed` first in
`.control`.** Measured 2026-11-15 (issue #5772; deck `V1 n 0 dc 0
trrandom(2 1u 0 1)` + `R1 n 0 1k`, `tran 1u 200u`, `.meas tran rm RMS v(n)`;
same host, ngspice-47):

| Route | `trnoise` (RMS V) | `trrandom` (RMS V) |
| --- | --- | --- |
| `setseed 1` first in `.control` (×3) | redraws (7.9e-04 … 8.3e-04) | **1.02848** every run |
| `setseed 2` first in `.control` (×2) | redraws | **0.950224** every run |
| `setseed 3` first in `.control` | — | 1.05017 |
| same `setseed` via `.spiceinit` | redraws | redraws |
| `set rndseed=42` (the variable) | redraws | redraws |

`setseed` delivered through `options.ngspice_init` (which lands in the
corner's `.spiceinit`) does **not** pin either kind — `.spiceinit` is
sourced before the deck is parsed, too early for the generator. `set rndseed`
(the variable) is accepted and pins nothing. Placement is what matters, and
it is the one thing a request can now control:

**`options.transient_noise_seed`** (issue #5772, integer from 1 through
2147483647 inclusive; `engine:
"ngspice"` only, refused for `"xyce"`): emits `setseed N` as the **first**
command of every corner deck's `.control` block — ahead of the
`alterparam`/`reset` prefix, the `save` card and every supply `alter`
(measured 2026-11-16, ngspice-47, through a real `klt sim` run: the seed
replays bit-identically across those prefix commands — RMS `1.02848` at
`setseed 1` twice, `0.950224` at `setseed 2`, distinct per seed). It is
echoed as `environment.transient_noise.seed`, and the block's
`reproducibility_note` states the scope honestly: this pins **`trrandom`
only** — it does **not** make `trnoise` reproducible (no known route does).
Two further scope limits (issue #7709). **The seed is issued once per
deck** — a single `setseed N` at the top of the one `.control` block a
corner deck composes — so a scalar request's single `run` after it is
pinned exactly, while every step of an `analysis_steps[]` sequence (all of
whose analyses live in that same block) draws from a stream the earlier
steps advanced. A whole-deck replay stays deterministic (same deck plus
same seed replays the same sequence), but editing or reordering an earlier
step can change a later step's noise at an unchanged seed. That per-analysis
advance was reported by a downstream measurement on ngspice-47/KLU (issue
#5772, comment 7057544497, `klt 0.9.3.dev2575+g6bd18bbc8637`, 2026-11-21),
then re-measured 2026-11-24 on ngspice-46 and ngspice-47 (issue #7709):
two analyses in one process measured RMS `0.229011` V then `0.144450` V
even with the same seed re-issued before the second `run`, and fresh
processes reproduce that pair — one run per process is the safe unit
boundary (presumably ngspice's generator state is per-process and is not
reset at analysis start; not traced into ngspice's sources). **And a
request carrying `decks` composes no `.control` block** — decks are
transported verbatim — so `options.transient_noise_seed` is ignored there,
not refused, exactly like the other corner-only `options.*`
(`ngspice_options`, `nodeset`, `initial_conditions`, ...); only the
corner-only CLI *flags* are refused in that path. Measured 2026-11-24
(issue #7709): two deck-list requests with different request-level seeds
ran byte-identical decks — the deck's own bytes, never the request option,
govern there.
Off-host backends re-read the option from the forwarded request document,
and the collected report is checked: a runner that predates the field and
silently dropped it fails the run by name rather than returning unpinned
noise under a seed echo. When a Monte Carlo block is also declared, its
`.options seed=` (file scope, evaluated during deck parse) keeps governing
mismatch sampling; the later `.control` `setseed` governs the
transient-noise stream. Not measured: the batch fleet's ngspice build.

### Measurement output precision (`measureprec` / `numdgt`)

ngspice prints a measurement with a fixed number of digits, and `klt sim`
reports exactly the token ngspice printed (the parser converts the whole
matched token with `float()`; it never truncates). The digit count is a
property of ngspice's **output formatting**, not of solver accuracy, and it is
controlled by two *different* settings that `options.ngspice_init` can set
(each line lands in the corner's `.spiceinit`):

| Setting | Governs | Reaches |
|---|---|---|
| `set measureprec=N` | digits ngspice prints for `.meas` results (`%.*e`: N counts digits **after the decimal point** of the mantissa, not total significant figures) | `measurements[].spice` cards |
| `set numdgt=N` | digits of a `print`ed scalar | `measurements[].expr` entries (the `let`/`print` pairs) |

Consequences:

- `.options numdgt=N` in a netlist does **not** establish `.meas` precision;
  `numdgt` and `measureprec` are separate. Set both when a request mixes
  `spice` and `expr` measurements.
- Neither setting makes the solver more accurate. They only stop ngspice from
  rounding a value it already holds. Solver tolerance (`reltol`, `abstol`,
  ...) is a separate matter.
- A derived `expr` reads the engine's stored vector, not the rounded text
  printed for an earlier `expr`: with default digits `vout` prints as
  `0.6666778`, yet `(vout - 0.6666778) * 1e9` evaluates to `-22.59...`, not `0`.
  That holds for `expr` results only. A `.meas` card declared inside an
  `analysis_steps[]` step is capped at seven significant digits both as
  reported and as read through `<step>.<name>`; see
  [Step-scoped `.meas` cards](#step-scoped-meas-cards-analysis_steps) below.
- Defaults are unchanged: with no `ngspice_init`, formatting is whatever the
  installed ngspice defaults to.
- For a bounded transient interval, use [windowed transient expression reductions](#windowed-transient-expression-reductions).
- `expr` reduces a vector analysis to a **scalar** (`vecmax()`, `mean()`,
  `<expr>[0]`, ...); it is not a point-interpolation facility. To read a
  transient value at a time, use a `.meas ... FIND ... AT=` card; to use a
  value sampled at a time as a crossing threshold, use the sampled-offset
  `crossings.level` (`{"sample_at": ..., "offset": ...}`).

Tested recipe (PDK-free; exact value `2000.1 / 3000.1 = 0.6666777774074197`).
`divider.spice`:

```
Vin in 0 DC 1
R1 in out 1k
R2 out 0 2.0001k
C1 out 0 1f
```

Transient `.meas` (separate request from the OP one, since a corner runs one
analysis):

```json
{
  "netlist": "divider.spice",
  "analysis": { "kind": "tran", "args": "1n 10n" },
  "measurements": [
    { "name": "vout", "spice": ".meas tran vout FIND v(out) AT=5n", "unit": "V" }
  ],
  "options": { "ngspice_init": ["set measureprec=12", "set numdgt=12"] }
}
```

Operating-point scalar:

```json
{
  "netlist": "divider.spice",
  "analysis": { "kind": "op", "args": "" },
  "measurements": [ { "name": "vout", "expr": "v(out)", "unit": "V" } ],
  "options": { "ngspice_init": ["set numdgt=12"] }
}
```

**Verified behaviour, by ngspice version.** Digits observed in the raw log
(`keep_artifacts`), isolated `HOME`, `NGSPICE_MEAS_PRECISION` unset:

| ngspice | `.meas` default | `.meas` + `measureprec=12` | `expr` default | `expr` + `numdgt=12` |
|---|---|---|---|---|
| 42 | `6.666778e-01` | `6.666778e-01` (**ignored**) | `6.666778e-01` | `6.666777774074e-01` |
| 46 | `6.66678e-01` (5 decimals) | `6.666777774074e-01` (**honoured**, 12 decimals) | `6.666778e-01` | `6.666777774074e-01` |

Both rows were measured live (ngspice 42 from `/usr/bin/ngspice`, ngspice 46
from `~/.local/bin/ngspice`, each via `klt sim`'s `run_sim` with
`backend="local"` and the two requests above, varying only
`options.ngspice_init`). On 46, `numdgt=12` alone leaves a `.meas` value at
`6.66678e-01` and `measureprec=12` alone leaves an `expr` value at
`6.666778e-01`; the JSON `value` is the parsed raw token in every case
(46 `.meas` + `measureprec=12`: `0.6666777774074`; 46 `expr` +
`numdgt=12`: `0.6666777774074`). The 46 row was reproduced independently
with ngspice 46 built from the upstream `ngspice-46.tar.gz` (sha256
`a0d1699a…4d64c19b`) and selected via `$KLT_NGSPICE_BINARY`, running the CLI
(`klt sim <request> --backend local --format json`) with identical tokens
and JSON values. Note that 46's `.meas` default is 5 decimals, one fewer than
42's 6.

On ngspice 42, `measureprec`, `measure_precision` and the
`NGSPICE_MEAS_PRECISION` environment variable were all tried and none changed
a `.meas` result (neither as a `.meas` card nor as a `meas` command), and
`numdgt` does not either; so on 42 a `.meas` value is capped at 6 decimals
of mantissa (7 significant figures). On such an engine, declare the quantity
as an `expr` (with `numdgt`) when more digits are needed, for any form that
`expr` can reduce to a scalar. The regression suite
(`tests/test_sim.py`, "Measurement output precision") selects its `.meas`
assertion from the `--version` banner of the binary `klt sim` will run
(resolved like the runner: `$KLT_NGSPICE_BINARY`, then `ngspice` on `PATH`),
never from what it printed: on 46 or later it requires 12 emitted decimals
and agreement with the analytic value within `1e-10` (`rel=0`); on older
engines a separate test pins that the value is identical to a measured
default run. Set `KLT_NGSPICE_BINARY` to a 46 build to run the strict case
on a host whose `PATH` ngspice is older. The report does not record the
requested or effective formatting digits (no precision field); that is
deliberately deferred, since requested settings do not prove the effective
ones for arbitrary netlists or ambient init files.

#### Step-scoped `.meas` cards (`analysis_steps[]`)

A `.meas` card declared inside an `analysis_steps[]` step runs as ngspice's
control-scope `meas` command. That command prints its result line at
`measureprec` digits, but it stores the result as a vector by first formatting
it with C `%e` -- six decimals, seven significant digits -- and `klt sim`
reports that stored vector. A `<step>.<name>` reference in a derived `expr`
reads the same vector. So inside a step a card is capped at seven significant
digits, both as reported and as read, whatever `measureprec`, `numdgt` or
`NGSPICE_MEAS_PRECISION` is set to. The scalar `analysis` form is not affected:
it reports the printed line. The report stays self-consistent -- a derived
figure equals what the reported values give -- but it carries the card's
rounding, up to `5e-7` of the card's value.

Verified live on ngspice 42 and 47 with the divider above, `tran 1n 100n` and
the card `.meas tran vavg AVG v(out) FROM=50n TO=100n`, isolated `HOME`:

| Where the card runs | `measureprec=12` | Result line in the log | Reported value |
|---|---|---|---|
| scalar `analysis` | honoured on 47 | `6.666777774074e-01` | `0.6666777774074` |
| `analysis_steps[]` step | honoured on 47 | `6.666777774074e-01` | `0.6666778` |

On 42, which ignores `measureprec`, the line is `6.666778e-01` and both forms
report `0.6666778`. Beside the card in the same step, `{"name": "vmean",
"expr": "mean(v(out))"}` with `numdgt=12` reports `0.6666777774074`, and a
derived `wave.vavg - wave.vmean` reports `2.26e-08` where the exact difference
is `0`: the card's rounding, read back through its stored vector. Widening only
the reported card value would not fix that -- it would leave the derived figure
disagreeing with the reported values -- so the values are kept as they are.

When a step result needs more than seven significant digits:

- Declare it as a step-scoped `expr` with `numdgt` whenever the quantity is an
  expression over the step's own sweep (`mean(v(out))`, `vecmax(v(out))`,
  `vecmin(v(out))`, ...): its vector is the solver's double. These are not
  the card reductions under another name: `mean()` is the unweighted mean of
  the saved points, where a card's `AVG` is time-weighted.
- A card-only form (a `FROM`/`TO` window, `FIND ... AT=`, `WHEN`,
  `TRIG`/`TARG`) at more digits needs the scalar `analysis` form, which
  reports the line: run that measurement as its own request with
  `measureprec`. A scalar [`windowed`](#windowed-transient-expression-reductions)
  reduction also expands to a `.meas` card and is refused inside a step.
- Build a derived figure that has to resolve a small difference from `expr`
  results, not from cards.

## Xyce engine

`engine: "xyce"` runs the same corner matrix through Sandia's
[Xyce](https://xyce.sandia.gov/) — a from-scratch SPICE implementation, not
a SPICE 3f5 derivative — as an independent cross-validation oracle for the
ngspice results (issue #2016, pairing #5 of oracle-tracking #2007). Same
subprocess-per-corner model, same response contract
(`environment.engine`/`engine_version` record which engine ran), a
deliberately narrower support surface; everything below that `xyce` does
not yet implement is refused **before any corner runs** with an error
naming what *is* supported:

- **Analyses**: `dc`, `op`, and `tran`. (`ac`/`sp` are ngspice-only for
  now.) There is no `.measure op` in Xyce either — the same
  `measurements[]` constraint as ngspice applies.
- **Corners**: `process` (`.lib` sections — note Xyce requires a *named*
  `.endl <section>` in the library file where ngspice accepts a bare
  `.endl`) and `temperature`. **`corners.supply_v`, `corners.params` and `corners.options` are refused**: Xyce has
  no netlist equivalent of ngspice's `alter`/`alterparam`, so per-corner
  supply rails and parameter rows cannot be patched into the deck — keep
  them hardcoded in the netlist body.
- **Backends**: `local` and `local-parallel` only; `remote`/`batch` pin
  the ngspice toolchain and are refused for this engine.
- **Refused**: `monte_carlo` (no seed wiring),
  `options.fail_fast_probe` (reads ngspice's rawfile stream),
  `options.osdi_preload` (`pre_osdi` is an ngspice control command; Xyce
  loads Verilog-A as its own plugins — see "OSDI (Verilog-A) model
  preload"), `measurements[].expr` (`let`/`print` are ngspice control
  commands with no Xyce `.control` block to carry them — see "Measurements
  that are not `.meas` cards"), and `analysis_steps[]` (the ordered
  sequence is `alter`/analysis/`let` commands in an ngspice `.control`
  block, and no equivalent ordered-analysis contract is implemented for
  Xyce — see "Several solves per corner" below).

Two syntax divergences the deck generator handles for you (both verified
against Xyce 7.10.0; the full list with the measured ngspice-vs-Xyce
agreement lives in `docs/design/xyce-oracle.md`): Xyce has no `.control`
block, and `.temp` is a silent no-op in Xyce — the generated deck writes
`.options device temp=<T>` instead, so temperature corners behave
identically to ngspice's. The `Xyce` binary itself is an external,
PATH-discovered dependency (`scripts/install-xyce.sh` installs the pinned
build); a missing binary folds into per-corner `status: "error"`
diagnostics ("could not launch Xyce"), exactly like a missing ngspice.

## Execution backends

`request.backend` (overridable with `--backend`) selects how the expanded
corner matrix is run. Corners share nothing — each is a pure function of
netlist + models + corner — so every backend produces the **same report
JSON, in the same corner order**, for the same request; the backend only
changes how fast (and where) the sweep runs. An unsupported name is an
application error (exit 1), exactly like an unsupported `engine`.

Every backend also accepts **deck-list requests** (a request with a `decks`
list — pre-composed caller-owned decks transported, not re-composed; see
"Pre-composed decks" below), with the same backend semantics.

**Host default — `$KLT_SIM_BACKEND`.** Precedence is `--backend` >
`request.backend` > `$KLT_SIM_BACKEND` > `local`. A fleet host that must not
run SPICE grids itself sets it in its daemon environment (2am#1004: the AWS
dispatch workers run with `KLT_SIM_BACKEND=batch`), so every sweep's grid
goes to the batch fleet with no per-repo request edit. It is a *preference*:
when it names an off-host backend (`batch`/`remote`) it steps back to `local`
for a single-unit run (one corner, or a `decks[]` list of one deck, does not
repay a Spot boot) or an `engine: "xyce"` request (the off-host toolchain
pins ngspice). For a corner grid, `--resume` or `options.resume` adds
these rules. A `remote` host default always steps back to `local`. A `batch`
host default uses `local` to recover a lone `checkpoint.json`. Retained batch
state keeps a compatible request on the fleet even with one unit outstanding
([#8915](https://github.com/2AMLogic/klayout-tools/issues/8915)). With
nothing to recover, a `batch` host default dispatches the first run just as
it would without `--resume`
([#8949](https://github.com/2AMLogic/klayout-tools/issues/8949); see
"Recovering from the same output directory" below). A deck list does not
follow those corner-grid rules: a one-deck list steps back to `local` like
any single unit, and a list of more than one deck keeps the off-host default
regardless of `options.resume` — on `batch` a resume is supported, and on
`remote` it is refused outright (an error, not a step-back). See "Resuming a
deck run" below for the supported backends and per-unit recovery. An
explicit flag or
request field is never overridden —
pass `--backend local` to keep a multi-corner run on the host on purpose.

`$KLT_SIM_BACKEND` was introduced in `klt` **0.7.0** (the first tag that
reads it). An older client never reads the variable, so `KLT_SIM_BACKEND=batch`
with, say, `uvx --from klayout-tools==0.5.0 klt sim` silently runs every corner
on the local host. No change in this repository can make an old client fail
closed; the guard belongs in the worker spec (pin the `klt` version the host
exposes). Audit a run with `environment.backend` (below): a `local` run whose
`requested` is `batch` and `source` is `env` stepped aside by design; a report
from an old client has no `environment.backend` at all.

**Resolved backend (`environment.backend`, issue #2977).** Every report
records which backend ran and where the choice came from:

```json
"backend": { "resolved": "local", "source": "env", "requested": "batch" }
```

`source` is `flag` (`--backend`), `request` (`request.backend`), `env`
(`$KLT_SIM_BACKEND`) or `default`. `requested` is the value that source named;
`resolved` is what ran, and differs from `requested` only when a host default
stepped aside to `local` (see above). Additive; no `schema_version` bump.

| `backend`        | Behaviour                                                                                                          |
| ----------------- | ------------------------------------------------------------------------------------------------------------------- |
| `local` (default) | Runs corners sequentially, one `ngspice -b` subprocess at a time, in-process.                                       |
| `local-parallel`  | Fans the same expanded corner list across a bounded local worker pool (`concurrent.futures`) — same report, same corner order, just concurrent. |
| `remote`           | Provisions one right-sized EC2 instance and runs the *same* `local-parallel` worker-pool code on it over SSH/SCP instead of the caller's own cores (Epic #253 Phase 2). See "Remote backend" below. |
| `batch`            | Submits the *same* `local-parallel` invocation to 2am's EDA batch fleet as an S3 job contract — no `RunInstances` authority, no SSH key, diversified Spot capacity acquired by 2am's own launch script ([#2080](https://github.com/2AMLogic/klayout-tools/issues/2080)). See "Batch backend" below. |

**`local-parallel` worker count.** `options.max_workers` (overridable with
`--max-workers`) bounds the pool size. When omitted, it defaults to a
conservative estimate: `os.cpu_count() // 8`, floored to at least `1` — each
`ngspice -b` process is itself internally multi-threaded (matrix
solve/BLAS), so naive one-worker-per-corner oversubscribes a small box
immediately. A non-positive or non-integer `max_workers` is an application
error (exit 1). A `batch` job without a staged `max_workers` runs
`--max-workers "$EDA_PHYSICAL_CORES"` (eight on a 16-vCPU instance).

**Memory cap: `options.mem_per_worker_mb`** ([#8348](https://github.com/2AMLogic/klayout-tools/issues/8348)).
The pool is sized from cores alone, so a deck that peaks near 5 GB per
`ngspice -b` can run eight-wide on a 32 GiB instance and be OOM-killed. Declare
the per-worker footprint (MiB, positive number; for example one unit's
`peak_rss_bytes`) and the host that runs the pool lowers it to
`max(1, min(pool, floor((available - 2 GiB) / mem_per_worker)))`. Available
memory is `MemAvailable` (fallback `MemTotal`) from `/proc/meminfo`; the
2 GiB headroom covers the kernel, the `klt` process, page cache and
overshoot past a measured peak. `hosts > 1` on `local-parallel` divides the
fit among its concurrent pools. The cap applies after `KLT_SIM_MAX_WORKERS`,
to an explicit `max_workers` and the CPU default alike, and only ever lowers
the pool; when it does, one stderr notice names both widths, the option and
the memory figure. An unreadable `/proc/meminfo` (non-Linux) leaves the pool
unchanged with one notice. Unset, nothing changes: klt invents no default
footprint. `remote`/`batch` forward the option unevaluated, so the job
instance applies it to its own memory.

The option applies to **deck-list requests** too (see "Pre-composed decks",
[#8373](https://github.com/2AMLogic/klayout-tools/issues/8373)): the list's
`local-parallel` pool is lowered the same way, a deck report carries the same
`environment` fields, and an off-host job forwards the option in its worker
request beside `options.max_workers`. An invalid value is refused before any
upload or launch, on every backend.

**Batch: pre-submit instance-memory assessment** ([#8457](https://github.com/2AMLogic/klayout-tools/issues/8457)).
On `batch` the option also runs a check *before any S3 write*, because a
footprint no fleet instance can hold would otherwise only surface after
upload and launch, as an `engine_killed`. klt asks the fleet which instance
types a launch would be admitted to request (2am's read-only
`batch-fleet-provision.sh admission`, [2am#9011](https://github.com/2AMLogic/2am/issues/9011)),
looks each admitted type's installed memory up with one `aws ec2
describe-instance-types` call, and compares both with the declared demand:

> demand = `options.max_workers` × `options.mem_per_worker_mb`

The pool is the request's own `max_workers` (a `--max-workers` override
included, on every path: a `--batch-set` preflight assesses the same pool its
submit stages), nothing else: on `batch` the
worker resolves the pool on the instance (`$EDA_PHYSICAL_CORES`, then the
memory cap above), so an over-wide pool is a slowdown, not a kill -- only a
footprint no instance holds at *any* width is doomed. With `max_workers`
unset, one worker is assessed and `pool_basis` says so (a lower bound).
"Fits" means the type's *installed* memory (`basis: "installed_memory"`)
does not rule the demand out: no 2 GiB headroom, no post-boot measurement
(that stays the worker's cap), and no message promises the job will run.
There is no static instance-memory table anywhere on the batch path.

The policy is the time ceiling's, `batch.job_ceiling_check`: a demand that
exceeds **every** admitted type is refused before any S3 write under
`"enforce"` (`error.code: "batch_instance_memory_exceeded"`) and submitted
with a `klt sim: warning:` under `"warn"` and `"split"` alike (splitting
units cannot change an instance's memory). A demand that fits some types
but not others is a warning in every mode -- the fleet may hand the job an
undersized instance -- and never a refusal. A demand that fits every type
draws no message. The refusal is made at the **declared** width, and the
message says which case it is: when even one worker exceeds every admitted
type, the job would be OOM-killed at any pool width; when one worker fits but
the declared `max_workers` × footprint does not, the message names that
requested pool and notes the instance may run a narrower one (the memory cap
above), so lower `options.max_workers` to make the requested width fit. The result rides `environment.remote.job_ceiling` as a
nested `instance_memory` object (field table under "Three budgets, and the
fleet's whole-job ceiling").

Every read fails open: a capacity-refused preview (`launch` says so
itself), an unreadable inventory, a document that is not the contract or a
failed EC2 lookup records `assessed: false` with a short `reason`, prints
one `klt sim: notice:` and submits. The admitted set is the one **at query
time**: nothing is reserved, and `launch` re-runs admission against a fresh
read. Without `options.mem_per_worker_mb` nothing is asked of the fleet and
the report has no `instance_memory` key.

**Reported pool.** A report's `environment.max_workers` (corner or deck list)
is the pool width after every clamp (`1` on `local`); with the option it adds
`mem_per_worker_mb` and `memory_cap` (`{"workers", "available_bytes"}`, absent
when memory was unreadable). Off-host, the worker's own report carries it.
`environment.remote.concurrency` is jobs per instance
(`$EDA_JOB_CONCURRENCY`), not pool width.

**Memory-kill classification** ([#8357](https://github.com/2AMLogic/klayout-tools/issues/8357)).
When a unit is killed by `SIGKILL`, its `engine_killed` diagnostic names the
evidence rather than guessing, and the corner record gains `memory_kill`.
Two bases, first match wins. `kernel_oom_counter` (**reported**): the host's
own cgroup `oom_kill` counter (v2 `memory.events`, fallback v1
`memory.oom_control`) rose between the samples taken either side of the run.
Both samples are read from the same counter file -- the nearest readable one
when the run starts; if that file is unreadable at the second sample, no
delta is taken (never against an ancestor's larger, descendant-inclusive
count) and the next basis applies.
The counter is host/cgroup-wide, so under a pool the message says an OOM kill
occurred on this host/cgroup during the run, never that it was this unit.
`declared_footprint_exceeds_host` (**probable**, inferred): no kernel
evidence, but `workers x mem_per_worker_mb` exceeds the host's `MemAvailable`
(fallback `MemTotal`). It needs the option -- klt invents no footprint -- and
by the cap's construction it is reachable only when the cap's floor engaged
(one declared worker larger than the host) or the cap was not applied. Any
other `SIGKILL` keeps the generic cause list, and any other signal
(`SIGSEGV`) is never a memory kill; every `engine_killed` message still names
the pool width and host memory. Neither basis names a victim unit or an RSS:
under a pool `RUSAGE_CHILDREN` is process-wide. An unreadable counter
(non-Linux, a cgroup without the memory controller) falls through silently.
Off-host, the job instance classifies against its own cgroup and memory and
its report carries the field.

**Threads per worker (issue [#2970](https://github.com/2AMLogic/klayout-tools/issues/2970)).**
When several workers share a host, klt gives each ngspice process `OMP_NUM_THREADS=1` and writes
`set num_threads=1` to its corner's `.spiceinit`. A single worker inherits the
ambient settings. Set `options.threads_per_worker` to a positive integer to
override either default on `local` or `local-parallel`, including a batch
worker. Invalid values return exit 1. A declared `options.ngspice_init` line
runs after the generated pin, and the netlist's `.control` runs later still.
`environment.threads_per_worker` records the count klt requested when it set
one.

Deck lists follow the same rule
([#9908](https://github.com/2AMLogic/klayout-tools/issues/9908)):
`options.threads_per_worker` pins every deck, a one-deck request included,
and with the option unset each unit of a deck pool that can run more than one
of the job's pending decks at once gets `set num_threads=1` as the first line
of the `.spiceinit` klt writes in its directory. The pool is the one resolved
on the executing host -- `$KLT_SIM_MAX_WORKERS` and `options.mem_per_worker_mb`
included -- and a unit whose own `inputs[]` stage a `.spiceinit` keeps those
bytes after the pin, so they override it as a declared line does. The file
klt generates for each pending deck takes the place of the executing host's
`$HOME/.spiceinit`. If the ambient file exists, klt emits the corner path's
stderr warning once
([#9950](https://github.com/2AMLogic/klayout-tools/issues/9950)). See
"Pre-composed decks".

With `engine: "xyce"`, klt still validates `options.threads_per_worker`.
It leaves the process’s `OMP_NUM_THREADS` setting alone and writes no
`set num_threads` pin. On `local` and `local-parallel`,
`environment.threads_per_worker` reports the resolved option, including the
default of 1 for multiple workers. Xyce receives neither control from klt.

On the ngspice 46 fleet, oversubscription caused a reported ~270× per-unit
slowdown with identical measurement values. The generated `.spiceinit` pin
was added after an environment-only run still timed out. [Fleet verification](https://github.com/2AMLogic/klayout-tools/issues/3619)

On the ngspice 47 fleet, a four-corner SKY130 ring test cleared `num_threads`
with `options.ngspice_init: ["unset num_threads"]`. Each solver observed its
requested OpenMP value. Changing it from 1 to 8 changed each corner's runtime
by at most 2.1% on an eight-core worker running one corner at a time. All four
ring frequencies matched. The internal OpenMP team size remains unmeasured.
[Measurements and runner details](https://github.com/2AMLogic/klayout-tools/issues/3522#issuecomment-7111416078)

**Useful on a workstation, harmful on a shared worker.** `local-parallel`
trades CPU/memory for wall-clock time — fine on a dedicated development
machine with idle cores, but a bad default on a shared CI runner or
multi-tenant build box, where an uncoordinated worker pool competes with
everything else running there. `local` remains the default **everywhere**
for exactly this reason; opt into `local-parallel` deliberately (and size
`max_workers` for the box you're actually running on), never as a blanket
default.

**Host-level cap: `KLT_SIM_MAX_WORKERS`.** Sizing `max_workers` per request
only helps for the callers that remember to do it — and the ones that
oversubscribe a shared box (this package's own test suite, agent-driven
runs, several concurrent sweeps) are exactly the ones that don't. Set
`KLT_SIM_MAX_WORKERS` once in the shared box's environment instead
([#2286](https://github.com/2AMLogic/klayout-tools/issues/2286)):

```bash
export KLT_SIM_MAX_WORKERS=2   # nothing on this box runs a wider pool
```

The variable is a property of the *host*, not of the design, so it lives in
the environment rather than in a request document — which is also why it
bounds every entry point identically: the `klt sim` CLI, a direct
`klayout_tools.sim.run_sim(...)` library call, and `pytest` (whose
simulation fixtures call `run_sim` on the same code path the CLI does).

| `KLT_SIM_MAX_WORKERS` | `max_workers` given? | Effective worker count |
| --------------------- | -------------------- | ---------------------- |
| unset (or empty)      | no                   | `os.cpu_count() // 8`, floored to `1` — unchanged |
| unset (or empty)      | yes                  | exactly what was asked for — unchanged |
| `N`                   | no                   | `min(os.cpu_count() // 8, N)`, floored to `1` |
| `N`, request ≤ `N`    | yes                  | exactly what was asked for |
| `N`, request > `N`    | yes                  | `N` — **clamped, not refused** |

A request above the cap is clamped rather than rejected — the caller's
number is a preference about one sweep, the cap is a fact about the box —
but never silently: a one-line notice is printed to **stderr** once per
sweep, so a caller piping `--format json` to a file still sees it on the
terminal and the report JSON is unaffected.

```
klt: notice: max_workers=16 exceeds this host's KLT_SIM_MAX_WORKERS=2 cap; clamping the local-parallel worker pool to 2.
```

The cap must be a positive integer. `KLT_SIM_MAX_WORKERS=0`, `-1`, or a
non-integer such as `many` is an application error (exit 1, same as a
non-positive `options.max_workers`) rather than a silently-ignored value — a
typo'd cap that degraded to "uncapped" would defeat the point of setting it.
Unset, or set to the empty string (`KLT_SIM_MAX_WORKERS=`, what an empty
entry in a shell env file produces), means "no cap": behaviour is then
identical to a host without the variable at all.

The cap is deliberately **not** cross-process coordination — it is a static
per-process upper bound, so `K` concurrent sweeps on a capped box can still
run `K × N` workers between them. Sizing it for the number of sweeps the box
is expected to host is the operator's call.

It applies to whichever box actually runs the pool. The `remote` and `batch`
backends re-invoke `klt sim --backend local-parallel` on the provisioned
instance, so *that* host's environment decides its cap — the caller's cap
describes the caller's box and does not travel with the job.

**Ordering and failure isolation.** `local-parallel`'s report lists corners
in the same order `local` would produce, regardless of which corner's
`ngspice` process actually finishes first — completion order never leaks
into the response. A corner that errors (timeout, singular matrix, missing
measurement, …) is reported exactly as `local` reports it and does not abort
its sibling corners; only that corner's own `status`/`diagnostics` reflect
the failure.

## Remote backend

`request.backend: "remote"` provisions one right-sized EC2 instance
(`remote_launcher.RemoteLauncher`, [#264](https://github.com/2AMLogic/klayout-tools/issues/264))
and runs the corner matrix on it, per Epic #253 Phase 2
([#265](https://github.com/2AMLogic/klayout-tools/issues/265),
[`docs/design/remote-sim-backend-spike.md`](../design/remote-sim-backend-spike.md)).
It is **the same code path as `local-parallel`, run on a different box**: the
launcher pushes the netlist (plus its `.include`/`.inc` closure — see
"Off-host backends stage the netlist's `.include` closure" below) and a
request-specific copy of the request over
SSH/SCP, then invokes `klt sim ... --backend local-parallel` directly on the
provisioned instance (which the AMI build pipeline,
`scripts/aws/build-remote-sim-ami.sh`, bakes `klt` itself into) and pulls the
resulting report/artifacts back over the same channel — corner expansion,
ordering, measurement extraction, and pass/fail classification are never
reimplemented for `remote`; they are the literal `_run_local_parallel`/
`_run_corner` functions, executing unmodified on the remote host.

`remote_launcher.py`/`remote_transport.py` themselves are job-type-neutral:
`sim_remote.py`'s `_build_remote_job_description` supplies what gets
pushed, the remote command, and what gets collected back as a
`remote_transport.JobDescription`, rather than either module hard-coding
`klt sim`'s own shape (Epic #253 Phase 3, #278) — see
[`docs/design/remote-job-description.md`](../design/remote-job-description.md)
for the generic contract a future `extract`/`lvs`/DRC remote backend
implements against.

```json
{
  "backend": "remote",
  "models": { "pdk": "sky130A", "lib": "libs.tech/ngspice/sky130.lib.spice" },
  "remote": {
    "region": "us-east-1",
    "key_name": "my-ec2-keypair",
    "ssh_key_path": "~/.ssh/my-ec2-keypair.pem",
    "launcher_cidr": "203.0.113.4/32",
    "spot": true,
    "max_hourly_cost_usd": 5.0
  }
}
```

| Field | Type | Description |
| ----- | ---- | ----------- |
| `models.pdk` | string, required for `remote` | Selects which baked-AMI PDK to provision (`remote_launcher.SUPPORTED_PDKS`: `sky130A`, `gf180mcu`, `sg13g2`). The remote host resolves its own baked model library from this field the same way a local run resolves one (`pdk.find_pdk`, via the AMI's own `$PDK_ROOT`) — do not pair it with an operator-local absolute `models.pdk_root`, which only exists on the caller's own machine. Validated up front by `remote_launcher.ami_pdk_key`; the `batch` backend has its own, wider published set (`sim_batch.BATCH_PUBLISHED_PDKS`), see "Both off-host backends validate `models.pdk` up front" below. `sg13g2` is registered (#2573) but no AMI has been built/published for it yet (#2574) — a request will fail at `resolve_ami` with a "no published AMI" error until an operator runs `scripts/aws/build-remote-sim-ami.sh --pdk sg13g2` for the target region. |
| `remote.region` | string, required | AWS region to provision in. An unset region raises `RemoteLaunchError` before provisioning. |
| `remote.key_name` | string, required | AWS EC2 keypair name attached to the provisioned instance, so `remote.ssh_key_path`'s private key can authenticate. |
| `remote.ssh_key_path` | string, required | Local path to the private key matching `remote.key_name`, used for every SSH/SCP call the transport makes. |
| `remote.launcher_cidr` | string | Source CIDR (typically the launcher's own public IP, e.g. `"203.0.113.4/32"`) allowed inbound SSH — the design note's SSH-inbound-only network posture. Required unless `remote.security_group_id` names an existing group or `remote.launcher_cidrs` is given. |
| `remote.launcher_cidrs` | array of strings | Multiple source CIDRs allowed inbound SSH, one ingress rule per entry — for a caller with more than one public egress IP (e.g. an office VPN plus a CI runner's own NAT IP). May be given instead of or alongside `remote.launcher_cidr`; when both are given they are unioned (deduplicated), not one overriding the other. |
| `remote.security_group_id` | string | Reuse an existing security group instead of creating a fresh ephemeral one. |
| `remote.subnet_id` | string | Optional subnet to launch into. |
| `remote.ssh_user` | string | SSH login user for the baked AMI. Defaults to `"ubuntu"` (the base Ubuntu 22.04 image `scripts/aws/build-remote-sim-ami.sh` builds from). |
| `remote.provider` | string | `"aws"` for v1 — present from day one so provider is data, not a code path. |
| `remote.spot` | boolean | Request a spot instance. Defaults to `true` — corners are trivially re-runnable, so spot is a natural fit. `false` requests on-demand directly. |
| `remote.max_hourly_cost_usd` | number | Optional caller-side ceiling on the *estimated* hourly rate (a transparency guardrail, not a spend cap — see the design note's "AWS-native budget boundary vs. tool-side mechanical guardrails"). If the resolved instance type's estimated cost exceeds it, provisioning fails before any billable AWS API call. |
| `remote.ssh_ready_timeout_s` | number | Overall budget waiting for SSH to become reachable after the instance reaches `running`. Defaults to 600s (raised from an original 240s after a live run observed cold boots — AMI first-boot cloud-init, not just the instance reaching `running` — take longer than that on some instance types/regions). Raise this further if `wait_for_ssh` still times out on a cold-boot run. |
| `remote.ssh_timeout_s` | number | Overall SSH-command timeout for the remote `klt sim` invocation itself. Defaults to a conservative fully-serial-worst-case bound (`options.timeout_s * corner_count + 120`) — the provisioned box is right-sized to run every corner concurrently, so real runs finish far faster. |
| `remote.ami_manifest` | string | Explicit override path for the AMI manifest (`remote_launcher.load_ami_manifest`'s resolution order, step 1 of 4) — use this to point at an operator-built manifest (e.g. one `scripts/aws/build-remote-sim-ami.sh` wrote) without relying on the `$KLT_AMI_MANIFEST` env var or the user-scope/packaged fallbacks. No default: when absent, resolution falls through to `$KLT_AMI_MANIFEST`, then `~/.config/klt/remote-sim-ami-manifest.json`, then the packaged `data/remote-sim-ami-manifest.json`. |

**AMI manifest resolution order** (first hit wins, mirroring [`klt pdk
find`](pdk.md)'s documented search order): (1) `remote.ami_manifest`
(explicit — an unfound explicit path is an error, not a silent fallback),
else (2) `$KLT_AMI_MANIFEST`, else (3) the user-scope
`~/.config/klt/remote-sim-ami-manifest.json`, else (4) the packaged
`data/remote-sim-ami-manifest.json`. Steps 2–4 exist so a tool-installed
`klt` (`uv tool install` / `pipx` / `pip`) can see an operator-built AMI:
`scripts/aws/build-remote-sim-ami.sh` writes both the repo checkout's
`data/` copy *and* the step-3 user-scope copy on every successful build, so
a freshly built AMI is usable from any `klt` install on that machine
immediately — no release, and no `uv run klt` from a checkout, required.

A `remote` run's response adds an additive `environment.remote` block —
report schema is otherwise **unchanged** from `local`/`local-parallel`:

```json
{
  "environment": {
    "engine": "ngspice",
    "engine_version": "46",
    "remote": {
      "provider": "aws",
      "region": "us-east-1",
      "instance_type": "c7i.12xlarge",
      "spot": true,
      "estimated_hourly_cost_usd": 0.9639,
      "pdk_snapshot": "sky130A-2026.06.01",
      "spin_up_s": 118.4
    }
  }
}
```

`remote.provider`/`region`/`instance_type`/`spot` echo what actually ran
(an instance-type override or a spot-to-on-demand fallback is visible here,
not just the request's own ask — see `remote_launcher.RemoteLauncher`'s
spot-capacity-failure retry). `estimated_hourly_cost_usd` is the guardrail
mechanics cost-gate estimate, carried into the report for auditability.
`pdk_snapshot` is decision 5's reproducibility provenance — which PDK
snapshot produced this result, the same role
`environment.models_lib_sha256` plays for `local`/`local-parallel`. The
instance's cloud identity is not reported
([#9187](https://github.com/2AMLogic/klayout-tools/issues/9187)): a report
is public evidence, so it carries neither `instance_id` nor `ami_id`, and
reports committed before that change keep theirs unchanged.
`spin_up_s` is the measured wall-clock from provisioning start to the
remote host being ready to accept the first corner (instance reaching
`running` plus SSH becoming reachable). Comparing measurements across hosts
requires a circuit-appropriate tolerance. See [Numeric reproducibility across
hosts](#numeric-reproducibility-across-hosts).

**Transport: SSH/SCP push-then-pull, no IAM instance profile on the
guest.** `remote_launcher.select_instance_type()` sizes one instance for the
whole requested corner matrix (`corner_count * threads_per_corner`, ~20%
headroom, smallest fitting `c7i` size — the 5-corner × 8-thread case selects
`c7i.12xlarge`, 48 vCPU). **Multi-wave batching (issue #2084):** the largest
size, `c7i.48xlarge` (192 vCPU), runs at most 20 units concurrently at 8
threads each. A single-host request with more units no longer fails — the
instance is capped at `c7i.48xlarge` and the units run in
`ceil(N / 20)` sequential waves of near-equal size, the guest's worker pool
pinned to the wave capacity. This makes a `hosts: 1` run a true same-job-size
baseline for a `hosts > 1` fleet run. A request within capacity is unchanged.
A multi-wave run adds two additive fields to `environment.remote`, `waves` and
`wave_capacity`; both are absent when everything fits in one wave.
`estimated_hourly_cost_usd` stays an hourly *rate* — total cost scales with the
longer wall-clock the extra waves take. `remote_launcher.resolve_ami()` resolves a
`(pdk, region)` pair against the versioned AMI manifest
(`data/remote-sim-ami-manifest.json`, schema at
`docs/schemas/remote-sim-ami-manifest.schema.json`) produced by
`scripts/aws/build-remote-sim-ami.sh` — ngspice, the curated `sky130A`/
`gf180mcu`/`sg13g2` model decks (`sg13g2`'s recipe additionally bakes
compiled OSDI models — see that script's SG13G2 branch), and `klt` itself
are baked into the AMI, never fetched per job. Only the netlist (with its
`.include` closure) and a generated request document
(kilobytes to low megabytes) are pushed per job — plus, when the request opts
in with `options.stage_model_inputs`, its own model inputs (see "Staging the
request's model inputs" below) — by
`klayout_tools.remote_transport` — no IAM instance profile is attached to
the guest by default (baked AMI + SSH/SCP transport means the guest never
calls an AWS API); network posture is SSH-inbound-only from the launcher's
own IP/CIDR, with outbound egress revoked once the security group is
created. `options.keep_artifacts`/`waveforms` are collected back the same
way, over `scp -r`. The AMI’s idle guard shuts down a job host after approximately
12 minutes of inactivity. `remote_launcher.RemoteLauncher` is a context manager that
guarantees `terminate-instances` runs on normal completion, any exception
raised inside the block (including a transport failure), or a caught
SIGINT/SIGTERM — plus `InstanceInitiatedShutdownBehavior=terminate` at
launch as a host-side backstop independent of whether that explicit call
ever arrives. See `src/klayout_tools/remote_launcher.py`'s and
`src/klayout_tools/remote_transport.py`'s module docstrings for the full
mapping from these mechanics to
`docs/design/remote-sim-backend-spike.md`'s decisions.

**When to prefer `remote` over `local`/`local-parallel`.** Spin-up is a
one-time, amortised cost per request (roughly 1-3 minutes, documented not yet
measured — see the design note's decision 3), so `remote` pays off once a
matrix's uncontended wall-clock would run several minutes or more, or
whenever the caller's own host is already contended; prefer
`local`/`local-parallel` for a single-corner smoke check.

**Worked example: [`examples/sim-remote/`](../../examples/sim-remote/README.md).**
Epic #253's own closing validation, committed end to end — a 31-stage sky130
ring oscillator (`ring_tb.spice`, ~2.3 minutes of ngspice per corner) plus
two requests, `matrix-local.request.json` and `matrix-remote.request.json`,
that declare the *same* 5-process-corner matrix and differ only in `backend`
(and the `remote` block above). Both runs' reports are committed alongside
them, so the additive `environment.remote` block and the corner-for-corner
equality of the two backends are readable without provisioning anything;
*running* the remote one needs AWS credentials plus the placeholder
`remote.key_name`/`ssh_key_path`/`security_group_id` fields filled in from
the field table above. The example's README carries the measured wall-clock
comparison and the run's cost.

## Batch backend

`request.backend: "batch"` submits the corner matrix to
[2AMLogic/2am](https://github.com/2AMLogic/2am)'s EDA batch fleet as an S3
**job contract** instead of provisioning an instance itself
([#2080](https://github.com/2AMLogic/klayout-tools/issues/2080), the consumer
half of 2am#117). Like `remote`, it is **the same code path as
`local-parallel`, run on a different box** — the submitted job command is a
plain `klt sim ... --backend local-parallel --format json` invocation on the
fleet's own pinned image, so corner expansion, ordering, measurement
extraction, and pass/fail classification are never reimplemented for it.
A block harness that submits sweeps programmatically should drive this
backend through the contract in
["Driving `klt sim` from a block harness"](#driving-klt-sim-from-a-block-harness)
below.

**Launch progress.** A sharded run (`remote.hosts` > 1) prints one aggregate
line on stderr as shards move through the fleet, for example
`klt sim: shards 170/4200 launched, 40 launching, 3990 pending, 0 collected; launch rate 5.7/min, ETA 11h 49m`.
It is emitted when the counts change, at most once per
`BATCH_HEARTBEAT_INTERVAL_S` (300 s), plus once when the last shard has
launched. The rate is observed launches per minute since the first launch; until
two launches are seen it reads `unknown`. stdout and the JSON report are
unchanged ([#4349](https://github.com/2AMLogic/klayout-tools/issues/4349)).

**Unlaunched shards are a resumable signal.** When a sharded run ends with one
or more shards submitted but never launched (typically a capacity or
concurrency-cap refusal with `batch.capacity_wait_s` at its default `0`),
`environment.remote` carries three additive fields, absent when every shard
launched: `unlaunched_shards` (count), `resumable: true`, and `shard_map` (the
`batch-shards.json` path, repo-relative when it lies inside a git repo and
absolute otherwise -- the stderr hints keep the absolute path either way).
Each unlaunched shard is also a `null` entry in `environment.remote.fleet[]`,
at its own index (the shard map's shard order): a client collecting per-job
metadata across `fleet[]` must skip the `null` slots, and read job identity
and runner skew from the null-safe `job_ids` / `runner_compatibility`
roll-ups, which omit the lost shards. The affected corners still report
`lost_shard` and
the exit code stays 4; the fields only let an unattended caller tell
"incomplete, rerun with `--resume` and the same outdir" from a real failure
([#4856](https://github.com/2AMLogic/klayout-tools/issues/4856)). Unattended
callers should set `batch.capacity_wait_s` to wait out refusals before falling
back to `--resume`.

**Lost and interrupted shards are resumable too.** When a batch run ends with
any corner that never ran (`lost_shard`, `batch_launch_credentials`,
`batch_job_failed`, `batch_job_timeout`, `batch_poll_timeout`,
`batch_job_interrupted`) and klt kept
state to resume from (the shard map, else the `--resume` checkpoint),
`environment.remote` additionally carries `unrun_units` (count) and
`resumable: true`, with `shard_map` naming the retained file (repo-relative
when it lies inside a git repo, absolute otherwise), and stderr names
the `--resume` rerun once. Each affected shard is a `null` entry in
`environment.remote.fleet[]` at its own index, as for unlaunched shards above.
Absent when every unit ran. `unrun_units` counts
every corner that never ran; `unlaunched_shards` (above) counts only shards that
were never launched, so with both present `unrun_units` is the larger. A lost shard is
identified by `corners[].diagnostics[].code`, not by `status` (it stays
`error`). The client does not re-launch these itself; fleet `reconcile` owns
that ([#5364](https://github.com/2AMLogic/klayout-tools/issues/5364)).

**What `--resume` does with a retained shard map**
([#5775](https://github.com/2AMLogic/klayout-tools/issues/5775)). Before the
outstanding units are dispatched, `--resume` **harvests** the map: each
recorded shard's `status.json` is read (an unreadable read is re-read a
small fixed number of times before it counts as `unknown`,
[#7115](https://github.com/2AMLogic/klayout-tools/issues/7115)), a shard
whose remote job is
already terminal (`done`) is collected through the plain attach machinery and
its units are recorded into the run's checkpoint — counted in the
`resume: reused N checkpointed corner(s)` summary and never re-billed.
The reused unit count appears in `environment.resume.resumed_corners`. The
invocation's `environment.remote.fleet[]` lists harvested jobs first, followed
by dispatch observations. A job seen in both appears once. Shards the map records
`pending` or `submitted` (never launched) are skipped without probing —
their `status.json` is not read and no notice is printed for them — and,
like shards still `running`/`interrupted` or terminally failed, are *not*
waited on or launched by the harvest; their
units are re-dispatched as new jobs (a `submitted` shard whose grouping is
unchanged is launched under its recorded job id instead), and
each such skip of a launched shard prints one stderr notice —
`klt sim: notice: --resume did not harvest shard <i> (job <id>): <reason>`
with the reason `status unreadable`, `remote state <state>`, or
`shard grouping not recoverable`. Before dispatch, resume writes all replacement shards and the
harvested shards together in one atomic update. Each harvested shard keeps
its original job ID, unit list and collection state. The map covers every unit
once, and `hosts` counts all listed shards. An interrupted resume leaves the
previous map or the complete replacement map on disk.
([#8440](https://github.com/2AMLogic/klayout-tools/issues/8440))

**Recovering from the same output directory**
([#8915](https://github.com/2AMLogic/klayout-tools/issues/8915)). The
recovery command is the interrupted one plus `--resume`, for example
`klt sim request.json --resume --wait-for-capacity 600 -o <dir>`. With no
`--backend` flag and no `request.backend`, the rerun resolves its backend
from `$KLT_SIM_BACKEND` again, and the retained state decides where it runs:
a `batch-shards.json`, `batch-receipt.json` or `batch-complete.json` in `-o`
says the interrupted run was a `batch` run. If the host default is `batch`
and the request supports it, the resume harvests the map, re-attaches
through the receipt or re-reports the record. It dispatches only the
outstanding units to the fleet, even if just one unit remains, with or
without `--wait-for-capacity`. A fully harvested map launches nothing.
The report records `environment.backend` as
`{"resolved": "batch", "source": "env", "requested": "batch"}`. Whether the
retained state belongs to this request is still the batch readers' decision:
state written for another request is refused with
`resume_fingerprint_mismatch` or launched afresh, exactly as for an explicit
`--backend batch`. With only a local `checkpoint.json`, the host default
steps back to `local`. A single-corner request with `netlist_overrides.subckt`
also stays local because the rewritten includes live on the submitting host.
An explicit `--backend` takes precedence over `request.backend`, and both
take precedence over the host default. Before this change the resume stepped
back to `local` before it looked at the directory, so `--wait-for-capacity`
failed with `--wait-for-capacity requires backend 'batch' (got 'local')`,
and without that flag the outstanding units ran on the submitting host.

**A first run with `--resume`**
([#8949](https://github.com/2AMLogic/klayout-tools/issues/8949)). Under a
`batch` host default, a first `--resume` dispatches like the same request
without the flag. This applies when `-o` holds neither `checkpoint.json`
nor retained batch state, including an empty directory, a new path, or a
directory holding only unrelated files. An eligible multi-unit grid goes
to the fleet, with or without `--wait-for-capacity 600`, with the same
`environment.backend` as the plain run. Resume stays live on that first
run, which is the reason to pass it up front: an interrupted run leaves its
shard map, its submit receipts and a `checkpoint.json` of the units it
collected in `-o`, and the recovery command above continues it from there.
The retained batch state outranks the checkpoint, so that resume stays on
`batch` and submits only the units that never ran. A completed sharded run
leaves `batch-complete.json`, which the next `--resume` re-reports without
submitting anything. A fresh single-corner probe runs locally and writes
a local checkpoint when resume is enabled. With `$KLT_SIM_BACKEND=remote`,
even a fresh multi-unit `--resume` runs locally. Before this change the
flag alone stepped the `batch` host default back to `local` on the very
first run, so `--wait-for-capacity` failed with the same error and, without
it, the whole grid ran on the submitting host.

Given the original request, `--attach <batch-shards.json> [--collect-partial]`
uses only entries with an index below `hosts`. It checks each recorded
`units` list against its `units_sha256` and rejects entries with unknown or
repeated units. For a legacy entry without `units`, the client recovers the
original partition slice whose digest matches the job. Attach reports any
uncovered units as `lost_shard`. A further `--resume` can use the same map,
which retains `schema_version: 1`. A map
written for a different request refuses with
`error.code: "resume_fingerprint_mismatch"` rather than attaching stale
results. `--attach <batch-shards.json> --collect-partial` remains the
non-blocking form of the same read-once collect, and `--attach` (explicit)
takes precedence when both are given; `--collect-partial` still requires
`--attach <shard map>`. The two-command recovery (`--collect-partial`, then
`--resume`) still works — `--resume` alone is now enough.

**Retry contract, up front.** A launch refused for lack of Spot capacity is
*not* retried unless you opt in: `batch.capacity_wait_s` defaults to `0` (one
attempt), and the refusal then fails the request with
`error.code: "batch_no_capacity"` — match on that code, not on the message
text. With `capacity_wait_s > 0` the client re-launches the same job id with
backoff until that budget is spent (see "Capacity refusal and
`batch_no_capacity`" below). A Spot **interruption** is never retried by the
client — 2am's `reconcile` re-launches — but the wait is bounded by
`batch.interrupted_grace_s` ([#2992](https://github.com/2AMLogic/klayout-tools/issues/2992)).
On a sharded run a refused shard is a `lost_shard`, not a request-level
error, and since
[#9725](https://github.com/2AMLogic/klayout-tools/issues/9725) such shards
are re-launched in up to three further passes by default
(`batch.capacity_retries`; `0` turns it off).

What differs from `remote` is *who acquires the machine*:

| | `remote` | `batch` |
| --- | --- | --- |
| Capacity | This process calls `RunInstances` itself (Spot by default, one AZ/type) | 2am's `batch-fleet-provision.sh launch` calls `CreateFleet` across a diversified AZ × instance-type pool |
| Credentials here | AWS credentials with `RunInstances` + an SSH private key on every host that runs a sim | An `aws` CLI profile name (`batch-runner-submit`) — S3 put/get only; no key material, no EC2 authority |
| Transport | SSH/SCP push-then-pull | `s3://<bucket>/jobs/<job-id>/` (`job.json`, `inputs/`, `status.json`, `outputs/`) |
| Spot interruption | The whole request fails | `status.json` reports `interrupted`; 2am's scheduled `reconcile` re-launches the job and this client keeps waiting — for at most `batch.interrupted_grace_s` (default 1800 s; 300 s for a shard of a `--max-concurrent-jobs`-capped run, [#8518](https://github.com/2AMLogic/klayout-tools/issues/8518)) of continuous `interrupted`, after which the units come back `batch_job_interrupted` ([#2992](https://github.com/2AMLogic/klayout-tools/issues/2992)). The client never re-launches the job itself |
| Spend guardrail | A caller-side `max_hourly_cost_usd` estimate | The fleet's own shared concurrency cap and budget, enforced inside `launch` before any AWS call |

```json
{
  "backend": "batch",
  "models": { "pdk": "sky130A", "lib": "libs.tech/ngspice/sky130.lib.spice" },
  "batch": {
    "bucket": "<your-batch-jobs-bucket>",
    "region": "us-east-1",
    "profile": "batch-runner-submit",
    "provision_script_path": "~/GitHub/2am/infra/aws/batch-fleet-provision.sh",
    "poll_interval_s": 30,
    "poll_timeout_s": 5400
  }
}
```

**Relative includes resolve beside the netlist.** On the local backends a
relative `.include`/`.inc` target in the netlist body (e.g. a testbench's
`.include "dut.spice"`) resolves against the **netlist's own directory**, not
the invoking cwd and not the per-corner artifact directory ngspice runs in
(ngspice resolves a relative include against the including file's directory;
verified on ngspice 42 and 46, also with a relative `-o`). Off-host backends
stage and rewrite the same closure, so one committed testbench behaves the
same on `local` and `batch`. An include that cannot be found yields a
`missing_include` diagnostic naming the file, not only per-measurement
"no value" errors.

**PDK-root includes resolve on the runner.** A `.include` in the
netlist body that resolves under the forwarded `models.pdk_root` is **not**
staged or rewritten: the PDK is baked into the runner image, so the same
path must exist at the same PDK root *on the runner*. The submitting
host's own `$PDK_ROOT` is not forwarded, so an absolute include under it
(and not under `models.pdk_root`) is rewritten to the literal
`$PDK_ROOT/<relative path>`, which the runner expands against its own PDK
root, and is reported in `host_resolved_detail` with the `env_var` reason.
Any other absolute path under a PDK install the runner may not share fails
with ngspice's `Could not find include file ...`. Includes *outside* both
roots are staged from the submitting host. When the runner cannot
resolve an include, the per-corner `diagnostics[]` carries a
`missing_include` entry naming the file (when the engine log is retrieved,
which needs `keep_artifacts`), not only `measurement ... produced no value`.
A job that fails without a usable report states `engine log unavailable`
in its `batch_job_failed` message, or carries the tail of the retrieved
`ngspice.log`. Which PDK locations a given runner image provides, and its
`klt` version, are fleet concerns owned by
[2AMLogic/2am](https://github.com/2AMLogic/2am) (see also
[#2851](https://github.com/2AMLogic/klayout-tools/issues/2851)).

Batch preflight compares features with known minimum runner versions when
the image pointer supplies a klt build. For request fields with no
registered minimum, validation still runs on the worker. If validation
fails before the simulator writes a report, inspect the per-corner
`batch_job_failed` diagnostic and the retrieved engine-log tail.

<a id="batch-configuration-fields"></a>

| Field | Type | Description |
| ----- | ---- | ----------- |
| `batch.provision_script_path` | string, required (or `$KLT_BATCH_PROVISION_SCRIPT`) | Path to 2am's `infra/aws/batch-fleet-provision.sh` on *this* host. Resolution order: this field, then `$KLT_BATCH_PROVISION_SCRIPT`, then an error naming both — never a guessed path into a sibling checkout. An unresolvable script is an error raised **before any S3 write**, mirroring `remote.ssh_key_path`'s own early check. |
| `batch.bucket` | string, required (or `$KLT_BATCH_JOB_BUCKET`, or the fleet config) | The job bucket. Resolution order: this field, then `$KLT_BATCH_JOB_BUCKET`, then `BATCH_JOB_BUCKET` in the `batch-fleet.env` sitting beside the resolved provision script (2am's own fleet config, which is the value its IAM policy is bound to). The deployed bucket name is read from that fleet config at runtime and is deliberately not reproduced in this repo — it encodes deployment-specific account detail, so every example here shows the `<your-batch-jobs-bucket>` placeholder instead. No literal default is compiled into `klt`: an unresolvable bucket is an error naming all three sources. |
| `batch.jobs_prefix` | string | S3 key prefix jobs live under. Defaults to the fleet config's `BATCH_JOBS_PREFIX`, else `"jobs"`. |
| `batch.region` | string | AWS region passed to both the `aws` CLI and `launch`. Defaults to `$KLT_BATCH_REGION`, else the fleet config's `BATCH_REGION`, else the `aws` CLI's own resolution. |
| `batch.profile` | string | `aws` CLI **profile name** the submit path runs under — a name, never a credential; the key it resolves to lives in the operator's own AWS config. Defaults to `$KLT_BATCH_PROFILE`, else the fleet config's `BATCH_SUBMIT_PROFILE`, else `"batch-runner-submit"`. |
| `batch.poll_interval_s` | number ≥ 0 | How often `status.json` is re-read. Defaults to `30`; `0` is accepted. A negative, non-finite, non-numeric or `bool` value is rejected before any S3 write with `error.code: "batch_poll_knob_invalid"` ([#7543](https://github.com/2AMLogic/klayout-tools/issues/7543)). |
| `batch.poll_timeout_s` | number ≥ 0 | Wall-clock budget waiting for a terminal `status.json`. Defaults to the fully-serial worst case (`options.timeout_s × corner count + 120`) plus 1800s of Spot-acquisition/boot slack -- or, when `batch.job_timeout_s` states the whole-job wall bound ([#5544](https://github.com/2AMLogic/klayout-tools/issues/5544)), to that stated bound plus the same 1800s; `0` is accepted (give up on the first poll). On overrun every unit is reported with a `batch_poll_timeout` diagnostic (the job may still be running on the fleet — see "Failure classification" below). A negative, non-finite, non-numeric or `bool` value is rejected before any S3 write with `error.code: "batch_poll_knob_invalid"` ([#7543](https://github.com/2AMLogic/klayout-tools/issues/7543)). |
| `batch.interrupted_grace_s` | number ≥ 0 | How long a job may stay **continuously** `interrupted` (Spot-reclaimed, waiting for 2am's scheduled `reconcile` to re-launch it) before polling stops early ([#2992](https://github.com/2AMLogic/klayout-tools/issues/2992)). Defaults to `1800`; `0` disables the fail-fast, so an interrupted job is waited on until `poll_timeout_s`. Seeing `running` again resets the clock; an unreadable `status.json` neither starts nor resets it. On expiry every unit is reported with a `batch_job_interrupted` diagnostic (not `batch_poll_timeout`), and `environment.remote` carries `job_id`, `state: "interrupted"` and `interrupted_s`. The job may still be recoverable on the fleet — the client does not re-launch it (that would double-spend the shared fleet budget). The diagnostic `message` names the recovery command (re-run with the same `-o` and `--resume`, which also harvests the retained shard map; for the non-blocking form, `--attach <batch-shards.json> --collect-partial`, then `--resume`); the run exits 4 when every unit ended this way. A grace longer than `poll_timeout_s` never fires. A negative, non-finite, or non-numeric value is rejected before any S3 write. **Under `max_concurrent_jobs` the default is `300`** ([#8518](https://github.com/2AMLogic/klayout-tools/issues/8518)): a capped run's interrupted shard holds its member's only dispatch slot for the whole grace while its unlaunched shards wait, so a fresh dispatch waits 300 s and then gives the slot to the next shard. The trade-off is that a relaunch the fleet completes between 300 s and 1800 s is no longer collected in that session -- it is harvested by a later `--resume` (the shard map keeps the job id and stamps `interrupted_at`), and the shard's units read `batch_job_interrupted` meanwhile. The 300 s is a starting point, not a measured `reconcile` latency: set the key explicitly to tune it. An explicit value (including `0`) is kept as written; an uncapped run, a single-job run, `--attach <batch-shards.json>` and the `--resume` re-attach are unchanged. |
| `batch.runner_version_check` | `"enforce"` \| `"warn"` | Runner/client `klt` version-skew policy (default `"enforce"`), applied both to the pre-launch check against the batch image pointer's published runner version and to the runner-side preflight; see "Runner/client `klt` version skew" below. Any other value is rejected before any S3 write. |
| `batch.capacity_wait_s` | number ≥ 0 | Wall-clock budget, per `launch` call, for waiting out a Spot capacity, vCPU budget, or fleet concurrency-cap refusal ([#2721](https://github.com/2AMLogic/klayout-tools/issues/2721)). Per `launch` call for a single job. For a sharded run: under a `batch.max_concurrent_jobs` cap below the shard count the budget applies to **each shard's launch from when that shard starts launching** ([#8558](https://github.com/2AMLogic/klayout-tools/issues/8558)); with every shard in flight at once (no cap, or a cap ≥ the shard count) it is one run-wide deadline instead ([#4018](https://github.com/2AMLogic/klayout-tools/issues/4018)). Defaults to `0`: one launch attempt, exactly as before. Resolution order: `--wait-for-capacity` (which wins, even at `0`; a command-list request refuses the flag, so this field decides there), this field, then `$KLT_BATCH_CAPACITY_WAIT_S` (an environment-wide default for `klt sim` launches, [#9930](https://github.com/2AMLogic/klayout-tools/issues/9930)), else `0`. See "Capacity refusal and `batch_no_capacity`" below. A negative, non-finite, or non-numeric value from any of the three is rejected before any S3 write. |
| `batch.image_profile` | `"sim"` or `"simlong"` | Selects the fleet profile for this simulation. Omitting it or selecting `"sim"` preserves default job selection. With `"simlong"`, the fleet runs the sim image with its longer whole-job ceiling. The client requires `BATCH_SIMLONG_MAX_JOB_SECONDS` in the provision script’s adjacent `batch-fleet.env` and sends `image_profile` in every job. |
| `batch.max_job_seconds` | number > 0 | The fleet's **whole-job ceiling** the pre-submit check compares against ([#2833](https://github.com/2AMLogic/klayout-tools/issues/2833)). Resolution order: this field, then `$KLT_BATCH_MAX_JOB_SECONDS`, then the selected profile’s fleet setting (`BATCH_SIMLONG_MAX_JOB_SECONDS` for `simlong`, otherwise `BATCH_MAX_JOB_SECONDS`) in the `batch-fleet.env` beside the provision script, else `3600` (the harness's own fallback when its `MaxJobSeconds` tag is absent). The value used and its source are reported; see "Three budgets, and the fleet's whole-job ceiling" below. A present but non-positive, non-finite, or non-numeric value from any source is rejected before any S3 write. |
| `batch.job_ceiling_check` | `"warn"` \| `"enforce"` \| `"split"` | What the pre-submit check does when the job's conservative bound exceeds `max_job_seconds`: `"warn"` (default) submits and warns, `"enforce"` refuses before any S3 write with `error.code: "batch_job_ceiling_exceeded"`, `"split"` ([#3446](https://github.com/2AMLogic/klayout-tools/issues/3446)) submits the request as the fewest balanced jobs that each fit (each holds at most `max_units_per_job = floor((max_job_seconds - 120) / options.timeout_s)` units). A split reports `environment.remote` as a `fleet[]` array (one block per job, even with `remote.hosts: 1`) plus the top-level `job_ids` / `runner_compatibility` roll-ups, so per-job fields must be read from `fleet[]` -- see "Fleet sharding" below. Any other value is rejected before any S3 write. |
| `batch.max_units_per_job` | integer ≥ 1 | Opt-in cap on the units of one job ([#3446](https://github.com/2AMLogic/klayout-tools/issues/3446)); `--max-units-per-job` overrides it. The request is split into balanced jobs of at most `N` units each, even when it would have fit one: `ceil(units / N)` jobs with `remote.hosts: 1`. The cap applies to an explicit `remote.hosts > 1` as well (`job_ceiling_check: "warn"` and `"split"` alike): the request then runs as `max(remote.hosts, ceil(units / N))` jobs, so the launched job count can exceed the requested hosts -- 45 units with `remote.hosts: 5` and `N: 5` run as nine 5-unit jobs. The launched count is reported as `environment.remote.job_ceiling.effective_hosts`, and the assessment's bound (`job_bound_s`, `job_unit_count`, `exceeds_ceiling`) is that of the largest shard of *that* count, never of the whole request as one job ([#9355](https://github.com/2AMLogic/klayout-tools/issues/9355)). That split reports `environment.remote.fleet[]` (one block per job) with only the `job_ids` / `runner_compatibility` roll-ups at the top level, so per-job fields must be read from `fleet[]` (see "Fleet sharding" below). The ceiling bound is a fully-serial upper bound, not a runtime estimate, so an explicit cap is honored even when `timeout_s x shard units + 120` exceeds `max_job_seconds` ([#4982](https://github.com/2AMLogic/klayout-tools/issues/4982)); a stderr warning states the bound is a serial upper bound, and the harness still kills a job that actually runs past the ceiling. A request that should be sized automatically should omit the cap and use `job_ceiling_check: "split"` (largest shard `floor((max_job_seconds - 120) / options.timeout_s)`). Rejected before any S3 write with `error.code: "batch_max_units_per_job_invalid"` when not a positive integer, or when combined with `job_ceiling_check: "enforce"`. |
| `batch.max_concurrent_jobs` | integer ≥ 1 | Opt-in bound on the shard jobs in flight at once for a sharded run (`remote.hosts > 1`, or a split) ([#3914](https://github.com/2AMLogic/klayout-tools/issues/3914)); `--max-concurrent-jobs` overrides it. Unset submits every shard at once, as before. With a cap of K, at most K jobs sit between submit and collected; the remaining shards start as earlier ones finish, and the merge order, `fleet[]`, `batch-shards.json` and `--resume` are unchanged. The effective value is echoed as `environment.remote.max_concurrent_jobs` only when set. Use it to stay under the fleet's instance cap (`BATCH_MAX_CONCURRENT_INSTANCES`) instead of letting refused shards come back as `lost_shard`; it composes with `capacity_wait_s` (a retry of a refused launch, each shard drawing on its own budget under a cap, [#8558](https://github.com/2AMLogic/klayout-tools/issues/8558)) and with `--resume`, which re-submits only the `lost_shard` / failed units. A cap also lowers the default `batch.interrupted_grace_s` for the run's shards to 300 s, so a Spot-interrupted shard does not hold the member's slot for the full window ([#8518](https://github.com/2AMLogic/klayout-tools/issues/8518)). Rejected before any S3 write with `error.code: "batch_max_concurrent_jobs_invalid"` when not a positive integer. A split deck-list `--submit-only` is likewise refused before any S3 write, with `error.code: "submit_only_concurrency_cap"`, when the effective cap is below the slice count ([#9978](https://github.com/2AMLogic/klayout-tools/issues/9978)): a submit-only client launches every job before it exits and collects nothing, so it could never start a queued slice. On retry the same minimum applies to the full recorded slice count. After this check the client launches all eligible slices subject to profile capacity. |
| `batch.job_timeout_s` | number > 0 | The caller's stated **whole-job wall bound** for one batch job ([#5544](https://github.com/2AMLogic/klayout-tools/issues/5544)). A job's units run **concurrently** on the job instance, so covering per-unit contention means raising `options.timeout_s` -- and the serial bound formula (`options.timeout_s x units + 120`) then multiplies that inflated number by the unit count again. This key breaks that coupling: it replaces the serial bound everywhere it is used -- `job.json`'s `timeout_seconds` (the harness still clamps *down* to the fleet's ceiling, never up), the pre-submit ceiling assessment (`environment.remote.job_ceiling` then reports `basis: "caller_job_timeout"`; every field is defined by the stated bound -- see the field table in "Three budgets, and the fleet's whole-job ceiling"), and the default `batch.poll_timeout_s`. `options.timeout_s` keeps its single meaning, the per-unit engine timeout, and every shard of a split run carries the same stated bound. A stated bound that exceeds `max_job_seconds` behaves like any over-ceiling request (warn, or refuse under `"enforce"` / `"split"` -- splitting cannot help, because every shard would carry the same over-ceiling bound), and the warning names `batch.job_timeout_s` as the value to lower. **The trade-off is the bound's honesty**: a stated bound that turns out too low kills the whole job at that age, and units that had finished inside it are lost with it, exactly like a fleet-ceiling kill -- state the wall you actually want the job killed at. Rejected before any S3 write when not a positive, finite number (a `bool` is refused). Unset, everything is sized from the serial bound exactly as before. For a deck-list request, a `decks[]` entry whose own `timeout_s` exceeds the stated bound is announced before any S3 write (`--dry-run` included) as an advisory `klt sim: warning:` naming the largest such unit and how many are over the bound, with the fix -- lower `decks[].timeout_s` to at most the bound, or raise `batch.job_timeout_s` -- under every `job_ceiling_check` mode: never a refusal, and no new `job_ceiling` field. `--batch-set` announces it at the member's submit, not in its silent preflight ([#8987](https://github.com/2AMLogic/klayout-tools/issues/8987)). |
| `batch.max_launch_attempts` | integer from 1 through 999,999,999 | Maximum paid launches per fleet job ID. Omit for unlimited launches. A limit of two permits the initial launch and one replacement, including an unattended replacement after the submitter exits. A refusal that starts no instance consumes zero attempts. |

For batch corner and deck-list requests, `klt sim --dry-run --format json`
reports an explicit per-job limit at `batch.max_launch_attempts`. It omits
the field when the request omits the limit or uses another backend.

For capped corner and deck-list jobs, `klt sim` uploads the limit in each
`job.json` and asks the provisioner for a report-only launch before spending
compute. Invalid values, including explicit `null`, produce
`batch_launch_attempts_invalid` before upload, including during dry-run.
If the report fails or does not confirm the requested limit, the job
stops with `batch_launch_attempts_unsupported`. Once the job has used all its
paid launches, the fleet refuses another launch with exit 76 and `klt sim`
reports `batch_launch_attempts_exhausted`.
`environment.remote.max_launch_attempts` records the configured limit.
Each shard has its own job ID, so three shards capped at two permit up to six
paid launches. Resubmitting with a fresh job ID starts a new count. Track
campaign-wide attempts, runtime and cost separately.

### Asynchronous submit, status and cancel (`--submit-only`, `--job-status`, `--cancel`, [#3073](https://github.com/2AMLogic/klayout-tools/issues/3073), [#4351](https://github.com/2AMLogic/klayout-tools/issues/4351))

A blocking `klt sim --backend batch` run prints nothing until the fleet job
ends. To hand a long run off instead:

```bash
klt sim request.json --backend batch --submit-only --format json
klt sim request.json --job-status klt-sim-0123456789ab --format json
```

`--job-status` also runs without the request file
([#5810](https://github.com/2AMLogic/klayout-tools/issues/5810)) — a caller
holding only the job id needs nothing else:

```bash
klt sim --job-status klt-sim-0123456789ab --format json
```

With no request, the bucket/region/profile resolve from the `$KLT_BATCH_*`
environment and the fleet `batch-fleet.env` (see "Batch backend"); with no
bucket in any of those sources, the same `requires a job bucket` error as a
bucket-less request fires.

`--submit-only` runs the same pre-submit gates as the blocking path (bucket
and runner-version resolution, the whole-job ceiling), uploads the job,
launches it, and exits `0` with the job's identity — it never polls and never
collects:

| Field | Description |
| ----- | ----------- |
| `schema_version` | `1` |
| `status` | `"submitted"` (this is not a sim report; there is no verdict to grade) |
| `job_id`, `bucket`, `region`, `jobs_prefix`, `job_uri` | Where the job lives |
| `launched_at` | UTC time the launch returned |
| `request_sha256` | Digest of the request document, to tie a later read back to it |
| `unit_count` | Corners × Monte Carlo samples in the job (the number of `decks` for a deck-list request) |
| `job_ceiling` | The pre-submit whole-job-ceiling assessment (same object as `environment.remote.job_ceiling`), sized by the largest shard of the run's *effective* job count: when `remote.hosts` / `--hosts` shards the request ([#8011](https://github.com/2AMLogic/klayout-tools/issues/8011)), and equally when `batch.max_units_per_job` or `job_ceiling_check: "split"` splits it into more jobs than `remote.hosts` asked for ([#9355](https://github.com/2AMLogic/klayout-tools/issues/9355)). For a deck-list request it is the assessment of its one job — `unit_count: 1`, bound = the serial worst case of the decks' `timeout_s` (or the stated `batch.job_timeout_s`), the one the blocking run reports; before [#8243](https://github.com/2AMLogic/klayout-tools/issues/8243) it was `null` |
| `diagnostics[]` | Present only when the pre-launch check under `batch.runner_version_check: "warn"` finds the fleet runner predates a request feature the request uses (additive, [#9040](https://github.com/2AMLogic/klayout-tools/issues/9040)): one `batch_runner_request_feature_predated` entry with `source: "manifest"`, the entry a `--dry-run` report carries. Absent when there is nothing to report, so a submit without a finding keeps the payload above unchanged; the sharded form below carries it the same way. |

Anything it cannot represent fails **before any S3 write** with
`error.code: "submit_only_unsupported"`: a non-`batch` backend, `--resume`,
or `--plot`. Combining it with `--batch-set` is a usage error instead (exit
`2`, `--batch-set cannot be combined with --submit-only`).
`--hosts`/`remote.hosts` greater than the unit count is refused by name
before any S3 write.

**Sharded form** ([#4620](https://github.com/2AMLogic/klayout-tools/issues/4620),
[#5281](https://github.com/2AMLogic/klayout-tools/issues/5281)).
When the batch config splits the request (`--max-units-per-job N` /
`batch.max_units_per_job`, or `job_ceiling_check: "split"`) or the client
chooses `--hosts N` / `remote.hosts: N` (N > 1), `--submit-only`
submits and launches **every shard** and exits `0` with a different payload
(an unsharded run's payload is unchanged):

| Field | Description |
| ----- | ----------- |
| `sharded` | `true` (absent for a one-job submit) |
| `shards[]` | One entry per shard: `index`, `job_id`, `job_uri`, `unit_start`, `unit_count` (its contiguous slice of the unit list) |
| `manifest_path` | The `batch-shards.json` shard map written under the artifacts dir (the `--resume` shard map, plus the top-level `request_sha256`) |
| `request_sha256`, `unit_count`, `job_ceiling`, `bucket`, `region`, `jobs_prefix`, `launched_at`, `diagnostics[]` | As above (the last only under the same condition); there is no single `job_id` |

With `--format text` (the default) the same receipt prints one
`shard <index>: <job_id>  <job_uri>` line per shard, then the `manifest_path`,
then the `--attach` command that collects the shards
([#9977](https://github.com/2AMLogic/klayout-tools/issues/9977)). The command
repeats the submit-time flags `--attach` needs (`--backend`, `--hosts`,
`--max-units-per-job`, `--capacity-retries`, `--max-workers`, `--budget-s`,
`--pdk-root`, `--timeout-s`, `--require-pdk-match` and `-o`, each only as it
was given), so run it as printed: it never carries `--wait-for-capacity`, which
`--attach` refuses, or `--max-concurrent-jobs`, which is not compared.

`klt sim request.json --backend batch --attach <manifest_path>` waits for all
shards and merges them exactly as the blocking sharded run does. The shard
map's basename must be exactly `batch-shards.json` — the fixed name the
`--submit-only` writes — so a map archived under another name
(`<member>.batch-shards.json`) must first be copied or renamed into a
directory of its own as `batch-shards.json`; any other basename is refused
with `error.code: "batch_shard_manifest_filename"` before the file is opened
([#8503](https://github.com/2AMLogic/klayout-tools/issues/8503)). The request
must be the one submitted (a `request_sha256` or fingerprint mismatch is
`error.code: "resume_fingerprint_mismatch"`, raised before any shard is read;
the fingerprint covers Monte Carlo drawn seeds, so a changed `monte_carlo.seed`
is refused even for a map with no `request_sha256`, #8390). `--attach` only re-attaches: a
shard whose job is gone is reported as lost, a shard recorded as `launching`
that has a `job.json` but never publishes a `status.json` stops waiting after
600 s (`_LAUNCHING_UNSTARTED_LIMIT_S`, [#9100](https://github.com/2AMLogic/klayout-tools/issues/9100))
instead of `batch.poll_timeout_s` and reports its units unrun
(`batch_poll_timeout`, same as a poll timeout; `--resume` on the same `-o`
directory then harvests completed shards and re-submits the unrun units), other shards are still reported,
and nothing is resubmitted. A map written by a `--hosts N` / `remote.hosts: N`
run attaches the same way ([#5777](https://github.com/2AMLogic/klayout-tools/issues/5777)):
pass the request (and `--hosts`, if it was given at submit) the shards were
submitted from; the shard count is read from the map itself, so `--hosts` is not
compared on attach, while a changed `remote.hosts` in the request file is a
`request_sha256` mismatch naming `remote`. `--collect-partial` takes such a
map too.

**Worked example: a 135-unit grid** ([#4878](https://github.com/2AMLogic/klayout-tools/issues/4878)).
A job is capped by the whole-job ceiling (`max_job_seconds`, default `3600`
s), and a job's units run back to back at up to `options.timeout_s` each, so
units per job = `floor((3600 - 120) / timeout_s)`. With `timeout_s: 600`
that is 5 units per job, so 135 units need 27 shards, more than Spot capacity
usually gives at once. This is the fleet's ceiling arithmetic, not a client
limit: lower `options.timeout_s` to fit more units per job, or submit in waves.

```bash
klt sim grid.json --backend batch --submit-only --max-units-per-job 5 -o out --format json
klt sim grid.json --backend batch --attach out/batch-shards.json --max-units-per-job 5 -o out --format json
```

At `--attach`, use the same request file and environment and repeat any
`--max-units-per-job`, `--budget-s`, `--max-workers`, or `--pdk-root` overrides.
A `request_sha256` mismatch names the differing fields. For example, a new
deck-list shard map reports `options.max_workers` if the worker count differs.
Older maps may report only `options` or list the overrides to repeat.

*Attaching from another host.* The shard map records the jobs prefix, region,
profile and every shard's `job_id` (never the bucket), and `--attach` reads
only that map plus the request, so no other local state is needed: copy
`batch-shards.json` into an empty `-o` directory on the other host, use the
same request file and overrides, and the same bucket environment, then run
the `--attach` command above. A test attaches from a copied map in an
otherwise empty directory.

*Collecting a partial result.* When a long sharded run is still going (or
Spot interruptions keep restarting shards), `--attach <map> --collect-partial`
returns at once with what has finished:

```bash
klt sim grid.json --backend batch --attach out/batch-shards.json --collect-partial -o out --format json
```

Shards in a terminal state (`done`, `failed`, `timeout`) are collected as in
a plain attach. Any other shard (`running`, `interrupted`, unreadable status,
or one the map records as submitted but never launched, reported `unlaunched`)
is not waited on and never launched: each of its units is `lost_shard`, and
`environment.remote` carries `unfinished_shards[]` (`index`, `job_id`, last
observed `state`), `resumable: true` and `shard_map` (repo-relative when it
lies inside a git repo, absolute otherwise). Each unfinished shard is a
`null` entry in `fleet[]` at its own index, as for unlaunched and lost
shards above. The exit code is `4`
(incomplete). With every shard `done` the report equals a plain `--attach`;
with none done every unit is lost. The map is changed only by collected state,
so a later plain `--attach` (or `--resume`) still finishes the remaining
shards. Without `--attach <shard map>` the flag is refused
(`error.code: "collect_partial_requires_attach"`).

For a split `decks` request the same flags apply, with deck ids in place of
corner points: an unfinished shard's decks are reported `error` with
diagnostic code `batch_shard_unfinished`, and `environment.remote` carries
`unfinished_shards[]` (`index`, `job_id`, `state`, `unit_ids`) and
`resumable: true`. A shard whose job is gone reports `lost_shard`. A shard
whose job the fleet cancelled is one failed shard, in a plain `--attach` and
under `--collect-partial` alike
([#9906](https://github.com/2AMLogic/klayout-tools/issues/9906)): its decks
are reported `error` with diagnostic code `batch_job_cancelled`, the shards
before and after it are collected and merged in request order, the report
(`status: "error"`, exit code `4`) is written as for any other run, and
nothing is re-launched or retried. Under `--collect-partial` a cancelled
shard is terminal, so it is not listed in `unfinished_shards[]`, even when
the map still records it as `submitted` (cancelled before it launched).

Interrupted-shard retry stays with 2am's `reconcile`; the client never
re-launches an `interrupted` job. To lose less work per reclaim, use smaller
shards (`--max-units-per-job`) and `--collect-partial` plus `--resume`.

*Interrupted submit.* If `--submit-only` is killed (for example during a long
`--wait-for-capacity`), the shards not yet reached stay `pending` in
`batch-shards.json`. Re-run the **same** `--submit-only` command: it reuses the
map and submits only the `pending` shards (launched shards are never
resubmitted; a shard stopped in `launching` is not re-launched, and `--attach`
or `--resume` bounds its no-`status.json` wait to 600 s,
[#9100](https://github.com/2AMLogic/klayout-tools/issues/9100)).

*Sibling requests need distinct `-o` directories.* A directory holds one
`batch-shards.json`, so each sharded request needs its own `-o` directory. A
second, different `--submit-only` request into an occupied directory is
refused (`resume_fingerprint_mismatch`, the first map is left untouched);
give it a distinct `-o`, or finish or attach the first request first.

*Attaching one shard.* `--attach <shard job_id>` with the same request and
`-o` dir collects only that shard (found via the `batch-shards.json` there)
and reports just its corners; use the shard-map attach for the merged report.

A **deck-list request** (`decks`, [#3958](https://github.com/2AMLogic/klayout-tools/issues/3958))
is one job with one job id, so it supports the same flow: `--submit-only`
uploads and launches the single deck job and returns the payload above
(`unit_count` = number of decks, `job_ceiling` = the deck job's pre-submit
assessment — see "Deck-list jobs and the fleet's whole-job ceiling"), `--job-status` reads its
state, and `--attach` (below) collects the deck report. A long seeded deck
campaign can therefore detach from the launching session and be collected later.

A deck list that `--max-units-per-job` / `batch.max_units_per_job` splits takes
the **sharded form** instead ([#9978](https://github.com/2AMLogic/klayout-tools/issues/9978)).
`--submit-only` launches one job per slice and returns `sharded: true`, one
`shards[]` entry per slice (`index`, `job_id`, `job_uri`, and its `unit_start` /
`unit_count` over the request's deck order) and `manifest_path` — the
`batch-shards.json` the blocking split run writes (the request digest, the job
location and `deck_slices[]`), under the deck output directory: `-o`, else
`.klt/sim` beside the request. `job_ceiling` is the assessment of the slice with
the greatest time bound, as a sharded corner receipt reports its largest shard.
Nothing is polled or downloaded, and `--job-status <job_id>` reads each slice's
state. A fresh client — a new process, holding nothing of the submitting one —
then runs the original request with `--attach <manifest_path>` and gets the
merged deck report in request order; repeat the overrides that were given at
submit (`--max-units-per-job` above all, as for corners). Omit
`--wait-for-capacity` and `--max-concurrent-jobs`. Attach also ignores their
values in the request file, including values overridden at submit. The
request-identity check also applies to `--collect-partial`. A submitted slice
with no worker status is reported as `unlaunched`. Partial attach collects a
finished job and records it as `collected`. A worker reporting `running` or
`interrupted` counts as launched, so a later submit skips that job.
The `--format text` receipt prints each slice, the map and that `--attach`
command, as it does for corners.

Before the first upload, the submit refuses an effective concurrency cap below
the slice count (`submit_only_concurrency_cap`). It also refuses a
`--report-out` receipt or an implicit attach report (`<outdir>/report.json`
with `-o`) that resolves to `manifest_path` (`batch_shard_manifest_report_out`).
Either report would overwrite the map that a later `--attach` needs.

If a launch is refused, the error lists every unfinished shard by index and
job ID. To finish the submission, **re-run the same `--submit-only` command**
with the same request, split override and output directory. The client reads
the recorded slices and reuses their job IDs. It uploads a `pending` shard
only if its job is absent, and launches an uploaded shard in place. It skips
`launched` and `collected` shards. A shard left in `launching` has an unknown
outcome and the retry reports it for inspection with `--job-status <job_id>`.
Once every shard is launched or collected, the retry returns the sharded
receipt. While waiting for capacity, use `--attach <map> --collect-partial`
to collect finished jobs. A later plain attach collects the whole list.

The cap preflight uses the full recorded shard count on retry. After it
passes, the profile's capacity determines which eligible jobs launch.
A different request or split override in the same output directory raises
`resume_fingerprint_mismatch` before dispatch. Use a separate `-o` for
each request. Before dispatching any shard, the retry checks the recorded job
location and verifies private copies of every missing upload against the map.
It uploads those copies even if the source files change afterward. Older maps
can reuse uploaded jobs when the request pins the bucket or a recorded job
confirms the location. An older map needs input digests to authorize a fresh
upload. [Issue #9979](https://github.com/2AMLogic/klayout-tools/issues/9979).

Collection needs a directory named for each
deck ID. If the shard map, the submitted receipt, or the implicit attach report
would occupy one of those directories, submission fails before upload with
`batch_deck_directory_collision`. Each worker also writes `report.json`, so
that deck ID is reserved even when submission uses the default output directory.
Rename the deck or, for a receipt collision, choose a different `--report-out`
path. The split submit owns its output directory through the last map write.
A concurrent run on that directory fails with
`outdir_locked`. If the initial map write fails, submission stops before any
upload or launch (`batch_shard_manifest_unwritable`). If a later write of
`launching` fails, that shard stays eligible for retry. Other shards can finish
launching. During a capacity refusal, the client waits up to `capacity_wait_s`
and prints the progress messages described in "Capacity refusal and
`batch_no_capacity`". If the wait expires, the submit reports the refusal code,
names the slice and map, and leaves the slice `submitted`.
The submit does not compare a request `engine_version` pin: the receipt
carries no engine version, so `--submit-only` returns it with the pin
deferred to the collection, which compares the collected report's
`environment.engine_version` and fails closed on a mismatch or a missing
version ([#9181](https://github.com/2AMLogic/klayout-tools/issues/9181); see
"Pinning the simulator version"). The pre-submit manifest check (above) still
refuses a pin no published image satisfies.
Under `batch.runner_version_check: "warn"` the deck-list `--submit-only`
payload also carries the pre-launch request-feature diagnostic as a top-level
`diagnostics[]` ([#9032](https://github.com/2AMLogic/klayout-tools/issues/9032));
the key is absent when there is none (see "Request-feature capability check").
A required PDK revision match is not assessed at submit: `--submit-only`
grades nothing, and the `--attach` that collects the job applies its own
`--require-pdk-match` / `models.pdk_expect.stamp_sha256` (repeat the flag for a
flag-only policy; see "Requiring a PDK revision match", issue
[#9399](https://github.com/2AMLogic/klayout-tools/issues/9399)).

`--job-status JOB_ID` makes one `status.json` read and exits `0` whatever
the *job's* state — the exit code describes the read, `state` describes the
job. An old `running` / `executing` record adds one bounded, best-effort read
of the job's `job.json` to bound its `stale` verdict (see `stale` below,
[#9712](https://github.com/2AMLogic/klayout-tools/issues/9712)). The
positional request is optional
([#5810](https://github.com/2AMLogic/klayout-tools/issues/5810)): given, it
supplies the bucket/region/profile; omitted, they resolve from the
`$KLT_BATCH_*` environment and the fleet `batch-fleet.env` (see "Batch
backend" for the resolution order and the no-bucket error):

| Field | Description |
| ----- | ----------- |
| `state` | `pending` (no `status.json` yet — the instance has not booted; not an error), `running`, `interrupted`, `done`, `failed`, `timeout` or `cancelled` |
| `terminal` | `true` for `done`/`failed`/`timeout`/`cancelled` |
| `detail`, `started_at`, `updated_at`, `elapsed_seconds`, `exit_code`, `tool` | As written by the fleet harness; absent ones are omitted |
| `stale`, `stale_seconds` | Derived by `klt`, present only when a non-terminal job's `updated_at` is older than its staleness threshold: `stale: true` and the age of `updated_at` in seconds — the age itself, never the amount past the threshold. The threshold is 900 s (`STALE_AFTER_S`, three heartbeat periods), except for a `running` / `executing` record. The harness writes that record right before it starts the job command, and nothing rewrites it until the command ends, so a unit that legitimately outlives 900 s is the normal reading of a healthy job; for that record — and only once the 900 s rule would already flag it — `klt` reads the job's `job.json` once (bounded, best-effort) and uses the later of 900 s and the submitted `timeout_seconds` plus the harness's 30 s kill grace ([#9712](https://github.com/2AMLogic/klayout-tools/issues/9712)). The budget counts from the record's own `updated_at`, so time spent in the queue, an earlier attempt or a long input fetch spends none of it. A missing, unreadable or malformed `job.json`, or one whose `timeout_seconds` is not a positive integer, keeps the 900 s rule and never fails the status read. `state` is never rewritten — it stays the runner's own value. Absent for terminal and `pending` jobs and when `updated_at` is missing or unparseable; additive, so callers must treat both as optional ([#4616](https://github.com/2AMLogic/klayout-tools/issues/4616)) |
| `never_started`, `unstarted_seconds`, `diagnostic` | Derived by `klt`, present only on a `pending` job (no `status.json`) whose `job.json` is older than 1800 s (`_BATCH_PROVISION_SLACK_S`): `never_started: true`, the `job.json` age in seconds, and the same "never started" message `--attach` prints. Additive; treat all three as optional ([#5332](https://github.com/2AMLogic/klayout-tools/issues/5332)) |
| `progress` | Optional object the runner publishes into `status.json` while a job runs, e.g. `{"sim_time_s": 1.5e-6, "stop_time_s": 1e-5}` (simulated time reached, and the target stop time when known). Passed through verbatim and additive: omitted when the runner publishes none, so callers must treat it as optional ([#4291](https://github.com/2AMLogic/klayout-tools/issues/4291)) |
| `instance` | `instance_type`, `region`, `lifecycle`, `spot`, ... when published. The instance's cloud identity (`instance_id`, `availability_zone`, `ami_id`) is never forwarded, and there is no `instance` block at all when `status.json` carries none of these fields ([#9187](https://github.com/2AMLogic/klayout-tools/issues/9187)) |
| `exit_reason` | Additive (#4964). Present only when the job ended with a `klt sim` verdict exit (3 or 4) and its `report.json` was collected (on `--attach`/blocking runs, and on `--job-status` via one bounded read of `outputs/report.json`; skipped for non-terminal jobs and when the report is unreadable): `{exit_code, report_status, nothing_checked, nothing_checked_reasons, message, units}`. `units` (#5019) is `{total, by_status, first_not_passed}` — counts by unit status and the first 5 non-passing units with their first diagnostic `code`/`message`. `message` states the cause was the `klt sim` verdict, not the whole-job ceiling (a ceiling kill reports `state: timeout`, exit 124). Explains e.g. an op-only request (no measurements) whose corners pass but whose job state is `failed` / `job command exited 4`. |

**An absent `stale` is not proof that the job is alive.** `stale` describes
the *record*, and `status.json` is written at state transitions only: during
execution `updated_at`, `elapsed_seconds` and `detail` stay frozen whether
the flag is set or not, and `progress` appears only when the runner publishes
one. A job inside its budget whose instance was lost without writing a
terminal state reads exactly like a healthy one. Two things widen that
window further. `job.json`'s `timeout_seconds` is the job's whole-job bound —
the serial worst case `options.timeout_s × units + 120`, or a stated
`batch.job_timeout_s` — so on a multi-unit job a lost instance is not flagged
until that bound has passed, not after 900 s. And the harness clamps a
submitted timeout above the fleet's whole-job ceiling
(`batch.max_job_seconds`) down to it, so a job killed at the ceiling is not
flagged until the *submitted* timeout has passed. The flag also says nothing
about artifact upload: the harness uploads `outputs/` before it publishes the
terminal state, so the record stays frozen for that upload after the command
has ended. To call a job lost, read `stale` together with the live instances
`klt sim --list-jobs` reports. (Harness behaviour as of 2am `0a4d0f9c1`,
2026-12-10.)

An unknown job id (no `job.json` under the prefix) is an error envelope with
`error.code: "batch_job_not_found"`; a malformed id is
`"batch_job_id_invalid"`. Reading an `interrupted` job re-launches nothing —
2am's own `reconcile` does that.

`--cancel JOB_ID` ([#4351](https://github.com/2AMLogic/klayout-tools/issues/4351))
cancels one fleet job through 2am's `batch-fleet-provision.sh
cancel <job-id> --apply` — the fleet-side primitive
([2AMLogic/2am#6502](https://github.com/2AMLogic/2am/issues/6502)) that marks
the job's `status.json` `cancelled`, writes its end record, and only then
terminates its pending/running instances. That order is load-bearing:
terminating first would read as `abandoned` to the fleet's `reconcile` and
get the job re-launched, which is why `klt` never issues the AWS calls
itself. The job's S3 prefix and partial results are left in place. Like
`--job-status` it needs no request file; on success it exits `0` with:

| Field | Description |
| ----- | ----------- |
| `schema_version` | `1` |
| `job_id`, `state` | The cancelled job; `state` is `"cancelled"` |
| `bucket`, `region`, `job_uri` | Where the job lived |
| `warnings` | Additive: the fleet script's stderr lines (bucket redacted), only when it warned — e.g. an instance it could not terminate |
| `unterminated_instances` | Instance IDs the fleet script reported it could not terminate, listed once each in warning order. Present only when a warning names an affected instance. |

**A cancelled job can still hold capacity.** The job is marked `cancelled`
even when a termination call fails, but that record is bookkeeping, not a
capacity release ([#9724](https://github.com/2AMLogic/klayout-tools/issues/9724)).
A failed terminate is only a warning to the fleet script (it discards the EC2
error and exits `0`; 2am `37359dbb6`, 2026-12-10), so an instance it could not
terminate keeps running and keeps counting against the fleet's shared vCPU
budget ([#4103](https://github.com/2AMLogic/klayout-tools/issues/4103)) until
it leaves the fleet's active inventory — the pending and running instances
`klt sim --list-jobs` reports. Until then other jobs' launches can be refused
with `batch_no_capacity`, and klt has no reliable estimate for when the
instance leaves: it adds no polling or timeout of its own.
Check the reported IDs with the printed `klt sim --list-jobs` command. It
retains the original request path when supplied and sets `KLT_BATCH_PROFILE`
and `KLT_BATCH_REGION` to carry the cancellation's destination into the
inventory check even if the fleet config changes. If the client leaves
region selection to the provisioner, the text uses the region from the
provisioner's cancel header when available. Otherwise, ask a fleet captain
or administrator to confirm the fleet region and substitute it for
`<confirmed-region>` before running the command.

If an instance is still listed and you need the capacity, the client cannot
reclaim it: a submitting role is not permitted to terminate instances, and
the fleet's `cancel` stays an administrator or captain action
([2AMLogic/2am#7044](https://github.com/2AMLogic/2am/issues/7044)). Give a
fleet captain or administrator the job ID, the instance IDs and the resolved
fleet profile and region, and ask for an authorized cancel. The text output
prints the IDs, profile and any known region. Under `--format json` the
envelope carries the job ID, instance IDs and the client-resolved `region`,
which can be `null` when the provisioner selects the region. The profile is
the one the same request, `KLT_BATCH_PROFILE` or the fleet config selects.

**A cancelled job can come back `running`.** `cancelled` is a fleet-side
marker, not a lock ([#9375](https://github.com/2AMLogic/klayout-tools/issues/9375)):
`klt` keeps no record of a cancel, `state: "cancelled"` lives only in the
job's `status.json`, and it holds only while nothing overwrites that file.
What the fleet scripts confirm (`batch-fleet-provision.sh` and the in-guest
runner `batch-fleet-harness.sh`; 2am `b962ec7c3`, 2026-12-07): the runner
rewrites `status.json` with its own state at each of its transitions, so an
instance the cancel could not terminate can write `running` back over the
marker, and the cancel re-asserts its marker once, right after the terminate
calls, and never again. A job that still reads `cancelled` is never
relaunched (`reconcile` closes it and `launch` refuses it), but a job with no
live instance whose `status.json` says `interrupted`, or `running` with an
`updated_at` past the fleet's stale window, is a *lost job* that `reconcile
--apply` re-runs from scratch on a new instance. A cancelled job can
therefore be reported `running` again, above all when `--cancel` warned that
it could not terminate the instance. *Not confirmed:* that this is what
relaunched the job in #9375 — the relaunch was not traced. After a cancel, do
not treat exit `0` as the end: re-read `klt sim --job-status <job-id>` and
`klt sim request.json --list-jobs` (the same request file) until the job has
no live instance and its status is terminal — `cancelled`, or
`done`/`failed`/`timeout` if the instance ran to its end anyway. Until then
the job can still come back: while its only instances are terminated ones
`--cancel` is refused as having nothing to cancel
(`batch_cancel_nothing_to_cancel`), so keep polling and cancel again once an
instance reappears. On a job that is back to `running`, `stale: true` /
`stale_seconds` is the wedge signal: `state` says `running` whether the job
is working or wedged, and only the age of `updated_at` tells them apart. A
job still inside its own `timeout_seconds` budget is deliberately not
flagged, though, so keep polling past it (see `stale` above).

A job with nothing live to terminate (already finished, already cancelled,
or unknown to the fleet tag) fails with `error.code:
"batch_cancel_nothing_to_cancel"`; any other script failure surfaces its
bucket-redacted stderr. A job that was **accepted into the queue but never
provisioned** (`--job-status` reads `state: "pending"` — for example after a
`--wait-for-capacity` budget ran out) is cancelled like any other on a fleet
provisioner since 2am#8954: with no instance to terminate only `status.json`
is marked `cancelled`, and no later launch of the job can create an instance.
An older provisioner refuses it with the code above instead
([#8359](https://github.com/2AMLogic/klayout-tools/issues/8359)): its cancel
verb short-circuits before the `status.json` write that would keep
`reconcile` from later launching it, so the client cannot withdraw a queued
job, and `klt` never writes `status.json` itself. After that refusal, klt adds
`error.hint` if `status.json` explicitly reports `pending`, or if S3 confirms
that `status.json` is missing and `job.json` exists. The hint explains that
only the fleet can keep the queued job from launching later. Other states and
inconclusive reads (including access errors and malformed JSON) produce the
plain refusal. It has the same `error.code` and exit code in either case.
The text format prints the plain message line. Before applying a cancellation,
klt checks that the resolved bucket and jobs prefix match the provisioner's literal
`BATCH_JOB_BUCKET` and `BATCH_JOBS_PREFIX` in the adjacent `batch-fleet.env`.
If it cannot confirm the match, it exits before invoking the provisioner.
`--cancel` conflicts (exit `2`) with `--dry-run`, `--submit-only`, `--wait-for-capacity`, `--attach`, `--job-status`, a
non-`batch` `--backend`, and `--batch-set`. Cancelling a sharded
`--submit-only` run takes one `--cancel` per shard job id (a shard-map form
is future work). A cancelled job read with `--job-status` reports
`terminal: true, known_state: true`; `--attach <job id>` or a blocking run on
one fails fast with `error.code: "batch_job_cancelled"` instead of waiting on
or collecting a job whose results will never come. `--attach <shard map>` on
a split `decks` request reports a cancelled shard on its own decks and keeps
the other shards' results ("Collecting a partial result",
[#9906](https://github.com/2AMLogic/klayout-tools/issues/9906)).

**List jobs on the fleet.** Run `klt sim --list-jobs --format json` to see
which jobs have pending or running instances and how much capacity is available.
The command calls the provisioner's `status --json` once, using the same fleet
configuration as `--job-status`. An optional request supplies batch configuration.
A staged job without an instance is invisible until the fleet allocates one.

| Field | Meaning |
| --- | --- |
| `schema_version`, `observed_at` | Version 1 and the observation time reported by the fleet. |
| `fleet` | `instance_count`, `instance_cap` and their difference `instance_headroom`. `vcpus_in_use`, `vcpu_budget` and `vcpu_headroom` describe the shared vCPU budget. An unconfigured budget yields null for the budget and its headroom. |
| `jobs[]` | Each group has a `job_id`, an `instance_count`, its earliest `launched_at` and the individual `instances`. Instances without a job tag appear together under a null job ID. |
| `jobs[].instances[]` | Each row gives the instance `id`, `type`, `az`, `state`, `lifecycle`, `launch_time` and nullable `image_profile`. |

Groups are ordered by earliest launch and then by job ID, with untagged
groups last on ties. An empty fleet returns `jobs: []` and the capacity figures.
If the inventory read fails, or the provisioner lacks JSON status support, the
command exits with `batch_fleet_status_unreadable`. The command conflicts with
`--dry-run`, `--submit-only`, `--wait-for-capacity`, `--attach`, `--job-status`,
`--cancel`, `--op-lint`, `--pdk-root`, `--batch-set` and non-batch backends.

**Progress and unit counts.** The fleet's `status.json` is written at state
transitions only and carries no completed/total unit count; `outputs/` is
uploaded only after the job ends, and `klt` does not estimate progress from
elapsed time. A simulated-time `progress` object appears in the status payload
only if the runner publishes one; the client side is a passthrough, so a runner
that does not write it leaves the field absent (runner dependency tracked on
[#4291](https://github.com/2AMLogic/klayout-tools/issues/4291)).

`--attach` on a job that has a `job.json` but no `status.json` after 120 s
(the launch was refused, e.g. `batch_concurrency_cap`, or never issued) prints
one stderr line naming the job as never started. It only reports: polling
continues to its normal timeout.

`--submit-only` also writes the [submit receipt](#submit-receipt-and-client-termination-3065)
(`batch-receipt.json`, `state: null`) into the artifacts directory, so the job
id survives the caller; a sharded submit, corners or a split deck list alike,
writes the shard map instead, which holds every shard's job id. Collecting a
finished `--submit-only` job's report is
`--attach`, below: the full flow is `--submit-only` → `--job-status` (repeat) →
`--attach <job_id>`, and an `interrupted` job is reported, never re-launched.

### Waiting, job id, and re-attaching ([#2978](https://github.com/2AMLogic/klayout-tools/issues/2978))

Unsharded `--attach <job_id>` checks the supplied request against the
`request_sha256` in `<artifacts_dir>/batch-receipt.json` when that receipt is
for the same job id. New corner receipts also record `netlist_sha256`, the
SHA-256 of the top-level input deck before dispatch. Changing the request or
the deck at the same path raises `resume_fingerprint_mismatch` before
collection. Older receipts verify the request JSON only. No receipt, or a receipt for another job id, proceeds unchanged
([#4971](https://github.com/2AMLogic/klayout-tools/issues/4971)).

The wait for a batch job is bounded by **`batch.poll_timeout_s`** (table
above). Its default is the fully-serial worst case, so a many-unit request
with a large `options.timeout_s` can wait hours; set `batch.poll_timeout_s`
explicitly when you want a tighter bound. On overrun every unit is reported
with a `batch_poll_timeout` diagnostic and `environment.remote.job_id`
names the job, which may still be running on the fleet.

When AWS reports a transient credential lookup or EC2 metadata failure, the
batch client retries the same input upload, `job.json` upload, or output
download up to twice. It waits 1 second before the second attempt and 2 seconds
before the third. This applies to single jobs and deck lists even when
`--wait-for-capacity` is unset. Launch requires both uploads to succeed.
If a status read fails because of credentials, polling checks again at the next
interval. The poll timeout and interrupted-job grace period continue to run.
A credential failure from the provisioner itself stops the launch attempt
because the fleet may have accepted it.

If the fleet reports `done` and the download still fails, the error names the
completed job. A credential failure at this stage has code
`batch_collect_credentials`. Run `klt sim <request> --backend batch --attach
<job_id>` with the original request to collect its outputs. For a split request,
use its `batch-shards.json` path as the attach argument.

While it waits, `klt sim` writes progress to **stderr only** (so
`--format json` stdout is unchanged):

```
klt sim: batch job klt-sim-1a2b3c4d5e6f launched; re-attach with `klt sim <request> --backend batch --attach klt-sim-1a2b3c4d5e6f`
klt sim: batch job klt-sim-1a2b3c4d5e6f state=running elapsed=0s
```

The first line appears as soon as the launch succeeds, so a caller killed by
an outer wall-clock limit still knows which job it left behind. The state line
repeats on every `status.json` state change and otherwise every 5 minutes.

`klt sim <request> --backend batch --attach <job_id>` resumes such a job:
it does not stage, upload, or launch anything, polls until the job is
terminal (or `batch.poll_timeout_s` elapses), and collects and grades it
exactly as the original invocation would have. Pass the **same request** the
job was submitted from — the request supplies the unit list and the
measurement limits; it is not re-uploaded. A job id with no `job.json` in the
bucket fails with exit `1` and `error.code: "batch_unknown_job"`. That code is
reserved for a plain "not found" answer: a lookup that fails any other way
(expired or missing credentials, `AccessDenied`, S3 throttling, a timeout) is
reported as a `batch backend failed: …` error carrying the AWS CLI's message,
never as `batch_unknown_job`, so it is not mistaken for a job that was never
submitted. `--attach` applies to a single-job `batch` run only: it is refused
for other backends, for sharded (`hosts > 1`) runs, and with `--batch-set` or
`--submit-only`.
For a deck-list request, `--attach` returns the same deck report a blocking
run would (unit trees installed under the outdir, `environment.remote` filled
in). Before polling the job, `klt` compares the requested deck IDs, in
order, with the job's submitted request (`inputs/request.json`). When the
job produces a deck report, `klt` also compares its unit IDs with the
requested IDs while the artifacts are still in a temporary directory.
Either mismatch returns `error.code: "attach_request_mismatch"`
and preserves every file under the outdir
([#9140](https://github.com/2AMLogic/klayout-tools/issues/9140)). One shard of
a split deck list, attached by its job id with the whole request, therefore
leaves the other shards' unit directories as they are; collect a split run
through its shard map (`--attach <batch-shards.json>`). A job whose submitted
request cannot be read, or is not a deck-list request, is not attached
either: it fails with `batch backend failed: …`, likewise before the outdir
is touched. `--resume` is refused with `--submit-only` and `--attach`.
`--wait-for-capacity` is refused with `--attach` (attach launches nothing, so
there is no capacity to wait for) but combines with `--submit-only`.

### Capacity refusal and `batch_no_capacity`

When 2am's `batch-fleet-provision.sh launch` finds no Spot capacity in any
pool — after its own short internal retry loop (`BATCH_LAUNCH_RETRIES`, a
2am setting `klt` does not control) — the request fails with exit `1` and,
under `--format json`, an error envelope carrying a stable
**`error.code: "batch_no_capacity"`**
([#2721](https://github.com/2AMLogic/klayout-tools/issues/2721); the optional
`error.code` field is defined in [docs/json-contract.md](../json-contract.md)
"Error shape"):

```json
{
  "schema_version": 1,
  "error": {
    "command": "sim",
    "message": "batch backend failed: batch-fleet-provision.sh launch failed (exit 1): error: no capacity in any of the 30 pools after 3 attempt(s) — ...",
    "code": "batch_no_capacity"
  }
}
```

A full [shared vCPU budget](https://github.com/2AMLogic/klayout-tools/issues/4103)
(`BATCH_MAX_VCPU`) or a full profile slice such as `BATCH_SIMLONG_MAX_VCPU`
produces provisioner exit `75` and client code `batch_no_capacity`. A refusal
naming the [fleet instance cap](https://github.com/2AMLogic/klayout-tools/issues/2917)
(`BATCH_MAX_CONCURRENT_INSTANCES`) keeps its own code, `batch_concurrency_cap`.
Other exit-`75` launch refusals receive `batch_no_capacity` even if their
wording changes. Both codes support the same retry options.

The client also recognizes the Spot pool shortage message shown above and
the older exit-`1` vCPU and concurrency refusal messages. Unrecognized
exit-`1` failures stop immediately.

`batch.capacity_wait_s` opts into waiting instead of failing. With a positive
budget, a `batch_no_capacity` or `batch_concurrency_cap` refusal re-invokes `launch` for the **same
job id** after a jittered exponential backoff (about 30 s, doubling, capped at
10 min, each delay drawn from 50–100 % of its nominal value and never past
the remaining budget) until the budget elapses; then the request fails with
the same code, its message noting how many attempts were
made. Things worth knowing:

- **The wait is not charged to `batch.poll_timeout_s`.** The poll clock
  starts only once a launch succeeds.
- **Re-launching is safe.** A refused launch starts no instance and closes any
  launch record it opened (2am's `cmd_launch` writes a `start` record and its
  matching `end` on the Spot-shortage path; the concurrency-cap check runs
  before any record is opened), and 2am's own Spot-interruption `reconcile`
  already re-launches under an existing job id. The uploaded `job.json` and
  `inputs/` are reused, never re-uploaded.
- **The budget is per `launch` call for a single job, and per shard or per
  run for a sharded one** ([#4018](https://github.com/2AMLogic/klayout-tools/issues/4018),
  [#8558](https://github.com/2AMLogic/klayout-tools/issues/8558)). Which one
  depends on how the run dispatches its shards:
  - **Every shard in flight at once** (no `batch.max_concurrent_jobs`, or a cap
    at or above the shard count): the fleet's instance and vCPU caps are shared
    with every other client, so a sharded run (`remote.hosts > 1`) launches one
    job per shard and all shards draw on **one** `capacity_wait_s` deadline
    measured from the start of the run; a shard that starts after it is spent
    makes a single launch attempt.
  - **A cap below the shard count** (`--max-concurrent-jobs K`, K < shards):
    the remaining shards start as earlier ones finish, so each shard's budget
    starts **when its own launch does**, however long the run has already been
    going. A shard that meets a refusal waits out the full `capacity_wait_s`
    whatever came before it -- an earlier shard spending the budget no longer
    costs a later one its retry.

  In both cases a shard whose budget runs out is first re-launched in the
  run's capacity-retry passes (`--capacity-retries`, default `3`,
  [#9725](https://github.com/2AMLogic/klayout-tools/issues/9725); see
  "Submitting a set of requests" below) and, still refused after them, is
  reported as a `lost_shard` (see "Fleet sharding" below) whose message
  carries the refusal code (e.g. `[batch_concurrency_cap]`), not a
  request-level `error.code` -- its sibling shards' results are kept, the run
  exits non-zero, and the shard stays `submitted` in `batch-shards.json` for
  `--resume` to launch. When a launch is refused and will be retried, the
  client prints `klt sim: waiting for capacity: K of M shards pending, W
  waiting on a launch (last refusal: <code>)` on stderr if the waiting set
  has changed since the last report. For an unchanged set, repeat reports are
  at least five minutes apart. If one shard launches and another starts
  waiting, the client reports the new waiter immediately even if W stays the same
  ([#9976](https://github.com/2AMLogic/klayout-tools/issues/9976)). For a
  split `decks` request the same line ends by naming each waiting slice with
  its own refusal code and the budget its launch draws on: `... (last
  refusal: <code>); waiting: shard <i> (<job id>) [<code>, capacity wait
  budget <N>s], ...`. **Every refusal that ends a shard's
  launch is named on stderr**, including one raised with no budget left to
  wait: `klt sim: shard <i> (<job id>): launch refused [<code>] -- <why nothing
  was waited for>; shard left submitted, not launched` -- and a run that ends
  with such shards closes its launch progress with `klt sim: shards N/M
  launched, ..., K never launched, ...` instead of a line that reads `0
  pending`. A split `decks` request prints the heartbeat and that terminal
  line (a refused slice is still reported on its own decks, and the other
  slices' units are kept), not the launch-progress lines.
- **Interrupting a sharded run still reports.** SIGINT/SIGTERM while shards
  run (or wait) writes the report for the shards that finished; every other
  shard is a `lost_shard` ("interrupted by client"), `environment.remote.interrupted`
  is `true`, and `batch-shards.json` stays resumable. A shard whose launch was
  refused is recorded as `submitted`, so `--resume` launches it instead of
  polling for a `status.json` that never appears.
- **Fan-out:** several requests can be submitted at once with `--batch-set`
  (below).
- **`--wait-for-capacity SECONDS`** ([#3564](https://github.com/2AMLogic/klayout-tools/issues/3564))
  sets the effective `batch.capacity_wait_s` from the command line, for callers
  who do not own the request file. It takes a finite number `>= 0` and **wins
  over** the request field (`--wait-for-capacity 0` forces a single attempt even
  if the request asks for a wait). It applies to the blocking path and to
  `--submit-only`; an invalid value is refused before any S3 write, like the
  request field. It requires the `batch` backend and is refused with `--attach`,
  `--job-status`; with `--batch-set` it is applied to every member request and
  coexists with `--capacity-retries`. It applies to deck-list requests too. On expiry the run fails with the existing `batch_no_capacity` /
  `batch_concurrency_cap` code. `--submit-only`'s reported `request_sha256`
  covers the request with every override folded in **except** the
  submission-only `batch.capacity_wait_s` and `batch.max_concurrent_jobs`
  (they never change what a shard computes), so a shard map submitted with
  `--wait-for-capacity` still attaches without repeating it.
- **`$KLT_BATCH_CAPACITY_WAIT_S`** ([#9930](https://github.com/2AMLogic/klayout-tools/issues/9930))
  is the environment-wide default for the budget: a block harness that
  drives `klt sim` from many repositories sets it once per environment
  instead of passing `--wait-for-capacity 600` on every call. Resolution
  order is `--wait-for-capacity` > `batch.capacity_wait_s` >
  `$KLT_BATCH_CAPACITY_WAIT_S` > `0`, so an explicit `0` from the flag or
  the request still forces a single attempt. A command-list request has no
  flag to put first: `--wait-for-capacity` is refused for it (exit `1`,
  `--wait-for-capacity does not apply to command-list requests`, whatever
  the variable holds), so `batch.capacity_wait_s` > the variable > `0`
  decides, and a command list that outwaits the budget comes back as an
  exit-`4` report with a `batch_no_capacity` unit diagnostic, not the
  exit-`1` envelope (see
  ["Driving `klt sim` from a block harness"](#driving-klt-sim-from-a-block-harness)).
  The variable is read -- and
  validated -- only when it is the value selected: a set value must be a
  finite number `>= 0` of seconds (blank counts as unset), else the submit
  is refused before any S3 write with
  `$KLT_BATCH_CAPACITY_WAIT_S must be a non-negative number of seconds (got ...)`.
  Under `--batch-set` that check covers every member that will launch,
  corner sweeps, deck lists and command lists alike, before any member
  submits (`batch_set_preflight_failed`, nothing written).
  The setting applies to new `klt sim` batch submissions, including
  `--submit-only`. A dry run, job status, listing, cancellation, or attach
  can proceed independently of the setting. A corner-sweep or deck-list
  report gives this budget the source `"env"` in
  `environment.remote.capacity_wait` or the corresponding `fleet[]` /
  `shards[]` entry (see "Three budgets, and the fleet's whole-job ceiling").
  See
  ["Driving `klt sim` from a block harness"](#driving-klt-sim-from-a-block-harness)
  below for the submit contract a harness builds on.

### Submit receipt and client termination ([#3065](https://github.com/2AMLogic/klayout-tools/issues/3065))

Right after `launch` succeeds — before the first poll — the client writes
`batch-receipt.json` into the artifacts directory (`options.artifacts_dir`,
default `<request dir>/.klt/sim`; a sharded run writes
`batch-receipt-<job-id>.json` per shard). It holds `job_id`,
`jobs_prefix`, `region`, `profile`, `launched_at` (UTC),
`allocation_confirmed` (present as `true` when the launch summary or the
fleet inventory confirmed an instance for this job;
[#9993](https://github.com/2AMLogic/klayout-tools/issues/9993)),
`request_sha256`,
`netlist_sha256` (present only when a netlist digest is recorded),
`netlist_closure` (present only when the include closure was keyed, see
[Netlist digest scope](#environmentnetlist_closure_scope-issue-8400) below),
`unit_count`, `units_sha256` and `state`. `unit_count` is the number of
dispatched units ([#5350](https://github.com/2AMLogic/klayout-tools/issues/5350));
`units_sha256` is the ordered digest over the dispatched units' corner ids,
present only when every dispatched point carries one
([#7208](https://github.com/2AMLogic/klayout-tools/issues/7208)). `state` is
`null` until the job reaches a terminal state, so a receipt
that still has `state: null` means the client died (or timed out polling) while
the job was in flight — the job id there is the one to look up before
resubmitting. A receipt that cannot be written is a stderr warning, not a
failed sweep. `--format json` stdout is unchanged.

**`--resume` re-attaches through the receipt, and resubmits a spent job.** On
an unsharded request, `--resume` re-attaches to the `job_id` the receipt
records when its `request_sha256`, `unit_count`, and (when recorded)
`netlist_sha256` and `netlist_closure` match the run about to be
dispatched ([#5350](https://github.com/2AMLogic/klayout-tools/issues/5350),
[#8400](https://github.com/2AMLogic/klayout-tools/issues/8400));
any mismatch, or no receipt, submits afresh. When the run resumes a **partial
slice** of the expanded grid -- a subset of the points dispatched as explicit
points through the single-job path -- a fourth criterion applies: the
receipt's `units_sha256` must equal that slice's ordered-unit digest, because
the unit count alone cannot distinguish two same-sized slices
([#7208](https://github.com/2AMLogic/klayout-tools/issues/7208), merged as PR
#7228). A receipt written before that field carries no `units_sha256`: a
whole-grid `--resume` of it still re-attaches, but a partial one is not
re-attached -- the run submits afresh, a billable new job rather than a
re-attach. A recorded job that has no usable
result -- outputs gone, a terminally `failed` job, or one still `interrupted`
after Spot reclaimed it -- is **submitted again under a new job id**, and the
fresh launch rewrites `batch-receipt.json` with it
([#5459](https://github.com/2AMLogic/klayout-tools/issues/5459)). Because the
prior run already waited out `batch.interrupted_grace_s`, the re-attach reports
a still-`interrupted` job after about one poll instead of burning another full
window; `batch.interrupted_grace_s: 0` (grace disabled) keeps its unbounded
wait. At most one resubmit per invocation: if the fresh job is itself reclaimed
past the (full) grace, the run ends with `batch_job_interrupted` naming the
*new* job id. As with a shard, resubmitting an interrupted job risks billing it
twice should the fleet's `reconcile` later re-launch the old one; the exposure
is bounded by the grace the first run already waited. A `batch_poll_timeout`
job is never resubmitted -- it may still be running on the fleet.

**Terminating the client does not cancel the job.** The fleet has no cancel
primitive, so a SIGINT/SIGTERM during the wait prints one stderr line naming
the job id, bucket and region and stating that the job is left running, then
exits nonzero with `error.code: "batch_client_interrupted"`. The receipt stays
in place with `state: null`. Previous signal handlers are restored after the
wait, and signals outside the wait behave as before.

### Submitting a set of requests (`--batch-set`, [#2869](https://github.com/2AMLogic/klayout-tools/issues/2869))

A campaign of N independent `backend: batch` requests can be submitted in one
command instead of N invocations that each back off alone:

```bash
klt sim --batch-set a.json b.json c.json --max-in-flight 4 -o out/ --format json
```

- **Member directories.** Each member writes into its own directory under
  `-o`, named after its request file's stem: a trailing `.request.json` is
  stripped (the usual request naming convention, so `foo.request.json` ->
  `out/foo/`), otherwise only the last filename suffix is stripped
  (`foo.sim.json` -> `out/foo.sim/`). Without `-o` the directories live under the
  single-request default (`.klt/sim/<stem>/` next to each request file). A
  repeated stem gets the member's index appended (`foo-1`) so two members
  never share a directory or an output lock.

  **Across versions.** Through klt 0.9.2, only the last suffix was stripped:
  `foo.request.json` wrote to `out/foo.request/`. After 0.9.2 it writes to
  `out/foo/`; `foo.sim.json` writes to `out/foo.sim/` in both versions.
  Since 0.8.0, `set-manifest.json` has recorded each member directory in
  `requests[].dir`. Append `report.json` to that path for a collected member,
  or read its full report path from `requests[].report` in the completed
  aggregate envelope. When `-o` is relative, resolve these paths from the
  directory where the batch-set command ran.

  A member refused with `not_launched` after it received a job ID also
  records `requests[].expected_report`. This path may become readable after
  a later collection. Before using it, match the file’s remote job ID or
  fleet job IDs to that member’s `job_ids`. The original refusal keeps
  `report: null`.
- **Netlist identity.** For each corner batch job, collection compares the
  runner's `environment.netlist_sha256` with the exact staged `netlist.cir`
  bytes, including rewritten include paths. A mismatch rejects the result
  and marks that set member as an error (exit code 4). Older runners that
  omit the digest remain supported. The outer report records the original
  request netlist's digest.
- **Bounded in flight.** At most `--max-in-flight` requests (default **4**)
  run at once -- submit, launch, and poll; the rest queue and start as slots
  free. The bound is a client-side politeness knob, not the fleet's cap.
- **Capacity refusals.** Each request runs the ordinary batch path, so
  in-request waiting is `batch.capacity_wait_s` (above) via
  `sim_batch.launch_job`. A refusal that still reaches the set carries its
  `error.code` (`batch_no_capacity` / `batch_concurrency_cap`) and appears in
  `refused_codes`. `--capacity-retries N` (default `0`, off -- the set's own
  re-submit; a sharded member's in-request retry is on by default, next
  paragraph;
  [#3520](https://github.com/2AMLogic/klayout-tools/issues/3520)) additionally
  re-submits such a request up to `N` more times with doubling backoff
  (5s, 10s, ...). Only those two codes are retried -- never another failure,
  and never on local ngspice. The same passes cover a job that stayed
  `pending` past the whole `--wait-for-capacity` budget ("Stuck or
  interrupted members" below;
  [#9993](https://github.com/2AMLogic/klayout-tools/issues/9993)). A
  poll timeout qualifies when the job has exceeded the launch budget. A unit
  reporting a capacity refusal qualifies even between scheduler polls or with
  only a request-level wait budget. For both capacity refusal codes and poll
  timeouts, the worker confirms that each outstanding job is still queued.
  It checks for an explicit pending state, or a missing `status.json` with an
  existing `job.json`, and reads the fleet instance inventory to confirm no
  instance is allocated. A successful launch can precede the first harness
  status write; an acknowledged launch stays under observation during boot.
  The client saves positive allocation evidence by job ID in the submit receipt
  or the shard's `batch-shards.json` entry. An instance seen while checking
  another request on the same fleet counts, even if the owning member already
  returned or the shard attaches later and subsequent inventories omit it.
  This includes launches made by `--submit-only` and by a shard retry. A
  re-attached shard checks that evidence again before every paid launch
  attempt, including after a capacity refusal's backoff and after waiting for
  a subprocess slot, and keeps polling the original job once an instance has
  been identified.
  On `--resume` the worker keeps a
  confirmed job even if its harness still reports `pending` or the fleet
  inventory temporarily omits its instance.
  After each shard cancellation, the worker rechecks the next shard before
  cancelling it. If that shard has started, the member keeps its job ID for
  recovery and stops the retry. When a sharded corner or deck request has
  collected results from a completed sibling, the next pass reuses those
  results and submits only the unfinished units. A deck resume with one batch
  job left retries that job on its own. Before reusing a partial result, the
  worker checks the request document, including options the fingerprint omits
  such as `options.ngspice_init`, together with the corner checkpoint
  fingerprint or, for decks, the contents of the decks, declared inputs and
  staged includes. A change during backoff ends the retry with
  `resume_fingerprint_mismatch` before a replacement is submitted or a corner
  checkpoint is written. A deck file edited after that check is caught too:
  its staged copy, the bytes that are uploaded, must match the digest the
  check recorded, or the retry ends with the same code before anything is
  uploaded.
  If the state or fleet inventory is unreadable, the worker preserves the
  job and keeps its ID in the member entry. Before each re-submit the
  worker requires a provisioner with an atomic `cancel-queued <job id> --apply`
  operation. It must refuse if a launch or allocation won the race, prevent a
  later launch of a withdrawn job, and return JSON with the matching `job_id`
  and `state: "cancelled"` on success. A provisioner that only offers manual
  `cancel` cannot perform this retry, and the client never substitutes that
  verb, which also terminates a running instance. The fleet side is tracked in
  [#10053](https://github.com/2AMLogic/klayout-tools/issues/10053), so a stall
  retry is client groundwork until a compatible provisioner revision is
  verified. Against a provisioner whose parser answers `unknown argument:
  cancel-queued` (error code `batch_cancel_unsupported`) a member whose run
  raised a capacity refusal is still re-submitted, as before this verb, and
  the refused job stays queued for `klt sim --cancel <job id>`. Cleanup of
  that earlier job does not consume or veto a later retry. A returned
  report that carried a refusal or a poll timeout ends the pass instead. Either
  way a notice on stderr names the jobs left queued, and the member retains
  the outstanding IDs.
  After confirmed withdrawal, the worker announces the pass on stderr
  (`klt sim: <request>: batch job <id> did not launch within <N>s (still
  pending); cancelled <id> and re-submitting the member (retry 1 of 3) in
  5s`) and the entry carries an additive integer `capacity_retries` -- how
  many fresh attempts started, present only when at least one did. If the
  fleet cannot confirm cancellation, the member ends in error with the
  outstanding job IDs for recovery. Its error carries the fleet's refusal
  code, or `batch_cancel_failed` when the fleet supplied no code. An
  interruption during backoff leaves that retry unspent.

  On a **sharded single request** (`remote.hosts > 1`, or a split job)
  `--capacity-retries N` ([#5567](https://github.com/2AMLogic/klayout-tools/issues/5567))
  recovers shards lost to a capacity refusal inside the same invocation: once
  every other shard has finished and released its instance, the shards lost
  with `batch_no_capacity` / `batch_concurrency_cap` are launched again, in up
  to `N` further passes with doubling backoff (5s, 10s, ...), each pass with a
  fresh `--wait-for-capacity` budget. The already-submitted job of each such
  shard is launched (nothing is submitted twice, so `batch-shards.json` and a
  later `--resume` stay consistent). A recovered shard reports its real
  corners in global order with no `lost_shard`; a shard still refused after
  `N` passes is reported exactly as before and stays resumable. Shards lost
  for any other reason are never retried, and an interrupt during a backoff
  returns the partial report. An unsharded single job has nothing to retry.

  **Default `3`** (`batch.capacity_retries`;
  [#9725](https://github.com/2AMLogic/klayout-tools/issues/9725)). A sharded
  request that sets neither the flag nor the field re-runs its
  capacity-refused shards in up to three further passes: a refusal often
  comes from the run's own earlier shards holding the shared vCPU budget,
  which frees as they finish -- the condition a retry pass waits for. A run
  whose shards stay refused therefore reports them `lost_shard` later than a
  single pass would: up to 35 s of backoff (5 + 10 + 20) plus one
  `capacity_wait_s` budget per wave of refused shards in each of the three
  passes. Without a `max_concurrent_jobs` cap below the shard count, a pass's
  shards share one run-wide deadline, so a pass is one wave (three more
  budgets in all). Under such a cap each shard has its own budget and a pass
  re-launches the refused shards `max_concurrent_jobs` at a time, so a pass is
  `ceil(refused / max_concurrent_jobs)` waves: with three shards refused for
  good, `max_concurrent_jobs: 1` and `capacity_wait_s: 10`, a single pass gives
  up after 30 s and the default after 155 s -- 35 s of backoff plus nine 10 s
  waits. `--capacity-retries 0` (or `batch.capacity_retries: 0`) restores the
  single-pass behaviour; an explicit `N` is still the number of passes. On
  `--batch-set` an explicit `--capacity-retries N` (`0` included) is also each
  sharded member's own pass count for that invocation, on top of the set's
  re-submit above; left out, a member keeps its request's
  `batch.capacity_retries` or the default.
- **Interrupted members (`--retry-interrupted`,
  [#9310](https://github.com/2AMLogic/klayout-tools/issues/9310)).** When the
  fleet reclaims a member's Spot instance mid-run, that member's poll gives up
  after `batch.interrupted_grace_s` and its report comes back with every
  unobserved unit carrying a `batch_job_interrupted` diagnostic ("An
  interrupted (Spot-reclaimed) shard" below). `--retry-interrupted N` (default
  `0`, off) then resumes **that member only**, up to `N` more times with
  doubling backoff (5 s, 10 s, ...): each retry is the member's own `--resume`
  run from the same directory -- it re-polls the interrupted job briefly, then
  submits its replacement, reusing every finished unit, so nothing is
  re-billed -- while the other members and their finished reports are
  untouched. While a member waits out its backoff it holds its
  `--max-in-flight` slot. The member's entry carries an additive integer
  `interrupted_retries` (present only when at least one was used), and
  `set-manifest.json`'s `attempts` counts every run of the member, retries
  included. Only `batch_job_interrupted` triggers a retry -- never another
  error code, never a member the *client* stopped (`interrupted: true`) or a
  `set_interrupted` entry -- and the flag applies to `--batch-set` only (a
  usage error, exit `2`, without it). A resume the fleet refuses for capacity
  goes through `--capacity-retries` as usual; the two budgets are counted
  separately. After `N` retries the member reports exactly as without the flag
  and stays resumable. Default `0` is byte-identical to before; a negative `N`
  exits `1`.
- **All-or-nothing preflight** ([#4972](https://github.com/2AMLogic/klayout-tools/issues/4972)).
  Before anything is submitted, every member is resolved (with
  `--max-units-per-job` / `--max-concurrent-jobs` applied) and run through the
  same whole-job ceiling / split check a real submit does
  (`batch_job_ceiling_exceeded`, `batch_max_units_per_job_invalid`). A member's
  bound is its largest shard's, sized by its resolved `remote.hosts` (its own,
  or `--hosts`; [#8011](https://github.com/2AMLogic/klayout-tools/issues/8011)).
  If any
  member fails, nothing is submitted, no `set-manifest.json` is written, and the
  command exits `1` with error code `batch_set_preflight_failed` naming every
  failing member (path and code). Capacity refusals (`--capacity-retries`) can
  still fail mid-set.
  Members may be corner requests (`netlist`) or deck-list requests (`decks[]`,
  [#5337](https://github.com/2AMLogic/klayout-tools/issues/5337)). A deck list
  is one job sized at the serial worst case of its units' `timeout_s`, and is
  checked against the same ceiling — as a plain `klt sim --backend batch`
  deck submit is too, before any S3 write
  ([#8243](https://github.com/2AMLogic/klayout-tools/issues/8243)). `commands[]` members
  ([#5317](https://github.com/2AMLogic/klayout-tools/issues/5317)) are accepted and
  not ceiling-checked. A member with none of `netlist`, `decks` or `commands` is
  refused with a structured request-shape error.
- **`--dry-run`** ([#5012](https://github.com/2AMLogic/klayout-tools/issues/5012)).
  `klt sim --batch-set ... --dry-run` runs only the all-or-nothing preflight
  above and exits `0` with `dry_run: true`, `submitted: 0` and one
  `status: "dry_run"` entry per member. It never contacts the fleet and writes
  no `set-manifest.json` or output directory. A failing member exits `1` with
  `batch_set_preflight_failed`, as without the flag.
- **Per-member sharding and capacity wait.** `--max-units-per-job`,
  `--max-concurrent-jobs` and `--wait-for-capacity` are forwarded to every
  member request and behave exactly as on a single `klt sim <request>`: each
  member is sharded independently, and an option left unset keeps that
  request's own `batch.max_units_per_job` / `batch.max_concurrent_jobs` /
  `batch.capacity_wait_s`.
- **Stuck or interrupted members** ([#5324](https://github.com/2AMLogic/klayout-tools/issues/5324)).
  With a positive `--wait-for-capacity` (the command-line flag only; a
  request-level `batch.capacity_wait_s` does not bound the set), a member
  whose job was accepted but stays `pending` longer than that budget becomes an
  entry with `status: "error"`, `exit_code: 4` and `error.code: "not_launched"`;
  its job id stays in `job_ids` and the manifest so it can be read with
  `--job-status`. Such a job has no instance to collect from -- `--attach`
  only waits on it -- so the message names the recovery that runs: `klt sim
  --cancel <job id>` (the fleet's cancel verb marks a queued job `cancelled`,
  and no later launch of it creates an instance), then a fresh submit. With
  `--capacity-retries N` and a provisioner supporting queued-only withdrawal
  (above), the set does both itself up to `N` times:
  the stalled member is handed back to its own worker, which cancels the job
  and submits the request again while holding its `--max-in-flight` slot
  ("Capacity refusals"). A confirmed pending job that exhausts its passes
  reports `not_launched` even when the final poll returns between scheduler
  scans. When the set closes a member, a shard still copying
  inputs stops before publishing its job descriptor. If the descriptor upload
  is already in flight, the entry and manifest retain its job ID for recovery.
  Queued shards cannot launch after closure. Finished members keep their results.
  A shard whose launch the fleet refused for capacity (`batch_no_capacity` /
  `batch_concurrency_cap`) while a capacity-retry pass can still re-launch it
  ([#9725](https://github.com/2AMLogic/klayout-tools/issues/9725); the default
  `capacity_retries` of `3`) is waiting on that pass, not stuck: it does not
  count against this budget, which starts again once the shard launches, and
  the member keeps running to its recovered report. With
  `--capacity-retries 0` a refused shard is an ordinary pending job and counts
  as before.
  If `status.json` is unreadable, a matching failed receipt or a structured
  runner error identifies the shard as `failed`. If another shard of that
  member exceeds its launch budget, the member error names the failed shard
  and uses its runner error code when available, or `batch_job_failed`.
  Admission rule ([#5849](https://github.com/2AMLogic/klayout-tools/issues/5849)):
  a replacement member is admitted only while no abandoned member still holds a
  `pending` job, so the set never holds more fleet capacity than
  `--max-in-flight × --max-concurrent-jobs` plus the abandoned members'
  already-submitted jobs. Each held job gets a full `--wait-for-capacity`
  window starting at abandonment or at its acceptance, whichever came later
  ([#6324](https://github.com/2AMLogic/klayout-tools/issues/6324)). Once
  that window expires, a live member can still drain the queue at reduced
  concurrency. When no live member remains, the unstarted members become
  `not_launched` entries naming the held job, with no job IDs of their own
  ([#6278](https://github.com/2AMLogic/klayout-tools/issues/6278)).
  An interrupt
  (`KeyboardInterrupt`/`SystemExit`) turns every unfinished member into a
  `set_interrupted` entry; the envelope and manifest are still written. Without
  a wait budget the pending wait is unbounded, as before.
- **`--report-out`** writes the aggregate envelope to a file (also on a partial
  failure), in addition to stdout.
- **`--portable-paths`** makes set member report paths relative and
  preserves the worker binary and both build records. It no longer has a
  client binary path to omit: since
  [#9187](https://github.com/2AMLogic/klayout-tools/issues/9187) an off-host
  report never records `environment.client_ngspice_binary`, with or without
  the flag.
  In a batch set, resolve each non-null `requests[].report` from the
  aggregate file's directory when using `--report-out`, including for the
  copy on stdout. For stdout alone, use the directory containing
  `set-manifest.json`. For example, `-o bundle/members --report-out
  bundle/reports/set.json --portable-paths` records
  `../members/amp/report.json` for a member named `amp.request.json`.
  Moving the whole `bundle/` preserves this reference. Choose an aggregate
  filename distinct from every member report.
- **Incremental manifest.** `<outdir>/set-manifest.json` (without `-o`: the
  `.klt/sim/` directory next to the first request) is written when the set
  starts and atomically rewritten on every transition. It lists, per request,
  `index`, `request`, `dir`, `status` (`pending`/`running`/final), `attempts`,
  and `job_id`/`job_ids`, recorded the moment each batch job is submitted
  (status `running`) rather than when the request finishes, so a client
  interrupted mid-poll still leaves the request -> job id mapping on disk.
  `attempts` counts every run of the request, so it exceeds `1` after a
  `--capacity-retries` re-submit or a `--retry-interrupted` resume. Member
  progress lines on stderr name the request:
  `klt sim: batch job <id> (<request>): submitted`, and a resume announces
  itself the same way (`klt sim: <request>: job interrupted (Spot reclaimed);
  resuming member (retry 1 of 2) in 5s`). The aggregate envelope is
  unchanged.
- **After a killed client.** If the client is killed mid-wait (for example by
  a caller timeout), the manifest keeps the last state it wrote: the request
  stays `running`, and `job_id` is `null` for a request with more than one
  shard job (the ids are in `job_ids`). The manifest is not rewritten on
  resume-time inspection; `--resume` ignores the manifest status and
  re-derives each request's state from its own `batch-shards.json`.
- **Batch only, never local.** The backend is forced to `batch` (`--backend`
  other than `batch` is a usage error, exit `2`); a refused or failed request is
  reported, never re-run on local ngspice. `--plot` and `--op-lint` cannot be
  combined with it.
- **Partial collection (`--collect-partial`,
  [#5014](https://github.com/2AMLogic/klayout-tools/issues/5014)).** Allowed
  with `--batch-set`. Each member whose directory (`<outdir>/<stem>/`, see
  "Member directories" above) holds a `batch-shards.json` is collected through the single-request
  `--attach <map> --collect-partial` path: every shard is read once, nothing is
  relaunched, finished shards are merged and the rest come back `lost_shard`
  (listed in that member's `environment.remote.unfinished_shards[]`; no value is
  fabricated). Such a member has a non-pass status, so the set exits non-zero
  (the worst member code). Members with no shard map run as usual. Without the
  flag nothing changes.
- **Per-shard summary.** Each `requests[]` entry carries an additive `shards[]`:
  `job_id`, `last_state` (last state this client observed, or the one a
  `--collect-partial` read found) and `interrupted_observations` (how many times
  this client saw the job enter `interrupted`; observed only -- fleet relaunches
  are never inferred). Empty when this client observed no job. The text output
  prints one `shard ...` line per row. When a failed shard has a structured
  runner error, `shards[].error` carries its `message` and `code` (null if
  the runner supplied no code). The text line includes the message.
- **Resuming a set (`--resume`).** `--resume` is forwarded to every request and
  each one resumes from its own directory, `<outdir>/<stem>/` (see "Member
  directories" above). Re-run
  the same set with the same `-o`: a sharded request harvests finished jobs
  recorded in its `batch-shards.json`, reports their reused units in
  `environment.resume.resumed_corners`, and dispatches only the outstanding
  units (`environment.remote.fleet[]` covers both phases). A member whose
  sharded run already finished is re-reported from its `batch-complete.json`
  (below): same `status`, `resumed_corners` equal to its unit count, the
  `job_ids` of that finished run (kept with its record,
  [#9356](https://github.com/2AMLogic/klayout-tools/issues/9356)), nothing
  submitted -- it still counts toward `submitted`, which counts members whose
  report names a job; so "re-run the same set with `--resume` until
  every member is complete" re-bills nothing. A request with no
  prior directory runs fresh. A non-sharded or deck-list request resumes through its
  own checkpoint (the set always runs on `batch`, which supports `--resume`
  for both). A request whose resume is refused -- a shard map written for a
  different request (`resume_fingerprint_mismatch`; the shard count may differ, since a resume splits only the remaining units, so `--resume` is repeatable), or an
  unreadable one -- becomes an ordinary `error` entry, as it does for a single
  request, and its siblings still run. A job
  still `interrupted` is re-polled first, but only briefly: the prior run
  already waited out `batch.interrupted_grace_s`, so the resume reports it
  after about one poll and submits its replacement, rather than paying the
  full window again -- for a shard
  ([#5371](https://github.com/2AMLogic/klayout-tools/issues/5371)) and for an
  unsharded single-job request
  ([#5459](https://github.com/2AMLogic/klayout-tools/issues/5459)) alike.
  The aggregate envelope is unchanged.
- **An interrupted (Spot-reclaimed) shard.** Polling is bounded: a shard that
  stays `interrupted` is waited on for at most `batch.interrupted_grace_s`
  (default 1800 s; 300 s when the member request is capped by
  `--max-concurrent-jobs` / `batch.max_concurrent_jobs`, issue
  [#8518](https://github.com/2AMLogic/klayout-tools/issues/8518); settable only
  in the request's `batch` block), and while it is polled it holds a
  `--max-in-flight` slot -- and, under `--max-concurrent-jobs 1`, the member's
  only dispatch slot, so that member launches none of its remaining shards
  until the grace expires. Lowering the grace in the request frees both
  sooner; the capped-run default is what keeps one Spot interruption from
  costing a member the rest of its session. The client never re-submits it
  mid-run (a later `--resume` does, above).
  To re-run only the units with no result, re-run the same set with the same
  `-o` and `--resume` (which also harvests the retained shard map, above; or
  `--attach <batch-shards.json> --collect-partial`, then `--resume`), or let
  the set do it for that member with `--retry-interrupted N` (above). A request the *client* stopped (Ctrl-C/SIGTERM) carries
  `interrupted: true` in its `requests[]` entry (additive; present only when
  true), distinguishing it from a shard that really failed; its unfinished
  shards are `lost_shard` units.
- **Per-request reports.** Each request writes its full single-request report
  to `report.json` in its own member directory, `<outdir>/<stem>/` (see
  "Member directories" above; without
  `-o`: `.klt/sim/<stem>/` next to the request file).
- **Invalid request.** A request that fails validation (before any S3 write) or
  is refused becomes an `error` entry; the others proceed.

The stdout payload is one aggregate envelope
([`docs/schemas/sim-set-report.schema.json`](../schemas/sim-set-report.schema.json),
`schema_version: 1`; the single-request report is unchanged):

```json
{
  "schema_version": 1,
  "status": "error",
  "request_count": 2,
  "max_in_flight": 2,
  "submitted": 1,
  "refused": 1,
  "refused_codes": ["batch_no_capacity"],
  "requests": [
    {"index": 0, "request": "a.json", "status": "pass", "exit_code": 0,
     "job_id": "klt-sim-1f2e...", "job_ids": ["klt-sim-1f2e..."],
     "report": "out/a/report.json", "error": null},
    {"index": 1, "request": "b.json", "status": "error", "exit_code": 1,
     "job_id": null, "job_ids": [], "report": null,
     "error": {"message": "batch backend failed: ...", "code": "batch_no_capacity"}}
  ]
}
```

`job_id`/`job_ids` come from each report's `environment.remote` (several ids
for a sharded request). Aggregate `status` is `pass`, `fail` (a measurement
failed, nothing errored) or `error` (any request errored or was refused, or any
request's own status was `error`/`not_checked`/`inconclusive`). Entries also
carry additive fields that appear only when they apply: `interrupted: true`
(the client stopped the member), `shards[]` (per-shard summary, below),
`expected_report` (a `not_launched` member that holds a job),
`interrupted_retries` (how many `--retry-interrupted` resumes the member used,
at least `1`) and `capacity_retries` (how many `--capacity-retries` re-submits
the set spent on the member, at least `1`; issue
[#9993](https://github.com/2AMLogic/klayout-tools/issues/9993)).

**Exit code:** the worst per-request code -- `0` all passed, `3` a measurement
failed, `4` at least one request errored or was refused (**a partial set exits
`4`**, with the report on stdout). Exit `1` means the set could not start
(e.g. an empty or invalid `--max-in-flight`) and no report was written; the
error envelope goes to stderr as usual.

### Merging per-request reports (`klt sim-merge`, [#3045](https://github.com/2AMLogic/klayout-tools/issues/3045))

```
klt sim-merge <manifest.json> <report.json>... [--format text|json]
```

When one corner grid cannot be a single request (for example the executing
runner is older than the client and cannot carry per-section libraries,
preloaded model binaries or the full model-library set), submit one request per
process corner and recombine the reports with `klt sim-merge` instead of a
per-repo script. It is a separate verb, not `klt sim merge`: `klt sim` takes a
positional request path, so a `merge` subcommand would be ambiguous with a
request file of that name.

The **manifest** is the plan, written by whoever split the grid
([`docs/schemas/sim-merge-manifest.schema.json`](../schemas/sim-merge-manifest.schema.json)):

```json
{
  "schema_version": 1,
  "shards": [
    {"id": "tt", "request": "req-tt.json", "request_sha256": "<hex>",
     "corners": ["tt/1.800V/-40C", "tt/1.800V/125C"]},
    {"id": "ss", "request": "req-ss.json", "request_sha256": "<hex>",
     "corners": ["ss/1.800V/-40C", "ss/1.800V/125C"]}
  ]
}
```

`corners` is the ordered `corners[].corner_id` list the shard's report must
carry (that is how a report is matched to its shard -- reports carry no shard
id, so two shards planning the identical list is an invalid manifest).
`request`/`request_sha256` are optional; when given, `request` (relative to the
manifest) is hashed and must equal the pin. Shard order in the manifest is the
merged `corners[]` order, so the output does not depend on the order the report
paths are given.

**What is recomputed over the union** (with the same code `klt sim` uses, never
copied from one shard): `corner_count`, `passed`/`failed`/`errored`/
`inconclusive`, `status`, `metrics`, `diagnostic_counts`, the per-measurement
rollup (`measurements[].status` and `worst_case`: minimum margin, an absent
margin worst, ties to the first corner in merged order) and `coverage`
(`corners_simulated`, `checked`/`inapplicable`/`skipped`, `nothing_checked`),
whose ids carry corner indices local to each report and are re-based to the
merged corner order. Merging N per-process reports therefore yields the report
one request over the same grid would.

Sibling requests may use different model libraries for the same netlist.
Each shard must agree on the measurement names, units and limits, and on
the `spec_row` and `case` declarations whenever present. A disagreement
returns `inconsistent_shards` (exit 10). The merged measurement rollup carries
those row and case labels and grades limits over every declared corner.

You can cite the merged report for item 5 of a `klt signoff` manifest.
List the intended rows on the citation. Passing tagged measurements with
limits give those rows derived coverage. A manifest pin can verify the
netlist when every shard records the same non-empty input digest. Mixed or missing shard hashes leave the pin unverifiable.

**Per-report fields become arrays**, aligned with `merge.shards[]`:
`environment.netlist_sha256`, `environment.remote` (job ids; `null` for a shard
run locally) and `provenance.input.content_hash` always; any other
`environment`/`provenance` field whose value differs between shards becomes an
array too, and fields all shards agree on stay scalar. The output adds one
additive block, `merge` (`schema_version: 1`, `shard_count`, `shards[]` with
`id`, `request`, `request_sha256`, `corner_count`); the report's own
`schema_version` is unchanged
([`docs/schemas/sim-merge-report.schema.json`](../schemas/sim-merge-report.schema.json)).
`measurements[].plot` is not carried over (it names one shard's artifact).

**Refusals.** Nothing is merged from a set that is not exactly the plan. A
refusal is a verdict, so (per the "a report was emitted" rule for exits `>= 3`)
stdout carries `{"schema_version": 1, "status": "refused", "refusal": {"code",
"message"}}`:

| Exit | `refusal.code` | Meaning |
| ---- | ------------ | ------- |
| `5` | `missing_shard` | a planned shard has no report |
| `6` | `duplicate_shard` | two reports carry the same planned shard's corners |
| `7` | `unexpected_shard` | a report shares no corner with the plan |
| `8` | `corner_mismatch` | a report overlaps the plan but is not exactly one shard's corners |
| `9` | `request_mismatch` | a planned request file is unreadable or not the one the plan pinned |
| `10` | `inconsistent_shards` | shards disagree on measurement names, units, limits, `spec_row`, `case`, the simulated netlist or `schema_version` |

When several classes apply the exit code is the first in the order `9, 8, 7, 6,
5, 10`; the message lists every problem. Other exits: `1` could not run, with the usual error envelope on stderr
(unreadable or invalid manifest/report; a Monte Carlo or deck-list report,
which cannot be merged because sample seeds and statistics depend on the whole
sample sequence), `2` usage. A merge that succeeds exits like `klt sim` for the
merged `status`: `0` pass, `3` a measurement failed, `4` errored, inconclusive
or nothing checked.

`request_sha256` pins the *planned request file*; a report does not embed the
request that produced it, so the report-to-request binding is the corner list
plus the cross-shard consistency checks above. Writing the shard requests and
the manifest is `klt sim-plan`, below.

#### Planning shards (`klt sim-plan`, [#3423](https://github.com/2AMLogic/klayout-tools/issues/3423))

```
klt sim-plan <request.json> [--axis process] [--format text|json]
```

Splits one `klt sim` request by `corners.process` entry (the only axis so far)
and writes, **next to the source request**, one request per entry plus the
manifest `klt sim-merge` takes: `<stem>.shard-<id>.json` and
`<stem>.manifest.json`. They sit beside the source because `klt sim` resolves a
request's relative paths (netlist, model libraries) against the request's own
directory. A shard request is the input with `corners.process` narrowed to that
entry (bare string or `{"name", "sections"}` bundle alike); the shard `id` is
the entry's name.

Each manifest shard's `corners` is the `corner_id` list `klt sim` computes for
that shard request: the planner runs the same expansion (`exclude` rules, supply
and temperature axes included), never a re-implementation. Shards follow the
axis order, so concatenating their corner lists reproduces the single-request
order, and planning, running the shards and `klt sim-merge` equals one request
over the whole grid. Output is deterministic: sorted keys, no timestamps or host
paths, and `request_sha256` is the SHA-256 of the written bytes, so re-planning
the same input rewrites byte-identical files.

The report (stdout) is `{"schema_version": 1, "axis", "manifest", "shard_count",
"shards": [{"id", "request", "request_sha256", "corner_count"}]}`, with paths
relative to the request's directory. Exit `0` planned, `1` refused with the
usual error envelope: Monte Carlo requests (merge does not support them),
deck-list requests, `corners.units` requests, a `corners.process` axis that is
missing or has fewer than two entries, a repeated process name, or a shard that
`exclude` empties. `2` is a usage error.

### Three budgets, and the fleet's whole-job ceiling

A batch request is bounded by three separate time limits. Only one of them is
the fleet's own, and that one is the limit that loses results when it is hit
([#2833](https://github.com/2AMLogic/klayout-tools/issues/2833)):

| Limit | Set by | Bounds | What happens when it is hit |
| --- | --- | --- | --- |
| `options.timeout_s` (default `120`) | The request | **One unit** (one corner or Monte Carlo sample) on the job instance | That unit is killed and reported with its own timeout diagnostic. The other units still run. |
| `options.wall_clock_budget_s` | The request | The **in-worker dispatch loop**: the job's own `klt sim --backend local-parallel` stops starting units once the budget is spent, and writes a complete report with the rest marked `budget_exceeded` | Only applies if the worker reaches that point. It does **not** save a report when the fleet kills the enclosing job first. `--budget-s` overrides it and is written into the request the job receives ([#3167](https://github.com/2AMLogic/klayout-tools/issues/3167)). |
| Fleet whole-job ceiling (`batch.max_job_seconds`) | 2am's fleet (`BATCH_MAX_JOB_SECONDS`, default `3600`) | The **whole job**. The harness kills the job command at this age, and the instance powers off soon after. | `status.json` reports `state: "timeout"`, `exit_code: 124`. The interrupted `report.json` is not a complete report, so **every** unit of the job comes back `batch_job_timeout`. Units that had finished are not recovered (see "Failed jobs" below) — for corners; a deck list reports the decks whose completion record verifies (see "Recovering finished decks after a whole-job timeout"). |

**Pre-submit check.** Before the first S3 write, a fresh or resumed batch
dispatch checks its outstanding units against the ceiling. The check
uses the job's **conservative bound**, which is the same number `job.json`'s
`timeout_seconds` carries:

```
job_bound_s = options.timeout_s × units + 120
```

This assumes every unit uses its full `options.timeout_s`, one after another.
It is derived from the request alone and is an upper bound, **not** a measured
or predicted ngspice runtime. A job whose units finish quickly can run far
below it. A request that `remote.hosts` (or `--hosts`) shards is sized by its
largest shard ([#8011](https://github.com/2AMLogic/klayout-tools/issues/8011)):
`units` is `ceil(units / remote.hosts)`, the size of the biggest job the shard
path submits -- or `ceil(units / effective_hosts)` when a cap or `"split"`
raises the job count above `remote.hosts`
([#9355](https://github.com/2AMLogic/klayout-tools/issues/9355)). The
blocking run, `--dry-run`, `--submit-only` and the
`--batch-set` preflight use that bound for warnings and refusals. Three corners at `options.timeout_s: 1800` with `remote.hosts: 3` are
three 1,920 s jobs and draw no warning against the 3600 s ceiling; with
`remote.hosts: 2` the largest job holds two corners, is bound at 3,720 s, and
is warned (or refused under `"enforce"`) with a recommendation of three hosts.
The bound is compared with `max_job_seconds`. A bound equal to the
ceiling passes. When the bound exceeds the ceiling:

- under `batch.job_ceiling_check: "warn"` (the default), the client prints
  `klt sim: warning: batch job bound ...` to stderr before submitting, then
  submits as before;
- under `"enforce"`, the request fails with exit `1` and
  `error.code: "batch_job_ceiling_exceeded"` before anything is uploaded or
  launched;
- under `"split"` (or with `batch.max_units_per_job` / `--max-units-per-job`
  set), the request is rerouted through the shard path below instead: see
  "Opt-in auto-split".

Either way, the message names the bound, the ceiling and its source, and the
smallest `remote.hosts` value whose largest shard fits within the ceiling.
That value is `ceil(units / max_units_per_job)`, where
`max_units_per_job = floor((max_job_seconds - 120) / options.timeout_s)`.
If even one unit's bound exceeds the ceiling, no `hosts` value can help, and
the message says to lower `options.timeout_s` to at most
`max_job_seconds - 120` instead.

A blocking batch run that dispatches units records the assessment in
`environment.remote.job_ceiling` for both single-job and sharded runs, including
when the bound fits. A fully reused checkpoint has no new dispatch to assess.

```json
"job_ceiling": {
  "basis": "conservative_serial_bound",
  "unit_count": 63,
  "job_unit_count": 63,
  "per_unit_timeout_s": 120,
  "overhead_s": 120.0,
  "job_bound_s": 7680.0,
  "max_job_seconds": 3600.0,
  "max_job_seconds_source": "default",
  "exceeds_ceiling": true,
  "check": "warn",
  "max_units_per_job": 29,
  "recommended_hosts": 3,
  "warning": "batch job bound 7680s (options.timeout_s 120s x 63 units + 120s; ...) ... Set request.remote.hosts to at least 3 ..."
}
```

`max_job_seconds_source` is one of `"request"` (`batch.max_job_seconds`),
`"env"` (`$KLT_BATCH_MAX_JOB_SECONDS`), `"fleet_config"`
(the selected profile’s ceiling in `batch-fleet.env`), or `"default"` (`3600`,
the value 2am's harness falls back to when the instance's `MaxJobSeconds`
tag is absent). `warning` is present only when `exceeds_ceiling` is `true`.
`recommended_hosts` is `null` when no `hosts` value fits. `unit_count` is
the number of units to dispatch after any checkpoint reuse.
`job_unit_count` is the number of units behind
`job_bound_s` and the warning -- `ceil(unit_count / effective_hosts)`, so
`unit_count` itself for a one-job request. When `remote.hosts` / `--hosts`
shards the request, the blocking, dry-run and `--submit-only` assessments also
carry `split: true` and `effective_hosts`, the number of jobs it runs as.
The same holds when a cap or `job_ceiling_check: "split"` raises the job
count above `remote.hosts` ([#9355](https://github.com/2AMLogic/klayout-tools/issues/9355)):
`effective_hosts` is then the launched count and the bound is the largest
shard of *that* plan, so three units at `options.timeout_s: 1500` with
`max_units_per_job: 2` are bound at 3,120 s -- within a 3,600 s ceiling --
where the unsplit 4,620 s bound would have been warned about.

**`job_ceiling.instance_memory`** ([#8457](https://github.com/2AMLogic/klayout-tools/issues/8457))
is present only when the request sets `options.mem_per_worker_mb`; it is
the pre-submit instance-memory assessment ("Batch: pre-submit
instance-memory assessment" under "Execution backends"), nested so every
report that carries `job_ceiling` carries it:

```json
"instance_memory": {
  "assessed": true, "basis": "installed_memory", "check": "warn",
  "mem_per_worker_mb": 5120, "pool": 8, "pool_basis": "options.max_workers",
  "required_mib": 40960,
  "candidates": [{"type": "c7i.4xlarge", "memory_mib": 32768, "fits": false},
                 {"type": "m7i.4xlarge", "memory_mib": 65536, "fits": true}],
  "fits": "some", "observed_at": "2026-12-01T14:00:00Z",
  "warning": "batch memory demand 40960 MiB (...) exceeds the installed memory of 2 of the 6 instance types ..."
}
```

| Field | Value |
| --- | --- |
| `assessed` | `true` when both reads were made; `false` when either could not be, in which case only `basis`, `check`, the three demand fields, `required_mib` and `reason` are present and the submit proceeded |
| `reason` | only when `assessed` is `false`: a short token -- `capacity_refused` / `inventory_unavailable` (the preview's own status), `admission_failed` (the script's own error or an uncontracted exit), `admission_invalid` (not the documented document), `memory_lookup_failed` |
| `basis` | always `"installed_memory"`: compared against EC2's installed-memory figure, no headroom, no post-boot measurement |
| `check` | the request's `batch.job_ceiling_check`; `split` behaves as `warn` here |
| `mem_per_worker_mb`, `pool`, `required_mib` | the demand: `pool` is `options.max_workers`, else `1`; `required_mib = pool × mem_per_worker_mb` |
| `pool_basis` | `"options.max_workers"`, or `"default_one"` when the request sets none -- then the demand is a lower bound |
| `candidates` | the admitted types in the fleet's table order, each with EC2's `memory_mib` and `fits` (`required_mib <= memory_mib`: equal fits) |
| `fits` | `"all"`, `"some"` or `"none"` of the candidates |
| `observed_at` | the admission document's own timestamp; the inventory at query time, not a reservation |
| `warning` | present unless `fits` is `"all"`: names the demand, the pool and its origin, and the admitted range with its largest type |

The fleet sets the `simlong` ceiling to 7,200 seconds and the ordinary sim ceiling
to 3,600 seconds. With one corner at `options.timeout_s: 4000`, the 4,120-second
bound fits `simlong`. With `batch.job_ceiling_check: "enforce"`, the default
profile refuses that request. `job_ceiling.image_profile` identifies the selected
profile in preflight, and `environment.remote.image_profile` records the selection
in the simulation report. It identifies the request’s profile. Longer jobs have
more exposure to Spot reclaim, which has been observed after 60–70 minutes.
For repeatedly reclaimed jobs, see the [on-demand fallback](https://github.com/2AMLogic/2am/issues/7149).

**Stating the bound: `batch.job_timeout_s`**
([#5544](https://github.com/2AMLogic/klayout-tools/issues/5544)). The serial
bound is derived from the request, but a job's units run concurrently on the
job instance, so a caller covering per-unit contention has to raise
`options.timeout_s` -- and the serial formula multiplies that inflated
number by the unit count again. Set `batch.job_timeout_s` to state one job's
wall bound directly; `options.timeout_s` keeps its single meaning, the
per-unit engine timeout. The stated bound replaces the serial one everywhere
it is used: `job.json`'s `timeout_seconds` (its ceiling; the harness still
clamps down, never up), the pre-submit check, and the default
`batch.poll_timeout_s` (the stated bound plus the same 1800 s slack). Every
shard of a split run carries the same stated bound.

The assessment is then reported with `basis: "caller_job_timeout"` and
every field defined by the stated bound, which is unit-count-independent:

| Field | Value when `batch.job_timeout_s` is set |
| --- | --- |
| `basis` | `"caller_job_timeout"` |
| `job_bound_s` | the stated `batch.job_timeout_s` |
| `per_unit_timeout_s` | unchanged: `options.timeout_s`, the per-unit engine timeout |
| `overhead_s` | `0` (the stated bound includes whatever slack the caller chose) |
| `unit_count`, `max_job_seconds`, `max_job_seconds_source`, `check`, `exceeds_ceiling` | unchanged in meaning; `exceeds_ceiling` is `job_bound_s > max_job_seconds` (equal passes) |
| `max_units_per_job` | `unit_count` when the bound fits, `0` when it exceeds -- every shard carries the same stated bound, so the largest fitting shard is the whole run |
| `recommended_hosts` | `1` when the bound fits, `null` when it exceeds (no `hosts` value changes a per-job bound) |
| `warning` | present only when `exceeds_ceiling`; names `batch.job_timeout_s` as the value to lower -- never more hosts, never a lower `options.timeout_s` |
| `split`, `effective_hosts` | unchanged: added whenever a split mode is active |
| `job_unit_count` | absent: the stated bound does not depend on how many units a shard holds, so `remote.hosts` changes nothing in this mode |

Behavior under the check modes follows the same rules as the serial bound,
with two consequences worth spelling out. When the stated bound fits, the
request is one job with no warning under `"warn"`, `"enforce"` and `"split"`
alike, and an explicit `batch.max_units_per_job` still balances it into
`ceil(units / N)` shards -- each carrying the stated timeout, and no
over-serial-bound warning (that warning's "lower `options.timeout_s`" advice
is wrong once the caller stated a bound). When the stated bound exceeds the
ceiling, `"warn"` submits with a warning, while `"enforce"` and `"split"`
both refuse with `batch_job_ceiling_exceeded` before any S3 write:
splitting cannot help, because every shard would carry the same
over-ceiling bound. A cap combined with `"enforce"` is still rejected with
`batch_max_units_per_job_invalid`, as always.

**The trade-off is the bound's honesty.** A stated bound that turns out too
low kills the whole job at that age, and units that had already finished are
lost with it, exactly like a fleet-ceiling kill (the harness never writes an
incremental report). State the wall you actually want the job killed at --
the point of the key is an honest kill age, not a bigger one.

**The mitigation is the existing shard path.** Worked example: the report
in #2833 had 63 corners at the default `options.timeout_s: 120`, so the bound
is `120 × 63 + 120 = 7680 s`, above `3600 s`. At most
`floor((3600 - 120) / 120) = 29` units fit in one job, so the recommendation
is `remote.hosts: 3`. That gives shards of 21 units each, and each shard's
bound is `120 × 21 + 120 = 2640 s`, within the ceiling:

```json
{
  "backend": "batch",
  "remote": { "hosts": 3 },
  "options": { "timeout_s": 120 },
  "batch": { "job_ceiling_check": "enforce" }
}
```

`remote.hosts > 1` submits one independent job per shard and merges them in
global unit order (see "Fleet sharding" below). An explicit `remote.hosts > 1`
is honored as the minimum: a blocking submit assesses the request by its
largest shard ([#8011](https://github.com/2AMLogic/klayout-tools/issues/8011),
under "Pre-submit check" above), warning or refusing as `job_ceiling_check`
says, and the split below applies to it too -- under
`job_ceiling_check: "split"` or an explicit `batch.max_units_per_job` the
request runs as `max(remote.hosts, ceil(units / cap))` jobs, reported as
`environment.remote.job_ceiling.effective_hosts` (see "Opt-in auto-split"
below). The assessments made before a submit -- `--dry-run`, the
`--batch-set` preflight and `--submit-only` -- run the same plan and report
that same count. Each extra shard is one more
launch against the fleet's shared concurrency cap. Because the bound is
conservative, a tighter `options.timeout_s` that still covers each unit (see
"Timeout-budget preflight" below) often needs far fewer shards than a
generous one.

**Opt-in auto-split.** Rather than hand-picking `remote.hosts`, set
`batch.job_ceiling_check: "split"` or a cap (`batch.max_units_per_job`,
`--max-units-per-job N`). With `remote.hosts: 1` the client then submits
`ceil(units / cap)` balanced jobs through the shard path (the cap defaults to
the largest unit count that fits the ceiling), merged in global unit order
with the same report shape as `remote.hosts: <that many>`, and prints
`klt sim: notice: splitting ...` to stderr. In the 63-unit example above that is
3 jobs of 21 units. With an explicit `remote.hosts > 1` the cap applies the
same way and the job count is `max(remote.hosts, ceil(units / cap))`: 45
units at `remote.hosts: 5` with a cap of 5 run as nine 5-unit jobs. The
assessment reports that launched plan, not the requested host count: its
bound (`job_bound_s`, `job_unit_count`, `exceeds_ceiling`) is the largest
shard of the launched jobs
([#9355](https://github.com/2AMLogic/klayout-tools/issues/9355)), on
`--dry-run`, the `--batch-set` preflight and `--submit-only` as on the
blocking run. A remainder goes to the first shards (see "Fleet sharding"
below), so the jobs
of one split are not always the same size. A request that already fits stays
one job unless a smaller cap is given. Splitting is never silent: each extra job is one more launch
against the fleet's shared concurrency cap, which is why it is opt-in and
the default stays `"warn"`. An explicit cap is honored even when it leaves
jobs over the serial bound, with the stderr warning above
([#4982](https://github.com/2AMLogic/klayout-tools/issues/4982));
`batch_max_units_per_job_invalid` is raised only by the cap validator
itself -- when the cap is not a positive integer, or when it is combined
with `job_ceiling_check: "enforce"`. When even one unit's serial bound
exceeds the ceiling -- or a stated `batch.job_timeout_s`
([#5544](https://github.com/2AMLogic/klayout-tools/issues/5544)) does -- the
"lower it" refusal applies (`batch_job_ceiling_exceeded`), because splitting
cannot help. When a split
mode is active, `environment.remote.job_ceiling` gains `split` (boolean) and
`effective_hosts`; the report otherwise carries the `fleet[]` array -- and
the top-level `job_ids` / `runner_compatibility` roll-ups -- of a
`remote.hosts > 1` run, even though `remote.hosts` is still `1`. Units that
finished before a killed job are still not recovered (the harness never writes
an incremental report).

### Both off-host backends validate `models.pdk` up front

`remote` and `batch` (`sim.OFFHOST_BACKENDS`) each validate against the set
of PDKs *their* image publishes, and both refuse an unsupported one **before
spending anything** — `remote` before its `run-instances` call, `batch`
before its first S3 write
([#2523](https://github.com/2AMLogic/klayout-tools/issues/2523)):

- `remote` provisions from the AMI manifest: `remote_launcher.SUPPORTED_PDKS`
  (`sky130A`, `gf180mcu`, `sg13g2`), checked by `remote_launcher.ami_pdk_key`.
- `batch` runs on the EDA batch-runner image 2am publishes, which bakes more
  PDKs than the `remote` AMIs: `sim_batch.BATCH_PUBLISHED_PDKS` (`sky130A`,
  `gf180mcu`, `sg13g2`, `sg13cmos5l`), checked by `sim_batch.batch_pdk_key`
  ([#2727](https://github.com/2AMLogic/klayout-tools/issues/2727)). So
  `ihp-sg13cmos5l` is accepted on `batch` but still refused on `remote`.

```
unsupported PDK 'sky130B' for the batch backend (supported: sky130A, gf180mcu, sg13g2, sg13cmos5l). ...
```

Both use the same variant → family reduction
(`pdk_families.pdk_variant_family`). Consequences worth knowing:

- **A variant reducible to a published family is accepted** on both, on the
  same terms: `models.pdk: "gf180mcuC"` → family `gf180mcu`, or
  `models.pdk: "ihp-sg13g2"` → family `sg13g2`. The *variant* name is what
  keeps flowing off-host (`job.json`'s `pdk_variant`), because the executing
  box resolves the PDK locally exactly as the `local` backend does. That is
  the family check only: on `batch`, once the pointer publishes an
  inventory, the variant itself must be one the image ships
  ([#3251](https://github.com/2AMLogic/klayout-tools/issues/3251)) -- a
  family's short name is not a variant, so `models.pdk: "sg13g2"` is refused
  where the image carries `ihp-sg13g2`, and the refusal lists what it does
  carry.
- **A variant whose family has no published image is refused even though it
  resolves locally** — `sky130B` reduces to `sky130`, which is not a
  published key (only `sky130A` is), so it is named rather than silently
  served a different model deck.
- **A request naming no `models.pdk` at all is untouched.** Without a
  `corners.process` axis there is no model library to resolve, so there is
  nothing to validate; such a request still submits.

**The seam is 2am's, verbatim** (`infra/aws/batch-fleet.md` §"The seam: what
a consumer-repo wrapper does"), and `klt` implements exactly its four steps:

1. **write** `inputs/netlist.cir` + `inputs/request.json` (plus one
   `inputs/<name>` per staged `.include`/`.inc` target — see "Off-host
   backends stage the netlist's `.include` closure" below), then
   `job.json` — uploaded last, so a launch can never observe a job spec
   whose inputs are still uploading. The whole `inputs/` tree goes up in a
   **single** `aws s3 cp --recursive` ([#5539](https://github.com/2AMLogic/klayout-tools/issues/5539)),
   however many inputs there are; the S3 keys are unchanged (each input
   still lands at `inputs/<name>`, subdirectories included), and `job.json`
   is still a separate call, still last.
2. **launch** `batch-fleet-provision.sh launch --job <job-id> --apply
   --profile <profile>`, exactly once per job. `klt` shells out rather than
   issuing its own `CreateFleet`: `launch` enforces the diversification
   floors (≥3 AZs, ≥3 instance types, refused before any AWS call), the
   live subnet/AZ pool cross-product, the capacity-shortfall retry, and the
   shared-budget concurrency cap. Re-deriving that here would duplicate
   already-tested logic; skipping it would be a safety regression.
3. **poll** `status.json`. `running` and `interrupted` both mean *wait* —
   an `interrupted` job is re-launched by 2am's own scheduled `reconcile`,
   never re-submitted by this client (that would double-spend the shared
   fleet budget). The wait on `interrupted` is bounded by
   `batch.interrupted_grace_s` (`batch_job_interrupted`, above).
   `done`/`failed`/`timeout` are terminal. While polling, `klt sim` prints
   the job id at submit time and a state line (`state`, elapsed seconds,
   `instance` when `status.json` carries one) on every state change and about
   every ten polls, **on stderr only** — stdout and the JSON envelope are
   unchanged, so a long run is distinguishable from a stuck one and the job id
   is on hand to inspect `s3://<bucket>/<jobs>/<job-id>/status.json`.
4. **collect** `outputs/`, read `report.json` out of it, and return it
   through the same reducer the `remote` backend uses — so a `--format json`
   report from `batch` is structurally identical to `local`/`remote`'s.

**Why the job command redirects to a file.** 2am's harness merges *all*
stdout/stderr — its own log lines and the job command's — into one
`harness.log`, so stdout is not a clean channel back to the submitter (only
`outputs/**` and `status.json` are). The generated `job.json` therefore
redirects stdout with `> "$EDA_OUTPUT_DIR/report.json"`. Because klt writes its
`--format json` *error* envelope to stderr, the command also tees stderr into
`$EDA_OUTPUT_DIR/stderr.log` (`exec 2> >(tee ... >&2)` as the command's first
statement, so the runner preflight is covered too; it still forwards stderr to
`harness.log`). An `EXIT` trap drains the tee before upload, keeps the job's
exit code, and — only when the command exited non-zero with an empty
`report.json` and no klt envelope in `stderr.log` — writes a
`batch_job_command_failed` error envelope into `report.json` carrying the exit
code and a bounded, sanitized tail of `stderr.log` ([#3818](https://github.com/2AMLogic/klayout-tools/issues/3818)).
`--outdir "$EDA_OUTPUT_DIR/artifacts"`
is added when `options.keep_artifacts` is set so per-corner logs/rawfiles
land inside the one tree the harness collects. The generated document's
schema is [`docs/schemas/batch-job-spec.schema.json`](../schemas/batch-job-spec.schema.json).

**`options.resume` is supported for `batch`** (unlike `remote`). The job's
reports are recorded into the checkpoint after the job returns, keyed by
`corner_id`, except corners that never ran: those carrying a `lost_shard`
(Spot capacity lost), `batch_job_failed`, `batch_job_timeout` or
`batch_poll_timeout` diagnostic. A re-run with `--resume` submits only those
corners and merges them with the checkpointed reports in the request's
corner order; the checkpoint is retained while any of them remains. Corners
that ran and errored are checkpointed like on `local`.
Works for `hosts == 1` and `hosts > 1`.

**Sharded resume re-attaches to jobs that already ran** (`hosts > 1`, or a
`max_units_per_job` / `job_ceiling_check: "split"` split). Every sharded run
-- with or without `--resume` -- records its shards in
`<artifacts-dir>/batch-shards.json` (schema_version 1) *before* the first
shard is submitted: the request fingerprint, the shard count, where the jobs
live (`jobs_prefix`, `region`, `profile`; never the bucket) and per shard its `index`,
`job_id`, a digest of its corner ids and its client-side lifecycle:

| field | meaning |
| --- | --- |
| `state` | `pending` (id minted, not submitted), `submitted`, `launching` (`launch` started, outcome unknown), `launched`, `collected` |
| `submitted_at`, `launch_started_at`, `launched_at`, `collected_at` | ISO-8601 UTC, `null` until that step is reached |
| `interrupted_at` | ISO-8601 UTC, `null` until the poller first observes the job `interrupted` (Spot reclaimed) ([#8518](https://github.com/2AMLogic/klayout-tools/issues/8518)); additive, schema_version stays 1. It never advances `state` -- a Spot-stalled shard reads `state: "launched"` with `interrupted_at` set, so the stall is visible in the map without reading stderr, and the entry keeps its `job_id` for `--resume` to harvest the fleet's relaunch. A stamp already set by a prior run is kept |

A client stopped mid-run (terminal timeout, session end) therefore leaves a
durable record of which jobs were never launched; the end-of-run stderr line
names the map and how many shards are `submitted` but not launched. A re-run
with `--resume` and the same `--outdir` first harvests terminal shards, as
described above. When a remaining shard's grouping still matches its recorded
digest, dispatch re-attaches through the `--attach` path: a `done` job is
collected, a live one is polled, a shard still in `state: "submitted"` is
**launched** first -- but only while
the fleet has published no `status.json` for it, and never from `launching` or
`launched` (a possibly-launched job is polled, not launched again; a
`launching` shard that never publishes `status.json` times out after 600 s
instead of `batch.poll_timeout_s`, [#9100](https://github.com/2AMLogic/klayout-tools/issues/9100)) -- and only a
shard with no usable job (never submitted, outputs gone, or a terminally
`failed` job, or one still `interrupted` after Spot reclaimed it -- the prior run
already waited out `interrupted_grace_s`, so the resume reports it after about one
poll instead of another full window) is submitted again under a new id,
overwriting its entry. Resubmitting an interrupted shard risks billing it twice if
the fleet's `reconcile` later re-launches the old job; the exposure is bounded by
the grace the first run already waited (1800 s, or the 300 s capped-run default
under `max_concurrent_jobs`, [#8518](https://github.com/2AMLogic/klayout-tools/issues/8518)
-- a `done` job is always harvested before any resubmit, so a relaunch the fleet
completed in between is collected, not re-billed). A `batch_poll_timeout` shard is never
resubmitted (that job may still be running). The invocation's `environment.remote.fleet[]` includes harvested jobs and
jobs observed during dispatch. Harvested entries carry `resumed: true`; the
dispatch entries record whether the client re-attached. Reused units count
toward `environment.resume.resumed_corners`.
A map written before these fields existed carries no `state` and is only ever polled.

<a id="whole-run-batch-summary"></a>

**Whole-run batch summary.** A sharded simulation reports
`environment.remote.run` alongside the invocation's fleet. The original
requested host count is `declared_hosts`. Each invocation that reaches dispatch
or finishes by harvesting the full matrix counts as a round; one that only
re-reports a completion record does not. `rounds` gives
the total when recorded from the start. `observed_rounds` counts the rounds
tracked in this output directory. `observed_launched_jobs` counts distinct job
IDs with launch evidence, including failed jobs later replaced. A submission or
a launch attempt alone contributes no launch. `first_launch` and `last_terminal`
are the earliest recorded launch and the latest time a job first reached an
observed terminal state, in UTC. Re-reading the same state leaves the span
unchanged. Missing timestamps are null.

`completed_units` counts requested units with a result, including electrical
failures. Units that never ran remain outstanding: lost, interrupted,
budget-skipped, orphaned, or aborted by the fail-fast probe
(`timeout_budget_unreachable`).
`complete` means `completed_units == total_units`. The existing
`unlaunched_shards` and `resumable` fields describe the current dispatch.
When a sharded `--resume` restores every unit from `checkpoint.json`,
`environment.remote` includes `run` and omits `fleet`. It includes
[`models_lib_comparison`](#checkpoint-model-library-comparison) and, when the
client lists per-section libraries, `corner_section_libs_comparison`. Both
report `not_comparable` because this invocation harvested no worker identity.
`environment.models_lib_sha256_scope` remains `"client"`.

The client stores observations in `batch-run-history.json` under the artifact
directory before replacing the shard map. It binds them to the checkpoint
fingerprint and request digest. A fresh run starts a new history. On a legacy
resume, `history_coverage: "partial"` means the original `declared_hosts` and
`rounds` are null. Job counts and the observed time span cover only available
evidence; with no known launch, the count is null. `"from_start"` means the
client tracked rounds from the first invocation.

The fingerprint is the resume checkpoint's own, so a changed request (units,
seed, netlist) or an unreadable `batch-shards.json` is refused with
exit 1 and error code `resume_fingerprint_mismatch` before any S3 write; delete
the file or drop `--resume`. For Monte Carlo the seed part is a digest of
every sample's drawn `process_seed`/`mismatch_seed`/`rndseed`
([#8390](https://github.com/2AMLogic/klayout-tools/issues/8390)), so a changed
`monte_carlo.seed`, `seed_mode`, `seed_scope` or `vary` is refused even when
the map has no `request_sha256` (a blocking run's map). The same refusal covers
the `--resume` harvest and `--attach <batch-shards.json>`, before any collect.
A shard map or checkpoint written for a Monte Carlo request before #8390 no
longer matches, so it cannot be resumed once: re-run without `--resume`.
Non-Monte Carlo fingerprints did not change. Without `--resume` an existing map is ignored and
overwritten. When the sweep finishes with no unrun corner, the map is replaced
by a completion record (below); a sharded `--attach` keeps its map (a multi-leg caller such as `klt pex --attach`
removes it once every leg has collected, so an interrupted attach can be re-run).
A refusal names the fingerprint (shown as hash prefixes; it is one hash of
units, seed, netlist and settings, so which of those changed is not
recoverable). `hosts` is not compared on resume
([#4821](https://github.com/2AMLogic/klayout-tools/issues/4821)): a changed
shard count re-splits the remaining units under the new count. A shard lost
at the collect stage
ends its `lost_shard` message with `[remote job <id>: finished|failed|timeout|
running|unknown]`, the job's `status.json` state at that moment: `finished`
means re-attaching can collect it, `unknown` means no status was readable.
A bare `--attach <job_id>` still takes a single job (`hosts = 1`) and is
refused for `hosts != 1`; re-attach a sharded run (`--hosts N` or a
`--max-units-per-job` split) with its `batch-shards.json`, or recover it with
`--resume`.

**A finished sharded run keeps a completion record**
([#8379](https://github.com/2AMLogic/klayout-tools/issues/8379)). Before the
map of a sharded run that finished with no unrun corner is removed, the client
atomically writes `<artifacts-dir>/batch-complete.json` (schema_version 1):
the resume `fingerprint`, a `units_sha256` digest of every unit's identity
(corner id, Monte Carlo sample index and drawn seeds — checked on their own,
so another seed is refused whichever of the two sees it first; the fingerprint
carries drawn seeds only via
[#8390](https://github.com/2AMLogic/klayout-tools/issues/8390)), the
`engine_version`, `completed_at`, the final
`corners[]` reports and -- since
[#9356](https://github.com/2AMLogic/klayout-tools/issues/9356) -- the run's
provenance: `remote` (the `environment.remote` it reported, so the shard
jobs each unit came from) and `history` (its `batch-run-history.json`
observations). A later `--resume` with the same `-o` reads it first,
before any remote probe: the whole report is rebuilt locally (same `status`
and exit code, `environment.resume.resumed_corners` equal to the unit count)
and nothing is submitted, so it does not depend
on the jobs' S3 objects still existing. The rebuilt report keeps the
`environment.remote.fleet[]` / `job_ids` of the report the record was
written with (harvested shards stay `resumed: true`) and the history file
keeps its `jobs[]`, so re-running `--resume` on a finished directory to
regenerate `report.json` loses no fleet provenance; repeating it changes
nothing, and it counts as no round. A record whose fingerprint or units
differ (an edited request, another Monte Carlo seed), whose resolved netlist
differs (`netlist_sha256`: the top netlist plus its transitive `.include`
closure, so an edit to a second-level include is caught), that predates or
lacks that identity, or whose netlist/closure cannot be resolved or fully
hashed now, or an unreadable one, is
refused with `resume_fingerprint_mismatch` before any S3 write; delete it or
drop `--resume`. An include only the executing host holds (under
`models.pdk_root`, recorded with `sha256: null`) cannot be verified here:
the fresh run executes and writes its record, but that record is refused on
reuse — the client cannot see an edit to a file it does not have.
A `batch` run without `--resume` deletes it before
dispatching; `--dry-run` and `--attach` leave it alone. The record is written
before the map is removed, so a client killed in between leaves both and
`--resume` uses the record; if the record cannot be written the map is kept
for the harvest. A record written before #9356 (no `remote` / `history`) is
reused as it was, with no provenance to carry: its rebuilt report has no
`environment.remote` jobs, as before. Nothing else in the JSON report
changes.

The dispatch-time fail-fast probe is skipped for `batch` —
probing *this* host's ngspice says nothing about the fleet instance's
hardware.

**`hosts > 1` submits one job per shard** (see "Fleet sharding" below), with
the same contiguous-slice semantics, the same deterministic merge back into
global unit order, and the same `environment.remote.fleet[]` array a sharded
`remote` run produces. A shard whose job never returns is reported unit by
unit with a `lost_shard` diagnostic rather than aborting its siblings.

A `batch` run's response fills the same additive `environment.remote` slot
`remote` does, carrying what `status.json` actually observed:

```json
"remote": {
  "provider": "aws-batch-fleet",
  "job_id": "klt-sim-4f2b19c0ae31",
  "region": "us-east-1",
  "instance_type": "c7i.4xlarge",
  "lifecycle": "spot",
  "spot": true,
  "state": "done",
  "exit_code": "0",
  "concurrency": "2",
  "physical_cores": "8",
  "elapsed_seconds": 412,
  "runner_klt_version": "0.9.0",
  "client_klt_version": "0.9.0",
  "runner_compatibility": "match",
  "client_submitted_at": "2026-10-15T17:00:00.120000Z",
  "client_launched_at": "2026-10-15T17:00:02.480000Z",
  "client_status_terminal_at": "2026-10-15T17:08:31.050000Z",
  "client_collected_at": "2026-10-15T17:08:33.910000Z",
  "capacity_wait": {
    "requested_s": 600.0,
    "source": "flag",
    "waited_s": 0.0,
    "attempts": 0
  }
}
```

The block reports the job's identity and what kind of instance ran it, never
the instance's cloud identity: `status.json`'s `instance_id`,
`availability_zone` and `ami_id` are left out
([#9187](https://github.com/2AMLogic/klayout-tools/issues/9187) — a report
is public evidence), as is the bucket, whose name embeds the fleet's AWS
account number ([#3777](https://github.com/2AMLogic/klayout-tools/issues/3777)).
Reports committed before #9187 keep those fields unchanged.

The four `client_*_at` fields are **client-observed wall-clock times**
(RFC3339 UTC), read on the submitting host, so they are subject to its clock
skew. Unlike `elapsed_seconds` (the runner's view, from `status.json`) they
show where the wait went:

| Field | Measured |
|---|---|
| `client_submitted_at` | immediately before the job contract is uploaded |
| `client_launched_at` | just after the launch call returns |
| `client_status_terminal_at` | when polling saw a terminal `status.json` state |
| `client_collected_at` | after the job's outputs were collected (`null` when nothing was collected) |

A phase that was not reached is `null`, never fabricated: a poll-timeout run
reports only the first two, a failed job the first three. Under sharding every
`fleet[]` entry carries its own set. Queue/provisioning time is approximately
`client_status_terminal_at - client_submitted_at - elapsed_seconds`; it is an
approximation, since it also includes upload, launch and polling latency.

In a corner-sweep report, every job the reporting client launched carries
`capacity_wait`
([#9729](https://github.com/2AMLogic/klayout-tools/issues/9729)),
`{requested_s, source, waited_s, attempts}`, so a committed report says
whether the submit was asked to wait for fleet capacity, for how long, and
what the waiting cost. A deck-list report carries the same object, on its
one job's `environment.remote` and on each `shards[]` entry of a split run
([#9944](https://github.com/2AMLogic/klayout-tools/issues/9944)). A
command-list submission also uses the launch budget, but its report omits
the field.

| Field | Measured |
|---|---|
| `requested_s` | the capacity-wait budget in seconds as configured: `--wait-for-capacity`, else `batch.capacity_wait_s`, else `$KLT_BATCH_CAPACITY_WAIT_S`, else `0` (under sharding, the run's budget, never a shard's reduced share of it) |
| `source` | `flag` (`--wait-for-capacity`), `request` (`batch.capacity_wait_s`), `env` (`$KLT_BATCH_CAPACITY_WAIT_S`, [#9930](https://github.com/2AMLogic/klayout-tools/issues/9930)) or `default` (none given) -- an explicit `0` is `flag`, `request` or `env`; only `default` means "not asked" |
| `waited_s` | the client's backoff sleep after retryable capacity refusals (`batch_no_capacity` / `batch_concurrency_cap`), to a millisecond; upload, the provisioner's own run and polling never count |
| `attempts` | the re-launches that followed those sleeps |

`waited_s` and `attempts` are `0` when the first launch succeeded, and under
sharding every `fleet[]` entry reports its own values, as every `shards[]`
entry of a split deck list does. A shard that a
`--capacity-retries` pass recovers reports the sum over every pass that
launched its job -- the pass that spent its budget and the one that launched
-- while the pause between passes counts towards neither. The key is omitted for
a job this client only collected -- `--attach`, or a shard `--resume`
re-attaches to, on a corner request or a deck list alike -- which has no
original provenance, and for a shard that never launched, a split deck list's
`shards[]` entries included; a launch made during `--resume` reports its own
values.

### Request features and minimum runner version ([#2877](https://github.com/2AMLogic/klayout-tools/issues/2877))

Older fleet runners reject some newer request fields loudly (for example
`each request.measurements[] entry requires 'name' and 'spice'` on 0.5.0) and
silently ignore others. The minimum `klt` release that understands each field
is recorded in `klayout_tools.sim_batch.REQUEST_FEATURE_MIN_RUNNER_VERSION`;
this table is tested against it. `unreleased` means the feature is on `main`
but no tagged release contains it yet. `corners.params` and
`options.ngspice_options` need a fleet image reporting `>= 0.8.0`; a `0.7.0`
runner silently drops them ([#4212](https://github.com/2AMLogic/klayout-tools/issues/4212)).
A deck list that sets `options.ngspice_init` is a separate row needing `>= 0.10.0`
([#9024](https://github.com/2AMLogic/klayout-tools/issues/9024)): `decks[]` only
honoured the option from that release (#5738; `git tag --contains 4186f747e` lists
`v0.10.0` only), while the corner request's `0.7.0` floor let a `0.9.x` runner
take the job and drop the lines. The floor compares release segments, so a
post-`v0.9.2` development build (`0.9.3.devN`) is refused as well, even one that
includes #5738; that fails safe, as `corners.params` does.

| Request feature | Minimum runner `klt` |
| --- | --- |
| `measurements[].expr` | 0.7.0 |
| `corners.process[].sections[]` (object form) | 0.7.0 |
| `corners.params` | 0.8.0 |
| `corners.units` | 0.8.0 |
| `corners.temperature_param` | 0.8.0 |
| `corners.options` | 0.8.0 |
| `options.ngspice_init` | 0.7.0 |
| `decks[] options.ngspice_init` | 0.10.0 |
| `options.ngspice_options` | 0.8.0 |
| `options.nodeset` | 0.8.0 |
| `options.initial_conditions` | 0.8.0 |
| `options.osdi_preload` | 0.7.0 |
| `options.osdi_preload[].pdk_relative` | unreleased |
| `options.stage_model_inputs` | 0.7.0 |
| `analysis_overrides` | 0.9.1 |
| `analysis.op_check` | 0.9.2 |
| `_regrade` | unreleased |
| `analysis_steps[].measurements[]` (noise analysis `.meas` cards) | unreleased |
| `analysis_steps[].measurements[].on_unreached` | unreleased |
| `measurements[].search` | unreleased |
| `measurements[].limits.exclusive_min / exclusive_max` | unreleased |
| `options.transient_noise_seed` | unreleased |
| `lossless supply_v corner_id spelling` | unreleased |
| `options.mem_per_worker_mb` | unreleased |
| `options.waveform_vectors` | unreleased |

`options.mem_per_worker_mb` ([#8348](https://github.com/2AMLogic/klayout-tools/issues/8348),
`d04612718`) landed on `main` on 2026-12-01, after v0.9.2, and no tag contains
it yet (`git tag --contains d04612718` is empty), so its registry row is an
untagged `None` placeholder that gates nothing: nothing refuses a submit to a
runner image that predates the option. Today a corner job forwards the option
to its `remote`/`batch` worker; a deck list does not yet (its worker request
carries only `timeout_s`, `max_workers`, `ngspice_binary` and `ngspice_init`,
tracked in [#8373](https://github.com/2AMLogic/klayout-tools/issues/8373)), so
the deck-list pool on the fleet is not memory-capped. A cap an older runner
ignores is not reported after the run: `pool_mismatch_diagnostic` compares only
`options.max_workers` with the pool the worker reports. When a release first
contains it: pin that tag in `REQUEST_FEATURE_MIN_RUNNER_VERSION`, add a
`_RELEASED_FEATURE_DETECTORS` row (`_uses_option("mem_per_worker_mb")`) so the
default `batch.runner_version_check: "enforce"` refuses an older runner before
submission (`"warn"` only warns and submits anyway, unless the feature is also
in `_MANDATORY_RUNNER_FEATURES`), and decide whether it joins
`_MANDATORY_RUNNER_FEATURES` (an older runner OOM-kills rather than merely
running slower, which argues for mandatory).

Safe on an old runner: a plain `measurements[]` `{name, spice}` `.meas` card
and the plain-string `sections[]` form. Prefer them over `expr` when the
fleet image is older than the client. Do not rely on `options.ngspice_init` /
`options.osdi_preload` against an older image: they may be silently ignored.
A deck list that sets `options.ngspice_init` needs a fleet image reporting
`>= 0.10.0`: when the published batch image is known to predate it the submit
is refused before launch, and a runner learned only on the instance is refused
by the job's own feature gate before `klt sim` runs (under
`batch.runner_version_check: "warn"` the job runs and the runner is reported
`unsupported`; [#9032](https://github.com/2AMLogic/klayout-tools/issues/9032)).
To reach an older runner, stage the lines as a `.spiceinit` input of each deck
instead of setting the option.

In `expr` expressions, spell comparisons `lt` / `gt`, not `<` / `>`: ngspice 42
parses `<` inside a `let` as a redirect while 46 accepts it, and `lt`/`gt`
work on both ([#2940](https://github.com/2AMLogic/klayout-tools/issues/2940)).

### Runner/client `klt` version skew ([#2719](https://github.com/2AMLogic/klayout-tools/issues/2719))

The job runs the `klt` baked into the fleet image, which can be older than the
submitting client. An older runner fails loudly on some newer request fields
but silently ignores others (for example `options.ngspice_init`), so the same
request could run with different simulator settings than a local run and still
report a pass. Policy: **reject before simulating**.

- Every job command starts with a client-generated shell preflight that uses
  only `klt --version` (so it works on images that predate any new request
  key). It records the runner's build string in `outputs/runner_identity.json`
  and compares it with the client's `klt --version` by **major.minor**
  ([#3184](https://github.com/2AMLogic/klayout-tools/issues/3184)): the
  first two components of the release segment, which is the version with its
  PEP 440 local part (`+...`) and any pre/dev/post suffix removed. Patch
  releases, `.devN` builds and `+g<sha>` local builds all count as the same
  version as their major.minor. The strings klt produces are:

  | build | `klt --version` | major.minor | against a `0.7.0` runner |
  |---|---|---|---|
  | clean tree on the `v0.7.0` tag | `0.7.0` | `0.7` | match |
  | any commit after `v0.7.0` | `0.7.1.devN+g<sha>` | `0.7` | match |
  | either of the above, uncommitted changes | `...+g<sha>.dirty` | `0.7` | match |
  | no git facts | `0.7.0.dev0+unknown` | `0.7` | match |
  | patch release | `0.7.3` | `0.7` | match (either direction) |
  | next minor, released or in development | `0.8.0`, `0.8.0.devN+g<sha>` | `0.8` | **mismatch, exit 87** |

  A version whose release segment has fewer than two components (for
  example `7`) has no major.minor and counts as unknown. Both full build
  strings are kept in `runner_identity.json`, the mismatch message and
  `environment.remote`.

  The rule depends on a release discipline: **a change that breaks the
  runner contract ships in a minor release, never a patch, and every minor
  release is published to PyPI and gets a rebaked runner image.** The
  accepted cost is that a dev client can send request keys that the runner's
  release of the same minor does not have; such changes belong in the next
  minor.
- On a mismatch (`batch_runner_version_mismatch`) or a runner version that is
  absent or has no major.minor (`batch_runner_version_unknown`) the
  preflight writes a klt error
  envelope to `report.json` and exits `87` **without running `klt sim`**. The
  client recovers it through the normal failed-job path, so every unit gets a
  `batch_job_failed` diagnostic with `runner_code` set to the code above, the
  runner's message, and `runner_klt_version` / `client_klt_version`.
- If a shard of a split deck list reports `batch_runner_version_mismatch`,
  shards already in flight finish and the client skips the remaining submissions
  for that run. Each held-back deck reports the mismatch and names the refused
  shard, and the shard map marks the held-back shards as `failed`.
- In a synchronous corner or Monte Carlo run, a confirmed
  `batch_runner_version_mismatch` from a job launched by this invocation
  stops queued submissions, launches, and capacity retries. Jobs already in
  flight finish and their results are collected. Each held-back unit counts
  toward `unrun_units` and reports `lost_shard` with the mismatch
  `runner_code`, the refused shard's job ID, and its remedy. The shard map
  preserves each job's last state, including `pending` for planned uploads
  and `submitted` for jobs awaiting launch.
  After correcting the version mismatch, use `--resume` with the same output
  directory to retry outstanding units and reuse completed results.
- When the preflight actually refused the job (exit `87`) and the post-run
  identity is a `mismatch`, the report's top-level `diagnostics[]` also
  carries exactly one `batch_runner_version_mismatch` entry (severity
  `error`) with `runner_klt_version`, `client_klt_version`,
  `accepted_client_release` (the runner's major.minor) and a `message` stating
  the remedy: submit from a client of that major.minor, update the runner
  image to the client's, or set `batch.runner_version_check: "warn"` to run
  anyway (under `warn` the runner-side gate is not applied, so the job is
  submitted and runs despite the skew). When the client is the older side the
  message also carries the concrete pinned-client command of
  [#7857](https://github.com/2AMLogic/klayout-tools/issues/7857)
  (`uvx --from "klayout-tools==<major.minor>.*" klt sim ...`); only the
  `message` text changes, never the JSON fields. It is additive (the per-unit
  diagnostics and `environment.remote` fields above are unchanged), appears
  once even for `hosts > 1`, and is not emitted for `match` / `unknown`, nor
  under `runner_version_check: "warn"` when the run proceeded (that skew stays
  in `environment.remote` only). It covers the case the pre-launch manifest
  check cannot see (no manifest, or an entry without `klt_version`).
- A single-job `environment.remote`, and each `environment.remote.fleet[]`
  entry of a sharded run (so mixed-version shards stay distinguishable), always
  carries `runner_klt_version` (the runner's own version, or `null` when it
  could not be established -- never the client's), `client_klt_version`, and
  `runner_compatibility` (`match` / `mismatch` / `unknown`; `unknown` also
  when either version has no major.minor). A non-`match`
  value also carries `runner_compatibility_warning`. The report's
  `provenance.klt_version` stays the client's.
- A sharded **batch** block carries a **worst-of** `runner_compatibility`
  roll-up at the top level too
  ([#5522](https://github.com/2AMLogic/klayout-tools/issues/5522)):
  `mismatch` if any shard proved a skew, else `unknown` if any shard is lost
  (`null`), `unknown`, or predates the field, else `match`. It is never `null` or
  absent, so a client-side skew check written against the single-job shape
  fails safe on a split run instead of reading `None` -- which is
  indistinguishable from `match` in the obvious implementation -- and
  recording a skewed runner as a clean one. The two version strings stay
  per-shard only: shards can legitimately disagree, so there is no honest
  single value. See "Fleet sharding" below.
- `batch.runner_version_check` (`"enforce"`, default, or `"warn"`) selects the
  behavior. `warn` runs the simulation anyway and only reports the skew in
  `environment.remote`; use it deliberately (for example a client on a newer
  release than the image), because it is detection after execution and does
  not guarantee request options were honored.
- **Client older than the image**
  ([#7857](https://github.com/2AMLogic/klayout-tools/issues/7857)): a client
  pinned to an older minor (a repo on klt `0.7.*` once the pointer publishes
  a `0.9` runner) hits the same refusal, and does not need a fleet change or
  a flag -- run the same request from a client of the image's major.minor:

  ```
  uvx --from "klayout-tools==0.9.*" klt sim request.json --backend batch
  ```

  (a PEP 440 wildcard pin; substitute the major.minor the refusal names).
  Both the pre-launch `batch_runner_version_mismatch` error and the
  runner-side diagnostic above carry that command. The
  `batch.runner_version_check: "warn"` opt-out applies to this direction too:
  the newer-minor runner's request-key set is a superset of the older
  client's (the feature registry only grows and the runner contract breaks
  only in a minor, per the release discipline above), so there is no known
  request key it would reject -- but `warn` is still detection after
  execution and not a behavioral guarantee, which is why the pinned-client
  run is the documented remedy. To move a repo's own pin instead of running
  one-off, see [Bumping a consumer's `klt` pin](#bumping-a-consumers-klt-pin).

```json
"remote": {
  "provider": "aws-batch-fleet",
  "job_id": "klt-sim-4f2b19c0ae31",
  "state": "failed",
  "exit_code": "87",
  "runner_klt_version": "0.4.2",
  "client_klt_version": "0.9.0",
  "runner_compatibility": "mismatch",
  "runner_compatibility_warning": "the fleet runner ran klt 0.4.2 but the submitting client is 0.9.0; ..."
}
```

Limits: a major.minor match does not prove equivalent behavior between two
builds of one minor (a `0.7.1.devN+g<sha>` client or a `0.7.3` release can
carry changes the `0.7.0` runner lacks; by the release discipline above, none
of them may break the runner contract). **Remediation** on a mismatch:
update the runner image to the client's minor, or submit from a client of the
image's minor -- for an older client, concretely
`uvx --from "klayout-tools==<image major.minor>.*" klt sim ...`
([#7857](https://github.com/2AMLogic/klayout-tools/issues/7857)). Jobs that
never reach a terminal state (`batch_poll_timeout`)
report `runner_klt_version: null` and `runner_compatibility: "unknown"`.

#### Bumping a consumer's `klt` pin

A repo that pins an older `klt` so its recorded evidence stays comparable is
refused by `--backend batch` once the batch image pointer publishes a runner
of a newer major.minor. The one-off
`uvx --from "klayout-tools==<image major.minor>.*"` run above unblocks a
single request and changes nothing in the repo. To move the repo's own pin to
follow the runner
([#9496](https://github.com/2AMLogic/klayout-tools/issues/9496)):

1. **Pin a release of the runner's major.minor.** Every minor release is
   published to PyPI and gets a rebaked runner image, so one always exists. An
   exact `==<major.minor>.<patch>` is admitted (a patch release matches its
   major.minor, per the table above) and keeps `provenance.klt_version`
   stable until the next deliberate bump; a `==<major.minor>.*` wildcard can
   later resolve to a different patch build. A `.devN+g<sha>` build is on no
   index and cannot be pinned by version
   ([Reproducing a recorded pin](version.md#reproducing-a-recorded-pin-issue-3985)).
2. **Re-run the sims whose records the repo still cites**, under the new
   pin, and commit the new reports. Each one records the new
   `provenance.klt_version`, which stays the *submitting client's* build on
   `--backend batch` too; the runner's build is
   `environment.remote.runner_klt_version`.
3. **Do not mix records across minors.**
   [`docs/json-contract.md`](../json-contract.md) lists
   `provenance.klt_version` among the fields that vary with the tool build
   and says reports are comparable only for the same tool build, so a
   comparison, table or `--check` baseline should cite records from one pin.
   Records already committed are not rewritten (evidence records are
   append-only, see
   [Provenance hygiene in evidence records](../design-evidence-tiers.md#provenance-hygiene-in-evidence-records));
   they stay the history of what the old pin computed.
4. **Expect `build_drift: stale` on anything still citing the old pin.**
   `klt signoff` compares each cited check's `provenance.klt_version` with
   the running build and marks a difference `stale`
   ([Build drift](signoff.md#build-drift-a-verdict-from-a-different-klt-build-issue-4223)).
   The marker is report-only: it changes no `passed`, `status` or exit code.
   Re-run the verb under the new pin and re-cite the result to clear it;
   `klt signoff --attest --check` can gate on it with `--require-build-match`.

**Unverified:** whether a repo's own evidence policy treats a `klt` build
change alone as invalidating a record or downgrading a tier.
[`docs/design-evidence-tiers.md`](../design-evidence-tiers.md) defines
staleness against source revisions and content hashes and states no `klt`
version rule; `build_drift` above is the only documented build-sensitive
signal. Nor do these docs promise that a minor bump changes any particular
result, only that comparability is stated per build.

#### Request-feature capability check ([#3249](https://github.com/2AMLogic/klayout-tools/issues/3249))

The major.minor gate lets a post-tag client (`0.7.1.devN`) talk to a `0.7.0`
runner, so `runner_compatibility: match` does not mean the runner can parse
every field the request carries. A small registry of request features that
landed after a release is therefore compared against the runner's **full**
release segment:

| Feature | Detected when | First runner release |
|---|---|---|
| `analysis_steps` ([#2482](https://github.com/2AMLogic/klayout-tools/issues/2482)) | `analysis_steps` is present | `0.7.1` |
| `transfer` ([#2924](https://github.com/2AMLogic/klayout-tools/issues/2924)) | any `measurements[]` entry declares `transfer` | `0.7.1` (**mandatory**, see below) |
| `stimulus` ([#2977](https://github.com/2AMLogic/klayout-tools/issues/2977)) | `stimulus` is present | `0.7.1` (**mandatory**, see below) |
| `dual_injection` ([#3161](https://github.com/2AMLogic/klayout-tools/issues/3161)) | `analysis.passes` is present or any `measurements[]` entry declares `tian` | `0.7.1` (**mandatory**, see below) |
| `complex_vectors` ([#3337](https://github.com/2AMLogic/klayout-tools/issues/3337)) | `options.complex_vectors` is present | `0.7.1` (**mandatory**, see below) |
| `twoport` ([#3338](https://github.com/2AMLogic/klayout-tools/issues/3338)) | `analysis.kind` is `"twoport"` | `0.7.1` (**mandatory**, see below) |
| `measurements[].expr` | any `measurements[]` entry has `expr` | `0.7.0` |
| `corners.process[].sections[]` | a `corners.process[]` bundle has an object-form `sections[]` entry | `0.7.0` |
| `corners.params` ([#4097](https://github.com/2AMLogic/klayout-tools/issues/4097)) | `corners.params` is present and non-empty; checked before launch against the published batch image (**mandatory**, see below; refused even under `runner_version_check: warn`; the post-run `params_unsupported_worker` check stays) | `0.8.0` (**mandatory**, see below) |
| `corners.options` ([#3125](https://github.com/2AMLogic/klayout-tools/issues/3125)) | `corners.options` is present and non-empty; checked before launch against the published batch image (**mandatory**, see below; refused even under `runner_version_check: warn`; the post-run `options_unsupported_worker` check stays) | `0.8.0` (**mandatory**, see below) |
| `options.nodeset` ([#3036](https://github.com/2AMLogic/klayout-tools/issues/3036)) | `options.nodeset` is set and non-empty; checked before launch against the published batch image (**mandatory**, see below; refused even under `runner_version_check: warn`; the post-run `nodeset_unsupported_worker` check stays) | `0.8.0` (**mandatory**, see below) |
| `options.initial_conditions` ([#3881](https://github.com/2AMLogic/klayout-tools/issues/3881)) | `options.initial_conditions` is set and non-empty; checked before launch against the published batch image (**mandatory**, see below; refused even under `runner_version_check: warn`; the post-run `initial_conditions_unsupported_worker` check stays) | `0.8.0` (**mandatory**, see below) |
| `analysis_overrides` ([#4970](https://github.com/2AMLogic/klayout-tools/issues/4970)) | `analysis_overrides` is present and non-empty; checked before launch against the published batch image (**mandatory**, see below; refused even under `runner_version_check: warn`; the post-run `analysis_overrides_unsupported_worker` check stays) | `0.9.1` (**mandatory**, see below) |
| `analysis.op_check` ([#5077](https://github.com/2AMLogic/klayout-tools/issues/5077)) | `analysis.op_check` is declared; checked before launch against the published batch image (**mandatory**, see below; refused even under `runner_version_check: warn`; the post-run `op_check_unsupported_worker` check stays) | `0.9.2` (**mandatory**, see below) |
| `options.ngspice_init` | `options.ngspice_init` is set and non-empty | `0.7.0` |
| `decks[] options.ngspice_init` ([#9024](https://github.com/2AMLogic/klayout-tools/issues/9024)) | `decks[]` is non-empty and `options.ngspice_init` is set and non-empty | `0.10.0` |
| `options.ngspice_options` ([#4212](https://github.com/2AMLogic/klayout-tools/issues/4212)) | `options.ngspice_options` is set and non-empty | `0.8.0` |
| `options.osdi_preload` | `options.osdi_preload` is set and non-empty | `0.7.0` |
| `osdi_pdk_relative` | The worker receives a PDK-relative preload object. The mandatory preflight checks the installed CLI. | `0.9.3` release segment |
| `options.stage_model_inputs` | `options.stage_model_inputs` is set | `0.7.0` |

The rows from `measurements[].expr` down are the released entries of
`REQUEST_FEATURE_MIN_RUNNER_VERSION` ([#2877](https://github.com/2AMLogic/klayout-tools/issues/2877)),
the same table the checks below read ([#2901](https://github.com/2AMLogic/klayout-tools/issues/2901)).
An entry whose minimum is `unreleased` has no detector and never counts as
"every runner is too old".

`decks[]` ([#3303](https://github.com/2AMLogic/klayout-tools/issues/3303)) is
not a registry row (its capability landed at `0.7.1.dev307`, so a plain
minimum version cannot express it). It is judged by the same build-string
check the pre-launch refusal uses and is reported as the `decks` feature in
`runner_request_features` ([#4109](https://github.com/2AMLogic/klayout-tools/issues/4109)):
`required` carries `decks` for a non-empty `decks[]`, `missing` is `["decks"]`
for a runner that predates it (e.g. `0.7.0`), and `status` is `unsupported`,
`supported`, or `unknown` (`missing: null`) when the runner version cannot be
established. `runner_compatibility` itself stays a major.minor gate.

- **Before launch**: when every image the batch image pointer publishes predates a
  feature the request uses, the request is refused once with
  `batch_runner_feature_unsupported` naming the feature and both versions.
  Nothing is uploaded or launched.
- **On the runner**: after the version gate passes, the preflight exits `87`
  with the same code before `klt sim` runs; each unit gets a `batch_job_failed`
  diagnostic with `runner_code: "batch_runner_feature_unsupported"` plus
  `runner_klt_version` / `client_klt_version`. When the runner's identity
  shows the request uses features it predates, each such diagnostic also carries
  `missing_features[]` (e.g. `["stress"]`), and an unrecovered exit `87` gets
  `missing_features` plus both versions even when `runner_compatibility` is
  `match`.
- **`environment.remote.runner_request_features`** (only when the request uses
  a registry feature) holds `required`, `missing` (`null` when the runner
  version is unknown) and `status` (`supported` / `unsupported` / `unknown`).
  An `unsupported` status also sets `runner_compatibility_warning`, even when
  `runner_compatibility` is `match`.
- **Under `runner_version_check: "warn"`** the same pre-launch finding does
  not refuse: it is printed to stderr and the report carries one top-level
  `diagnostics[]` entry with `code: "batch_runner_request_feature_predated"`,
  `severity: "warning"`, `features[]` (every offending field), `runner_klt_version`,
  `client_klt_version` and `source` (`"manifest"`: known before launch). When
  only the post-run identity file names the runner version (no manifest), the
  same entry is emitted after the run with `source: "runner"`. `enforce` is
  unchanged: the request is refused with `batch_runner_feature_unsupported`.
- **Unknown degrades to a warning**: an unreadable runner version, or a legacy
  manifest entry without `klt_version`, is never treated as missing.
  `runner_version_check: "warn"` reports without refusing.
- Limit: a `0.7.1.devN` runner built before a feature landed looks the same as
  one built after, so it counts as supporting it.

A **deck-list** request on the `batch` backend gets the same checks
([#9032](https://github.com/2AMLogic/klayout-tools/issues/9032)): the
pre-launch one above, the runner-side gate in its job command (it names every
registry feature the worker request uses; a deck list using none builds the
job command it built before), and the report-level diagnostic. A deck report
carries a top-level `diagnostics[]` **only when an entry was lifted**: a
report with nothing to lift has no such key, and per-unit
`units[].diagnostics[]` are unchanged. Under `warn`, a submit — a blocking
run, a split run (the merged report keeps the first slice's entry, as it does
the pool diagnostic) or `--submit-only`, whose payload carries the entry the
same way — reports the `source: "manifest"` entry. When only the job's own
identity file names the runner version, the collected report carries the
`source: "runner"` entry instead, on `--attach` as well; `--attach` has no
pre-launch and never recomputes the manifest entry.

The pre-launch `manifest` entry also reaches the two documents that used to
only print the stderr warning: a deck-list `--dry-run --backend batch` report
and a corner `--submit-only` payload, one job or sharded
([#9040](https://github.com/2AMLogic/klayout-tools/issues/9040)). Each carries
a top-level `diagnostics[]` with that entry alone — on the payload, as on a
corner `--dry-run` report, `code`, `severity`, `message`, `features[]`,
`runner_klt_version`, `client_klt_version` and `source` — and no
`diagnostics` key when there is nothing to report, so a dry run or a submit
without a finding is unchanged. `enforce` is unchanged too: both refuse the
request rather than report it.

When the batch image pointer is unavailable, the client cannot verify
mandatory features before launch. A configured batch dry-run reports
`batch_runner_request_feature_unverified` with the affected feature names.
Submission prints the warning before upload and proceeds under either
`enforce` or `warn`. The worker can then refuse an unsupported request after
the instance launches.

**Mandatory features (`transition`, [#10206](https://github.com/2AMLogic/klayout-tools/issues/10206); `transfer`, [#2924](https://github.com/2AMLogic/klayout-tools/issues/2924); `stimulus`, [#2977](https://github.com/2AMLogic/klayout-tools/issues/2977); `dual_injection`, [#3161](https://github.com/2AMLogic/klayout-tools/issues/3161); `complex_vectors`, [#3337](https://github.com/2AMLogic/klayout-tools/issues/3337); `twoport`, [#3338](https://github.com/2AMLogic/klayout-tools/issues/3338); `snm`, [#3895](https://github.com/2AMLogic/klayout-tools/issues/3895); `search`, [#4121](https://github.com/2AMLogic/klayout-tools/issues/4121); `eye`, [#4292](https://github.com/2AMLogic/klayout-tools/issues/4292); `step_resolution`, [#4773](https://github.com/2AMLogic/klayout-tools/issues/4773); `settled`, [#4780](https://github.com/2AMLogic/klayout-tools/issues/4780); `stress`, [#4592](https://github.com/2AMLogic/klayout-tools/issues/4592)/[#4858](https://github.com/2AMLogic/klayout-tools/issues/4858); `slope_band`, [#5518](https://github.com/2AMLogic/klayout-tools/issues/5518), `exclusive_bounds`, [#7645](https://github.com/2AMLogic/klayout-tools/issues/7645)).**
A runner that predates `measurements[].transfer` would drop the metric (and one
that predates `stimulus` would simulate with the digital control lines
undriven), so
this entry is not relaxed by `runner_version_check: "warn"` and "unknown" is
not tolerated on the runner side:

- **Before launch**: if every image the batch image pointer publishes predates
  `transfer`, the request is refused with `batch_runner_feature_unsupported`
  even under `warn`; nothing is uploaded or launched. A manifest with no
  `klt_version` for the image (or no manifest) defers to the runner.
- **On the runner**: the preflight exits `87` with
  `batch_runner_feature_unsupported` when the runner's `klt --version` is
  older than `0.7.1` **or cannot be read**, before `klt sim` runs and
  whatever `runner_version_check` says. This check runs on the job instance,
  so it launches the instance (a Spot boot) but never a simulation.
- The worker runs the whole `klt sim` request itself and extracts `transfer`
  from its own corner-local AC rawfile; only the reduced scalar results,
  units, limits and diagnostics come back, so the rawfile never needs to be
  returned and the values, errors and rollups match local execution.

**When the runner's envelope is not recovered** ([#4161](https://github.com/2AMLogic/klayout-tools/issues/4161)).
A job that exits `87` but whose collected outputs hold neither a `report.json`
nor an error envelope in `stderr.log` still gets a named diagnostic: the
per-unit `batch_job_failed` message states that `87` is the runner preflight
reject (version/feature gate) instead of leaving the bare `job command exited
87`. If the post-run runner identity shows a major.minor mismatch with the
client (`environment.remote.runner_compatibility: "mismatch"`), the diagnostic
also carries `runner_code: "batch_runner_version_mismatch"` and both klt
versions, and its message names the remedy: update the runner image, use a
compatible client, or set `batch.runner_version_check: "warn"` to submit
anyway. `--job-status` is a `status.json` passthrough only and never
fetches outputs, so it can show just `job command exited 87`; read the full
report for the cause.

Any other non-zero exit with nothing recovered
([#4217](https://github.com/2AMLogic/klayout-tools/issues/4217)) is named the
same way: the `batch_job_failed` message states the runner exit code, that no
`report.json`, `stderr.log` envelope or engine log came back, and points to
`harness.log` under the job's S3 prefix and to bisecting the request (the
client's submit-only credential cannot read `harness.log` itself). The change is
additive -- only the message grows; no field is added or changed. A job whose
envelope *was* recovered keeps its structured `runner_error` diagnostic.

<a id="pre-launch-check-from-the-ami-manifest-2851"></a>

#### Pre-launch check from the published batch image ([#6430](https://github.com/2AMLogic/klayout-tools/issues/6430))

Once fleet configuration resolves, batch preflight makes one read of
`images/eda-batch-runner/current.json` in the job bucket using the
configured submit profile and region. This also applies to a configured
dry run. All checks and shards share that snapshot. The 2am sim launch
template publishes the `eda-batch-image/1` record, including its AMI ID
and region. A separate image profile, such as `ihp-sg13cmos5l`, has its
own runner and reports unknown here.

- **Source.** `tools.klt_build` supplies the runner version, with
  `tools.klt` as fallback. `tools.ngspice` supplies the engine version.
  `pdk.variants` lists the installed variants. For sky130 and gf180mcu,
  `open_pdks_commit` comes from the corresponding family field.
  Unpublished ref and snapshot fields are null. The report includes the
  requested PDK family or, for a request without a PDK, the families in
  the published inventory.
- **`--dry-run`.** `klt sim --backend batch --dry-run` runs this same
  pre-launch check (version mismatch, request-feature gaps, and the
  `engine_version` pin against the published images), so a request the
  published images cannot run is refused (or, under `warn` for the
  version/feature checks, reported in `diagnostics[]`) without a submit.
  The report also carries
  `published_runner` (`status`: `match`/`mismatch`/`unknown`,
  `client_klt_version`, and the candidate `images` with their `klt_version`)
  for `match`, `unknown` and, under `runner_version_check: "warn"`,
  `mismatch`, so the runner `klt` the fleet accepts is readable
  without a submit ([#4675](https://github.com/2AMLogic/klayout-tools/issues/4675)).
  Each `images[]` entry also carries the image's engine identity as
  published (`ngspice_version`, `pdk_snapshot`), `null` for a legacy
  manifest entry (issue #5851, additive).
  A `mismatch` under the default `enforce` is refused as
  `batch_runner_version_mismatch` instead, with no `published_runner`; the
  client and published runner versions are in the error message
  ([#4680](https://github.com/2AMLogic/klayout-tools/issues/4680)). A host with no resolvable
  batch configuration (no bucket or provision script) skips the check and
  dry-runs as before. Since [#5674](https://github.com/2AMLogic/klayout-tools/issues/5674) the
  dry run is not limited to the runner gate: when the batch configuration
  resolves it also runs the submit path's own ceiling/split plan
  (`plan_batch_job`), so a malformed `max_units_per_job` (or one combined
  with `job_ceiling_check: "enforce"`) is refused with
  `batch_max_units_per_job_invalid` and an over-ceiling request behaves
  exactly as a submit would — refused under `"enforce"`, warned under the
  default `"warn"`, planned under `"split"` — and the assessment is
  reported as `job_ceiling` (see the `--dry-run` flag above). The dry run
  checks `job_ceiling_check`, `max_concurrent_jobs`, `runner_version_check`,
  `max_job_seconds`, `capacity_wait_s`, `capacity_retries` (default `3`,
  on since [#9725](https://github.com/2AMLogic/klayout-tools/issues/9725)), `job_timeout_s`
  and `interrupted_grace_s` before resolving fleet configuration. An invalid
  value produces the submit path's error even without a bucket or provision
  script (for example, `batch_max_concurrent_jobs_invalid`)
  ([#6437](https://github.com/2AMLogic/klayout-tools/issues/6437)).
  A host without fleet configuration skips the plan and can report
  `status: "valid"` with malformed `poll_interval_s` or `poll_timeout_s`.
  These two fields are parsed only after the provision script and bucket resolve.
  `options.initial_conditions` has no
  registry row: its first-supported runner release is not recorded, so a
  stale worker is still caught post-run by `initial_conditions_unsupported_worker`.
- **Stderr progress.** The `submitting to` line shows the bucket as
  `<bucket>` (the name embeds the account id), matching the report.
- **Rule.** The check uses the same major.minor release-segment comparison
  as the runner-side gate (#3184, table above), so the two can never
  disagree. It reports a mismatch only when **every** candidate image
  publishes a `klt_version` and none of them matches the client.
- **`unknown` under `enforce` ([#9009](https://github.com/2AMLogic/klayout-tools/issues/9009)).**
  When the pointer cannot be read or publishes no usable `klt_version` and
  `runner_version_check` is the default `enforce`, the submit and a
  configured dry run each print one `klt sim: warning:` on stderr before
  any upload: the fleet runner's klt version could not be read from the
  published batch image pointer, so it cannot be checked against the
  client before launch, and the rule the runner will apply instead -- its
  klt major.minor must equal the client's (named), otherwise the job exits
  `87` after the instance launches; submit from a client of the runner's
  major.minor or update the runner image. The request is still submitted
  or dry-run as before (no new refusal or exit code), a separate image
  profile such as `ihp-sg13cmos5l` (unknown by design) does not warn,
  `match`/`mismatch` and `warn` are unchanged, and no JSON field is added
  or changed.
- **`engine_version` pin (#5851).** Beside the version/feature checks, a
  request `engine_version` pin is compared with the `ngspice_version` each
  candidate image publishes, using the same dotted-version rule as the
  post-run report comparison, so the two can never disagree about what
  counts as a match (`"44"` pins the major, `"44.2"` major.minor). When
  **every** candidate publishes a readable `ngspice_version` and all of
  them fail the pin, the request is refused before any S3 write or launch
  with `error.code: "engine_version_unmet"`, naming every image and its
  ngspice build; a sharded request is checked once, not once per shard.
  `runner_version_check` does not relax this: the pin is a request-level
  requirement, not version-skew policy. Anything less certain — a legacy
  entry without `ngspice_version`, an unparseable one, one image that
  satisfies the pin, an `engine` other than `ngspice` (the manifest
  publishes no identity for it) — defers to the post-run comparison, which
  stays as the backstop because the manifest records what was *published*,
  not what the launched instance runs.
- **`enforce` (default).** A known mismatch fails the whole request once,
  before any S3 write or launch call. It exits `1` with a top-level
  `error.code` of `batch_runner_version_mismatch` (the existing code). The
  message names every candidate image with its full `klt_version` and
  `klt_ref`, plus the client's full version. No instance is launched, no
  report or `corners[]` is produced, and there are no per-corner
  `batch_job_failed` diagnostics. A sharded (`hosts > 1`) request is checked
  once, not once per shard.
- **`warn`.** Prints the same message to stderr and submits as before. The
  runner-side preflight then runs in its `warn` mode.
- **Unknown.** A missing or unreadable pointer, a malformed record, or a
  different region yields `published_runner.status: "unknown"`. Submission
  proceeds to the existing runner-side checks. A pointer whose klt
  version cannot be parsed also yields an unknown version assessment.
- <a id="gf180mcu-image-variants"></a>**PDK variants (#3251).** A valid
  inventory lets preflight refuse a requested variant missing from that image
  before uploading a job. For example, the gf180mcu family alone does not
  identify which of its installed variants are available.
  AMI `ami-04591566329422a44` lacked a supported `gf180mcuC` install
  ([#4947](https://github.com/2AMLogic/klayout-tools/issues/4947)).
  Later deck probes found the model file under both `gf180mcuC` and
  `gf180mcuD`. Those probes establish file lookup on that runner only
  ([#6854](https://github.com/2AMLogic/klayout-tools/issues/6854)).
  If the image lacks the variant you need, you can use `--backend local`
  on a host where it is installed.
- **Inspecting the published identity.** Run `klt sim request.json --backend
  batch --dry-run --format json` and inspect `published_runner.images`.
  The running worker records its observed build in
  `environment.remote.runner_klt_version`. A template rollback can leave
  the published pointer stale.

- **What the gate cannot see (`corners.params`, #3035).** The gate compares
  major.minor only, so a same-minor image built *before* a request field
  existed passes it and ignores that field. For `corners.params` `klt sim`
  does not rely on the version: it requires every returned corner to echo
  the dispatched `corner_id` and `params`, and fails the request with
  `params_unsupported_worker` otherwise (see "Corner axes"); the message names
  both candidate causes (an old runner image, or a result paired with the wrong
  request/shard) and carries the batch job id (and shard index when sharded)
  so the two can be told apart. `corners.params`
  is also a **mandatory** runner feature (first in `0.8.0`, #4235): a runner
  that predates it, or whose version is unreadable, is refused with
  `batch_runner_feature_unsupported` even under `runner_version_check: warn`.
  Other newer fields still depend on the version check above.

**When the client is newer than the runner.** If the image is a different
minor from your client, either:

1. **Rebuild or publish a runner image** of your client's minor. Run
   the 2am sim image bake with the intended klt pin and publish the adopted image.
2. **Submit from a client of the image's minor.** Released `klt 0.5.0` has
   no `batch` backend at all ("unsupported backend 'batch'"). So against a
   `0.5.x` image, no client can both submit and pass the gate. Option 1 is
   the only clean path there.
3. **Set `request.batch.runner_version_check: "warn"`** to run anyway. This
   is an informed override, not a compatibility guarantee. The older runner
   may reject or silently ignore request options it does not know, and the
   run can still report a pass. Field-level compatibility under `warn` is
   tracked in [#2901](https://github.com/2AMLogic/klayout-tools/issues/2901),
   and the request-feature minimum-version registry in
   [#2877](https://github.com/2AMLogic/klayout-tools/issues/2877). Check
   `environment.remote.runner_compatibility` and
   `runner_compatibility_warning` in the result.

Neither option 1 nor option 3 relaxes `klt signoff --attest`: by default it
still runs every `local_only` command at mint time, so fixing the skew is the
path to prefer — a blocked host unblocks itself, it does not skip the attested
check. The one opt-out is `--skip-local-only`
([#5209](https://github.com/2AMLogic/klayout-tools/issues/5209)), which
refreshes an existing `-o` envelope by carrying that command's already-committed
outcome forward instead of re-running it. The carried outcome is vouched for by
the committed envelope, not by this run, and the flag never mints a first
outcome — so use it only when the change cannot affect that command's result.
See "Toolchain-free runners: `local_only` commands" and "Refreshing on a host
lacking the toolchain" in [`signoff.md`](signoff.md).

### Worker-observed environment (`worker_environment`, [#2834](https://github.com/2AMLogic/klayout-tools/issues/2834))

`environment.remote` (and every `environment.remote.fleet[]` entry for
`hosts > 1`) carries an additive `worker_environment` object describing what
the **job instance** resolved -- distinct from the client-scoped
`provenance` / `client_klt_version` fields, which describe the submitter. The
same runner preflight that writes `runner_identity.json` also writes
`outputs/worker_environment.json` (no second preflight), before the
version-skew gate, so a rejected job still leaves it behind. Capture is
best-effort and cannot change the job: bounded probe timeouts, an
allowlist of observations (never the whole environment or arbitrary manifest
contents), size-capped, serialised with a JSON encoder, errors recorded as
`diagnostics`, and the capture step can never fail the job.

| Field | Meaning |
| --- | --- |
| `capture` | `ok`, `absent` (older worker, no artifact, poll timeout) or `malformed`. When not `ok`, preflight observations are `null`. The worker's simulation report supplies `ngspice_init` and `threads_per_worker` independently. |
| `simulator` | `requested_binary`, `binary_source` (`request` / `KLT_NGSPICE_BINARY` / `PATH`), `selected_path` (binary actually selected on the worker), `version_banner` (full `--version` text, bounded to 2000 chars), `version_probe` (`ok` / `timeout` / `exit_N` / `error` / `unavailable`). Regular ngspice batch captures include `binary_sha256` when the worker resolves the executable. It is a lowercase SHA-256 digest, or `null` if hashing failed. Older captures, unresolved executables, deck-list requests and Xyce requests omit the key. |
| `ngspice_init` | Issue #6045. Corner-mode worker report's `{source, lines, sha256}` (on a deck-list report, issue #9908: the worker's deck report's block, `null` when the worker generated no init or reported none): path-free `source` is `request`, `thread_pin`, `home` or `none`; `lines` is retained only for klt-written `request`/`thread_pin` files, never home contents. Digest is `sha256:<hex>` (`null` for `none`). Missing/legacy, Xyce or malformed observations are `null`. Collected from the worker's simulation report after execution, independently of preflight `capture`, including recovered failed jobs and each fleet shard. Init lines are bounded to 256 entries, 2000 characters per entry and 32768 characters total including newlines; oversized content is rejected as `null`, never truncated beside its full-file digest. The client's `environment.ngspice_init.source` remains `runner`; SSH and deck-mode provenance are outside this field's scope. |
| `model_inputs` | Under `options.stage_model_inputs`: `[{name, sha256}]` digests of the staged model files in `$EDA_INPUT_DIR` -- a sample bounded to the first 64 files; `model_inputs_closure` covers the rest. `null` otherwise or when an older worker does not report it. Lifted to `environment.remote.runner_model_inputs`. **Staged files only**: a runner-resolved, image-baked `.osdi` (issue #3819) is never staged, so it can never appear here -- its digest is `environment.remote.runner_osdi_preload` instead. |
| `model_inputs_closure` | Under `options.stage_model_inputs` (issue #10090): `{count, sha256}` -- how many staged files the worker hashed (every one, up to the stager's 512-file cap) and a SHA-256 over their sorted `(name, sha256)` pairs, which `pdk_stamp_comparison` recomputes from `environment.staged_model_inputs`. `null` otherwise, from an older worker, or when any file failed to hash. |
| `pdk` | `variant` is the requested PDK and `root` is the worker’s `$PDK_ROOT`. The worker probes `$PDK_ROOT/<variant>/SOURCES` for the revision stamp. It reports `stamp_scheme: "sources-sha256"`, the digest in `stamp_sha256`, and bounded text in `stamp_text`. If that file is unreadable, the store marker supplies `stamp_scheme: "store-version-sha256"`, the SHA-256 of its trimmed version string, and `stamp_text: "store:<version>"` -- read from the PDK the worker resolved, by the same nearest-marker rule as `install` (inside the variant tree, then beside its real path; a nearer marker that is present but unusable is not skipped, issue #10102), or, with no resolved tree, from the parent of the real path of `$PDK_ROOT/<variant>` (issue #5318). Stamp fields are `null` when neither probe yields a revision. Under `options.stage_model_inputs`, `models_staged` is true. The worker reports `stamp_scope` as `image` when models are staged or when a deck’s `.include` or `.lib` closure stages one of that unit’s declared `inputs[]` (issue #7981). Otherwise `stamp_scope` is `executed`. The worker also reports `install` and `store_layout` for the PDK it discovers. |
| `cpu_model` | First `model name` from the worker's `/proc/cpuinfo`, else `null`. CPU count stays `physical_cores` / `concurrency` from `status.json`. |
| `omp_num_threads` | The worker's ambient `OMP_NUM_THREADS` at preflight, before klt launches ngspice. A successful capture reports `null` when unset. |
| `threads_per_worker` | Positive integer launch pin from the worker's simulation report, corner or deck-list (issue #9908). An unpinned run, missing report, legacy field omission or malformed value gives `null`. |
| `image_manifest` | Allowlisted fields of a worker-local manifest (`$KLT_IMAGE_MANIFEST`, `/etc/klt-image-manifest.json`, `/opt/klt/image-manifest.json`), or `null` when none exists. This is the worker's own file, not the submitter's AMI selection metadata (`remote.ami_manifest`, `data/remote-sim-ami-manifest.json`, whose `ami_id` is no longer reported since [#9187](https://github.com/2AMLogic/klayout-tools/issues/9187)); a selected image is not evidence of the model bytes executed. Whether an image pins its PDK revision is reported only if the worker manifest says so (`pdk_pinned`); otherwise unknown. |
| `diagnostics` | Bounded list of capture problems (missing binary, unreadable stamp, ...). |
| `pdk_stamp_comparison` | `status` of `match`, `mismatch` (with `warning`) or `not_comparable` (with `reason`: `worker_stamp_unavailable`, `client_stamp_unavailable`, `variant_differs` or `scheme_differs`). Under `models_staged` the comparison is `basis: "staged_model_inputs"` instead -- see below. Under `options.require_pdk_match` it also records `required: true` (and the explicit `expected` pin), and a stamp that cannot stand for the executed files is `not_comparable` whatever the digests say: `models_staged`, or `stamp_scope_image` for a deck unit that executed one of its declared `inputs[]` (issue #7981). On a split deck-list run each `remote.shards[]` entry carries its own `worker_pdk` and `pdk_stamp_comparison` (issue #9399). |
| `engine_build_comparison` | Issue #3095. `status` of `match`, `mismatch` (with `warning`) or `not_comparable`: the worker's `simulator.version_banner` against the submitting client's own `environment.client_engine_build.version_banner` (whitespace-normalised; issue #5566 — on an off-host report `environment.engine_build` is the worker's, so the client's probe is the one kept under `client_engine_build`). `not_comparable` when either side has no banner — never a proven mismatch. A match proves the same banner, not identical build options. With a valid `binary_sha256` on both sides (the worker's `simulator.binary_sha256`, the client's `environment.client_engine_build.binary_sha256`; issue #7959) the object also carries `digest`: `match` or `mismatch`, the same binary or not. `status` and `digest` are independent — `{"status": "match", "digest": "mismatch"}` is the same version built differently. The member is omitted when either hash is absent, `null` or malformed (an older worker capture, a hash that failed), leaving the banner-only object. |

Each worker, including each `fleet[]` member, reports `install` and
`store_layout` for the variant found by PDK discovery. As in the submitter’s
`provenance.pdk`, `install` records the marker’s `sha256`, `version`, `via` and
`synced` fields. Discovery checks the variant directory first and checks its
resolved parent only when the nearer marker is absent. Missing facts are
`null`. The observed layout is `manager_family`, `legacy_manager` or `flat`.
Each field is `null` when its evidence is unavailable. Older captures report
`null` for both. See [Install provenance](pdk.md#install-provenance-install-store_layout-issue-8007).

Discovery can find a variant in a fallback store. For example, if
`$PDK_ROOT` points directly to a marked `sky130A` tree and the worker finds
the requested `gf180mcuD` in `~/.ciel`, `install` and `store_layout` describe
that `gf180mcuD` install. The revision probe still starts at
`$PDK_ROOT/gf180mcuD`, so `stamp_text` can report the `sky130A` marker’s
revision. Revision comparisons use the stamp from that probe.

**Closure-only deck caveat (issue
[#7985](https://github.com/2AMLogic/klayout-tools/issues/7985)): `stamp_scope`
can read `executed` for a deck that ran the caller's models.** On a deck-list
(`decks[]`) batch job, a relative `.include` / `.inc` / `.lib <file> <section>`
target that resolves next to the deck (or next to the file
including it) is staged with the deck's closure on its own. It needs no
`decks[].inputs[]` declaration (see "Pre-composed decks"), and staging it
alone leaves `stamp_scope` at `executed`. With `model.lib` beside the deck
and a unit declared as `{"id": "pinned", "deck": "pinned.spice"}` -- no
`inputs` -- this deck stages the library:

```spice
* pinned.spice -- model.lib sits beside it; inputs[] never names it
.include model.lib
```

The file-bearing `.lib model.lib tt` form stages it the same way. Either way
the worker request's unit lists the file under `includes` only (`inputs` is
empty), and `environment.remote.worker_environment.pdk` reads:

```json
{"variant": "gf180mcuD", "root": "/opt/pdk", "stamp_scheme": "sources-sha256",
 "stamp_sha256": "<hex>", "stamp_text": "open_pdks <hash>",
 "install": null, "store_layout": null,
 "models_staged": false, "stamp_scope": "executed"}
```

even though the engine ran the caller's bytes for it, never the image's. The
stamp identifies the worker image's PDK tree; it cannot establish the origin
of every model the simulator read. The presence or count of a staged include
does not settle that either, because the same closure stages a stimulus or a
measurement block. One unit can carry both sources: a local stimulus staged
through a relative `.include`, and the image's PDK read through a
`$PDK_ROOT/<variant>/...` reference, which the unit lists under `host_resolved`
rather than `includes`. A unit that *does* declare the file in
`decks[].inputs[]` is the separate shape of
[#7981](https://github.com/2AMLogic/klayout-tools/issues/7981).

To verify the staged bytes, hash your local file and compare it with the
entry in the unit's completion record `<outdir>/<id>/unit.json`:

```console
$ sha256sum model.lib
<sha256 of your model.lib>  model.lib
$ jq '.key.includes["model.lib"]' <outdir>/pinned/unit.json
"<sha256 of your model.lib>"
```

`<outdir>` is the report's `outdir` (the `-o` directory; by default
`.klt/sim/` next to the request file). A declared `inputs[]` file is digested
under `key.inputs` the same way. The deck ships byte-for-byte, so its own
directives say which staged files it names: a matching digest shows which
bytes were staged beside the deck, not that the simulator opened them -- klt
does not trace simulator file access.

Four sibling fields sit on `environment.remote` itself (and on each `fleet[]`
member), for a runner whose image has no readable `SOURCES` stamp. The first
pair (issue #5321) attests the `models.lib`; the second (issue #5457) attests
the per-section corner libraries, which carry the identity when there is no
`models.lib` to attest:

- `runner_models_lib_sha256`: the `environment.models_lib_sha256` the runner's
  own `klt sim` reported, i.e. the model card the worker actually loaded;
  `null` when absent or malformed (older runner, error envelope), so
  "unknown" is distinguishable from a value.
- <a id="checkpoint-model-library-comparison"></a>`models_lib_comparison`: `status` of `match`, `mismatch` (with `warning`) or
  `not_comparable` (with `reason`: `no_models_lib`, `runner_hash_unavailable`,
  `client_hash_unavailable` or `models_staged`) comparing it with the client's
  `environment.models_lib_sha256`. Missing data is never a proven mismatch,
  and klt does not fail the run on `mismatch`. `pdk_stamp_comparison` is
  unchanged. Text output prints a `models_lib:` line next to `pdk_stamp:`.
- `runner_corner_section_libs` (issue #5457): one `{name, sha256}` per
  per-section corner library the runner's own `klt sim` reported in its
  `environment.corner_section_libs`, i.e. the libraries the worker actually
  resolved. `null` when the runner reported none (a runner predating #2522,
  an error envelope, a malformed report), and `null` for an ordinary request
  that named no per-section libraries. The runner's `path`/`scope` are
  dropped: the path is the worker's and carries no comparable identity, the
  hash does.
- `corner_section_libs_comparison` (issue #5457): `status` of `match`,
  `mismatch` (with `warning` and the unmatched `names`) or `not_comparable`
  (with `reason`: `runner_libs_unavailable`, `client_libs_unavailable` or
  `models_staged`), comparing that list with the client's
  `environment.corner_section_libs`. **Present only when the client or the
  runner actually reported per-section libraries** — an ordinary request gains
  nothing but `runner_corner_section_libs: null`. Text output prints a
  `corner_section_libs:` line next to `models_lib:`.

Entries compare as **`(name, sha256)` pair membership**, not per name and not
positionally: `name` is a basename, so two libraries in different directories
can share one, and a `--batch-set` shard need only be handed the libraries its
own corners name — a subset of the client's. A runner entry is accounted for
when the client resolved a library of the same basename *and* the same bytes,
so neither a shared basename nor a shard subset reads as a mismatch. As with
`models_lib_comparison`, missing data is never a proven mismatch and klt never
fails the run on the verdict.

**Why `no_models_lib` is its own reason.** A request whose every selected
section names its own `lib` declares no `models.lib` at all (see "Per-section
corner libraries"), so `environment.models_lib` is
`{"path": null, "scope": "absent"}` and `models_lib_sha256` is `null` on
*both* sides by construction. Before #5457 that reported
`runner_hash_unavailable` — indistinguishable from an older or broken runner,
and so read as an image problem no image update could ever fix. It now
reports `no_models_lib`, and `corner_section_libs_comparison` carries the
answer instead. This matters because the request shape these docs recommend
*for* off-host portability (PDK-relative `models.pdk` + a relative `lib`) is
exactly the shape that has no all-device library to point `models.lib` at.

A third sibling covers the OSDI objects the runner loaded (issue #5562):

- `runner_osdi_preload`: the runner's own `environment.osdi_preload` lifted to
  `[{name, sha256}]` in declared order -- the digests of the `.osdi` files the
  worker actually opened, which for a runner-resolved, image-baked object the
  submitting host never sees. `null` when the runner does not report it
  (older runner, error envelope, malformed report), so "unknown" is
  distinguishable from "this request declared no OSDI objects". A malformed
  entry keeps its slot with `null` fields rather than being dropped: the
  array is index-aligned with the declared `options.osdi_preload`, and that
  alignment is what joins each digest onto
  `environment.osdi_preload_runner_resolved[].sha256` (see "OSDI (Verilog-A)
  model preload" below). Present on `environment.remote` for a single job and
  on each `fleet[]` member under sharding.

`pdk_stamp_comparison` compares the worker's stamp with the `SOURCES` stamp
the submitter resolves locally and reports a `mismatch` only when both sides
give the **same variant under the same stamp scheme**; a missing stamp or an
unlike scheme is `not_comparable`, never a proven mismatch. The submitter's
side is stamped from `models.pdk_root` when the request pins one, else --
since issue #5474 -- from the install the PDK search order resolves, i.e. the
very one `provenance.pdk` names and a PDK-relative `models.lib` resolves under.
A batch run therefore gets a comparison without pinning anything, which
matters because `models.pdk_root` is *refused* for `batch`
(`models_pdk_root_host_path`, it is a submitting-host path) and a host whose
PDK lives under `~/.ciel` pins nothing.
`$PDK_ROOT` is that search order's first candidate, not a separate pin (issue
#10163): a `$PDK_ROOT` that discovery does not take for `models.pdk` -- a flat
root with no descriptor whose directory is not named for the variant, or a
root that does not hold the variant -- is skipped for the stamp exactly as it
is for the model library, so the stamp and `models_lib` always describe one
install. To pin an exact variant directory, point `$PDK_ROOT` at a root that
holds it as `<variant>/`, or at a flat root that names the variant (its
directory name, or its `klt-pdk.json` descriptor). `$PDK_ROOT` is read
directly only when the search resolves no install at all.
The `reason` says which: `client_stamp_unavailable` means no install on the
submitting host holds `models.pdk`, or the one that does has neither a readable
`SOURCES` nor a bundle `.pdk-store.json` (set `models.pdk`, and on a host with
no install, `$PDK_ROOT`); `worker_stamp_unavailable` means the runner
reported no stamp (older worker or absent capture); `variant_differs` /
`scheme_differs` mean the two sides name different variants or stamp schemes
(`SOURCES` wins when present, so a `SOURCES` side against a store-only side is
`scheme_differs`).

**Pinned-root layout caveat:** for a root it reads directly (`models.pdk_root`,
or a `$PDK_ROOT` when the search resolved nothing) the client resolves the
variant directory via `pdk.variant_dir_of`, with a legacy `root/<variant>`
stamp-source fallback
when the resolved directory has no readable stamp. The standalone worker
reads `root/<variant>/SOURCES`. A flat worker root with only `root/SOURCES`
normally yields `not_comparable` / `worker_stamp_unavailable` unless the
bundle `.pdk-store.json` fallback supplies a stamp. If that flat root also
contains a non-variant directory named `<variant>` with a different `SOURCES`
file, the client can stamp the root while the worker stamps the nested file:
even the **same install** can then report a misleading `mismatch`. A genuine
nested variant tree (for example, one with `libs.tech/`) is selected by both.
This does not invalidate every flat-client comparison: a flat client and a
correctly nested worker can stamp the same revision and report `match`.
`mismatch` is diagnostic only and does not fail the simulation; in the
ambiguous layout it does not establish revision drift. This caveat concerns
revision stamps, not the staged-model-input digest comparison below.

Each side's PDK revision is also reported in full, independently of the
comparison's status, so a divergence can be attributed from the report alone:

| Side | Where the revision is reported |
| --- | --- |
| Submitter | `provenance.pdk.version` (the `SOURCES` stamp text, or `store:<version>`), with `provenance.pdk.source` naming the search-order step it came from (`search root: ~/.ciel`, ...). Present on `local` and `batch` runs alike. |
| Runner | `environment.remote.worker_environment.pdk.stamp_text` (plus `stamp_scheme` / `stamp_sha256`, and under sharding the same block on each `fleet[]` member). |
| Submitter's model library | `environment.models_lib_sha256` -- a content hash of the top model library file actually loaded. |
| Runner's model library | `environment.remote.runner_models_lib_sha256`, compared in `models_lib_comparison`. |
| Runner's OSDI objects | `environment.remote.runner_osdi_preload` (`[{name, sha256}]`), joined onto `environment.osdi_preload_runner_resolved[].sha256`. |

On a new run, the submitter hashes the top model library, `osdi_preload`
files, and `corner_section_libs` before dispatch. A collection-only attach
or resume hashes the files available to the collecting client.

When `pdk.models_staged` is true the image stamp says nothing about the
executed models, so `pdk_stamp_comparison` instead compares the client's
`environment.staged_model_inputs` digests with the worker's
(`basis: "staged_model_inputs"`, each `fleet[]` member independently). The
worker hashes every staged file -- up to the stager's own 512-file cap, so a
closure the stager accepts is covered in full (issue
[#10090](https://github.com/2AMLogic/klayout-tools/issues/10090); sky130's
model library is 319 files) -- and reports
`worker_environment.model_inputs_closure`: `{count, sha256}`, a digest over
the sorted `(name, sha256)` pairs of every file it hashed. The client
recomputes that digest from its own list, so the comparison does not depend
on how many per-file entries the capture can carry;
`worker_environment.model_inputs` (and `environment.remote.runner_model_inputs`)
keep a bounded 64-entry sample that names differing files. `match` when the
closure digests agree; `mismatch` with `warning` and the `differing` names
when a sampled file's digest differs or is missing; `mismatch` with
`warning` and `worker_file_count` (no `differing`) when the closure digests
differ beyond what the sample can name. `not_comparable` names why:
`client_staged_inputs_unavailable` means the report carries no
`staged_model_inputs`; `client_staged_inputs_incomplete` means an entry lacks
`name` or `sha256` (dropped evidence never reads `match`);
`worker_model_inputs_unavailable` means the worker hashed nothing;
`variant_differs` means the worker's `pdk.variant` is not the request's
`models.pdk`; `worker_model_inputs_truncated` means a capture written by an
older client -- no closure digest, and more staged files than its sample.
`client_stamp` carries the submitter's own `SOURCES` stamp (`variant`,
`stamp_scheme`, `stamp_sha256`) when readable, so a caller can pin the PDK
revision. klt does not fail the run on a mismatch; the caller decides.
A deck-list job that reads a declared input reports `stamp_scope: "image"`
with `models_staged: false` (issue #7981). The scope alone does not switch
`pdk_stamp_comparison` to the digest basis -- only `options.stage_model_inputs`
does, on corner-mode runs -- so a deck job's comparison still compares the
worker image's stamp with the submitter's local PDK stamp. To confirm the bytes
a deck unit ran, read the `key.inputs` and `key.includes` hashes in its
`<outdir>/<id>/unit.json`, which cover every declared input and staged include
by unit-relative name. Under `options.require_pdk_match` that comparison
is graded `not_comparable` with reason `stamp_scope_image` (issue
[#9399](https://github.com/2AMLogic/klayout-tools/issues/9399)): the image
stamp does not describe the model bytes that ran, so it can neither pass
nor fail the check.
The text summary prints `pdk_stamp: <status> (<reason>)` (plus the `mismatch`
warning) and `models_staged: <bool>` for batch runs; set
`options.stage_model_inputs` to execute the submitter's model files
(`models_staged: true`). It is also the workaround when a runner image lacks the requested PDK
variant (`no supported-layout PDK install providing variant '...'`): the
diagnostic then carries a hint naming it. A matching stamp does not prove model-closure equality
(see #3071), and a matching major version (`engine_version`, the top-level
simulator version) does not imply the same build: compare `version_banner`
and `selected_path` for build identity (`engine_build_comparison` does this
against the client's own `environment.client_engine_build`, issue #5566).

A batch run that aborts with ngspice's `could not find a valid modelname`
gets these facts inline (issue #5593): the surfaced
`model_bin_range`/`ngspice_fatal` diagnostic still names the instance,
model and sizing quoted in the engine log, but with a usable worker capture
(`capture: "ok"`) its trailing advice no longer sends the reader to their
own bin cards -- cards a local-pass/fleet-fail abort has typically already
ruled out. It instead states the fleet's observed `pdk.variant` and
`stamp_sha256` (plus the `SOURCES` revision token when parseable), the
`pdk_stamp_comparison` status (and `reason` when `not_comparable`), and the
lever that removes the divergence: set `options.stage_model_inputs: true`
so the fleet executes the submitter's own model closure instead of the
image's. A run that already staged its models is not told to stage again --
the bin cards that failed to select a model are then the submitter's own,
and the diagnostic says so, pointing at the
`worker_environment.model_inputs` digests. Without a usable capture
(legacy worker, `absent`/`malformed`, or a non-batch backend) the
diagnostic keeps its pre-#5593 wording byte for byte. The diagnostic
attributes; it does not certify -- a matching stamp still would not prove
model-closure equality (#3071).

Coverage: the `batch` backend only, single jobs and every sharded member
(mixed worker identities stay individually visible; recovered failed-job
artifacts are included). Deck-list (`decks[]`) batch reports carry it too (blocking,
`--attach`, and recovered failed jobs). The `remote` (SSH) backend does not write this
capture yet and reports no `worker_environment`. Workers that predate the
capture, or lack `python3`, report `capture: "absent"`.

### Failed jobs: output recovery and the diagnostic you get

When a job reaches a terminal `failed`/`timeout` state with an exit code
outside `klt sim`'s own `0`/`3`/`4`, the client makes **one bounded,
collection-only attempt** to download `outputs/` and read `report.json`; when
that holds no error envelope, it also reads the tail (at most 64 KiB) of
`stderr.log` and parses the trailing JSON object starting at column 0 — the
shape klt's `emit_error` writes — ignoring any warning lines before it. It
never resubmits or re-launches the job. The collected object is classified
the same way whichever file it came from:

| Collected `report.json` / `stderr.log` envelope | Result |
|---|---|
| klt error envelope (`{"schema_version": 1, "error": {"command", "message"[, "code"]}}`, see [json-contract](../json-contract.md)) | Every requested corner is reported with the job's `batch_job_failed`/`batch_job_timeout` diagnostic whose `message` carries the runner's own `error.message`; `error.code`, when present, is attached as `runner_code`. |
| Missing, invalid JSON, non-object, unrelated object, empty/invalid `corners`, or an ordinary report on a non-sim exit code — and no envelope in `stderr.log` | Existing fallback (`... without a usable report`), with a short `[output recovery: ...]` note saying why recovery found nothing and pointing at `harness.log`. |
| Download itself fails | Same fallback, the collection error is noted; the primary job failure is never replaced. |

A `done` job (or exit 3/4) whose collection fails still raises as before. A
`batch_poll_timeout` or `batch_job_interrupted` is not a terminal failure
(the job may still be running or be re-launched), so no recovery is
attempted. Raw logs are never copied into the
JSON; use the retained artifacts below.

While a job is waiting, `klt sim` writes one progress line per state change
to **stderr** (never stdout, so the JSON report is unchanged):
`klt sim: batch job <job_id>: submitted` / `launched` / `running` /
`interrupted` / the terminal state. Unchanged polls print nothing. A sharded
request (`remote.hosts` > 1) prints one such stream per shard; the job ids
tell them apart. A job that has published no `status.json` 1800s after
launch (instance never launched or booted, e.g. a saturated fleet cap) ends
as `batch_poll_timeout` saying it never started, instead of waiting out the
serial `batch.poll_timeout_s` budget; a job whose `status.json` appeared
keeps that budget.

A job killed at the fleet's whole-job ceiling is the common `timeout` case.
Its `report.json` is truncated or missing, so every unit stays
`batch_job_timeout`. The client never parses a partial report, and it never
infers that a unit completed from status timing. To avoid this, size the job
before submitting it; see "Three budgets, and the fleet's whole-job ceiling"
above. A `decks` request is the one exception: each finished deck's own
completion record is evidence, so the decks whose record verifies are
reported — see [Recovering finished decks after a whole-job
timeout](#recovering-finished-decks-after-a-whole-job-timeout-9412).

**Note.** Only an envelope's structured `message`/`code` reach the JSON; raw
`stderr.log` text never does, except the bounded, character-sanitized tail
(1500 bytes) the job's own `batch_job_command_failed` envelope quotes when the
job died without producing any envelope. The stderr capture is part of the command
the *submitting* client generates, so it works whatever klt version the fleet
image runs. When neither file yields an envelope, the reason is in
`harness.log` (and `stderr.log`) under the job's S3 prefix.

### Portable deck and log (`options.portable_artifacts`, [#3052](https://github.com/2AMLogic/klayout-tools/issues/3052))

With `options.keep_artifacts`, `corner.cir` and the engine log
(`ngspice.log` / `xyce.log`) name the absolute paths of the machine that ran
them. Set `options.portable_artifacts: true` (boolean, default `false`; a
no-op without `keep_artifacts`) to have klt rewrite them, after the corner
finishes, so they can be committed as the raw record of a run:

| Token | Stands for |
|---|---|
| `$CORNER_DIR` | the corner's own artifact directory |
| `$PDK_ROOT` | `$PDK_ROOT` from the environment, when set |
| `$MODELS_DIR` | the directory of `models.lib` |
| `$SECTION_LIB_DIR_<n>` / `$OSDI_DIR_<n>` | further `corner_section_libs` / `osdi_preload` directories |
| `$REQUEST_DIR` | the directory holding the request file |
| `$ARTIFACTS_DIR` | the artifacts root (`--outdir`) |
| `$HOME` | the user's home directory |

Where roots nest, the earlier row wins (so a model file under `$PDK_ROOT` is
`$PDK_ROOT/<rel>`); a root is replaced only as a whole path prefix, and its
symlink-resolved form is replaced too. The same substitution is applied to
`netlist.expanded.cir` (the include-expanded netlist copy) and `.spiceinit`
in the corner directory. Paths outside every root are left as written.

The persisted `corner.cir` is **a record, not a re-runnable input**: ngspice
does not expand `$VAR` in include paths, so klt executes the real-path deck
and rewrites it only after the engine has exited. With the option off, deck
and log bytes are unchanged.

`environment.portable_artifacts.substitutions` lists each token and what it
stood for (normalised like every other path in the report, never a host
path). The inputs stay identified by `environment.models_lib_sha256` and
`environment.netlist_closure`; the `$MODELS_DIR` entry repeats
`models_lib_sha256`. Output is deterministic for a given environment: the
same request from two checkout locations yields byte-identical deck and log.

Backends: `local` and `local-parallel` apply it directly. On `batch` and
`remote` the worker runs the forwarded request, so the option applies on the
worker and the returned `artifacts/` are already portable. `klt
env-provenance scan` over a portable deck or log reports no `home-path`
findings.

### Getting the per-corner deck and ngspice log through klt

Set `options.keep_artifacts: true` (and pass `--outdir DIR` to choose where
they land). The job writes `artifacts/` inside its `outputs/`, klt downloads
it, and each corner's `artifacts.deck` / `artifacts.log` point at the local
copies under `DIR` (one `DIR/<job_id>/` subdirectory per shard when
`hosts > 1`). This works for any run that produced a simulator report,
including failed corners and exit-3/4 jobs.

What comes back for a kept corner, per corner directory: `corner.cir`, the
engine log (`ngspice.log` / `xyce.log`) and, when the request needs them,
`.spiceinit`, a generated netlist and the waveform files. Two things are made usable on
the submitting host ([#7905](https://github.com/2AMLogic/klayout-tools/issues/7905)):

- **The deck's netlist include.** A kept `corner.cir` points to the submitted
  netlist, or to the installed `netlist.expanded.cir` or
  `netlist.supply_waveforms.cir` when the worker generated that copy for the
  corner. These copies preserve the worker's include expansion and the
  corner's swept supply levels. Includes of staged DUT files point back to
  their original files on the submitting host, even when staging renamed
  two files with the same basename. On a receiptless attach to a legacy job
  that reported no input digests, a missing local include prevents klt from
  mapping those paths. The report and any retained log are still collected,
  and the generated netlist keeps the worker's staged include paths.
  Replay still requires any worker-resolved model libraries at their
  recorded paths. Portable records keep their
  `$REQUEST_DIR` and `$CORNER_DIR` tokens.

- **A missing engine log is stated.** If a corner reports no log, or its
  reported log was absent from this job's collected files, it carries one
  `info` diagnostic, `engine_log_not_retained`. A file left at the same
  path by an earlier job does not count. The diagnostic includes the
  `job_id` to inspect (`s3://<bucket>/<jobs prefix>/<job_id>/outputs/`; the
  report never prints the bucket). It is additive: no existing field
  changes, an `info` note never regrades the corner, and a unit that never
  started an engine (`budget_exceeded`, `lost_shard`, ...) does not get one.
  The tail of the engine log for a *failed job* is still surfaced in the job's
  `batch_job_failed` message as before.

Limitations: if the job failed before ngspice ran (a validation error, a
failed upload) no deck or log exists, so there is nothing to retrieve. In that
case the diagnostic and `environment.remote` give `job_id` and `region`;
the remaining evidence (`status.json`, `harness.log`, `outputs/`) lives at
`s3://<bucket>/<jobs prefix>/<job_id>/` (the bucket is your configured
`batch.bucket`; reports never print it, see "Reports omit the bucket" below).

### Reports omit the bucket

`environment.remote.bucket` is no longer emitted (issue #3777). The batch
bucket name embeds the fleet's AWS account number, and `--report-out` reports
are meant to be committed unmodified as evidence, so emitting it published
that number from any public repo. `job_id` and `region` stay, which is enough
to `--attach`; the receipt and shard-manifest files in the artifacts directory omit it
too (issue #4079: canary repos commit them), while the
`--submit-only` / `--status` stdout outputs still carry `bucket` (operational, not
committed evidence). Report-bound text (poll-timeout and interrupt messages,
`harness_log`) shows `s3://<bucket>/...` literally in place of the name.

### Keeping only the report, deck and measurements from a batch run

The batch job always writes its artifacts under `$EDA_OUTPUT_DIR/artifacts`
on the fleet, but they are only **installed into your `--outdir`** when the run
keeps artifacts: `options.keep_artifacts: true`, or something that forces it
(`options.waveforms`, `--plot`, declared complex vectors, a two-port analysis).
With none of these set, no raw waveform files are installed locally
(`_install_batch_artifacts` is gated on `keep_artifacts`); the report, deck and
measurements come back in the report itself. There is no separate
`--artifacts` switch: leave `keep_artifacts`/`waveforms` unset (and drop
`--plot`) to keep the local tree small (issue #5036). Collecting fewer files
on the fleet side is out of scope.

### Post-processing waveforms from a batch run locally

Per-corner waveforms come back from `batch` the same way as from `local`, as
long as **both** `options.waveforms: true` and `options.keep_artifacts: true`
are set (`waveforms` alone captures the rawfile on the job instance, but
nothing is brought home without `keep_artifacts`). Both options are forwarded
verbatim to the job's own `klt sim`; `batch` adds no trace-related refusal.
Pass `--outdir DIR` to choose where the artifacts land:

```json
{ "backend": "batch", "analysis": {"kind": "tran", "args": "1n 1u"},
  "options": {"waveforms": true, "keep_artifacts": true} }
```

Each corner's `artifacts.waveform` / `artifacts.raw` / `artifacts.log` /
`artifacts.deck` then point at local copies under `DIR` (under
`DIR/<job_id>/` per shard when `hosts > 1`), so a local script can read the
per-corner waveform JSON exactly as it would after `--backend local`.
`options.waveforms` is refused for `analysis_steps[]` sequences on every
backend. Regression: `test_run_sim_batch_returns_per_corner_waveform_artifacts`.

For a `noise` analysis, `artifacts.waveform` holds only the integrated plot
(`onoise_total`/`inoise_total`, one point). The per-frequency spectrum -- what
you need to re-derive band integrals or fit slopes offline -- comes home beside
it as `artifacts.waveform_spectrum` (`waveform_spectrum.raw.json`), under the
same two options and with the same local path rewriting. An older runner image
omits it silently rather than being refused; see "Noise spectrum:
`artifacts.waveform_spectrum`" for how to tell.

### gf180 local-versus-batch troubleshooting checklist

A gf180mcuD netlist was reported to simulate locally but fail on the fleet
with `could not find a valid modelname` at a binned `nfet_03v3` instance
(`W=300u L=6u nf=12`), while a single-device control (`W=10u L=1u`) worked.
The cause is **not established**; treat the following as an investigation
aid, not a diagnosis. Equal PDK commits, equal library hashes and an equal
ngspice major version do not by themselves show the two executions are
equivalent.

0. Read `environment.remote.worker_environment.pdk_stamp_comparison` first
   (the worker's PDK `SOURCES` stamp, or under `options.stage_model_inputs`
   the per-file sha256 of the shipped model files, against the submitter's).
   A `match` does not prove the model closures are equal. Each side's revision
   is reported whatever the comparison says: the submitter's in
   `provenance.pdk.version`, the runner's in
   `environment.remote.worker_environment.pdk.stamp_text`, and the two model
   library hashes in `environment.models_lib_sha256` /
   `environment.remote.runner_models_lib_sha256` (compared in
   `models_lib_comparison`) -- quote all four when reporting a divergence.
   Do **not** reach for `models.pdk_root` here: it is refused for `batch`
   (`models_pdk_root_host_path`), and since #5474 the submitter's stamp comes
   from the search-resolved install anyway, so no pinning is needed. The fatal
   ngspice line and its code (`model_bin_range`, `ngspice_fatal`, ...) are on
   the errored unit's `diagnostics` even without `options.keep_artifacts` --
   and since #5593, when the worker capture is usable, that same diagnostic
   names the fleet's observed variant/stamp, the comparison status, and
   `options.stage_model_inputs: true` as the remedy for exactly this
   local-pass/fleet-fail model-selection abort.
1. Run with `options.keep_artifacts` locally and on `batch`; diff the
   generated per-corner decks (`artifacts.deck`) and logs.
2. Compare how every `.include`/`.lib` resolved: the expanded paths and
   section names in each deck/log, and their order relative to the netlist.
3. Compare the model inputs actually present on the job instance (the
   staged closure under `options.stage_model_inputs`, or the image's PDK
   tree) rather than the commit the request names.
4. Compare simulator build identity (`environment.engine_version` plus the
   full ngspice banner in the log) and any compatibility/init settings
   (`.spiceinit`, `ngbehavior`) each side applied.
5. Bisect the failing instance against the control: same deck with the
   device at `W=300u L=6u nf=12` vs `W=10u L=1u`, to see which bin the
   model selection depends on.

6. Read the `model_bin_range_preflight` diagnostic (in `--dry-run` and in
   the run report's top-level `diagnostics`). Since #5138 it reads the
   `lmin`/`lmax`/`wmin`/`wmax` of the `.model <name>.<n>` bin cards in the
   resolved model library (following `.include`/`.lib` file references) and,
   for the first MOS instance whose `w`/`l` lies in no bin, names the
   instance, model, `w_um`/`l_um` and the `nearest_bin` (additive fields;
   `source: "model_library_bins"`). It checks sub-100u and `m>1` instances
   too, ignores `nf`, and skips expression-valued `w`/`l`. When the library
   is unreadable, the model is unbinned, or no miss is found, it falls back
   to the older 100u width heuristic (#4976). It is advisory: it never
   rejects a netlist, and a clean preflight does **not** prove the fleet's
   ngspice resolves the same bins as your local one. It reads only the
   library on the submitting host, not the fleet's copy.

Only a reproducible difference from these steps justifies a simulator or
model change; none is made on the strength of the original report.

2am operates the batch AMI bake, job bucket, security group, submit role
and scheduled reconciliation. A configured batch preflight uses the submit
profile's existing GetObject access to read the published sim image identity.
The test suite exercises this through an injected command runner.

**Worked example: [`examples/sim-batch/`](../../examples/sim-batch/README.md).**
The same 5-corner ring-oscillator matrix as `examples/sim-remote/`, with
`backend: "batch"` — the live-run report slot is deliberately empty until
those 2am prerequisites are done.

### Transient convergence differs between local and batch

([#6720](https://github.com/2AMLogic/klayout-tools/issues/6720)) A transient
grid can return every unit `status: "error"` with `singular_matrix` /
`nonconvergence` diagnostics on `--backend batch` while the same deck, models
and corner converge under `--backend local`. That symptom does not establish
the cause (worker solver build, init file, thread settings, model closure, or
the deck itself); the batch report already carries the worker-side evidence
that separates them. When **every** unit (at least two) of a `batch` run fails
this way, the report's top-level `diagnostics[]` carries one
`batch_convergence_all_failed` warning with a summary of the worker evidence.
The fields below are also available for a single corner. On a sharded run,
read `worker_environment` under each `environment.remote.fleet[]` entry.

| Field | What it tells you |
| --- | --- |
| `environment.remote.worker_environment.engine_build_comparison.status` | `match`, `mismatch` or `not_comparable`: the worker's `ngspice --version` banner against the client's (`environment.client_engine_build`). `mismatch` means the solver build can differ; `match` proves only the same banner, not identical build options. |
| `environment.remote.worker_environment.engine_build_comparison.digest` | Issue #7959. `match` or `mismatch`: whether the worker ran the client's *binary*, comparing `simulator.binary_sha256` with `environment.client_engine_build.binary_sha256`. Read it beside `status`, never instead of it: `status: "match"` with `digest: "mismatch"` is the same ngspice version built differently, so treat it as a build difference even though the banners agree. Absent when either side has no valid hash, which means only the banner was compared. On a sharded run each `fleet[]` member carries its own. |
| `environment.remote.worker_environment.ngspice_init.source` and `.sha256` | Which init file the worker's ngspice read (`request`, `thread_pin`, `home` or `none`) and its digest. The digest is comparable to `environment.ngspice_init.sha256` of a `--backend local` run: a different digest means different init content. For `request`/`thread_pin` the entry's `lines` show the file (a `thread_pin` digest also covers the `set num_threads=N` line, so compare `lines` before reading a mismatch as a settings difference); for `home` only the digest is kept ([#6045](https://github.com/2AMLogic/klayout-tools/issues/6045)). |
| `environment.remote.worker_environment.omp_num_threads` | Ambient `OMP_NUM_THREADS` from worker preflight. Check `capture` to distinguish an unset variable from an absent or malformed capture. |
| `environment.remote.worker_environment.threads_per_worker` | The pin klt resolved for the simulator launch, from the collected worker report. For example, `omp_num_threads: null` with `capture: "ok"` and `threads_per_worker: 2` records an unset ambient variable and a launch pin of two. Neither field measures runtime thread usage. |
| `environment.ngspice_options` | The solver options the request declared. Normal batch collection checks the runner's echo. Absent when none was declared. |

For a model-closure difference rather than a solver one, read
`pdk_stamp_comparison` and `models_lib_comparison` as in steps 0 and 3 of the
gf180 checklist above.

**One-corner canary.** Select one transient corner in a copy of the request,
keep the same deck and models, and set `options.keep_artifacts: true`. Run it
twice with separate output directories. Explicit backend selection sends the
single batch unit to the fleet even on hosts that default single units to local.

```sh
klt sim one-corner.json --backend local --outdir local
klt sim one-corner.json --backend batch --wait-for-capacity 600 --outdir batch
```

Compare the two saved reports, including a completed run with an errored corner.
An error before submission produces no worker evidence.

```sh
jq -s '
  def init: if . == null then null else
    {source, sha256} + (if .source == "request" or .source == "thread_pin"
                        then {lines} else {} end) end;
  def outcomes: [.corners[] | {corner_id, status}];
  .[0] as $l | .[1] as $b |
  $l.environment as $le | $b.environment as $be |
  {local: {outcomes: ($l | outcomes), probe: $le.engine_build.probe,
           banner: $le.engine_build.version_banner, init: ($le.ngspice_init | init),
           declared_options: $le.ngspice_options, launch_pin: $le.threads_per_worker,
           ambient_omp: "unrecorded"},
   batch: {outcomes: ($b | outcomes), declared_options: $be.ngspice_options,
           workers: [($be.remote | .fleet // [.])[] | .worker_environment as $w |
             {job_id, runner_klt_version, capture: ($w.capture // "unknown"),
              probe: $w.simulator.version_probe, banner: $w.simulator.version_banner,
              init: ($w.ngspice_init | init), launch_pin: $w.threads_per_worker,
              ambient_omp: $w.omp_num_threads}]}}
' local/report.json batch/report.json
```

Each job supplies its own banner and probe status even when the fleet-wide
`environment.engine_build.probe` reports `disagreement`. A null init block
means the observation is unavailable. A recorded `source: "none"` means the
worker found no init file. Compare home files by digest only. A null launch
pin means the report supplies no pin. The local report omits ambient OpenMP
settings. For the generated cards and the first solver error, compare the
paths in each corner's `artifacts.deck` and `artifacts.log` as described in
"Getting the per-corner deck and ngspice log through klt".

`--dry-run` cannot serve as the canary: by contract it returns before any
backend, so it never contacts the worker (it checks the request, not the
worker's solver).

A difference in these fields is a lead, not a proof; only a reproducible
difference justifies a simulator, model or runner-image change.

### Local OSDI preflight and runner evidence

`klt pdk osdi --load-probe` verifies the models declared by the local PDK
and records their ordered digests. A harness can embed its `identity` block
in a preflight record. A simulation records the files the request actually
preloaded in `environment.osdi_preload[]`. For a batch run, compare the
expected digests to `environment.remote.runner_osdi_preload` from the
worker that performed the simulation. A client-machine preflight describes
only that client's install. [Verification and pin-file format](pdk.md#klt-pdk-osdi)

## Pre-composed decks (`decks` requests)

`klt sim`'s off-host backends are the sanctioned route to off-host
simulation capacity, but the corner contract above has klt *compose* each
per-corner deck itself from `corners.*`, `analysis` and `measurements[]`.
A verification harness that already renders its own decks (PDK `.lib`
section selection, derived `.meas` expressions, per-point `.param`s,
`.save` retention lists) and mints its own evidence from the raw logs needs
the **transport, not the corner engine**: re-expressing the campaign as a
corner request would mint a *different* artifact from the one its existing
evidence was minted by ([#2804](https://github.com/2AMLogic/klayout-tools/issues/2804),
re-filing #2464).

A request carrying a **`decks` list** is a deck-list request: klt runs each
deck verbatim with `ngspice -b`, in an isolated directory, and returns each
unit's raw stdout/stderr and declared output files. There is no corner
expansion, no deck composition, no measurement parsing, and no pass/fail
grading of the circuit — the caller diffs its own evidence. All four
backends accept deck-list requests (`local`, `local-parallel`, `remote`,
`batch`); the off-host ones push the deck closure and run the *same* deck
runner on the worker (`klt sim … --backend local-parallel` there lands back
in the deck path), exactly as corner jobs do.

```json
{
  "backend": "batch",
  "models": { "pdk": "sky130A" },
  "decks": [
    {
      "id": "tt_27c_3v30",
      "deck": "rendered/tt_27c_3v30.spice",
      "inputs": ["dut.spice"],
      "outputs": ["out/measure.raw"],
      "timeout_s": 3600
    }
  ],
  "options": { "max_workers": 4 }
}
```

### Request fields

| Field | Type | Description |
| ----- | ---- | ----------- |
| `decks[]` | array\<object\>, required | The units to run. Each entry: `id`, `deck`, optional `inputs[]`, `outputs[]`, `timeout_s`. Every rejectable condition below fails before any upload, SSH push, or fleet launch (exit 1). |
| `decks[].id` | string, required | Unique unit identifier; doubles as the unit's directory name under `outdir`, so it must be a single path segment (no `/`, no `..`). |
| `decks[].deck` | string, required | Path to the pre-composed deck. Relative paths resolve against the request file's directory. **Shipped byte-for-byte** — never rewritten. |
| `decks[].inputs[]` | array\<string \| {path, name}\> | Extra input files copied into the unit directory. A bare string lands at its basename; the object form names the destination explicitly. Destinations must be relative and traversal-free. |
| `decks[].outputs[]` | array\<string\> | Unit-relative paths the deck is expected to write (parent directories are created up front). After the run each is reported as present (`outputs`) or absent (`missing_outputs`) — a missing output is evidence, never a silent drop. Outputs must not name a staged input. |
| `decks[].timeout_s` | number | Per-unit wall-clock budget. Defaults to `options.timeout_s`, then `120` (the corner default). Exceeding it kills the engine; whatever it emitted first is kept. |
| `engine` | string | Must be `"ngspice"` (the default). Deck transport composes and grades nothing, so there is no `xyce` deck path. |
| `models.pdk` / `models.pdk_root` | string | Image selection for `remote`/`batch` — the same field, semantics, and validation as corner requests (`remote` refuses to provision without `models.pdk`; `batch` validates it against the published fleet images). Independent of any corner axis; PDK model files stay on the image. |
| `options.timeout_s` | number | Default per-unit timeout (see `decks[].timeout_s`). |
| `options.max_workers` | integer | Worker-pool size for `local-parallel`; overridable with `--max-workers`, capped by `$KLT_SIM_MAX_WORKERS`, same as corners. |
| `options.mem_per_worker_mb` | number | Per-worker memory footprint in MiB (positive). Lowers the `local-parallel` pool to what the running host's available memory fits, same as corners (see "Memory cap"); forwarded in the worker request for `remote`/`batch`. An invalid value is an application error (exit 1) before any upload or launch. |
| `options.threads_per_worker` | integer | Same meaning and rule as corners ("Threads per worker"): a positive integer pins every unit through `set num_threads=<N>`, the first line of the `.spiceinit` klt writes in each unit's directory, a one-deck request included. Unset, units that would share the host — the pool resolved on the executing host can run more than one of the job's pending decks at once — get `set num_threads=1`; a lone worker keeps the ambient settings. Forwarded in the worker request for `remote`/`batch`, so the pin resolves where the decks run. An invalid value is an application error (exit 1) before any upload or launch. |
| `options.ngspice_binary` | string | Same resolution rules as corners (issue #2423). Interpreted on the *executing* host. |
| `options.ngspice_init` | array\<string\> | Same meaning as corners (issue #2520): each string becomes one line of the `.spiceinit` written into every unit's own directory before `ngspice -b` runs there (issue #5738), on every backend. Replaces the executing host's `$HOME/.spiceinit` — lines must be complete. A unit staging its own `.spiceinit` while this is set is rejected by name (with the option unset the staged file is kept, after the thread pin when one is in effect). A `batch` deck list carrying the option needs a fleet runner `>= 0.10.0` (issue #9024): a runner that predates it drops the lines, so under the default `runner_version_check: "enforce"` the submit (and `--dry-run`) is refused before launch when the published image is known to be older, and a runner learned only after the run is reported `runner_request_features.status: "unsupported"`. |
| `remote.*` / `batch.*` | object | The same backend blocks corner requests carry; only read for the matching backend. `remote.hosts` sharding is refused for deck requests — one off-host job runs the whole list across its own worker pool. |

A deck-list request must not also declare `netlist`, `corners`, `analysis`,
`analysis_steps`, `measurements`, `monte_carlo`, `exclude`, or
`netlist_source` — a document declaring both is ambiguous about what
should run, so it is rejected by name.

The corner-only CLI knobs are likewise refused for deck requests:
`--hosts`, `--budget-s`, `--plot`, `--fail-fast-probe`, and
`--fail-on-diagnostic`. `--dry-run` (validates staging, launches nothing) and
`--wait-for-capacity SECONDS` (overrides `batch.capacity_wait_s`; `batch` only;
`$KLT_BATCH_CAPACITY_WAIT_S` is the environment default)
are accepted. `--resume` (`options.resume`) is **accepted** on
`local`, `local-parallel` and `batch` with deck-specific semantics — see
"Resuming a deck run" below — and refused on `remote`. `--submit-only` and
`--attach <job_id>` apply to a deck list on the `batch` backend (one job, one
job id; see "Asynchronous submit, status and cancel"); they cannot be combined
with `--resume`. `--require-pdk-match` (`options.require_pdk_match`) is
accepted on `batch` and grades each collected unit against its worker's PDK
revision — see "Requiring a PDK revision match"; it keeps a one-deck request
on a host-default `batch` backend, is refused on every other backend, and
cannot be combined with `--resume`.

### Preservation and isolation

- **Deck bytes are preserved.** Unlike the corner path — whose stager
  rewrites `.include` directives to flat staged names — a deck ships
  byte-for-byte (the unit's `deck_sha256` hashes exactly what the engine
  read). The deck's `.include`/`.inc` closure — and the file of every
  `.lib <file> <section>` model reference — is staged instead at each
  target's *declared relative path* inside the unit directory, so the
  unmodified directives resolve there. A target that cannot be staged that
  way — an absolute path outside the PDK roots, a `..`-climbing relative,
  a file that resolves nowhere on the submitting host — is a named error
  before any billable launch. `$VAR`-bearing and PDK-rooted targets stay
  the executing host's to resolve, exactly as in the corner path (and are
  listed in the unit's `host_resolved`; the executing host expands `$VAR`/`~`
  in them before running the engine). Staged files are followed
  recursively, bounded by the same 64-file / 32 MiB caps as corner
  staging.

  To name a file in the *runner's* PDK from a deck, write it as
  `$PDK_ROOT/<relative path>` (or `${PDK_ROOT}/...`) in `.include`/`.inc`,
  `.lib <file> <section>` and `pre_osdi <file>` — with only `models.pdk`
  set. The runner expands the variable into a sidecar copy of the deck
  (`.klt-expanded-<deck>`) that ngspice runs; the shipped deck and its
  `deck_sha256` stay byte-for-byte as submitted. An absolute path under the
  *submitting* host's `$PDK_ROOT` is not rewritten (the deck is never
  modified) and is refused with a message naming this spelling.

  For example, on a runner with `gf180mcuD` installed, a corner request
  resolves `models.lib` relative to the variant selected by `models.pdk`.

  ```json
  {
    "models": {"pdk": "gf180mcuD", "lib": "libs.tech/ngspice/sm141064.ngspice"},
    "corners": {"process": ["typical"]}
  }
  ```

  The runner's `$PDK_ROOT` points to the parent of the variant directory.
  Include the variant in the deck's `.lib` card to load the same section.

  ```spice
  .lib "$PDK_ROOT/gf180mcuD/libs.tech/ngspice/sm141064.ngspice" typical
  ```

  With `PDK_ROOT=/opt/pdk`, the runner expands the path to
  `/opt/pdk/gf180mcuD/libs.tech/ngspice/sm141064.ngspice`.
  The braced spelling `${PDK_ROOT}/` gives the same path.
  Omitting `gf180mcuD/` gives `/opt/pdk/libs.tech/ngspice/sm141064.ngspice`
  even when the request selects `gf180mcuD`. An off-host `--dry-run` can
  classify either reference as runner-resolved (`host_resolved`) without
  checking whether the library exists on the runner. See
  [which gf180mcu variants an image ships](#gf180mcu-image-variants).

  `pre_osdi` targets are classified like include targets: `$VAR` →
  `host_resolved`, absolute elsewhere → named error before launch, relative →
  staged at its declared path (shipped, not scanned).
  `--dry-run` on an off-host backend stages the netlist the same way, so it
  reports these refusals before any run directory exists. A one-token
  `.lib <section>` … `.endl` *definition* names no
  file and is left alone; any other `.lib` shape (no arguments, more than
  two, unbalanced quotes) is rejected by name.
- **Identical staged files are uploaded once per job.** A grid sweeps
  corners against one model set, so every unit stages the same closure.
  On `remote` and `batch`, files whose bytes are identical (sha256) are
  shipped **once** and referenced by every unit that needs them, so a job
  of N units sharing M identical includes transfers `N + M` files rather
  than `N × (1 + M)`
  ([#5539](https://github.com/2AMLogic/klayout-tools/issues/5539)). This is
  invisible to the deck: each unit's declared in-unit destination is
  unchanged (the worker *copies* each staged file into every unit
  directory), two files that share a basename but differ in bytes are still
  shipped separately, and `deck_sha256` and the `--resume` key are
  byte-identical either way. A sharded deck-list run dedups within each
  shard job, which is the granularity that gets uploaded.
- **Units are isolated.** Each unit runs in its own directory
  (`<outdir>/<id>/`), recreated fresh every run (except a unit `--resume`
  skips, which is left untouched). Its deck, declared
  inputs, and staged closure are copied there under the declared names, so
  two units may share filenames freely. `stdout.bin` and `stderr.bin` at
  the unit root are reserved for the captured streams: no deck, input,
  staged include, or declared output may claim them; so does `unit.json`,
  the completion record `--resume` reads. `ngspice -b <deck>`
  runs with the unit directory as `cwd` — the invocation a local `ngspice -b` in the
  caller's own harness would be.
- **Streams are evidence, untouched.** Each unit's engine stdout and
  stderr are captured as separate **binary** files (`stdout.bin`,
  `stderr.bin`) with no decoding, stripping, or normalization.
  Byte-for-byte means preserving what the worker's engine emitted:
  equality with a separate local run requires matching engine build,
  inputs, and environment — paths, banners, and timing can differ. klt
  never normalizes logs to manufacture equality.

### Response

The report carries `"mode": "decks"` so a consumer can tell it from a
corner report at a glance. `schema_version` is `klt sim`'s own (versioned
per command, see [`docs/json-contract.md`](../json-contract.md)); the deck
report is the additive `mode: "decks"` shape under that version. Stream
and output paths are **relative to `outdir`** — the artifacts directory on
the machine that assembled the report (the caller's, after an off-host
run's collection) — so a unit's evidence is `<outdir>/<id>/stdout.bin` and
so on, under any backend. The report's `outdir` field itself is the
committable `{path, scope}` object, not an absolute string
(`schema_version` `4`,
[#9226](https://github.com/2AMLogic/klayout-tools/issues/9226)); see
[Resolving a list report's `outdir`](#resolving-a-list-reports-outdir-9226)
for how a reader finds the directory.

Every `<outdir>/<id>/` reflects only the current run, on every backend.
`outdir` is reused across runs (the default `.klt/sim` always is), so an
off-host run never merges into it: each unit directory is cleared, then
replaced by the tree this run collected from the instance or the fleet.
A unit whose tree did not come back has no directory, and its declared
outputs are listed in `missing_outputs`. A previous run's files are never
reported as this run's evidence. Content of `outdir` that is not a unit
directory of the request is left alone.

| Field | Description |
| ----- | ----------- |
| `mode` | `"decks"` |
| `status` | `"pass"` when every unit exited 0 within its timeout; `"error"` otherwise. klt never grades the deck's electrical result. |
| `unit_count` / `passed` / `errored` / `timed_out` | Counts over `units[]`. |
| `units[]` | One entry per deck, in request order: `id`, `status` (`"pass"` / `"error"` / `"timeout"`), `exit_code` (`null` when the engine never launched), `timed_out`, `duration_s`, `engine_version` (the ngspice version, taken from the engine's stdout banner when present, else from `ngspice --version`; `null` only for a unit whose engine never launched — recorded per unit and top-level as engine identity), `deck` (unit-relative name as run), `deck_sha256`, `stdout`, `stderr`, `outputs`, `missing_outputs`, `host_resolved` (include targets left to the executing host), `diagnostics[]` (`timeout`, `engine_exit`, `engine_not_found`; a non-zero engine exit also carries the ngspice deck-abort cause classified from the captured streams — `ngspice_fatal` for ngspice's `Error in netlist line no. N … :` library-parse form (message holds that line plus the next, e.g. `Undefined parameter [expr]`), `missing_include`, `netlist`, … — or, when nothing classifies, `engine_output_tail` with a bounded tail of stderr/stdout; evidence only, never changes `status`; off-host job failures carry `batch_job_failed` / `batch_job_timeout` / `batch_poll_timeout`, with the job's own klt error envelope attached where one was recoverable, or `remote_job_failed` when the `remote` backend's SSH run fails — the unit trees already written on the instance are pulled back before teardown, so `stdout`/`stderr`/`outputs` point at whatever evidence was recovered and the message says which streams came back). |
| `units[].resumed` | Present only under `--resume` (additive): `true` for a unit skipped because a valid earlier result was found (its other fields are that earlier run's, verbatim), `false` for a unit that ran. |
| `outdir` | The artifacts directory on the reporting host, as `{path, scope}` (`schema_version` `4`, [#9226](https://github.com/2AMLogic/klayout-tools/issues/9226)): `{"path": "<repo-relative POSIX path>", "scope": "repo"}` when it lies inside the checkout containing the request file, else `{"path": null, "scope": "external"}`. Never the absolute path — the report is committed as evidence. Unit stream and output paths stay relative to this directory. See "Resolving a list report's `outdir`". |
| `environment.resume` | Present only under `--resume` (additive): `{"resumed_units": <count skipped>, "resumed_ids": [...]}`. |
| `environment` | `engine`, `engine_version`, `ngspice_binary`, `engine_host` (`"local"`/`"worker"`; for off-host runs `ngspice_binary` is the worker's and the submitter's path is not recorded, see "Which machine ran it"), `klt_version`, `max_workers` (the pool that actually ran the units; with `options.mem_per_worker_mb`, plus `mem_per_worker_mb` and `memory_cap` as on a corner report); off-host runs add `remote` — the same block corner reports carry (`provider`, `instance_type`, `job_id`/`region` for batch, `runner_klt_version` identity, ...; never the instance's cloud identity, see [#9187](https://github.com/2AMLogic/klayout-tools/issues/9187)). A batch run's `remote` also carries `job_ceiling` (the pre-submit whole-job-ceiling assessment, on the synthesized failure reports too; `--attach` does not assess one) and, only when the worker's pool differed from `options.max_workers`, `pool_diagnostic` — see "Deck-list jobs and the fleet's whole-job ceiling" below. A batch run's `remote.worker_environment` also carries the worker's observed PDK stamp (`pdk`) and `pdk_stamp_comparison` ("Worker-observed environment"); under `options.require_pdk_match` a failed check marks that job's units `error` with `pdk_stamp_mismatch` or `pdk_stamp_not_comparable` ("Requiring a PDK revision match"), and a split run keeps `worker_pdk` and `pdk_stamp_comparison` on each `remote.shards[]` entry instead. Every run that launched units also carries the corner report's `threads_per_worker` and `ngspice_init` — the pin and the init klt generated for them, `ngspice_init` being `null` when klt generated none ("Threads per worker"); a `batch` run exposes the worker's through `remote.worker_environment` too, and a split run keeps each shard's own `threads_per_worker` and `ngspice_init` on its `remote.shards[]` entry instead of the top level ([#9908](https://github.com/2AMLogic/klayout-tools/issues/9908)), `null` where the worker reported none. A `batch` run this client launched also carries the corner report's `capacity_wait` on its `remote`, and on each `remote.shards[]` entry of a split run ([#9944](https://github.com/2AMLogic/klayout-tools/issues/9944)); `--attach` omits it. A deck-list job killed at the ceiling adds `unit_recovery` — see "Recovering finished decks after a whole-job timeout" below. |
| `diagnostics[]` | Present only when a `batch` run lifted one (additive, [#9032](https://github.com/2AMLogic/klayout-tools/issues/9032)): report-level findings about the run as a whole, never about a unit — the fleet runner predating a registry feature the list uses under `batch.runner_version_check: "warn"` (`batch_runner_request_feature_predated`, the corner report's entry with the same code and fields). A `--dry-run --backend batch` report carries the same key with the pre-launch `manifest` entry alone, when there is one ([#9040](https://github.com/2AMLogic/klayout-tools/issues/9040)). A report with nothing to lift has no such key, and no other backend adds one. |

### Resolving a list report's `outdir` (#9226)

A deck-list or command-list report is `klt sim` evidence like any other,
and reports are committed to public repos as append-only evidence. So its
top-level `outdir` — like the corner report's `netlist` and
`environment.models_lib` since #1261/#1274 — is the `{path, scope}` object
[`docs/json-contract.md`](../json-contract.md) defines, never the absolute
path of the directory on the machine that ran the command (the operator
ruling of 2026-12-06 on
[#9187](https://github.com/2AMLogic/klayout-tools/issues/9187)). The field
is normalised once, on the client, after local execution or off-host
collection, on every backend and with or without `--portable-paths`:

| Value | When |
| ----- | ---- |
| `{"path": "<repo-relative POSIX path>", "scope": "repo"}` | The artifacts directory lies inside the checkout containing the request file: the default `.klt/sim` beside the request, or a `--outdir` under that checkout. `path` is relative to that checkout's root (`.` for the root itself). |
| `{"path": null, "scope": "external"}` | The directory resolves outside that checkout: an explicit `--outdir` elsewhere, a symlink that resolves elsewhere, or a request with no checkout at all. The absolute path is never emitted. |

Unit stream and output paths (`units[].stdout`, `units[].outputs[]`) keep
their meaning: they are relative to the artifacts directory, as before.

To open a unit's evidence from a report:

- `scope: "repo"`: join `outdir.path` onto the root of the checkout
  containing the request file the report was produced from (when the
  report is committed in that checkout, the root `klt signoff` discovers
  from the evidence file's own location), then the unit's `stdout`,
  `stderr` and `outputs` onto that.
- `scope: "external"`: the report deliberately does not say where the
  directory is. A caller that controls the run already knows it — the
  `--outdir` it passed, else `.klt/sim` beside the request file (a Python
  caller passes `artifacts_dir` to `run_sim`); `sim_decks.resolve_deck_outdir`
  and `sim_commands.resolve_outdir` resolve it exactly as the CLI does.
  `--format text` prints that directory on its `outdir:` line either way.

**Version 3 to 4.** `schema_version` `4` retypes `outdir` from the absolute
string a version `3` list report carried to the object above. The version
is per command and shared by all three `mode`s, so the corner report moves
to `4` with no field of its own changing. A client at `4` normalises a
report collected from an older worker that still wrote the absolute
`outdir` under `schema_version` `3`: what reaches stdout, `--report-out`
and Python callers is always the `4` shape. Reports committed before the
change are left as written — a version `3` record carries the absolute
string and reads as before. A deck `--dry-run` plan and a `--submit-only`
receipt carry no `outdir` and are unchanged.

### Resuming a deck run (`--resume`, [#3957](https://github.com/2AMLogic/klayout-tools/issues/3957))

A long seeded campaign (many CPU-minutes per unit) can be re-issued after an
interruption — or from another session — without re-simulating what already
finished. Every unit, on every backend, writes `<outdir>/<id>/unit.json`
**atomically** (temp file + rename, after its streams and outputs are on
disk), so an interrupted run leaves either no record or a whole one. With
`--resume` (or `options.resume: true`) on `local`, `local-parallel` or
`batch`, a unit is **skipped** only when all of these hold:

- `unit.json` exists, parses, and has the current record version;
- its recorded key equals the unit's current key: `deck_sha256`, the content
  hashes of the declared `inputs[]` and staged `.include`/`.lib` closure,
  declared `outputs[]`, `timeout_s`, and `engine_version` (probed from the
  local `ngspice --version`; **not compared on `batch`**, where the fleet's
  engine cannot be probed before submit — a unit produced by a different
  engine build is still skipped there);
- it recorded `status: "pass"` with no `missing_outputs`;
- every declared output still exists with its recorded SHA-256, and
  `stdout.bin`/`stderr.bin` exist.

Anything else — no record, a truncated or unparseable one, a changed deck,
include, `timeout_s` or engine version, a non-`pass` status, a deleted or
edited output — means "not complete": that unit re-runs and its directory is
replaced, and **nothing else is touched or aborted** (units not in the
request, and units that verify, are left alone; stale records are never
deleted on their own). Skipped units appear in `units[]` with `resumed: true`
and the earlier run's recorded streams/outputs paths, and
`environment.resume.resumed_units` counts them. On `batch`, only the
non-skipped units are submitted; if every unit is skipped nothing is
submitted. Units that never came back from the fleet (`lost_shard`, a failed
job) have no record and re-run.

There is no separate seed field. A seed the caller bakes into the deck (a
`.param`, a `trrandom` seed argument, a referenced source file) is part of
`deck_sha256`, so "same deck and seed set" is the key. To reuse results from
an earlier session, pass its directory as `--outdir`.

**Detachment.** klt provides no local detached runner (the AWS dispatch
workers forbid `nohup`/`setsid`-style launchers; the batch fleet is the
sanctioned detached path). For deck-list requests that path is the
asynchronous flow: `--submit-only`, `--job-status` and `--attach` are
supported for a `decks` request on `--backend batch` — see
[Asynchronous submit, status and cancel](#asynchronous-submit-status-and-cancel---submit-only---job-status---cancel-3073-4351)
for the flow. `--resume` re-issues only the units without a valid record, but
is refused with `--submit-only` and `--attach`, as `--wait-for-capacity` is
with `--attach` (see the `--attach` notes in that section). A deck list that
`--max-units-per-job` splits submits the same way, one job per slice behind a
shard map that `--attach <shard map>` collects (issue
[#9978](https://github.com/2AMLogic/klayout-tools/issues/9978); see
`--max-units-per-job` above).

**Required PDK revision match.** `--resume` is refused together with
`--require-pdk-match` / `options.require_pdk_match`, before anything is
submitted or written (issue [#9399](https://github.com/2AMLogic/klayout-tools/issues/9399)):
a completion record does not say which PDK revision its worker used, so a
skipped unit could not be graded.

### Runner support for `decks[]` on the batch backend (issue #3303)

A fleet runner image baked from a `klt` that predates `decks[]` reads a
deck-list request as a corner request and fails with `request is missing
required field: netlist`. The major.minor version gate cannot see this (the
capability arrived mid-`0.7` line), so a deck-list batch submit has its own
check, which `runner_version_check: "warn"` does **not** relax (the job could
not run either way):

- **Before submit** — if the batch image pointer publishes a `klt_version` for every
  image the request could boot and none of them knows `decks[]` (`0.7.0` or
  earlier, or `0.7.1.devN` with `N` < 307; `0.7.1` and later releases do),
  the request is refused with `error.code` `batch_runner_lacks_decks`: no S3
  write, no launch. Corner requests are unaffected.
- **On the runner** — when the manifest cannot say (no manifest, a legacy
  entry without `klt_version`, a mix of images), the job's preflight applies
  the same rule to the runner's own `klt --version` and, if it lacks `decks[]`
  (or the version is unreadable), exits 87 before `klt sim` with a klt error
  envelope carrying `batch_runner_lacks_decks`. The job is still launched, but
  fails in seconds with the named cause instead of a corner-request message.
  Chosen over refusing outright so a legacy manifest does not block a capable
  runner.
- **Recovery** — a failed deck job whose envelope is the corner-style
  `missing required field: netlist` gets a note on every unit's diagnostic
  that the runner's `klt` predates `decks[]`.

Rebuilding the fleet runner image from a `klt` that includes `decks[]` is a
worker/fleet-spec change outside this repository.

### Deck-list jobs and the fleet's whole-job ceiling (issue #8243)

A deck list on `batch` is **one job**, and before any S3 write it gets the same
whole-job-ceiling assessment a corner request does (see "Three budgets, and the
fleet's whole-job ceiling") — the one `--batch-set` already ran for a deck-list
member: `unit_count: 1`, bound = `sum(decks[].timeout_s)` + 120 s (a fully
serial upper bound, never a runtime estimate), or the stated
`batch.job_timeout_s` when given. `batch.job_ceiling_check` means what it means
for corners: `"enforce"` refuses an over-ceiling list before anything is
uploaded with `error.code: "batch_job_ceiling_exceeded"`; the default `"warn"`
prints the stderr warning and submits. The assessment rides the blocking
report as `environment.remote.job_ceiling` — the synthesized
`batch_job_failed` / `batch_job_timeout` / `batch_poll_timeout` reports
included, where the caller most needs to see the bound — and the
`--submit-only` payload as `job_ceiling`. `--attach` only collects, so it
assesses nothing, exactly as on the corner path. `--dry-run` refuses what the
submit refuses (its report carries no `job_ceiling`). A list split by
`batch.max_units_per_job` assesses every slice the same way before the first
upload, so one over-ceiling slice refuses the whole split.

When `batch.job_timeout_s` states the bound, a deck whose own `timeout_s` is
above it cannot use its budget: a job still running at the bound is killed and
every unit it holds is reported `batch_job_timeout`, so a unit budgeted above
the bound never runs to its own timeout. Such a unit is flagged before any S3
write -- in `--dry-run` too -- with an advisory `klt sim: warning:` naming the
largest such unit, how many are over the bound, and the fix: lower
`decks[].timeout_s` to at most the bound, or raise `batch.job_timeout_s` (a
unit also above `max_job_seconds` is told the ceiling is the effective cap).
The warning is advisory under every `job_ceiling_check` mode -- no refusal, no
`error.code`, no new `job_ceiling` field. `--batch-set` prints it at the
member's submit, not in its silent preflight, and a split announces each slice
that carries such a unit. A unit equal to the bound passes, and with no stated
bound the serial-bound warning above stays the only signal
([#8987](https://github.com/2AMLogic/klayout-tools/issues/8987)).

The bound is serial regardless of the worker pool, so the ceiling check never
depends on `options.max_workers` being honoured — but the job's *actual*
runtime does. A fleet runner image whose `klt` predates the client ignores the
forwarded `options.max_workers` and runs the list on its own default pool
(observed: `max_workers: 8` on a `0.9.0` runner, two units at a time), and a
newer one clamps it to the runner host's `KLT_SIM_MAX_WORKERS`. The worker's
report carries the pool it really used (`environment.max_workers`), so after
collection the client compares it with the request: when they differ, the
report gains `environment.remote.pool_diagnostic` and a stderr warning:

```json
"pool_diagnostic": {
  "code": "batch_max_workers_mismatch",
  "severity": "warning",
  "message": "options.max_workers asked for 8 workers but the fleet worker ran the deck list on a pool of 2 (environment.max_workers): ...",
  "requested": 8,
  "observed": 2
}
```

It is absent when the pools agree, when the request named no
`options.max_workers`, when the report carries no pool (a synthesized
failure report), and when the worker's own `environment.memory_cap` set the
pool -- `options.mem_per_worker_mb` bounded it, as the request asked
([#8373](https://github.com/2AMLogic/klayout-tools/issues/8373)). The
comparison follows the report, not the job's state label:
a job that finished `failed`/`timeout` but whose collected outputs hold a
complete deck report (see "Failed jobs: output recovery and the diagnostic you
get") carries the diagnostic and the warning too — a pool smaller than
requested is a leading reason such a job overran its bound. Evidence only: it
never changes `status`. A split run keeps the first slice's diagnostic on the
merged report, on a blocking run and on `--attach <shard map>` alike. The
remedy is the runner image's: a worker-side fix is outside this repository, so
size the list's serial bound for the pool you actually got, or update the image.

### Recovering finished decks after a whole-job timeout ([#9412](https://github.com/2AMLogic/klayout-tools/issues/9412))

A deck-list job killed at the ceiling (`status.json`: `state: "timeout"`,
`exit_code: 124`) never wrote its `report.json` — the job command's redirect
leaves an empty file, or none. Such a job used to come back as every deck
`batch_job_timeout` with `duration_s: null`, the finished decks included. Each
deck that did finish left its completion record (`<outdir>/<id>/unit.json`,
the one `--resume` reads) in the output tree the harness uploads before it
posts the timeout, and the client now uses them. On the one collection-only
download, when no usable deck report is there, a deck whose uploaded record
**verifies** is reported from that record — its own `status` (`pass`, `error`
or `timeout`), `exit_code`, measured `duration_s`, `engine_version`,
`diagnostics` and `stdout`/`stderr`/`outputs` paths — and its tree (streams,
the declared outputs that exist, the record) is installed under `outdir` as a
collected one is.

A record verifies by the rules `--resume` applies (current record version,
this deck's `id`, every recorded output present with its recorded SHA-256,
both streams present), with two differences. `--resume` accepts a `pass` with
no missing output; recovery also reports a deck whose own engine error or
unit timeout was recorded, because that verdict is evidence too. And the
deck's key is not compared: the job is known to have run this request. A
record that is missing, truncated, unparseable, of another record version,
another deck's, or at odds with its tree (a missing or edited output, a
missing stream) is **not** evidence: that deck stays on the
`batch_job_timeout` fallback with `duration_s: null`, its tree is not
installed, and the other decks are not affected. A unit directory the request
does not declare is ignored. Nothing already under `outdir` counts — every
unit directory of the request is cleared first — so a previous run's files are
never reported as this run's evidence.

The result is one entry per deck, in request order, with the counts over
those entries, and it is still a **failed** run: `status` is `"error"` (exit
code `4`) and `environment.remote.state` stays `"timeout"`, even when every
deck's record verified — the job was still killed before it could publish its
report. `environment.remote.unit_recovery` says what happened:

```json
"unit_recovery": {
  "code": "batch_job_timeout",
  "severity": "error",
  "message": "batch job klt-sim-… finished 'timeout' (job exceeded 3600s): the job published no deck-list report; 2 of 3 unit(s) are reported from the completion records the worker wrote before the job was killed; the other 1 unit(s) have no valid record and are reported batch_job_timeout",
  "recovered_ids": ["tt_27c", "ss_125c"],
  "unrecovered_ids": ["ff_27c"]
}
```

A blocking run, `--attach <job id>` and each shard of a split run (where the
record rides that shard's `environment.remote.shards[]` entry, and the merged
report stays `error` for a shard whose job failed even though no unit of it
shows) all recover the same way. `--attach` keeps its request checks ahead of
recovery: a job submitted from another deck list is refused before it is
polled, and a downloaded report naming other decks before anything is
installed, as before. A job that ended `failed` rather than `timeout` is not
recovered: its decks report `batch_job_failed` exactly as before. A recovered
report is collected evidence, so under `options.require_pdk_match` it is
graded like a published one
([#9399](https://github.com/2AMLogic/klayout-tools/issues/9399)): a worker at
another PDK revision fails the recovered decks with `pdk_stamp_mismatch`.

The recovered decks' measured `duration_s` is the number to size the next
attempt from, and a later `--resume` skips a recovered deck that passed,
exactly as after a collected run.

**When nothing is recovered.** A runner image built from a `klt` that
predates the completion record
([#3957](https://github.com/2AMLogic/klayout-tools/issues/3957)), a job whose
output tree did not arrive, or one whose decks were all cut off leaves no
usable record: every deck is `batch_job_timeout` with `duration_s: null`, as
before. That all-units fallback is also what a download that itself fails
reports, its `[output recovery: …]` note naming why. Recovery never retries or
resubmits the job.

### Exit codes (deck mode)

| Code | Meaning |
| ---- | ------- |
| `0` | Every unit ran to completion with engine exit 0 (`status: "pass"`). |
| `1` | Failed to run at all — bad deck list, unstageable include, unsupported engine/image selection, backend failure before or during dispatch. |
| `2` | Usage error (argparse), as always. |
| `4` | At least one unit errored or timed out (`status: "error"`) — the run is incomplete. Per-unit exit codes, streams, and missing-output lists say which and why. |

Exit `3` cannot arise: deck requests carry no graded measurements. Gate on
the payload's `status` field, not the exit code.

**Worked shape:** render your decks, list them, submit. A paired
re-take campaign points `models.pdk` at the same image the original record
used and diffs the returned `stdout.bin`/`outputs` against its own
evidence — the artifact is the one its harness mints, not one klt
re-composed.

## Operator-approved commands (`commands` requests)

A `commands` request ([#4443](https://github.com/2AMLogic/klayout-tools/issues/4443))
is the simulator-agnostic sibling of `decks`: it runs declared commands in
isolated unit directories and returns exit status, stream tails and declared
output files. Nothing in it is SPICE-specific, so a digital RTL testbench
(`iverilog` + `vvp`) can go to the batch fleet. `engine` stays `ngspice|xyce`
for corner and deck requests; `engine: "iverilog"` is refused with a pointer
here.

```json
{
  "commands": [
    {
      "id": "voice",
      "steps": [["iverilog", "-o", "sim.vvp", "tb.v"], ["vvp", "sim.vvp"]],
      "inputs": ["tb.v"],
      "outputs": ["dump.vcd"],
      "timeout_s": 600
    }
  ]
}
```

### Request fields

| Field | Meaning |
|---|---|
| `commands[]` | Non-empty list of units; mutually exclusive with `netlist`, `analysis`, `corners`, `monte_carlo`, `decks`. |
| `id` | Unit id, `[A-Za-z0-9._-]+`, unique; the unit directory name under `outdir`. |
| `argv` **or** `steps` | One argv list, or a list of argv lists run in order in the same unit directory; the first non-zero step stops the unit. |
| `inputs[]` | Files shipped into the unit directory: a path (relative to the request file, must stay inside its directory) or `{"path", "name"}`. |
| `outputs[]` | Unit-relative files to return. A missing one makes the unit `error`. |
| `timeout_s` | Per-step bound (default `options.timeout_s`, else the corner default). |

`stdout.bin`, `stderr.bin` and `exit_code.txt` are runner-owned names no input
or output may claim.

### Approvals (the trust gate)

Commands run only if **every step's argv** matches an entry of an
operator-supplied approvals file (`--command-approvals FILE` or
`$KLT_SIM_COMMAND_APPROVALS`) -- on every backend. The request cannot approve
itself; without a trusted source the request is refused with
`command_approvals_missing`.

```json
{"schema_version": 1, "approvals": [
  {"id": "iverilog-voice", "interpreter": "iverilog",
   "allowed_arguments": [["-o", "sim.vvp", "tb.v"]],
   "bound_inputs": {"tb.v": "sha256:<64 hex>"}}
]}
```

An entry matches when `argv[0]` is the `interpreter`, `argv[1:]` is exactly one
of the `allowed_arguments` lists, and every `bound_inputs` name is a unit input
whose bytes hash to the pinned digest (a testbench can run anything through
`$system`, so its content is part of the approval). An interpreter name alone
approves nothing. Refusals happen before anything runs or uploads, with exit 1
and `error.code` `command_not_approved` (`command_input_escape` for an input or
output path leaving the unit/request directory; `command_approvals_invalid`
for a malformed file). The tree is capped like other batch inputs
(`batch_input_too_large`).

This is a **trusted-code policy, not isolation**: the approved command runs
with the job's network and S3 role, and a Spot VM is not a sandbox.

### Backends and response

`local` and `local-parallel` run units in `outdir/<id>/`; a single unit may run
locally under `KLT_SIM_BACKEND=batch`, while several units go to the fleet as
one job (the `decks` rules). `remote` is refused. On `batch` the job id is in
`environment.remote`; a submit, launch, poll or collect failure (or a failed
job) marks every unit `error` with a diagnostic and **never** falls back to a
local run. `--dry-run`, `--submit-only`, `--attach`, `--resume`,
`--wait-for-capacity` and `--hosts` do not apply and are refused by name.

An `--outdir` that cannot hold these unit directories -- it exists but is
not a directory, the user cannot write into it, or a unit's path is taken by
something that is not a directory -- is refused the way a deck list's is
([#9320](https://github.com/2AMLogic/klayout-tools/issues/9320),
[#10280](https://github.com/2AMLogic/klayout-tools/issues/10280)): exit `1`,
empty stdout and the error envelope naming the path. On every backend, an
`--outdir` that exists as a non-directory is refused before any step runs or
batch job is submitted. On `local` and `local-parallel`, a unit whose directory
cannot be created runs no steps, although other units may already have run.
On `batch`,
an unwritable existing `--outdir` or a blocked unit path can be reported when
building the failed-unit report or installing collected results, after the
job has run. Collected outputs that could not be installed are discarded
when the temporary collection directory is removed. A local run or collected
unit install requires a fresh unit directory: one that an earlier run left
behind and could not have removed is refused by name.

The report has `mode: "commands"`, `status`, `unit_count`, `passed`,
`errored`, `timed_out`, `outdir`, and per unit: `id`, `status`
(`pass`/`error`/`timeout`), `exit_code`, `timed_out`, `duration_s` (local
only), `steps`, `stdout`/`stderr` (paths under `outdir`),
`stdout_tail`/`stderr_tail`, `outputs`, `missing_outputs`, `diagnostics`.
`outdir` is the same `{path, scope}` field the deck report carries
([#9226](https://github.com/2AMLogic/klayout-tools/issues/9226); an
absolute string before `schema_version` `4`) — see
[Resolving a list report's `outdir`](#resolving-a-list-reports-outdir-9226).
Exit codes follow deck mode: `0` all units passed, `4` otherwise.

The `eda-sim` image provides `iverilog` and `vvp` (`docker/eda-sim/smoke.sh`
runs a trivial testbench through this kind). Rolling the image out to the fleet
is a separate fleet-spec change.

## Sequential (adaptive) campaigns on the batch backend

`corners`/`monte_carlo` batch a grid that is known up front. When each
probe's input depends on the previous probe's result (bisection for a
threshold or boundary), the full request cannot be written ahead of time.
The intended pattern is an external controller that submits **one
single-unit request per step** and reads each report before choosing the
next input. There is no `--wait` flag, adaptive request kind, or resident
worker to add: `--backend batch` already submits, launches, polls, and
collects before it returns.

```sh
klt sim probe-000.request.json --backend batch --format json > probe-000.report.json
```

or, from Python, `klayout_tools.sim.run_sim(request_path, backend="batch")`.
The submit contract such a controller builds on -- which exit codes carry a
report, where the error envelope goes, and how to set the capacity wait once
per environment -- is in
["Driving `klt sim` from a block harness"](#driving-klt-sim-from-a-block-harness)
below. The library call returns the report dictionary (and raises `SimError` where
the CLI would emit an error and exit `1`); the CLI writes that same report
to stdout and maps `status` to an exit code (see "Exit codes"). A driver must
parse the report, not gate on the exit code alone: exit `3` (a declared limit
failed) still carries completed, usable measurements, and may be a perfectly
good bracket observation, while exit `4` (`error`, `inconclusive`,
`not_checked`) must stop the campaign.

A single-unit request uses one process, one temperature, and a singleton
value for a literal DC source, with `monte_carlo` omitted:

```json
"corners": { "process": ["tt"], "supply_v": { "vdd": [1.05] }, "temperature_c": [27] }
```

[`examples/sim-batch/adaptive-search.py`](../../examples/sim-batch/adaptive-search.py)
is a bounded bisection driver built on this (usage in
[`examples/sim-batch/README.md`](../../examples/sim-batch/README.md)). The
controller runs on the submitting host; every simulation runs on the fleet,
via `klt sim --backend batch` only. Before moving the bracket it requires
exactly one corner, a usable report and corner `status` (`pass` or `fail`),
the expected source value, and a present, finite named measurement with a
usable status and a batch job id not seen before. Anything else (an error
envelope, `error`/`inconclusive`/`not_checked`/`pass_partial`, a missing or
non-finite value, an unexpected corner count, a repeated job id) stops the
campaign: a missing value is never replaced by zero. It also stops when
`--max-probes` is spent.

Caveats:

- **In-corner alternative.** A threshold search whose probes can run inside one
  corner's ngspice process (no fleet round trip per probe, composes with
  `monte_carlo`, `limits` and `klt yield`) is the
  [`measurements[].search`](#bisection--threshold-search-measurementssearch)
  measurement; use this controller only when the probes need separate jobs.
- **Assumptions.** The example assumes the measurement is monotonic in the
  source value over the bracket and that the bracket is valid (the crossing
  lies inside it); the endpoints are not probed.
- **Overhead.** Each probe is a separate fleet job: it pays launch,
  Spot-acquisition, and boot latency every time, and there is no resident
  worker or shared simulator state between probes. Prefer a fixed grid when
  the points are known in advance.
- **Timeouts.** `batch.poll_timeout_s` expiring yields a `batch_poll_timeout`
  diagnostic and does not prove the job stopped. The driver stops and reports
  the job id (`environment.remote.job_id`) instead of starting a replacement.
  Bound a probe with `batch.poll_timeout_s` and `batch.capacity_wait_s`
  (above). The example performs no automatic campaign retries.
- **Scope.** Arbitrary `.param`/`.nodeset` axes are not covered, and the
  example does not negotiate features with, or repair, an incompatible fleet
  image.

## Driving `klt sim` from a block harness

A block repository that submits its own sweeps should go through the
documented entry point rather than a private launcher: `klt sim` is the
contract, its stdout JSON report is the result, and one capacity-wait
setting covers a whole environment. This section is that submit contract.
(For a controller whose next request depends on the previous report, see
"Sequential (adaptive) campaigns on the batch backend" above.)

### Two entry points, one report

- **Subprocess** -- `klt sim <request.json> --backend batch --format json
  [--report-out <path>]`. The report is written to **stdout** as JSON for
  every exit code that has one: `0`, `3` and `4` ([exit codes](#exit-codes)).
  So a harness parses the report and gates on its `status`, never on the
  exit code alone -- exit `3` (a declared limit failed) still carries
  completed, usable measurements, while exit `4` (`error`, `inconclusive`,
  `not_checked`) is a report not to be trusted. On those exits stderr is
  klt's own progress and warnings (the job id, capacity-wait lines; plain
  text): keep it as the transcript, never parse it. Exit `1` writes no
  report and stdout stays empty; the JSON error envelope
  (`{"schema_version": 1, "error": {"command": "sim", "message": ...,
  "code": ...}}`, [`docs/json-contract.md`](../json-contract.md) "Error
  shape"; `code` is present for a classified failure such as
  `batch_no_capacity`) is the **last document on stderr**: the batch
  backend's progress lines (`klt sim: batch job <id>: submitted`, shard
  counts, `waiting for capacity`) precede it even under `--format json`,
  while klt's warnings are dropped so nothing else does. Exit `2` is
  argparse's own usage diagnostic on
  stderr -- plain text, not JSON. `--dry-run` and `--submit-only` also exit
  `0`, with their own document (a plan, a receipt) in place of a report.
- **In process** -- `klayout_tools.sim.run_sim(request_path,
  backend="batch")` returns the same report dictionary, and raises
  `SimError` (from `klayout_tools.sim_errors`, re-exported by
  `klayout_tools.sim`; `.code` carries the envelope's `code`), or
  `klayout_tools.output_lock.OutputDirLockedError` for a taken output
  directory, where the CLI would exit `1`: a request that cannot run, or a
  capacity wait that ran out. A sweep that completes returns its report
  whatever its `status`.

**Where the report file goes.** `--report-out <path>` is an additive file
copy of the envelope at `<path>` -- `.gz` included -- and leaves stdout
unchanged; that is the file to hand to a block's evidence tree. With `-o
<dir>` and no `--report-out`, a completed run also writes `<dir>/report.json`
(the directory is created if missing). The file is written *before* stdout:
an unwritable path is exit `1` with the error envelope and no report on
stdout, after the sweep has run -- so name a path you can write.

### The reference submit

The function returns the report and leaves logging and verdict mapping to the
caller. To keep the transcript, pass a callback such as
`on_stderr=transcript_file.write`. After `klt` exits, the function passes the
complete stderr text to the callback before it returns a report or raises.
Put `klt` on `PATH` or pass the path to the executable.

```python
import json
import re
import subprocess


class KltSimError(RuntimeError):
    """`klt sim` exited without a report on stdout: `code` is its exit code
    (`1`: the error envelope, `2`: a usage error), `stderr` its transcript,
    and `envelope` the parsed exit-`1` JSON error, else `None`."""

    def __init__(self, code, stderr, envelope):
        super().__init__(f"klt sim exited {code}: {stderr.strip()}")
        self.code, self.stderr, self.envelope = code, stderr, envelope


def run_klt_sim(request_path, *, report_out=None, klt="klt", on_stderr=None):
    """Submit one request to the batch fleet and return its report.

    `klt sim` writes its report to stdout for exit codes 0, 3 and 4 alike,
    so the report's `status` is the verdict; any other exit raises.
    """
    argv = [klt, "sim", request_path, "--backend", "batch", "--format", "json"]
    if report_out is not None:
        argv += ["--report-out", report_out]
    done = subprocess.run(argv, capture_output=True, text=True, check=False)
    if on_stderr is not None:
        on_stderr(done.stderr)
    if done.returncode in (0, 3, 4):
        return json.loads(done.stdout)
    # The envelope is the last document on stderr, after the batch
    # backend's progress lines.
    envelope, start = None, re.search(r"(?m)^\{", done.stderr)
    if start is not None:
        try:
            envelope, _ = json.JSONDecoder().raw_decode(done.stderr[start.start() :])
        except ValueError:
            pass
    raise KltSimError(done.returncode, done.stderr, envelope)
```

### What a harness should know

- **Waiting for capacity.** Set `KLT_BATCH_CAPACITY_WAIT_S=600` in the harness
  environment to give new `klt sim` batch submissions a default (see "Capacity
  refusal and `batch_no_capacity`"). Override it in the request with
  `batch.capacity_wait_s` or for one invocation with `--wait-for-capacity`.
  Corner-sweep and deck-list reports record the budget and its source in
  `environment.remote.capacity_wait`, per launched `fleet[]` member when a
  sweep is sharded and per `shards[]` entry when a deck list is split, so
  the report confirms the wait that applied; one collected with `--attach`
  does not carry it.
  A capacity refusal starts no instance and computes nothing: the client
  waits it out within the budget, and when the budget runs out the run is
  exit `1` with `error.code: "batch_no_capacity"` (under sharding, the shard
  comes back `lost_shard` in the report instead), safe to resubmit.
  **A command-list request differs on both counts.** It has no flag:
  `--wait-for-capacity` is refused for it (exit `1`, `--wait-for-capacity
  does not apply to command-list requests`), so set `batch.capacity_wait_s`
  in the request to override the environment. And a budget that runs out is
  not an error envelope on stderr: the report is on **stdout** with exit `4`,
  `status: "error"` and a `batch_no_capacity` diagnostic on each unit, which
  is the shape `run_klt_sim` above already returns for exit `4`. Read the
  report's unit diagnostics to tell a refusal from a failed command, and
  resubmit.
- **Each invocation owns its output directory.** An off-host run locks its
  `-o` directory ([Output-directory ownership](#output-directory-ownership));
  two concurrent submissions of the same request need different `-o`s, or
  the second exits `1`. Keep the report file you hand on under its own name
  too: a rerun overwrites `<dir>/report.json`.
- **Read the fleet evidence, not just the verdict.** `job_id` and the
  `client_*_at` times under `environment.remote` say where the sweep ran
  and what the wait cost; under sharding (`remote.hosts > 1`) those are per
  `fleet[]` member.
- **Unblocking a long sweep.** `--submit-only` returns a receipt (exit `0`)
  and `--attach <job id>` collects it later, both through this same entry
  point; see "Asynchronous submit, status and cancel".

## Fleet sharding (`remote.hosts`)

`request.remote.hosts` (overridable with `--hosts`, same precedence rule as
`backend`/`--backend`: the CLI flag wins when given, otherwise the request
field, otherwise `1`) shards the **expanded unit list** — corners × Monte
Carlo samples, the same list `corners.*`/`monte_carlo` expansion already
produces — into that many contiguous slices and merges the per-shard
reports back into one report, in the exact single-host shape (Epic #375
Phase 1A, [#376](https://github.com/2AMLogic/klayout-tools/issues/376)).
`hosts` absent or `1` is the exact pre-existing code path — byte-identical,
not just equivalent.

- **Contiguous, order-preserving shards.** Shard `i` gets
  `len(units) // hosts` units (the first `len(units) % hosts` shards get one
  extra), always a contiguous slice of the expanded list in its original
  order — concatenating every shard reproduces the unsharded unit list
  exactly, for any `hosts` from `1` to `len(units)` (and beyond: a `hosts`
  greater than the unit count simply leaves the trailing shards empty).
  Per-sample Monte Carlo seeds are already absolute (`sample_index`-derived,
  see "Monte Carlo sampling" below and #348), so slicing never changes any
  unit's own value, only which shard runs it.
- **Deterministic merge, any completion order.** Shards run concurrently —
  one shard is meant to be one host — and are reassembled by shard index
  once every shard completes, **never** by completion order, so the merged
  `corners[]` is always in the same global unit order `hosts: 1` would
  produce. This is the same ordering contract `local-parallel` already
  honors for individual corners, one level up.
- **Lost-shard semantics.** A shard that never returns is reported as a
  per-unit `status: "error"` for every unit it owned, with a `lost_shard`
  diagnostic — the merged report's `errored` count reflects them, and a
  lost shard never aborts a sibling shard. (The automatic retry that avoids
  this in the common case — one retry before giving up on a shard — is
  Epic #375 Phase 1B, [#377](https://github.com/2AMLogic/klayout-tools/issues/377);
  this contract is what a retry falls back to if it is still exhausted.)
- **`environment.remote` becomes `fleet[]`.** With `hosts > 1`, a run whose
  backend actually populates `environment.remote` (see "Remote backend"
  above) reports one `fleet[]` entry per host instead of a single block —
  each entry has the exact same fields as today's single-host block, or
  `null` for a lost shard — a shard that never returned a remote block,
  whether it failed mid-run or was submitted but never launched (an
  unlaunched shard additionally sets `unlaunched_shards` / `resumable`,
  see "Unlaunched shards are a resumable signal" above). The array is
  positional: index *i* is shard *i*, in the shard map's order. On the batch
  backend, a null slot has only unrun error corners, even if the collector
  returned measurements without a remote block. A client
  collecting per-job metadata across `fleet[]` must skip the `null` slots
  rather than dereference them, and read job identity and runner skew from
  the null-safe `job_ids` / `runner_compatibility` roll-ups (which omit the
  `null` shards):

  ```json
  {
    "environment": {
      "remote": {
        "fleet": [
          {
            "provider": "aws",
            "region": "us-east-1",
            "instance_type": "c7i.12xlarge",
            "spot": true,
            "estimated_hourly_cost_usd": 0.9639,
            "pdk_snapshot": "sky130A-2026.06.01",
            "spin_up_s": 118.4
          },
          null
        ]
      }
    }
  }
  ```

  A `hosts: 1` run that is **not** split keeps the existing non-array
  shape — `fleet[]` never appears there, for compatibility — and so does any
  backend that never populates `environment.remote` at all
  (`local`/`local-parallel`). **`hosts: 1` alone is not a guarantee of the
  flat shape**: a `batch` run that `batch.max_units_per_job` or
  `batch.job_ceiling_check: "split"` splits (see "Opt-in auto-split" above)
  is sharded, and reports `fleet[]` exactly like a `hosts > 1` run.
- **Top-level roll-ups on a sharded `batch` run.** Sharding moves job identity
  *and* the runner-skew check inside `fleet[]`, where a consumer written
  against the single-job shape reads `None` for both rather than failing —
  silently losing provenance on exactly the large grids a split is reached for
  ([#5522](https://github.com/2AMLogic/klayout-tools/issues/5522)). So a
  sharded `batch` block also carries two roll-ups beside `fleet`:

  | Field | Value |
  |---|---|
  | `job_ids` | Every non-`null` shard's `job_id`, in shard order. Shorter than `fleet[]` when a shard was lost. |
  | `runner_compatibility` | Worst-of across `fleet[]`: `mismatch` if any shard proved a skew, else `unknown` if any shard is lost (`null`), `unknown`, or predates the field, else `match`. Never `null` or absent — see the `batch.runner_version_check` bullets above. |

  ```json
  {
    "environment": {
      "remote": {
        "job_ids": ["klt-sim-4f2b19c0ae31", "klt-sim-9c7d04e18ba2"],
        "runner_compatibility": "match",
        "fleet": [
          { "job_id": "klt-sim-4f2b19c0ae31", "runner_compatibility": "match" },
          { "job_id": "klt-sim-9c7d04e18ba2", "runner_compatibility": "match" }
        ]
      }
    }
  }
  ```

  Nothing else is rolled up: every other per-job field (`job_id`,
  `instance_type`, `state`, `lifecycle`, `runner_klt_version`,
  `worker_environment`, cost, ...) must be read from `fleet[]`, because shards
  can legitimately disagree and a single top-level value would be a guess.
  The `fleet[]` entries themselves are unchanged, an unsplit single-job block
  gains neither field, and the SSH `remote` backend — whose `fleet[]` entries
  carry no runner identity at all — gets neither roll-up.
- **`local`/`local-parallel`: in-process sharding.** `local` and
  `local-parallel` consume the expanded unit list directly (no separate
  "request document" to slice), so `hosts > 1` fans it across a thread pool
  in this same process, with no AWS-facing code at all.
- **`backend: "remote"`: a real K-instance fleet.** `hosts > 1` with
  `backend: "remote"` provisions `hosts` real EC2 instances through
  `remote_fleet.run_fleet` (Epic #375 Phase 1B,
  [#377](https://github.com/2AMLogic/klayout-tools/issues/377), wired into
  `klt sim`'s own dispatch by
  [#906](https://github.com/2AMLogic/klayout-tools/issues/906)) — the same
  K-instance launch, fleet-level cost gate, vCPU quota pre-check, one-shard
  retry, and guaranteed teardown-all `#377` already ships. `hosts` may not
  exceed the number of units to dispatch (an idle fleet member would still
  be billed). Each shard is pushed **its own** already-expanded,
  already-seeded slice of the unit list — never re-derived on the remote box
  from `corners`/`monte_carlo` ranges, which would risk two shards
  disagreeing about which points are whose, or a shard's remote box deriving
  a different seed than an unsharded run of the same request would have (its
  own `corner_index`, used in seed derivation, would otherwise be relative
  to that shard alone). `environment.remote.fleet[]` reports one entry per
  host exactly as above, plus an `attempts` field (`1`, or `2` if that
  shard's automatic retry fired).
- **`backend: "batch"`: one fleet job per shard.** `hosts > 1` with
  `backend: "batch"` submits `hosts` independent S3 job contracts
  ([#2080](https://github.com/2AMLogic/klayout-tools/issues/2080)) — the
  same contiguous slices, pushed as each job's own `_explicit_points`, and
  the same deterministic merge and `fleet[]` reporting. The difference from
  `remote` is only *who acquires the machine*: 2am's fleet schedules each
  job on its own diversified Spot capacity, so there is no K-instance
  launch, cost gate, or teardown to run here. `hosts` may not exceed the
  unit count, for the same reason. Sharded `batch` dispatch, including split
  deck lists, gives EC2 IMDSv2 more time and attempts under concurrent fan-out
  ([#9871](https://github.com/2AMLogic/klayout-tools/issues/9871)).
  It supplies `AWS_METADATA_SERVICE_TIMEOUT=10` and
  `AWS_METADATA_SERVICE_NUM_ATTEMPTS=10` in the child environment of S3 upload
  (`aws s3 cp`) and provisioner launch (`batch-fleet-provision.sh launch`)
  subprocesses whenever those variables are unset or blank. Explicit caller
  values for either variable take precedence. Both commands pass an explicit
  `--profile` selected by the [`batch.profile` precedence rules](#batch-configuration-fields).
  An AWS credential failure that persists through the upload retries, or
  occurs during provisioner launch, ends that shard's dispatch.
  Each affected unit receives a
  `batch_launch_credentials` diagnostic with a credential-free message
  (`status: "error"`, `engine_exit_code: null`, `runtime_s: 0.0`). The affected
  units remain outstanding for `--resume` while healthy siblings continue. Any
  other shard whose job fails to submit, launch, or collect is a `lost_shard`
  exactly as above (a capacity refusal included, once the shard's
  `batch.capacity_wait_s` budget is spent in every pass of
  `batch.capacity_retries`, default `3`,
  [#9725](https://github.com/2AMLogic/klayout-tools/issues/9725)); a shard whose job
  *ran* and failed reports `batch_job_failed`/`batch_job_timeout` per unit
  instead (see "Failure classification" below).

## Wall-clock budget, orphan safety, and resume

Issue [#473](https://github.com/2AMLogic/klayout-tools/issues/473): agents
doing corner sweeps kept hand-rolling driver scripts into gitignored scratch
space because nothing committed enforced limits a caller could not
accidentally omit. One such driver ran 8 concurrent `ngspice` at ~95% CPU
each for 5h52m on an 8-core host — a per-corner `options.timeout_s` alone
never bounds the *whole sweep*, and killing the leaf `ngspice` processes did
nothing because the driver's own launch loop simply kept marching through
the matrix after its launcher had already exited. `klt sim` now closes all
three gaps directly, as an extension of `local`/`local-parallel` (and any
`hosts > 1` shard built on them) rather than a separate tool.

- **`options.wall_clock_budget_s` (`--budget-s`)** bounds the whole sweep's
  wall-clock time, overriding the request field when given (same precedence
  rule as `--max-workers`/`--hosts`). Distinct from `options.timeout_s`,
  which only bounds one corner: a driver with a generous per-sim timeout can
  still run for hours by simply having a long matrix. Checked **before**
  dispatching each corner, never mid-corner — a corner already running when
  the budget is hit is left to finish (bounded by its own `timeout_s`), but
  no new corner is launched. Every corner that never got the chance to start
  is reported with `status: "error"` and a `budget_exceeded` diagnostic, and
  `environment.budget` summarises the outcome:

  ```json
  {
    "environment": {
      "budget": {
        "wall_clock_budget_s": 1800,
        "elapsed_s": 1800.04,
        "exceeded": true,
        "corners_skipped": 6
      }
    }
  }
  ```

  Present only when the request declares a budget. Omitting it is exactly
  today's behaviour: unbounded, same as before this issue. A budget smaller
  than a single corner's own runtime still attempts (and, if it completes in
  time, passes) the first corner — the check happens once per dispatch slot,
  not as a pre-flight gate that could report zero corners for a legitimately
  tiny budget.

  On `remote` and `batch`, `--budget-s` is forwarded to the worker by writing
  it into the pushed request's `options.wall_clock_budget_s` (the CLI value
  wins over the request's own), so the job's `local-parallel` loop enforces
  it ([#3167](https://github.com/2AMLogic/klayout-tools/issues/3167)). On a
  `hosts > 1` sharded run every shard's worker applies the full budget from
  its own start, so the whole-run bound is approximately, not exactly, the
  budget.

- **Orphan safety is always on, no configuration required.** `klt sim`
  captures its own parent PID once, at the start of the sweep, and the
  dispatch loop re-checks `os.getppid()` before launching each new corner.
  The instant the launching process exits, the kernel reparents this
  process to init/systemd — the next check sees a different PPID and stops
  dispatching, exactly the same mechanism the budget uses, just with an
  always-true trigger condition instead of a clock. No heartbeat file,
  lease, or external supervisor is needed. Every corner that never started
  because of this is reported with an `orphaned` diagnostic, and
  `environment.orphaned: true` is set (present only when it actually fired).
  An already-running corner is not killed the instant the parent dies — it
  is still bounded by its own `timeout_s`, same as the budget case.

- **`options.resume` (`--resume`)** persists a checkpoint of completed
  corner reports to `checkpoint.json` under `--outdir` (the same directory
  `options.keep_artifacts` writes per-corner logs/rawfiles into) as the
  sweep runs, and skips any corner already recorded there on a later
  invocation of the **same** request — this is what makes a short budget an
  acceptable default rather than a reason to avoid one. "Same request" is
  enforced by a SHA-256 fingerprint over the netlist/model library content,
  analysis, measurement cards, per-corner timeout, engine, and the exact
  expanded corner-ID list; a checkpoint whose fingerprint no longer matches
  (netlist edited, corner matrix changed) is treated as if it did not exist
  — never silently reused against a since-modified request. For Monte Carlo
  the fingerprint also covers each sample's drawn seeds
  ([#8390](https://github.com/2AMLogic/klayout-tools/issues/8390)). Changing
  `monte_carlo.seed` starts the local run fresh and makes a retained batch
  shard map fail with `resume_fingerprint_mismatch`. Monte Carlo samples
  checkpointed before #8390 run again once.

  When the deck uses `.include`, the fingerprint covers the bytes of its
  included files recursively (#8395). Local runs resolve targets under
  `models.pdk_root` or `$PDK_ROOT` the same way as the deck writer. An edit
  or deletion invalidates the key. A missing include, or a host-resolved
  target whose bytes cannot be verified off-host, prevents reuse:
  `--resume` recomputes and a retained shard map is refused with
  `resume_fingerprint_mismatch`. The closure uses local semantics for
  fingerprinting, including for `--attach`. The off-host staging limits
  (64 include files, 32 MiB, an absolute `.lib` outside `$PDK_ROOT`) do
  not apply to the key.

  Checkpoints and shard maps written before #8395 for decks with includes
  no longer match. Earlier fingerprints stay valid for non-Monte Carlo
  decks without includes. The checkpoint
  file is removed once a sweep finishes with nothing skipped. Implemented for
  `local`/`local-parallel` (including any `hosts > 1` shard on them) and
  `batch` (recorded after the job returns; corners that never ran --
  `lost_shard`, `batch_job_failed`, `batch_job_timeout`, `batch_poll_timeout` --
  are not checkpointed, so only they are re-submitted) — pairing `options.resume` with `backend: "remote"` is a
  clear application error today (exit 1): a `remote` shard's dispatch loop
  runs on the provisioned box(es), outside this process, so there is no
  local checkpoint to write against.

  ```json
  {
    "environment": {
      "resume": {
        "resumed_corners": 6,
        "checkpoint_path": { "path": ".klt/sim/checkpoint.json", "scope": "repo" },
        "checkpoint_retained": false
      }
    }
  }
  ```

  `checkpoint_path` is the `{path, scope}` shape — see "JSON schema (the
  contract)" below (issue #1261).

  Present only when `options.resume`/`--resume` was requested.
  `resumed_corners` counts corners reused from the checkpoint rather than
  recomputed this run; `checkpoint_retained` is `false` once a run finishes
  with every corner accounted for (the file is then deleted).

## Timeout-budget hint

Issue [#2894](https://github.com/2AMLogic/klayout-tools/issues/2894): when
any unit carries a `timeout` diagnostic, or ran for at least 80% of
`options.timeout_s`, the report gains an additive, optional
`environment.timeout_budget_hint` object (absent otherwise; no existing
field changes):

```json
{"max_unit_runtime_s": 490.2, "timeout_s": 600, "suggested_timeout_s": 1200,
 "units_timed_out": 2, "message": "..."}
```

It states that the failure is a per-unit time budget, not a netlist problem,
and suggests a larger `options.timeout_s` (twice the larger of the two
numbers, rounded up to a whole minute).

When **every** unit (at least two) hit the time budget — each carries a
`timeout`/`batch_job_timeout` diagnostic, or has `runtime_s` within 2% of
`options.timeout_s` — the report also gains one additive
`environment.job_diagnostic` object instead of leaving N identical per-unit
timeouts to be read as N failures (issue
[#2970](https://github.com/2AMLogic/klayout-tools/issues/2970)):

```json
{"code": "all_units_at_timeout", "severity": "error", "units": 45,
 "timeout_s": 300, "message": "..."}
```

It is report-level and never appears on a corner, so naming it in
`options.fail_on_diagnostic` has no effect. In that case `runtime_s` is the timeout, not
a measured cost.

## Timeout-budget preflight

Issue [#1686](https://github.com/2AMLogic/klayout-tools/issues/1686): a
per-corner `options.timeout_s` protects against a *hang* (see "Failure
classification" above), but nothing protects against a *budget that can
never be met* — a real incident widened a `tran` analysis window 33× while
raising `timeout_s` only 6×, and every one of 45 corners came back
`timeout` after burning its full budget with no usable result, for ~45
wall-clock hours of saturated cores before anyone noticed the shape.

Before the grid starts, `klt sim` runs a coarse, advisory-only sanity check
on `options.timeout_s` against a `tran` analysis's own declared step/window
(scoped to `kind: "tran"` — `op`/`dc`/`ac` have no "window of simulated
time" concept). It compares `timeout_s` against the number of timepoints
implied by `window / step`, under a deliberately generous floor (50
timepoints/second — **not** a real per-engine throughput estimate; ngspice's
actual rate depends heavily on circuit size/complexity and is not knowable
without running it, and can be *orders of magnitude* slower than this floor
in practice, as the incident above shows). When `timeout_s` looks
implausible even under that generous floor, the response carries an
advisory string:

```json
{
  "environment": {
    "timeout_preflight_warning": "options.timeout_s (1s) looks implausible for a tran analysis with ~1e+05 timepoints (1n step, 100u window) -- even 50 timepoints/s (a generous floor, not a real engine-rate estimate) would need 2e+03s per corner. This is only a coarse, advisory pre-grid heuristic -- it does not block the sweep, and a plausible-looking budget can still turn out to be too short in practice."
  }
}
```

Present only when the heuristic actually has something to say — absent for
the common case. **This is advisory only: it never blocks the sweep**, and a
budget that looks "plausible" under this coarse, generous floor can still be
wildly insufficient in practice (as the motivating incident's own numbers
show) — this heuristic catches only the most obviously-impossible requests,
it is not a substitute for verifying a real campaign's actual throughput.

A stronger, dispatch-time guard that aborts a grid once early corners prove
the budget itself (not one slow corner) is the problem was scoped by the
same issue. Recovering how far a *dispatched* corner's simulated time
actually got when it is killed by its own `options.timeout_s`
(`reached_s`) remains unimplemented: every mechanism investigated for that
turned out to be unsafe or non-functional against this module's actual
per-corner deck shape (ngspice's `-r` streaming rawfile is silently
disabled by the `.control` block every real corner deck uses for its
`alter` supply-override cards; a `stop`/`resume` checkpoint workaround
around that corrupts `.meas` evaluation for ordinary, non-timeout sweeps).
**A corner that actually runs and times out still reports `reached_s:
null`** in its `timeout` diagnostic — that gap has not closed.

Issue [#1694](https://github.com/2AMLogic/klayout-tools/issues/1694) ships
the dispatch-time fail-fast guard itself via a different mechanism than
that blocked per-corner recovery: a **two-pass calibration probe**, opt-in
via `options.fail_fast_probe` (`bool`, default `false`) or `--fail-fast-probe`.
See [`docs/design/sim-corner-reached-s.md`](../design/sim-corner-reached-s.md)
for the full design decision.

### Two-pass fail-fast probe (`options.fail_fast_probe`)

When enabled, before any real corner is dispatched, `klt sim` runs one
short, bounded `tran` slice of the grid's *first* corner (same `alter`
cards and `.control` wrapper as a real corner, a much shorter window, no
`.meas` cards) to measure that corner/deck's own
simulated-seconds-per-wall-clock-second rate. That measured rate is used to
estimate whether `options.timeout_s` can plausibly cover the *full*
analysis window — the direct, evidence-based counterpart to the static
timepoints-per-second heuristic above. If the estimate says the full run
would need more than 1.5x `timeout_s`, the **entire grid is aborted**
before a single real corner runs, and the response looks like this:

```json
{
  "environment": {
    "fail_fast_probe": {
      "corner_id": "tt/27C",
      "probe_window_s": 2e-08,
      "probe_timeout_s": 10.0,
      "probe_wall_s": 10.0,
      "measured_rate_s_per_s": 2e-09,
      "rate_is_upper_bound": true,
      "analysis_window_s": 1e-06,
      "timeout_s": 100.0,
      "estimated_wall_s": 500.0,
      "estimated_reached_s": 2e-07,
      "estimated_fraction": 0.2,
      "abort_margin": 1.5,
      "abort": true
    }
  },
  "corners": [
    {
      "corner_id": "tt/27C",
      "status": "error",
      "diagnostics": [
        {
          "severity": "error",
          "code": "timeout_budget_unreachable",
          "message": "the two-pass fail-fast probe (issue #1694) measured 2e-09s of simulated time per wall-clock second at corner 'tt/27C' (an upper bound -- the probe itself was killed at its own bounded timeout before finishing its calibration slice), implying the full 1e-06s tran window would need an estimated 500s of wall-clock time per corner -- more than 1.5x the configured options.timeout_s (100s). Aborting the whole grid now rather than letting every corner burn its full timeout for a partial result -- see docs/design/sim-corner-reached-s.md.",
          "reached_s": 2e-07,
          "fraction": 0.2
        }
      ]
    }
  ]
}
```

`environment.fail_fast_probe` is present whenever the probe ran and came
back conclusive, **whether or not it aborted** — `abort: false` still
reports the measured rate/estimate, so a passing sweep shows how much
margin it actually had. `rate_is_upper_bound: true` means the probe itself
was killed at its own (much shorter than `timeout_s`) bounded timeout
before finishing its calibration slice — the measured rate is then a
worst-case upper bound (the true rate could only be slower), which is
still sufficient to prove infeasibility. The probe is silently skipped
(no `environment.fail_fast_probe` at all, and the sweep proceeds exactly
as if `fail_fast_probe` were unset) when: the analysis isn't `kind:
"tran"`; the backend is `remote` (probing this process's own host is not a
representative sample of a provisioned remote box's hardware — see
`_run_remote`'s docstring); or the probe itself is inconclusive (`ngspice`
missing, or the probe's own shortened analysis did not converge cleanly).

**Every corner aborted this way carries an *estimated* `reached_s`/
`fraction`** on its `timeout_budget_unreachable` diagnostic, derived from
the measured rate — this is explicitly an estimate of how far that corner
*would have* gotten before `options.timeout_s` killed it, computed because
the corner was never actually dispatched, and is not to be confused with a
real per-corner progress measurement. A corner that *is* dispatched (probe
disabled, or the probe did not trigger an abort) and then times out on its
own still reports `reached_s: null`, exactly as described above — this
issue does not change that.

## Deviation from the spike

The spike's proposed response shape carries a top-level
`"schema": "klt.sim.corners/1"` field. This command instead uses the shared
envelope's `"schema_version": 1` (integer, versioned per command) per
[`docs/json-contract.md`](../json-contract.md) — the house convention that
postdates the spike and every other `klt` verb already conforms to. Nothing
else in this document's request/response shape deviates from the spike.

## Netlist convention: a circuit body, not a full deck

The `netlist` a request references must be a **circuit body** — device and
subcircuit definitions plus sources — with **no `.control`/`.end` cards of
its own**. `klt sim` generates a corner-specific wrapper deck that
`.include`s the file and appends the corner's `.lib`/`.temp` cards, the
request's verbatim `.meas` cards, and a `.control` block that `pre_osdi`-loads
any declared OSDI libraries, restores the full saved set with `save all` (see
"Saved signal set" below), applies any `corners.params` row (`alterparam` + `reset`), `alter`s the
supply sources, and runs the declared analysis. A netlist that already
carries its own `.end` (a full deck exported as-is, e.g. straight off some
schematic tools) is not supported in this version — strip the top-level
control/end cards before pointing a request at it. A PDK whose devices are
Verilog-A compact models does **not** need a `.control` block in the body
either — declare the compiled `.osdi` files in `options.osdi_preload` instead
(see "OSDI (Verilog-A) model preload" below).

**The file must not start with a SPICE title line** ([#5433](https://github.com/2AMLogic/klayout-tools/issues/5433)).
In a standalone deck, line 1 is the title and is never parsed as circuit
content — but under `.include` there is no title semantics: *every* line of the
included file is circuit content, so a conventional title becomes a device
card. Comment it out (`* my transient bench`) and the same file is fine. What
the title's first word happens to look like decides what you see: a word
beginning with a device-prefix letter aborts the run (`Unable to find
definition of model`, `could not find a valid modelname`, `unknown device
type`), which is classified as `netlist_title_line` naming the file and line
(see "Failure classification" below). **A title that happens to parse as a
valid card is not detected** — `r2 vdd 0 1k` as line 1 silently instantiates a
resistor, and the run exits `0` with a wrong circuit. There is no syntactic
test that separates a prose title from a device card without re-implementing
ngspice's parser, so this command does not rewrite, comment out, or pre-flight
the caller's line 1; it names the cause after the engine rejects it.

Because `klt sim` owns that single `.control` block, a measurement that has no
top-level `.meas` form — most notably an operating-point quantity — is
declared as a `measurements[].expr` expression rather than smuggled in through
the netlist body; see "Measurements that are not `.meas` cards" below.

## Device multiplier warnings (`environment.device_multiplier`, [#5779](https://github.com/2AMLogic/klayout-tools/issues/5779))

Some device subcircuits declare a vendor `mult` parameter without forwarding
it to the inner primitive. For example, none of the 22 FET subcircuits
declaring `mult=1` in sky130's `models_fet.spice` forward it to drive (volare
`c6d73a35f524070e85faff4a6a9eef49553ebc2b`). On these devices, an instance
with `mult=6` and no SPICE `m=` simulates **1x drive**. The effect on Monte
Carlo mismatch depends on the model. The sky130 `nfet_01v8` uses
`sqrt(l*w*mult)` in the mismatch sigma denominator, while the
`res_generic_nd` subcircuit only declares `mult`. Keep `m=N` and `mult=N`
for an N-times device.

After the corners run, `klt sim` checks instance cards in the netlist and
its scanned includes (#6684). A call or definition in an included fragment inherits the
enclosing subcircuit at its `.include` or `.inc` site. For example, if a DUT
defines a private `leaf`, a call to `leaf` inside that DUT reaches the private
definition even when the call and definition live in separate files. The
finding's `file` identifies the file containing the call.

The lint checks literal calls inside parameterized DUTs, including a DUT
that declares its own `mult`. In included files it omits calls between two
members of the sky130 foundry primitive library (both the enclosing subcircuit
and the callee have the `sky130_fd_pr__` prefix). This keeps a vendored sky130
FET's internal parasitic diodes quiet. A user DUT that instantiates the same
FET or diode is checked.

The callee declares `mult` when its `.subckt` header has the parameter,
and forwards it when a body card's `m=` references `mult`. A reference in
a mismatch expression such as `sqrt(l*w*mult)` only scales mismatch. Cards inside `.subckt` bodies count:
a hierarchical DUT file is mostly `X` cards in subcircuit bodies. For
every instance of a declaring-not-forwarding subcircuit:

| Instance parameters | Verdict |
| --- | --- |
| `mult=N` (N>1), no `m=` | finding `drive_1x` — the device simulates 1x drive |
| `m=M`, `mult` absent (M≠D) or `mult=N≠M` | finding `drive_mismatch_disagreement` — the drive and vendor multiplier settings differ |
| `mult=N m=N` (equal) | clean |
| Only `mult=1` or only `m=D` | clean |

When the instance omits `mult=`, the comparison uses the subcircuit
header's declared default `D` — the value the simulator itself resolves the
parameter to ([#6812](https://github.com/2AMLogic/klayout-tools/issues/6812))
— so on a subcircuit whose header says `mult=4`, an instance `m=4` with no
`mult=` is the clean pair and `m=1` is the disagreement. An explicit
instance `mult=` always wins over the header, and a nonnumeric declared
default (an `{expression}`) leaves `D` at 1.

A finding carries the instance name, the target subcircuit, both raw
parameter values and a note recommending that both forms be set to the
intended multiplier. A finding for a card that lives in a closure file
(not the netlist itself) also carries `file` — the same repo-relative
scanned-closure label `not_scanned` uses — because `X1` is legal in two
different `.subckt` scopes; findings for the netlist's own cards have no
`file` key. Findings are **warning-only**: they are
reported to stderr and in `environment.device_multiplier.findings`, and
neither the exit code nor any existing field changes. The
`unevaluated` list and the absent-PDK-closure `note` below cover the
netlist's own cards only: an included library's parametric internals
(an `X… mult={mult}` wrapper inside a PDK `.subckt` body) yield findings
when a literal pair disagrees, never library chatter. An instance whose
`m=`/`mult=` value is not a plain number (an `{expression}` or parameter
reference) cannot be compared and is listed under `unevaluated` instead —
no finding. When instances pass `m=`/`mult=` to a subcircuit whose text is
absent from the scanned closure (models supplied outside it), `findings`
stays empty and a `note` says the pair was not cross-checked — an absent
PDK closure is a disclosure, never an error; a closure that could not be
read in part is listed in `not_scanned`. The netlist itself is part of the
scanned closure (it is always staged first), but its cards are linted
once, as top-level. A netlist with nothing to say —
no checkable instance, or every checked pair agreeing — keeps
`environment` unchanged (no field):

```json
"device_multiplier": {
  "findings": [
    {
      "instance": "XU1",
      "subckt": "sky130_fd_pr__nfet_01v8",
      "kind": "drive_1x",
      "m": null,
      "mult": "6",
      "note": "'sky130_fd_pr__nfet_01v8' declares mult but does not forward mult=6 to device drive. With no m= on this instance, the device simulates 1x. Depending on the model, mult can also scale Monte Carlo mismatch. Keep m=N and mult=N for an N-times device.",
      "file": "dut.spice"
    }
  ]
}
```

## XSPICE bridge cards: the 128-node bound (`xspice_bridge_width_exceeded`, [issue #8279](https://github.com/2AMLogic/klayout-tools/issues/8279))

A gate-level deck co-simulated beside an analog macro instantiates the
boundary through XSPICE bridge cards — `adc_bridge` / `dac_bridge` A-cards
whose ports are node vectors (`adac [d0 d1 ... d127] [a0 a1 ... a127] d2a`).
ngspice does not refuse an arbitrarily wide vector: on **ngspice-47** a
`dac_bridge` card from 150 nodes on corrupts its own heap (`Error: realloc:
can't allocate 18446744071562067968 bytes. Not enough memory or heap
corruption`) and from 400+ nodes dies with `SIGSEGV`. The outcome depends on
the allocation layout rather than on a clean limit (129- and 144-node cards
ran), so no width reliably starts the failure — and a `batch` submission
learns nothing until the job has been queued, run and fetched, then reports
only `engine_killed`, naming neither the card nor its width.

`klt sim` therefore refuses, at request validation, every `dac_bridge` /
`adc_bridge` card whose widest bracketed node vector exceeds **128 nodes**
(`MAX_XSPICE_BRIDGE_WIDTH`, a deliberately conservative constant established
against ngspice-47), with exit code `1` and
`error.code: "xspice_bridge_width_exceeded"`:

```json
{
  "schema_version": 1,
  "error": {
    "command": "sim",
    "message": "XSPICE bridge node vector exceeds the ngspice-47 bound of 128 nodes -- refused before dispatch:\n  body.spice: A-card 'adac' uses dac_bridge model 'd2a' with a 160-node vector\nngspice does not refuse a wider bridge card: ngspice-47 corrupts its own heap (a realloc failure from 150 nodes, SIGSEGV from 400+) and an off-host run then reports only `engine_killed`, naming neither the card nor its width. Split each offending card into several dac_bridge cards of at most 128 nodes each",
    "code": "xspice_bridge_width_exceeded"
  }
}
```

The message names the file (and the deck unit `id` for a `decks[]` request:
`deck unit 'tt_27c', deck.spice: ...`), the A-card instance, the bridge model
and its kind, the observed width and the bound, and the remedy — **split the
card into several bridge cards of at most 128 nodes each**, a purely
mechanical transformation once the bound is known. Every offending card is
listed (the first ten by name, then a count).

The check is lexical, not a SPICE parser, and runs before anything local or
billable. A corner request (`netlist`) is refused in
`_prepare_sim_request`, so `--backend local`, `--dry-run`, `--submit-only`
and the `--batch-set` preflight all refuse identically, before any engine
launch, SSH push or S3 write; a `decks[]` request is refused in
`plan_deck_units`, which every deck backend funnels through. The scan covers
the netlist/deck and its locally readable
`.include`/`.inc`/`.lib <file> <section>` closure, in either declaration
order — the `.model` may sit in an included file and the card at the top
level, or the reverse — including cards inside `.subckt` bodies and across
`+` continuations, with `*` / `;` / `$` comments stripped and
`.control` … `.endc` blocks ignored. `%v` / `%d` port-type modifiers are not
counted as nodes; an A-card whose model is not a declared `dac_bridge` /
`adc_bridge` (another XSPICE code model, say) is left alone; a deck unit's
`.osdi` entries are not read.

A target this host cannot read — `$PDK_ROOT/...`, any `$VAR` path, a missing
file — is skipped rather than guessed at, and an inconclusive scan never
raises: a bridge model declared only in a host-resolved library is not seen
here, and such a card is **not** refused. `engine: "xyce"` skips the check
(the bound is an ngspice measurement, not a language limit). There is no
flag, request option or environment variable to raise or bypass the bound:
a wider boundary is expressed as more cards.


## Replacing a subcircuit of the include closure (`netlist_overrides`, [#3919](https://github.com/2AMLogic/klayout-tools/issues/3919))

ngspice keeps the **first** of two same-named `.subckt` definitions, so a
second definition appended to the deck cannot replace a hierarchical block
(a large array, say) that the `netlist`'s `.include` closure already defines.
`request.netlist_overrides` expresses the swap without a hand-preprocessed
copy of the included file:

```json
"netlist_overrides": {
  "subckt": [{"name": "SRAM_ARRAY", "replacement": "models/sram_array_reduced.sp"}]
}
```

| Field | Type | Description |
|---|---|---|
| `netlist_overrides.subckt[].name` | string | Subcircuit to replace (case-insensitive, as SPICE is). |
| `netlist_overrides.subckt[].replacement` | string | File holding the replacement `.subckt` of the same name; resolved against the request's directory. |

`klt sim` finds the single file in the resolved `.include` closure (the
netlist itself included) that defines `.subckt <name>`, writes a copy with
only that `.subckt` … `.ends` block removed and `.include <replacement>` in
its place, and re-points the `.include` chain down to it at the copies. The
caller's files are never edited, and a copied file's own relative `.include`
targets are made absolute. Matching is lexical (`.subckt`/`.ends` with
nesting depth), and `.include`s under `$VAR` or the PDK root are left to the
executing host and are not searched.

The request is refused with a `SimError` (nonzero exit, nothing run) when the
name is defined nowhere in the closure, is defined more than once, the
replacement file is missing or does not define the name, or the field is
malformed. Without the field, requests and reports are unchanged.

`environment.netlist_overrides.subckt[]` records, per override: `name`,
`source` and `replacement` (`{path, scope}`), `original_sha256` and
`stripped_sha256` of the file that held the definition, and
`replacement_sha256`.

**Backends.** Local only (`local`, `local-parallel`): the rewritten closure
is not forwarded to `remote`/`batch` workers, so an explicit off-host
backend (or a fleet shard) is refused with a message naming the limitation.
Under a host-default `$KLT_SIM_BACKEND=batch`, a single-corner request runs
locally; a multi-corner one is refused — pass `--backend local` explicitly
to run it on this host.

## Saved signal set (`save all`)

ngspice's `.save` card **restricts** the batch run's saved node/branch set —
whatever the netlist's own last `.save` names, and nothing else, is what
survives to be read by a `.meas` card or a rawfile capture. Schematic
netlisters emit one routinely (e.g. narrowing the saved set to a supply-current
probe), and a circuit body carrying one used to silently starve every other
`.meas`/`options.waveforms` request this command generated for it — both a
genuinely missing measurement and one merely excluded by the body's own
`.save` card surfaced identically as `code: "measurement"`.

`klt sim` now emits its own `save all` inside the generated `.control` block
whenever the request declares any `measurements[]` or `options.waveforms` —
after the `.include <netlist>` line so it wins over (ngspice applies `save`
cards in the order encountered) any `.save` the netlist body itself carries,
restoring the full saved set regardless, and before the `alter` cards and the
analysis command that read it. Only `options.osdi_preload`'s `pre_osdi` lines
(see "OSDI (Verilog-A) model preload" below) precede it in the block, and they
cannot interact with it: a `pre_`-prefixed command is hoisted out and executed
before the circuit is even parsed. A request declaring neither `measurements[]`
nor `options.waveforms` omits `save all` entirely, leaving that path
byte-identical to before (issue #2521).

### Warning when `save all` supersedes a body `.save` (issue #5622)

That widening is silent in the report unless waveform capture is on, which is
where it gets expensive: with `options.waveforms: true`, the generated `save all`
makes `waveform.raw` hold every node of the flattened design rather than the few
vectors the body's `.save` named (one reported run: 7.9 GB against 4.7 MB with
`save_mode: "netlist"`). When **all four** of these hold, the run's
request-level `diagnostics` array (and the `--dry-run` report, so it is visible
before any corner runs) carries a `severity: "warning"`, `code:
"save_all_supersedes"` entry naming both facts — the body restricted the set and
the request widened it — and both remedies (`options.save_mode: "netlist"`,
`options.save_vectors`):

- the netlist body declares a top-level `.save` card that restricts: a card
  whose only argument is `all`, or a bare `.save` with no arguments, restricted
  nothing for the generated `save all` to supersede, so neither triggers the
  warning;
- `options.save_mode` resolves to `"all"` (declared or defaulted);
- `options.save_vectors` is empty (a non-empty list already states the retained
  set and emits `save <named vectors>`, not `save all`);
- `options.waveforms` is true. A measurements-only request that supersedes a
  body `.save` is the intended rescue described above, and its cost is not in
  the rawfile, so it does not warn.

Only a `.save` card counts. A `save` command inside a `.control` … `.endc`
block, a `.save` inside a `.subckt`, and a `.probe` card do not (ngspice-47 does
not treat `.probe` as a retention directive). Several restricting `.save` cards
produce one warning. Only the netlist body itself is scanned, not its
`.include`/`.lib` closure, so a `.save` reachable only through an include is a
documented miss. The warning is request-level, so
`options.fail_on_diagnostic` (which grades per-corner diagnostics) does not
turn a passing run into a failing one. It changes nothing ngspice receives.
Beside `severity`/`code`/`message`, the entry carries `save_cards` (integer,
how many restricting `.save` cards the body declared) and `source`
(`"netlist_save_cards"`).

Each corner that keeps a rawfile also reports its size as
`corners[].artifacts.raw_bytes`, so a surprise artifact size is visible without
stat-ing the files.

### Solver options: `options.ngspice_options` (issue #3111)

`options.ngspice_options` declares ngspice solver/convergence `.options` for
the request, so the setting is part of the report's evidence instead of being
buried in a netlist include:

```json
{ "options": { "ngspice_options": { "gminsteps": 0, "itl1": 400, "noopiter": true } } }
```

klt renders one `.options gminsteps=0 itl1=400 noopiter` card after `.temp` in
each corner deck (alongside a Monte Carlo `.options seed=`, which is
unchanged) and reports the map as `environment.ngspice_options`. `true`
renders the bare flag; `false` renders nothing (the ngspice default) but is
still echoed. The map is request-wide: split requests to use different
settings per device family. Only the solver options listed in the table below
are accepted, because ngspice silently ignores an unknown `.options` name.
The transient tolerance set is accepted whole (issue #7007): a deck's
`reltol`/`abstol`/`vntol`/`chgtol` quartet (plus `trtol`) can live in the
request, so `environment.ngspice_options` echoes the run's complete tolerance
configuration instead of splitting it with `.options` cards in the netlist
body.

This is distinct from `options.ngspice_init`: `.spiceinit` lines are not
reliably honoured for `.options` names (a `.spiceinit` `option itl1=1` had no
effect on the solve, the same name as a deck `.options` did), so
`ngspice_init` cannot carry them.

For `remote`/`batch` the map rides the forwarded request document. A worker
that predates the field would drop it silently, so the client compares the
returned report's `environment.ngspice_options` with the declared map and
fails with an application error naming the option on any difference. The
map is also part of the `options.resume` checkpoint fingerprint.

### Initial-guess hints: `options.nodeset` (issue #3036)

A circuit with more than one DC equilibrium (a latch, a bandgap start-up
branch) can need a different `.nodeset` guess at different PVT or parameter
points. `options.nodeset` is an array of selector rules; each picks the
retained corner points it applies to and the node voltages to hint there:

```json
{"options": {"nodeset": [
  {"match": {"process": "tt", "temperature_c": 27, "params": {"code": 0}},
   "values": {"out": 0.2, "x1.bias": 0.7}}
]}}
```

**A nodeset is an initial guess, never an answer.** ngspice starts its DC
solve from the hint and keeps iterating; a linear circuit lands on its one
physical solution whatever the guess (a 1 V / 1 k / 1 k divider hinted at
`out=0.2` still solves to 0.5 V, and `tests/test_sim_nodeset.py` asserts that
against the real engine). For a multi-equilibrium circuit the hint biases which
equilibrium is found; klt does not promise any particular one, so check the
measurement, not the hint.

To make a wrong equilibrium visible instead of silent, declare
[`analysis.op_check`](#detecting-a-metastable-operating-point-analysisop_check-issue-5077)
on the `op`, and see its "Pinning a node" note for the deterministic
workaround.

**Rules.** Each rule has exactly `match` and `values`.

- `match` accepts only `process`, `temperature_c`, `supply_v` and `params`,
  with the same equality semantics as `exclude[]`: `supply_v` and `params` are
  subset matches (parameter names are case-insensitive, values compare
  numerically), all keys in one rule are ANDed, and an empty `match` applies to
  every retained point. An unknown key, a `params` name the request does not
  sweep, a `supply_v` rail no corner sets, a `null`, a boolean or a non-finite
  number is an application error.
- `values` is a nonempty `{node: volts}` map. A node is a bare identifier
  (`[A-Za-z_][A-Za-z0-9_.:]*`, so `x1.bias` is fine) or all digits; it is
  lowercased and two spellings of one node are an error. Anything else —
  whitespace, newlines, parentheses, operators — is refused instead of escaped,
  so a name can never break out of the generated card. Other vendor naming
  dialects are not promised.
- Rules are resolved once, **after** corner expansion and `exclude`, and
  **before** Monte Carlo cloning (every sample inherits its base point's map;
  there is no per-sample selector). A point matched by no rule runs unhinted;
  exactly one match selects that rule's whole map. Two rules matching the same
  retained point is an error **even if their maps are disjoint or equal** —
  there is no merge and no priority order. A rule that matches no retained
  point (for instance because `exclude` removed it) is an error too. All of
  this fails before any simulation or remote submission.

**What klt generates.** One file-scope `.nodeset v(<node>)=<volts>` card per
node, after the netlist `.include` and before the `.control` block. ngspice has
no `nodeset` *control command*, so the card is the only mechanism. Measured on
ngspice-42 and covered by the integration tests:

- a request hint **overrides** a body-level `.nodeset` on the same node (the
  later card wins), while body hints on *other* nodes are kept;
- the card survives the `alterparam` + `reset` a `corners.params` row emits,
  and a `reset: true` step in `analysis_steps[]`, so every step of every point
  starts from the same hint;
- the fail-fast probe deck, local, `local-parallel` and Monte Carlo runs apply
  the same selected map.

**Unknown nodes fail visibly.** ngspice exits 0 after printing `Warning :
Nodeset on non-existent node - <node>, ignored` to the log; klt turns that
warning, for a node the request hinted, into an `error` diagnostic
(`code: "netlist"`) so the corner can never grade `pass` on an unhinted solve.
A warning about a netlist-body hint on some other node is not the request's
business and is ignored.

**Reporting and identity.** Each corner report (and each `--dry-run` unit) that
was hinted carries `nodeset`, the selected `{node: volts}` map; a corner no rule
matched has no such field. Corner IDs and artifact slugs are unchanged — a hint
is not a sweep axis. The selected maps are part of the `options.resume`
checkpoint fingerprint, so changing a hint cannot reuse a stored result.
Omitting `options.nodeset` (or `[]`) leaves decks, IDs and fingerprints
byte-identical to before.

**Engines and workers.** `engine: "ngspice"` only; a nonempty
`options.nodeset` with `engine: "xyce"` is refused before anything runs. On
`remote`/`batch` the *selected* per-point maps travel in each
`_explicit_points` entry (the worker re-validates them and never re-resolves
the rules); a worker built before this field would ignore the hints, so the
client compares each returned corner's `nodeset` with what it dispatched and
fails with `error.code: "nodeset_unsupported_worker"` on any difference. This
does not add raw-card injection, stimulus rewriting or any runner
negotiation; for a transient start state see `options.initial_conditions` below.

**Live fleet verification (2026-10-31, issue #3676).** `corners.params` and
`options.nodeset` were measured on the batch fleet after the 2026-10-27 runner
rebake (client `klt 0.8.1.dev969+gf6d4cd522990`, `KLT_SIM_BACKEND=batch`;
`runner_klt_version` `0.8.0`, `runner_compatibility` `match`,
`runner_request_features.status` `supported`, AMI `ami-0fa5ef830209100bd`,
spot `m6i.4xlarge`). Both reports are `pass`:

| Request | Batch job | Observed |
|---|---|---|
| `corners.params` `rload: [1000, 2000]`, `.param rload=1000` body, `i(v1)` | `klt-sim-ba8e00d2ff11` | `i1` = -1 mA at `rload=1000`, -0.5 mA at `rload=2000` |
| one `options.nodeset` rule (`out=0.2`) on a 1k/1k divider, `v(out)` | `klt-sim-ac396a702a03` | `nodeset` `{"out": 0.2}` echoed by the runner; `vout` = 0.5 V (a hint, not an answer) |

This supersedes the 2026-10-16 measurement (job `klt-sim-38dbf707a38d`, runner
0.7.0), which the client refused with `params_unsupported_worker`.

### Detecting a metastable operating point: `analysis.op_check` (issue #5077)

A DC `op` of a circuit with a bistable element (cross-coupled latch, SRAM bit,
a flip-flop with its clock parked) is under-determined: besides the two stable
states it has an unstable mid-rail solution, and ngspice can converge onto it.
The corner then grades `pass` with a supply current wrong by orders of
magnitude, and which corner lands there is sensitive to temperature, supply,
`.nodeset` and solver options. `analysis.op_check` is an opt-in **detection**
(it never forces a state):

```json
{"analysis": {"kind": "op", "args": "",
              "op_check": {"nodes": ["x1.q", "x1.qb"], "band": 0.15}}}
```

| Key | Meaning |
| --- | --- |
| `nodes` | Required non-empty array of node names (same grammar as `options.nodeset`; no repeats). |
| `band` | Fraction of the supply, in `(0, 0.5]`, around mid-rail. Default `0.15`. |
| `rail` | Optional `corners.supply_v` rail whose value is the supply. Default: the corner's only rail, or the largest of several. |
| `supply` | Optional fixed supply in volts (positive); for a deck with no `corners.supply_v`. Exclusive with `rail`. |

After the `op`, klt reads `v(<node>)` for each node. A node within
`band * supply` of `supply / 2` makes the corner carry an `op_metastable`
diagnostic at `severity: "warning"` (naming the node, its voltage and the
rail), so **the grade is unchanged** — list `op_metastable` in
`options.fail_on_diagnostic` to grade such a corner `inconclusive`. The band
is recomputed from each corner's own supply. Every corner of a request that
declares `op_check` carries an additive field:

```json
"op_check": {"supply_v": 1.0, "band": 0.15,
             "nodes": {"x1.q": 0.5, "x1.qb": 0.5}, "metastable": ["x1.q", "x1.qb"]}
```

A node that does not exist (or an `op` that did not complete) is an `error`
diagnostic (`no_such_vector`), and a corner with no supply to locate mid-rail
from is an `error` too — the check never silently skips. Validation is up
front: unknown keys, bad or repeated node names, a non-finite or out-of-range
`band`, and any `analysis.kind` other than `op` (or `analysis_steps[]`) are
application errors (exit 1). `engine: "ngspice"` only.

**Identity and workers.** `op_check` lives inside `analysis`, so it is part of
the `options.resume` fingerprint (changing it invalidates a stored result) and
is forwarded to `remote`/`batch` workers; omitting it leaves decks, corner IDs
and fingerprints byte-identical. A worker built before the field would drop it,
so the client requires `op_check` on every corner that ran and otherwise fails
with `error.code: "op_check_unsupported_worker"`. It is also a **mandatory**
runner feature (`analysis.op_check`, minimum `0.9.2`), so a submit against an
image pointer whose runner predates it is refused with
`batch_runner_feature_unsupported` before anything is uploaded or launched --
and `--dry-run` reports the refusal -- rather than the grid running first and
the echo check refusing the result afterward.

**Pinning a node (the deterministic workaround).** `op_check` only detects.
To make the solution deterministic, hold the latch node with an ideal source at
its intended rail in the deck and measure the source's branch current as a
check — it supplies ~0 current if the node already sits there:

```spice
Vhold_q x1.q 0 {vdd}
```

```json
{"measurements": [{"name": "i_hold_q", "expr": "i(vhold_q)", "unit": "A"}]}
```

A large `i_hold_q` means the circuit did not want to be in that state.

### Transient start states: `options.initial_conditions` (issue #3881)

"Passes from every start state at every corner" is a claim the report should
carry. `options.initial_conditions` takes the **same rule array as
`options.nodeset`** (`[{"match": {process?, temperature_c?, supply_v?, params?},
"values": {node: volts}}]`, same selectors, same validation, same
one-rule-per-point resolution) and applies the selected map as a transient
*start state*:

```json
{"analysis": {"kind": "tran", "args": "10u 1m"},
 "corners": {"temperature_c": [27, 85]},
 "options": {"initial_conditions": [
   {"match": {"temperature_c": 27}, "values": {"out": 0.25}},
   {"match": {"temperature_c": 85}, "values": {"out": 1.5}}]}}
```

Field location: it is an `options` field (a rule list, like `nodeset`), not a
`corners` axis, so it reuses the nodeset selector instead of adding a second
matching engine. Start states are therefore chosen *per* existing corner point
rather than crossed with the other axes; to cover several start states at one
PVT point, sweep a `corners.params` value and select on it.

**`.ic` is not `.nodeset`.** A `.nodeset` only seeds the DC operating-point
solve and is dropped once `uic` skips that solve; `.ic` + `uic` *is* the
transient's `t = 0` state, even when it is not an equilibrium. Use
`options.nodeset` to choose among DC solutions and `options.initial_conditions`
to start a transient from a named state.

**What klt generates.** One file-scope `.ic v(<node>)=<volts>` card per node,
after the netlist `.include`, and `uic` appended to the `tran` arguments of
each point that carries a map (not added twice if the request already spells
it). A request value beats a body-level `.ic` on the same node; body-level
`.ic` cards on other nodes still apply on those points. A point with no map
gets no card and no `uic`, so klt adds nothing there and the deck behaves
exactly as before — which, measured against ngspice-47, still gives a
body-level `.ic` card real effect: without `uic` the card's nodes start the
transient at their `.ic` voltages (the operating point is solved normally and
governs every node the card does not name). See "Body-level `.ic` cards and
the replicated deck (measured, ngspice-47)" below for the probe and for the
replicated-deck pattern that relies on it. ngspice does not warn about an
`.ic` on a node the circuit lacks, so a misspelled node is not detected by the
engine; check the corner's measurements.

**Analysis.** Requires a single `analysis` of kind `tran`; `op`, `ac`, other
kinds and `analysis_steps` are refused before anything runs.

**Reporting and identity.** Each corner report (and `--dry-run` unit) that has
a start state carries `initial_conditions`, the applied `{node: volts}` map;
other corners have no such field. Corner IDs and slugs are unchanged, the
selected maps are part of the `options.resume` fingerprint, and omitting the
option leaves decks, IDs and fingerprints byte-identical. Overlapping rules, a
rule matching no retained point, a bad node spelling or a non-finite value are
application errors (exit 1) before any run.

**Engines and workers.** `engine: "ngspice"` only (`xyce` is refused). The
selected maps travel in each `_explicit_points` entry to `remote`/`batch`
workers; the client compares each returned corner's `initial_conditions` with
what it dispatched and fails with
`error.code: "initial_conditions_unsupported_worker"` on any difference.

### Opting out: `options.save_mode` (issue #2732)

`options.save_mode` decides who owns the corner's saved vector set. It takes
exactly two values:

| Value       | Effect |
| ----------- | ------ |
| `"all"`     | The default (also what omitting the key means). The generated `save all` above is emitted under exactly the conditions and in exactly the position described above — a request that omits the key produces a byte-identical deck. |
| `"netlist"` | No generated `save all`, in either the real corner deck or the `options.fail_fast_probe` calibration deck. The included netlist's own `.save` cards (or ngspice's own default when it carries none) decide what is resident. |

Anything else — `null`, a boolean, an array, an unknown or differently-cased
string — is an application error (exit 1) before any corner, probe, remote
instance or batch job is launched. An explicit `save_mode` (either value) with
`engine: "xyce"` is refused the same way: the Xyce deck has no `.control`
block and no generated save card to control. Omitting it leaves Xyce requests
unchanged.

`"netlist"` is the opt-out for large transient decks where keeping every node
and branch resident is the cost you want to avoid. `klt sim` does **not**
parse, rewrite, infer or widen the netlist's `.save` selectors: under
`"netlist"`, **the caller owns the vector coverage** every `measurements[]`
entry (`spice` or `expr`) and every `options.waveforms` consumer needs. Those
are one saved set: without `options.waveform_vectors` the waveform artifact
carries every vector the `.meas` cards keep resident, so a deck with many
measurement-only vectors can push `waveform.raw` over
`options.waveform_max_bytes` and lose the whole waveform. List the vectors you
want as the waveform in `options.waveform_vectors` (below) to export only those. A
measurement that reads an excluded vector is not silently zero — it comes back
`value: null`, `status: "error"` with the usual `code: "measurement"`
diagnostic (and usually `code: "no_such_vector"` too), whose message names the
`"netlist"` mode and how to fix it; the corner and the run grade `error`, never
`pass`. The waveform artifact likewise contains only the retained vectors.
No speedup or memory figure is claimed here; measure it on your own circuit.

A complete request against a netlist body that keeps only `v(out)`:

```spice
* body.spice
Vin in 0 DC 1
R1 in out 1k
R2 out 0 1k
.save v(out)
```

```json
{
  "netlist": "body.spice",
  "analysis": {"kind": "tran", "args": "1u 10u"},
  "measurements": [
    {"name": "vout", "spice": ".meas tran vout FIND v(out) AT=5u",
     "unit": "V", "limits": {"min": 0.45, "max": 0.55}},
    {"name": "vout_pk", "expr": "vecmax(v(out))", "unit": "V"}
  ],
  "options": {"save_mode": "netlist", "waveforms": true}
}
```

Both measurements resolve and the waveform carries `time` and `v(out)` but
not `v(in)`; adding a measurement on `v(in)` would report it as an error.
Without `save_mode` (or with `"all"`), `v(in)` is retained as before.

The option is honored by `local`, `local-parallel`, `hosts > 1` local shards
and the fail-fast probe. For `remote`/`batch` it rides the forwarded request
document (single job and every shard alike) and is applied by the worker's
own `klt sim` — so **the worker image must include this implementation**. An
older worker that predates the field does not know it and keeps emitting
`save all`; worker-version compatibility diagnostics are tracked by
#2733/#2719. Under `resume`, a checkpoint written under one mode is never
reused for the other.

### Restricting the saved set: `options.save_vectors` (issue #3211)

`options.save_vectors` is a non-empty array of ngspice vector names (e.g.
`["v(out)", "i(vdd)"]`; no whitespace inside an entry, names are folded to
lower case). When set, the generated `save all` is replaced by a single
`save <vectors>` card, emitted in the same position and under the same
conditions, so a large transient keeps only the signals you named resident
(and in the rawfile/waveform artifact) without editing the netlist.

klt always adds every `v(x)`/`i(x)` (and derivative forms such as `vdb(x)`,
`vm(a,b)`) referenced by a declared measurement, so measurements stay
correct. Covered (issue #5559): the `measurements[].spice` and
`measurements[].expr` text, `crossings.signal`, `transition.signal`, `step_resolution.signal`,
the `settled` clock and `settled.mean.signal`/`settled.peak.signal`,
`cycle_mean.signal` and `cycle_mean.align`, `energy.voltage` plus the
implied `i(<energy.source>)`, `stress.a`/`stress.b` (bare node names, saved
as `v(<node>)`), `snm.x`/`snm.y1`/`snm.y2`, `eye.signal`,
`transfer.num`/`transfer.den`, and `tian` — its `tv`/`ti` selectors, or
`v(<series_injection.load_node>)` and `i(<series_injection.source>)` for a
series injection; the `analysis.passes` decks read the same `save` card. A
measurement that names a vector *bare* (`out` rather than `v(out)`) is not
detected — list it in `save_vectors` yourself. `save_vectors` and
`save_mode: "netlist"` are mutually exclusive (an application error: the
latter already suppresses the card the former rewrites), and
`engine: "xyce"` refuses it like `save_mode`. Omitting it leaves the deck
byte-identical. A changed `save_vectors` invalidates a `--resume`
checkpoint. It rides the forwarded request document to `remote`/`batch`
workers, so the worker image must include this implementation.

#### Measure a device current inside a subcircuit

To measure the current through a native ngspice resistor at one DC sweep
point, save its device parameter explicitly. In this circuit, the subcircuit
instance `Xload` contains resistor `Rleg`. ngspice names the resistor
`r.xload.rleg` (device type, instance, local name), and `[i]` selects its
current. The default `save all` omits this internal vector, so use the same
bare `@r.xload.rleg[i]` in `save_vectors` and the `FIND` operand.

Save the circuit as `body.spice`.

```spice
Vdrive in 0 0
Xload in 0 load
.subckt load p n
Rleg p n 1k
.ends load
```

Save this `request.json` beside it.

```json
{
  "netlist": "body.spice",
  "analysis": {"kind": "dc", "args": "Vdrive 0 1 0.1"},
  "options": {"save_vectors": ["@r.xload.rleg[i]"]},
  "measurements": [
    {"name": "ileg", "unit": "A", "spice": ".meas dc ileg FIND @r.xload.rleg[i] AT=0.6"}
  ]
}
```

Run `klt sim request.json --backend local --format json`. At 0.6 V the
1 kΩ resistor carries 0.0006 A, which the corner reports as a passing
`ileg` measurement.

#### PSP103 device currents inside a subcircuit

ngspice exposes an OSDI device under the `n.` prefix. Include each enclosing
subcircuit instance and the name of the actual device element inside the PDK
wrapper. For example, suppose `XDUT` contains `XM1`, which instantiates the
IHP SG13G2 `sg13_lv_nmos` wrapper. That wrapper declares an element named
`Nsg13_lv_nmos`. With the PSP103 model loaded, this request fragment measures
its drain current at the operating point.

```json
{
  "analysis": {"kind": "op", "args": ""},
  "options": {
    "osdi_preload": ["$PDK_ROOT/ihp-sg13g2/libs.tech/ngspice/osdi/psp103.osdi"],
    "save_vectors": ["@n.xdut.xm1.nsg13_lv_nmos[ids]"]
  },
  "measurements": [
    {"name": "itail", "unit": "A", "expr": "@n.xdut.xm1.nsg13_lv_nmos[ids]"}
  ]
}
```

To derive the inner name for a different wrapper, open its `.subckt` in the
PDK model library and find the device line beginning with `N`. In ngspice,
`show n.xdut.xm1.nsg13_lv_nmos` lists this instance's operating-point
parameters. PSP103 exposes `ids` and `ide`, and has no `id`. A request that
names `[id]` anyway errors the corner (exit 4) with the generic
`measurement '<name>' produced no value: its 'expr' (...) printed no
'<name> = <value>' line` diagnostic, not a message naming the missing vector —
so confirm an unfamiliar parameter name with `show` rather than reading that
diagnostic as a plumbing fault.

With a 1 µm × 0.13 µm NMOS at 27 °C, a 0.7 V gate and a 0.6 V drain,
ngspice 46 reported 44.56219 µA for both parameters and for the independent
drain supply measurement `-i(vdrain)`. On a DC sweep of that supply from
0.2 to 0.8 V in 0.1 V steps, `vecmax(@n.xdut.xm1.nsg13_lv_nmos[ids])`
reported 48.23553 µA. The SPICE measurement
`.meas dc itail FIND @n.xdut.xm1.nsg13_lv_nmos[ids] AT=0.6` returned
44.5622 µA. Include the instance vector in `save_vectors` for these DC
measurements as well.

### Complex AC vectors: `options.complex_vectors` (issue #3337)

`options.complex_vectors` is a non-empty array of single-ended `v(node)`
selectors (same grammar as `measurements[].transfer`). It needs
`analysis.kind: "ac"`; it is refused before launch for any other analysis, under
`options.save_mode: "netlist"`, and for `engine: "xyce"`. Each corner dumps the
declared vectors of its finished AC sweep, decodes them with phase intact, and
writes a sidecar `complex_vectors.json` beside its other artifacts:

```json
{"vectors": ["v(out)"], "points": 41, "frequency_hz": [10.0, "..."],
 "data": {"v(out)": {"real": ["..."], "imag": ["..."]}}}
```

The corner reports the sidecar under `artifacts.complex_vectors` and an
additive `complex_vectors: {"names": [...], "points": N}` summary; the arrays
are never inlined in the report. Declared vectors force `options.keep_artifacts`
on, since the sidecar is the result. A vector that is absent, truncated or has a
non-finite sample makes the corner `error` with a `code: "measurement"`
diagnostic that names it (`[complex_vector_missing]`,
`[complex_vector_raw_invalid]`, `[complex_vector_non_finite]`); then
`artifacts.complex_vectors` is `null`. With `options.save_vectors`, list the
declared vectors there yourself. Omitting the option leaves every request and
report byte-identical. On `remote`/`batch` the sidecar returns through the
ordinary artifact install (paths rewritten to the local artifacts directory),
and `complex_vectors` is a **mandatory** runner feature (minimum `0.7.1`). A
changed `complex_vectors` invalidates a `--resume` checkpoint.

### Two-port S-parameters: `analysis.kind: "twoport"` (issue #3338)

A first-class small-signal two-port acquisition: no `.control` block, no
sentinel `tran`/`.meas`, no log scraping. Declare two ports and a frequency
grid; `klt sim` compiles the two-excitation AC deck itself and reports
per-frequency complex S-parameters.

```json
{
  "netlist": "amp.spice",
  "analysis": {
    "kind": "twoport",
    "ports": [{"p": "in",  "n": "0", "z0": 50},
              {"p": "out", "n": "0", "z0": 50}],
    "freq": {"sweep": "dec", "points": 20, "start": 1e6, "stop": 1e9}
  }
}
```

| Field | Meaning |
|---|---|
| `ports` | Exactly two `{"p", "n", "z0"}` objects. `p` is the signal node (not ground), `n` the reference node (`"0"`/`"gnd"` or any node), `z0` the real positive reference impedance in ohms. Both ports must share one `z0` (Touchstone 1.1 has a single scalar reference impedance); differing values are rejected. |
| `freq` | `sweep` (`"lin"` or `"dec"`), `points` (positive integer; per decade for `dec`, total for `lin`), `start` (> 0 Hz) and `stop` (> `start`; a one-point `lin` sweep needs `stop == start`). |

Everything is validated before any engine launch: missing or extra ports,
non-numeric or non-positive `z0`, a port with `p == n` or `p` on ground, two
ports on one signal node, a bad grid, unknown keys, and `twoport` combined with
`analysis_steps` are all request errors. `measurements[]`, `options.waveforms`,
`--plot` and `engine: "xyce"` are refused for a two-port request (each corner
runs two AC excitations, so a single measurement or waveform would read only
one of them). Ngspice only.

**Deck.** For each port `k` the generated deck adds `Rkltp<k>` (value `z0`) in
series with `Vkltp<k>` (AC magnitude 0) between the port's `p` and `n` nodes.
The `.control` block then runs one `ac` per excitation (`alter Vkltp<k> ac = 1`,
the other source 0), each in a fresh plot, and dumps the port voltages
`V_j = v(p_j) - v(n_j)`. With a 1 V source behind `z0`, and the shared `z0`:

```
excite port k:   S_kk = 2 V_k - 1        S_jk = 2 V_j   (j != k)
```

The port terminations are part of the circuit at DC as well (a `z0` to the
`n` node through an AC-only source), so bias the netlist through or around
them. A port node that the netlist never uses is simply an open port: it is not
an error.

**Report.** Each corner gains an additive `twoport` object, and
`artifacts.twoport_s2p` names a Touchstone 1.1 `.s2p` sidecar (`# HZ S RI R
<z0>`, columns `freq S11 S21 S12 S22`, the same layout `klt mom --touchstone`
writes):

```json
"twoport": {
  "ports": [{"p": "in", "n": "0", "z0": 50.0}, {"p": "out", "n": "0", "z0": 50.0}],
  "z0_ohm": 50.0,
  "points": 41,
  "frequency_hz": [1000000.0, "..."],
  "s_parameters": {
    "s11": {"real": ["..."], "imag": ["..."]},
    "s21": {"real": ["..."], "imag": ["..."]},
    "s12": {"real": ["..."], "imag": ["..."]},
    "s22": {"real": ["..."], "imag": ["..."]}
  },
  "stability": {"k": ["..."], "delta_abs": ["..."], "mu": ["..."]}
}
```

`stability` is reduced from the S-matrix on every two-port corner (issue
#3339): Rollett `k = (1 - |S11|^2 - |S22|^2 + |Delta|^2) / (2 |S12 S21|)`,
`|Delta|` with `Delta = S11 S22 - S12 S21`, and Edwards-Sinsky
`mu = (1 - |S11|^2) / (|S22 - Delta conj(S11)| + |S12 S21|)`. Where
`|S12 S21| = 0` (unilateral) `k` is `null` (infinite), never NaN/Infinity.

#### Noise figure: `analysis.noise` (issue #3339)

```json
{"kind": "twoport", "ports": [...], "freq": {...},
 "noise": {"source_port": 1, "t0_k": 290}}
```

`source_port` (1 or 2) is **required**: that port's `Rkltp` (value `z0`) is
the source resistance `Rs` and the *other* port is the output. `t0_k`
(default 290, must be > 0) is the IEEE reference temperature. Unknown keys are
rejected; `noise` needs `kind: "twoport"` and engine `ngspice`. The deck runs
ngspice `noise` first (so its spectrum is the deck's `noise1`) on the same
`freq` grid, with `unset sqrnoise` -- **amplitude** spectra, V/sqrt(Hz), the
#3006 convention -- and marks the sink port's termination `noisy=0`, so only
the network's own noise raises the factor:

    F = inoise_spectrum^2 / (4 k t0_k Rs),    NF = 10 log10 F

`k` is ngspice's own Boltzmann constant (1.38064852e-23 J/K). The circuit runs
at its own corner temperature; `t0_k` is only the reference in the
denominator, so at a corner temperature `T` the result is `NF` at `t0_k = T`
plus `10 log10(T / t0_k)` (27 C = 300.15 K by default). The corner gains

```json
"noise": {"source_port": 1, "t0_k": 290.0, "noise_representation": "amplitude",
          "nf_db": ["..."]}
```

A missing noise rawfile or vector, a point-count mismatch or a non-finite /
non-positive sample is `error` (`[twoport_noise_missing]`,
`[twoport_noise_non_finite]`) with an empty `nf_db`, never `pass`. Accuracy:
a series 50 ohm resistor into a noiseless load (`R2 out 0 50 noisy=0`) gives
`F = 1 + R1/Rs = 2` (3.0103 dB) to better than 1e-6 dB at `t0_k` equal to the
corner temperature, and a matched resistive pad gives NF equal to its loss.
`noise` is a **mandatory** runner feature (`twoport_noise`, minimum `0.7.1`).

The `.s2p` is the result, so a two-port request forces `options.keep_artifacts`
on. A corner whose rawfile is missing, whose plot is not an AC analysis, whose
port voltage is absent or non-finite, or whose two excitations disagree on the
frequency axis is `error` with a `code: "measurement"` diagnostic
(`[twoport_missing]`, `[twoport_raw_invalid]`, `[twoport_non_finite]`,
`[twoport_axis_mismatch]`) and an empty `twoport` (zero points), never `pass`.
Accuracy: a series 100 ohm resistor between two 50 ohm ports reproduces
`S11 = R/(R+2 z0) = 0.5` and `S21 = 2 z0/(R+2 z0) = 0.5` to better than 1e-9;
the test suite also checks a shunt resistor and a series-R/shunt-C low-pass
against their closed forms (1e-6 absolute).

On `remote`/`batch` the `.s2p` returns through the ordinary artifact install
(paths rewritten to the local artifacts directory) and the S arrays ride the
returned report; `twoport` is a **mandatory** runner feature (minimum `0.7.1`).
Requests without `kind: "twoport"` are unchanged. Out of scope: Fmin,
Gamma_opt, Rn, a Touchstone noise-data section, `mu'`, mixed-mode and N > 2
ports.

### Waveform size guard: `options.waveform_max_bytes` (issue #3211)

Waveforms are written as an ASCII rawfile (`waveform.raw`) and then converted,
fully in memory, to `waveform.raw.json`. A long, finely-stepped transient can
produce a multi-gigabyte rawfile whose conversion is OOM-killed. When
`waveform.raw` is larger than `options.waveform_max_bytes` (a positive integer
byte count; default `1073741824`, 1 GiB; `null` disables the guard), the
conversion is skipped and the corner carries a `severity: "warning"`,
`code: "waveform_too_large"` diagnostic naming the size, the limit and the
remedies. The raw file stays at `artifacts.raw`, `artifacts.waveform` is
`null`, and every measurement is graded as usual — the warning does not change
`status`. Ways to shrink a waveform: `options.waveform_vectors` (exports a subset
without changing the run or the measurements), `options.save_vectors` (shrinks
the saved set too; not available under `save_mode: "netlist"`), or — changing
the run — a larger `tstep` / `tmax`, a shorter `tstop`. The diagnostic's own
hint lists only the remedies the request can use.
On a `noise` corner the guard applies to `waveform_spectrum.raw` as well, judged
separately from `waveform.raw` (the integrated plot is tiny, the spectrum is not):
an oversized spectrum leaves `artifacts.waveform_spectrum` `null` and the
integrated `artifacts.waveform` intact. Shrink it with a coarser noise sweep or by
dropping the `pts_per_summary` argument. Validated before any corner launches; honored by
every backend (remote/batch workers re-read it from the request document).

### Exporting a subset: `options.waveform_vectors` (issue #8317)

`options.waveform_vectors` is a non-empty array of ngspice vector names (e.g.
`["v(out)", "i(vdd)"]`; matched case-insensitively, duplicates dropped) that
selects what the waveform artifact carries. ngspice's `write` puts only those
vectors (plus the scale — `time`, `frequency`, …) into `waveform.raw`, so
`waveform.raw.json` holds exactly them and `options.waveform_max_bytes` is
judged on that subset. The **resident** set is untouched: `save all`,
`options.save_vectors` or the netlist's `.save` cards (`save_mode: "netlist"`)
still decide what the run keeps, and every measurement reads it as before —
`.meas` cards and `expr` in the engine, and the forms that read a rawfile
(`crossings`, `energy`, `cycle_mean`, …) from their own per-measurement
rawfile — so a measurement on an unexported vector gives the same value with
or without the option. It composes with both `save_mode` values,
`options.save_vectors` and `options.waveform_decimate`.

A device current the netlist saved with `.save @dev[param]` is accepted in
either spelling (issue #10026): the name `waveform.raw.json` gives it when
unfiltered — `i(@m.xdut.m1[id])` — or ngspice's own `@m.xdut.m1[id]`. Both
write the operand ngspice takes, `@m.xdut.m1[id]` (hierarchy, brackets and
leading `@` intact), and the waveform names it `i(@m.xdut.m1[id])`, so a
checker can copy its names straight from an unfiltered waveform into the
option.

It requires `options.waveforms: true` (or `--plot`) and `engine: "ngspice"`
(Xyce writes its rawfile itself); otherwise, and for a malformed list, it is
an application error before any corner runs. If the selected `write` produces
no `waveform.raw`, both `artifacts.raw` and `artifacts.waveform` are `null`.
The corner gets a `waveform_vectors_missing` warning if the ngspice log
reports an unavailable vector that matches a selector or contains
`no writable vector found` (issue #10026). The warning lists the matching
selectors when available and the whole selection otherwise. Measurements and
`status` are unaffected. Each corner whose deck applied a selection echoes
it as `waveform_vectors` (the normalized list). Absent, every deck is
byte-identical to a run without it.

Off-host workers re-read the option from the forwarded request. A worker older
than this client ignores it and exports every vector; the client notices the
missing per-corner echo and adds a `waveform_vectors_unsupported_worker`
warning to each such corner (measurements are unaffected).

### Waveform decimation: `options.waveform_decimate` (issue #5112)

`options.waveform_decimate` (a positive integer stride `k`; default absent =
every point) keeps every k-th point of `waveform.raw.json`, always including
the first and the last point, so long transients ship small artifacts without
dropping signals or re-simulating at a coarser step. Absent or `1` is
byte-identical to an undecimated run. `0`, negatives, booleans and non-integers
are a request error. The corner report carries `waveform_decimate: k`
whenever `artifacts.waveform` was written decimated, so a thinned artifact is
never mistaken for a full one. Only the JSON is thinned: the raw
`waveform.raw` file, measurements and `crossings` keep full resolution. (`--plot`
renders read the decimated JSON.) A stride larger than the point count keeps
just the first and last points. Compare with `options.save_vectors` and
`options.waveform_max_bytes` above. An off-host runner older than this client
ignores the option; the absent `waveform_decimate` field in its report shows it.

### `tran` timing arguments (`tstep tstop tstart tmax`)

`analysis.args` is passed to ngspice verbatim, so the full four-token form
`"args": "100p 4u 0 25p"` (`.tran tstep tstop tstart tmax`) is supported:
`tstart` delays data recording and `tmax` caps the internal timestep (a
smaller `tmax` makes the rawfile larger; a larger `tstep` makes it smaller).
There is no separate `analysis.tmax` field.

**What bounds the internal step.** ngspice's `.tran` card is `tstep tstop
tstart tmax`: `tstep` is the printing/suggested increment, and when `tmax` is
omitted ngspice derives its default from `tstep` and `tstop`, so the solver's
internal step (and therefore a self-timed oscillator's *measured period*)
depends on the chosen window. Set `tmax` explicitly (e.g. `"1n 5u 0 1n"`)
whenever a period or edge time is measured from a `crossings` or `.meas`.
*Not yet verified against the real engine:* the exact default `tmax` formula
and the reported 4.54e-7 s (100 ns step) vs 4.91e-7 s (2 ns step) period
spread on one cell (#4970).

### Per-corner analysis windows: `analysis_overrides` (issue #4970)

One `analysis.args` cannot serve a grid whose time scales span orders of
magnitude (e.g. a leakage-limited oscillator across process x supply x
temperature). `analysis_overrides` replaces `analysis.args` for the corner
points a rule matches:

```json
"analysis": {"kind": "tran", "args": "100n 50u 0 100n"},
"analysis_overrides": [
  {"match": {"temperature_c": 125}, "args": "1n 2u 0 1n"}
]
```

- `match` takes the same keys and equality semantics as an `options.nodeset`
  rule (`process`, `temperature_c`, `supply_v`, `params`; keys AND together;
  `{}` matches every point). Rules resolve once after corner expansion and
  `exclude`, before Monte Carlo cloning (samples inherit their base point's
  window).
- Two rules matching one point, a rule matching no retained point, an unknown
  key, an empty/non-string `args`, or a `{...}` brace in `args` (ngspice) are
  application errors (exit 1) naming `analysis_overrides[i]`, before any run.
  A point no rule matches uses `analysis.args` unchanged.
- Only `args` is replaced, never `kind`. Refused with `analysis_steps` and for
  requests with no scalar `analysis` (deck-list / `commands[]`).
- A corner whose window was overridden reports the additive field
  `analysis_args` (the effective args); corners on the base window omit it.
- Honored on every backend (the selected window travels with each point to
  fleet/remote/batch workers); a worker that does not echo it fails with
  `analysis_overrides_unsupported_worker`. A changed override invalidates a
  `--resume` checkpoint.
- Early-stop after N crossings is deliberately not offered: `stop when` is
  unreliable in ngspice batch mode (see "Simulated-time-reached on timeout is
  not available").

**Diagnosing a still-missing measurement.** When a `.meas`/rawfile signal
still comes back empty after this fix, ngspice's log gives the same `Error:
no such vector as <name>.` line (classified as `code: "no_such_vector"`,
alongside the generic `code: "measurement"`) whether the name is a genuine
typo/dead node or — pre-#2521, or on an `options.save_mode: "netlist"`
corner — a vector that exists but was excluded from the saved set. Verified
empirically against ngspice 46: there is no log-side signal that tells the
two apart, so `no_such_vector` names the *symptom* ("nothing resolved for
this name"), not the cause; treat it as "check the signal name against the
netlist body, including any `.save` card it carries" rather than a
self-diagnosing error.

## Unreached `.meas` targets (`measurements[].on_unreached`)

A `.meas ... FIND/WHEN/AT/TRIG/TARG` card whose target the completed analysis
never reaches (e.g. `WHEN i(vs)=1m` on a device that never carries 1 mA within
the swept range) is a *result*, but by default it grades exactly like a
solver failure: measurement `status: "error"`, a `code: "measurement"`
diagnostic (`measurement 'x' produced no value -- ngspice reported: out of
interval`), corner `status: "error"`, exit `4`.

Set `on_unreached: "null"` on a `spice` measurement to record that outcome as
data instead:

- the measurement is reported `status: "not_reached"`, `value: null`,
  `margin: null`, with an `info` diagnostic `code: "measurement_not_reached"`;
- it does not make the corner `error` and does not force exit `4`; the corner
  grades from its *other* measurements (`pass`/`fail`);
- its `limits` are **not evaluated** — no pass/fail is claimed. A declared
  bound lands in `coverage.skipped` with `reason: "not_reached"`, so a run whose
  only checks were unreached reports `not_checked`, and a mixed run
  `pass_partial`, never an unqualified `pass`;
- the per-measurement rollup `status` is `"not_reached"` only when every
  corner that reported it did; otherwise `error > inconclusive > fail > pass`
  as usual;
- the report gains a top-level `not_reached` integer: the number of corner ×
  measurement results graded `not_reached`, kept apart from `errored` (which
  counts corners). The key is **absent** unless some measurement declared
  `on_unreached`.

For a measurement inside an analysis step, batch and remote preflight check
the worker capability `step_on_unreached`. A published release through 0.9.2
predates it. For a 0.9.3 development image, the commit count alone cannot
establish support. The worker replays one completed step through its installed
grader, with a positive control and a missed target, before starting the solver.
Batch collection reports the observed capability. When the observation is
unavailable, it reports `unknown`. Use an image that includes the step policy.

The classification is deliberately narrow: it applies only when ngspice
logged the reason `out of interval` together with `failed!` for that card
**and** the corner carries no error-severity diagnostic (diverged solve,
timeout, …). The one exception is gmin/source-stepping narration
(`singular_matrix` / `nonconvergence`) in a log without ngspice's
`simulation(s) aborted` trailer: that is the noise ngspice prints on the way to
a completed solve, so it does not block the opt-in (issue #7906). Such a corner
grades the miss `not_reached` and downgrades the narration to `warning`, as for
any recovered corner — unless another measurement on the corner also returned
no value, which keeps the narration at `error`. A malformed card
(`Error: measure … : <other reason>`), a missing vector, or a failed solve
still grades `error` even with `on_unreached: "null"`. Without the field,
behavior and output are byte-identical to before.

`on_unreached` is rejected (exit `1`) on an `expr` or `crossings` measurement
and for any value other than `"error"`/`"null"`. It is not applied to the
Xyce engine (no ngspice `.meas` evidence to read).
`"measurement_not_reached"` is also accepted in `options.fail_on_diagnostic`.

### A `TRIG`/`TARG` result that cannot be a delay (measured, ngspice 47)

The classification above reads only a card that produced no value. A
`TRIG`/`TARG` card that pairs the wrong two crossings produces one, so it is
graded on that number like any other measurement: with no bounds it is
`status: "pass"` with no diagnostic, whatever `on_unreached` says
([#9170](https://github.com/2AMLogic/klayout-tools/issues/9170)). The deck
below needs no PDK and shows the two ways this happens. CLK rises through
VDD/2 at 5.05, 25.05 and 45.05 ns, and `q` at 7.70 and 28.10 ns:

```spice
* clk-to-q edge pairing
VVDD VDD 0 DC 3.3
V1 clk 0 PWL(0 0 5n 0 5.1n 3.3 15n 3.3 15.1n 0 25n 0 25.1n 3.3 35n 3.3 35.1n 0 45n 0 45.1n 3.3)
V2 q 0 PWL(0 0 7.5n 0 7.9n 3.3 20n 3.3 20.4n 0 27.9n 0 28.3n 3.3 40n 3.3 40.4n 0)
Bnclk nclk 0 V='v(clk)/v(VDD)'
Bnq nq 0 V='v(q)/v(VDD)'
.tran 0.02n 60n
.meas tran d1 trig v(nclk) val=0.5 rise=3 targ v(nq) val=0.5 rise=1
.meas tran w1 trig v(nclk) val=0.5 rise=1 targ v(nq) val=0.5 rise=1 from=6n to=14.9n
.meas tran pair trig v(nclk) val=0.5 rise=1 td=24n targ v(nq) val=0.5 rise=1 td=24n
.end
```

`ngspice -b` prints each result as `<name> = <value> targ= <t> trig= <t>`.
In ns:

| Card | Trigger | Target | Target minus trigger |
| --- | ---: | ---: | ---: |
| `d1` | 45.05 ns | 7.70 ns | −37.35 ns |
| `w1` (6–14.9 ns window) | 25.05 ns | 7.70 ns | −17.35 ns |
| `pair` (`td=24n` on both clauses) | 25.05 ns | 28.10 ns | +3.05 ns |

- **Each clause counts its own crossings from the start of the transient,
  by default.** In `d1`, `rise=3` takes the third CLK rise, 45.05 ns.
  `TARG ... rise=1` does not mean "the first target rise after that
  trigger": it is the first rise of `nq` since t = 0, 7.70 ns, which comes
  before the trigger. The result is 7.70 ns − 45.05 ns. A target that
  crossed once before its trigger turns every later reading negative. A
  target that crossed a different number of times per cycle selects the
  wrong edge and stays positive.
- **A trigger outside `FROM`/`TO` still yields a number.** `w1` ends with
  `from=6n to=14.9n`, a window that contains no CLK rise. ngspice 47 logs
  neither `failed!` nor `out of interval` for it: it pairs the in-window
  target, 7.70 ns, with the next CLK rise it finds, 25.05 ns, and returns
  −17.35 ns. `on_unreached` has no miss to classify, so the number is
  graded as it stands.

The report carries only the difference. Before a batch run, run the same
cards on one corner locally (`--backend local`) with
`options.keep_artifacts: true`, and read each card's `trig=` and `targ=`
timestamps in that corner's `artifacts.log`. Check that the trigger lies
inside the card's `FROM`/`TO` window when it has one, and that both
crossings belong to the cycle you meant to measure.

- **Select the cycle on both clauses.** To measure the second pulse, give
  `TRIG` and `TARG` the same `td=24n`, as `pair` does: each clause then
  starts counting at 24 ns, and the card pairs the 25.05 ns CLK rise with
  the 28.10 ns `q` rise. The delay is clause-specific: a `td=` on one
  clause alone shifts only that clause's count and pairs crossings from
  different pulses. See the placement table under
  [Several solves per corner](#trig-targ-clause-delays).
- **Bound the sign.** For a delay you expect to be nonnegative, declare
  `plausible_range: {"min": 0}` on the measurement. It grades `d1` and `w1`
  `inconclusive` with an `implausible_solution` warning, and `pair` `pass`.
  The bound sees the sign only: a positive interval can still pair the
  wrong edges. See
  [Plausibility bounds](#plausibility-bounds-optionsnode_voltage_bounds--measurementsplausible_range).

### Step-scoped cards (`analysis_steps[].measurements[].spice`)

A step-scoped `.meas` card gets the same opt-in
([#7072](https://github.com/2AMLogic/klayout-tools/issues/7072)). `klt sim`
evaluates the card as a `meas` control command right after that step's own
analysis, so ngspice prints both evidence lines *after* the step's
`klt_step_end` marker and before the next step's `klt_step_begin` — and the
classification is scoped to exactly that log region, matched under the
card's **local** name. Two steps may therefore reuse a local measurement
name: a miss confirmed in one step's region never classifies the other
step's card, and a sibling measurement in the same step is unaffected. The
graded result carries the qualified name (`edge.missing`) with its `step`
provenance field, `value: null`, `margin: null`, `status: "not_reached"`,
and the same `measurement_not_reached` info diagnostic, top-level count,
skipped-limit coverage and rollup semantics as the scalar form above —
including `pass_partial` for a run that mixes checked bounds with unreached
ones, and `not_checked` (exit `4`) when every requested bound was unreached.

For `FIND … WHEN`, ngspice can report a missed crossing before it looks up
the `FIND` operand. An opted-in card also requires evidence that the operand
was available on that step's plot when the card ran. A missing or unsaved
operand keeps the measurement at `error` and the CLI exits with `4`.

What stays an error on the step path, even with the opt-in:

- a step that failed or never ran (`step_failed`): its measurements keep
  `status: "error"`, and a value is never read from a step that produced no
  plot of its own;
- a derived measurement (or a later step's `${...}` sweep window) reading
  the unreached result: `derived_input_unavailable`, and the corner grades
  `error` while the source keeps `not_reached`;
- a `.meas` failure whose logged reason is anything other than
  `out of interval`, an engine echo without the matching `failed!` line (or
  vice versa), an error-severity engine diagnostic (diverged solve,
  timeout, …), or a request without the opt-in — each keeps today's
  `measurement` error and exit `4`.

## Measurements that are not `.meas` cards (`measurements[].expr`)

A `measurements[]` entry declares **exactly one** measurement form. `spice` and
`expr` are described here; every other form is documented in its own section
below; a section that says its form is refused beside every other measurement
form means exactly that (the form registry is `sim_forms.FORMS`, the single
source of the membership):

| Form    | What it is                                                          | Where it lands in the deck                    |
| ------- | ------------------------------------------------------------------- | --------------------------------------------- |
| `spice` | A verbatim top-level `.meas` card                                   | File scope, before the `.control` block       |
| `expr`  | A single-line ngspice **expression**, evaluated after the analysis  | Inside `klt sim`'s own `.control` block       |

Declaring both, or neither, is an application error (exit 1).

Under a scalar `analysis.kind: "op"`, a `spice` card is refused at request time
(exit 1): an operating point has no dc/ac/tran sweep for a `.meas` card to
search. Use `expr` (for example `v(out)`); no dummy `dc` sweep is needed for
operating-point figures. Other kind/card mismatches are not checked here.

### Why `expr` exists

A top-level `.meas` card is the only measurement shape ngspice's batch mode
accepts at file scope, and ngspice's `.MEASURE` implements no `op` analysis
type at all (see `measurements[]` in the request table, and the `.meas op`
rejection above). The "Netlist convention" section above also gives `klt sim`
sole ownership of the deck's single `.control` block — the caller cannot
inject one from either side. Together, those two facts meant that **a
quantity which is not a single `.meas` card's search had no expression in a
request whatsoever**
([#2533](https://github.com/2AMLogic/klayout-tools/issues/2533)):

- an **operating-point** quantity (`analysis.kind: "op"`) — no `.MEASURE OP`
  exists, so there was no card to write;
- a **reduction or combination** of saved vectors — peak-to-peak swing,
  a ratio of two nodes, a derived figure of merit — which needs arithmetic
  across a vector or across two `.meas`-shaped searches that no single card
  performs.

A block whose ratified spec rows are of either kind could not produce a `klt
sim` envelope covering its spec at all — and design-signoff tier-1 item 5
("full corner verification vs a ratified spec") accepts only a `sim` envelope
for an analog partition, so citing the `.meas`-expressible subset would have
graded the item `met` on evidence narrower than the spec it names. `expr`
closes that for any spec row derivable from a single corner's single solve;
see [`signoff.md`](signoff.md), and "Several solves per corner
(`analysis_steps[]`)" below for figures defined across more than one solve.

### What `klt sim` generates

For each `expr` entry, in **declared order**, inside the generated `.control`
block:

```
let <name> = <expr>
print <name>
```

Emitted **after** the analysis command (the expression reads the vectors the
analysis produced) and **after** the optional rawfile `write` — deliberately:
`let` adds its result to the current plot and `write` dumps every vector in
that plot, so evaluating earlier would silently add derived vectors to the
`options.waveforms` artifact. Declaring an `expr` never changes what the
rawfile/waveform artifact contains.

A `print`ed **scalar** lands in the log as `<name> = <value>` — the same shape
a successful `.meas` result uses — so it is harvested, unit-stamped, and
graded against `limits`/`plausible_range` exactly like a `.meas` measurement,
and it participates in `monte_carlo` statistics and `coverage` identically.
There is no separate response shape and no `schema_version` bump: an `expr`
measurement is an ordinary `corners[].measurements[]` entry.

Because the `let` lines are emitted in declaration order into one plot, a
later expression may reference an earlier one's name:

```json
"measurements": [
  { "name": "vmid",    "expr": "v(mid)",      "unit": "V"  },
  { "name": "vmid_mv", "expr": "vmid * 1e3",  "unit": "mV" }
]
```

### `expr` after a `tran` analysis: `analysis.linearize`

A transient analysis stores its waveform on the solver's adaptive timestep
grid, so a time-weighted sum (a Fourier coefficient, a cycle mean) over it is
biased by how densely the solver happened to step. Setting
`analysis.linearize: true` on a scalar `tran` analysis makes the generated
`.control` block run ngspice's `linearize` (resample onto a uniform grid) right
after the analysis, before the `expr` lets:

```json
"analysis": { "kind": "tran", "args": "5u 5m", "linearize": true },
"measurements": [
  { "name": "a1", "expr": "mean(v(out)*cos(2*pi*1k*time))*2", "unit": "V" }
]
```

The `linearize` line comes after the `options.waveforms` rawfile `write`, so
the written waveform is still the solver's own points. Without the field the
deck is byte-identical to before. `linearize` is refused (exit 1, naming the
field) on a non-`tran` analysis, inside `analysis_steps[]`, for a non-boolean
value, and with `engine: "xyce"`. The `batch` backend replays the same deck, so
it needs no extra support. There is no generic `let`/control-line passthrough:
express derived quantities as `expr` measurements. The one narrow exception is
`analysis.post_commands`, below.

### Transforms between the analysis and `expr`: `analysis.post_commands`

A waveform transform such as `fft` has to run *between* the transient and the
`expr` lets, because afterwards the current plot is the spectrum.
`analysis.post_commands` (a non-empty list of single-line strings) on a scalar
`tran` analysis emits those lines in order after the analysis line, after the
rawfile `write` and `linearize`, and before the `expr` lets. A two-tone bench:

```json
"analysis": {
  "kind": "tran", "args": "1u 2m",
  "post_commands": ["linearize v(a) v(b)", "fft v(a) v(b)"]
},
"measurements": [
  { "name": "fund_a", "expr": "mag(a[10])", "unit": "V" }
]
```

After `fft` the current plot is the spectrum, so `expr` measurements read
spectrum bins (`a`, `b` here). Bare `linearize` resamples all vectors. To
select vectors, give it a space-separated list such as `v(out) i(V1)`. Both
commands accept bare vector names, numeric nodes, branch currents such as
`v1#branch`, and device parameters such as `@m1[id]`. Names may contain
letters, digits, underscores, periods and colons.

`fft` requires at least one waveform expression. It also accepts differential
voltage (`v(a,b)`), numeric factors, arithmetic (`+ - * / ^ %`), grouping
parentheses and the functions `mag`, `abs`, `real`, `imag`, `db` and `ph`.
For example, `fft v(a) mag(v(a) - v(b))` transforms two waveforms. Invalid
arguments produce an indexed `analysis.post_commands[i]` error before the
deck is composed.

The following are also refused with exit 1: a non-list or empty value, a non-string entry, an entry
containing a newline or `;`, a first token outside the allowlist, a non-`tran`
analysis, use inside `analysis_steps[]`, `engine: "xyce"`, and any measurement
other than `expr`/`spice` (crossings, energy, eye, ... read the transient plot,
which `fft` replaces). Without the field the deck is byte-identical to before.
A request using it needs a batch runner at klt 0.9.3 or later; an older runner
is refused at submit rather than ignoring the field.

### `expr` after a `noise` analysis

ngspice leaves the *integrated* plot current after `noise` (`noise2`:
`onoise_total`, `inoise_total`); the spectra (`inoise_spectrum`,
`onoise_spectrum`) live in the first plot, `noise1`. For a single `noise`
analysis with at least one `expr` measurement, `klt sim` therefore emits
`let inoise_spectrum = noise1.inoise_spectrum` (and the same for
`onoise_spectrum`) before the `expr` lets. Both the totals and the spectra
resolve by **bare name** (e.g. `onoise_spectrum[10]`, `onoise_total`); the
`noise1.` prefix also still works. The aliases come after any rawfile `write`,
so `options.waveforms` output is unchanged, and decks for other analysis kinds
are byte-identical. With `options.waveforms` the spectrum plot is also dumped to
its own `waveform_spectrum.raw` (and reported as `artifacts.waveform_spectrum`);
that dump restores the current plot, so the `expr` lets below still see the
totals -- see "Noise spectrum: `artifacts.waveform_spectrum`".

Inside `analysis_steps`, `$curplot` after a `noise` step is likewise the
totals plot, so a step-scoped `expr` sees `onoise_total`/`inoise_total` (while
a step-scoped `measurements[].noise` entry evaluates over that step's captured
spectrum plot). A derived (top-level) or later-step `expr` reaches a `noise`
step's spectrum plot with the `<step>.spectrum.<vector>` reference, where
`<vector>` is `inoise_spectrum`, `onoise_spectrum`, or `frequency`:

```json
{ "name": "a_spot", "expr": "a.spectrum.onoise_spectrum[10]", "unit": "V/sqrt(Hz)" },
{ "name": "a_freq", "expr": "a.spectrum.frequency[10]",       "unit": "Hz" }
```

The spectrum plot name is captured per step (it is not a fixed `noise1`), so two
`noise` steps resolve to their own distinct plots and frequency grids. The
capture is emitted only for `noise` steps that a `.spectrum.` reference or a
step-scoped `measurements[].noise` entry reads, so every other deck is
byte-identical. `<step>.spectrum.<vector>` on a non-`noise` step, an unknown
vector, or a forward/unknown step fails validation naming the measurement and
step. If the `noise` step fails, its dependents are reported
`derived_input_unavailable` (alongside the step's `step_failed`), never a stale
value. A step-scoped measurement that is literally named `spectrum` is still
referenced as `<step>.spectrum`; only the three-part form is the qualifier.

### Noise units and `sqrnoise`

`measurements[].unit` is a caller-supplied label; klt never checks it against
the values. ngspice's `sqrnoise` option (from a `.spiceinit`, a worker image
default, or `options.ngspice_init`) squares every noise output vector, so the
same request can yield amplitude (V, A) or power (V², A²) numbers that both
grade `pass`. A `noise` corner whose rawfile was parsed carries
`noise_representation` (`"amplitude"` or `"power"`, see the report fields
table) so callers can check mechanically. To pin amplitude regardless of the
environment, set `options.ngspice_init: ["unset sqrnoise"]`.

### Noise spectrum: `artifacts.waveform_spectrum` (issue #7866)

`waveform.raw` / `waveform.raw.json` hold ngspice's *current* plot, and after a
`noise` analysis that is the integrated one (`Integrated Noise`:
`v(onoise_total)`, `v(inoise_total)`, one point). The per-frequency spectrum
(`Noise Spectral Density Curves`: `frequency`, `inoise_spectrum`,
`onoise_spectrum`, one point per swept frequency) is a different plot. A `noise`
corner run with `options.waveforms: true` **and** `options.keep_artifacts: true`
therefore also writes it, as a sibling file next to the main waveform:

| File | Plot | Reported as |
|---|---|---|
| `waveform.raw` / `waveform.raw.json` | `Integrated Noise` (unchanged) | `artifacts.raw` / `artifacts.waveform` |
| `waveform_spectrum.raw` / `waveform_spectrum.raw.json` | `Noise Spectral Density Curves` | `artifacts.waveform_spectrum` (the `.json` path) |

`waveform_spectrum.raw.json` has the same shape as `waveform.raw.json`
(`plotname`, `variables`, `points`) and honors `options.waveform_decimate`
(first and last point always kept) and `options.waveform_max_bytes`. Its
`points` count is the number of swept frequencies, i.e. the first
`No. of Data Rows` line in `ngspice.log`. With the trailing `pts_per_summary`
argument on `analysis.args` the plot also carries the per-contributor
`onoise_<device>_<generator>` vectors, and they are exported too.
`waveform.raw`, `waveform.raw.json` and `noise_representation` are byte-identical
to what the same request produced before this artifact existed.

```json
{ "analysis": {"kind": "noise", "args": "v(out) V1 dec 20 10 1e7"},
  "options": {"waveforms": true, "keep_artifacts": true} }
```

- **Presence.** `artifacts.waveform_spectrum` is present only on a `noise` corner
  whose rawfile was kept; it is absent for every other analysis kind and without
  `waveforms`/`keep_artifacts`. It is `null` when the spectrum was not
  produced -- over `options.waveform_max_bytes` (a `waveform_too_large` warning
  naming `waveform_spectrum.raw`), unparseable, or never written (an `unknown`
  warning). These are warnings only; `status` and the measurements are
  unaffected.
- **Precision.** ngspice's ASCII rawfile prints 16 significant digits
  (`1.287480723394335e-08`); the JSON carries exactly those values. That is the
  printed precision, not a bit-exact double (17 digits would be needed).
- **Decks.** The deck gains `set __klt_nzw_plot = $curplot` / `setplot noise1` /
  `write .../waveform_spectrum.raw` / `setplot $__klt_nzw_plot` right after the
  main `write` -- the plot is restored, so `expr`, `noise` and `noise.mechanism`
  measurements on the same request resolve as before. Decks for other analysis
  kinds, and for `noise` without `options.waveforms`, are byte-identical.
- **Batch.** The file is written into the corner directory on the job
  instance and comes home with the rest of `outputs/artifacts/`, so
  `artifacts.waveform_spectrum` points at a local copy (see "Post-processing
  waveforms from a batch run locally"). It is **not** a runner-gated request
  feature: the only request-visible trigger is `waveforms` on a `noise`
  analysis, and gating on that would also refuse batch requests that set it
  today and only need the integrated plot (`runner_version_check` defaults to
  `"enforce"`). A runner image that predates this feature therefore accepts the
  request and simply writes no spectrum -- check that
  `artifacts.waveform_spectrum` is a path (absent or `null` means there is none)
  and, when it is absent from a `noise` corner, compare
  `environment.remote.runner_klt_version` against a release that has the feature.

Not covered: choosing which plots or vectors to export, `noise` plots inside
`analysis_steps[]` (their plot names are per step), and Xyce.

### `expr` cannot read `.meas` results

The chaining rule above covers **`expr` -> `expr`** only. A `spice` entry's
`.meas` card is a file-scope card that ngspice evaluates itself; its scalar is
printed to the log but is **not** a vector the generated `let` can see. An
`expr` that names a `.meas` result grades the corner `error` with the
`measurement` diagnostic "printed no '<name> = <value>' line" (the engine log
shows `vector <name> is not available or has zero length`). This applies to
ordinary file-scope `.meas` cards; `analysis_steps[]` control-scope `meas`
has different semantics (see that section). Making `.meas` scalars visible to
`expr` is a separate contract change.

**Backends behave the same.** The deck is generated identically for
`--backend local` and `--backend batch`, so an `expr` over a `.meas` result
errors on both with the diagnostic above; `expr` -> `expr` chaining resolves on
both. A request that grades `PASS` locally but `ERROR` on every batch point
therefore is not explained by this rule — attach its request JSON to
[#4902](https://github.com/2AMLogic/klayout-tools/issues/4902). (Measured
locally on ngspice 46: `a`,`b` as `.meas` + `r = a/b` -> `r` errors; `a`,`b`,`r`
all `expr` -> `r` passes. No batch run was made from the dispatch host.)

```json
"measurements": [
  { "name": "ta", "spice": ".meas tran ta when v(o)=0.8 rise=3" },
  { "name": "tb", "spice": ".meas tran tb when v(o)=0.8 rise=11" },
  { "name": "t",  "expr": "(tb - ta)/8" }
]
```

The `t` entry above errors. Note that grading `tb - ta` instead does not help:
that is still an `expr` over two `.meas` results and fails the same way. The
working fix is a single **trig/targ** `.meas` card that measures the interval
directly, with the bounds scaled to match:

```json
"measurements": [
  { "name": "p8", "spice": ".meas tran p8 trig v(o) val=0.8 rise=3 targ v(o) val=0.8 rise=11", "unit": "s" }
]
```

`p8` is eight periods, so bound it at 8x the per-period limits (on ngspice-46
a 1 MHz sine gives `p8 = 8.00000e-06`). A constant offset or unit conversion
works the same way: rather than grading `180 + ph*180/pi` as an `expr`, grade
the raw `.meas` result `ph` against bounds converted back into its own unit
(radians). Other options are to derive the figure outside `klt sim` from the
reported raw measurements, or to compute it directly from vectors in `expr`
(a `vecmax()`/`mean()` reduction that does not reference any `.meas` result).

### A `spice` card cannot read another `.meas` result

The same limit applies **`spice` -> `spice`**. A card whose value field
(`at=`, `from=`, `to=`, `td=`, `val=`, ...) names another measurement's result:

```json
"measurements": [
  { "name": "t_flip", "spice": ".meas tran t_flip when v(dn)=0.5 rise=1 td=8u" },
  { "name": "vos",    "spice": ".meas tran vos find v(rmp) at=t_flip" }
]
```

fails inside ngspice with `Undefined parameter [t_flip]`, because a file-scope
`.meas` card resolves that right-hand side as a netlist `.param`. The whole
unit would then read `produced no value`. `klt sim` instead refuses the
request up front (exit 1, standard error envelope) naming the dependent card
and the measurement it references. Only an identifier directly after `=` that
equals another `measurements[]` name (case-insensitive) is flagged; `v(vout)`
or a card's own name are not. A real netlist `.param` that shares a
measurement name is refused as well. `expr` entries and `analysis_steps[]`
measurements are not scanned.

Workarounds: fold the pair into one self-contained card
(`.meas tran vos find v(rmp) when v(dn)=0.5 rise=1 td=8u`), measure an
interval with a single **trig/targ** card, or compute the figure with an
`expr` over saved vectors.

### `.meas` `WHEN` thresholds must be literal numbers

ngspice's `.meas ... when v(x)=<value>` accepts only a literal number (or a
`.param`-style parameter reference) on the right-hand side, not an arithmetic
expression. Verified on ngspice-46:

```
.meas tran good when v(o)=0.81        ; works
.meas tran bad  when v(o)=0.5*1.62    ; fails
```

The failing card logs `Error: measure  bad  when(WHEN) : Expressions like
0.5*1.62 are not supported.` and no value is printed. `klt sim` does not lint a
card's *right-hand side* (parameterized cards are valid there); instead, when
the log names the failing measurement, that error text is appended to its
`measurement` diagnostic (`measurement 'bad' produced no value -- ngspice
reported: Expressions like 0.5*1.62 are not supported.`), bounded in length and
available without `keep_artifacts`. An engine `.meas` error that cannot be
matched to a missing measurement is reported once as a corner-level
`measurement` diagnostic with severity `warning`; grading is unchanged. (An
arithmetic expression in a **signal** position is a different case: it is
decidable from the card text alone and is linted up front -- see the next
section.)

A `spice` `.meas ... when v(x)=<val>` card therefore cannot follow
`corners.supply_v`: write the literal for each corner's supply, or declare the
threshold as `measurements[].crossings` with a supply-relative `level`
(`{"frac_of": "vdd", "fraction": 0.5}`), which `klt sim` resolves per corner.

`FIND ... AT=` does not accept an arithmetic expression either. On ngspice-46,
`at=0.5*2.5u` fails with the misleading `find(AT) : out of interval`. Use a
literal time or a `.param` reference. This error follows the same
`Error: measure <name> ...` log format, so it is attached to the measurement's
diagnostic in the same way.

### Windowed transient expression reductions

Use `measurements[].windowed` to reduce an expression over a time interval
in an ngspice transient analysis. For example, this measures the minimum
combined supply current between 3 and 17 microseconds and grades it in amps.

```json
{
  "name": "isumpk",
  "unit": "A",
  "windowed": {"reduce": "min", "of": "i(vdd1)+i(vdd2)", "from": "3u", "to": "17u"},
  "limits": {"min": -0.002, "max": 0}
}
```

The supported reductions are `min`, `max`, `avg`, `rms`, and `pp`
(peak-to-peak). Both bounds are required. Use seconds or SPICE literals and
a start earlier than the end. Both bounds must fall within the transient analysis
interval, including its endpoints. The expression must fit on one line and cannot
contain quotes or braces. A windowed entry takes exactly one measurement form.
Use it with a scalar transient analysis. Xyce, `analysis_steps[]` and an
explicit save set (`options.save_mode: "netlist"` or `options.save_vectors`;
see below) refuse it.

The client expands this example to the card below before local execution or
batch submission. ngspice applies its inclusive FROM/TO window to the solver
grid. The reported last time point can differ by reduction. See the following
section for the corresponding `par()` syntax in a hand-written card.

```spice
.meas tran isumpk MIN par('i(vdd1)+i(vdd2)') FROM=3u TO=17u
```

A windowed entry needs the default saved set. ngspice lifts the `par('...')`
expression into a helper vector it names itself (`v(pa_00)`, numbered in deck
declaration order, so a `par()` card in the netlist body shifts the number),
and the card reads that vector. An explicit save set retains only the vectors
it names, and the request cannot state that name reliably, so the measurement
would error on every corner. `klt sim` refuses `options.save_mode: "netlist"`
or `options.save_vectors` beside a windowed entry at request time (exit 1,
`--dry-run` included) and names the measurement. Keep the default `save_mode`
(or `"all"`), or expose the expression as a named node in the netlist and
grade that node with a plain card, which works under an explicit save set.
Keep the entry's own reduction in that card (`MIN` below, for a `min`
entry): swapping in another one, such as `AVG` for a `max` entry, grades a
different quantity and can flip a verdict. The refusal message shows the card
with the entry's reduction filled in:

```spice
Bisum xisum 0 V = i(vdd1)+i(vdd2)
.save v(xisum)
```

```json
{"name": "isumpk", "unit": "A",
 "spice": ".meas tran isumpk MIN v(xisum) FROM=3u TO=17u"}
```

A hand-written `par('...')` card (following section) depends on the same
helper vector under an explicit save set, and `klt sim` does not lint it.

### An expression in a `.meas` signal position must be wrapped in `par('...')`

A `.meas` card's *signal* positions -- `WHEN`, `FIND`, `AVG`, `MAX`, `TRIG`,
`TARG` -- accept only a single vector reference: `v(node)`, `i(source)`, or a
bare vector name. An arithmetic expression over vectors fails **every**
corner with `Error: no such vector as v(a)-v(b).` (the quoted
`no such vector as 'v(a)-v(b)'` form on `AVG`/`TRIG`), while the failing
measurement itself can even read `status=pass value=0.0` -- a wrong zero, not
a loud failure.

The same quantity is expressible in the same card: wrap the expression in
`par('...')`. ngspice lifts the quoted expression into an internal helper
vector, so `rise=`/`fall=`/`cross=` qualifiers keep working:

```
.meas tran bad  when v(a)-v(b)=0.3                 ; fails every corner
.meas tran good when par('v(a)-v(b)')=0.3          ; works
.meas tran diff avg par('v(a)-v(b)') from=0 to=20u ; works
```

`klt sim` refuses the bare form at request time (exit 1, before any corner
runs -- `--dry-run` included), quoting the expression and the exact
`par('...')` rewrite of the card, and also naming
`measurements[].crossings` for the cases that form serves better: a whole
crossing *series*, or a supply-relative `level`
(`{"frac_of": "vdd", "fraction": 0.5}`) resolved per corner. Note a
`crossings` entry's `value` is the **count** of crossings, not a time (unless
`crossings.value_from` grades a period, frequency or pulse-width reduction
instead — see
"Threshold-crossing time series"); the times are on its `crossings.times[]`
array.

The suggested `par('...')` span always holds the author's *whole* local
expression, outer operators and enclosing calls included
(`2*abs(v(a)-v(b))` -> `par('2*abs(v(a)-v(b))')`), so the suggested card is
itself accepted by the lint. A two-node `v(a,b)` (or an inner `par('...')`
span) with an outer operator keeps its meaning by being parenthesised inside
the span: `2*v(a,b)` -> `par('2*(v(a)-v(b))')`, not `par('2*v(a)-v(b)')`,
which ngspice accepts but evaluates to a different number.

Inside `.control` scope -- `analysis_steps[].measurements[].spice` cards --
`par('...')` is **not** accepted (it is a file-scope `.meas` feature). There
the remedy is a helper vector: declare the expression as an *intermediate*
measurement before the card
(`{"name": "vdiff", "expr": "v(a)-v(b)", "intermediate": true}`; `klt sim`
emits it as a `let vdiff = v(a)-v(b)` control line, in declared order), then
reference the name -- `meas tran t when vdiff=0.3`. The request-time refusal
names that route for step-scoped cards.

Two shapes are worse than a failed measurement and must not be used:
`when 'v(a)-v(b)'=0.3` and `when {v(a)-v(b)}=0.3` each kill the whole deck
(`ERROR: fatal error in ngspice, exit(1)`).

### `FIND ... AT=` at a `dc` sweep's end point

ngspice interpolates `AT=` inside the swept axis. When the sweep step is not
exactly representable in binary, the last sample accumulates rounding error and
can land just short of the literal end point, so `AT=<hi>` fails with
`out of interval` even though the interior points resolve. Verified on
ngspice-46 through `klt sim` with `v(out)` on a 1k/1k divider:

```
dc args "V1 0 1 0.25"   AT=0 -> 0, AT=0.5 -> 0.25, AT=1 -> 0.5   ; works
dc args "V1 0 1 0.1"    AT=0 -> 0, AT=0.5 -> 0.25, AT=1 -> error  ; out of interval
```

The failing measurement carries ngspice's text (`measurement 'hi' produced no
value -- ngspice reported: out of interval`). `klt sim` does not rewrite the
card. Either pick a step that lands exactly on the end point (a power-of-two
fraction), or read the last sample from `options.waveforms` instead of using
`AT=`.

`klt sim` also lints this before you pay for a fleet round trip: a `.meas`
card with a **literal numeric** `AT=<x>` on a `dc` analysis whose sweep is given
as literal numbers gets a `measurement` diagnostic with severity `warning`
(also echoed on stderr, once per corner) when the sweep is a single point
(`start == stop`) or `x` lies outside `[start, stop]`. Parameterized or
expression `AT=` (`at=t_flip`, `at=0.5*2.5u`), non-literal sweep arguments and
non-`dc` analyses are not linted. The run still proceeds; results and exit code
are unchanged.

### Operating-point values via `spice` cards

For a runner without `expr`, read an operating-point quantity with a `spice`
`.meas dc` card. A **one-point** `dc` sweep (`dc args "V1 0 0 1"`) fails:
`measure <name> find(AT) : out of interval`, because `AT=` needs two samples
to interpolate between. Sweep a dummy source over **two points** and read at
the first one:

```
V1 in 0 1
Vdummy dmy 0 0
Rdmy dmy 0 1k
R1 in out 1k
R2 out 0 1k
dc args "Vdummy 0 1 1"
.meas dc vout_op find v(out) at=0
```

A source that nothing else uses is a harmless sweep axis, so every point
carries the same operating-point value. (The one-point failure is as
reported against ngspice-46 on the fleet; this recipe was not re-run
through `klt sim` when written.) Declare the card's name in lower
case (see above), and expect the error text on a one-point sweep to be
attached to the measurement's `measurement` diagnostic.

### The expression must reduce to a single real scalar

This is the one contract rule the tool cannot check up front. ngspice's
`print` renders a **multi-point** vector (or a complex `ac`/`sp` result) as an
indexed table rather than a `<name> = <value>` line, so nothing is harvested
and the measurement grades `status: "error"` with a `code: "measurement"`
diagnostic that names both causes. Reduce the expression yourself —
`vecmax()`, `vecmin()`, `mean()`, `db()`, `mag()`, `<expr>[0]` — rather than
relying on `print`:

```json
{ "name": "swing", "expr": "vecmax(v(out)) - vecmin(v(out))", "unit": "V" }
```

A `print`ed scalar uses ngspice's `numdgt` digit count; see "Measurement
output precision" above for widening it via `options.ngspice_init`.

### Functions `expr` does not have

ngspice's control language is smaller than SPICE `.meas` or numpy. These
are not available (verified on ngspice-42: `no function as sum with that
arity`); use the replacement:

| Not available | Use instead |
| --- | --- |
| `sum(x)` | `mean(x)*length(x)` |
| `sgn(x)` | a comparison: `(x gt 0)` is `1`/`0`; `(x gt 0) - (x lt 0)` is the sign |
| one-argument `max(x)` / `min(x)` | `vecmax(x)` / `vecmin(x)` (`max`/`min` take two arguments) |

Spell comparisons `gt` / `lt` (see the runner-skew note on `<` / `>`).

### Spread of three scalar measurements

On local ngspice, three earlier scalar `expr` measurements named `a`, `b`,
and `c` can feed another control-language expression:

```json
{"name": "spread", "expr": "max(max(a,b),c)-min(min(a,b),c)"}
```

When the inputs instead come from three preceding file-scope
`.meas tran ...` cards, keep the calculation in the same scope:

```json
{"name": "spread", "spice": ".meas tran spread param='max(max(a,b),c)-min(min(a,b),c)'"}
```

Both forms yielded 4 for inputs of 2, 5, and 1 on local ngspice.
The file-scope results are unavailable as sibling variables in the
control-language `expr` on this path.

### Counting edges with `expr`

There is no edge-count measurement in `expr`, but a signed first difference
of a thresholded signal gives one with index slices. `x[a,b]` selects samples
`a..b` inclusive, so `s[1,length(s)-1] - s[0,length(s)-2]` is `s[i+1]-s[i]`:
`+1` on a rising edge, `-1` on a falling edge, `0` elsewhere. Counting uses
`mean(...)*length(...)` in place of the missing `sum`. For `v(in)` thresholded
at 0.5 V (`s = (v(in) gt 0.5)`, `n = length(time)-1` steps):

```json
{ "name": "rises", "expr": "mean(((v(in) gt 0.5)[1,length(time)-1] - (v(in) gt 0.5)[0,length(time)-2]) gt 0.5)*(length(time)-1)" },
{ "name": "falls", "expr": "mean(((v(in) gt 0.5)[1,length(time)-1] - (v(in) gt 0.5)[0,length(time)-2]) lt -0.5)*(length(time)-1)" }
```

Wrap the step in `abs(...)` and drop the `gt`/`lt` for the total edge count.
Worked example: a `PULSE(0 1 0 1n 1n 5u 10u)` source over a `100u` transient
returns `rises = 10`, `falls = 10` and (with `abs`) `edges = 20`. The
recipe is exercised by `tests/test_sim_expr_edge_count.py`. The count is over
the saved time points, so the transient must resolve every edge (a `tstep`
or `.options` maximum step finer than the shortest pulse); where the edge
*times* are needed, use a `crossings` measurement instead.

Worked `op` example — the case that had no expression at all before:

```json
{
  "netlist": "divider.spice",
  "analysis": { "kind": "op", "args": "" },
  "measurements": [
    {
      "name": "vmid",
      "expr": "v(mid)",
      "unit": "V",
      "limits": { "min": 1.9, "max": 2.1 }
    }
  ]
}
```

### Constraints and interactions

- **Name rules are stricter than for a `spice` card.** An `expr` name is
  emitted as an ngspice vector name *and* read back out of the log, so it must
  match `[A-Za-z_][A-Za-z0-9_]*` — no dots, no leading digit. A `.meas`
  card's `name` is unaffected (it is never a `let` target), so an existing
  request using e.g. `stage1.vout` keeps working.
- **Case is preserved in the response, but folded for matching.** ngspice
  lower-cases the vector name it prints (`print Vmid` → `vmid = 2.0e+00`), so
  an `expr`'s value is harvested case-insensitively; the response entry still
  carries the caller's own spelling (`"name": "Vmid"`). A `.meas` card's name
  is folded the same way
  ([#2546](https://github.com/2AMLogic/klayout-tools/issues/2546)) — ngspice
  lower-cases that one in its report too, so an upper/mixed-case `spice` name
  now harvests exactly as a matching-case one always has.
  **Runners older than that fix** (the pinned 0.5.0 fleet image) match
  case-sensitively: a `.meas` named with upper-case letters (`ibus_B`,
  `d_P_3`) runs and ngspice prints `ibus_b = ...`, but the job reports
  `measurement ... produced no value` — while the same request graded locally
  by a current client returns the value. A client/runner skew therefore hides
  the failure until the job returns. Workaround: lower-case every
  measurement name when targeting `KLT_SIM_BACKEND=batch` on such a runner.
- **An `expr` name must be unique** across the whole `measurements[]` list
  (compared case-insensitively, per the previous bullet): a second `let
  <name>` overwrites the first, so both response entries would report the same
  value. Byte-identical duplicate names are refused for every measurement
  form ([#6289](https://github.com/2AMLogic/klayout-tools/issues/6289)):
  before that issue a request with two same-named `spice` cards failed
  outside the JSON error envelope with an unhandled `ValueError` (exit 1,
  traceback) instead of an application error.
- **Single line only.** The expression is spliced verbatim into one `let`
  line; an embedded newline would become a separate control command.
- **No bare `<` / `>`.** In ngspice's control language these are I/O
  redirection, not comparisons: `vecmax((v(a) < v(b))*v(a))` would redirect
  stdin/stdout, create stray files in the corner directory and report
  `produced no value`. `klt sim` rejects such an `expr` up front (application
  error, exit 1) before any ngspice launch. Spell comparisons `gt` / `lt` /
  `ge` / `le` / `eq` / `ne`: `vecmax((v(a) lt v(b))*v(a))`.
- **`corners.*` / `monte_carlo`**: nothing special. The `let`/`print` pair is
  regenerated in every corner's own deck, after that corner's `alter` cards
  and analysis, so the expression is evaluated against that corner's solve.
  Monte Carlo statistics (`monte_carlo.quantiles`, `k_sigma`, the `mean ±
  k*stddev` window) apply to an `expr` measurement's per-sample values with no
  extra declaration — the stats layer keys off `measurements[].name`, not the
  form it was declared in.
- **`engine: "xyce"` refuses `expr`** (application error, exit 1): `let` and
  `print` are ngspice control commands and the Xyce deck has no `.control`
  block (its analysis is a plain top-level dot card). Use `engine: "ngspice"`,
  or express the quantity as a `.meas` card. Refused by name rather than
  silently dropped — a corner that ran without its `expr` lines would report
  every such measurement as "produced no value", which reads as a circuit
  regression instead of an unsupported request field.
- **`remote`/`batch` backends** need no special handling: `expr` is deck text,
  not a host artifact, and the off-host worker generates the deck from the
  same request document.
- **One solve per `expr`, by default.** With the scalar `analysis`, `expr`
  reaches everything derivable from *one* corner's *one* solve. A figure
  defined across several solves in the same corner (a line/load regulation,
  a `d(out)/d(in)` sensitivity, a ratio of two DC solves) uses
  `analysis_steps[]` instead — see "Several solves per corner" below. A
  figure defined across *corners* or Monte Carlo draws is still out of
  scope.
- **`--op-lint`** scans a measurement's `v(...)` references from `expr` as
  well as from `spice`, so an operating-point measurement naming a node the
  netlist does not define is still a named finding rather than a silent 0 V
  (see "Operating-point lint" below).

## Noise-spectrum measurements (`measurements[].noise`)

Issue [#2938](https://github.com/2AMLogic/klayout-tools/issues/2938).
ngspice's `.meas` has no `noise` analysis type, so a number out of
`analysis.kind: "noise"` used to need an `expr` with a hard-coded `noise1.`
prefix and hand-rolled index/trapezoid arithmetic. A `noise` entry states the
quantity instead; `klt sim` evaluates it against the spectrum:

```json
"measurements": [
  { "name": "vn_1k",  "noise": { "quantity": "inoise", "at_hz": 1e3 },            "unit": "V/rtHz" },
  { "name": "vn_band", "noise": { "quantity": "onoise", "band_hz": [100, 1e5] }, "unit": "V" }
]
```

| Key | Meaning |
| --- | ------- |
| `quantity` | `"inoise"` (input-referred) or `"onoise"` (output-referred). Required. |
| `at_hz` | Spot density (per √Hz) at that frequency, interpolated between the two bracketing spectrum points -- in log-frequency for a `dec`/`oct` sweep, linearly for `lin`; exact on a grid point. |
| `band_hz` | `[lo, hi]`: total rms over the band, `sqrt(∫ density² df)`, trapezoidal on the swept grid with the band edges interpolated in the squared density. |
| `mechanism` | Optional. `"thermal"` or `"flicker"`: narrow the value to that share of the total rather than the whole spectrum. See "Per-mechanism shares" below. |
| `top_n` | Optional. A positive integer: also return the `top_n` largest noise contributors by name, in an additive `noise.contributors` member. `value` is unchanged. See "Largest contributors" below. |

Exactly one of `at_hz` / `band_hz`. The `noise1.` plot prefix is internal; it
is never part of a request. The value is an ordinary
`corners[].measurements[]` entry (`limits`, `plausible_range`, `unit` work as
for any measurement), and the entry is lowered to `let`/`print` lines in the
generated `.control` block -- the same seam as `expr`. Inside
`analysis_steps[]`, a step whose `analysis.kind` is `"noise"` may declare total
`noise` entries (`at_hz` or `band_hz`, without `mechanism`/`top_n`); each
evaluates over that step's captured spectrum plot, reports as `<step>.<name>`,
and can be read by later steps and top-level derived expressions while
`inoise_total`/`onoise_total` expressions in the same step still read the
integrated plot.

On a reasonably dense grid the band value agrees with ngspice's own
`onoise_total`/`inoise_total` from a band-limited re-run to well under 1e-3
relative (regression-tested). A sparse grid is a trapezoid approximation of
a smooth spectrum; densify the sweep (`dec 50`) rather than trusting a coarse
one.

Refused up front (exit 1, message names the entry): `noise` together with
another form; `band_hz` with `lo >= hi`; a frequency outside the swept range
of `analysis.args`; `noise` under a non-`noise` analysis or step; a top-level
`noise` entry on an `analysis_steps` request; `noise.mechanism` or
`noise.top_n` inside `analysis_steps`; `engine: "xyce"` (like `expr`, it needs
ngspice's control block). The measurement name must match
`[A-Za-z_][A-Za-z0-9_]*`.

### Per-mechanism shares (`noise.mechanism`)

Issue [#5553](https://github.com/2AMLogic/klayout-tools/issues/5553). The
value above is a *total*: thermal plus flicker plus gate-leakage/shot noise
lumped together, so a spec that budgets a thermal share separately cannot be
graded against it. An optional `mechanism` key narrows the value to one
share, aggregated by `klt` over every device in the flattened netlist -- no
instance names in the request:

```json
"measurements": [
  { "name": "thermal_rms", "noise": { "quantity": "onoise", "band_hz": [1, 1e5], "mechanism": "thermal" }, "unit": "V" },
  { "name": "flicker_rms", "noise": { "quantity": "onoise", "band_hz": [1, 1e5], "mechanism": "flicker" }, "unit": "V" }
]
```

| Value | What it sums |
| ----- | ------------ |
| `"thermal"` | Johnson/channel thermal generators: MOSFET `id`, `rd`, `rs`, `rg`, `rb*`; resistor `thermal`; diode `rs`, `rsw`; BJT `rb`, `rc`, `re`. |
| `"flicker"` | Any generator whose suffix begins `1overf` (including a diode's sidewall `1overfsw`). |

`mechanism` combines with either `at_hz` or `band_hz`, with the same
interpolation and integration rules the total form uses, so the shares and the
total are directly comparable. The value is the **power sum** of that
mechanism's leaf generators (`sqrt(Σ aᵢ²)`) -- noise amplitudes add in power,
never linearly -- so `thermal² + flicker²` reproduces the total up to whatever
power is unclassified.

**`analysis.args` must end with a `pts_per_summary` argument**
(`"v(out) V1 dec 20 10 1e7 1"` -- the trailing `1`). Without it ngspice emits
only the total spectrum and no per-device decomposition exists at all. A
`mechanism` measurement without it is refused up front (exit 1, message names
the entry and the corrected `args`) rather than returning a null value. The
argument is deliberately **not** injected: it also multiplies the vector count
by the device count, which is the caller's cost to accept.

**Completeness is asserted, not assumed.** A generator family the table above
does not know is *unclassified*: it belongs to neither mechanism. Gate leakage
(`igb`/`igd`/`igs`) and junction currents (diode `id`/`idsw`, BJT `ib`/`ic`)
are shot noise and stay unclassified on purpose. On every corner carrying a
`mechanism` measurement, `klt` also reduces *all* leaves and the plot's own
`onoise_spectrum` over the same frequency or band. If they disagree by more
than `1e-3` relative, or any unclassified generator carries power, the corner
gets a `warning` diagnostic with `code: "noise_mechanism_incomplete"` naming
the unclassified suffixes and stating the residual. The value is still
reported -- it is a sound *lower bound* on that mechanism -- so an incomplete
decomposition can never pass silently into an evidence record.

The same evidence rides an additive `noise` object on that
`corners[].measurements[]` entry (present on every `mechanism` entry; a
`top_n` request adds a `contributors` member to it, and puts a `noise` object
holding only `contributors` on a total entry -- see "Largest contributors"):

```json
{ "name": "thermal_rms", "value": 3.09e-05, "status": "pass",
  "noise": { "mechanism": "thermal", "total": 3.178e-04, "unclassified": 0.0,
             "residual_relative": 0.0, "unclassified_suffixes": [] } }
```

Verified on ngspice 47 against sky130 (`sky130_fd_pr__nfet_01v8`, BSIM4,
reached through its PDK subcircuit): `thermal² + flicker²` matches the total
form's band value to 5e-8 relative, with a zero residual and no unclassified
power.

Refused up front, naming the entry: an unknown `mechanism` value;
`mechanism` with `quantity: "inoise"` (ngspice emits no per-contributor
input-referred spectra, so an input-referred share cannot be separated out --
measure it output-referred and divide by the gain); `analysis.args` without
`pts_per_summary`. Everything the total form refuses applies unchanged.

**How it is computed.** Unlike the total form, a `mechanism` entry is *not*
lowered to `let` lines: the contributor vector names are hierarchical
flattened instance paths unknown until the run, and `expr` has no vector glob.
Instead the corner's deck dumps ngspice's spectra plot to a rawfile beside its
other artifacts and `klt` reduces it in Python inside the corner run, so only
the scalar leaves the corner. This reduction needs no artifact retention
(`options.keep_artifacts: false`), removing that structural constraint on
`batch`/`remote`. End-to-end batch verification remains tracked in
[#6470](https://github.com/2AMLogic/klayout-tools/issues/6470). A request with
no `mechanism` (or `top_n`) entry emits a byte-identical deck and an
unchanged report.

### Largest contributors (`noise.top_n`)

Issue [#5558](https://github.com/2AMLogic/klayout-tools/issues/5558). A
`mechanism` share says the block is flicker-limited; a sizing decision needs
the device. An optional `top_n` -- a positive integer, on either form and on
either `at_hz` or `band_hz` -- returns the `top_n` largest noise generators by
name:

```json
"measurements": [
  { "name": "vn_band", "noise": { "quantity": "onoise", "band_hz": [100, 1e6], "top_n": 3 }, "unit": "V" }
]
```

End-to-end verification of `top_n` on the `batch` backend is pending and
remains tracked in
[#6470](https://github.com/2AMLogic/klayout-tools/issues/6470), the same item
as for `mechanism`.

`value`, `status`, `margin` and grading are **exactly** what the same entry
returns without `top_n` (with or without `mechanism`): the list is an
additive sibling and never changes what the entry means, so `limits`, Monte
Carlo statistics and `klt yield` are unaffected. The response gains one member,
`noise.contributors` -- shown here for an entry without `mechanism`, where
`noise` holds nothing else:

```json
{ "name": "vn_band", "value": 1.05258e-04, "unit": "V", "status": "pass", "margin": null,
  "noise": { "contributors": [
    { "name": "m1_1overf",     "value": 1.0340e-04, "mechanism": "flicker" },
    { "name": "m1_id",         "value": 1.4866e-05, "mechanism": "thermal" },
    { "name": "rload_thermal", "value": 1.2874e-05, "mechanism": "thermal" }
  ] } }
```

On a `mechanism` entry the list joins the `noise` object described above
(`mechanism`, `total`, `unclassified`, `residual_relative`,
`unclassified_suffixes`), which is otherwise unchanged; a `mechanism` entry
without `top_n` is byte-identical to before.

| Field | Meaning |
| ----- | ------- |
| `name` | The leaf's ngspice vector name without its leading `onoise` and the one separator after it -- the flattened instance path plus generator, e.g. `m1_1overf`, `m.x1.mi_1overf`. Report output only; never parsed, split or normalised, and never accepted as request input. |
| `value` | That generator's own density at `at_hz`, or rms over `band_hz`, computed exactly as the entry's `value` is and in the same unit. Amplitudes add in **power**: `sqrt(Σ value²)` over every contributor reproduces `value` (to within floating-point error for `band_hz` and for an `at_hz` on a grid point; to well under 1e-3 relative between grid points, where each generator is interpolated on its own). |
| `mechanism` | `"thermal"`, `"flicker"`, or `null` for a generator the suffix table does not classify (gate leakage, junction shot noise). |

- **Leaves, not device totals.** A device's total vector would hide which of
  its generators dominates, so only individual generators are ranked.
- **Order.** Largest `value` first; ties break by `name` ascending, so the
  order never depends on rawfile order. Fewer generators than `top_n` returns
  them all -- not an error.
- **Same-named columns are separate contributors.** A rawfile may carry two
  columns under one vector name (PSP103's OSDI model emits them); each is
  reported under the same `name` with its own value, so the powers still close
  to the total.
- **Zero-power generators are omitted.** sky130's `igb`/`igd`/`igs` are
  emitted for every MOSFET and are identically zero at ordinary biases; a
  generator whose reduced value is exactly `0.0` never pads the list.
- **With `mechanism`**, only that mechanism's generators are ranked; without
  it, all of them are, unclassified ones included (`mechanism: null`).
- **No fraction or count fields.** A share is `value` over the entry's
  `value` (or `noise.total`); derive it.

The two refusals `mechanism` has apply to `top_n` as well, naming the entry:
`quantity: "inoise"` (no per-contributor input-referred spectra exist), and
`analysis.args` without the trailing `pts_per_summary` argument. A `top_n`
that is not a positive integer (`0`, `-1`, `1.5`, `true`, `"3"`) is refused at
validation. A total entry's `value` still comes from the total form's
`let`/`print` path -- `top_n` only adds the rawfile dump and its reduction.

If the spectra rawfile is missing or unreadable, a **total** entry keeps its
`value` and `status`, omits `noise.contributors`, and the corner gains a
`warning` diagnostic (`code: "measurement"`) whose message leads with
`[noise_mechanism_rawfile_missing]` / `[noise_mechanism_unreadable]` -- never
`status: "error"`, because the total was fine. A `mechanism` entry keeps its
existing error behaviour.

Limits: `analysis_steps[]`, `engine: "xyce"` and input-referred (`inoise`)
contributors are not supported, for the reasons `mechanism` is not; there are
no limits or grading on an individual contributor.

### Runner version

Noise measurements are evaluated by `klt sim` itself, on whichever host runs
the corner. A `remote`/`batch` runner executing a `mechanism` entry must carry
a `klt` release that includes `noise.mechanism`. As of 2026-11-18, no released
version includes it (the latest release, v0.9.2, lacks it). A runner lacking
`noise.mechanism` cannot execute mechanism benches; there is no `.meas`-card
form that older runners could accept. The batch version-skew check rejects a
known runner/client version mismatch with `batch_runner_version_mismatch`
under `batch.runner_version_check: "enforce"` (see "Runner/client `klt`
version skew"); passing that check does not establish mechanism support.

## Measurement limits

Both bounds include equality by default. Use `"limits": {"max": 0.9,
"exclusive_max": true}` to require a value below 0.9. Use `exclusive_min`
to require a value above the lower bound. Each flag takes a boolean and
applies independently to its numeric or supply-relative bound. Equality at
a strict bound fails with zero margin. Coverage counts each applied bound
once. These flags use the same spelling as `klt yield`.

**Runner version.** Setting either flag to `true` requires the mandatory batch
runner feature `exclusive_bounds` (first release segment `0.9.3`). A known
older runner would accept equality, so the batch client refuses the request
before launch even under `runner_version_check: "warn"`. A missing or false
flag keeps the inclusive default and does not require this feature.

### Supply-relative measurement limits

Either `measurements[].limits.min` or `.max` can be a number or a fraction
of a named supply. For example, `"limits": {"min": {"frac_of": "vdd",
"fraction": 0.9}, "max": 2}` grades a measurement against a floor of
1.458 V at 1.62 V supply and 1.782 V at 1.98 V supply, with a 2 V ceiling
in both cases. Every selected corner must define the rail. The fraction must
be finite and nonnegative. A pooled Monte Carlo sigma window requires a
common numeric bound, so declaring `k_sigma` for the measurement or run
with a supply-relative bound is refused before the sweep.

For affected measurements, `corners[].measurements[].limits_resolved` gives
the numeric bounds used for that corner. Aggregate `measurements[].limits`
retains the request declaration. Off-host jobs require a runner that supports
supply-relative limits. Older runners cannot grade an object-valued bound.

### Continuous swept parameters: `klt sim` is sampling-only

Issue [#10125](https://github.com/2AMLogic/klayout-tools/issues/10125). For
qualification over continuous corner or step parameters (a voltage, a
temperature), `klt sim` is sampling-only. A swept `.meas` is reported at the
sampled corner and step points and their Monte Carlo samples, with no
interpolation across those axes. No request field and no report field returns
an interval enclosure of a `.meas` over a parameter rectangle, a Lipschitz or
`|dy/dx|` bound with a validity range, or a validated numerical error allowance.

Within a single solve, reductions such as `crossings` and `.meas` cards using
`AT=` or `WHEN` can linearly interpolate between the engine's own points.
These estimates assume a linear response between the bracketing samples and
provide no enclosure or bound on an unseen excursion between them. The
[`measurements[].search`](#bisection--threshold-search-measurementssearch)
form adaptively bisects a source or `.param` to a `tol` bracket, reporting
`lo`, `hi` and `converged`. Locating a unique threshold assumes that the
predicate is monotone, which `klt sim` does not verify. The bracket supplies
no enclosure of the response over the parameter span.

- **A "holds throughout the span" claim cannot be derived from `klt sim`
  output alone.** Every sampled vertex passing, the largest observed secant,
  a smooth plot or a passing midpoint does not bound an unseen interior peak:
  between two adjacent samples the measurement can leave its limit however
  fine the grid. A qualification plan that must hold over a continuous range
  sources the enclosure — a bound on how far the measurement can move between
  adjacent samples — from another tool, before the campaign runs, instead of
  discovering the gap after the measurement budget is spent.
- **[`measurements[].slope_band`](#local-slope-band-run-measurementsslope_band)
  is not that enclosure.** It differentiates the solver's DC sweep by central
  finite differences (one-sided at the endpoints) and takes the outermost
  in-band **sample points** as the run's edges, with no edge interpolation.
  The span it reports is a statement about the sampled grid: it neither
  certifies the continuous in-band region between adjacent samples nor bounds
  an interior slope excursion that no sample landed on.
- **Tolerance refinement is empirical evidence, not an error bound.**
  [`corners.options`](#corner-axes) sweeps an explicitly requested tolerance
  ladder (including `reltol` and `abstol`) as a corner axis and echoes the
  swept options on each corner; the separately invoked
  [`--regrade`](#tightened-re-run-of-check-failing-points---regrade-issue-6778)
  re-runs the selected check-failing units at the declared
  `options.tightened_rerun` settings and records the effective settings and
  both attempts. A difference between two such observations shows how far
  that measurement moved under that one refinement. It is not a validated
  bound on a measurement's numerical error, which remains unavailable here.
  Print precision is a separate matter again: `measureprec` / `numdgt` change
  only the digits ngspice prints, never solver accuracy — see
  [Measurement output precision](#measurement-output-precision-measureprec--numdgt).

## Optional measurements (`measurements[].optional`)

By default a `spice`/`expr` measurement that produces no value grades its
corner `error` (exit 4). That is right when the figure should always exist,
and wrong when its absence is itself the answer -- for example an
edge-triggered `.meas` (`TRIG/TARG`, `WHEN ... RISE=n`) on an oscillator copy
biased below start-up, which legitimately has no edges at that corner.

`"optional": true` (boolean, default `false`) declares that a value-less
result is *data, not a failure*:

```json
{ "name": "t_rise_copy2", "spice": ".meas tran t_rise_copy2 trig v(a2) val=0.5 rise=1 targ v(a2) val=0.5 rise=2", "optional": true, "unit": "s" }
```

When an optional measurement yields no value it is reported as

- `value: null`, `margin: null`, **`status: "absent"`**, and
- an `info`-severity diagnostic `code: "measurement_absent"`,

and it does **not** make the corner `error`, `fail` or `inconclusive`; the top-level `errored` count and the exit code are unchanged by it. `limits` and
`plausible_range` are not evaluated for an absent value (no pass/fail claim is
made either way). Every request that omits `optional` (or sets it `false`) is
byte-identical to before. A non-boolean `optional` is an application error
(exit 1).

**What stays an error.** `optional` only covers "the figure does not exist
here". A `.meas` card that ngspice rejects (any `Error: measure ... : <reason>`
other than `out of interval`, e.g. a malformed `WHEN` expression) still grades
`error`, as does a simulation that failed, and any *non-optional* measurement in
the same request that has no value still grades its corner `error`.
`out of interval` is ngspice's reason when a `WHEN`/`TRIG`/`TARG` crossing is
never found in the analysis interval (verified on ngspice 46).

Without either opt-in the measurement still grades `error` (code, severity and
statuses unchanged), but when the reason is `out of interval` its `measurement`
diagnostic message ends with a note that the analysis completed, the target was
never reached inside the window (not a simulator failure), and names
`on_unreached: "null"` / `optional: true`. Such a miss never carries an
`ngspice_fatal` diagnostic: that code is reserved for deck aborts (`Error on
line N`, `Simulation interrupted due to error`, `fatal error in ngspice`).

**Aggregation.**

- Rollup (`measurements[]`): a measurement `absent` at some corners and `pass`
  at others rolls up `pass`; `absent` at every corner rolls up `absent`.
  `worst_case` skips absent entries (it is `null` when all are absent).
- Monte Carlo: absent samples are excluded from every statistic and counted in
  a separate `absent` field of the statistics block -- present only for a
  measurement declared `optional` -- so `n + errored + inconclusive + absent`
  is the sample total and `errored` keeps meaning "the simulation failed".
- Coverage: an absent value is not an observation; a run in which *every*
  declared check is absent has nothing checked and reports `not_checked`
  (exit 4), never a vacuous `pass`.
- `klt yield` reading a Monte Carlo report counts a `null` sample as errored,
  so absent samples count there as errored; it does not yet distinguish them.

**Scope.** Supported on `spice` and `expr` measurements of the scalar
`analysis`. `optional: true` on a `crossings` entry (a missing series is a read
failure; zero crossings is already a count of `0`) or inside
`analysis_steps[]` (step failures and unavailable derived inputs must stay
errors) is refused with an application error rather than ignored.

**Backends.** The flag travels in the request document, so `remote` and `batch`
runs honour it. A runner older than the client may not know `optional` and would
grade the corner `error`; the batch backend's runner/client version check
(`request.batch.runner_version_check`, see "Runner/client `klt` version skew")
catches a known skew before launch, but `klt` does not separately detect whether
a given older runner understands `optional`. A `remote` host's `klt` version is
not checked.

## Threshold-crossing time series (`measurements[].crossings`)

Issue [#2868](https://github.com/2AMLogic/klayout-tools/issues/2868). A
cycle-by-cycle reduction (period, jitter, phase drift between oscillators,
lock/slip detection) needs the **sequence** of times a signal crosses a
level. With `spice`/`expr` that takes one `.meas ... WHEN v(x)=<thr>
RISE=<k>` card per edge — 160 cards for 4 signals x 40 edges — and the number
of observable cycles is frozen when the request is written. One `crossings`
declaration returns the whole ordered list instead:

```json
{
  "name": "t_ro1",
  "crossings": {
    "signal": "v(ro1)",
    "level": 0.9,
    "edge": "rise",
    "from": "10n",
    "max": 200
  }
}
```

| Key      | Required | Meaning |
| -------- | -------- | ------- |
| `signal` | yes      | One-line ngspice vector expression (`"v(ro1)"`, `"v(outp) - v(outn)"`, `"i(vdd)"`), evaluated against the transient's saved vectors. |
| `level`  | yes      | Finite number, in the signal's own unit — or a supply-relative `{"frac_of": "<supply_v key>", "fraction": 0.5}` (issue #3918, see below) — or a sampled-offset `{"sample_at": "50n", "offset": -0.9}` (issue #4813, see below). |
| `edge`   | no       | `"rise"` (default), `"fall"`, or `"either"`. |
| `from`/`to` | no    | Window, inclusive, in seconds: a number or a SPICE time literal (`"10n"`). A crossing outside it is not counted. |
| `max`    | no       | Cap on the returned times, integer in `[1, 100000]`; default `1000`. |
| `value_from` | no   | `"period.mean"`, `"frequency"` or `"pulse_width.max"` (issues #6913, #9115): the entry's graded `value` becomes that reduction of the series instead of the crossing count. Refused on `dc` and for any other value, before any run — see "Grading a reduction (`crossings.value_from`)". |

**Bracketed node names (issue [#9210](https://github.com/2AMLogic/klayout-tools/issues/9210)).**
A node whose name carries brackets — `Q[0]`, as a bus-indexed schematic
nets it — is legal in a `.meas ... FIND v(Q[0])` card, and is legal in
`signal` too: `"v(Q[0])"`, `"v(Q[0]) - v(qref)"`, `"v(Q[0],qref)"`. The
generated `let` quotes the node (`v("Q[0]")`, `v("Q[0]") - v(qref)`),
because ngspice's control language would otherwise read `Q` as a vector and
index it, leaving the signal unresolved. Spell the name unquoted or in
double quotes as you prefer; an already double-quoted name is not quoted
again. Only `v(...)` references are quoted (derivative suffixes such as
`vdb(Q[0])` included); an index *after* the closing parenthesis
(`v(Q[0])[2]`) indexes the vector, not the node. The quoting is for that
`let` only: `options.save_vectors` discovery and the `save` card, the
diagnostics and the report all keep your spelling. The same holds for the
sibling forms that dump a request-supplied signal through a `let` (issue
[#9243](https://github.com/2AMLogic/klayout-tools/issues/9243)):
`step_resolution.signal`, `transition.signal`, the `settled` clock and `settled.mean.signal` /
`settled.peak.signal`, `cycle_mean.signal` / `cycle_mean.align` and
`eye.signal` all quote the same way on their `let`, and all keep your
spelling everywhere else.

**Sampled-offset `level`.** `{"sample_at": "50n", "offset": -0.9}` is the
signal's own value at `sample_at` (a number of seconds or a SPICE time literal),
linearly interpolated between the two bracketing samples, plus `offset` (a
finite number in the signal's unit). Use it for "first time the signal falls
0.9 V below where it was at 50 ns", which a `.meas` card cannot express (it
cannot reference another measurement). The resolved threshold is echoed as
`level` inside the corner's `crossings` object. Exactly the keys `sample_at`
and `offset` are allowed (anything else is exit 1, before any corner runs). A
`sample_at` outside the simulated time range makes that measurement
`status: "error"` with a `measurement` diagnostic naming it. Resolution happens
in the corner code, so it works unchanged on `remote`/`batch`.

**Supply-relative `level`.** `{"frac_of": "vdd", "fraction": 0.5}` is
`fraction × corners.supply_v["vdd"]` for the corner being measured, so a
mid-rail threshold follows the supply sweep. The resolved threshold is echoed as
`level` (volts) inside that corner's `crossings` object; a literal-number
`level` leaves the report unchanged. `frac_of` must be a `corners.supply_v`
key of every corner and `fraction` a finite number `>= 0`; otherwise the
request is refused before any corner runs. **Runner version:** `frac_of`
first shipped in `klt` v0.8.0 (it is not in v0.7.x); a fleet runner older than
that does not understand it, so on such a runner give `level` as a literal
number per corner. (This is the supply-relative path;
see the `.meas` note under *`WHEN` thresholds must be literal numbers*.)

**`crossings` on a `dc` sweep (issue #5703).** With `analysis.kind: "dc"` the
series axis is the **swept source's value**, so `from`/`to`/`level.sample_at`
are in the sweep's own unit (volts/amps; a number or SPICE literal such as
`"1m"`), and the graded `value` is the **first crossing abscissa** (linearly
interpolated), not the count. The dc-only multiplicative level
`{"sample_at": 1.0, "fraction": 0.99}` is `0.99 × signal(sample_at)`, resolved
per corner, so "the input where `v(out)` has dropped to 99 % of this corner's
own value at `Vin = 1 V`" carries `limits`, gets a per-corner `status`, counts
in `coverage.measurements_with_limits`, and is graded by `klt signoff`.
`{"sample_at", "offset"}` works on the sweep axis too.

```json
{"name": "vin_drop_1pct", "unit": "V", "limits": {"min": 1.2},
 "crossings": {"signal": "v(out)", "edge": "fall",
               "level": {"sample_at": 1.0, "fraction": 0.99}}}
```

The corner's `crossings` member is `{"abscissae": [...], "edges": [...],
"count": N, "truncated": bool, "level": <resolved threshold>}` (`abscissae`
replaces `times`; `tran` reports are unchanged, `value` = count). A signal that
never crosses the level inside the sweep/window is `status: "error"` with a
`measurement` diagnostic -- never a `0` that passes a `limits.min`. Refused
before any run: `crossings.reduce` on `dc`, a literal `sample_at` outside a
literal sweep range, and `{"sample_at", "fraction"}` on `tran`. One sweep only
(no nested/2-D dc), ngspice rawfile path only.

Each measurement entry declares **exactly one** form (see "Measurements that
are not `.meas` cards"). For `crossings`, set `analysis.kind` to `"tran"` or
`"dc"`. An unknown key, a missing `signal` or `level`, an unknown `edge`, or a
malformed window or `max` raises `SimError` before the run (exit 1).
Optional `unit`, `limits`, `plausible_range` and `k_sigma` apply to the
entry's `value`. On a transient analysis this is the crossing count, as in
the response below. On a DC sweep it is the first crossing abscissa.

### Response

The entry is an ordinary `corners[].measurements[]` entry plus one additive
member:

```json
{
  "name": "t_ro1",
  "value": 212,
  "unit": null,
  "status": "pass",
  "margin": null,
  "crossings": {
    "times": [1.0423e-08, 1.9871e-08, "..."],
    "edges": ["rise", "rise", "..."],
    "truncated": true
  }
}
```

- `value` is the **number of crossings found inside the window**, before the
  `max` cap — still a number, so `limits` grade it like any scalar
  (`"limits": {"min": 40}` = "at least 40 edges were observed"), and Monte
  Carlo statistics and coverage need nothing new — unless
  `crossings.value_from` selects a reduction as the graded value (see
  "Grading a reduction" below). Zero crossings (the level is
  never reached) is `value: 0`, `times: []`, not an error. A
  crossings-only request is therefore a checked request: it never degrades to
  `status: "not_checked"` / exit 4.
- `crossings.times` are seconds, ascending, at most `max` long; `edges[i]` is
  the polarity (`"rise"`/`"fall"`) of `times[i]` — informative for
  `edge: "either"`. `truncated` is `true` exactly when `value >
  len(times)`: the cap dropped later crossings; it is never silent.
- `crossings` is present only when the series was extracted. When the signal
  does not resolve (unknown node, or a vector the netlist's own `.save` cards
  dropped under `options.save_mode: "netlist"`), the entry is `status:
  "error"`, `value: null`, no `crossings` member, plus a `code:
  "measurement"` diagnostic naming the signal — like any measurement that
  produced no value. One unresolvable signal does not affect the others.

### Reductions (`crossings.reduce`)

Add `"reduce": ["period", "cycle_to_cycle", "tie", "pulse_width"]` (any
subset; unknown names are refused by name) to a `crossings` object and the
entry gains `crossings.reductions`. `period`, `cycle_to_cycle` and `tie` are
computed over the returned (interpolated) `times`; `pulse_width` over the
signal's own samples (next section). The member is absent when `reduce` is
not requested; `value` stays the crossing count unless `value_from` selects
a reduction ("Grading a reduction" below). With `k` = 1 for `edge`
`rise`/`fall` and 2 for `either` (a full cycle spans two edges), and `t` the
returned `times` (so a `truncated` series is reduced over the returned part
only):

| Name | Definition | Fields |
|------|------------|--------|
| `period` | `t[i+k] - t[i]` | `n`, `mean`, `std` (**population** std, divisor `n`), `min`, `max` |
| `cycle_to_cycle` | `period[i+1] - period[i]` | `n`, `rms`, `peak` (largest absolute value) |
| `tie` | `t[i] - (a + b*i)`, `(a, b)` the least-squares line over all returned crossings | `n`, `rms`, `peak_to_peak`, `fit_period` (`k*b`) |
| `pulse_width` | duration of each excursion above (`rise`) or below (`fall`) the level, clipped to the window; not derived from `t` | `n`, `min`, `max`, `mean` |

A reduction without enough crossings (`period` needs `k+1`, `cycle_to_cycle`
`k+2`, `tie` 3) is `{"omitted": "<reason>"}`, never zeros. For `either`, a
duty cycle away from 50 % appears as TIE. All values are seconds.

### Pulse width (`pulse_width`)

Issue [#9115](https://github.com/2AMLogic/klayout-tools/issues/9115). The
longest contiguous time a transient signal spends above (or below) a level
is a per-event quantity: `.meas ... TRIG/TARG` grades one event per card, an
integral over the window adds short events into one long one, and reading
the run length off `expr` needs `analysis.linearize`, which resamples every
other expression's plot too. `pulse_width` is measured from the samples
`crossings` already reads inside the corner, so it needs neither.

- **Polarity.** `edge` names the side measured: `"rise"` (the default) is
  the time **strictly above** the resolved `level`, `"fall"` the time
  **strictly below** it. `"either"` is refused before any run (`--dry-run`
  included) with a message naming the two valid choices: it alternates the
  excursions above and below the level, so there is no single side to time.
- **Interpolation and clipping.** An excursion opens where the signal,
  linearly interpolated between two solver samples, reaches the level and
  closes where it leaves it; one already open at the first sample, or still
  open at the last, reaches that sample. Each excursion is clipped to the
  intersection of the `from`/`to` window and the sampled time span, so a
  window that cuts a pulse short contributes only the part inside it. A
  sample exactly on the level marks the pulse boundary at its recorded
  timestamp. A span at the threshold adds no duration and separates two
  excursions.
- **Reported fields.** `crossings.reductions.pulse_width` carries `n`,
  `min`, `max` and `mean`, in seconds, over the excursions of positive
  duration inside the window. They are computed from the samples over the
  whole window whether or not `crossings.max` truncates the returned
  `times`: the returned edge list has no opposite polarity and no starting
  state, so it could not yield them.
- **Empty and invalid windows.** A valid window in which the signal never
  reaches the selected side reports `{"n": 0, "min": null, "max": 0,
  "mean": null}`: a gradeable 0 s, not an error. A window entirely on the
  selected side yields one pulse for its full duration. A window that shares
  no instant with the sampled span (entirely before the first sample or
  after the last) is `status: "error"` with a `code: "measurement"`
  diagnostic naming the window and the span, never a `0` that would pass a
  `limits.max`. A non-finite signal sample also produces a measurement
  error if it falls inside the window or is needed to interpolate a boundary.
- **Transient only.** Like the other reductions, `pulse_width` is refused on
  a `dc` sweep before any run.

To grade the longest excursion, select its maximum. The request below
bounds the time `v(reset)` stays high, however many reset pulses a corner
produces:

```json
{
  "name": "reset_high_dwell",
  "unit": "s",
  "spec_row": "RESET-4",
  "limits": {"max": 5e-6},
  "crossings": {
    "signal": "v(reset)",
    "level": 0.9,
    "edge": "rise",
    "from": "200n",
    "value_from": "pulse_width.max"
  }
}
```

`value_from: "pulse_width.max"` asks for the reduction by itself (`reduce`
may list it as well) and makes the entry's `value` the longest excursion in
seconds, so `limits`, `plausible_range`, Monte Carlo statistics and
`klt signoff`'s `spec_row` grade it like any scalar. With `reduce` alone the
entry's `value` stays the crossing count and the durations ride
`crossings.reductions`. On a trace that crosses 0 V at 1, 4, 10 and 13 s,
read over the window `[0.5 s, 13.75 s]`, `edge: "rise"` reports widths 0.5,
6 and 0.75 s (`max` 6 s, `n` 3) and `edge: "fall"` widths 3 and 3 s.

**Runner version.** `pulse_width` lands after `v0.10.0` and is the mandatory
batch runner feature `crossings_pulse_width` (first release segment
`0.10.1`), whether it is asked for through `reduce` or through the selector.
On `batch` and `remote` a runner that predates it is refused whatever
`runner_version_check` says: before launch when the published image is known
to be older, otherwise by the worker's own preflight before `klt sim` runs.
That preflight also dry-runs a minimal request carrying
`"value_from": "pulse_width.max"`, so a development runner that reports the
same release segment but predates the selector is refused as well.

### Grading a reduction (`crossings.value_from`)

Issue [#6913](https://github.com/2AMLogic/klayout-tools/issues/6913). An
oscillator's spec quantity is a **frequency** (or period), not an edge count:
the count is quantised to whole edges and biased by start-up, so `limits`, the
Monte Carlo rollup and `klt pex`'s delta would otherwise grade a proxy. A
transient `crossings` entry may declare which reduction its graded `value`
reads:

```json
{
  "name": "f_ro1",
  "unit": "Hz",
  "limits": {"min": 40e6, "max": 60e6},
  "crossings": {
    "signal": "v(ro1)",
    "level": 0.9,
    "edge": "rise",
    "from": "200n",
    "value_from": "frequency"
  }
}
```

| `value_from`     | graded `value` |
|------------------|----------------|
| (absent)         | crossing count (unchanged default; every existing request and committed record is byte-identical) |
| `"period.mean"`  | `crossings.reductions.period.mean`, seconds |
| `"frequency"`    | `1 / reductions.period.mean`, Hz |
| `"pulse_width.max"` | `crossings.reductions.pulse_width.max`, seconds (issue #9115; see "Pulse width") |

- `value_from` **implies** the reduction it names is computed and reported on
  the entry (`crossings.reductions.period` appears as evidence even when
  `reduce` does not list it; `reductions.pulse_width` likewise); a declared
  `reduce` list is still honoured alongside. The window is the existing
  `from`/`to` — that is where start-up edges are excluded. For the period
  selectors the existing `max` cap applies (a `truncated` series is reduced
  over the returned edges only, so size `max` above the edge count you
  intend to grade); `pulse_width` ignores it.
- `limits`, `plausible_range`, Monte Carlo statistics and `spec_row` all read
  the entry's `value`, so they grade the period/frequency with no further
  declaration. The entry's `unit` stays whatever the request declared — set
  `"unit": "Hz"` (or `"s"`) yourself; it is not overwritten.
- **Too few edges** for the period reduction (fewer than `k+1` crossings in
  the window, including a non-oscillating cell's 0 or 1 edges) is `status:
  "error"`, `value: null`, `margin: null`, no `crossings` member, with a
  `code: "measurement"` diagnostic whose message starts with the stable
  `[crossings_insufficient_edges]` token — never a small number that could
  pass a `limits.min`. In a `klt pex` report this surfaces as an error row
  on that side (see [`pex.md`](pex.md) → "Oscillators: a `crossings`
  measurement is delta'd on its `value`").
- **Refused before any run** (exit 1, `--dry-run` included): a `value_from`
  that is not exactly `"period.mean"`, `"frequency"` or `"pulse_width.max"`
  (by name), `pulse_width` under `edge: "either"`, and any `value_from` on a
  `dc` analysis (next to the `crossings.reduce`-on-dc refusal; the dc `value`
  stays the first crossing abscissa).
- **Runner version:** `value_from` first ships in `klt` v0.9.3 (it is not in
  v0.9.2). On the `batch` backend it is a mandatory runner feature
  (`crossings_value_from`): a fleet runner older than v0.9.3 is refused
  pre-launch with the standard `batch_runner_request_feature_predated`
  diagnostic. Before running the user deck, batch and remote workers also
  dry-run a minimal local request to verify that the installed CLI understands
  the selector. This distinguishes development builds with the same version prefix.
  `pulse_width.max` (and `reduce: ["pulse_width"]`) lands after `v0.10.0` and
  is the mandatory feature `crossings_pulse_width`, floor `0.10.1`, with its
  own probe request — see "Pulse width".
- Additive request field reading the existing `value` slot: no
  `schema_version` bump.

### How times are computed

Each crossing is **linearly interpolated** between the two samples that
bracket the level (`t = t0 + (level - y0)(t1 - t0)/(y1 - y0)`), so its error
is set by the waveform's curvature over one timestep, not by the timestep
itself — nearest-sample extraction would report the simulator's step as
jitter. A segment is a rising crossing when `y0 < level <= y1` and a falling
one when `y0 > level >= y1`: a sample exactly on the level counts once, and a
signal that merely *starts* above the level has no crossing at t=0.
Reductions over the series (period, cycle-to-cycle, TIE) are not computed
here — see issue #56; they can consume `times` directly. `pulse_width`
cannot: it reads the same samples, not the edge list (issue #9115).

### What `klt sim` generates, and why it works off-host

After the analysis (and after any `options.waveforms` rawfile write and
`expr` lines, so neither the waveform artifact nor an `expr` is affected),
each `crossings` entry adds

```
let __klt_xing_<k> = <signal>
write <corner_dir>/crossings_<k>.raw __klt_xing_<k>
```

to the generated `.control` block (plus `set filetype=ascii` before the
analysis). `klt sim` reads those rawfiles inside the corner run and extracts
the series; each rawfile is then removed once its series is extracted,
whatever `options.keep_artifacts` is (issue #8412), so a kept corner does
not carry a whole-waveform dump per `crossings` entry — the edge list is in
the report. Only a rawfile whose measurement *failed* (unresolved signal,
malformed or empty file) is left in place, as the evidence behind its
`measurement` diagnostic, and with `keep_artifacts: false` the corner's
whole scratch directory goes regardless. Because this happens in the corner
code itself, a `remote` or `batch` worker (sharded or not) reports the series
inline in its collected report: no waveform artifact, no artifact retrieval,
no per-edge `.meas` card. Like every request-surface addition, the off-host
runner must carry this implementation (see "Runner/client `klt` version
skew"); an older runner refuses the request rather than ignoring it.

### Not supported

- `engine: "xyce"` (exit 1): the dump is ngspice `.control` commands.
- Inside `analysis_steps[]` (exit 1): no per-step series is implemented.

## Cycle-aligned mean (`measurements[].cycle_mean`)

Issue [#2947](https://github.com/2AMLogic/klayout-tools/issues/2947). A
converter or regulator output carries ripple at the switching frequency, so
its DC level is the mean over a **whole number of periods of a reference
clock**, starting on one of that clock's edges. A fixed literal window biases
the mean by up to ripple / cycles-in-window, and the in-deck routes are
closed: `.meas AVG ... TRIG/TARG` is a syntax error, `FROM=`/`TO=` cannot
reference an earlier `.meas` result, and an `expr` is a single scalar
expression. These remain **unsupported**; `cycle_mean` is the supported way:

```json
{
  "name": "vout_avg",
  "unit": "V",
  "cycle_mean": {
    "signal": "v(out)",
    "align": "v(clk)",
    "level": 0.9,
    "edge": "rise",
    "from": "10u",
    "cycles": 8
  },
  "limits": {"min": 1.78, "max": 1.82}
}
```

| Key      | Required | Meaning |
| -------- | -------- | ------- |
| `signal` | yes      | One-line ngspice vector expression to average (`"v(out)"`, `"i(vdd)"`). A bracketed node name (`"v(Q[0])"`) is accepted -- see "Bracketed node names" under `crossings`. |
| `align`  | yes      | One-line vector expression of the reference whose edges bound the window. A bracketed node name is accepted here too. |
| `level`  | yes      | Finite number, in the reference's own unit: the edge threshold. |
| `edge`   | no       | `"rise"` (default) or `"fall"`. (`"either"` is refused: "one cycle" would be ambiguous.) |
| `from`   | no       | Earliest allowed window start, in seconds (a number or a SPICE literal such as `"10u"`); default 0. The window starts at the first reference edge at or after it. Named `from` to match `crossings`. |
| `cycles` | yes      | Integer `>= 1`: the window spans this many reference periods (`cycles + 1` edges). |

`cycle_mean` is a measurement form refused beside every other measurement form
(an entry declares **exactly one** form; see "Measurements that are not `.meas`
cards"). It requires `analysis.kind: "tran"`, is refused for `engine: "xyce"`
and inside `analysis_steps[]`, and rejects unknown keys by name. Optional
`unit`, `limits`, `plausible_range` and `k_sigma` apply to the mean.

### Response

An ordinary `corners[].measurements[]` entry plus one additive member (no
`schema_version` bump):

```json
{"name": "vout_avg", "value": 1.7993, "unit": "V", "status": "pass",
 "margin": 0.0093,
 "cycle_mean": {"t_start": 1.0e-05, "t_end": 1.8e-05, "cycles_used": 8}}
```

`value` is the mean, a plain number, so `limits`, `plausible_range`, Monte
Carlo statistics and coverage need nothing new. `cycle_mean` is present only
when a mean was computed.

### Averaging method

The simulator's timestep is non-uniform, so a plain sample mean is biased
toward wherever it took small steps. `klt sim` instead computes the
**time-weighted (trapezoidal) integral** of the piecewise-linear signal over
`[t_0, t_N]` divided by `t_N - t_0`, where `t_0 ... t_N` are the first
`cycles + 1` reference crossings at or after `from`, each **linearly
interpolated** (same edge finder as `crossings`) and with the signal
interpolated at those exact times.

### Failure modes

None is a silent number: the entry is `status: "error"`, `value: null`, no
`cycle_mean` member, plus a `code: "measurement"` diagnostic (the existing
code; no new `diagnostics[].code` value) whose `message` starts with one of
these stable reason tokens in brackets, e.g. `[cycle_mean_insufficient_edges] ...`:

| Reason token | Cause |
| ------------ | ----- |
| `cycle_mean_vector_missing` | `signal` or `align` did not resolve (unknown node, or dropped by `options.save_mode: "netlist"`), or its rawfile was unreadable. |
| `cycle_mean_no_reference_crossing` | The reference never crosses `level` (with that `edge`) at or after `from`. |
| `cycle_mean_insufficient_edges` | Fewer than `cycles + 1` aligned edges remain after `from`. |

### What `klt sim` generates, and why it works off-host

After the analysis (and after any `crossings` lines), each `cycle_mean`
entry adds

```
let __klt_cmean_<k>_sig = <signal>
let __klt_cmean_<k>_ref = <align>
write <corner_dir>/cycle_mean_<k>.raw __klt_cmean_<k>_sig __klt_cmean_<k>_ref
```

to the generated `.control` block (plus `set filetype=ascii`). The reduction
runs inside the corner run, so a `remote`/`batch` worker reports the scalar
inline with `options.keep_artifacts: false` and no waveform artifact. As with
`crossings`, the off-host runner must carry this implementation (see
"Runner/client `klt` version skew"). Each rawfile is removed once it is reduced, whatever `options.keep_artifacts`
is, so a kept corner does not carry it ([#8425](https://github.com/2AMLogic/klayout-tools/issues/8425));
only a rawfile whose extraction failed stays, as the evidence behind its
`measurement` diagnostic.

## AC return-ratio metrics (`measurements[].transfer`)

The public waveform JSON stores `ac` samples as magnitudes, so phase cannot be
recovered from it. `transfer` grades one stability metric of the complex ratio
`num / den` of an `ac` analysis, computed from the complex samples
([#2923](https://github.com/2AMLogic/klayout-tools/issues/2923), numerics from
[#2922](https://github.com/2AMLogic/klayout-tools/issues/2922)):

```json
{
  "netlist": "loop.spice",
  "analysis": {"kind": "ac", "args": "dec 50 1 1e9"},
  "measurements": [
    {"name": "pm", "transfer": {"num": "v(out)", "den": "v(in)", "metric": "phase_margin_deg"},
     "unit": "deg", "limits": {"min": 45}},
    {"name": "ugf", "transfer": {"num": "v(out)", "den": "v(in)", "metric": "unity_crossing_hz"}}
  ]
}
```

- `transfer` is a measurement form refused beside every other measurement form
  (an entry declares exactly one form; see "Measurements that are not `.meas`
  cards"). It has exactly `num`, `den`, `metric`.
- `num` / `den` are single-ended `v(node)` selectors: one non-empty node token
  with no whitespace, control character, comma or parenthesis. Matching is
  case-insensitive. Arbitrary expressions and differential selectors are not
  supported.
- `metric` is one of: `low_frequency_magnitude` (linear `|T|` of the first
  valid sample), `unity_crossing_hz` (Hz), `phase_at_unity_deg` (degrees,
  unwrapped), `phase_margin_deg` (`180 + phase_at_unity_deg`, degrees),
  `gain_margin_db` (dB), `unity_crossing_count` (number). `T = num / den` uses
  the **negative-feedback convention**: negate the numerator in the bench if
  yours is the opposite. Interpolation, unwrapping and invalid-sample rules are
  those of `klayout_tools.sim_transfer`.
- Requires `analysis.kind: "ac"`. Malformed bodies, conflicting forms,
  duplicate measurement names and non-AC use fail before the engine launches.
- `value` is graded by the usual `limits`/`plausible_range`. An unavailable
  metric is `status: "error"`, `value: null` (it can never pass a limit) with a
  `code: "measurement"` diagnostic starting `[<reason>]`:

| Token | Meaning |
|---|---|
| `transfer_vector_missing` | `num` or `den` did not resolve (unknown node, or omitted by `options.save_mode: "netlist"`, which is never overridden). |
| `transfer_raw_invalid` | The AC rawfile was unreadable, malformed or had an invalid frequency axis. |
| `transfer_metric_unavailable` | The metric has no value (e.g. no falling 0 dB crossing, zero denominator); the message names the `sim_transfer` reason. |

The entry also carries an additive `transfer` object `{num, den, metric}`.

### Margins at every crossing (`phase_margin_min_deg`, `gain_margin_min_db`, `encirclement_count`)

Three more `metric` tokens run [`analyze_margins`](#stability-margins-at-every-crossing-analyze_margins-issue-3088)
on the same complex `num / den` columns (same rawfile, same local-only rule;
the six tokens above are unchanged):

| `metric` | `value` | Limit |
|---|---|---|
| `phase_margin_min_deg` | minimum phase margin over **every** 0 dB crossing, modulo 360 | `limits.min` |
| `gain_margin_min_db` | minimum gain margin over **every** -180 degree crossing | `limits.min` |
| `encirclement_count` | clockwise encirclements of -1 (`2 x` net ray crossings); open-loop-stable loop: `0` is stable | `limits.max: 0` |

A complete request (a conditionally stable loop whose first crossing has good
phase margin but whose minimum does not):

```json
{
  "netlist": "loop.spice",
  "analysis": {"kind": "ac", "args": "dec 50 1 1e9"},
  "measurements": [
    {"name": "pm_first", "unit": "deg", "limits": {"min": 45},
     "transfer": {"num": "v(out)", "den": "v(in)", "metric": "phase_margin_deg"}},
    {"name": "pm_min", "unit": "deg", "limits": {"min": 45},
     "transfer": {"num": "v(out)", "den": "v(in)", "metric": "phase_margin_min_deg"}},
    {"name": "gm_min", "unit": "dB", "limits": {"min": 6},
     "transfer": {"num": "v(out)", "den": "v(in)", "metric": "gain_margin_min_db"}},
    {"name": "nyquist", "limits": {"max": 0},
     "transfer": {"num": "v(out)", "den": "v(in)", "metric": "encirclement_count"}}
  ]
}
```

Here `pm_first` can `pass` while `pm_min` is a `fail`. A margin entry's
`transfer` sibling also carries `margins` (the full report: every crossing in
`phase_margins[]` / `gain_margins[]`, `band`, `reasons`, `ambiguity[]`;
`encirclement` is `"indeterminate"` when the band cannot decide it) and
`verdict` (`pass`, `fail` or `ambiguous`, from `grade_margins` for this
entry's own limit).

Grading, in order:

- A violation among the crossings actually found is a sound **`fail`**, even on
  a shaky band (a hidden crossing can only lower a minimum).
- A limit that is met on a band that cannot support a pass (`ambiguity[]`
  non-empty: `top_not_below_unity`, `crossing_not_bracketed`, plateaus, invalid
  samples, ...) is **`status: "inconclusive"`** -- never `pass`, never `fail` --
  with a `severity: "warning"`, `code: "margin_ambiguous"` diagnostic listing
  the reasons. The corner rolls up `inconclusive`, the top-level `inconclusive`
  count includes it and the exit code is `4`. It is the same one-status,
  many-reason-codes shape as `implausible_solution` (the marker is emitted,
  never selectable in `options.fail_on_diagnostic`). Coverage records the
  unapplied bound as skipped with reason `margin_ambiguous`.
- A metric with no crossing (`no_zero_db_crossing` / `no_phase_crossing`) on a
  clean band is vacuously satisfied: `value: null`, `status: "pass"` -- but
  nothing was compared, so a run with no other checked bound reports
  `not_checked`. Without `limits` (report-only) the entry is `status: "error"`
  with `[transfer_metric_unavailable]`, like the first-crossing tokens, and an
  ambiguous band never downgrades it.
- `encirclement_count` is `null` (never `0`) when `encirclement` is
  indeterminate, so with `limits` it grades `inconclusive`.

Off-host: the new tokens are `transfer` entries, so `backend: "remote"` /
`"batch"` requests are handled exactly as above (not refused locally; the
worker's mandatory `transfer` feature gate decides -- see "Backends" below).

One rawfile and one ratio computation are used per unique `num`/`den` pair, and
the capture does not depend on `options.waveforms`.

**Backends.** `local`, `local-parallel`, `remote` and `batch` all run
`transfer`. On `remote`/`batch` the worker computes it (see "Mandatory features"
under "Runner/client `klt` version skew"; for `remote` the same minimum `klt`
`0.7.1` is checked against the AMI manifest before launch and with
`klt --version` on the provisioned host before the simulation, exit `87`).
A worker that is older than `0.7.1` or whose version cannot be read returns
`batch_runner_feature_unsupported` / refuses the request; it never omits the
metric. **Operator rollout:** publish a `klt` release containing `transfer`
(first `0.7.1`), rebake the batch runner image and the remote-sim AMI from it
(`scripts/aws/build-remote-sim-ami.sh` records `klt_version` in the manifest),
and update any pinned image reference; fleet publication and paid cloud runs
are outside this repository. `engine: "xyce"` is refused. After the analysis, each unique pair adds
`let __klt_xfer_<k>_num = <num>`, `let __klt_xfer_<k>_den = <den>` and
`write <corner_dir>/transfer_<k>.raw ...` to the generated `.control` block.

## Butterfly static noise margin (`measurements[].snm`)

Issue [#3895](https://github.com/2AMLogic/klayout-tools/issues/3895). A bistable
margin (SRAM hold/read SNM, a latch's cross-coupled pair) is one graded scalar,
so `limits`, `monte_carlo` statistics and `klt yield` consume it like any other
measurement, with no out-of-tool waveform post-processing:

```json
{"analysis": {"kind": "dc", "args": "Vin 0 1 0.0025"},
 "measurements": [
   {"name": "snm_hold",
    "snm": {"x": "v(in)", "y1": "v(out_a)", "y2": "v(out_b)"},
    "limits": {"min": 0.1}}]}
```

- **Form.** `snm` is an object `{x, y1, y2}` of single-ended `v(node)` selectors
  (one node token, no whitespace, comma or parenthesis; case-insensitive).
  Unknown keys and non-string selectors are refused up front (exit 1), as is
  declaring `snm` beside any other measurement form on the same entry.
  Measurement names must be unique. `engine: "xyce"` is refused.
- **Analysis.** Requires `analysis.kind: "dc"`; the sweep axis is `x`. Any other
  kind is refused up front.
- **Method.** The butterfly is the curve `(x, y1(x))` and the second curve
  mirrored, `(y2(x), x)`. Both are rotated by 45 degrees
  (`u = (x - y)/sqrt(2)`, `v = (x + y)/sqrt(2)`); the vertical gap
  `v1(u) - v2(u)` between them is the diagonal of an inscribed square, so the
  per-eye extreme of that gap divided by `sqrt(2)` is the largest square's side.
  The gap is piecewise linear in `u`, so its extremes sit at the knots of either
  curve: the result is exact for the sampled polylines and needs no shared
  sweep grid. It is deliberately **not** the vertical-gap shortcut
  (`max |y1 - C2(x)|`), which reads a chord along `y` and over-reads the margin.
- **Value.** `value` is the minimum over the two eyes, in volts, graded against
  `limits` like any scalar (`status`, `margin`). An additive `snm` sibling echoes
  `{x, y1, y2}` and adds `eye_upper_left` / `eye_lower_right` (the per-eye
  sides, volts). The vectors are dumped to a small corner-local rawfile
  (`snm_<k>.raw`) after the analysis, independent of `options.waveforms`; one
  computation per unique `x`/`y1`/`y2` triple.
- **Errors.** A failure is `status: "error"`, `value: null`, and a
  `code: "measurement"` diagnostic whose message starts with a reason token --
  never a silent substitute or a pass:

  | Token | Meaning |
  |---|---|
  | `[snm_vector_missing]` | an `x`/`y1`/`y2` vector did not resolve (no rawfile written; check node names and `options.save_mode`) |
  | `[snm_raw_invalid]` | the rawfile could not be read or has the wrong shape |
  | `[snm_invalid_data]` | mismatched lengths, fewer than three points, or non-finite samples |
  | `[snm_non_monotonic]` | `x` is not strictly monotonic, or a curve is not a non-increasing transfer curve |
  | `[snm_no_second_eye]` | the curves enclose fewer than two eyes (not bistable) |
- **Backends.** `local`, `local-parallel`, `remote` and `batch` all run `snm`; the
  worker computes it. It is a mandatory runner feature (`snm`, first `klt`
  release segment `0.7.1`): see "Mandatory features" under "Runner/client `klt`
  version skew". An older or unreadable runner refuses the request instead of
  omitting the margin.
- **Out of scope.** `analysis_steps[]` search mode, and read/write-margin
  wrappers or cell templates. A bounded bisection over a source value is the
  separate [`measurements[].search`](#bisection--threshold-search-measurementssearch)
  form.

## Local-slope-band run (`measurements[].slope_band`)

Issue [#5518](https://github.com/2AMLogic/klayout-tools/issues/5518). A spec
row graded as "the contiguous range around an operating point over which the
local slope `dy/dx` of a DC transfer curve stays inside `[lo, hi]`" — usable
range, compliance range, linear region — is one graded scalar, so `limits`,
`plausible_range`, `spec_row`, `worst_case`, `monte_carlo` statistics and `klt
yield` consume it like any other measurement, with no out-of-tool waveform
post-processing:

```json
{"analysis": {"kind": "dc", "args": "Vin 0 1 0.0025"},
 "measurements": [
   {"name": "usable_range",
    "slope_band": {"y": "v(out)", "x": "v(in)", "anchor": 0.5,
                   "min_slope": 1.0, "max_slope": 2.5, "report": "y_span"},
    "unit": "V", "limits": {"min": 0.5}}]}
```

- **Form.** `slope_band` is an object with **all six** of:

  | Key | Meaning |
  |---|---|
  | `y` | Single-ended `v(node)` selector for the swept quantity. |
  | `x` | Single-ended `v(node)` selector for the sweep variable. |
  | `anchor` | A finite **`x` value**. The run must contain the sweep point nearest it. |
  | `min_slope` / `max_slope` | The closed band `dy/dx` must stay inside. `min_slope > max_slope` is refused. |
  | `report` | Which scalar becomes `value`: `y_span`, `y_lo`, `y_hi`, `x_span`, `x_lo`, `x_hi`. |

  None has a default — each changes which run is found or which scalar is
  graded. Unknown keys, missing keys, non-finite numbers, a bad `report` and
  non-selector `x`/`y` are refused up front (exit 1), as is declaring
  `slope_band` beside any other value form on the same entry. Measurement names
  must be unique. `engine: "xyce"` is refused, and so is `analysis_steps[]`.
- **Analysis.** Requires `analysis.kind: "dc"`; the sweep axis is `x`. Any other
  kind is refused up front.
- **Method.**
  - The slope at each sweep point is the **central difference over the solver's
    own points** — `(y[i+1] - y[i-1]) / (x[i+1] - x[i-1])` — one-sided at the
    first and last point. No smoothing, no other estimator.
  - `x` must be strictly monotonic. A descending sweep is reduced to the
    identical result as the equivalent ascending one (reversing flips the sign
    of both differences, so every slope is unchanged).
  - The **anchor point** is the sweep point whose `x` is nearest `anchor`.
  - The **run** is the largest contiguous set of sweep points containing the
    anchor point whose slope is inside the closed band `[min_slope,
    max_slope]`. A second in-band region that does not contain the anchor is
    ignored.
  - **Edges are the outermost in-band sample points — there is no edge
    interpolation**, so the span never reaches past a point the solver
    actually sampled. That is a statement about the sampled grid, not a
    certificate for the curve between samples: the slope is evaluated only at
    the samples, so the reported span neither certifies the continuous
    in-band region nor bounds an interior excursion that no sample landed on
    (see [Continuous swept parameters](#continuous-swept-parameters-klt-sim-is-sampling-only)).
    A finer sweep, not a second convention, buys resolution.
  - `*_lo` / `*_hi` are the smaller / larger of the two edge values, and
    `*_span = *_hi - *_lo`.
- **Value.** `value` is the single scalar `report` names, graded against
  `limits` like any other scalar (`status`, `margin`). An additive `slope_band`
  sibling echoes the six request keys and adds all six scalars plus:

  | Field | Meaning |
  |---|---|
  | `edge_lo_at` / `edge_hi_at` | `"band"` (the slope left the band there) or `"sweep_end"` (the run reached the end of the sweep, so the true range may extend past it). They describe the run's **low-`x`** and **high-`x`** end — the sweep axis, which is ordered unambiguously whatever `y` does. |
  | `points_in_run` | How many sweep points the run spans (`1` is a legitimate zero-span run). |

  The vectors are dumped to a small corner-local rawfile (`slope_band_<k>.raw`)
  after the analysis, independent of `options.waveforms`: one rawfile per unique
  `x`/`y` pair, and one run search per unique `(x, y, anchor, min_slope,
  max_slope)` on it — so three entries differing only by `report` cost one
  computation.
- **Errors.** A failure is `status: "error"`, `value: null`, and a
  `code: "measurement"` diagnostic whose message starts with a reason token —
  never a silent substitute or a pass:

  | Token | Meaning |
  |---|---|
  | `[slope_band_vector_missing]` | an `x`/`y` vector did not resolve (no rawfile written; check node names and `options.save_mode`) |
  | `[slope_band_raw_invalid]` | the rawfile could not be read or has the wrong shape |
  | `[slope_band_invalid_data]` | mismatched lengths, fewer than three points, or a non-finite sample |
  | `[slope_band_non_monotonic]` | `x` is not strictly monotonic (a repeated or non-ordered sweep value) |
  | `[slope_band_anchor_outside_sweep]` | `anchor` lies outside the swept `x` range |
  | `[slope_band_anchor_out_of_band]` | the anchor point's **own** slope is outside the band |

  The last one is deliberately an error rather than a run of span `0`: a zero
  span would grade against `limits` as a real (and usually failing) number,
  hiding the fact that the curve never satisfied the rule at the point the row
  is defined at. Under `monte_carlo`, such a sample is counted in the
  statistics block's `errored` — `n + errored + inconclusive` always equals the
  number of samples drawn — so an error never silently shrinks the denominator
  a yield is computed over.
- **Backends.** `local`, `local-parallel`, `remote` and `batch` all run
  `slope_band`; the worker computes it. It is a mandatory runner feature
  (`slope_band`, first `klt` release segment `0.9.3`): see "Mandatory features"
  under "Runner/client `klt` version skew". An older or unreadable runner
  refuses the request instead of omitting the measurement.
- **Out of scope.** `tran` (or any non-`dc`) analysis — every named row shape is
  a DC transfer curve, and a time axis needs a different anchor and
  monotonicity story. Also: an anchor given as a `y` value (ambiguous when `y`
  is not monotonic), edge interpolation or smoothing, any other slope
  estimator, differential or expression selectors for `x`/`y`,
  `analysis_steps[]` integration, and Xyce support.

## Cross-corner derived measurement (`measurements[].derive`)

Issue [#7184](https://github.com/2AMLogic/klayout-tools/issues/7184). A spec
row whose bounded quantity is a deterministic figure **derived from several
corners' values along one swept axis** -- a trim knob's range or step
resolution, a box-method temperature spread -- has no per-corner form: a
`.meas` card evaluates inside one corner's run and cannot see another
corner's value. A `derive` entry names a per-corner source measurement, the
axis to read it along, a closed reduction and the axes to group by, and `klt
sim` reduces it in Python once every corner has reported:

```json
{"name": "code_range_rel",
 "derive": {"from": "vout", "axis": "params.code", "reduce": "range_rel",
            "reference": {"params.code": 128}, "group_by": ["process", "supply_v"]},
 "unit": "ratio", "limits": {"min": 0.30}, "spec_row": "trim-range"}
```

- **Form.** `derive` is an object with **all four** of `from`, `axis`,
  `reduce`, `group_by`, exactly one of `reference`/`divisor` for
  `range_rel`/`box_spread`, and neither for the other two:

  | Key | Meaning |
  |---|---|
  | `from` | The `name` of another measurement of this request (not a `derive` entry, not itself): the per-corner value being reduced. |
  | `axis` | The swept axis the values are read along: `temperature_c`, `process`, `variant`, `supply_v` (a single-rail request), `supply_v.<rail>`, `params.<key>` or `options.<key>` (keys case-insensitive). |
  | `reduce` | One of `range`, `range_rel`, `box_spread`, `max_abs_step` (below). |
  | `group_by` | The remaining swept axes, each named like `axis`: one reduced entry per combination of their values. `[]` when `axis` is the only swept axis. |
  | `reference` | `{"<axis>": <value>}`: the group's value at that axis point is the denominator. |
  | `divisor` | A positive finite constant denominator instead. |

  Unknown or missing keys are refused up front (exit 1), as is declaring
  `derive` beside any other form on the same entry, or with `optional`,
  `on_unreached`, `k_sigma` or `intermediate` (which only mean something for
  a per-corner result) or with `monte_carlo` (the reduction is over the
  deterministic corner grid; sample statistics are the `monte_carlo` block).
- **Reductions**, each computed in double precision over the group's trusted
  values, then graded against `limits` like any other scalar:

  | `reduce` | Value |
  |---|---|
  | `range` | `max(v) - min(v)` |
  | `range_rel` | `(max(v) - min(v)) / denom` |
  | `box_spread` | `(max(v) - min(v)) / ((axis_max - axis_min) * denom)` -- the box method, in `1/<axis unit>` |
  | `max_abs_step` | `max(abs(v[i+1] - v[i]))` over consecutive axis settings, in ascending axis order whatever the request's declaration order |

  `denom` is `abs(v)` at the `reference` point, or the `divisor`. `axis` needs
  at least two declared values; `box_spread` and `max_abs_step` are refused on
  an axis with no order (`process`, `variant`).
- **Grid rules**, checked against the request's expanded corner grid before
  any corner is dispatched (so `--dry-run` runs them too): every axis named
  must exist, a bare `supply_v` needs a single-rail request, a `reference`
  point must be a declared axis value, and no two corners may share one
  `(group, axis_value)` coordinate -- a swept axis missing from `group_by`
  is refused with the colliding corners named.
- **Response.** The entry appears in `measurements[]` with the standard fields
  (`unit`, `limits`, aggregate `status`, `worst_case`, `min`, `max`, optional
  `spec_row`/`plausible_range`) plus an additive `derive` block echoing
  `from`, `axis`, `reduce`, `group_by`, `reference`/`divisor`,
  `expected_axis_values` (every value declared on the axis, before `exclude`)
  and one `groups[]` record per group: `group_id`
  (`process=a/supply_v=1.000V`, or `all`), `group` (the coordinates),
  `status`, `value`, `margin` and `reason` (`null` once graded).
  `worst_case.corner_id` repeats the binding group's `group_id`, so every
  reader of a per-corner entry keeps working. No corner's own
  `measurements[]` carries the entry, and `--format text` prints its head
  line with no per-corner rows.
- **A group that cannot be trusted to grade never passes.** Its `status` is
  `error` with `value`/`margin` `null` and a `reason`: `missing_axis_points`
  (a declared `(group, axis_value)` corner is absent -- `exclude`, a lost
  shard, a corner that never ran; `missing_axis_values` lists them),
  `source_unavailable` (a missing, errored, unreached, absent or non-finite
  source value), `zero_reference` (a zero reference value), or
  `numeric_range` (the arithmetic produces a non-finite value or margin,
  or the scaled box-method denominator overflows or rounds to zero). A group whose inputs are all finite but include an
  `inconclusive` corner or source grades `inconclusive` (`reason`:
  `source_inconclusive`), as does a derived value outside a declared
  `plausible_range` (`implausible_value`). The entry's aggregate follows
  `error > inconclusive > fail > pass` across groups and the report's
  `status` follows it: a derived-only `fail` is `status: "fail"` (exit 3) and
  a derived-only `error` or `inconclusive` is `status: "error"` /
  `"inconclusive"` (exit 4), even when every corner passed and no source
  measurement carries `limits`.
- **Coverage.** The entry counts in `coverage.measurements_declared` and, with
  `limits`, `measurements_with_limits` (so it satisfies `klt signoff`'s
  `no_limits_checked` gate on its own). Work is recorded per group.
  Without limits, `derived_measurement:[name, group_id]/observation` is checked
  when the group produces a value and skipped with a reason when it produces
  none. With limits, each `derived_limit:[name, group_id, key]` row
  records whether the group checked or skipped that bound.
- **`klt signoff`.** A passing, `spec_row`-tagged, limited `derive` entry
  credits its row as `derived` exactly as a per-corner measurement does, on a
  `met` citation and -- row-scoped,
  [#6027](https://github.com/2AMLogic/klayout-tools/issues/6027) -- on a
  failing citation whose other measurements failed.
- **Backends.** `derive` touches no deck: the per-corner measurements run
  unchanged on `ngspice` and `xyce`, and the `remote`/`batch` worker request
  carries no `derive` entry (a fleet shard holds only part of the grid, and
  an older runner image does not know the form). The client reduces once the
  corners are back, so no runner upgrade is needed.
- **Out of scope.** Arbitrary cross-corner expressions, reductions across
  separate requests or benches (#6969), Monte Carlo statistics (#6968), and
  per-corner intra-waveform reductions (#6913). `klt sim-merge` does not
  re-derive: it refuses a report that carries a `derive` entry, since the
  entry rolled up over no corner would read as a pass (#7225).

## Eye / phase-fold measurement (`measurements[].eye`)

Issue [#4292](https://github.com/2AMLogic/klayout-tools/issues/4292). Eye
height, width and best sampling phase of a repeating pattern are one built-in
measurement, replacing a hand-built chain of ~40 `expr` entries (a windowed
`vecmin` over a time-folded vector plus pairwise max):

```json
{"analysis": {"kind": "tran", "args": "5p 7n"},
 "measurements": [
   {"name": "eye_rx",
    "eye": {"signal": "v(rx)", "ui": "100p", "uis": 64, "from": "500p"},
    "unit": "V",
    "limits": {"min": 0.1}}]}
```

- **Form.** `eye` is an object `{signal, ui, uis, from?, phase?, level?, metric?}`.
  `signal` is a single-line ngspice vector expression (`"v(outp) - v(outn)"`
  works; so does a bracketed node name such as `"v(Q[0])"` -- see "Bracketed
  node names" under `crossings`); `ui` is the unit interval (seconds or a
  SPICE literal such as `"100p"`); `uis` is the integer number of unit
  intervals in the window (`>= 2`); `from` is the window start (default `0`);
  `level` is the decision level (default: midpoint of the signal's min and
  max in the window); `metric` selects which scalar becomes `value` (`height`
  default, `width`, `best_phase`). A non-integer `uis`, unknown keys, or `eye`
  beside any other value form is refused up front (exit 1), as is any
  `analysis.kind` other than `tran` and a window `[from, from + uis * ui]`
  that runs past the transient stop time. `engine: "xyce"` is refused.
- **Method.** Every interpolated crossing of the level inside the window is
  folded to its phase within a unit interval. `width` is the widest circular
  gap between folded crossing phases (the UI minus the crossing spread -- the
  horizontal opening at the level), `best_phase` is the middle of that gap
  (seconds from the start of a UI). Folded width describes the whole pattern.
  Individual edges can be several UIs apart. For height, omit `phase` to sample
  at `best_phase`, or supply an offset in seconds or SPICE time with
  `0 <= phase < ui`. Height is the minimum high sample minus the maximum low
  sample, interpolating once per UI at `from + k * ui + phase`. Width and
  best phase use all folded crossings for either choice.
- **Value.** `value` is the selected metric, graded against `limits` like any
  scalar. An additive `eye` sibling carries
  `{height, width, best_phase, level, ui, uis}`. Explicit phase also records
  `sampling_phase` in seconds.
- **Errors.** `status: "error"`, `value: null`, and a `code: "measurement"`
  diagnostic whose message starts with a reason token:

  | Token | Meaning |
  |---|---|
  | `[eye_vector_missing]` | `signal` did not resolve, or its rawfile was unreadable |
  | `[eye_window_outside_transient]` | the window is not inside the sampled transient |
  | `[eye_no_levels]` | the signal never crosses the level inside the window, or sits on one side of it at the sampling phase |
- **Backends.** The signal is dumped to a corner-local rawfile (`eye_<k>.raw`)
  and reduced in Python on the worker, so `local`, `local-parallel`, `remote`
  and `batch` return the same scalars. The rawfile is removed once reduced, so
  a corner kept with `options.keep_artifacts: true` does not carry it; only one
  whose extraction failed stays, as evidence ([#8425](https://github.com/2AMLogic/klayout-tools/issues/8425)).
  It is a mandatory runner feature (`eye`,
  first `klt` release segment `0.8.1`): see "Mandatory features" under
  "Runner/client `klt` version skew".
  Step eyes and explicit phase require the `eye_step_or_phase` runner capability
  (release segment `0.9.3`). The worker preflight exercises its installed CLI
  on a small request to distinguish development builds.
- **Out of scope.** RJ/DJ jitter decomposition and bathtub curves.

## Transition time between measured levels (`measurements[].transition`)

Measure how long a signal takes to travel between two fractions of its own swing.
Each corner measures the levels before and after the edge, so changes in supply
voltage or loading also change the thresholds. This example grades a 10–90% rise
time against a 3 µs limit.

```json
{"analysis": {"kind": "tran", "args": "10n 45u"},
 "measurements": [{
   "name": "t_rise_out", "unit": "s", "limits": {"max": 3e-6},
   "transition": {
     "signal": "v(out)", "edge": "rise", "from": "9u", "to": "40u",
     "start_level": {"from": "5u", "to": "9u"},
     "end_level": {"from": "40u", "to": "45u"}
   }
 }]}
```

- `signal` is a single-line ngspice vector expression such as `v(outp) - v(outn)`.
  Set `edge` to `"rise"` or `"fall"`. All three windows require `from < to`
  in seconds or SPICE time literals. The start-level window must precede the
  edge window, and the end-level window must follow it. Adjacent windows may
  share an endpoint.
- Each level is the trapezoidal time average over its window, with linear
  interpolation at the endpoints. The excursion is the maximum minus the
  minimum over that same interval. Optional `level_tol` is a finite nonnegative
  number, default `0.01`. Each excursion may be at most `level_tol × |end − start|`.
- Optional `fractions` defaults to `[0.1, 0.9]` and requires two numbers
  satisfying `0 < first < second < 1`. The threshold for each fraction `f` is
  `start + f × (end − start)`. Each threshold must have exactly one crossing
  inside the inclusive edge window, in the requested direction. Its time is
  linearly interpolated between bracketing samples. A sample exactly on the
  threshold counts on the segment arriving at it.
- The scalar `value` is the second crossing time minus the first, in seconds,
  positive for either direction. The ordinary scalar grading rules apply.
  The additive `transition` object records `start_level`, `end_level`,
  `start_excursion`, `end_excursion`, and two arrays in fraction order,
  `thresholds` (in signal units) and `crossing_times` (in seconds).

For example, a linear fall from 1 V to 0 V over 10 ns starting at 10 ns gives
this measurement with the default fractions and a 10 ns maximum limit:

```json
{"name":"t_fall","unit":"s","value":8e-9,"status":"pass","margin":2e-9,
 "transition":{"start_level":1,"end_level":0,"start_excursion":0,"end_excursion":0,
               "thresholds":[0.9,0.1],"crossing_times":[11e-9,19e-9]}}
```

A failed measurement has `status: "error"`, `value: null` and a `measurement`
diagnostic beginning with one of these tokens.

| Diagnostic token | Cause |
|---|---|
| `[transition_vector_missing]` | The signal did not resolve, its rawfile could not be read, or a required sample is invalid. |
| `[transition_window_outside]` | The saved time span does not cover a requested window. |
| `[transition_level_unsettled]` | A level window's excursion exceeds the allowed fraction of the swing. |
| `[transition_no_swing]` | The levels are equal, their difference is unusable, or their order disagrees with the requested edge. |
| `[transition_threshold_not_reached]` | A threshold has no crossing in the edge window. |
| `[transition_threshold_ambiguous]` | A threshold has multiple crossings counting both directions, its crossing is against the requested edge, or the second crossing does not follow the first. |

Validation, including `--dry-run`, requires a single ngspice transient analysis.
Unknown keys, malformed requests, another form in the same entry, `optional: true`,
`engine: "xyce"` and `analysis_steps[]` are refused before a corner starts.
Local, remote and batch runs reduce the corner's ASCII signal rawfile in Python.
Successful extraction removes that intermediate file. Remote and batch require
runner feature `transition` at release segment **0.10.11** or later. The worker
also dry-runs a small request to check its installed parser.

## Edge-window step report (`measurements[].step_resolution`)

Issue [#4773](https://github.com/2AMLogic/klayout-tools/issues/4773). `.tran`
takes one global `tmax`, so a switching-converter run that needs ~100 ps only
near each edge cannot ask for it, and a request cannot otherwise *verify* the
step the solver took there. `step_resolution` is the verification half: a
**report only** that never changes the solve.

```json
{"analysis": {"kind": "tran", "args": "1n 600u"},
 "measurements": [
   {"name": "edge_step", "unit": "s",
    "step_resolution": {"signal": "v(sw)", "level": 2.5, "edge": "either",
                        "window": "10n"},
    "limits": {"max": 1e-9}}]}
```

- **Form.** `step_resolution` is an object
  `{signal, level, window, edge?, from?, to?, max?}`. `signal`/`level`/`edge`/
  `from`/`to`/`max` behave as for `crossings` (`edge` defaults to `either`);
  `window` is the required positive half-width (seconds or a SPICE literal such
  as `"10n"`). Unknown keys, `step_resolution` beside any other value form,
  `optional: true`, and any `analysis.kind` other than `tran` are refused up
  front (exit 1). `engine: "xyce"` and `analysis_steps` are refused.
- **Method.** Each interpolated crossing of `level` is located; its gap is the
  largest `time[i] - time[i-1]` over the sample intervals overlapping
  `[t - window, t + window]` (an interval straddling the window boundary
  counts).
- **Value.** `value` is the overall largest gap in seconds, graded against
  `limits` like any scalar. An additive `step_resolution` sibling carries
  `{max_gap, crossings: [{time, max_gap}], count, truncated}` (the list is
  capped at `max`; `max_gap` covers every crossing).
- **Errors.** `status: "error"`, `value: null`, and a `code: "measurement"`
  diagnostic led by `[step_resolution_vector_missing]` (the signal did not
  resolve or its rawfile was unreadable) or `[step_resolution_no_crossings]`.
- **Backends.** Reduced in Python inside the corner run from a corner-local
  rawfile (`step_resolution_<k>.raw`), so `local`, `remote` and `batch` agree.
  The rawfile is removed once reduced, so a corner kept with
  `options.keep_artifacts: true` does not carry it; only one whose extraction
  failed stays, as evidence ([#8425](https://github.com/2AMLogic/klayout-tools/issues/8425)).
  It is a mandatory runner feature (`step_resolution`, first `klt` release
  segment `0.8.1`).

### Measured: what does bound the edge step?

Measured with ngspice-42, `klt sim --backend local`, on a pulse-driven RC
(`PULSE(0 1 100n 1n 1n 200n 400n)`, R = 1 k, C = 1 pF, `.tran 1n 1u`),
`window` = 5 ns, `level` = 0.5 on the input, five edges:

| Run | Largest gap near an edge |
|---|---|
| `args: "1n 1u"` (default `tmax`) | 1.0 ns at all five edges |
| `args: "1n 1u 0 100p"` (`tmax` = 100 ps) | 0.1 ns at all five edges |
| `args: "1n 1u 0 10n"` (loose `tmax`) | 9.76, 9.20, 7.15, 9.20, 7.15 ns |
| loose `tmax` + a PWL breakpoint helper source with corners at the first two edges | 8.76, 8.74, 9.99, 9.20, 7.15 ns |

`tmax` bounds the step everywhere (and so costs points everywhere). A PWL
helper source did **not** bound the edge step: at the two edges it covered the
gap only moved from 9.8/9.2 ns to 8.8/8.7 ns, and an uncovered edge was
unchanged. This is one small circuit; check your own deck with the
measurement rather than assuming either result transfers.

## Settled-window verdict (`measurements[].settled`)

Issue [#4780](https://github.com/2AMLogic/klayout-tools/issues/4780). A
switching-converter bench needs a "settled" verdict from a long `.tran`: the
last two windows of N clock cycles must agree on the mean of one node and the
peak of another. `settled` makes "not settled" a graded result instead of a
hand-rolled post-processor over `waveform.raw.json`.

```json
{"analysis": {"kind": "tran", "args": "10n 400u"},
 "measurements": [
   {"name": "settled",
    "settled": {"clock": "v(clk)", "level": 0.9, "edge": "rise", "cycles": 8,
                "mean": {"signal": "v(vout)", "tol_pct": 1.0},
                "peak": {"signal": "i(l1)",  "tol_pct": 5.0},
                "from": 1e-4},
    "limits": {"min": 1}}]}
```

- **Form.** `settled` is an object `{clock, level, cycles, mean, peak, edge?,
  from?}`. `clock`/`level`/`from` behave as for `cycle_mean` (`edge` is `rise`
  or `fall`, default `rise`); `cycles` is an integer >= 1; `mean` and `peak`
  are each `{signal, tol_pct}` with `tol_pct` a finite number >= 0 in percent.
  Unknown keys, `settled` beside any other value form, `optional: true`, and
  any `analysis.kind` other than `tran` are refused up front (exit 1).
  `engine: "xyce"` and `analysis_steps` are refused.
- **Windows.** A window is `cycles` consecutive clock cycles aligned on the
  clock edges; windows run back to back from `from` (default: the first edge).
  Only complete windows count. Each reports the time-weighted mean of
  `mean.signal` (as for `cycle_mean`) and the peak (maximum absolute value) of
  `peak.signal`.
- **Verdict.** Only the last two windows are compared:
  `|Δmean|/|mean| * 100 <= mean.tol_pct` and
  `|Δpeak|/|peak| * 100 <= peak.tol_pct`, the denominator being the last
  window's value. **Zero values:** if the last window's value is exactly 0 the
  delta is 0 when the previous window is identical and infinite otherwise;
  there is no absolute fallback, so a signal whose mean is ~0 never settles on
  its mean (judge it by its peak instead).
- **Value.** `value` is `1.0` when settled and `0.0` when not, graded against
  `limits` like any scalar, so "not settled" is a `fail`, not an error. An
  additive `settled` sibling carries `{settled, worst_delta_pct,
  mean_delta_pct, peak_delta_pct, windows_total, windows: [{t_start, t_end,
  mean, peak}]}`; `windows` keeps the last 100, and an infinite delta is
  `null`.
- **Errors.** `status: "error"`, `value: null`, and a `code: "measurement"`
  diagnostic led by `[settled_insufficient_windows]` (fewer than 3 complete
  windows: run the `.tran` longer or reduce `cycles`),
  `[settled_no_clock_crossing]` (the clock never crosses `level` at or after
  `from`) or `[settled_vector_missing]` (a signal did not resolve or its
  rawfile was unreadable).
- **Backends.** Reduced in Python inside the corner run from a corner-local
  rawfile (`settled_<k>.raw`), so `local`, `remote` and `batch` agree and no
  waveform artifact is needed. The rawfile is removed once reduced, so a corner
  kept with `options.keep_artifacts: true` does not carry it; only one whose
  extraction failed stays, as evidence ([#8425](https://github.com/2AMLogic/klayout-tools/issues/8425)). The measurement is part of the checkpoint
  fingerprint, so `options.resume` covers it. It is a mandatory runner feature
  (`settled`, first `klt` release segment `0.8.1`).

## Bisection / threshold search (`measurements[].search`)

Issue [#4121](https://github.com/2AMLogic/klayout-tools/issues/4121). A
"smallest drive that still flips the cell" margin (write margin, minimum trip
current, hold time) is a threshold search over one source value. It is one
graded scalar, computed on the worker inside the corner's single ngspice
process, so it runs unchanged on every backend and `limits`, `monte_carlo`
statistics and `klt yield` consume it like any measurement:

```json
{"analysis": {"kind": "op", "args": ""},
 "measurements": [
   {"name": "min_flip_drive_ua",
    "search": {
      "source": "Ibl", "lo": 0.0, "hi": 100e-6,
      "tol": 1e-7, "max_iter": 20,
      "analysis": {"kind": "tran", "args": "10p 5n"},
      "predicate": {"expr": "v(q) > 0.9*vdd", "at": "end"}},
    "unit": "A", "limits": {"min": 1e-6}}]}
```

- **Form.** `search` requires exactly one of `source` (a top-level
  independent `V`/`I` source) or `param` (a top-level `.param`; see
  "Searching a `.param`" below), `lo` < `hi`, `tol`, `max_iter`, `analysis` (`{kind, args}`, `kind` is
  `tran`, `dc` or `op`) and `predicate` (`{expr, at}`; `at` is `"end"`, the last
  point of the expression's vector). Optional: `direction` (`"rising"`, the
  default: predicate false at `lo` and true at `hi`; or `"falling"`) and
  `report` (`"boundary"`). The `expr` is an ngspice expression with a truth
  value; `<`, `<=`, `>`, `>=`, `==`, `!=` are rewritten to `lt`/`le`/`gt`/`ge`/
  `eq`/`ne` for you. Unknown keys, a second value form on the entry, duplicate
  measurement names, an `analysis.passes` or twoport analysis, and a `source`
  that is a `corners.supply_v` axis or has an explicit waveform (where `alter`
  has no effect) are refused up front (exit 1).
- **Bounds contract.** `max_iter` is required and capped at 64. Because the
  bracket halves each probe, validation also refuses a `max_iter` that cannot
  reach `tol` (`ceil(log2((hi - lo) / tol))` halvings), and a `tol` finer than
  the 6 significant digits ngspice's `alter` receives (`tol >= 1e-5 *
  max(|lo|, |hi|)`).
- **Method.** Both bracket ends are probed first; their predicate outcomes must
  differ. Each iteration probes the midpoint and keeps the half that still
  straddles the change. It stops when `hi - lo <= tol`. The loop is an ngspice
  `.control` `while` loop (`alter` + analysis + predicate per probe), one search
  per measurement, all probes in the corner's single ngspice process. Monotonic
  behaviour is **assumed**: only the endpoints are checked, so a non-monotonic
  predicate between them yields *a* boundary, not necessarily the nearest.
- **Value.** `value` is the midpoint of the final bracket, in the source's unit,
  graded against `limits` like any scalar. An additive `search` sibling carries
  `{source, direction, iterations, lo, hi, converged}`. The search runs after
  the corner's own `analysis` and its other measurements.
- **Errors.** A failure is `status: "error"`, `value: null`, and a
  `code: "measurement"` diagnostic whose message starts with a reason token --
  never a silent substitute or a pass:

  | Token | Meaning |
  |---|---|
  | `[search_bracket_invalid]` | the predicate has the same outcome at `lo` and `hi` |
  | `[search_probe_failed]` | a probe's analysis failed or the predicate vector did not resolve (check node names and `options.save_mode`) |
  | `[search_not_converged]` | `max_iter` was spent before `tol` (strict; there is no unconverged mode) |
  | `[search_no_result]` | the control block ended before the search reported |
- **Searching a `.param` (`param`).** A source declared with an explicit
  waveform (`PULSE`/`PWL`/`SIN`) cannot be searched with `source`, because
  `alter` has no effect on it. Quantities that live inside such a waveform -- a
  data-edge delay (setup/hold aperture), a pulse width -- are searched by
  declaring them as a `.param` and naming it in `param`. Each probe runs
  `alterparam <param> = <x>` and `reset` (which re-parses the deck so every
  expression reading the parameter is re-evaluated), then re-applies the
  corner's own `corners.params`, `save` and `corners.supply_v` lines, so it
  composes with corners and `monte_carlo`. It is still one ngspice process per
  corner. The report's `search` sibling carries `param` in place of `source`.
  Supplying both `source` and `param`, or neither, a `param` that is also a
  `corners.params` axis, and a malformed name are refused up front (exit 1);
  a name no `.param` declares is a `[search_probe_failed]` error with no value.
  A request carrying `param` needs a runner of 0.9.2 or later (a mandatory
  feature: an older runner is refused, never silently omitted).

  ```json
  {"netlist": "capture.spice",
   "analysis": {"kind": "tran", "args": "10p 5n"},
   "measurements": [
     {"name": "setup_aperture_s",
      "search": {
        "param": "td", "lo": 0.0, "hi": 2e-9, "tol": 1e-11, "max_iter": 20,
        "direction": "falling",
        "analysis": {"kind": "tran", "args": "10p 5n"},
        "predicate": {"expr": "v(q) > 0.9*vdd", "at": "end"}},
      "unit": "s"}]}
  ```

  with `.param td=1n` and `Vd d 0 PULSE(0 1 {td} 1p 1p 1 2)` in the netlist.
- **Not supported.** `analysis_steps[]` (refused by name; search inside a step is
  a follow-up) and `engine: "xyce"`. Multi-dimensional or non-monotone search
  and read/write-margin wrapper templates are out of scope.
- **Backends.** `local`, `local-parallel`, `remote` and `batch` all run `search`.
  It is a mandatory runner feature (`search`, first `klt` release segment
  `0.7.1`; `unreleased` in the table above): see "Mandatory features" under
  "Runner/client `klt` version skew". An older or unreadable runner refuses the
  request instead of omitting the measurement.

## Multi-pass AC acquisition (`analysis.passes`)

Issue [#3159](https://github.com/2AMLogic/klayout-tools/issues/3159), increment
1 of the dual-injection AC bench ([#2847](https://github.com/2AMLogic/klayout-tools/issues/2847)).
A Tian bench needs two AC executions at the *same* corner with a different
injection source active in each, and both complex result sets kept. An `ac`
`analysis` may carry `passes`; the base `kind`/`args` are shared:

```json
{"kind": "ac", "args": "dec 20 1 1e8",
 "passes": [
   {"name": "inj_v", "alter": [{"target": "VINJ", "value": 1}, {"target": "IINJ", "value": 0}]},
   {"name": "inj_i", "alter": [{"target": "VINJ", "value": 0}, {"target": "IINJ", "value": 1}]}]}
```

- Each pass has a unique `name` (`[A-Za-z_][A-Za-z0-9_]*`, case-insensitive) and
  a non-empty `alter` array of `{target, value, field?}`. `target`/`value` obey
  the `analysis_steps[].alter` rules (top-level `V`/`I`/`R`/`C`/`L` name, finite
  number; no `.param`, `corners.supply_v` or waveform-source targets).
  `field` is `"ac"` (default — the source's AC magnitude, `alter VINJ ac = 1`;
  `V`/`I` only) or `"dc"` (`alter R3 = 2k`).
- **Every pass must alter the same targets.** `alter` persists, so a pass that
  omitted one would inherit its predecessor's value and depend on pass order;
  such a request is refused. Passes run serially, in declaration order, inside
  one corner job, each in a fresh plot (`setplot new`). No operating-point
  reuse between passes is promised.
- Refused before any engine launch: duplicate/malformed passes, a non-`ac`
  analysis, any `measurements[]` entry other than `tian` or a plain `expr`
  (see "DC operating-point scalar" below), `options.waveforms` / `--plot`, `engine: "xyce"`,
  and an off-host runner older than `0.7.1` or of unknown version (the
  `dual_injection` mandatory gate, #3161, enforced even under
  `runner_version_check: "warn"`). Requests without `passes` are unchanged.
  On `backend: "remote"` / `"batch"` the worker runs the whole request and
  returns only the reduced scalar results; **rollout requires a runner image
  rebaked from `klt >= 0.7.1`** (deployment is not performed by this tool).

Each pass's complex result is written to `<corner_dir>/ac_pass_<k>.raw` and
decoded privately by `klayout_tools.sim_raw`; the public waveform JSON stays
magnitude-only. The corner gains an additive `passes` list of
`{name, status, points, raw}` (`raw` is the rawfile path only when
`options.keep_artifacts` is set, else `null`). A pass whose analysis did not
produce an AC plot is `status: "error"` with a `pass_failed` diagnostic, and
the corner grades `error`.

**DC operating-point scalar** ([#3771](https://github.com/2AMLogic/klayout-tools/issues/3771)).
Beside `tian` entries, a `measurements[]` entry with `expr` (the ordinary form:
one scalar ngspice expression, e.g. `"expr": "v(out)"`) is accepted under
`analysis.passes`. klt emits `op` before the first pass's `alter` set and
evaluates the expression in that operating-point plot, so it grades like any
`expr` scalar (`limits`, `plausible_range`, rollups, Monte Carlo statistics).
It reports the corner's bias **before any pass `alter`**: a pass that alters a
DC value (`field: "dc"`) does not move it. Every other form (`spice`,
`crossings`, `energy`, `cycle_mean`, `transfer`, `noise`) stays refused.

## Dual-injection stability metrics (`measurements[].tian`)

Issue [#3160](https://github.com/2AMLogic/klayout-tools/issues/3160), increment
2 of the dual-injection bench ([#2847](https://github.com/2AMLogic/klayout-tools/issues/2847)).
`tian` combines the complex results of two named `analysis.passes` into the
Tian return ratio and grades one scalar stability metric of it. A complete
request:

```json
{
  "netlist": "bench.spice",
  "analysis": {"kind": "ac", "args": "dec 50 10 1e8",
    "passes": [
      {"name": "inj_v", "alter": [{"target": "VINJ", "value": 1}, {"target": "IINJ", "value": 0}]},
      {"name": "inj_i", "alter": [{"target": "VINJ", "value": 0}, {"target": "IINJ", "value": 1}]}]},
  "measurements": [
    {"name": "pm", "unit": "deg", "limits": {"min": 45},
     "tian": {"voltage_pass": "inj_v", "current_pass": "inj_i",
              "tv": "v(tv)", "ti": "v(ti)", "metric": "phase_margin_deg"}},
    {"name": "peak", "unit": "dB", "limits": {"max": 3},
     "tian": {"voltage_pass": "inj_v", "current_pass": "inj_i",
              "tv": "v(tv)", "ti": "v(ti)", "metric": "max_gain_above_crossover_db"}}
  ]
}
```

- `tian` is a measurement form refused beside every other measurement form (an
  entry declares **exactly one** form; see "Measurements that are not `.meas`
  cards"). It requires `analysis.passes`; `voltage_pass` / `current_pass` must
  name entries of it (case-insensitive). Unknown keys, a malformed selector or
  an unknown `metric` are refused up front (exit 1). Measurement names must be
  unique. The pre-existing refusal of `measurements[]` beside `passes` still
  applies to every other form. Off-host (`remote` / `batch`) it is gated by
  `dual_injection` (minimum runner `0.7.1`; see "Mandatory features").
- **Selectors.** `tv` is read from the `voltage_pass` result and `ti` from the
  `current_pass` result. Each is a single-ended `v(node)` or `i(source)`
  (independent source current, as ngspice saves it) with one non-empty token
  and no whitespace, comma or parenthesis; matching is case-insensitive. The
  selected complex vector is taken **as is**: the bench must already deliver
  the return ratio of each injection (unit-magnitude stimulus, sign arranged
  for negative feedback, e.g. through a `-1` VCVS). Arbitrary expressions and
  differential selectors are not supported. With `options.save_mode:
  "netlist"` only vectors the netlist saves are available.
- **Series injection** (`series_injection` in place of `tv`/`ti`, issue
  [#3737](https://github.com/2AMLogic/klayout-tools/issues/3737)). The
  conventional Middlebrook/Tian bench does not save `Tv`/`Ti`: each is a
  quotient of two phasors, which no linear element or `B` source can build in an
  AC analysis. Declare the bench instead and klt forms `T` itself:

  ```json
  "tian": {"voltage_pass": "inj_v", "current_pass": "inj_i",
           "series_injection": {"load_node": "b", "source": "vinj"},
           "metric": "phase_margin_deg"}
  ```

  Required bench: a 0 V series source `Vinj a b` (`+` on the driver node `a`,
  `-` on the load node `b`; `load_node` is `b`, `source` is `Vinj`) and a shunt
  current source `Iinj 0 b` driving the load node (current *into* `b`), both
  with `AC 0` in the netlist. The voltage pass alters `Vinj` to unit `ac` and
  `Iinj` to `0`; the current pass the reverse (non-unit stimulus magnitudes are
  not supported). klt reads `v(b)` from `voltage_pass` and `i(vinj)` from
  `current_pass` and forms, per sample, `x = -v(b)`, `y = i(vinj) + 1`,
  `T = 1/(x + y) - 1`. Identity: `Tv = -v(a)/v(b)`, `Ti = -i(vinj)/(i(vinj)+1)`
  give `x = 1/(1+Tv)`, `y = 1/(1+Ti)` and
  `1 + T = (1+Tv)(1+Ti)/(Tv+Ti+2) = 1/(x+y)`, so nothing is divided by `v(b)`.
  `series_injection` takes exactly `load_node` and `source` (one token each,
  case-insensitive); it is mutually exclusive with `tv`/`ti`, and an entry with
  neither form is refused. The same metrics, error codes and numerics apply;
  `tian_singular_denominator` here means `|x + y| <= 1e-9 * (|x| + |y|)`. The
  runner gate is unchanged (`dual_injection`, `0.7.1`): an older runner rejects
  the unknown key outright rather than ignoring it.
- **Formula.** Per frequency sample `T = (Tv*Ti - 1) / (Tv + Ti + 2)`. `T` is
  then reduced with the same numerics as `transfer` (#2922): the
  negative-feedback convention, log-frequency interpolation, first falling
  0 dB crossing, unwrapped phase.
- **Metrics** (`value` is graded like any scalar):

  | `metric` | Unit | Definition |
  | -------- | ---- | ---------- |
  | `unity_crossing_hz` | Hz | First falling 0 dB crossing of `T`. |
  | `phase_at_unity_deg` | deg | Unwrapped phase of `T` there. |
  | `phase_margin_deg` | deg | `180 + phase_at_unity_deg`. |
  | `gain_margin_db` | dB | Minus the dB magnitude where the unwrapped phase first crosses -180 deg downward. |
  | `max_gain_above_crossover_db` | dB | Largest sampled `20*log10 \|T\|` over the closed interval `[unity_crossing_hz, f_max]`: the crossover itself counts (0 dB), so the value is never negative; `0` means the gain never climbs back above 0 dB past the crossover. |

  Four further reductions of the same `T` vector
  ([#3771](https://github.com/2AMLogic/klayout-tools/issues/3771)):

  | `metric` | Unit | Definition |
  | -------- | ---- | ---------- |
  | `phase_crossover_hz` | Hz | Frequency of the first downward -180 deg crossing of the unwrapped phase, the crossing `gain_margin_db` is read at (same unavailable reasons as `gain_margin_db`). |
  | `rising_unity_crossing_hz` | Hz | First *rising* 0 dB crossing above the first falling one (the unity crossing). Unavailable as `no_rising_unity_crossing` when the loop only rolls off, with the unity metric's own reason when there is no unity crossing, and as `invalid_samples` when a gap precedes it. Existence alone: use the entry's available/unavailable status. |
  | `peak_above_crossover_db` | dB | **Signed** largest sampled `20*log10 \|T\|` over the samples in `[start, f_max]`, with no zero floor and no injected crossover sample: negative for a monotonic roll-off. `start` is `from_hz`, else `from_ratio * unity_crossing_hz`, else `unity_crossing_hz`. Unavailable when `start` needs the unity crossing and it is unavailable, when no sample is at or above `start` (`no_samples_in_range`), or for an invalid sample in the interval (`invalid_samples`). |
  | `low_frequency_gain_db` | dB | `20*log10 \|T\|` of the first **valid** sample (the DC-gain proxy; `no_valid_samples` when there is none). |

  `from_ratio` / `from_hz` (a finite number `> 0`, not a boolean) are accepted
  only with `peak_above_crossover_db`; declaring both is a request error.
  `max_gain_above_crossover_db` and the five earlier metrics are unchanged.

  All-crossing margins and Nyquist encirclement (#3088) are not offered for
  `tian`.
- **Errors never pass a limit.** Each is `status: "error"`, `value: null`, no
  `tian` member, and a `code: "measurement"` diagnostic starting with a
  `[<reason>]` token: `tian_pass_missing` (a named pass failed or is absent),
  `tian_vector_missing` (selector not in that pass's saved vectors),
  `tian_grid_invalid` (frequencies not finite, positive and strictly
  increasing), `tian_grid_mismatch` (the two passes' grids differ in length or
  in any value -- compared exactly, **never resampled**),
  `tian_invalid_samples` (a non-finite `Tv`/`Ti`/`T` sample),
  `tian_singular_denominator` (`|Tv + Ti + 2| <= 1e-9 * (|Tv| + |Ti| + 2)` at
  any sample; the first index is reported) and `tian_metric_unavailable` (no
  falling crossing / no -180 deg crossing, or, for
  `max_gain_above_crossover_db`, an invalid sample above the crossover; the
  reason follows in parentheses).
- **Cache.** Within a corner, `T` is formed and reduced once per
  `(voltage_pass, current_pass, tv, ti)` tuple (selectors case-folded; a
  `series_injection` entry is a different tuple even when its names coincide)
  and shared by every entry using it.

The response entry is an ordinary `corners[].measurements[]` object plus an
additive `tian` member echoing `{voltage_pass, current_pass, tv, ti, metric}`
(`series_injection` in place of `tv`/`ti` for that form; plus `from_ratio` /
`from_hz` when given; no `schema_version` bump -- new tokens and echo keys are
additive per `docs/json-contract.md`). An off-host runner older than the
release carrying the new tokens rejects them as an unknown `tian.metric`. Limits, `plausible_range`, rollups and Monte Carlo
statistics apply to `value` as for any scalar.

## Source energy over a transient window (`measurements[].energy`)

Issue [#3033](https://github.com/2AMLogic/klayout-tools/issues/3033). Energy
and standby-power studies need what an independent source exchanged over a
window. With `spice`/`expr` that takes three behavioural `B` sources and four
`.meas ... INTEG` cards per source. One `energy` declaration returns it
instead:

```json
{
  "name": "e_vdd",
  "energy": {"source": "vdd", "voltage": "v(a)", "from": "5n", "to": "34n"}
}
```

| Key       | Required | Meaning |
| --------- | -------- | ------- |
| `source`  | yes      | Name of an independent voltage source in the deck (`"vdd"`); its current is read as `i(vdd)`. |
| `voltage` | yes      | One-line ngspice vector for the source's positive-terminal voltage relative to ground (`"v(a)"`). |
| `from`/`to` | no     | Window in seconds, a number or SPICE time literal. Default: the whole transient. Must lie inside the `tran` analysis and `from < to`. |

`energy` is a measurement form refused beside every other measurement form (an
entry declares **exactly one** form; see "Measurements that are not `.meas`
cards"). It requires `analysis.kind: "tran"`. Unknown keys, a missing
`source`/`voltage`, a malformed or inverted window, or a window outside
`analysis.args` are refused up front (`SimError`, exit 1). Optional `unit`,
`limits`, `plausible_range` and `k_sigma` apply to `value` (the net energy).

### Response

An ordinary `corners[].measurements[]` entry plus one additive member (no
`schema_version` bump):

```json
{
  "name": "e_vdd",
  "value": 8.0e-11,
  "unit": null,
  "status": "pass",
  "margin": null,
  "energy": {"net": 8.0e-11, "gross": 8.0e-11, "recovered": 0.0,
             "charge": -8.0e-11, "from": 1e-08, "to": 9e-08}
}
```

- `value` is the **net energy in joules**, so `limits`, `plausible_range` and
  Monte Carlo statistics grade it like any scalar. A source that does not
  resolve gives `status: "error"`, `value: null`, no `energy` member and a
  `code: "measurement"` diagnostic; other measurements are unaffected.
- **Sign convention.** SPICE reports a source's current as positive *into its
  positive terminal*, so the power the source *delivers* is `p = -v * i`.
  `gross` = integral of `max(p, 0)` (delivered), `recovered` = integral of
  `max(-p, 0)` (returned to the source: ideal sources and discharging
  capacitors do this, and `net` alone hides it), `net = gross - recovered`,
  `charge` = integral of `i`. For a DC source `net = -V * charge`.
- **Average power / standby power** is not computed; divide `net` by `to -
  from`.

### Integration method

`p` is sampled at the simulator's timepoints and taken piecewise linear
between them; the window edges are interpolated, and a segment that changes
sign is split at the zero, so `gross` and `recovered` are exact for that
model. The product of two sampled vectors is not itself linear between
samples, so the result differs from the true integral by O(timestep^2); it is
a trapezoidal estimate, not an exact value.

### What `klt sim` generates

After the analysis, each `energy` entry adds

```
let __klt_en_<k>_v = <voltage>
let __klt_en_<k>_i = i(<source>)
write <corner_dir>/energy_<k>.raw __klt_en_<k>_v __klt_en_<k>_i
```

to the generated `.control` block, and `klt sim` reduces those small rawfiles
inside the corner run. So `options.keep_artifacts: false` and `remote`/`batch`
workers work with no waveform artifact, and a request without `energy`
generates a byte-identical deck. Each rawfile is removed once it is reduced, whatever `options.keep_artifacts`
is, so a kept corner does not carry it ([#8425](https://github.com/2AMLogic/klayout-tools/issues/8425));
only a rawfile whose extraction failed stays, as the evidence behind its
`measurement` diagnostic.

> **Warning: do not scale a hand-written power node.** Hand-building a
> behavioural power node scaled to keep femtowatt hold power above `vntol`
> (e.g. `v = -v(a)*i(vs)*1e12`, power in pW) made ngspice fail at the
> *initial* timepoint (`Timestep too small; initial timepoint: trouble with
> node "<power node>"`), with and without `uic`; the unscaled node (W)
> converged. `energy` adds no behavioural nodes, so it cannot hit this; prefer
> it over hand-written `B` sources.

### Not supported

- `engine: "xyce"` (exit 1): the dump is ngspice `.control` commands.
- Inside `analysis_steps[]` (exit 1): no per-step energy is implemented.
- AC/noise/DC analyses; one window per entry.

## Worst voltage stress over a settled window (`measurements[].stress`)

Issue [#4592](https://github.com/2AMLogic/klayout-tools/issues/4592). A device
rating check needs the worst `|V|` across a node pair *after* the edge-charging
transient has settled. One `stress` declaration returns it, graded against an
explicit rating in `limits`:

```json
{
  "name": "vstress_md1",
  "stress": {"a": "d1", "b": "s1", "from": "20n", "to": "90n"},
  "unit": "V",
  "limits": {"max": 5.5}
}
```

| Key         | Required | Meaning |
| ----------- | -------- | ------- |
| `a`         | yes      | Circuit node name (`"d1"`), read as `v(d1)`. |
| `b`         | no       | Reference node. Default: ground, i.e. `|v(a)|`. |
| `from`/`to` | no       | Window in seconds, a number or SPICE time literal. Default: the whole transient. Must lie inside the `tran` analysis and `from < to`. |

`stress` is a measurement form refused beside every other measurement form (an
entry declares **exactly one** form; see "Measurements that are not `.meas`
cards"). It requires `analysis.kind: "tran"`. Unknown keys, a missing `a`, a
malformed or inverted window, or a window outside `analysis.args` are refused
up front (`SimError`, exit 1). Optional `unit`, `limits`, `plausible_range`
and `k_sigma` apply to `value`. Declare one entry per node pair.

### Response

An ordinary `corners[].measurements[]` entry plus one additive member (no
`schema_version` bump):

```json
{
  "name": "vstress_md1",
  "value": 4.93,
  "unit": "V",
  "status": "pass",
  "margin": 0.57,
  "stress": {"from": 2e-08, "to": 9e-08, "peak_time": 3.1e-08}
}
```

- `value` is the **maximum of `|v(a) - v(b)|` over the window**, in volts, so
  `limits`, `plausible_range`, per-corner pass/fail, `margin` and Monte Carlo
  statistics grade it like any scalar. `limits.max` exceeded in a corner
  gives that measurement and corner `fail` with a negative `margin`.
- The difference is sampled at the simulator's timepoints and taken piecewise
  linear between them; the window edges are interpolated, so a window with no
  interior sample still has a value. Samples outside the window are ignored.
- A node that does not resolve gives `status: "error"`, `value: null`, no
  `stress` member and a `code: "measurement"` diagnostic; other measurements
  are unaffected.
- The rating is not read from the PDK model card; give it in `limits.max`.

For a whole-run worst case, `measurements[].expr` such as
`vecmax(abs(v(d)-v(s)))` with `limits` remains an equally valid alternative.

### What `klt sim` generates

After the analysis, each `stress` entry adds

```
let __klt_vs_<k> = v(<a>) - v(<b>)
write <corner_dir>/stress_<k>.raw __klt_vs_<k>
```

to the generated `.control` block, and `klt sim` reduces those small rawfiles
inside the corner run, so `options.keep_artifacts: false` and `remote`/`batch`
workers need no waveform artifact. A request without `stress` generates a
byte-identical deck. Each rawfile is removed once it is reduced, whatever `options.keep_artifacts`
is, so a kept corner does not carry it ([#8425](https://github.com/2AMLogic/klayout-tools/issues/8425));
only a rawfile whose extraction failed stays, as the evidence behind its
`measurement` diagnostic.

### Not supported

- `engine: "xyce"` (exit 1): the dump is ngspice `.control` commands.
- Inside `analysis_steps[]` (exit 1): no per-step stress is implemented.
- AC/noise/DC analyses; one window per entry.

## Several solves per corner (`analysis_steps[]`)

The scalar `analysis` runs **one** analysis per corner. Many analog figures of
merit are defined *across* two or more solves of the same corner, with a
source changed between them and the reported number computed over the
results: a load-regulation `out(load_lo) - out(load_hi)`, a line sensitivity
`d(out)/d(in)` between two supply points, a ratio of two DC solves. The only
way to get these used to be a hand-written `.control` loop. That also meant
the grid could not use any `klt sim` backend, `remote` and `batch` included,
because a deck that is not a request cannot be shipped as one
([#2482](https://github.com/2AMLogic/klayout-tools/issues/2482)).

`analysis_steps[]` is an additive alternative to `analysis` (declare exactly
one of the two). Each step has a stable unique name, an analysis, optional
source overrides applied before its solve, and its own measurements. The
top-level `measurements[]` then become **derived** expressions over
step-qualified results, graded through `limits` like any other measurement.
`klt` composes the deck itself. There is no raw `.control` escape hatch.

A transient step can measure the eye on its own waveform. Save this circuit
as `eye.sp` and the request below as `steps.json`, then run
`klt sim steps.json --backend local --format json`.

```spice
Vpattern data 0 PULSE(0 1 0 100p 100p 900p 2n)
Vrail rail 0 1
Breceive rx 0 V=V(data)*V(rail)
Rload rx 0 1k
```

```json
{
  "netlist": "eye.sp",
  "options": {"ngspice_init": []},
  "analysis_steps": [
    {"name": "low", "analysis": {"kind": "tran", "args": "10p 8n"},
     "alter": {"Vrail": 1},
     "measurements": [{"name": "opening", "unit": "V", "eye": {
       "signal": "v(rx)", "ui": "1n", "uis": 6, "from": "1n", "phase": "500p"}}]},
    {"name": "high", "analysis": {"kind": "tran", "args": "10p 8n"},
     "alter": {"Vrail": 2},
     "measurements": [{"name": "opening", "unit": "V", "eye": {
       "signal": "v(rx)", "ui": "1n", "uis": 6, "from": "1n", "phase": "500p"}}]}
  ]
}
```

`low.opening` measures 1 V and `high.opening` measures 2 V. Both report a
folded width of 1 ns. Each result records its step. A failed solve returns a
null measurement for that step. Python reduces these waveforms after
ngspice finishes, so a deck expression or a later step's analysis arguments
can reference only measurements computed within ngspice.

Worked example: a two-point load-regulation figure:

```json
{
  "netlist": "reg.spice",
  "analysis_steps": [
    {
      "name": "light",
      "analysis": { "kind": "op", "args": "" },
      "alter": { "RL": 1000 },
      "measurements": [{ "name": "vout", "expr": "v(out)", "unit": "V" }]
    },
    {
      "name": "heavy",
      "analysis": { "kind": "op", "args": "" },
      "alter": { "RL": 100 },
      "measurements": [{ "name": "vout", "expr": "v(out)", "unit": "V" }]
    }
  ],
  "measurements": [
    {
      "name": "load_reg",
      "expr": "light.vout - heavy.vout",
      "unit": "V",
      "limits": { "max": 0.3 }
    }
  ]
}
```

A line sensitivity has the same shape: alter the input source (`"alter":
{"VIN": 3.0}` / `{"VIN": 3.3}`) and divide, as in `"expr": "(hi.vout -
lo.vout) / 0.3"`.

A PWL-declared stimulus (`Vx n 0 dc 0 pwl(0 0 1u 0 2u 3.3 1 3.3)`) is
retargeted per step with the PWL form, so independent cold-start points can
differ in the high level of the enable without one request per point:

```json
"analysis_steps": [
  {"name": "v33", "analysis": {"kind": "tran", "args": "10n 3u"},
   "alter": {"Vx": {"pwl": [0, 0, 1e-6, 0, 2e-6, 3.3, 1, 3.3]}}},
  {"name": "v18", "analysis": {"kind": "tran", "args": "10n 3u"},
   "alter": {"Vx": {"pwl": [0, 0, 1e-6, 0, 2e-6, 1.8, 1, 1.8]}}}
]
```

which emits `alter @Vx[pwl] = [ 0 0 1e-06 0 2e-06 3.3 1 3.3 ]` before the
first solve and the 1.8 V vector before the second.

### Request rules

Every rule below is checked **before any corner is dispatched** (application
error, exit 1).

- **Steps.** `analysis_steps` is a non-empty array. A one-step sequence is
  valid. Each step is `{name, analysis: {kind, args}, alter?,
  reset?, measurements?}`.
  - `name` must match `[A-Za-z_][A-Za-z0-9_]*` and be unique
    (case-insensitive).
  - `analysis.kind` must be one of `op`, `dc`, `ac`, `tran`, `noise`, `sp`,
    `tf`, `pz`, or `sens`. A kind may repeat across steps.
  - `analysis.args` is a single-line string with no `{...}` brace
    references (see "Failure classification" below).
- **`alter`** maps a top-level source or passive element (`V`/`I`/`R`/`C`/`L`
  name) to a finite number. The overrides are applied as `alter` commands
  before that step's solve, in declaration order.
  - A source the netlist declares with a `pwl(...)` waveform takes a PWL
    vector instead: `"alter": {"VEN": {"pwl": [t0, v0, t1, v1, ...]}}` (an
    even-length flat list of finite numbers, at least two points, times
    non-decreasing; a repeated time is a step edge). It is emitted as
    `alter @VEN[pwl] = [ t0 v0 t1 v1 ... ]` before that step's solve, so
    each step can run its own stimulus. The form is refused for any target
    that is not a `pwl`-declared source (a DC, PULSE or SIN source, or a
    passive).
  - Overrides are **cumulative**, as in ngspice: a later step sees an
    earlier step's value unless it alters the element again. Without
    `reset` (below), steps share circuit **and** solver state (each solve
    starts from the previous one's solution).
  - **`"<SRC>.ac": <number>`** sets a source's **AC magnitude** instead of its
    DC value, emitted as `alter <SRC> ac = <number>` before that step's
    analysis (e.g. `{"VDM.ac": 1, "VCM.ac": 0}` for a differential-drive vs.
    common-mode-drive pair of `ac` steps). Plain `"<SRC>": n` keeps meaning
    DC; `VDM` and `VDM.ac` may both appear in one step. Only `V`/`I` sources
    take the suffix, the target must be an element of the netlist, and AC
    overrides are cumulative like DC ones. The `corners.supply_v` and
    transient-waveform refusals below protect the DC value and do not apply
    to `.ac`.
  - Refused:
    - a hierarchical or device-parameter target, or any key suffix other
      than `.ac`;
    - a target repeated within one step;
    - a target that is also a `corners.supply_v` key, because the step would
      silently replace the corner's own value;
    - a scalar value for a source declared with an explicit transient
      waveform, where `alter` has no effect (use the `{"pwl": [...]}` form
      for a PWL source; the same rule as the supply axis,
      [#2706](https://github.com/2AMLogic/klayout-tools/issues/2706));
    - a name the netlist declares only as a top-level `.param` (no element
      of that name), where `alter` also has no effect -- the same rule and
      the same lexical limits as the supply axis
      ([#2867](https://github.com/2AMLogic/klayout-tools/issues/2867)).
- **`reset`** (optional boolean, default `false`;
  [#3103](https://github.com/2AMLogic/klayout-tools/issues/3103)): `true`
  starts the step from a freshly parsed circuit, so independent
  configurations of one analysis can share a request (one job, not one per
  configuration). A non-boolean value is refused by name.
  - Isolation contract: a reset step is fully determined by the corner's
    `supply_v` plus its own `alter`. Earlier steps' `alter`s and solver state
    do not carry in.
  - ngspice `reset` reverts every `alter` and drops the saved set, so the deck
    re-emits, in order: `reset`, `save all` (under the same condition as the
    corner prefix), the corner's `supply_v` `alter`s, then the step's own
    `alter`s.
  - Earlier steps' plots stay readable, so `<step>.<name>` references and
    derived measurements across a reset step keep working.
  - `reset: true` on the first step is accepted and has no effect on results.
  - Decks without any `reset` are unchanged. Like any new request field it
    needs a runner with a matching `klt` version on the `remote`/`batch`
    backends.
- **Step measurements** use the same two forms as the top level, and each
  is evaluated against **that step's own solve**:
  - `expr`: any ngspice expression reducing to one real scalar. It may also
    read an **earlier** step's result as `<step>.<name>`.
  - `spice`: a `.meas` card whose type matches the step's `kind` and whose
    card name equals the measurement `name`. It runs as a `meas` control
    command right after that step's analysis. It may declare `on_unreached:
    "null"`: a target the step's completed analysis never reaches then
    grades `not_reached` under the qualified name, on evidence scoped to
    that step's own log region — see
    [Unreached `.meas` targets](#unreached-meas-targets-measurementson_unreached).
  - `noise`: on a `"noise"` step, an input- or output-referred spot density
    (`at_hz`) or band-integrated rms (`band_hz`) evaluated over that step's
    captured spectrum plot — see
    [Noise-spectrum measurements](#noise-spectrum-measurements-measurementsnoise).

  Names follow the `expr` naming rule and are unique within the step. In the
  response, a step measurement is reported as `<step>.<name>` (e.g.
  `light.vout`).

  A step-scoped `expr` can also read a **branch current** in ngspice's own
  vector spelling: `<name>#branch` for a top-level source or inductor, and
  `<type>.<scope>.<name>#branch` for one inside a subcircuit instance. That
  second form carries two dots, but the `#branch` suffix marks it a simulator
  vector rather than a `<step>.<name>` or `<step>.spectrum.<vector>` reference
  (step and measurement names never contain `#`), so indexing, unary negation
  and scaling reach the deck intact. With `VIN in 0 1`, `X1 in sense` and a
  `.subckt sense in` holding `Vsense tap in 0` and `Rload tap 0 1k`, the
  load's 1 mA flows through `Vsense` against the direction ngspice defines a
  branch current in, so the vector reads −1 mA at `VIN = 1 V`. This
  measurement, in a step named `main` with `"kind": "dc"` and
  `"args": "VIN 1 2 1"`, reads the first sweep point, reports
  `main.branch_ua` = `1000` and grades like any other step measurement:

  ```json
  {
    "name": "branch_ua",
    "expr": "-v.x1.vsense#branch[0]*1e6",
    "unit": "uA",
    "limits": {"min": 999, "max": 1001}
  }
  ```

  For an `op` step, use `-v.x1.vsense#branch*1e6`: ngspice 42 rejects
  indexing a one-point vector, while ngspice 47 accepts `[0]` there too.

  A colon can appear in an instance or source name, as in
  `v.xadc:1.vsense:tap#branch`. For a name containing a minus sign, quote the
  whole vector and put the index outside the quotes. For instance `Xadc-1`,
  the JSON field is `"expr": "-\"v.xadc-1.vsense#branch\"[0]*1e6"`.

  A branch current is read in the step whose solve produced it. A derived
  (top-level) `expr` runs in a fresh plot, so it must reach the value through
  a `<step>.<name>` result instead.

  <a id="trig-targ-clause-delays"></a>On a transient `TRIG`/`TARG` card, each
  clause starts its own crossing count. A trailing `td=4n` delays only the
  target count. For example, with
  `Vx x 0 PULSE(0 1 1n 100p 100p 2n 5n)`, `Rx x 0 1k`, and a transient
  step with `"args": "20p 20n"`, the first rising crossing of 0.2 V after
  4 ns occurs at 6.02 ns. The corresponding 0.8 V crossing is at 6.08 ns.

  | Placement of `td=4n` | Trigger at 0.2 V | Target at 0.8 V | Target minus trigger |
  | --- | ---: | ---: | ---: |
  | Target clause only | 1.02 ns | 6.08 ns | 5.06 ns |
  | Trigger clause only | 6.02 ns | 1.08 ns | −4.94 ns |
  | Both clauses | 6.02 ns | 6.08 ns | 60 ps |

  The first two intervals pair crossings from different pulses. To measure
  a single edge, put the delay on both clauses. This step's `measurements`
  array also checks the result with two independent `WHEN` cards. The last
  entry reads their earlier results by bare name within the same step.

  ```json
  [
    {"name":"both", "spice":".meas tran both trig v(x) val=0.2 rise=1 td=4n targ v(x) val=0.8 rise=1 td=4n"},
    {"name":"t20", "spice":".meas tran t20 when v(x)=0.2 rise=1 td=4n"},
    {"name":"t80", "spice":".meas tran t80 when v(x)=0.8 rise=1 td=4n"},
    {"name":"dt", "expr":"t80 - t20"}
  ]
  ```

  **Do not name a step measurement after a node a later measurement in the
  same step reads.** ngspice stores a measurement's result in the step's plot
  as a vector named after the measurement, so such a name replaces that
  node's waveform with a one-point scalar, and a later `v(<node>)` read then
  fails with `out of interval` (or, for an `expr`, silently reduces the
  scalar to a wrong value). `klt sim` refuses that request up front, naming
  both measurements and the node
  ([#5446](https://github.com/2AMLogic/klayout-tools/issues/5446)). Only
  voltage-family reads of an **earlier** sibling collide: a card reading
  `v(a)` while itself named `a` reads the node before it binds, and `i(a)`
  resolves to `<src>#branch`.
- **Derived measurements**: the top-level `measurements[]`.
  - Each must be an `expr`. A file-scope `.meas` card would run after every
    analysis, so it is refused; put it in the matching step instead.
  - Each must reference at least one `<step>.<name>` result.
  - It may also name an **earlier** derived measurement by its bare name
    (a dependency chain).
  - A bare step-measurement name without its `<step>.` qualifier is refused
    with a hint.
  - A `derive` entry (issue #7184) is accepted here and is no deck line: its
    `from` names a `<step>.<name>` result -- see
    [Cross-corner derived measurement](#cross-corner-derived-measurement-measurementsderive).
    Inside a step's own `measurements[]` it is refused, as is a derived
    `expr` that names a `derive` entry.
- **Derived sweep windows.** A step's `analysis.args` may contain
  `${<expr>}` placeholders over earlier steps' scalar results, so a second
  sweep can be centred on a feature a first one located
  ([#3055](https://github.com/2AMLogic/klayout-tools/issues/3055)):
  `"args": "VIN ${coarse.edge - 0.5} ${coarse.edge + 0.5} 0.25"`.
  - Each `<expr>` must reference at least one `<step>.<measurement>` of an
    **earlier** step; unknown, forward and self references are refused, as is
    a reference to an `intermediate` (it may be non-scalar).
  - The deck `let`s each expression into a scalar in the step's fresh plot
    and the analysis line reads it with `$&`, so the window is computed at
    full precision inside ngspice. The step's `args` in the report stay the
    request text.
  - If a referenced result produced no value in a corner (its step failed, or
    the expression was not a scalar), the dependent step is reported failed
    with `derived_input_unavailable` and its results are never graded.
- **Intermediates.** A step or top-level `expr` measurement with
  `"intermediate": true` is `let` only: later `expr` entries may use it (by
  bare name inside the step, `<step>.<name>` elsewhere), but it is not
  printed, graded, or reported, and does not count toward `limits` coverage.
  It must be an `expr` and may not declare `limits` or `plausible_range`;
  it is refused on the scalar `analysis` form. Use it to name a vector stage
  (a per-segment slope, a mask) instead of repeating the expression.
- **References** must point backwards. An unknown step, an unknown
  measurement, a forward reference, and a self-reference are each refused,
  as is a step measurement that reads its own or a later step.
- **Ambiguous names.** Step results print to the log as `<step>__<name>`;
  derived results print under their own names. Two results that would print
  under the same key (case-insensitive) are refused.
- **Unsupported options are refused by name.** `options.waveforms` and
  `--plot` are refused because the waveform artifact captures one analysis.
  `engine: "xyce"` is refused (see "Xyce engine" above). Nothing in a step
  sequence is silently ignored.
  - `options.fail_fast_probe` and the timeout preflight still apply only to
    a scalar `tran` analysis. For a step sequence they do nothing, as they
    already do for any non-`tran` scalar analysis.

### What `klt sim` generates

Each corner gets one deck with one `.control` block, and the steps run in
declaration order. The block starts with the usual `save all` and the
corner's `alter` cards. The deck generated for the example above:

```
.control
save all
alter RL=1000
setplot new
echo klt_step_begin 0 $curplot
op
echo klt_step_end 0 $curplot
set klt_plot_0 = $curplot
let vout = v(out)
let light__vout = vout
print light__vout
alter RL=100
setplot new
echo klt_step_begin 1 $curplot
op
echo klt_step_end 1 $curplot
set klt_plot_1 = $curplot
let vout = v(out)
let heavy__vout = vout
print heavy__vout
setplot new
let load_reg = {$klt_plot_0}.vout - {$klt_plot_1}.vout
print load_reg
quit
.endc
```

### Worked example: CMRR over a Monte Carlo draw

Two `ac` steps drive the same sampled circuit differentially and then
common-mode, so each sample's `cmrr_db` pairs two sweeps of the *same*
devices (`alter ... ac` retargets the excitation; one deck, one draw):

```json
{
  "netlist": "ota.spice",
  "analysis_steps": [
    {
      "name": "dm",
      "alter": { "VDM.ac": 1, "VCM.ac": 0 },
      "analysis": { "kind": "ac", "args": "dec 1 1k 10k" },
      "measurements": [{ "name": "gain", "expr": "mag(v(out))[0]" }]
    },
    {
      "name": "cm",
      "alter": { "VDM.ac": 0, "VCM.ac": 1 },
      "analysis": { "kind": "ac", "args": "dec 1 1k 10k" },
      "measurements": [{ "name": "gain", "expr": "mag(v(out))[0]" }]
    }
  ],
  "measurements": [
    { "name": "cmrr_db", "expr": "20*log10(dm.gain/cm.gain)", "unit": "dB" }
  ],
  "monte_carlo": { "n": 3, "seed": 1, "vary": "mismatch" }
}
```

Each sample reports distinct `dm.gain`, `cm.gain` and `cmrr_db` values, and
`cmrr_db` appears in `monte_carlo` with `mean`/`sigma` like any measurement.

Each part guards against a plausible but wrongly paired number:

- **`setplot new` before each solve.** A failed analysis then leaves an empty
  plot current, so the step's measurements find no vectors instead of
  silently reading the previous step's solve.
- **The `echo` markers** record whether the analysis produced its own plot.
  Step failure is read from these markers, not guessed from measurements.
- **Plot-qualified references.** A step-qualified reference
  (`light.vout`) becomes ngspice's own plot-qualified vector
  (`{$klt_plot_0}.vout`), so it always reads that step's own solve, never a
  printed and rounded copy of an `expr` result. The one exception is a
  step-scoped `.meas` card: ngspice stores the `meas` result as a seven
  significant digit vector, so a reference to a card reads that rounding
  ([Measurement output precision](#measurement-output-precision-measureprec--numdgt),
  [Step-scoped `.meas` cards](#step-scoped-meas-cards-analysis_steps)).
- **Unique log keys.** Each step result is copied to `<step>__<name>`, so two
  steps that both measure `vout` are harvested separately.
- **Derived expressions run last**, in a fresh empty plot. A bare node
  reference such as `v(out)` therefore cannot resolve against whichever step
  ran last.

### Response

The report keeps the existing measurement vocabulary (`value`, `unit`,
`status`, `margin`, `limits`, `worst_case`, Monte Carlo statistics). Three
fields are added, and they appear only for an `analysis_steps[]` request:

- `step` on each step-scoped measurement entry, naming its source step;
- `derived_from` on any entry computed from other results, listing their
  `name`s;
- `corners[].steps[]`: one `{name, kind, status: "ok"|"error"}` per step.

From the example run (ngspice 46):

```json
"measurements": [
  { "name": "light.vout", "value": 3.267327, "unit": "V", "status": "pass", "margin": null, "step": "light" },
  { "name": "heavy.vout", "value": 3.0, "unit": "V", "status": "pass", "margin": null, "step": "heavy" },
  { "name": "load_reg", "value": 0.2673267, "unit": "V", "status": "pass", "margin": 0.0326733,
    "derived_from": ["light.vout", "heavy.vout"] }
],
"steps": [
  { "name": "light", "kind": "op", "status": "ok" },
  { "name": "heavy", "kind": "op", "status": "ok" }
]
```

**Failure propagation is decided by `klt`, never inferred from ngspice
output:**

- **A failed step** gets `steps[].status: "error"` and one `step_failed`
  diagnostic. Its own measurements are reported `value: null`, `status:
  "error"`.
- **A result whose input has no value** (a failed step, or an earlier
  measurement that produced none) is **not graded**. It reports
  `status: "error"` with a `derived_input_unavailable` diagnostic naming the
  missing inputs. A dependent figure is never graded as a pass or fail from a
  partial set of inputs.
- **A derived expression that itself failed** after all its inputs were
  available (for example, a division by zero) reports an ordinary
  `measurement` diagnostic. This keeps "an input step failed" distinct from
  "the expression failed".
- **Independent evidence stays inspectable.** Every other step's results in
  the same corner keep their values. Steps after a failed one still run.

As with any `error` measurement, the corner's `status` becomes `"error"`.
Both new codes can be selected in `options.fail_on_diagnostic`.

### Backends, resume, and Monte Carlo

- **`remote` and `batch`** accept an `analysis_steps[]` request unchanged.
  The sequence is request text, and the off-host worker's own `klt sim`
  generates the same deck from the forwarded request document. The caller
  does no post-processing, and `local-parallel` also needs nothing new.
- **Checkpoint/resume.** The checkpoint fingerprint includes the complete
  ordered step definition: names, order, analyses, overrides, and every
  step-scoped and derived measurement. Changing any intermediate solve
  invalidates the checkpoint, so stale evidence is never reused.
- **Corner axes and `monte_carlo`** expand exactly as before. The whole
  sequence runs once per corner or per sample, in one ngspice process with
  one solver session. Cross-corner and cross-sample aggregation remain out
  of scope.
- **`--op-lint`** also scans each step's measurements for `v(<node>)`
  references, reported as `<step>.<name>`.

### Migrating a hand-rolled `.control` bench

Write one step for each `alter` + solve pair. Turn each `let vX = v(out)`
into a step `expr` measurement. Write the cross-point arithmetic as a derived
measurement over `<step>.<name>` references, with `limits` attached. Then
remove the `.control` block from the netlist body (see "Netlist convention"
above). The bench can then run on any backend.

## Measurement templates over a case list (`options.measurement_cases`, issue #5731)

A transient study whose grid also varies *independent cases* — N copies of a
circuit in one netlist, each carrying its own node/source names, its own
stimulus and its own start state — has two shipped shapes and neither scales
in the middle: `corners.params` used as a *case* axis declares M measurements
once but costs one ngspice process per case per PVT point (N x the corner
count), while N hand-replicated copies in one deck cost one process per PVT
point but need every reduction hand-declared against every copy's own node
names (N x M declarations). `options.measurement_cases` is the shape in between: declare
the N copy scopes once and write each reduction once, with a `{case}`
placeholder where the copy's own names go.

```json
{"analysis": {"kind": "tran", "args": "10n 2u"},
 "corners": {"temperature_c": [-40, 27, 85, 125, 165]},
 "options": {"measurement_cases": ["case0_", "case1_", "case2_"]},
 "measurements": [
   {"name": "tpd_{case}",
    "spice": ".meas tran tpd_{case} TRIG v({case}in) VAL=0.5 RISE=1 TARG v({case}out) VAL=0.5 RISE=1",
    "limits": {"max": 200e-12}}]}
```

Every occurrence of `{case}` in a templated entry's `name`, `spice` and
`expr` is substituted with each declared scope in turn, producing one
ordinary `.meas` card (or `let`/`print` pair) per case — here `tpd_case0_`,
`tpd_case1_`, `tpd_case2_` against `v(case0_in)`/`v(case0_out)` and so on.
The request stays O(M) declarations plus N short scope strings; the report
stays O(N x M) results, which is the answer's own size; the process count
stays at the corner count. Each expanded result carries a `case` provenance
field (alongside the `step`/`derived_from` fields an `analysis_steps[]`
measurement carries) on the corner's `measurements[]` entry and on the
report's top-level `measurements[]` rollup entry, and is graded through the
existing `limits`/`plausible_range`/Monte Carlo paths unchanged.

### Rules

- **`options.measurement_cases`** is a non-empty array of unique strings
  matching `[A-Za-z0-9_]+` — each scope is substituted into measurement names
  (which ngspice reads back out of the log) and into SPICE card text (node
  and source names), so it must be valid in both. Declare the trailing
  separator as part of the scope (`case0_`, not `case0`) so substituted names
  stay unambiguous when one scope is a prefix of another (`case1_` vs
  `case11_`).
- **Templated entries.** A `measurements[]` entry is templated when `{case}`
  appears anywhere in it; only `name`, `spice` and `expr` support
  substitution. With more than one case, the placeholder must reach both the
  name and the card text (each case needs its own measurement name and its
  own card) — see the refusal list below. A placeholder in any other field
  (`unit`, `limits`, `plausible_range`, a `crossings`/`snm`/`search`
  sub-object, ...) is a request error naming the field — a reduction
  declared per case must have its per-case scope inside the card text or the
  name. Untemplated entries are declared once and graded per corner exactly
  as before.
- **Expanded names are ordinary names.** After expansion every entry goes
  through the existing validation: the case-insensitive collision rule
  (two cases whose expanded names differ only by letter case — scopes
  `case0_` and `Case0_` against `tpd_{case}` — are refused before any run,
  because ngspice lower-cases `.meas` names and the later card would shadow
  the earlier), `expr` name/expression rules, and the `.meas` analysis-type
  gate. Give cases distinct scopes up to letter case.
- **Refusals, all before anything runs, each naming the offending field and
  carrying an `error.code`:** a `{case}` placeholder with no
  `options.measurement_cases` declared (`measurement_template_without_cases`);
  a declared case list with no templated entry
  (`measurement_cases_without_template`); an empty, non-array, non-string,
  bad-character or duplicate case list (`measurement_cases_invalid`); a
  placeholder in a field where substitution is not supported
  (`measurement_template_field_unsupported`); templated entries combined
  with `analysis_steps[]` (`measurement_template_with_analysis_steps`) —
  steps are an ordered sequence of solves within one corner's deck for
  figures of merit defined across solves, not independent cases; and, with
  more than one case declared, a templated entry whose `{case}` never
  reaches a field where it must vary per case — a placeholder outside
  `name` expands every copy to the same measurement name, and a placeholder
  outside the `spice` card text emits the identical `.meas` card N times
  (`measurement_template_missing_substitution`).
- **Backends and the forwarded document.** The expansion is resolved
  client-side, before any corner is dispatched and before the request
  document is forwarded to a `remote`/`batch` runner: the forwarded document
  carries only the expanded plain `measurements[]` (the
  `options.measurement_cases` key itself is dropped), so a runner needs no
  new capability — there is deliberately no entry for this option in the
  runner-feature table ("Request features and minimum runner version"
  above). `--resume` fingerprints include the expanded measurement list, so
  editing a template or its cases invalidates the checkpoint like any other
  measurement edit.
- **Identity.** Corner IDs, slugs, expansion order and Monte Carlo seeding
  are untouched — the template changes nothing outside measurement
  expansion. A request declaring neither the option nor any placeholder is
  byte-for-byte unchanged: same decks, corner IDs, resume fingerprints and
  reports as before the feature.

### Choosing the shape for a large per-case grid

| Shape | Request declarations | ngspice processes |
|---|---|---|
| `corners.params` as a case axis (one circuit) | O(M) | N x PVT points |
| N replicated copies + `options.measurement_cases` | O(M) + N scope strings | PVT points |
| N replicated copies, hand-declared cards (the only pre-#5731 option) | O(N x M) | PVT points |

Use `corners.params` as the case axis when the N cases differ only in
*numeric parameters* of one circuit (the axis applies `alterparam` + `reset`
per point) and one ngspice process per case per PVT point is acceptable — at
N = 12000 cases x 15 PVT points that is 180,000 processes. Use the
replicated-deck form when the cases differ in structure or start state
(different stimulus, different `.ic` cards): N electrically independent
copies sharing only ideal sources solve in one process per PVT point, each
copy's per-case `.ic` and `PWL(...)` stimulus being ordinary static deck
text against the copy's own names. The template removes the replicated
form's only scaling defect, the N x M measurement declarations. Note the
replicated deck still returns `save all` per corner (see "Saved signal set"
above) — `klt sim` emits its own `save all` after the netlist `.include`,
so a deck cannot narrow the rawfile by its own `.save`; keep
`options.waveforms` off and let the measurements reduce in-process.

### Body-level `.ic` cards and the replicated deck (measured, ngspice-47)

The replicated-deck pattern gives each copy its start state with its own
body-level `.ic` cards against the copy's own node names — no
`options.initial_conditions` map and no `uic`. That works, measured against
ngspice-47 (`ngspice -b`, single corner): a body-level `.ic v(x)=<v>` sets
node `x`'s transient *t = 0* voltage even with no `uic` on the `tran`
command — while the initial DC operating point still solves normally and
governs every node the card does not name (a probe circuit with `.ic
v(out)=0.5` on one of two RC branches started the transient at out = 0.5 V
and out2 = 1.0 V, its OP value, then relaxed naturally toward DC). Appending
`uic` is the different, stronger setup `options.initial_conditions` opts
into: the operating-point solve is skipped entirely and *every* unnamed node
starts from 0 (the same probe with `uic` started out2 at ~0 V). So on a
corner point with no `options.initial_conditions` map, a body-level `.ic`
card is **not** inert: it constrains that node's transient start state while
the OP solve runs. (`options.initial_conditions` still wins on the nodes it
names — its cards are emitted after the netlist `.include`, and the `uic`
they append changes the whole point's setup; see "Transient start states"
above.)

## Declarative timed stimulus (`stimulus`)

A bench that drives digital control lines with timed edges used to expand each
edge list into `PWL` sources inside the netlist and keep a side-car schedule in
sync by convention. Declare the schedule in the request instead
([#2977](https://github.com/2AMLogic/klayout-tools/issues/2977)):

```json
"stimulus": {
  "signals": [
    { "source": "vclk", "node": "clk", "ref": "0", "initial": 0.0,
      "rise_s": 1e-10, "fall_s": 1e-10, "skew_s": 2e-10,
      "events": [ { "t_s": 1e-9, "level": 1.8 },
                  { "t_s": 5e-9, "level": 0.0, "transition_s": 5e-11 } ] }
  ]
}
```

| Field | Meaning |
| --- | --- |
| `signals[].source` | SPICE voltage-source name to create (must start with `V`; unique within the block). |
| `signals[].node` / `ref` | Positive node and reference node (`ref` defaults to `0`). |
| `signals[].initial` | Level at `t=0` (default `0`). |
| `signals[].rise_s` / `fall_s` | Default transition time of an increasing / decreasing edge (default `0`). |
| `signals[].skew_s` | Shift applied to every event of this signal (default `0`; may be negative while `t_s + skew_s >= 0`). |
| `signals[].events[]` | `t_s` (edge start, strictly increasing, `>= 0`), `level`, optional `transition_s` overriding the signal default for that edge. |

`initial` and `events[].level` are volts, or (issue #3918) a supply-relative
`{"frac_of": "<corners.supply_v key>", "fraction": <number >= 0>}` resolved
per corner as `fraction × supply`. That makes a stimulus amplitude follow
`corners.supply_v` (e.g. a clock swinging to `{"frac_of": "vdd", "fraction": 1.0}`).
An unknown `frac_of` key, a bad `fraction`, or use without `corners.supply_v`
fails before any run with `stimulus_invalid`. Edge direction, and so which of
`rise_s`/`fall_s` applies, is decided per corner on the resolved volts.

An event at `t_s` (plus `skew_s`) is when the edge **starts**; the level is
reached one transition later. A transition of `0` cannot be written as a PWL
(time points must increase), so it is applied as 1 fs (`1e-15`); the report
shows the value applied. An event whose level equals the current level is a
`hold` and adds no points.

`klt sim` appends one `<source> <node> <ref> PWL(...)` card per signal to every
corner's deck, right after the netlist `.include`, so the caller no longer
hand-writes PWL. Requirements:

- `analysis.kind` is `tran` (or `analysis_steps[]`), engine `ngspice`.
- The source name must not already be defined in the netlist or its resolvable
  `.include`/`.lib` closure, and must not be a `corners.supply_v` target.

Everything is validated before any corner runs; failures are `SimError`s whose
`error.code` is one of `stimulus_invalid`, `stimulus_bad_time`
(non-monotonic, negative, or skewed below zero), `stimulus_edge_overlap` (an
edge starts before the previous one finishes), `stimulus_edge_after_stop` (an
edge starts at or after the transient stop time), `stimulus_source_collision`,
`stimulus_supply_conflict`, `stimulus_unsupported`.

### Response: `environment.stimulus`

The schedule **as applied** is echoed so analyzers read event times from the
report, not from a side-car file:

```json
"stimulus": { "signals": [ {
  "source": "vclk", "node": "clk", "ref": "0", "initial": 0.0, "skew_s": 2e-10,
  "events": [ { "t_s": 1e-9, "t_applied_s": 1.2e-9, "level": 1.8,
                "edge": "rise", "transition_s": 1e-10 } ],
  "pwl": [ [0.0, 0.0], [1.2e-9, 0.0], [1.3e-9, 1.8] ] } ] }
```

`edge` is `rise`, `fall` or `hold`; `t_applied_s` is `t_s + skew_s`.

When any level is supply-relative the block is instead
`{"supply_relative": true, "corners": [{"corner_id": ..., "signals": [...]}]}`:
each corner's signals carry the resolved volts, and a supply-relative event also
carries `level_spec` (the declared `{frac_of, fraction}`).
Additive: absent when the request declares no `stimulus`. No `schema_version`
bump (see `docs/json-contract.md`).

### Backends, resume, and runner compatibility

`local` and `local-parallel` write the cards into each corner deck. `remote`
and `batch` forward the request, and the worker's own `klt sim` expands it the
same way (the orchestrating report echoes the schedule too). The checkpoint
fingerprint includes the expanded cards, so editing the schedule invalidates a
`--resume` checkpoint. **A runner older than this feature ignores the
`stimulus` key and would simulate with no drive, so `stimulus` is registered
as a **mandatory** request feature (first runner release `0.7.1`; see
"Request-feature capability check"): a `remote`/`batch` request that carries
it is refused with `batch_runner_feature_unsupported` when the runner
predates it or its version cannot be read, even under
`runner_version_check: "warn"`.

Not in scope here: stimulus *variants* as a Monte Carlo/corner axis
([#3099](https://github.com/2AMLogic/klayout-tools/issues/3099)) and per-step
retargeting of a PWL-declared source
([#3117](https://github.com/2AMLogic/klayout-tools/issues/3117)). The block is
an object (`signals` is one key of it) and each signal is addressed by its
`source` name, so a future `variants` sibling or an `alter` that names a
stimulus `source` can build on it without changing this shape.

## Off-host backends stage the netlist's `.include` closure

A netlist may `.include`/`.inc` other files — that is `klt pex`'s whole
testbench contract (a thin testbench that `.include`s its DUT, see
[`pex.md`](pex.md)), and the repo's own worked examples are written that
way. The off-host backends (`remote`, `batch`) therefore stage **the
netlist's resolved include closure**, not just the netlist file
([#2485](https://github.com/2AMLogic/klayout-tools/issues/2485)):

- Every `.include`/`.inc` target that resolves to a readable file on the
  submitting host is uploaded into the job directory (`inputs/` for
  `batch`) alongside `netlist.cir`, **recursively** — an included file's own
  includes are staged too, resolved against *its* directory, which is
  ngspice's own rule.
- The directive naming each staged file is rewritten to the flat,
  job-relative name it was staged under, so nothing off-host ever depends on
  a path that only exists on the submitting host. Staged names are generated
  from the basename (sanitized, de-duplicated on collision), never taken
  from the netlist's own text.
- **An include that resolves nowhere on this host fails the submit** with a
  named error (exit `1`) naming the file, line, target, and where it was
  looked for — before any instance is provisioned or any object is written
  to S3. Previously such a deck was shipped anyway and came back as a full
  set of `error`/`unavailable_measurement` corners indistinguishable from a
  real regression.
- Two classes of include are deliberately **left verbatim** when staging,
  because the *executing* host owns their resolution: a target naming an
  environment variable (`$PDK_ROOT/...`), and a target resolving under the PDK root the
  request already forwards (`models.pdk_root`; this host's own `$PDK_ROOT`
  is not forwarded, so a path under it is rewritten to `$PDK_ROOT/<rel>`)
  — the model library is baked into the fleet image and is never pushed per
  job (see "Remote backend" above).
- **`$VAR`/`~` in `.include`/`.inc` targets are expanded on the executing
  host** (every backend, including `local`), when the per-corner deck is
  composed -- ngspice itself never expands environment variables in include
  paths. The netlist body's include lines are rewritten into a copy beside
  the corner deck (`${VAR}`, quoted targets and `~` are handled; includes
  inside included files are not followed). A variable that is unset on the
  executing host yields a `missing_include` diagnostic naming the netlist,
  line and variable; an include ngspice itself fails to load (`Could not
  find include file ...`, or ngspice 42's `.include filename missing`) also
  carries `missing_include`.
- `.lib` cards in the netlist are not followed: `.lib` is the model-library
  channel, which `models`/`models.pdk` resolve on the executing host by
  default (see "Model library resolution" below) — or, with
  `options.stage_model_inputs: true`, ship with the job (next section).

  Because `klt sim` leaves a netlist-body `.lib` card **verbatim** (only
  `.include`/`.inc` lines are rewritten or `$VAR`-expanded there), the card
  reaches ngspice exactly as written. ngspice 46 does not expand an
  unquoted `$PDK_ROOT` inside a `.lib` card: `.lib $PDK_ROOT/<file> <section>`
  silently never loads the section and the failure surfaces much later as
  `unknown subckt`, whereas `.lib "$PDK_ROOT/<file>" <section>` (quoted)
  works. `.include $PDK_ROOT/...` is unaffected because klt expands it
  itself. Quote the path in `.lib` cards of a netlist that leaves
  `$PDK_ROOT` for the executing host to resolve.

A closure larger than 64 files or 32 MiB is refused with the same named
error rather than silently pushed — a closure that big is a host-resident
library tree, which belongs under the PDK root or behind an environment
variable.

A sharded `batch` run stages the closure **once for the whole request**,
before any shard uploads, and every fresh shard's job is built from that one
captured snapshot
([#8947](https://github.com/2AMLogic/klayout-tools/issues/8947)): the netlist
is not walked again per shard, so an include edited while the shards are
being submitted does not reach them, and every shard ships the same bytes the
report's `netlist_closure` describes. An unresolvable include or model input
still refuses the whole submit before the first S3 write.

`local`/`local-parallel` are unaffected: they run on the host that resolved
the paths in the first place.

## Staging the request's model inputs (`options.stage_model_inputs`)

By default the off-host backends treat the runner image as the PDK
contract: `models.lib`, per-section corner libraries and `.osdi` binaries
are resolved **on the executing host**, so the PDKs `remote`/`batch` can run
are exactly the ones baked into the image. A request whose models are not
in the image — a PDK outside the baked set, a locally-modified library, or
OSDI binaries built on top of the distributed sources — opts in to shipping
them with the job
([#2668](https://github.com/2AMLogic/klayout-tools/issues/2668)):

```json
{
  "netlist": "tb.spice",
  "backend": "batch",
  "models": {"pdk": "ihp-sg13g2", "lib": "libs.tech/ngspice/models/cornerMOSlv.lib"},
  "corners": {"process": ["mos_tt", "mos_ss"]},
  "options": {
    "stage_model_inputs": true,
    "osdi_preload": ["build/osdi/psp103.osdi", "build/osdi/r3_cmc.osdi"]
  }
}
```

- **`models.pdk` names the variant directory the fleet image carries.** On
  `batch` the value is matched as written against the variants the published
  batch-runner image ships
  ([#3251](https://github.com/2AMLogic/klayout-tools/issues/3251)), so it is
  the open_pdks directory name, `ihp-sg13g2` above. `sg13g2`, the PDK's short
  name, is a published *family* and passes the family check, then is refused
  before any upload or launch, naming what the image carries:

  ```
  backend 'batch': PDK variant 'sg13g2' is not shipped by the fleet image the batch pointer publishes (it carries: gf180mcuC, gf180mcuD, ihp-sg13g2, sky130A) -- the request was not submitted and no instance was launched; use one of those variants as models.pdk
  ```

  A `--dry-run` of the request is refused the same way, so it is also how
  the carried variants are listed; a corner request's `--dry-run` report
  carries them as `published_runner.images[].pdk_variants`, read from the
  batch pointer's `pdk.variants` per image. See
  [which variants an image ships](#gf180mcu-image-variants).
- **Opt-in, boolean.** Absent or `false` is exactly the behaviour above
  (nothing model-related is uploaded). Any non-boolean value is an
  application error (exit `1`) on every backend. On `local`/`local-parallel`
  the option is accepted and has no effect — those backends already read the
  files where they are.
- **What is staged.** `models.lib`, every per-section `lib` of a
  `corners.process` bundle (and the same refs inside a fleet shard's
  internal `_explicit_points`), and every `options.osdi_preload` entry.
  Sources are resolved **on the submitting host** with the same rules a
  local run uses — a relative `lib` joins the PDK variant directory when
  `models.pdk`/`models.pdk_root` is set, otherwise the request file's
  directory; `osdi_preload` entries join the request file's directory — and
  are then uploaded beside `netlist.cir` (`inputs/` for `batch`) under flat,
  sanitized, collision-safe names (`inc1_<name>` on a basename clash; the
  generated `netlist.cir`/`request.json` names are never reused).
- **Self-contained model closure.** Each staged library's own dependencies
  are followed recursively: `.include`/`.inc` targets and **file-bearing**
  `.lib <file> <section>` references are staged and rewritten to their
  staged names. `.lib <section>` … `.endl` section *definitions* are left
  intact. Unlike the netlist's own closure, nothing is left for the
  executing host: `$VAR` targets are expanded here, and targets under the
  PDK root are staged like any other file. A dependency that does not
  resolve to a readable file, a `$VAR` that is unset here, or an
  unsupported `.lib` form (no arguments, more than two, unbalanced quotes)
  is a named error. Shared dependencies are uploaded once; cycles
  (including a library that `.lib`-references itself) terminate.
- **Binaries are opaque.** `.osdi` files are uploaded byte-for-byte, never
  parsed or re-encoded, and `options.osdi_preload` keeps its declared order
  (repeated entries stay repeated). Runner-resolved entries (`$PDK_ROOT/...`, or under
  `models.pdk_root`; see "OSDI (Verilog-A) model preload") are not staged and
  ride along unexpanded at their declared position. A text file that needs a rewrite must be
  UTF-8; unmodified files ship byte-for-byte from their own path.
- **The caller's request is not modified.** The worker receives a rewritten
  *copy*: model references become job-relative staged names, and an
  internal `_staged_model_inputs: true` marker tells the worker's `klt sim`
  to resolve them against the job directory instead of joining them onto its
  image's PDK directory. `models.pdk` stays in that request — it still
  selects the image.
- **Limits.** The complete staged closure (netlist includes plus every model
  file and binary; the netlist itself is not counted) is capped at **512
  files / 256 MiB**; the netlist's own include closure keeps its 64-file /
  32 MiB cap above. Exceeding either is a named error.
- **Fails before anything is spent.** Every missing file, unresolvable
  dependency and exceeded cap is reported — naming the request field it was
  reached from (`models.lib`, `corners.process[1].sections[0].lib`,
  `options.osdi_preload[2]`, …) plus the file and line of a failing
  dependency — before any S3 write, SSH push, instance launch or fleet
  launch, including for sharded (`remote.hosts > 1`) runs.
- **Image selection is unchanged.** `remote` still requires `models.pdk` to
  pick its AMI, and both backends still refuse a `models.pdk` the fleet has
  no image for (see "Both off-host backends validate `models.pdk` up
  front"). A `batch` request with no `models.pdk` at all runs on the fleet's
  default image with no `pdk_variant` in `job.json`. `environment.remote`
  still records the PDK snapshot of the image that ran (`pdk_snapshot`); the
  image's own `ami_id` is no longer reported
  ([#9187](https://github.com/2AMLogic/klayout-tools/issues/9187)).
- **Runner compatibility is still yours to guarantee.** Staging moves files,
  not toolchains: an `.osdi` must be built for the runner's platform (the
  fleet images are Linux x86-64) **and** the runner's ngspice OSDI ABI, and
  the model files must parse under the runner's ngspice. `klt` does not
  compile binaries or publish images; opting in is the caller's statement
  that the binaries are compatible.
- **Provenance.** The submitter's report carries an additive
  `environment.staged_model_inputs` array — one
  `{name, field, kind, sha256, source_sha256, rewritten[, transform]}` per staged model file, where
  `kind` is `"library"`, `"osdi"` or `"dependency"`, and `sha256` hashes the
  bytes the worker actually received (a library whose directives were
  rewritten hashes differently from its source; `rewritten` says so; an
  `.osdi` never does). `source_sha256` hashes the *original* source bytes
  (equal to `sha256` when `rewritten` is false), so a rewritten library can
  still be tied back to its source. `transform` (issue #5325) is present
  exactly when `rewritten` is true and names what staging did
  (`"include-path-rewrite"`: `.include`/`.lib` targets rewritten to flat
  job-relative names). A `sha256` that differs from
  `environment.models_lib_sha256` is therefore **expected** for a rewritten
  library; the comparison key against the submitter's file is `source_sha256`.
  To cite a PDK *revision* for a staged run (the worker's `pdk` block describes
  the image tree, `stamp_scope: "image"`), set `options.pdk_revision`; it is
  echoed as `environment.pdk_revision_asserted: {value, scope:
  "caller-asserted"}` and never merged into `worker_environment.pdk`. On the
  `batch` backend, where the worker capture observes a stamp, the claim is
  also **checked** (issue #5593): `environment.pdk_revision_comparison`
  records `{status, worker_stamp}` — `match` when the asserted value equals
  the worker's `stamp_sha256` or its `SOURCES` revision token
  (`open_pdks <token>`), both compared case-insensitively (issue #6362) but
  otherwise exactly, so an abbreviated revision such as a 7-character prefix
  is not a match; `mismatch` (with a `warning`, and the
  `worker_stamp` it differs from) when both are readable and neither matches,
  `not_comparable` with `reason: worker_stamp_unavailable` otherwise. Under
  sharding each `fleet[]` member is compared independently (`fleet[]` array
  of per-job results; the top-level `status` is the worst). The field is
  advisory: it never fails the run, and under `stamp_scope: "image"` the
  observed stamp describes the image tree, not the staged files the revision
  was asserted for — enforcement of a pin is a separate ask (#3462). A run
  without a worker capture (the `remote` backend) adds no field.
  The
  option is validated on every run (a non-string or empty value is an exit-1
  application error whatever the backend), but it only *reports* a revision
  for a run that actually staged model inputs off-host: on a run without
  `options.stage_model_inputs`, or on a `local`/`local-parallel` backend, a
  valid value is accepted and ignored and no `pdk_revision_asserted` field
  appears. On the submitter, `models_lib_sha256` is
  always the *client's* resolution; `environment.models_lib_sha256_scope` says
  so (`"client"` for off-host backends, `"local"` otherwise). For the `batch`
  backend the runner's own view is `environment.remote.runner_model_inputs`
  (`[{name, sha256}]`, hashes of the staged model files the job instance
  received, bounded to 64 entries); it is `null` — not `[]` — when the runner
  did not report it (older runner, no staging, absent capture). The `remote`
  backend has no worker capture and does not emit it. On the worker, the existing `models_lib_sha256`,
  `osdi_preload[].sha256` and `corner_section_libs[].sha256` hash those same
  staged files. The array is present only when the option staged inputs for
  an off-host backend.

### Requiring a PDK revision match

Set `options.require_pdk_match: true` or pass `--require-pdk-match` to grade
each batch corner — or each unit of a batch deck-list request (issue
[#9399](https://github.com/2AMLogic/klayout-tools/issues/9399)) — against the
PDK revision used on its worker. The flag overrides the request option. Set
`models.pdk_expect.stamp_sha256` to the 64-digit hexadecimal SHA-256 of the
expected `SOURCES` text. An explicit pin takes precedence over the
submitter's installed PDK stamp and works without a local PDK. Read the pin
from a known-good worker's `pdk.stamp_sha256`.

A matching stamp passes this check. A different stamp produces an error
corner with `pdk_stamp_mismatch`. Missing evidence, a different variant
or an incompatible scheme produces `pdk_stamp_not_comparable`. The
diagnostic includes the observed and expected stamps. Each job in a
sharded run is graded against its own worker capture. The report's
`pdk_stamp_comparison` records `required: true` and the explicit `expected`
pin when supplied. Without enforcement the comparison remains advisory.

When a worker runs staged models, its image stamp cannot establish the
revision of the executed files. The required stamp check then reports
`not_comparable` with reason `models_staged`. The individual file digest
comparison remains available as `worker_environment.staged_model_comparison`.
A deck-list unit that executes one of its own declared `inputs[]` is the
same case (issue [#7981](https://github.com/2AMLogic/klayout-tools/issues/7981),
`stamp_scope: "image"`): the required check reports
`pdk_stamp_not_comparable` with reason `stamp_scope_image` instead of a
match or mismatch.

The gate applies to batch corner and deck-list requests. Other backends
and command-list requests cannot grade a worker revision.

**Deck-list requests.** The policy is the submitter's: it is never sent to
the worker, and `--submit-only` grades nothing — the check runs when the job
is collected, by a blocking run or by `--attach`. The collected report's
`environment.remote.worker_environment.pdk` is the stamp the fleet's ngspice
ran against, and `pdk_stamp_comparison` the verdict. A matching stamp leaves
each unit's own verdict alone (a simulation error stays that error); a
mismatch or non-comparable stamp marks every unit of that job `error` with
the diagnostic beside whatever the engine reported, so the report is
`status: "error"` (exit `4`) while the streams stay evidence of what ran.
A split run (see "Deck-list jobs and the fleet's whole-job ceiling") grades
each shard against its own worker, and `environment.remote.shards[]` keeps
`worker_pdk` and `pdk_stamp_comparison` per shard — `null` for both when no
worker was collected (a failed, held-back or unfinished shard). The stamps
are kept without enforcement too.

*Attaching a gated deck job.* The job's request carries no policy, so the
attach invocation supplies it: repeat `--require-pdk-match` for a flag-only
policy (without it the collection is advisory), or carry
`options.require_pdk_match` and `models.pdk_expect.stamp_sha256` in the
request file. A shard map records the request it was submitted from: a
split run gated by the flag refuses an `--attach <map>` that does not repeat
it (`resume_fingerprint_mismatch`, naming `options.require_pdk_match`).
Without a pin the expected stamp is resolved from the attaching machine's
own PDK install; when attaching from another machine, use an explicit pin.
`--resume` cannot be combined with the gate: a completion record does not
say which PDK revision its worker used, so the combination is refused before
anything is submitted.

### Pinning a PDK build on batch

To make a `batch` run execute a specific PDK build rather than whatever the
runner image baked, set `options.stage_model_inputs: true` together with
`options.pdk_revision` (your own revision/stamp string, echoed as
`environment.pdk_revision_asserted`). The runner then executes the files your
client uploaded, and the report lets you verify that:

- Compare `environment.staged_model_inputs[].sha256` (what was uploaded) with
  `environment.remote.runner_model_inputs[].sha256` (what the runner reports
  having received); `source_sha256` is the digest of your original,
  pre-rewrite bytes.
- Do **not** use `environment.remote.runner_models_lib_sha256` against a
  pinned install digest as the key. Under staging `models_lib_comparison` is
  deliberately `not_comparable` with reason `models_staged`, because the
  runner's model card is then your staged copy, not the image's.

For a configured batch dry run, inspect
`published_runner.images[].open_pdks_commit` for the published sky130 or
gf180mcu build. The field is null when the bake omitted the pin. The
`remote` backend publishes its own open_pdks pin in
`data/remote-sim-ami-manifest.json`. The post-run digests above identify the
actual model data used by a job.

## OSDI (Verilog-A) model preload

ngspice can only instantiate a Verilog-A compact model through an OSDI
shared library, loaded with the **control** command `pre_osdi <file>`
(`pre_`-prefixed commands run before the circuit is parsed). Several open
PDKs ship their core devices that way — IHP's `sg13g2` MOSFETs are PSP103
Verilog-A, compiled to `libs.tech/ngspice/osdi/*.osdi` by
`scripts/fetch-sg13g2-sim-toolchain.sh` (see
[`pdks/README.md`](../../pdks/README.md)). Without the preload every device
fails with `Unable to find definition of model …` and every corner errors.

`options.osdi_preload` is the first-class hook for this
([#2513](https://github.com/2AMLogic/klayout-tools/issues/2513)):

```json
"options": {
  "osdi_preload": [
    "$PDK_ROOT/ihp-sg13g2/libs.tech/ngspice/osdi/psp103.osdi"
  ]
}
```

To load a library from the selected PDK variant, use an object in the same
list. The variant directory follows the same flat or nested install lookup as
a corner section library. This request selects the IHP resistor model.

```json
{
  "models": {"pdk": "ihp-sg13g2"},
  "options": {
    "osdi_preload": [{"pdk_relative": "libs.tech/ngspice/osdi/r3_cmc.osdi"}]
  }
}
```

On local and local-parallel runs, including local fallback, the simulator
reads the selected variant on this host and honors `models.pdk_root`. On batch
and remote runs with staging off, the worker needs a version of klt that
supports `pdk_relative`. It receives the object and resolves its own install.
The submitter records the declared object, its index and reason
`pdk_relative`. Batch can fill its SHA-256 from the corresponding worker
entry when its filename agrees. With `options.stage_model_inputs: true`, the
submitter resolves and stages the selected variant's binary and the worker
loads the staged filename. Lists preserve order and repeated entries.

- **Deck shape.** Each entry becomes one `pre_osdi <absolute path>` line,
  in declared order, at the top of the `.control` block `klt sim` already
  generates — ahead of every `alter` and the analysis command. The netlist
  body stays a plain circuit body (see "Netlist convention" above); neither
  a second `.control` block in the body nor a host-level `~/.spiceinit` is
  needed. The same lines reach the `fail_fast_probe` calibration deck and
  the `--op-lint` operating-point deck, so every deck a request produces
  sees the same devices.
- **String resolution.** Same rule as `models.lib`'s literal-path shape: `$VAR`
  and `~` expand, a relative path joins the request file's own directory.
  On a run that reads the file locally, a leading `$PDK_ROOT/` or
  `${PDK_ROOT}/` is first replaced by the pinned PDK root
  (`models.pdk_root`, or `--pdk-root`, which overrides it) when one is set, so
  one request serves a local debug probe and a batch grid
  ([#5227](https://github.com/2AMLogic/klayout-tools/issues/5227)). The pin
  wins over a `PDK_ROOT` environment variable (as `--pdk-root` documents);
  with no pin the environment variable expands as before, and with neither the
  entry is a relative path and fails the existence check below. Off-host
  backends are unchanged: runner-resolved entries are not expanded or checked
  locally.
- **Validated up front.** Every entry is existence-checked before any
  corner is dispatched — a missing file is an application error (exit `1`,
  `osdi_preload file not found: <path>`), the same posture as `models.lib`'s
  `model library not found`, never a per-corner ngspice failure deep inside
  the run. A non-array value or an empty entry is refused the same way.
- **Provenance.** `environment.osdi_preload` lists each preloaded library, in
  load order, as `{name, path, scope, sha256}` — `path`/`scope` normalised
  exactly like `environment.models_lib` (an out-of-repo PDK file reports
  `{"path": null, "scope": "external"}`), `sha256` pinning the binary's
  content. An `.osdi` is as much a part of "which models produced this
  result" as the `.lib` is. The field is present only when the request
  declares the option. A resumable sweep's checkpoint fingerprint also keys
  on these hashes, so a rebuilt `.osdi` invalidates the checkpoint like an
  edited model library does.
- **Off-host backends refuse it by default.** `remote`/`batch` fail the
  request with a named error (exit `1`) rather than staging the files —
  unless the request sets `options.stage_model_inputs: true`, which uploads
  the binaries byte-for-byte in preload order (see "Staging the request's
  model inputs" above; compatibility with the runner's platform and ngspice
  is then the caller's responsibility). Unlike the
  `.include` closure (text files, staged per #2485 above), an `.osdi` is a
  host-architecture shared library compiled against one ngspice build's OSDI
  interface: a macOS arm64 `.osdi` staged onto the fleet's Linux x86-64
  image would fail to load, and a path that happens to exist on both hosts
  would silently pin a different binary than the one hashed here. When the
  off-host backend came from the host default (`$KLT_SIM_BACKEND`), the run
  steps back to `local` instead, like every other "this run cannot leave
  this host" case. Run OSDI-model sweeps on `local`/`local-parallel`.
- **Image-baked `.osdi` resolve on the runner.** An entry written as a
  literal `$PDK_ROOT/<rel>` (or `${PDK_ROOT}/<rel>`), or an absolute path
  under `models.pdk_root`, names a file the fleet image already carries, so
  on `remote`/`batch` it is *runner-resolved* — the same two reasons the
  `.include` rule uses (`env_var`, `pdk_root`). It is not existence-checked,
  staged or hashed on the submitting host, is forwarded to the worker
  unexpanded in declared order, and neither triggers the refusal above nor
  makes a host-default off-host backend step back to `local`. When some
  *other* reason steps that host default back to `local` anyway — a
  single-unit run, or `options.resume` recovering a local checkpoint — the
  list is re-settled against the backend that actually executes (issue #5492):
  the entries are expanded and
  existence-checked on this host, emitted as `pre_osdi` lines in declared
  order, and reported under `environment.osdi_preload`, exactly as
  `--backend local` does. The worker's
  own `ngspice` decides whether the module loads, so a real OSDI ABI
  mismatch there still surfaces as the per-corner `osdi_abi_mismatch`
  diagnostic (no client-side check is possible for an image-baked file).
  `environment.osdi_preload_runner_resolved`
  lists them as `{entry, index, reason, sha256}` (additive, present only when
  such entries ran off-host). `index` is the entry's position in the declared
  `options.osdi_preload`, so an entry can be related back to the request even
  when a list names the same entry twice. `sha256` is the digest the *runner*
  computed over the bytes it opened, lifted from its own report (issue #5562
  -- see `environment.remote.runner_osdi_preload` below), and `null` whenever
  that cannot be established: an older runner that does not report it, a
  report whose entry is missing or malformed, a sharded run whose shards
  disagree, or the `remote` (SSH) backend, which is not covered. It is never
  the submitting host's hash of its own copy -- that file is not the one the
  runner read, so it would pin the wrong bytes; a `null` says "unknown", and
  a digest that cannot be established never fails the run or raises a
  diagnostic. The resolved *path* on the runner is deliberately not reported:
  an image-baked `.osdi` lies outside the runner's repo, which
  `environment.osdi_preload` normalises to `{"path": null, "scope":
  "external"}` like every other external input (`models_lib` included), so
  the digest pins the bytes and nothing claims to pin the location. A mixed
  list keeps today's behavior for its host-local entries (refused, or staged
  under `stage_model_inputs`).
  `local`/`local-parallel` are unchanged: every entry is expanded and
  existence-checked on this host. For string entries, a
  runner that predates this loads the same image-baked file through
  `options.osdi_preload`'s existing 0.7.0 support. An unstaged object requires
  a worker with the `osdi_pdk_relative` capability. Staging sends ordinary
  filenames and retains the string form's minimum.
- **Client-side ABI preflight (local backends).** On `local`/`local-parallel`
  with ngspice, klt reads each host-local `.osdi`'s exported
  `OSDI_VERSION_MAJOR`/`OSDI_VERSION_MINOR` before any corner runs. A module
  that targets an ABI newer than v0.3 (OpenVAF-Reloaded, e.g. IHP SG13G2
  PSP103) with a local ngspice older than 44 exits 1 with `error.code`
  `osdi_abi_mismatch`, naming the required (`>= 44`) and found ngspice and
  pointing at `--backend batch`; no ngspice process is spawned. It fails
  open: an unreadable module or an unparseable ngspice version adds no
  error, and the per-corner log classifier remains the backstop.
- **Single-corner sanity on the fleet.** A host default
  (`$KLT_SIM_BACKEND=batch`) steps a one-corner run back to `local`, but an
  explicit `--backend batch` (or `"backend": "batch"` in the request) is
  never overridden, so one corner is submitted off-host (test:
  `test_explicit_batch_flag_routes_a_single_corner_offhost`). Name the OSDI
  entries as `$PDK_ROOT/<rel>` so the runner resolves them (see above) and
  the host's old ngspice is never involved:
  `klt sim request.json --backend batch -o report.json`. Verified by the
  routing test and code trace only; a live batch submit was not run from the
  authoring worktree.
- **Xyce refuses it.** `pre_osdi` is an ngspice control command, and Xyce
  loads Verilog-A as its own compiled plugins (`-plugin`), not OSDI
  libraries — `engine: "xyce"` with `options.osdi_preload` is an application
  error, never a silently dropped preload.

`klt characterize` forwards its own `options.osdi_preload` to this option
(see [`characterize.md`](characterize.md)).

## ASAP7 FinFET (BSIM-CMG) simulation

Netlists from `klt extract --deck asap7` (FinFET, geometry-counted `NFIN`)
simulate in ngspice with the ASAP7 BSIM-CMG models once ngspice has a
BSIM-CMG OSDI module
([#2814](https://github.com/2AMLogic/klayout-tools/issues/2814)). Stock
ngspice has no BSIM-CMG: the pinned PDK's `level = 72` cards fail with
`Only MOS device levels ... are supported in this binary`.

**Provisioning.** `scripts/fetch-asap7-sim-toolchain.sh` (see
[`pdks/README.md`](../../pdks/README.md)) fetches the CMC BSIM-CMG 111.0.0
Verilog-A source (dwarning/VA-Models commit `6099b4e1...`, tarball sha256
`357d6956...`), compiles it with the same pinned OpenVAF-Reloaded
(`osdi_0.4-153-g2e066436`) as the SG13G2 flow, and load-verifies the module
in the `ngspice` on `PATH` (`pre_osdi` + `devhelp` must list `bsimcmg_va`).
It needs ngspice >= 44 built with OSDI and, for the pinned compiler, Linux
x86-64 (elsewhere set `OPENVAF_R_BIN`). The `.osdi` lands in the ignored
`pdks/asap7-sim/osdi/`; nothing fetched or built is tracked.

**Card adaptation** (`klayout_tools.asap7_bsimcmg`, pure text-to-text):

- `adapt_model_cards` rewrites `.model nmos_rvt nmos level = 72 ...` as
  `.model nmos_rvt bsimcmg_va type=1 ...` (`type=-1` for pmos) and drops
  `level` and `version` (the Verilog-A module has neither; the cards say
  `version = 107`, the module is 111.0.0). All other parameters are carried
  over verbatim. The module does not know `coremod`, `capmod` and `nseg`;
  ngspice reports them as `unrecognized parameter ... - ignored`, so those
  three have no effect. `corner_library` wraps the TT/FF/SS cards as
  `.lib tt|ff|ss` sections, so `models.lib` plus `corners.process` makes a
  multi-corner run an ordinary `klt sim` sweep.
- `adapt_extracted_netlist` turns `M<name> d g s b <model> L=.. W=.. NFIN=..`
  into the OSDI element `N<name> d g s b <model> L=.. NFIN=..`. BSIM-CMG has
  no `W` (width is quantised by the fin count), so it is dropped; `NFIN` is
  the **total** fin count and is passed through unchanged (an `NF=`/`FINGERS=`/
  `AS`/`AD`/`PS`/`PD` on the card is refused, since BSIM-CMG's `NF` would
  multiply `NFIN`). KLayout's `\$11` / `VDD$1` names become `11` / `VDD_1`.
  The extractor's `M` card (`finfet_card`) is unchanged: it stays the
  CDL-shaped card LVS compares. Measured: `NFIN=6` draws exactly twice the
  drain current of `NFIN=3`. `*` comment lines pass through verbatim, so a
  `* Generated by …` provenance header from the source lands unchanged in
  the adapted copy: the adapted bytes are the adapter's output, not its
  authorship claim. The adapted copy is a private work-dir artefact derived
  from the request's `netlist` (`netlist_sha256_in`); `environment.adapt`'s
  `netlist_sha256_out` pins the adapted bytes, inherited header included.
- The extracted cell's separate `VDD`/`VDD$1` (tap vs. source) and
  `vsubs`/`VSS` pins are distinct nets; the testbench ties them.

**One-call form: `adapt` (issue #3873).** Opt-in; absent `adapt` leaves a
request byte-for-byte unchanged and nothing is sniffed from `osdi_preload` or
the cards. The `netlist` is the raw `klt extract` output (plus testbench):

```json
"adapt": {"kind": "asap7_bsimcmg",
          "model_cards": {"tt": "7nm_TT_160803.pm", "ff": "7nm_FF_160803.pm", "ss": "7nm_SS_160803.pm"}}
```

`klt sim` simulates `adapt_extracted_netlist` of `netlist` and, when
`model_cards` is given, a `corner_library` of the adapted cards in place of
`models.lib` (paths resolve like `models.lib`, relative to the request
directory). `kind` is a closed enum with one member. Refused with a
`SimError`: an unknown `kind`, `model_cards` together with `models.lib`
(ambiguous), `engine: "xyce"` (OSDI/ngspice only), a backend that leaves this
host (`remote`/`batch`: the adapted files are local and not forwarded; a host
default backend steps aside to `local`), and any adapter `ValueError` (a
non-level-72 card, a FinFET card without `NFIN`, `NF=`/`AS=`/... present).
`options.osdi_preload` stays the caller's job. The report gains an additive
`environment.adapt` = `{kind, netlist_sha256_in, netlist_sha256_out,
model_cards: [{corner, sha256}]}` (present only when `adapt` is); **no
`schema_version` bump** (additive). The hand-adapted flow below remains valid.

**Request.**

```json
"models": {"lib": "asap7_bsimcmg.lib"},
"corners": {"process": ["tt", "ff", "ss"], "supply_v": {"vdd": [0.7]}, "temperature_c": [25]},
"options": {"osdi_preload": ["pdks/asap7-sim/osdi/bsimcmg.osdi"]}
```

**Prerequisite failures are errors, never passes.** Without the module (or
with an ngspice that cannot load it) every corner is `status: "error"` with
a `prerequisite missing: ...` diagnostic naming the capability:
`unsupported_model_level` (the `level = 72` line above),
`osdi_abi_mismatch` (`NGSPICE only supports OSDI v0.3 but ...`, ngspice <
44) or `osdi_load_failed` (`Library x.osdi couldn't be loaded`). A missing
`.osdi` file is refused up front (`osdi_preload file not found`). The
`unsupported_model_level` diagnostic suppresses the follow-on
`model_bin_range` code, which would misattribute the failure to a width bin.
`tests/test_asap7_bsimcmg_sim.py` skips with the missing capability named
when the corpus, the module or a loading ngspice is absent.

**Verification status (2026-10-13).** Verified end to end on a Linux x86-64
host with ngspice-46 (KLU, OSDI ABI 0.4) after `scripts/fetch-pdks.sh` and
`scripts/fetch-asap7-sim-toolchain.sh`; Xyce was not used. Provenance:

| Item | Value |
|------|-------|
| Simulator | ngspice-46, `pre_osdi` + `devhelp` load of `bsimcmg_va` verified by the fetch script |
| Compiler | OpenVAF-Reloaded `osdi_0.4-153-g2e066436` (sha256 `9c570bf8...`) |
| Model source | BSIM-CMG 111.0.0, dwarning/VA-Models `6099b4e1`, tarball sha256 `357d6956...` |
| Compiled module | `pdks/asap7-sim/osdi/bsimcmg.osdi`, sha256 `4e755d14e901a84600124be5cb73e36302117b6cfc694e52ffc17640945cd9e3` (also in `environment.osdi_preload`) |
| Model cards | lambdapdk 0.2.17 `7nm_{TT,FF,SS}_160803.pm`, TT sha256 `684708eec0f7d5960be1df6a045de811c8dd2d6b0e1ed7d0f805a3f697f262fc` |

Command: `pytest tests/test_asap7_bsimcmg_sim.py` (the extracted
`INVx1_ASAP7_75t_R` / `NAND2xp5_ASAP7_75t_R` from `asap7sc7p5t_28_R.gds.gz`
via `klt extract --deck asap7`, adapted, then `klt sim` transient with
`options.osdi_preload`; Vdd = 0.7 V, 25 C, 1 fF load, input rising edge at
~110 ps). Both extracted `M` cards (`L`, total `NFIN`, no `AS/AD/PS/PD`/`NF`)
were accepted by the BSIM-CMG instance parameter set without changing
`finfet_card`. Observed results (`tpd_fall` is input 50% to output 50% falling):

| Cell | Corner | `vout_low` (V) | `vout_high` (V) | `tpd_fall` (ps) |
|------|--------|----------------|-----------------|-----------------|
| INVx1 | TT | 1.06e-7 | 0.7000 | 9.18 |
| INVx1 | FF | 1.18e-7 | 0.7000 | 8.06 |
| INVx1 | SS | 9.30e-8 | 0.7000 | 10.45 |
| NAND2xp5 | TT | 2.84e-7 | 0.69996 | 11.82 |
| NAND2xp5 | FF | 3.17e-7 | 0.69996 | 10.18 |
| NAND2xp5 | SS | 2.51e-7 | 0.69995 | 13.93 |

Rail-to-rail swing and the FF < TT < SS delay ordering hold for both
topologies. This run executed locally through `klt sim` (the report's
`environment.remote` was null); it is a six-simulation functional check, not
a corner grid. A stock ngspice without the module still produces the
`unsupported_model_level` diagnostic above.

## Corner axes

- **`corners.process`** (`array<string | {"name": string, "sections":
  (string | {"lib": string, "section": string})[]}>`, optional) —
  process-corner axis. Each entry is either:
  - a **bare string** — opaque `.lib` section name passed through to
    `models.lib` (e.g. sky130's `tt`/`ss`/`ff`/`sf`/`fs`, or a mismatch
    variant like `tt_mm` — no schema change needed for those). Emits a
    single `.lib <models.lib> <name>` card.
  - a **bundle object** `{"name": str, "sections": [...]}` — a named
    corner backed by *multiple* `.lib` sections, emitted as one `.lib`
    card per entry in `sections`, **in declaration
    order** (ordering matters when the section set has interdependent
    global switch params — see gf180mcu below). `name` is what shows up as
    `corner_id`/the response's `process` field and what `corners.exclude[].process`
    matches against; it need not equal any of the section strings.

    Each `sections[]` entry is itself either a **bare string** (that section
    is read from `models.lib`, emitting `.lib <models.lib> <section>`) or an
    object **`{"lib": str, "section": str}`** naming its *own* model library
    for that section, emitting `.lib <lib> <section>` — see "Per-section
    corner libraries" below.

  Selecting a process corner needs a model library; `models.lib` is only
  required when this axis is present — and, since
  [#2522](https://github.com/2AMLogic/klayout-tools/issues/2522), only when
  at least one selected section actually reads from it (a bundle whose
  *every* section names its own `lib` needs no `models.lib` at all). Omit
  `corners.process` entirely for a request that doesn't care about process
  (single point, no `.lib` card emitted).

  The bundle form exists because not every PDK's vendor model deck ships a
  single all-device section per named corner. **sky130**'s
  `sky130.lib.spice` does (`tt`/`ss`/`ff`/`sf`/`fs` each covers every device
  family), so a bare string suffices there. **gf180mcu**'s
  `sm141064.ngspice` does not: it has no all-device corner sections at
  all — a named corner is a *bundle* of per-device-family sections (MOS
  `typical`/`ff`/`ss` plus `bjt_*`/`diode_*`/`res_*`/`moscap_*`/`mimcap_*`),
  so a gf180mcu `"ss"` corner needs the bundle form:

  ```json
  "corners": {
    "process": [
      "typical",
      { "name": "ss", "sections": ["ss", "bjt_ss", "diode_ss", "res_ss", "moscap_ss", "mimcap_ss"] }
    ]
  }
  ```

  A bare string and a bundle object may appear side by side in the same
  `corners.process` array (as above); a single-section bundle
  (`{"name": "tt", "sections": ["tt"]}`) is functionally equivalent to the
  bare string `"tt"`.

  **Known-good mismatch mechanisms (per-device variation):** Until full Monte
  Carlo orchestration lands, hand-rolled MC harnesses can reference the
  validated per-device-variation mechanism for each PDK's vendor model deck.
  Note the two PDKs differ structurally — sky130 selects a mismatch `.lib`
  section, while gf180mcu toggles a model parameter:

  - **sky130A**: `tt_mm` is confirmed to resolve correctly in
    `libs.tech/ngspice/sky130.lib.spice` and produces plausible per-device
    variation (validated by sky130-bandgap's `pnp-mismatch` simulation harness).
    The `_mm` suffix pattern extends to other process corners (`ss_mm`, `ff_mm`,
    etc.), following the same validation principle: the section must exist in
    the model library and produce trustworthy device-level parameter spread
    over multiple Monte Carlo samples.
    Poly resistors (`sky130_fd_pr__res_*`) are covered too: their subcircuits
    draw per-instance `AGAUSS` terms (`res_match`, `rend`) scaled by
    `MC_MM_SWITCH`, so two identical instances differ under `tt_mm` (measured
    on the volare sky130A build `c6d73a35…`, re-checked 2026-10-29 on `f6eeac7…`:
    `res_high_po.model.spice` still carries 3 upper-case `AGAUSS` terms and no
    lower-case `agauss` (#3420); note the term is upper-case, so a
    case-sensitive `grep agauss` misses it). The corner-level `var_mult` is a
    separate term shared by all instances.
  - **ihp-sg13g2**: Section-based like sky130. `cornerMOSlv.lib` /
    `cornerMOShv.lib` define plain `mos_<corner>` sections plus
    `mos_<corner>_mismatch` sections; only the `_mismatch` ones include the
    per-instance `agauss()` mismatch subcircuits (`sg13_lv_nmos`/`sg13_lv_pmos`,
    `sg13_hv_nmos`/`sg13_hv_pmos`). `mos_tt_stat` is process-statistical, not
    mismatch. `cornerRES.lib` works the same way for the poly resistors
    (`rsil`/`rppd`/`rhigh`): `res_typ_mismatch`, `res_bcs_mismatch` and
    `res_wcs_mismatch` include `resistors_mod_mismatch.lib`, whose `nsmm_*`
    terms are `gauss()` draws gated on `mm_ok`, while the plain `res_<corner>`
    and `res_typ_stat` sections include `resistors_mod.lib`, which pins them
    to the constant `1` (IHP-Open-PDK v0.3.0, 2026-12-08, #9479).
    `cornerCAP.lib` and `cornerHBT.lib` follow the same two-section pattern
    for two more families (#9494). `cap_typ_mismatch`, `cap_bcs_mismatch` and
    `cap_wcs_mismatch` include `capacitors_mod_mismatch.lib`, whose
    `cap_cmim`/`cap_rfcmim` subcircuits scale the MIM core by
    `(1 + (cap_carea_mm - 1) / sqrt(l*w*1e12))` with
    `cap_carea_mm = agauss(1, 0.01, (mm_ok != 1 ? 0 : 1))` — a per-instance
    area term gated on `mm_ok` — while the plain `cap_<corner>` and
    `cap_typ_stat` sections include `capacitors_mod.lib`, whose subcircuits
    set `mm_ok=0` and a constant `scale` (`cap_typ_stat` then adds
    `capacitors_stat.lib`'s one-draw-per-run `gauss()` process parameters
    `mc_cap_carea`/`mc_cap_cpara`). Likewise `hbt_typ_mismatch`,
    `hbt_bcs_mismatch` and `hbt_wcs_mismatch` include
    `sg13g2_hbt_mod_mismatch.lib`, whose `npn13G2*` subcircuits draw
    `qarea = agauss(1, 0.1, (mm_ok != 1 ? 0 : 1))` and apply it as the
    BJT's `area`, while the plain `hbt_<corner>` and `hbt_typ_stat` sections
    include `sg13g2_hbt_mod.lib`, whose subcircuits carry no `qarea` at all
    (`hbt_typ_stat` adds `sg13g2_hbt_stat.lib`'s `mc_vbic_*` process
    statistics instead). The `pnpMPA` subcircuit carries no such term in
    either deck (IHP-Open-PDK v0.3.0, 2026-12-08, #9494).
    **Diodes have no mismatch section at all**: `cornerDIO.lib` offers only
    `dio_tt`/`dio_ss`/`dio_ff` and `dio_tt_stat` (global process statistics
    for the Schottky device, not per-instance mismatch), `sg13g2_esd.lib`
    models the ESD diodes as plain level-1 `.MODEL` cards with no statistics,
    and `diodes.lib` states "NO statistics" on the antenna diodes — so a
    `vary: "mismatch"` run samples no diode mismatch whichever sections are
    selected.
    `family_mismatch` judges each family from **its own** sections only, so a
    request that names sections of several families — in the explicit
    `corners.process[].sections[]` `{lib, section}` shape or not — gets one
    answer per family: `mosfet` from the `mos_*` sections, `resistor` from
    the `res_*` sections, `capacitor` from the `cap_*` sections and `bipolar`
    from the `hbt_*` sections, each `active: true` when every one of them
    ends in `_mismatch`, `false` when none does, and `null` when the family
    has no selected section or they are mixed. For a mix — e.g. one corner on
    `mos_tt_mismatch` and another on plain `mos_ss` — the note names the
    sections on each side and says mismatch is active at some selected
    corners and not others; only the no-selected-section case gets the static
    "could not be determined (set corners.process)" note (#9495). `diode` is
    `active: false` whatever is selected, with a note naming the files above.
    A request selecting `mos_tt_mismatch`, `res_typ_mismatch` and `dio_tt`
    therefore reports `mosfet` and `resistor` `true` and `diode` `false`;
    adding `cap_typ_mismatch` and `hbt_typ` to it also reports `capacitor`
    `true` and `bipolar` `false`.
    Within a selected `_mismatch` section, each device subcircuit gates its own
    draws on an instance parameter, `mm_ok` (`agauss(nom, sigma, (mm_ok != 1 ?
    0 : 1))`, defaulted to `1` inside the subcircuit), so a *single* instance's
    mismatch is switched off by putting `mm_ok=0` on its instance line — what
    `monte_carlo.instances` does (see "Per-instance mismatch selection").
    Note `sg13g2_hbt_mod_mismatch.lib` is ISO-8859 encoded, so a plain
    `grep agauss`/`grep mm_ok` reports it as a binary file and prints nothing:
    the HBT subcircuits **do** carry `mm_ok`-gated `agauss()` terms
    (`grep -a`, 2026-11-13, #5487).
  - **gf180mcu**: Mismatch works differently — there is **no** corner-suffixed
    `_mm` section to select. `sm141064.ngspice` (`libs.tech/ngspice/`) exposes
    only plain corner sections (`typical`, `ss`, `ff`, `sf`, `fs`, plus
    per-device-family variants like `res_typical`/`bjt_typical`), and every one
    of them pulls in the same internal mismatch includes — `fets_mm` for MOS
    devices and `bjt_mc` for BJTs. Per-instance mismatch is enabled by the
    model-level netlist parameter `sw_stat_mismatch` (`0` = off, `1` = on; it
    scales the per-device `delvto`/`mulu0` terms), with global
    process-statistical spread gated by the companion `sw_stat_global`
    parameter. Because these are `.param` switches baked into the corner —
    **not** selectable `.lib` section names — you set them directly in the deck;
    `corners.process`, which only chooses a section name, cannot toggle them.
    gf180-bandgap's `mc-untrimmed` harness validates exactly this path: it loads
    the plain `typical`/`res_typical`/`bjt_typical` sections and turns mismatch
    on per run via `sw_stat_mismatch: 0|1`, never by pointing `corners.process`
    at an `_mm` section.

    **The resistor family is the exception: `sw_stat_mismatch` does not
    enable it.** The poly-resistor subcircuits carry the per-instance
    mismatch hook — body resistance multiplied by `(1 + mis_r *
    sw_stat_mismatch)` — but `mis_r`'s default is a hardcoded `0`, and the
    accompanying Pelgrom-style sigma formula (`var_r = ... / sqrt(par *
    r_l * r_w)`, `mis_r = agauss(0, var_r, 1)`) ships **commented out** in
    the vendored deck. A run with `sw_stat_mismatch: 1` samples real
    variation for MOS and BJT devices and **none** for resistors, with
    nothing in the request, deck, or log distinguishing that from "this
    family contributes negligibly" (issue #355). The disabled
    coefficient's numeric value is also undocumented — no published PDK
    source states it is the intended value or under what conditions it was
    extracted; a caller who enables it by overriding the subcircuit
    parameter from the instance line is relying on a constant the PDK does
    not stand behind in any documented way, with no independent source to
    validate it against short of silicon. `klt sim` surfaces this
    structurally (never assumes it silently): see "Per-family
    mismatch-activity report" below — a `monte_carlo.vary` request
    including `"mismatch"` reports the resistor family's
    `family_mismatch[].active` as `false`, never lumped in with the active
    MOS/BJT families.

  To scale or switch off these mechanisms from the request rather than by
  hand, use `monte_carlo.mismatch_scale` (sky130 and gf180mcu through their
  global switch — verified linear in both vendored decks; sg13g2 MOS through
  its libraries' own `_mm` sigma `.param`s, whose effect on the sampled
  `stddev` is **not yet measured** against the real models
  ([#5503](https://github.com/2AMLogic/klayout-tools/issues/5503)) — see
  "Monte Carlo sampling").

  For untested process corners or PDK variants not listed above, verify that
  the section (sky130-style) or the mismatch switch (gf180mcu-style) resolves in
  the actual `.lib` file before using it in production.

- **`corners.supply_v`** (`object`, optional) — keyed by voltage-source name
  (`vdd`, `vdda`, …), each an array of volts. **The key is the source's full
  element name including its type letter** (case-insensitive): a source
  `Vdd` takes key `vdd`, a source `Vclkhi` takes key `vclkhi`, and a bare
  `clkhi` matches nothing
  ([#9463](https://github.com/2AMLogic/klayout-tools/issues/9463)).
  **Multiple keys sweep together by index** (rails move as a set, not a cross
  product) — all arrays must be the same length. Each value becomes an
  `alter <key>=<value>` command in the generated `.control` block, so `<key>`
  must name a top-level independent voltage source (for `.param vdd_val=1.8` /
  `Vdd vdd 0 DC {vdd_val}`, the key is `vdd`, the source -- not `vdd_val`).
  **Not a `.param`.** ngspice evaluates `.param` expressions when it parses
  the deck, and `alter <param>=<value>` addresses no device: ngspice only logs
  `no such device or model name <param>` and simulates the nominal value, so
  a sweep keyed by a parameter used to report N identical `pass` corners
  (#2867). `klt sim` now rejects, with a `SimError` before any probe, local
  run or `remote`/`batch` submission, a key the netlist declares as a
  top-level `.param` (multi-name `.param a=1 b=2` lines and `+` continuations
  included, case-insensitive) with no element of that name; the message names
  the key and, when a top-level voltage source reads the parameter, that
  source. To sweep the parameter itself (a `SIN()` amplitude or frequency, a
  bias current) use a parameter axis, `corners.params` (#3035), rather than
  `supply_v`. A name declared as both a `.param` and an element is the
  element, and stays valid. This check follows `.include`/`.lib` references
  looking for an element of that name; if any reference cannot be resolved
  and read, the key is not rejected (an unresolved declaration is never
  assumed absent). Hierarchical names are never treated as parameters.
  **Unknown keys (#2894).** A key that names no element and no `.param` in
  the fully resolved netlist closure (a typo; matching is case-insensitive)
  is rejected with a `SimError` naming the key, because `alter` on it would
  address nothing; when a declared voltage source is a near-miss of the key —
  `clkhi` against a source `Vclkhi`, or `iclkhi` against it — the message
  names it (`did you mean 'vclkhi'`,
  [#9463](https://github.com/2AMLogic/klayout-tools/issues/9463)). Not
  rejected when any `.include`/`.lib` reference cannot be resolved, nor for
  hierarchical keys such as `x1.vdd`. Over an unresolved closure, a key that
  names no element among the declarations this host *could* read, while a
  readable voltage source is such a near-miss, is instead reported as a
  report-level `supply_v_near_miss` warning in `diagnostics[]` (also in
  `--dry-run`) carrying `key` and `candidates`: ngspice-47 only logs
  `Error: no such device or model name clkhi` and then simulates the nominal
  value in every corner, so nothing else in the report says the rail was not
  swept. See "Failure classification" below.
  **Scalar sources only.** ngspice's `alter` silently has no effect on an
  independent voltage source with an explicit transient waveform
  (`PWL`/`PULSE`/`SIN`/`EXP`/`SFFM`/`AM`), so `klt sim` rejects such a request
  up front with a `SimError` naming the target, the waveform and the
  unsupported override -- before any probe, local run or off-host
  (`remote`/`batch`) submission. A mixed grid fails as a whole; a waveform
  source with no `supply_v` entry is unaffected, and bare-value/`DC` sources
  keep the scalar override. The check covers the actual expanded corner points
  (including a fleet shard's `_explicit_points`). It is a lexical inspection of
  the netlist body only (case-insensitive names, `+` continuations, comments
  ignored, `.subckt`-local declarations ignored), **not** a complete SPICE
  parser: `.include`d/`.lib` files and hierarchical targets are not resolved,
  so a waveform declared there is not detected, and an unresolved declaration
  is never assumed to be DC. The rejection message names
  `corners.supply_waveforms` for a PWL/PULSE source; to sweep a ramped supply
  see the next entry.
  **Corner identity ([#5870](https://github.com/2AMLogic/klayout-tools/issues/5870)).**
  Each swept value is spelled into the `corner_id` (and hence the
  artifact-directory slug) as `X.XXX` when that three-decimal spelling
  round-trips, and at full precision otherwise — `0`, `1.5e-9` and `5e-7`
  produce three distinct IDs where the legacy three-decimal formatting
  collapsed all sub-milli rungs into one. Two declared points that still
  resolve to one `corner_id` are refused with a `SimError` naming both
  (mirroring `corners.units`), so one simulation can never be mis-attributed
  to several corners through a shared artifact directory. On
  `remote`/`batch`, a grid containing such a value must be answered by a
  runner image that spells it the same way: every returned corner must echo
  the dispatched `corner_id`, otherwise the request fails with error code
  `supply_precision_unsupported_worker` and reports no result. A grid whose
  values are all exactly representable at three decimals keeps its legacy
  IDs byte-for-byte and is not gated. The spelling is also a **mandatory**
  registry feature (`lossless supply_v corner_id spelling`, unreleased): a
  release that contains it pins the minimum runner version and adds the
  pre-launch detector, so `--dry-run` refuses an older runner image before
  anything is submitted.
- **`corners.supply_waveforms`** (`array<string>`, optional; issue #2902) —
  names of `corners.supply_v` keys whose top-level **`PWL(...)`/`PULSE(...)`**
  source is *rescaled* per corner instead of `alter`ed. Every entry must also
  be a `corners.supply_v` key (with `corners.units`, a `supply_v` key of
  **every** unit, see [Explicit unit list](#explicit-unit-list-cornersunits));
  no `alter` is emitted for it. The corner runs
  against a per-corner copy of the netlist (`netlist.supply_waveforms.cir`
  in the corner directory; relative `.include` targets are made absolute) in
  which the source's voltage levels are multiplied by `supply / peak`, where
  `peak` is the signed nominal level of largest magnitude: **the rail's peak equals the
  swept supply value** and every other level moves proportionally (a
  `PWL(0 0 1u 0.9 2u 1.8)` ramp swept to `1.2` becomes
  `PWL(0 0 1u 0.6 2u 1.2)`; `PULSE` scales `V1`/`V2`; times and trailing
  options such as `r=` are untouched). A negative-going source is swept with negative `supply_v`
  values (`PWL(0 0 1n -1.8)` at `-1.62` scales by `0.9`); a `supply_v` whose
  sign disagrees with the source's peak is rejected rather than mirrored, and
  a zero supply flattens it. The rewrite is fail-closed: only plain numeric
  levels in a parenthesised list of a top-level source are rewritten, and a
  `{param}`/expression level, `SIN`/`EXP`/behavioural source, a source with
  no waveform, or one declared only in an `.include`d file or `.subckt` is
  rejected before any run with an error naming the source. Works on every
  backend, including `--backend batch` (the worker reads the same field).
  `--op-lint` honours it too: its deck skips the `alter` and includes the same scaled copy.
  Each affected corner report gains an additive `supply_waveforms` object,
  keyed by source, that discloses what was simulated:

  ```json
  "supply_waveforms": { "vdd": { "waveform": "pwl", "rule": "scale-peak-to-supply",
    "supply_v": 1.2, "nominal_peak_v": 1.8, "scale": 0.6667,
    "nominal_levels_v": [0.0, 1.8], "effective_levels_v": [0.0, 1.2] } }
  ```

  The key is absent for requests that do not use the option. A `.param`-driven
  ramp level is not rewritten (use a numeric literal or the parameter axis,
  #3035). `analysis_steps[]` per-step `alter`s keep their own waveform
  rejection (#3117).
- **`corners.variants`** (`array<{"name": string, "sources": {<source>: number | string}}>`,
  optional, issue #3252) — named, *correlated* bias arrangements crossed with
  the other axes (outer to inner: process, `supply_v`, variants, temperature).
  Each variant is its own corner unit, so a variant that fails to converge
  yields `status: "error"` for that unit only; sibling variants at the same
  PVT point still report. Not combinable with `corners.units` (units are
  executed as given, not crossed; the request is refused). `name` (letters, digits, `_`, `.`, `-`; unique) is
  appended to `corner_id` as `/@<name>` (so ids and artifact paths never
  collide) and reported as an additive `corners[].variant` field (absent when
  the axis is unused). Each `sources` value is a number or an arithmetic
  expression (`+ - * /`, parentheses, numbers, and *other source names of the
  same variant*, e.g. `"vb": "va*0.5"`), resolved host-side to a number
  before `alter <source>=<value>`; cycles, unknown names and malformed
  expressions are rejected before any corner runs, naming the offender. A
  variant source overrides a same-named `corners.supply_v` key; the resolved
  values appear in `corners[].supply_v`. The `supply_v` rules apply to variant
  source keys (no waveform sources, no `.param`s). `exclude[]` entries may
  match `{"variant": "<name>"}`. Works with `monte_carlo`, `--resume`,
  `local-parallel`, and `remote`/`batch` (the variant crosses the corner wire
  as an additive field; payloads without it still parse). **Refused for
  `engine: "xyce"`** (no `alter` equivalent). Additive: no `schema_version`
  bump.
- **`corners.temperature_c`** (`array<number>`, optional) — degrees Celsius,
  one `.temp <value>` card per point. Defaults to `[27]` when omitted.
- **`corners.params`** (`object`, optional, [#3035](https://github.com/2AMLogic/klayout-tools/issues/3035))
  — a numeric design-parameter axis: SPICE parameter names mapped to
  equal-length, nonempty arrays of finite JSON numbers. Use it for a
  parameter-dependent resistor, bias value, trim code, or a waveform
  amplitude/frequency that must vary across PVT *within one request*, without
  pretending the coordinate is a supply voltage.

  ```json
  {"corners": {"temperature_c": [27, 85],
               "params": {"rload": [1000, 2000], "code": [0, 1]}}}
  ```

  This expands to four points, in this order: 27 °C/row 0, 27 °C/row 1,
  85 °C/row 0, 85 °C/row 1 (row *i* is `rload=array[i], code=array[i]`).

  - **Rules.** Names match `[A-Za-z_][A-Za-z0-9_]*`, are normalized to
    lowercase, and may not repeat case-insensitively or start with `mc_`
    (reserved for Monte Carlo). Values are numbers only — no booleans,
    `null`, `NaN`/`Infinity`, or expression strings. `null`, `[]`, unequal
    lengths and duplicate (normalized) rows are rejected. A name may not
    appear in both `corners.params` and `corners.supply_v`
    (case-insensitive); the request is refused before any dispatch.
  - **Expansion order**, outer to inner: process → supply → temperature →
    parameter row. Monte Carlo samples stay inside the expanded point.
    Parameter arrays always zip by index; there are no process-zipped,
    dependent or sparse parameter axes.
  - **What a parameter addresses.** An existing *top-level* `.param`
    declaration, in the request's netlist or anything it `.include`s. The
    requested value replaces the declared default and every expression that
    reads it (instance values, `SIN()` amplitude/frequency, dependent
    `.param`s) is re-evaluated. The deck applies it as `alterparam <name>=<value>`
    for each name, then **one** `reset`, before the saved-set `save all`, the
    supply `alter` commands and the analysis; `.temp`, `.options`, the
    Monte Carlo seed card and `options.osdi_preload` are unaffected. A name no
    top-level `.param` declares is a `SimError` before dispatch (when the
    `.include`/`.lib` closure cannot be fully read, the scan defers and the
    engine's own `alterparam ... not found` instead grades that corner
    `error` with a `netlist` diagnostic). Subcircuit-local parameters and
    arbitrary text injection are not supported, and source cards are never
    rewritten.
  - **Precedence with `supply_v`.** Parameters are evaluated first, instance
    `alter`s after: if a parameter sets a source's default, an explicit
    `corners.supply_v` override of that source wins its value. Note that
    `alter` addresses *instances* and never updates a `.param` definition —
    that is what this axis is for.
  - **Identity.** `params` (the normalized scalar map, integral values as
    integers) is echoed on each corner report and in `_explicit_points`. For a
    parameter point the `corner_id` gains `/params:<pairs>` before any
    `/mc<N>` suffix: pairs are sorted lowercase names joined by commas, each
    `name=value`, values in the shortest round-trip decimal (integral values
    as integers, negative zero as `0`) — never three-decimal rounding or
    voltage units. Example: `default/novdd/27C/params:code=1,rload=2000`.
    A request with no (or an empty) `params` keeps its legacy IDs and slugs
    byte-for-byte. The artifact directory of a parameter point is the existing
    PVT slug plus `_params_` plus the full hexadecimal SHA-256 of the UTF-8
    `corner_id` (MC suffix included), so close-valued parameters never share a
    directory. Checkpoint identity uses the complete ID and the existing
    request fingerprint.
  - **Support.** ngspice on `local`/`local-parallel`, and on `remote`/`batch`
    **with an updated worker image** (one built from a `klt` that includes
    `corners.params`). `engine: "xyce"` with `corners.params` fails before
    execution, and `--op-lint` refuses a corner that carries parameters.
    An older worker silently ignores the unknown field, and the runner
    version check compares only major.minor, so it cannot tell such an image
    apart. `klt sim` therefore checks the answer: every returned corner must
    echo the dispatched `corner_id` and `params`, otherwise the request fails
    with error code `params_unsupported_worker` and reports no result. Update
    the runner image, or use a local backend. As a *case* axis the parameter
    form costs one ngspice process per case per PVT point; when the cases
    differ in structure or start state instead, the replicated-deck shape
    with `options.measurement_cases` keeps one process per PVT point — see
    "Choosing the shape for a large per-case grid" above.
- **`corners.temperature_param`** (`string`, optional, [#3994](https://github.com/2AMLogic/klayout-tools/issues/3994))
  — binds a top-level `.param` to the grid temperature. For every point the deck
  gets `alterparam <name>=<temperature_c>` next to any `corners.params` row, before
  the single `reset`, so a deck that reads `temp_c` (per-instance `dtemp` offsets,
  temperature-coefficient measures) sees the point's temperature. It adds no axis
  and no cross product: `temperature_c: [-40, 27, 125]` with
  `temperature_param: "temp_c"` is three points.

  ```json
  {"corners": {"temperature_c": [-40, 27, 125], "temperature_param": "temp_c"}}
  ```

  - **Rules.** The name follows the `corners.params` rules (lowercased, not `mc_*`)
    and may not also be a `corners.params` or `corners.supply_v` key, nor be
    combined with `corners.units`. An undeclared name is a `SimError` before
    dispatch, `engine: "xyce"` is refused, and the bound parameter appears in each
    corner's `params` and `corner_id` exactly like a `corners.params` entry. A
    request without the field is unchanged. It rides the batch/remote path through
    the same `params` echo check as `corners.params`.
  - **The other asks in the same report are already covered:** a `.noise`
    analysis is `analysis.noise` on `kind: "twoport"` (#3339), a seeded Monte
    Carlo is `monte_carlo.seed` (no `setseed` needed), and a `batch_concurrency_cap`
    refusal is retried with `batch.capacity_wait_s` / `--wait-for-capacity`
    (default off).
- **`corners.options`** (`object`, optional, [#3125](https://github.com/2AMLogic/klayout-tools/issues/3125))
  — a solver-tolerance axis: ngspice `.options` names mapped to equal-length,
  nonempty arrays of finite numbers, zipped by index and expanded innermost
  (after `params`). `.options` cannot be altered from ngspice's control
  language, so a tolerance ladder cannot be a `foreach` loop in the body; this
  axis keeps it in one request instead of one body copy per rung.

  ```json
  {"corners": {"options": {"reltol": [1e-3, 1e-4, 1e-5]}}}
  ```

  - **Rules.** Same as `corners.params` (finite numbers only, nonempty,
    equal lengths, no duplicate rows, names case-insensitive), with names
    restricted to a numeric solver allow-list: `abstol`, `gmin`, `gminsteps`,
    `itl1`, `itl2`, `itl3`, `itl4`, `pivtol`, `reltol`, `seed`, `srcsteps`,
    `vntol`. Anything else is a `SimError` before dispatch (ngspice would
    silently ignore an unknown `.options` name). Flag and token options such
    as `method` stay in the fixed `options.ngspice_options`.
  - **`seed`** ([#9014](https://github.com/2AMLogic/klayout-tools/issues/9014))
    — a client that derives its own Monte Carlo sample seeds sweeps them as
    one request (one batch job) instead of one request per sample:
    `{"corners": {"options": {"seed": [101, 202, 303]}}}`. Every value must
    be an integer from 1 through 2147483647 inclusive; anything else (a
    fraction, `0`, negative, too large, a boolean) is a `SimError` naming
    `corners.options.seed` before any corner runs. The bounds are measured,
    not conventional: ngspice **skips** an `.options seed=` outside that
    range (`Cannot convert 'option seed=0' to seed value`, ngspice-47) and
    the run stays on its default, unseeded stream, so the corner would echo
    a seed it did not run with. **`corners.options.seed` cannot be combined
    with `monte_carlo`**: the Monte Carlo deck writes its own
    `.options seed=` first and ngspice honors the first card that sets a
    name, so the swept value would be ignored — the request is refused with
    a `SimError` naming both fields. Put the samples on the seed axis
    *instead of* `monte_carlo`. `remote`/`batch` need a runner image that
    carries #9014: an older one refuses the name with the allow-list error
    above before any simulation, so nothing is silently dropped.
  - **Deck.** One `.options name=value ...` card per point, written *ahead of*
    the `.include`d body. ngspice honors the **first** `.options` card that
    sets a name (measured on ngspice-46), so the corner's value wins over a
    body-level `.options reltol=` and over `options.ngspice_options`.
  - **Identity.** Each corner report echoes `options` and its `corner_id`
    gains `/options:<pairs>` after any `/params:` segment and before `/mc<N>`
    (e.g. `default/novdd/27C/options:reltol=0.0001`); the artifact directory is
    the PVT slug plus `_params_` plus the SHA-256 of the whole ID, as for
    `corners.params`. A request without the field keeps its IDs, slugs and
    decks byte-for-byte.
  - **Support.** ngspice on every backend. `remote`/`batch` need an updated
    worker image: every returned corner must echo the dispatched `corner_id`
    and `options`, otherwise the request fails with error code
    `options_unsupported_worker`. `engine: "xyce"` fails before execution, and
    `--op-lint` refuses a corner that carries options.
- **`exclude`** (`array<object>`, optional) — partial corner specs
  (`process`, `temperature_c`, `supply_v`, `params`, and/or `options`) dropped
  from the expansion, for sparse matrices. `exclude[].params` is an exact-match
  subset of a point's `params` map (names case-insensitive, values compared
  numerically), ANDed with the other selector keys; naming a parameter the
  request does not sweep is a `SimError`. `exclude[].options` works the same
  way against `corners.options`.

Expansion is deterministic and odometer-style: process outermost, supply
next, temperature next, parameter row next, option row innermost — the same corner list, same
order, every run against the same request.

### Explicit unit list: `corners.units`

The crossed axes above always produce a full cross product. For adaptive
refinement (a few extra samples at specific coordinates) or a dependent sweep
(a source level scanned `0..supply` *per* supply value), pass
**`corners.units`** instead: a non-empty array of
`{"process"?, "temperature_c"?, "supply_v"?: {rail: number}}` records, each
executed exactly as given with no crossing
([#2993](https://github.com/2AMLogic/klayout-tools/issues/2993)).

```json
"corners": {
  "units": [
    {"process": "tt", "temperature_c": 27, "supply_v": {"vdd": 1.8, "vin": 0.90}},
    {"process": "tt", "temperature_c": 27, "supply_v": {"vdd": 1.8, "vin": 0.95}},
    {"process": "ss", "temperature_c": 125, "supply_v": {"vdd": 1.62, "vin": 0.81}}
  ]
}
```

- Omitted fields collapse to the crossed form's defaults (`process` none,
  `supply_v` `{}`, `temperature_c` 27); `process` accepts the same string or
  bundle forms; `supply_v` values are **scalars**, not arrays.
- `corner_id`/slug are unchanged, so a unit naming the same coordinates as a
  crossed point has an identical `corner_id` (`--resume` checkpoints and
  `pre_completed` reuse work across both forms). `corners[]` in the report is
  in record order, and `monte_carlo` clones each unit as usual.
- Mutually exclusive with `corners.process` / `supply_v` / `temperature_c`
  and with `exclude`; an empty list, a non-object record, an unknown record
  key, an array-valued `supply_v`, or two records with the same `corner_id`
  (supply is formatted to 3 decimals, so 0.1004 V and 0.1001 V collide) is a
  `SimError`.
- `corners.supply_waveforms` (#2902) may accompany `corners.units`
  (issue #4981): the top-level array applies to every unit, and each name
  must be a `supply_v` key of every unit, whose value is the supply the
  PWL/PULSE source is rescaled to (no `alter` is emitted). A unit missing the
  rail is a `SimError` naming the unit index. Per-unit waveform lists are not
  supported.
- Works on every backend, including `remote`/batch (the worker re-expands the
  same list).

### Per-section corner libraries

gf180mcu's bundle above still reads every section from **one** file. Some
PDKs instead ship one corner library *per device family* — separate
MOS / capacitor / bipolar corner files, each with its own section names — so
a single named corner needs `.lib` cards against several different paths. A
`sections[]` entry may therefore name its own library
(issue [#2522](https://github.com/2AMLogic/klayout-tools/issues/2522)):

```json
"models": { "pdk": "somepdk", "lib": "libs.tech/ngspice/mos.lib" },
"corners": {
  "process": [
    {
      "name": "ss",
      "sections": [
        "ss",
        { "lib": "libs.tech/ngspice/moscap.lib", "section": "moscap_ss" },
        { "lib": "libs.tech/ngspice/bjt.lib", "section": "bjt_ss" }
      ]
    }
  ]
}
```

emits, in declaration order:

```
.lib <resolved models.lib> ss
.lib <resolved moscap.lib> moscap_ss
.lib <resolved bjt.lib> bjt_ss
```

- **Same resolution rule as `models.lib`.** A `lib` ref is joined against
  the resolved PDK variant directory when the request names a PDK
  (`models.pdk`/`models.pdk_root`), otherwise `$VAR`/`~` are expanded and a
  relative path is joined against the request file's own directory — see
  "Model library resolution" below.
- **Existence-checked before any corner is dispatched**, with a named error
  (`corner section library not found: <path>`, exit `1`), the same posture as
  `models.lib`'s own `model library not found`. It never surfaces as a
  per-corner ngspice parse failure deep inside a sweep.
- **Mixed forms are fine**, as above: a bare-string section and a
  per-section-lib object may appear in the same `sections` array. Bare
  strings keep binding to `models.lib`, byte-for-byte as before.
- **`models.lib` becomes optional** when every section of every selected
  corner names its own library — the case for a PDK with no all-device
  library to point it at. `environment.models_lib` then reports
  `{"path": null, "scope": "absent"}` with a null `models_lib_sha256`.
- **Provenance.** `environment.corner_section_libs` lists each distinct
  per-section library, in first-appearance order, as
  `{name, path, scope, sha256}` — normalised exactly like
  `environment.models_lib` (an out-of-repo PDK file reports
  `{"path": null, "scope": "external"}`), because `models_lib_sha256` alone
  no longer answers "which models produced this result". Present only when a
  request declares per-section libraries. A resumable sweep's checkpoint
  fingerprint keys on these hashes too, so editing one of those files
  invalidates the checkpoint exactly like editing `models.lib` does.
- **The same cards reach every deck** — the `fail_fast_probe` deck, the
  `--op-lint` deck, and the Xyce cross-validation deck all emit a corner's
  `.lib` cards from one shared code path, so a lint or an oracle run can
  never read different models than the sweep it accompanies.
- **Off-host backends resolve the refs on their own box.** `remote`/`batch`
  forward the refs **as declared** (this host's absolute paths would be
  meaningless there) and the remote host resolves them against its own
  `$PDK_ROOT`/request directory, exactly as it already resolves
  `models.lib`. Per-section libraries are *not* staged by default — same as
  `models.lib`, and unlike the netlist's `.include` closure (set
  `options.stage_model_inputs: true` to ship them; see "Staging the
  request's model inputs" above) — so express
  them PDK-relative (`models.pdk` + a relative `lib`) rather than as an
  operator-local absolute path if the request may run off-host. The
  *orchestrator* still resolves and existence-checks every ref locally to run
  the preflight above, so it needs its own readable copy even when the corners
  themselves run elsewhere — exactly as `models.lib` already behaves.

## Monte Carlo sampling

`request.monte_carlo` (optional) re-runs each expanded corner point `n`
times with a fresh, reproducible random seed, standing in for the
per-instance device variation a mismatch-aware model library's behavioral
parameters (`AGAUSS`/`GAUSS` calls, e.g. sky130's `mc_mm_switch`/
`mc_pr_switch`-gated device parameters) draw on:

```json
{ "monte_carlo": { "n": 300, "seed": 20260801, "vary": "mismatch", "k_sigma": 3 } }
```

Each sample is reported as its own `corners[]` entry (raw, per-sample
values), *and* reduced to a per-measurement statistical verdict under
`measurements[].monte_carlo` — see "Monte Carlo statistics" below.

- **`monte_carlo.n`** (integer, required) — number of samples per expanded
  corner point. Must be a positive integer.
- **`monte_carlo.seed`** (integer, required) — the base seed the entire
  sample sequence derives from (see "Seed contract" below).
- **`monte_carlo.vary`** (string, required) — which axis of variation this
  sample sequence exercises: `"mismatch"`, `"process"`, or `"both"`.
- **`monte_carlo.seed_scope`** (string, optional, default `"per_corner"`) —
  what keys each sample's seeds besides `seed` and `sample_index`:
  `"per_corner"`, `"shared"` or `"point"`. See "Seed scope" below.
- **`monte_carlo.seed_mode`** (string, optional, default `"derived"`) —
  how each sample's `rndseed` (the integer written as `.options seed=`) is
  produced: `"derived"` or `"sequential"`. See "Seed mode" below.
- **`monte_carlo.mismatch_scale`** (number, optional, finite, `>= 0`) —
  scales the per-instance mismatch sigma by this factor (issue #3942), for
  a negative control (`2.5` = a known-bad variant at 2.5x nominal sigma) or
  a determinism control (`0` = per-instance mismatch exactly off). `klt`
  writes the `.param` card(s) that apply it into each sample's deck, after
  the `.lib` and the netlist `.include` so they are the last definition and
  win over the model deck's own defaults. Two PDK shapes are supported, and
  a `models.pdk` resolving to neither (or naming none) is an application
  error, never a silently ignored field:

  - **A global multiplicative switch** — `mc_mm_switch` for sky130,
    `sw_stat_mismatch` for gf180mcu (verified linear in both vendored
    decks). One card; the value *replaces* the switch, whose active value
    is `1`, so `1` reproduces nominal sigma. Echoed as
    `environment.monte_carlo.mismatch_scale` plus `mismatch_param` (the
    switch applied). Omitting the field leaves the deck's own default in
    place — gf180mcu's `design.ngspice` sets `sw_stat_mismatch=0` — so a
    `vary: "mismatch"` sweep can come back with `stddev: 0` on every row;
    the `mc_no_spread` warning (see "Failure classification" below) says so.
  - **Per-sigma library `.param`s** — `sg13g2`, which has no global switch
    (issue #5486). Its MOS mismatch magnitudes are plain `.param`s defined
    by the libraries a `mos_<corner>_mismatch` section pulls in (e.g.
    `sg13g2_lv_nmos_delvto_mm`), so `klt` reads **every** `.param
    <name>_mm = <number>` reachable from the selected section(s) out of the
    resolved libraries at request time — names and nominals are never
    hardcoded in `klt`, so a PDK pin bump cannot leave a stale value
    behind — and writes one `.param <name>=<nominal × scale>` card per
    sigma. Echoed as `environment.monte_carlo.mismatch_scale` plus
    `mismatch_params` (an object: parameter name → value written), so the
    response names exactly what was changed. **The reach is MOS-only**:
    only `mos_*_mismatch` sections are scanned, so sg13g2's resistor,
    capacitor and HBT mismatch (separate corner files) are left at nominal
    — if such a section is also selected and the netlist instantiates that
    family, the report carries a
    `mismatch_scale_unreached_family` warning (see "Failure
    classification" below).
    A sigma that merely *lives* in a scanned library is scaled: on
    `cornerMOShv.lib`'s `mos_*_mismatch` sections that includes the two
    `sg13g2_hv_svaricap_*_mm` geometry sigmas, and `mismatch_params` lists
    them. Refused before any corner is dispatched when no selected section
    is a `mos_*_mismatch` section, when the libraries cannot be read on the
    submitting host, when they define no `_mm` sigma at all, when a
    sigma they *do* define has a value that is not a plain numeric literal
    (an expression such as `'0.5*2'`, or a reference to another parameter;
    a scale-factor suffix like `4n` is read normally), or when the selected
    section itself contains a one-argument `.lib <token>` line (#7671) —
    ambiguous between a section name and an include, and reading it as a
    section opener would end the scan mid-section. Those refusals
    name the offending parameter or line and the file: leaving one sigma at
    nominal while its siblings are scaled would be a *partially* scaled run,
    and `mismatch_params` — which lists only what was written — would not
    show the omission. Never a silently unscaled, or partially scaled, run.

    **Not yet measured on real models.** Unlike the switch families above,
    the effect of these cards on the sampled `stddev` of an ngspice run
    against the vendored sg13g2 decks has not been measured — the deck
    contents are verified (byte-level, in CI), the live sampled spread is
    not. Treat an sg13g2 `mismatch_scale` `negative_control` as unproven
    until [#5503](https://github.com/2AMLogic/klayout-tools/issues/5503)
    lands that measurement and replaces this paragraph with its result.

  Omitted, decks and responses are unchanged. Echoed per sample as
  `corners[].monte_carlo.mismatch_scale`, only when declared. Scaling a
  family that `family_mismatch` reports `active: false` (gf180mcu
  resistors, capacitors) changes nothing for that family, and the report
  says so. Independently seed the control (`seed`) from the nominal run.
  On `remote`/`batch` the resolved cards ride the pushed points, and a
  runner too old to apply them refuses the job rather than running it
  unscaled (`mismatch_params` is a mandatory runner feature).
- **`monte_carlo.quantiles`** (array\<number\>, optional) — percentiles in
  `[0, 100]` reported per measurement. Defaults to `[5, 50, 95]` (the
  median plus the symmetric tails). Duplicates are dropped; declaration
  order is preserved and becomes the response key order.
- **`monte_carlo.k_sigma`** (number, optional) — the sigma multiple `k` for
  the run-wide limit-window check (see "Monte Carlo statistics"). Omit for
  no window check. Overridable per measurement with
  `measurements[].k_sigma`.
- **`monte_carlo.window_scope`** (string, optional) — which population's
  `mean ± k*sigma` window gates status: `"pooled"` (default) or
  `"per_corner"` (see "Pooled vs. per corner"). Anything else is an
  application error.

`monte_carlo` is orthogonal to `corners.*`: the PVT axes still select
*which* process/supply/temperature points are simulated — including an
already-supported mismatch-enabled `.lib` section like sky130's `tt_mm`
(see "Corner axes" above) — while `monte_carlo` asks for each of those
points to be re-run `n` times with a different seed. A request combining
both expands to `corner_count * monte_carlo.n` total runs.

**Seed contract.** `monte_carlo.seed` makes the derived per-sample seed
integers reproducible: the same `seed` always derives the same per-sample
seed values, in any process, on any machine — the derivation is
SHA-256-based, never Python's salted built-in `hash()`. Those integers are
stable; the random *draws* ngspice produces from them are not part of the
contract. Reproducing a given sample's draws requires the same engine build,
netlist, model inputs and request. Identical seeds do not guarantee identical
draws across ngspice versions or builds (a different build can draw a
different sequence from the same `.options seed=`, shifting measurements by
far more than run-to-run noise on a fixed engine), nor bit-identical
numerical measurements. This matters when comparing local, `--backend batch`
and `--backend remote` results, which may run different ngspice builds:
compare `environment.engine_version` first. A matching version string is
useful provenance but does not uniquely identify every build, and a
mismatch means per-sample differences are not evidence about the circuit.
Each sample derives two independent components — `process_seed`
and `mismatch_seed` — plus a combined `rndseed` written into the generated
deck as `.options seed=<rndseed>` (ngspice's documented mechanism for
seeding `AGAUSS`/`GAUSS`/`random()`, which must appear before the netlist's
`.lib`/`.include` cards). `mc_process_seed`/`mc_mismatch_seed` are also
exposed as plain `.param`s in the deck, for a netlist body that wants to
reference a per-axis seed directly. `monte_carlo.seed`, `n`, and `vary` are
echoed back in the response's `environment.monte_carlo` (plus `quantiles`
and `k_sigma`, each only when the request declared it); each sample's own
derived values are on that sample's `corners[]` entry, under
`monte_carlo: {sample_index, seed, process_seed, mismatch_seed}` — see
"JSON schema" below.

**What the seed contract does not cover (issue #2963).** It governs
`agauss`/`gauss`/`random()`-style draws only. ngspice's transient-noise
sources (`trnoise()` / `trrandom()` on `V*`/`I*` sources) are not seeded by
`.options seed=`; their generator defaults to the process id. Re-running the
same request without an explicit transient-noise seed redraws their noise (see also
[#2490](https://github.com/2AMLogic/klayout-tools/issues/2490), per-engine-build
reproducibility, and [#2937](https://github.com/2AMLogic/klayout-tools/issues/2937),
the combined seed), and samples run in separate batch jobs or hosts can share
a noise stream. When the netlist (or its scanned `.include` closure, including
`.subckt` bodies) declares such a source, `environment.monte_carlo` gains
`unseeded_sources` (sorted `[{"name", "keyword"}]`), `unseeded_sources_note`,
and, if part of the closure could not be scanned,
`unseeded_sources_not_scanned`; a warning is also printed to stderr. Requests
without such sources keep their `environment.monte_carlo` shape unchanged.
When `options.transient_noise_seed` is set, the note and stderr warning give
the replay behavior for the source kinds listed. A `trrandom` source replays
with that seed in each fresh corner process. A `trnoise` source redraws.
The source list still includes both kinds because neither follows
`monte_carlo.seed`. For the sources covered by a transient analysis, see
"Transient noise coverage" under "Engine".

**Seed scope (paired and split-stable draws).** By default
(`seed_scope: "per_corner"`, also what you get when the field is absent) a
sample's seeds are keyed on the point's *position* in this request's expanded
corner list, so sample *k* is a different die at every corner, a single-point
request always uses position 0, and reordering axes or splitting a grid
across requests changes the draws. The default preserves the previous seed sequence.
Two opt-in scopes change only that key:

| `seed_scope` | Seeds keyed on | Use it for |
|---|---|---|
| `per_corner` (default) | position in the expanded corner list | unchanged behaviour |
| `shared` | `sample_index` only | paired draws: sample *k* is the same die at every corner (calibrate at one condition, measure at another) |
| `point` | the point's own identity (process / sections, supplies, temperature) + `sample_index` | split-stable draws: any partition or reordering of a grid, or a single-point re-run, draws the same samples as the full grid |

Under every scope the negative control below still holds (the axis not in
`vary` stays pinned). The scope is echoed as `environment.monte_carlo.seed_scope`
and on each sample's `corners[].monte_carlo.seed_scope`, only when the request
declared it. An unknown value is rejected before any corner runs. A
`resume` checkpoint written under one scope is not reused under another.
For `--backend remote`/`batch` a non-default scope is resolved client-side and
the already-derived seeds are shipped to the job (the way a fleet shard is),
so a runner that predates the field cannot silently drop it and fall back to
`per_corner`.

**Seed mode (pinning the ngspice seed).** By default (`seed_mode: "derived"`,
also what you get when the field is absent) each sample's `rndseed` is a
SHA-256 derivation of `seed` and the sample's process/mismatch seeds. With
`seed_mode: "sequential"` it is exactly `seed + sample_index`, so a campaign
previously run with a documented `.options rndseed = base + draw_index` rule
can be re-expressed as a `monte_carlo` request draw-for-draw. Only `rndseed`
changes: `process_seed`/`mismatch_seed` stay derived, so the `vary` negative
control and `injected` draws behave as before. The value does not depend on
`seed_scope` or the corner, so sample *k* gets the same `rndseed` at every
corner. `sequential` requires `1 <= seed` and `seed + n - 1 < 2147483647`
(ngspice skips `.options seed=0`, so `seed: 0` would run sample 0 unseeded);
otherwise the request is rejected before any corner runs, as is an unknown
mode. In `derived` mode `seed: 0` is valid (it is the base seed, not the
`rndseed`), and a `rndseed` that derives to `0` is folded to `1` — the only
derivation this changes.
The mode is echoed as `environment.monte_carlo.seed_mode` and on each
sample's `corners[].monte_carlo.seed_mode`, only when the request declared it.
A `resume` checkpoint written under one mode is not reused under another, and
for `--backend remote`/`batch` a non-default mode ships the already-resolved
seeds to the job. Reproducibility across ngspice builds is still out of scope.

**Deterministic negative control.** A seed component only varies across
samples when `monte_carlo.vary` actually asks for that axis — requesting
`vary: "process"` derives a different `process_seed` per sample but the
*same* `mismatch_seed` for every sample of a given corner, and vice versa
for `vary: "mismatch"`. Sigma=0 holds for the reported seed fields and for
decks/netlists that consume `mc_mismatch_seed` directly. It does **not**
hold for a deck that draws mismatch from ngspice's own RNG
(`agauss`/`gauss` in `.param` expressions, as the gf180mcu deck does):
ngspice receives only the combined `.options seed=<rndseed>`, which is
derived from both components and so still changes per sample under
`vary: "process"`. For such decks the working control is to switch the
deck's own mismatch off (e.g. gf180mcu `sw_stat_mismatch=0`) and confirm
sigma=0. The control guards against a
broken/no-op sampler that silently produces no variation at all (or
variation from an unrelated source): the axis nobody asked to vary is
provably pinned, not just "happens to look the same" this run. Two public
canary repos (gf180-bandgap, sky130-bandgap) already rely on this exact
guarantee — an MC-off point where every sigma must come back exactly `0` —
in their own hand-rolled orchestration; this is that same guarantee shipped
as first-class `klt sim` behavior.

**Unique sample IDs.** Each sample's `corner_id` and artifact directory
extend the corner it was drawn from with a `/mc<sample_index>` suffix (e.g.
`tt/1.620V/27C/mc0`, `tt/1.620V/27C/mc1`, …) so per-sample logs never
collide under `options.keep_artifacts`, and `exclude`d requests won't be
sampled since they aren't in the corner list. Invalid `monte_carlo` fields
(missing `n`/`seed`/`vary`, a bad `vary` value, `n < 1`) raise `SimError`
before any corner runs — the same "the sweep never started" class as an
unresolvable netlist or unsupported backend.

**Per-family mismatch-activity report.** Turning on the deck's global
mismatch switch/section does not guarantee *every* device family in the
netlist actually gets per-instance variation — see "Known-good mismatch
mechanisms" above: gf180mcu's poly-resistor subcircuits carry the mismatch
hook, but its default is a hardcoded `0` and the vendored deck ships the
Pelgrom-style sigma formula commented out, while MOS and BJT ship that
formula active under the *same* switch. A run whose request, deck, and log
all say "mismatch on" gives no signal that the resistor family was silently
excluded — this is the exact gap issue #355 is about.

When `monte_carlo.vary` is `"mismatch"` or `"both"`, the response's
`environment.monte_carlo` carries an additional `family_mismatch` array:
one entry per distinct device family the netlist instantiates (detected
from plain SPICE element types — `R`/`C`/`D`/`Q`/`M` — and from
recognised keywords in `X` subcircuit-call names, e.g. `nfet_03v3` →
`mosfet`, `res_xpoly_1p1000pl` → `resistor`; gf180mcu's own passive names
`ppolyf_*`/`npolyf_*`/`nplus_*`/`pplus_*`/`rm<N>` → `resistor` and
`cap_mim_*` → `capacitor`, both reported `active: false`), each stating whether that
family's mismatch is structurally active in the selected PDK deck:

```json
{
  "family_mismatch": [
    { "family": "mosfet", "active": true, "note": "..." },
    { "family": "resistor", "active": false, "note": "..." },
    { "family": "capacitor", "active": null, "note": "..." }
  ]
}
```

The family list is built from the netlist's whole `.include`/`.inc`
closure (the same set recorded under `environment.netlist_closure`), not only
the top-level file, so a wrapper testbench reports the families its included
flat netlist instantiates (issue #2928). When the closure is more than the
lone top-level file, or part of it could not be scanned, an additive
`environment.monte_carlo.family_mismatch_scan` object discloses
`scanned` (repo-relative file paths) and `not_scanned` (`{target, reason}`:
`env_var`/`pdk_root` directives left to the executing host, `unreadable`, or
`unresolved: ...` when the closure could not be resolved and only the
top-level file was scanned). Families defined only behind a user `.subckt`
call whose body is in an unscanned file are not expanded.

- **`active: true`** — this family's per-instance mismatch is structurally
  live in the selected deck under the request's global mismatch
  switch/section.
- **`active: false`** — this family's mismatch is structurally disabled in
  the selected deck regardless of the global switch (e.g. gf180mcu's poly
  resistor), or the PDK ships no mismatch model for it at all (ihp-sg13g2's
  diodes) — a hard-zero-mismatch family is **never** reported as sampled.
  For ihp-sg13g2's section-selected families (MOS, resistor, capacitor, HBT)
  `false` also means "the selected sections are all plain": the note says
  which.
- **`active: null`** — not independently verified: either the family has no
  curated entry for the resolved PDK, or `models.pdk` was omitted so the PDK
  itself could not be determined. Treat any spread for a `null` family as
  unconfirmed, not as evidence mismatch was (or wasn't) sampled.

The PDK is resolved from `models.pdk` (e.g. `"gf180mcuC"` → PDK family
`"gf180mcu"`, mirroring the family-prefix resolution `klt extract`'s
device-model binding already uses); the curated table currently covers
gf180mcu (MOS/BJT active, resistor structurally disabled — see above),
sky130 (MOS/BJT active under an `_mm`-suffixed section) and ihp-sg13g2 (MOS,
resistor, capacitor and HBT active under their own `*_mismatch` sections,
diode structurally absent — see "Known-good mismatch mechanisms"). Every
other family
and every unrecognised/omitted PDK reports `active: null`. This report is
informational only — `klt sim` does not gate `status` on it, and it is
independent of the per-measurement statistics rollup described in "Monte
Carlo statistics" below: the rollup reduces whatever spread the samples
*did* produce, while this report says whether a given family could have
contributed any spread at all. Read them together — a family reported
`active: false` explains a near-zero `stddev` that the rollup alone would
leave ambiguous. It exists so a caller (or a human) reading the response
can tell a genuinely-sampled family from a structurally-excluded one without
reading the vendored model deck line by line.

### Per-instance mismatch selection

`monte_carlo.instances` (optional, issue #2995) turns local mismatch on for a
subset of instances, so a spread can be attributed to a device group without a
hand-written netlist wrapper:

```json
"monte_carlo": {
  "n": 200, "seed": 7, "vary": "mismatch",
  "instances": { "include": ["xm1*", "xm2*"], "exclude": ["xm1_tail"] }
}
```

`include` and `exclude` are case-insensitive globs over **top-level `X`
(subcircuit) instance names** of the request netlist. An instance is
randomised when it matches `include` (or `include` is empty) and does not match
`exclude`. At least one list must be non-empty. The netlist you wrote is not
modified; a gated copy runs.

How every other `X` instance has its mismatch switched off depends on the PDK,
because the PDKs differ structurally:

- **sky130, gf180mcu — wrapper mode.** Both decks gate mismatch with a
  model-level `.param` (`mc_mm_switch`, `sw_stat_mismatch`), so klt wraps the
  instance in a generated one-instance subcircuit that sets that parameter to
  `0` locally. The instance line, including `m` and every other parameter,
  moves *inside* the wrapper verbatim, so nothing is forwarded across the extra
  hierarchy level. Hierarchical probes of a wrapped instance gain one level
  (`xm1.xm1_klt`).
- **ihp-sg13g2 — instance-parameter mode**
  ([#5487](https://github.com/2AMLogic/klayout-tools/issues/5487)). sg13g2 has
  no global switch to shadow: its `*_mismatch.lib` device subcircuits write
  every term as `agauss(nom, sigma, (mm_ok != 1 ? 0 : 1))` and default
  `mm_ok=1` *inside each subcircuit*, which shadows any enclosing `.param`.
  klt therefore rewrites the unselected instance's own line to carry
  `mm_ok=0` (replacing an `mm_ok=` already on the line rather than duplicating
  it, and folding any `+` continuation into the rewritten line). **No wrapper
  subcircuit is generated, so hierarchical probe names are unchanged.**

  An end-of-line comment (`$ ...`, `; ...` or `// ...`, on the instance line
  or on any of its `+` continuations) is separated from the element before the
  rewrite and re-attached after it, so `mm_ok=0` is always written into the
  element and never inside the comment — ngspice discards everything after the
  comment marker, so a parameter written there would leave the instance
  randomised while the report said `randomised: false`. For the same reason an
  `mm_ok=` that appears only inside a comment is not treated as an existing
  assignment. `//` opens a comment anywhere on the line; `$` only at the start
  of a line or after whitespace (`w=1u$2` is a value, not a comment).

  **Which lines break an element, measured (ngspice-47, 2026-11-13, #5498).**
  ngspice drops some lines *before* it folds `+` continuations, so a
  continuation after one of them still belongs to the element above. klt folds
  the same way; reading it the other way round either attaches the
  continuation's parameters to a comment (leaving the element's own `mm_ok`
  untouched) or claims parameters ngspice never applied. Probe: `.subckt rr a
  b foo=1 mm_ok=1` holding `R1 a b {1k + mm_ok*1k}` across 1 V, deck
  `X1 n1 0 rr` / *the line below* / `+ mm_ok=0`, where `-1.0e-03` means
  `mm_ok=0` was honoured and `-5.0e-04` means it was not:

  | Line between the element and its `+` continuation | ngspice | Folds? |
  | --- | --- | --- |
  | blank or whitespace-only | `-1.0e-03` | yes |
  | `*` comment line (any indent) | `-1.0e-03` | yes |
  | `$ ...` only (any indent, `$note` too) | `-1.0e-03` | yes |
  | `// ...` only (any indent) | `-1.0e-03` | yes |
  | `; ...` only (any indent) | `-5.0e-04` | **no** |

  A `;`-only line is the exception: it **breaks** the element, and the `+`
  after it attaches to the comment and is discarded with no warning. klt ends
  the element there too, gates the first line alone, and leaves the orphaned
  continuation exactly as written. For the lines that do fold, the comment or
  blank line itself is re-emitted after the rewritten element rather than
  deleted with the continuation it sat inside.

  Because `mm_ok` is only honoured by a subcircuit that declares it, klt
  writes it **only** onto an instance whose subcircuit definition it has read
  and found to declare it — on the `.subckt` line (`sg13_lv_nmos`) or in a body
  `.param` (`cap_cmim`). Definitions are read from the request netlist's
  `.include` closure and from the `.lib <file> <section>` closure of the
  sections this run's corners select; klt keeps **no** list of device names, so
  a PDK pin bump that renames or adds a device needs no change here. An
  unselected instance whose subcircuit does not declare `mm_ok` — a user
  subcircuit, or a PDK device with no such gate — is refused with a `SimError`
  naming the instance and the subcircuit, before any corner is dispatched.

  That refusal is the point, not a limitation: ngspice **aborts** on
  `mm_ok=0` applied to a subcircuit declaring no parameters at all
  (`Mismatch: 0 formal but 1 actual params.`), but **silently accepts** it on
  one declaring any *other* parameter and leaves the devices inside still
  randomised — so guessing would make klt report `randomised: false` for an
  instance that was still randomised.

  **What "declares it" does and does not establish.** klt checks that the
  subcircuit *declares* `mm_ok`, which is what makes the instance-line
  override legal; it does not trace whether the subcircuit then passes the
  parameter down to the devices inside it. A subcircuit that declares `mm_ok`
  and ignores it would be reported as gated while its devices still varied.
  Every `mm_ok`-bearing sg13g2 device subcircuit does use it (that is what the
  `(mm_ok != 1 ? 0 : 1)` term is), so this is a caveat for a hand-written
  wrapper that declares the parameter for pass-through and forgets to forward
  it — not for PDK devices.

**Verified on ngspice-47 with a real IHP-Open-PDK install (2026-11-13,
#5487).** Two identical diode-connected `sg13_lv_nmos` (`w=1u l=0.13u`), each
fed 10 µA, under `corners.process: ["mos_tt_mismatch"]`, `n=12`,
`seed=20261113`. With `exclude: ["xm2"]`, the randomised device's `v(d1)` had
`stddev` `8.136e-3` V while the gated `v(d2)` had `stddev` **exactly** `0.0`
(every sample `0.5495592` V). With `exclude: ["x*"]` (`negative_control:
true`) both measurements read `0.5495592` V, **identical** to the same deck run
under the plain `mos_tt` section. A gated instance's operating point can still
move at the ~4e-9 relative level with what else is in the deck, so treat
"within 1e-6 relative of the mismatch-off run", not exact equality, as the
negative-control criterion.

**Verified on ngspice 46 with sky130A (2026-10-16, #3442).** Wrapping every
`X` instance under `tt_mm` removed all spread (8/8 samples exactly `0.0`, the
same as a mismatch-off run), so the PDK model cards do resolve the local
`mc_mm_switch=0` in the wrapper's scope. With `xm1`/`xm2` randomised the
`vdiff` stddev was 10.7 mV, and `m` is carried inside the wrapper verbatim.
ngspice 42 has not been compared (unverified).

Refused up front with a `SimError`: a glob that matches no `X` instance (or
only non-subcircuit elements), a hierarchical glob (`.`/`/`), `vary:
"process"`, a `models.pdk` whose family has neither a known mismatch switch nor
a known instance parameter (supported today: `gf180mcu`, `sg13g2`, `sky130`),
an unselected sg13g2 instance whose subcircuit does not declare `mm_ok` (above),
and the `remote`/`batch` backends. Instances inside user `.subckt` bodies and
in `.include`d files are not gated individually.

The response adds `environment.monte_carlo.instance_mismatch`:

```json
{
  "switch": "mc_mm_switch",
  "include": [], "exclude": ["xm1"],
  "instances": [
    { "instance": "XM1", "model": "sky130_fd_pr__nfet_01v8", "randomised": false },
    { "instance": "XM2", "model": "sky130_fd_pr__nfet_01v8", "randomised": true }
  ],
  "negative_control": false
}
```

`switch` names whichever gate the run used: the shadowed model-level `.param`
in wrapper mode, or the instance parameter (`"mm_ok"`) in instance-parameter
mode. `negative_control: true` means every `X` instance was excluded: that run should
reproduce the mismatch-off run under the same seed, so diff it against one to
catch a wrapper that drops a parameter. The report states which instances were
gated, not that the PDK model responded to the switch. Whether the remaining
instances draw the same values as an ungated run under the same seed depends on
the engine's random-stream ordering and is not guaranteed by klt. Worked
example: `examples/sim/request-monte-carlo-instances.json`. Key names and entry
shape are intended to stay consistent with the injected-mismatch proposal in
#2911.

**Design-owned (injected) mismatch — `monte_carlo.injected`.** When a PDK's
resistor/capacitor model has no per-instance mismatch hook (the
`active: false`/`null` families above), declare the mismatch the design
injects itself and let `klt sim` own the draws and report them:

```json
{
  "monte_carlo": {
    "n": 300, "seed": 20260801, "vary": "mismatch",
    "injected": [
      { "pattern": "xr*", "parameter": "m", "relative_sigma": 0.02,
        "distribution": "gaussian" }
    ],
    "injected_scale": 1
  }
}
```

- **`injected[]`** — each entry has exactly one of `instance` (exact element
  name) or `pattern` (`fnmatch` glob over the netlist closure's element
  names, including those inside `.subckt` bodies; matching is
  case-insensitive and hierarchy is flat), plus `parameter` (a label that
  names the param), `relative_sigma` (a number in `(0, 1)`), and an optional
  `distribution` (`"gaussian"` default, or `"uniform"` with the same
  standard deviation).
- **`injected_scale`** (number ≥ 0, default `1`) — global factor on every
  sigma: `0` turns the injection off (a negative control: every draw is
  applied as exactly `1.0`), `3` inflates it (a positive control).
- **How it is applied.** `klt` does not rewrite your netlist. Per sample it
  writes `.param mc_inj_<instance>_<parameter>` (the multiplier
  `1 + relative_delta`) and `..._delta` (`relative_delta`) into the deck —
  names lower-cased, runs of non-alphanumerics as `_`, e.g. `xr1` + `m` →
  `mc_inj_xr1_m` — and the netlist body consumes them
  (`XR1 a b rh m='mc_inj_xr1_m'`). A declaration whose selector matches no
  instance, or whose param the netlist closure never references, is
  rejected before any corner runs, so an injection is never reported live
  while nothing consumes it. Other validation errors: unknown keys, a
  non-positive or `≥ 1` sigma, an unsupported distribution, a duplicated
  `(instance, parameter)`.
- **Draws.** Each draw is a SHA-256 function of the sample's
  `mismatch_seed`, the instance and the parameter — klt-recorded values, not
  ngspice's `agauss` stream — so the same request reproduces the same draws
  and changing `n` (or other axes) never shifts another sample's draws.
  `vary: "process"` pins `mismatch_seed`, so injected draws are identical
  across samples (the same deterministic negative control as above).
- **Per-sample record.** Each `corners[].monte_carlo` gains an additive
  `injected[]` of `{instance, parameter, draw, relative_delta, value}`
  (`draw` is the unit-variance draw; `relative_delta = injected_scale *
  relative_sigma * draw`; `value = 1 + relative_delta`).
- **`family_mismatch`.** Injected families are appended (PDK-table entries
  are unchanged) as `{family, active, source: "injected", parameter,
  relative_sigma, distribution, instances, note}`; `active` is `true` only
  when `injected_scale > 0` and `vary` includes mismatch. The block appears
  for an injected request even when `vary` is `"process"`. The environment
  also echoes `injected_scale`. If the PDK's own mismatch for the same
  family is active too, the entry's `note` says the two compose.
- **Backends.** The draws ride the existing per-point seed wire, so the
  `batch`/`remote` fleets carry them unchanged; validation against the
  netlist closure happens on the orchestrating host.

Worked example: `examples/sim/request-monte-carlo-injected.json` (with
`testbench-mc-injected.spice`).

## Deterministic per-instance mismatch slopes (`mismatch_sensitivity`, [#10179](https://github.com/2AMLogic/klayout-tools/issues/10179))

A Monte Carlo spread says how much a measurement varies; it does not say
which device, and which of its parameters, the variation comes from.
`request.mismatch_sensitivity` answers that without sampling: for one scalar
transient measurement it moves one primitive mismatch input of one named
instance at a time, reports the signed slope, scales it by the one-device
sigma the selected model itself defines for that instance, and combines the
terms in quadrature at each PVT point.

```json
"mismatch_sensitivity": {
  "measurement": "ia",
  "probes": [
    {"instance": "xa", "parameter": "delvto"},
    {"instance": "xa", "parameter": "mulu0"},
    {"instance": "xc", "parameter": "mulu0", "step": 0.005}
  ]
}
```

| Field | Type | Description |
|---|---|---|
| `mismatch_sensitivity.measurement` | string, required | `name` of an entry of `request.measurements` declared with `spice` or `expr` — the scalar the slopes are taken of. Every other measurement is still read in every unit. |
| `mismatch_sensitivity.probes[]` | array\<object\>, required, non-empty | One primitive input of one instance each. A given `(instance, parameter)` may appear once. |
| `probes[].instance` | string, required | A top-level `X` instance of the netlist **or of a flat `.include` it resolves on this host** (case-insensitive, no hierarchy). The instance must be defined exactly once. |
| `probes[].parameter` | string, required | `"delvto"` (threshold shift, **V**, offset from `0`) or `"mulu0"` (low-field mobility multiplier, **dimensionless**, offset from `1`). |
| `probes[].step` | number | Positive finite half-width `h` of the central difference, in the parameter's units. Defaults: `1e-3` V for `delvto`, `1e-2` for `mulu0`. |

The request uses the original circuit, include and PDK files as they are.
Nothing is added to them by hand — no selector parameters, no copied device
wrappers:

1. **Locate.** Each probed instance is found in the netlist's `.include`
   closure, and the device wrapper it instantiates (`pfet_06v0`, say) is read
   from exactly the `.lib` sections this request's corners select.
2. **Rewrite a copy.** In a scratch copy of the closure the instance is
   re-pointed at a generated copy of its wrapper,
   `klt_msens_<device>`, which differs from the PDK's in two ways only: it
   takes two extra formals (`klt_delvto=0 klt_mulu0=0`) and its primitive
   reads `delvto='klt_delvto' mulu0='1+klt_mulu0'` instead of the model's
   random terms. The instance wires them to one generated top-level `.param`
   per probe (`klt_msens_<instance>_<parameter>`, default `0`). The caller's
   files are never written; a copied file's relative `.include` and `.lib`
   references are made absolute.
3. **Random variation off.** The copy redefines the PDK's statistical
   switches — `sw_stat_global` and `sw_stat_mismatch` for gf180mcu — to `0`
   as its last cards, so neither global nor local random variation runs, even
   under a body or `models.param_file` that switches them on. A
   `corners.params` axis may not sweep either switch or a generated name.
4. **Run.** Each PVT point (process × supply × temperature × `corners.params`
   row) becomes `1 + 2 × len(probes)` ordinary corners: the nominal unit (all
   offsets `0`) and a `+step`/`−step` pair per probe with every other offset
   at `0`. The offsets ride the existing `corners.params` mechanism
   (`alterparam` + `reset`), so each unit is a normal `corners[]` entry whose
   `params` and `corner_id` say exactly what it simulated.

With both offsets at `0` the primitive sees `delvto=0` and `mulu0=1`, which
is what the PDK's own wrapper gives it with its switches off: the nominal
unit reads what the untouched circuit reads. A **positive `mulu0` step
raises the primitive's multiplier** (`mulu0 = 1 + offset`), whatever sign the
wrapper gives its own random draw (gf180mcu writes `1 - mis_k*…`).

### Slope, sigma and contribution

- **Slope.** `slope = (m(+h) − m(−h)) / (2h)`, signed, in measurement units
  per volt (`delvto`) or per unit multiplier (`mulu0`). Both raw readings and
  their `corner_id`s are in the report. A reading is a `.meas` value as
  ngspice prints it (six significant digits), so at the default steps a slope
  keeps about three digits; widen `step` for a flatter measurement, narrow it
  if the response is visibly nonlinear over ±`h`.
- **Sigma.** Read from the selected model, not from a table in klt: the
  wrapper's primitive carries `delvto='<draw>*sw_stat_mismatch'` /
  `mulu0='1±<draw>*sw_stat_mismatch'`, the draw is
  `agauss(0, <variation>, <level>)`, and `sigma = |variation / level|` with
  the wrapper's `.param` chain evaluated at the instance's own geometry (an
  instance-line value, else the wrapper's default). For gf180mcu that is
  `0.7071 · par_vth|par_k · 1e-6 / sqrt((l − par_l) · par · (w − par_w))`.
  `sigma_model` records the draw, the variation expression, the sigma level
  and every numeric input used.
- **Modelled zero.** A coefficient the model sets to zero (gf180mcuD's
  `nfet_06v0` has `par_k=0`) gives `sigma: 0.0` with
  `sigma_status: "modelled"`, and its contribution is the number `0.0` even
  when the slope is not zero.
- **Unavailable coefficient.** `sigma: null`, `sigma_status: "unavailable"`
  and a `sigma_reason` when the wrapper passes no such term to its primitive
  (gf180mcuD's `nfet_06v0_nvt` passes neither), the term is not the shape
  above, or the geometry is not a numeric literal on the instance line
  (`w={wp}`). The slope is still measured and reported.
- **Budget.** `contribution = |slope| · sigma` per probe (the sign stays in
  `slope`), and `sigma_total = sqrt(Σ contribution²)` over the probes of one
  PVT point — the probes are treated as independent, and points are never
  combined with each other. If any requested term is missing (an unavailable
  coefficient, or a unit whose reading failed) the point has
  `complete: false`, `sigma_total: null`, the reason in `missing[]`, and the
  quadrature sum of the terms that *are* available under
  `sigma_of_available_terms`, so a partial sum is never mistaken for a total.

The block is a report, not a check: it never changes a corner's or the
run's `status`. A first-order budget is only as good as its probe list — a
device you did not probe contributes nothing to `sigma_total`.

### Report

The report gains one additive top-level object (absent without the request
field; `schema_version` unchanged):

```json
"mismatch_sensitivity": {
  "measurement": "ia",
  "unit": "A",
  "method": "central_difference",
  "pdk_family": "gf180mcu",
  "random_variation": {"sw_stat_global": 0, "sw_stat_mismatch": 0},
  "probes": [
    {
      "instance": "XA", "parameter": "mulu0", "units": "1", "nominal": 1.0,
      "step": 0.01, "param": "klt_msens_xa_mulu0", "model": "pfet_06v0",
      "source": {"path": "examples/sim/dut-mismatch-sensitivity.spice", "scope": "repo"},
      "source_line": 2,
      "instance_line": "XA da ga vdd vdd klt_msens_pfet_06v0 w=10u l=1u par=1 klt_delvto={klt_msens_xa_delvto} klt_mulu0={klt_msens_xa_mulu0}",
      "sigma": 0.001354895157831602, "sigma_status": "modelled",
      "sigma_model": {"draw": "mis_k", "variation": "var_k", "sigma_level": 1.0,
                      "inputs": {"l": 1e-06, "par": 1.0, "par_k": 0.00517, "par_l": 3e-07, "par_w": -4e-07, "w": 9.999999999999999e-06}}
    }
  ],
  "generated_cards": ["* klt sim mismatch_sensitivity (#10179): …", ".param klt_msens_xa_mulu0=0", "…"],
  "points": [
    {
      "corner_id": "typical/novdd/27C", "process": "typical", "supply_v": {}, "temperature_c": 27,
      "nominal": {"corner_id": "typical/novdd/27C/params:klt_msens_xa_mulu0=0", "value": 0.000137323},
      "terms": [
        {
          "instance": "XA", "parameter": "mulu0", "step": 0.01,
          "plus": {"corner_id": "…/params:klt_msens_xa_mulu0=0.01", "value": 0.000138605},
          "minus": {"corner_id": "…/params:klt_msens_xa_mulu0=-0.01", "value": 0.00013604},
          "slope": 0.00012825, "sigma": 0.001354895157831602,
          "contribution": 1.7376530399190296e-07, "status": "ok"
        }
      ],
      "sigma_total": 1.7376530399190296e-07,
      "sigma_of_available_terms": 1.7376530399190296e-07,
      "complete": true,
      "missing": []
    }
  ],
  "complete": true
}
```

| Field | Description |
|---|---|
| `measurement` / `unit` | The measurement the slopes are of, and its declared `unit` (`null` when the measurement declares none). |
| `method` | Always `"central_difference"`. |
| `random_variation` | The statistical switches held at `0` in every unit. |
| `probes[]` | One row per requested probe, in request order: `instance` (as the netlist spells it), `parameter`, `units` (`"V"` or `"1"`), `nominal` (`0.0` or `1.0`), `step`, `param` (the generated `.param`), `model` (the device wrapper), `source` (`{path, scope}` of the file holding the instance) and `source_line` (1-based), `instance_line` (the rewritten line), and the sigma: `sigma`, `sigma_status` (`"modelled"` \| `"unavailable"`), then `sigma_model` or `sigma_reason`. |
| `generated_cards[]` | Every card appended to the top-level netlist copy: the offset `.param`s, the generated wrapper copies, the switch definitions. |
| `points[]` | One budget per PVT point, in corner order: the point's `corner_id`, `process`, `supply_v`, `temperature_c` (and `params` when the request has a `corners.params` axis), `nominal`, `terms[]`, `sigma_total`, `sigma_of_available_terms`, `complete`, `missing[]`. |
| `points[].nominal`, `terms[].plus`, `terms[].minus` | `{corner_id, value}` of the unit read — the same number as that corner's `measurements[]` entry. `value` is `null` with a `reason` when the unit gave no finite reading or ended `status: "error"`. |
| `points[].terms[]` | Per probe: `instance`, `parameter`, `step`, `plus`, `minus`, `slope` (`null` if a reading failed), `sigma`, `contribution` (`null` unless `status` is `"ok"`), `status` (`"ok"` \| `"failed_reading"` \| `"sigma_unavailable"`) and a `reason` when not `"ok"`. |
| `points[].missing[]` | What keeps the point from being a total: `{instance, parameter, reason}` per missing term, and `{term: "nominal", reason}` for a failed nominal reading. |
| `complete` | `true` only when every point is complete. |

### Worked example: gf180mcuD 6 V devices

`examples/sim/request-mismatch-sensitivity.json` probes a flat, design-owned
include (`dut-mismatch-sensitivity.spice`) holding two `pfet_06v0` and one
`nfet_06v0` (all W = 10 µm, L = 1 µm), each with its drain clamped by its own
source so its current is observable on its own
(`testbench-mismatch-sensitivity.spice`). The gates step at 1 ns; `ia`, `ib`
and `ic` are the clamp currents at 5 ns. It needs an installed gf180mcuD PDK
that `klt pdk find --pdk gf180mcuD` resolves:

```bash
klt sim examples/sim/request-mismatch-sensitivity.json --backend local --format json
```

Two temperatures × (1 + 2 × 3 probes) = 14 units. Reference values, ngspice-47
on gf180mcuD `typical` (the `xa` rows reproduce the independent hand
measurement recorded on issue #10179):

| Point | Nominal `ia` | `xa` `delvto` slope | `xa` `mulu0` slope | `xc` `mulu0` slope | Contributions (`delvto`, `mulu0`, `xc`) | `sigma_total` |
|---|---|---|---|---|---|---|
| 27 °C | 137.323 µA | +238.5 µA/V | +128.25 µA | 0 | 0.657 µA, 0.174 µA, 0 | 0.680 µA |
| 85 °C | 126.757 µA | +206.0 µA/V | +120.2 µA | 0 | 0.567 µA, 0.163 µA, 0 | 0.590 µA |

The sigmas are `2.75434 mV` (`xa` `delvto`) and `0.00135490` (`xa` `mulu0`,
from `pfet_06v0`'s `par_k = 0.00517`), and exactly `0` for `xc` `mulu0`
(`nfet_06v0`'s `par_k = 0`). `ib` is identical in all 7 units of each
temperature, so perturbing `XA` leaves `XB` at its nominal input. The `xc`
units do move `ic` (−428 µA per unit mobility at 27 °C); set
`"measurement": "ic"` to budget that current instead — the mobility
contribution stays `0`, because that is what the model says.

### Backends and limits

- **Backends.** Local only (`local`, `local-parallel`): the rewritten closure
  is not forwarded to `remote`/`batch` workers, so an off-host backend is
  refused before anything runs, with a message naming the limitation. That
  includes a host-default `$KLT_SIM_BACKEND=batch` — a request is always more
  than one unit — so pass `--backend local` there.
- **PDK.** `models.pdk` must name a gf180mcu variant: the wrapper shape and
  the statistical switches are that family's. Other families are refused
  rather than guessed at.
- **Engine and analysis.** ngspice, a plain `tran` analysis. Not combinable
  with `monte_carlo` (the request is deterministic) or `--regrade`.
- **Instances.** Top-level `X` instances only, in the netlist or a flat
  `.include` that resolves on this host; an instance inside a `.subckt` body,
  or in an include left to `$VAR` or the PDK root, is not found. The device
  must be a single-MOS wrapper (a PDK one, or a design-owned one in the
  closure — which, having no mismatch term, reports an unavailable sigma). A
  wrapper that two selected process sections define differently is refused;
  probe those corners in separate requests.

## Retrying a non-converged unit (`options.retry_on_convergence_error`)

Issue #2973. One unit of a large `monte_carlo` request can end `status: "error"`
from a purely numerical failure (ngspice "time step too small"). Resubmitting the
whole request is expensive and the rest of the population is already good, so a
request can opt into a per-unit retry:

```json
{ "options": { "retry_on_convergence_error": { "max_attempts": 1, "reltol": 0.003, "method": "gear" } } }
```

`true` is shorthand for the object above; `false`/absent (the default) leaves
every request and report unchanged. Object keys: `max_attempts` (integer >= 1),
`reltol` (number in `(0, 1)`), `method` (`"trap"` or `"gear"`). An unknown key or
a bad value is refused with an application error before any unit runs.

- **Trigger.** Only a unit whose first attempt is `status: "error"` *because of* a
  `nonconvergence` diagnostic (plus the errors that follow from it: the
  missing-measurement / missing-vector errors, `timestep_too_small` and
  `analysis_aborted`). `singular_matrix`, `netlist`, `timeout`,
  `engine_killed` and every other error class are never retried, and a
  `nonconvergence` ngspice recovered from by itself (a `pass`) is not either.
- **Same draw.** The retry re-runs the same unit, so `sample_index` and
  `monte_carlo.{seed,process_seed,mismatch_seed}` are unchanged; only an extra
  `.options reltol=<reltol> method=<method>` card is added to the deck.
- **Recorded.** The returned `corners[]` entry carries a `convergence_retry`
  diagnostic naming the card and whether the retry recovered; its `runtime_s` is
  the total across attempts. A recovered unit contributes to the Monte Carlo
  statistics and `coverage` like any other sample; one that still fails stays
  `error`. With the option set, an `error` unit that is *not* retried carries an
  `info` `convergence_retry` diagnostic (`not retried: error classes <codes> are
  not a nonconvergence failure`), so "not triggered" is distinguishable from
  "ignored"; it never changes the unit's status.
- **Echo.** The resolved policy is reported as
  `environment.retry_on_convergence_error` (only when set).
- **Backends.** `local`/`local-parallel` apply it directly. `remote`/`batch`
  forward the request's `options` verbatim, so the runner applies it itself (the
  runner's `klt` must support the option). `engine: "xyce"` refuses it.

## Tightened re-run of check-failing points (`--regrade`, issue #6778)

A sim acceptance check can fail on a point where the simulator returned a
poor transient solution rather than a property of the circuit (one of 504
VCO tuning curves dipping ~11% at a single Vctrl point under the batch
image's ngspice). The remedy is procedural, not statistical: re-run *only*
the affected units with tightened solver settings, keep both observations,
and let the tightened one carry the grade. No check definition is ever
relaxed by this feature.

Two halves, declared before acquisition — never ad hoc:

**The manifest declaration.** The bench declares its tightened transient
settings on the request itself, so they exist before the first pass ever
runs (a typo is refused on every run, not discovered after a campaign):

```json
{
  "netlist": "vco.spice",
  "analysis": { "kind": "tran", "args": "1n 20u" },
  "corners": { "supply_v": { "vdd": [1.8, 1.62] } },
  "measurements": [
    { "name": "kvco", "expr": "slope(v(freq))", "unit": "Hz/V",
      "limits": { "min": "1.2x nominal" } }
  ],
  "options": { "tightened_rerun": { "tmax": "25p", "reltol": 1e-4 } }
}
```

Keys: `tmax` (the transient's maximum internal timestep — a number of
seconds or a SPICE time literal; requires a scalar `tran` analysis) plus any
name from `options.ngspice_options`' allowlist (`reltol`, `abstol`, ...).
At least one key must be declared; the resolved declaration is echoed as
`environment.tightened_rerun` in *both* passes' reports. The declaration is
inert in a normal run: nothing about the first pass changes.

**The second pass.** After the first report, the checker (the chip repo's
own curve check — it lives outside KLT) supplies the source report, the
failed check's identifier and the affected corner ids; KLT owns selection,
dispatch and the comparison record:

```console
$ klt sim request.json --regrade report.json \
    --check-id vco_curve_dip --corner default/1.620V/27C
```

- **Selection.** `--corner` takes a `corners[].corner_id` from the source
  report (repeatable; each unit is dispatched exactly once; zero `--corner`
  flags submits zero jobs and records `status: "not_checked"`). Unknown,
  duplicated or ambiguous ids are refused before anything is dispatched.
  Seven Vctrl readings that share one transient select the one corner/band
  curve; a brown-out checker can select individual PVT corners.
- **What changes.** Only the declared smaller `tmax` and/or tighter solver
  tolerances. The stimulus, time window, measurements, checker thresholds
  and resolved inputs are preserved — the re-run rides the request's own
  expansion unchanged, so corner ids and Monte Carlo seeds are identical by
  construction. A batch baseline dispatches the subset on batch even when
  it contains one unit (the fleet simulator is the evidence baseline); the
  request's own timeout and refusal accounting apply as ever.
- **The companion record.** Written beside the re-run's artifacts as
  `regrade/<check-slug>/regrade.json` (both attempts' artifacts survive
  side by side; the first pass's are never overwritten). Per selected unit:
  the id, the triggering check, the effective solver settings, **both**
  attempts' values or waveform references, execution status and batch job
  provenance when available. The same checker then re-grades the tightened
  observations — a failure that survives the tightened run stays a failure.
- **Grades.** A completed tightened run grades `pass`/`fail` from its own
  limits. A timeout, missing result or unusable solve grades `unresolved`
  with an explicit reason (and the first observation still in the record) —
  never a `pass`. Exit codes mirror the sweep's: 0 all passed, 3 a failure
  survived, 4 unresolved (or nothing was selected), 1 the re-run could not
  be attempted at all.
- **Refusals.** A request that declares no `options.tightened_rerun`, a
  netlist that drifted since the first pass (`expect_netlist_identity` is
  pinned from the source report), a batch runner too old to apply the
  selection, or a swept `corners.options` axis that already sets one of the
  tightened names — each is a named error, never a silent fallback.

Batch and remote jobs carrying a regrade selection require a worker whose
`klt sim --help` includes `--regrade`. A worker without it refuses the selection
before running any corners. This also distinguishes development builds that
share a release number. Declaring `options.tightened_rerun` on an ordinary
first pass does not require this feature.

`--regrade` composes with `--backend` (an override away from the source
report's backend adds a `warnings[]` note that the record is not
evidence-grade parity), `--dry-run` (preview the selection without
dispatching), and the usual `--timeout-s`/`--budget-s`/`--wait-for-capacity`.
It cannot combine with `--check`, `--batch-set`, `--submit-only`,
`--attach`, `--collect-partial`, `--job-status`, `--op-lint`, `--plot` or
`--resume`.

## Monte Carlo statistics

A `monte_carlo` request additionally reduces its samples to a **statistical
verdict** per measurement, so a caller never has to re-derive one from the
raw `corners[]` list. The statistics attach to the *existing*
per-measurement rollup (`measurements[]`), as an additive `monte_carlo`
block — the block is present only for a measurement that actually ran under
`monte_carlo`, so a plain corner matrix keeps today's exact response shape:

```json
{
  "name": "vref",
  "unit": "V",
  "limits": { "min": 1.15, "max": 1.25 },
  "status": "pass",
  "worst_case": { "corner_id": "tt/1.800V/27C/mc17", "value": 1.2418, "margin": 0.0082 },
  "monte_carlo": {
    "n": 300,
    "errored": 0,
    "inconclusive": 0,
    "mean": 1.20117,
    "stddev": 0.01342,
    "min": 1.16204,
    "max": 1.24180,
    "quantiles": { "p5": 1.17925, "p50": 1.20106, "p95": 1.22341 },
    "sigma_window": {
      "k": 3.0,
      "low": 1.16091,
      "high": 1.24143,
      "status": "pass",
      "margin": 0.00857
    },
    "by_corner": [
      { "corner_id": "tt/1.800V/27C", "n": 300, "errored": 0, "inconclusive": 0, "mean": 1.20117, "...": "..." }
    ]
  }
}
```

| Field           | Type                | Description                                                                                                                          |
| --------------- | ------------------- | ------------------------------------------------------------------------------------------------------------------------------------ |
| `n`             | integer             | Samples that produced a usable number **and** were trusted enough to grade — the population every statistic below is computed over.    |
| `errored`       | integer             | Samples whose value was unextractable (`null`) and were therefore excluded. |
| `absent`        | integer             | Issue #2925. Present only for a measurement declared `optional: true`: samples that legitimately produced no value (status `"absent"`). Excluded from every statistic and **not** counted in `errored`; `n + errored + inconclusive + absent` is the total. |
| `inconclusive`  | integer             | Issues #2492/#2493. Samples the run produced a number for but will not vouch for — drawn from a corner graded `"inconclusive"` by `options.fail_on_diagnostic`, or with a value outside a declared `options.node_voltage_bounds`/`plausible_range`. Excluded from every statistic in this block (including `sigma_window`) and counted here instead — the same treatment `errored` gets, for the analogous reason. Always `0` for a request that opts into neither. `n + errored + inconclusive` is the total sample count for this measurement. |
| `mean`          | number \| null      | Arithmetic mean. `null` when `n == 0`.                                                                                                |
| `stddev`        | number \| null      | **Sample** standard deviation (Bessel-corrected, `n - 1`) — the estimator for a finite draw from a population. `null` when `n < 2` (undefined, never faked as `0.0`). |
| `min`/`max`     | number \| null      | Extremes of the sample set. `null` when `n == 0`.                                                                                     |
| `quantiles`     | object              | One key per requested percentile, `p<percentile>` (`p5`, `p50`, `p2.5`, …), in `monte_carlo.quantiles` order. Values are linearly interpolated between order statistics (numpy's default / `statistics.quantiles(method="inclusive")`); `p0`/`p100` degenerate to `min`/`max`. Each value is `null` when `n == 0`. |
| `sigma_window`  | object \| null      | The `mean ± k*stddev` limit-window check — `null` unless a `k_sigma` was declared *and* `mean`/`stddev` both exist. See below.        |
| `by_corner`     | array\<object\>     | The same statistics recomputed per originating (pre-sampling) corner, in corner order, each with its own `corner_id`. One entry for the common single-corner request. |
| `population_limits` | object \| null  | The declared dispersion bound (issue #6967) — present only when the measurement declared one. See below.                                                  |

**The limit window.** With a `k_sigma` declared (run-wide on `monte_carlo`,
or per measurement — the per-measurement value wins), `sigma_window` reports
whether `mean ± k*stddev` fits inside that measurement's `limits`:

- `low`/`high` are the window endpoints; `k` echoes the multiple used.
- `status`/`margin` come from the **same** `min`/`max` evaluation and
  `margin` sign convention a single deterministic value goes through: both
  endpoints are scored, the window passes only if both do, and `margin` is
  the worse (smaller) of the two — positive is headroom to the nearest
  binding limit, negative is the worst violation. A measurement with no
  `limits` is reported but never fails (`margin: null`), exactly as for a
  single value.
- A **failing window makes the run fail** (`measurements[].status: "fail"`,
  aggregate `status: "fail"`, exit `3`) even when every individual sample
  passed its limits — that is the whole point of asking the question. This
  is opt-in: without a declared `k_sigma`, nothing about pass/fail changes.
- `k: 0` is legal and degenerates the window to the mean itself.

**Pooled vs. per corner.** The top-level statistics pool every sample of
every corner; `by_corner` splits the same samples by the corner they were
drawn from. For a single-corner Monte Carlo request (the common shape) the
two describe the same draw. For a request that combines a PVT matrix *with*
`monte_carlo`, `by_corner` is the statistically meaningful view — each
corner is its own population, and the pooled block is the union across
populations, which is a useful worst-case envelope but not a distribution
anyone sampled.

By default only the pooled window gates `measurements[].status` (and so the
envelope `status` and exit code), so a corner whose own population violates
the window passes if the pooled union does, and a pooled window inflated by
between-corner spread can fail although every corner passes. Declare
`monte_carlo.window_scope: "per_corner"` to grade every `by_corner[]` window
instead: the measurement fails if **any** corner's `sigma_window.status` is
`fail`, and the pooled window is still reported but no longer gates. The
measurement's `monte_carlo` block then also carries an additive
`failing_corners` array (the `corner_id`s whose window failed; `[]` when none)
— present only when `window_scope: "per_corner"` was declared, so default
responses are unchanged. `error` and `inconclusive` still outrank a window
`fail`, and a corner with no window (`sigma_window: null`, e.g. no `k_sigma`
declared) never fails the measurement. For a single-corner request both
scopes agree.

**A sweep that never varied.** A `stddev` of exactly `0` is not evidence of a
perfectly matched circuit: it is what a deck whose per-instance mismatch is
gated by a model-level switch at an *off* default produces, sample after
sample. gf180mcu's `design.ngspice` sets `sw_stat_mismatch=0`, and a request
that declares `vary: "mismatch"` without `mismatch_scale` never overrides it,
so every sample is the nominal run — while `family_mismatch[].mosfet.active`
still reads `true` (it says the family is *structurally* capable, not that
the switch was set) and every status is `pass`. When `vary` is `"mismatch"`
or `"both"` and a measurement's every population with a defined `stddev`
(each `by_corner[]` row, `n >= 2`) is exactly flat, the report carries one
report-level `mc_no_spread` warning naming those measurements
([#9441](https://github.com/2AMLogic/klayout-tools/issues/9441)); `vary:
"process"` never emits it. The populations are the `by_corner[]` rows, each
its own draw: with a PVT matrix the pooled block is the union across corners,
so corner-to-corner spread makes it nonzero even when every corner is flat,
and it must not overrule them — the pooled block is judged only when there
are no `by_corner[]` rows. A measurement that is constant within every corner
by construction (a `vdd` probe, a digital output) is therefore named too, as
it already is in a single-corner run. It changes no status and no exit code —
a deliberate `mismatch_scale: 0` control is flat by design and is still named,
with the declared scale quoted instead of the remedy. Declare
`monte_carlo.mismatch_scale: 1` to turn the switch on at nominal sigma.

**A statistical parameter the library draws constant.** ngspice accepts a
two-argument `gauss(nom, rel)` / `agauss(nom, abs)` and returns the nominal
value in every sample; only the three-argument `gauss(nom, rel, n)` /
`agauss(nom, abs, n)` randomises. A PDK `*_stat` card that drops the comma
before its third argument (`gauss(p_norm, 0.0235  num_sigmas)`) therefore
parses as the two-argument form: that parameter is silently frozen, so the
sampled sigma leaves its contribution out and reads optimistically low while
the status still says `pass`. Before any corner is dispatched, a request with a
`monte_carlo` block has the model libraries its decks select read for such
calls, and the report carries one report-level `mc_frozen_stat_param` warning
naming each call's file, line and parameter
([#9655](https://github.com/2AMLogic/klayout-tools/issues/9655)). The check
reads arguments, not sampled values, so it names the cause rather than the
effect; the card is named, never fixed, and no status or exit code changes.

**Population limits.** `measurements[].population_limits` (issue #6967)
bounds the **dispersion itself** — a bound on `k·σ` alone, independent of the
mean and of per-sample `limits`:

```json
{ "name": "noise_sigma", "k_sigma": 3,
  "population_limits": { "max_k_sigma": 0.004, "quantization_variance": 1.0e-6 } }
```

- **Statistic**: `S = k · σ_net` for each `by_corner[]` population, where `k`
  is the measurement's resolved `k_sigma` (per-measurement override, else
  `monte_carlo.k_sigma`) and
  `σ_net = sqrt(max(σ² − quantization_variance, 0))`. The optional
  `quantization_variance` (in measurement-unit², default `0`, so `σ_net = σ`)
  is declared as a **variance**, not a step, so no distribution assumption is
  baked into the tool — the caller already knows the number they trust; for a
  uniformly binned/LSB-quantized `.meas` pass `step²/12`.
- **Grading**: a corner passes iff `S <= max_k_sigma`; its margin is
  `max_k_sigma − S`. A corner with `stddev: null` (`n < 2` trusted samples) is
  not graded, and the pooled population is **never** graded (it is not a
  distribution anyone sampled). For a single-corner request the one corner is
  the whole population.
- **Aggregation**: worst-first — the measurement fails if any graded corner
  fails, and the worst corner (smallest margin, first in corner order on ties)
  is named. `error` and `inconclusive` outrank a population `fail`, exactly as
  they outrank a window `fail`. `window_scope` and per-sample `limits` keep
  their meaning unchanged when a bound is declared alongside them.
- **Output** (additive, present only when declared): the measurement's
  `monte_carlo` block carries a `population_limits` object —
  `{statistic: "k_sigma", k, max[, quantization_variance], status, margin,
  worst_corner, by_corner: [{corner_id, value, margin, status}]}` — where
  `status`/`margin`/`worst_corner` are `null` when no corner could be graded,
  and each ungraded corner's `value`/`margin`/`status` are `null`.
- Declaring the bound requires `request.monte_carlo` and a resolvable
  `k_sigma` (per-measurement or run-wide); anything else — a non-object, a
  missing/negative/non-numeric `max_k_sigma`, a bad `quantization_variance`,
  an unknown key — is a `SimError` naming the field, raised before any corner
  is dispatched.

### Noise sigma from binary decisions at two stimuli

Use `monte_carlo.probit_sigma` when a specification bounds noise inferred from
two binary decision measurements across the PVT grid. The two source
measurements may be unbounded. This example uses stimuli of −1 and +1 mV.

```json
{
  "netlist": "comparator.spice",
  "analysis": {"kind": "tran", "args": "0.1n 2n"},
  "corners": {"temperature_c": [27, 85]},
  "measurements": [
    {"name": "lo", "spice": ".meas tran lo FIND v(decision_lo) AT=1n"},
    {"name": "hi", "spice": ".meas tran hi FIND v(decision_hi) AT=1n"}
  ],
  "monte_carlo": {
    "n": 10, "seed": 37, "vary": "mismatch",
    "probit_sigma": {
      "name": "noise_sigma", "spec_row": "noise", "unit": "mV",
      "sources": [
        {"measurement": "lo", "stimulus": -1},
        {"measurement": "hi", "stimulus": 1}
      ],
      "grid": "mean", "limits": {"max": 2.5}
    }
  }
}
```

For each requested corner, the fit divides the stimulus difference by the
difference between the inverse standard-normal CDFs of the two fractions
of high decisions. With high counts of 1/10 and 9/10 at 27 °C, the corner
sigma is 0.780304 mV. Counts of 4/10 and 6/10 at 85 °C give 3.947154 mV.

| `grid` | Reported value and source | Verdict at 2.5 mV |
| --- | --- | --- |
| `mean` | 2.363729 mV, source `grid`. Each corner has equal weight. | `pass`, exit 0 |
| `worst` | 3.947154 mV, source `default/novdd/85C`. | `fail`, exit 3 |

The derived entry in `measurements[]` has `statistic: "probit_sigma"` and
records the bound, unit, spec row and per-corner trusted counts, fractions and
sigma. It has no matching observation in `corners[].measurements[]`. Yield
analysis draws samples from the two source measurements. The comparison uses the
unrounded value and includes equality. Every draw must produce both trusted
numeric decisions (0 or 1). Missing or distrusted data, saturated fractions,
and flat or reversed slopes produce a null grid value. The affected corner
carries a reason and the run is `inconclusive` (exit 4). A simulation error
keeps its existing precedence. A passing item 5 citation can credit the tagged
row as derived when this statistic is the request’s only bound.

## Model library resolution (via `klt pdk`)

`models` resolves through the same discovery/resolution library that backs
`klt pdk` (never a hand-rolled path) — two supported shapes:

```json
{ "models": { "pdk": "sky130A", "lib": "libs.tech/ngspice/sky130.lib.spice" } }
```

Resolved via [`klt pdk find`](pdk.md)'s search order; `lib`, when relative, is
joined against the resolved variant directory. Optional `models.pdk_root`
pins the search the same way `klt pdk find --pdk-root` does.

**The resolution order, explicitly** (first match wins; the winning step is
reported as `provenance.pdk.source`):

| # | Candidate root | Notes |
|---|---|---|
| 1 | `models.pdk_root` | Pins the root and **disables** steps 2–4 entirely. |
| 2 | `$PDK_ROOT` | The invoking process's environment. A `$PDK_ROOT` that holds no matching install is skipped, falling through to step 3. |
| 3 | `~/.ciel`, then `~/.volare` | The ciel/volare stores, in that order — **`~/.ciel` first**. |
| 4 | `/usr/local/share/pdk`, `/usr/share/pdk`, `~/share/pdk` | Conventional open_pdks install prefixes, in that order. |

`models.pdk` (or `$PDK`) selects **which variant** within whichever root
wins; it does not reorder the roots.

**More than one install of the same variant is an ordinary host state**, not
a misconfiguration: a machine that has followed the tooling's own migration
carries both a `volare`-managed and a `ciel`-managed `sky130A` — two
different `open_pdks` builds, whose `libs.tech/combined/continuous/
models_fet.spice` (the FET cards a mismatch Monte Carlo draws from) need not
be byte-identical. Step 3 above then silently prefers `~/.ciel`, and a
campaign that verified `~/.volare` against a pinned `open_pdks` commit can
produce a record naming that pin with a simulation behind it that read the
other build. Since issue
[#2564](https://github.com/2AMLogic/klayout-tools/issues/2564) that
substitution is **reported rather than discarded**:

- **stderr** carries a one-line warning naming the root actually read, every
  root skipped, and the remedy. A root under your home directory is shown as
  `~` ([#8975](https://github.com/2AMLogic/klayout-tools/issues/8975)) — the
  form the `search root:` labels beside it already use — so the line never
  names the user who ran it; a root elsewhere (`/opt/pdk`) stays absolute:

  ```text
  klt: warning: 2 installs provide PDK variant 'sky130A'; read
  ~/.ciel (search root: ~/.ciel), skipped ~/.volare (search root:
  ~/.volare). Resolution is first-match-wins, so a pinned open_pdks
  build may not be the one this run read -- pin the root explicitly
  (--pdk-root, or a request's models.pdk_root) to disable the search and
  choose deliberately.
  ```

- **`--format json`** records the skipped installs on
  `provenance.pdk.ambiguous_sources` — the path-free search-order labels
  (`["search root: ~/.volare"]`), never the absolute roots, which would bake
  the resolving machine's home directory into committed evidence. The key is
  **absent** when resolution was unambiguous, so an ordinary run's
  `provenance` is unchanged.

**Committing stderr.** `klt env-provenance lint-envelope` reads JSON report
envelopes only, not a captured stderr file;
[`scan`](env-provenance.md#scan) reads any text — a captured stderr
included — and flags home-shaped paths (`/home/<user>/…`). This warning and
the two `.spiceinit` warnings (see "ngspice's working directory, and
`.spiceinit` compatibility mode" above) are home-path-free, so a captured
stderr carrying only those `klt: warning:` lines scans clean and is safe to
commit beside the report. Other stderr text (engine output, error messages)
is unchanged by this rule: `scan` the file before committing it.

- **PDK revision stamps** (issue #3070): `provenance.pdk.version` is
  `SOURCES` text for open_pdks installs, `fetched:<marker>` for a
  `scripts/fetch-*.sh` tarball, `git:<40-hex>[-dirty]` for a Git checkout,
  or `store:<version>` for a stamped PDK bundle. Otherwise it is `null`.
  Git adds `-dirty` for staged changes or edits to tracked files. Copying an
  untracked model into the checkout leaves the stamp unchanged until it is
  added to the index. When the resolved model library lives in a *different*
  variant tree (a cross-variant symlink), `provenance.pdk.linked_trees` lists
  `[{name, version}]` for it; the key is absent otherwise. See
  [`docs/json-contract.md`](../json-contract.md).

- **`--format text`** echoes the resolved PDK on its own line beside
  `models_lib`, plus a `WARNING` line when the variant was installed more
  than once:

  ```text
  models_lib: <outside repo>
  pdk: sky130A open_pdks 0fe599b (via search root: ~/.ciel)
  pdk: WARNING: variant also installed under search root: ~/.volare -- resolution is first-match-wins; pin --pdk-root (or models.pdk_root) to choose deliberately
  ```

**On `backend: batch` both warnings name `$PDK_ROOT` instead**
([#5449](https://github.com/2AMLogic/klayout-tools/issues/5449)). The default
remedy is a dead end there: `models.pdk_root` — and `--pdk-root`, which is
folded into it — is refused on that backend with `models_pdk_root_host_path`
(below), so a submitter who took the advice could not submit. `$PDK_ROOT` is
the client-side pin that works, because it is the first search candidate and
is never forwarded to the runner, which reads its own install selected by
`models.pdk`:

```text
klt: warning: 2 installs provide PDK variant 'sky130A'; read
~/.ciel (search root: ~/.ciel), skipped ~/.volare (search root: ~/.volare).
Resolution is first-match-wins, so a pinned open_pdks build may not be the
one this client read -- set $PDK_ROOT to choose which install this client
resolves (the only client-side pin backend 'batch' accepts); the runner
reads its own install, selected by models.pdk.
```

```text
pdk: WARNING: variant also installed under search root: ~/.volare -- resolution is first-match-wins; set $PDK_ROOT to choose which install this client resolves; the runner reads its own, selected by models.pdk
```

Every other backend's wording is unchanged. `provenance.pdk.ambiguous_sources`
is identical on all of them.

Both messages key on **`environment.backend.resolved`** — the backend that
actually ran — not on what was requested. So a host default of
`$KLT_SIM_BACKEND=batch` that steps back to `local` (a single-unit run, an
`engine: "xyce"` request, `options.resume` over a local checkpoint, a
host-local `options.osdi_preload`; see "Host default" above) keeps the default
wording,
which is the correct advice for that run: it resolves the PDK here, so
`--pdk-root` / `models.pdk_root` are accepted and do silence the warning.

**Pinning `models.pdk_root` is the fix** (on `local`/`local-parallel`/`remote`;
see the `batch` note above), and it is quiet by construction:
step 1 disables the search, so there is no second candidate to be ambiguous
against. `$PDK_ROOT` narrows the search to one *first* candidate but does not
disable it, so a run pinned that way still reports any other install it
skipped.

```json
{ "models": { "lib": "$PDK_ROOT/sky130A/libs.tech/ngspice/sky130.lib.spice" } }
```

The spike's literal shape, for callers that already resolved `$PDK_ROOT`
themselves (e.g. via `eval "$(klt pdk env)"`). Env vars and `~` are expanded;
a relative path is joined against the request file's directory.

Both shapes apply verbatim to a `corners.process` bundle's per-section
`{"lib": ..., "section": ...}` refs (see "Per-section corner libraries"
above) — a per-section library resolves exactly as the `models.lib` it
stands in for would, and is reported in `environment.corner_section_libs`.

**Only the PDK-relative form is portable to `remote`/`batch`.** The runner
resolves `models.lib` on its own box against its own PDK root, so an absolute
host path (`/home/<user>/.volare/...`, or a `~/...` path) names a file that
does not exist there. On the `batch` backend such a request is refused before
any S3 write or instance launch
([#3296](https://github.com/2AMLogic/klayout-tools/issues/3296)): exit `1`,
`error.code` `models_lib_host_path`, naming each offending ref (`models.lib`
or a per-section `corners.process[].sections[].lib`) and, when the path sits
in a `<variant>/libs.tech/...` tree, the replacement
`{"pdk": "<variant>", "lib": "libs.tech/..."}`. Not refused: a PDK-relative
`lib`, a `$PDK_ROOT/...` form (the runner expands it), and any request with
`options.stage_model_inputs: true` (the library ships with the job).
`local`/`local-parallel` accept absolute paths unchanged.

A netlist-body `.lib <file> <section>` line gets the same treatment as
`.include` ([#4097](https://github.com/2AMLogic/klayout-tools/issues/4097)):
an absolute path under the submitter's `$PDK_ROOT` is rewritten to
`$PDK_ROOT/<rel> <section>`; an absolute path outside every PDK root is
refused at staging (`IncludeStagingError`) instead of dying on the runner with
`Could not find library file`. `.lib <section>`, `$VAR` and relative targets
stay verbatim.

`models.pdk_root` that is an existing directory on the submitting host is
**refused** on the `batch` backend before any S3 write: exit `1`, `error.code`
`models_pdk_root_host_path`. It is forwarded verbatim and would not exist on the
runner; drop it and use `models.pdk`. A path that does not exist here is
assumed runner-valid and passes. `--pdk-root` is folded into `models.pdk_root`
as an absolute path, so the flag form is refused the same way. The refusal
message names the pin that does work on `batch`: set `$PDK_ROOT` to choose which
install this *client* resolves (the runner reads its own, selected by
`models.pdk`) ([#5751](https://github.com/2AMLogic/klayout-tools/issues/5751)).

`klt sim --dry-run --backend batch` raises the same error rather than passing
clean ([#5449](https://github.com/2AMLogic/klayout-tools/issues/5449)), with
the same code and message, and without resolving a bucket or provision script
— so a dry run used as a pre-flight cannot green-light a request the submit
path rejects. Like the warning wording above, the refusal follows the
**resolved** backend: a dry run a host default steps back to `local` reports
`backend: local` and accepts a host-local `models.pdk_root`, because that run
would read it here rather than forward it. To choose which install the
*client* reads on `batch`, set `$PDK_ROOT` in the submitting environment: it
is not forwarded to the runner.

When an off-host run returns no value for a `measurements[].expr` measurement,
the report lists the missing names in a top-level warning. When every runner
version supports expressions, `expr_no_value` gives the runner and client
versions and the first affected measurement diagnostic available from a corner.
An older or unidentified runner retains the `expr_runner_may_predate` warning.

A `$PDK` / `${PDK}` reference in `models.lib` (or a per-section `lib`) is
refused the same way when the request declares no `models.pdk`
([#3917](https://github.com/2AMLogic/klayout-tools/issues/3917)): the runner
always exports `PDK_ROOT` but defines `PDK` only from the declared variant, so
the reference would reach ngspice unexpanded and fail every unit. Exit `1`,
`error.code` `models_lib_pdk_unresolved`, naming each ref; fix it by declaring
`models.pdk` or writing the variant literally. `klt sim --dry-run --backend
batch` raises the same error instead of a clean pass. `$PDK_ROOT/...` refs, a
request that declares `models.pdk`, and `options.stage_model_inputs: true` are
unchanged.

Either way, the resolved library is reported in the response's
`environment.models_lib` as the `{path, scope}` shape (`schema_version` `3`,
issue [#1274](https://github.com/2AMLogic/klayout-tools/issues/1274)) — never
the raw absolute path, which on a normal install sits under the user's home
directory and would leak that layout into every committed report:

```json
{ "environment": { "models_lib": { "path": null, "scope": "external" } } }
```

A library that *does* live inside the invocation's repo reports
`{"path": "<repo-relative>", "scope": "repo"}`; a run with no process axis
(and therefore no resolved library at all) reports
`{"path": null, "scope": "absent"}`. The library is still pinned **by
identity** rather than by location: its SHA-256 is in
`environment.models_lib_sha256` and its name/content hash in
`provenance.deck`, so a stored result can be checked against the exact model
file that produced it.

## Plausibility bounds (`options.node_voltage_bounds` / `measurements[].plausible_range`)

Issue #2493. ngspice's Newton solve can converge onto a numerically valid but
physically implausible operating point — a compact model evaluated far
outside its fitted range, or an extrapolation branch — without emitting any
log-level diagnostic: this is a *silent* failure mode, distinct from
everything "Failure classification" below catches, because there is no
distinguishing log text for `classify_diagnostics` to match. A `.meas` card
sampling that node still returns an ordinary-looking numeric value (observed:
orders of magnitude outside the deck's own declared supply rails), which the
ordinary `limits` comparison then grades exactly as it would a legitimate
result — turning a non-physical solve into an ordinary-looking `pass` or
`fail`, purely depending on which way the declared `limits` bound happens to
face.

Two **optional, opt-in** declarations close this gap by giving `klt sim` a
plausibility range to check a measured value against, *before* the ordinary
`limits` comparison ever runs:

- `measurements[].plausible_range: {min, max}` — per-measurement, either
  bound optional but at least one required. **Unscoped**: applies to
  whatever measurement it is attached to, regardless of `unit` — an explicit
  per-measurement declaration is always the caller's deliberate act.
- `options.node_voltage_bounds: {min, max}` — a run-wide default. **Voltage-
  scoped**: it only auto-applies to a measurement that declared `unit: "V"`
  (there is no measurement "kind" tag elsewhere in the request schema to
  gate on otherwise) — a measurement with any other `unit` (or none) never
  inherits it, though it can still opt in explicitly via its own
  `plausible_range`. A measurement's own `plausible_range` always wins over
  the inherited default when both are declared.

A value outside its resolved plausible range is graded `"inconclusive"` — a
status distinct from both `"pass"` and `"fail"` — rather than being handed to
the ordinary `limits` comparison at all (`margin` is `null`: it is defined
relative to `limits`, which never ran), and the corner gains a
`severity: "warning"` diagnostic with `code: "implausible_solution"` naming
the bound it violated. This is deliberately **not** the same thing as a
`"fail"`: a `"fail"` means the simulator produced a trustworthy number and
the design missed a declared limit; `"inconclusive"` means the number itself
cannot be trusted enough to say either. It outranks `"fail"` in every
aggregate (`corners[].status`, `measurements[].status`, the top-level
`status`), the same way `"error"` outranks both — see "Failure
classification" below for the full precedence table. The top-level response
also counts the corner in `inconclusive` (alongside
`passed`/`failed`/`errored`, always present, `0` for any request that
declares neither a plausibility bound nor `options.fail_on_diagnostic`) and,
correspondingly, `klt sim`'s CLI exit code `4` (the same code as
`"error"`/`"not_checked"` — see "Exit codes" below): an implausible solve is
exactly as untrustworthy for grading as a corner that errored outright, so
it must never exit clean.

A `monte_carlo` sample set excludes implausible samples from every pooled
statistic (`mean`/`stddev`/`min`/`max`/quantiles/`sigma_window`) the same
way it already excludes unextractable (`errored`) ones — see "Monte Carlo
statistics" above — so a single implausible outlier cannot silently skew the
sigma window's verdict for the rest of the (trustworthy) sample. They are
counted in that block's `inconclusive` field.

#### One status, two reasons

`"inconclusive"` is **one** status with two ways in, not two statuses:

| Reason | Declared by | Diagnostic `code` | Graded onto |
| --- | --- | --- | --- |
| The solve narrated trouble the caller does not trust | `options.fail_on_diagnostic` (issue #2492) | `inconclusive` | the whole corner (each measurement keeps its own `pass`/`fail`) |
| The measurement is inconclusive | A plausibility bound (`measurements[].plausible_range` / `options.node_voltage_bounds`, issue #2493), or ambiguous AC margin coverage (`measurements[].transfer`, issue #3088) | `implausible_solution` or `margin_ambiguous` | the measurement (and so, by precedence, its corner) |

Both say exactly the same thing about the report — *a number exists and must
not be graded against `limits` as if it were a result* — so they share one
status token, one top-level count, one Monte Carlo exclusion field and one
slot in the `error > inconclusive > fail > pass` precedence. Two
near-synonymous status tokens would have forced consumers to learn both, a
five-term sum invariant, and an arbitrary precedence between two claims
neither of which is stronger than the other. The *reason* is not lost: it is
in the marker diagnostic's `code`, which `diagnostic_counts.by_code` (issue
#2491) already rolls up per code, so the per-reason breakdown is derived
rather than duplicated.

A `klt eval` gate citing such a report reports `exit_code: 4` too, not `3` —
see [`eval.md`](eval.md)'s `gates[].exit_code` row.

Both declarations are **validated up front**, before the first corner is
dispatched: each must be an object declaring at least one of `min`/`max`,
each bound must be a number (a JSON boolean is rejected), and `min <= max`.
Unlike `limits` — which is read defensively and silently scores a typo'd key
as no bound at all (see "`coverage`" below) — a malformed plausibility bound
fails the whole request with exit `1`. A bound exists specifically to
*reclassify* an otherwise-graded value, so one that silently never fired
would reintroduce the exact gap it was declared to close.

**Fully backward compatible**: neither field has a default, so a request
that declares neither behaves byte-for-byte as it did before this issue —
every measurement is graded via the ordinary `limits` comparison exactly as
today.

Example — a supply-rail-derived bound catching the false-fail scenario above
(a 1.8 V rail whose internal node reads `142.7` V, a numerically valid but
physically impossible solve, on a `limits` bound that would otherwise have
graded it `"fail"`):

```json
{
  "measurements": [
    {
      "name": "vinternal",
      "spice": ".meas tran vinternal FIND v(internal_node) AT=5u",
      "unit": "V",
      "limits": { "min": 0.0, "max": 1.9 }
    }
  ],
  "options": {
    "node_voltage_bounds": { "min": -0.5, "max": 2.5 }
  }
}
```

```json
{ "name": "vinternal", "value": 142.7, "unit": "V", "status": "inconclusive", "margin": null }
```

Without `options.node_voltage_bounds` (or a per-measurement
`plausible_range`) declared, the identical `142.7` reading grades
`"fail"` — a real accuracy-bound miss on its face, but actually an artifact
of grading a non-physical solution as if it were real. Declaring the bound
is what tells `klt sim` the difference.

## Failure classification: from the log, never the exit code

**`{name}` references in `analysis.args` are rejected (ngspice).** The
analysis is emitted as a `.control` command, where ngspice does not expand
`.param` braces (`tran 2e-06 {stop_s}` aborts with `TSTOP is invalid`), and
`klt` does not expand them either: the request fails validation (exit 1)
with a message to write the numeric value literally. This applies to the
scalar `analysis` and to every `analysis_steps[]` step. Xyce is unaffected:
its analysis is a `.tran` dot card, where braces are valid, so they are
passed through.

`ngspice -b` reliably exits `0` even when a `.meas` fails or the matrix is
singular (verified empirically against ngspice 46 while building this
command — see the spike's "Failure signalling" survey row). Every corner's
`diagnostics` are classified from its own log file's text:

| `code`             | Detected from                                                              |
| ------------------ | --------------------------------------------------------------------------- |
| `singular_matrix`  | A `Warning: singular matrix` line.                                          |
| `timestep_too_small` | ngspice's own transient abort, `Timestep too small; time = <t>, timestep = <dt>: trouble with node "<node>"` (issue [#2918](https://github.com/2AMLogic/klayout-tools/issues/2918)). Carries additional `time_s` (number \| null: simulation time of the abort), `timestep_s` (number \| null: the timestep ngspice had shrunk to) and `node` (string \| null: the node/branch ngspice blamed, e.g. `"vctl#branch"`) fields — each `null` when ngspice's line omitted that part — repeated in `message`. Surfaced from the log the classifier already reads, so `keep_artifacts` is not needed to see it. Always `error`, **never** downgraded by the stepping-recovery rule below: it is a terminal abort, not recovery narration. Previously such a run surfaced only as one `measurement` diagnostic per `.meas`. See "Known limitation: `trnoise()` with non-DC control sources" below for the commonest trigger, and "Transient startup failure after source stepping" for a transient that never started. |
| `nonconvergence`   | Iteration-limit / gmin-stepping / source-stepping / time-step-too-small text (Xyce's `Time step too small`; ngspice's own `Timestep too small` abort is `timestep_too_small` above). |
| `dc_homotopy_recovery` | **Emitted, never selectable.** ngspice explicitly completed a DC operating-point stepping method. The `recovered_via` field names the last completed method (`dynamic_gmin_stepping`, `true_gmin_stepping`, `spice3_gmin_stepping`, or `source_stepping`). Its message lists the attempts since the previous completed method, in engine order. This informational diagnostic is appended after grading, so it never changes status and cannot be selected in `options.fail_on_diagnostic`. |
| `missing_include`  | ngspice's own `Error: Could not find include file ...` — a `.include`/`.inc` target that did not resolve. Everything downstream of it (missing devices, then `.meas` cards finding no vector) reads like a broken circuit, so it gets its own code rather than surfacing only as measurement failures ([#2485](https://github.com/2AMLogic/klayout-tools/issues/2485)). For an off-host backend this is now unreachable by construction — the include closure is staged, or the submit is refused (see "Off-host backends stage the netlist's `.include` closure" above). |
| `netlist`          | A top-level `Error:` line naming a syntax/unknown/undefined/parse/subckt problem. |
| `model_bin_range`  | ngspice's own `Error: could not find a valid modelname` — undiagnostic on its own; enriched with the netlist's likely culprit instance (largest `w` as written, without `m=`) when one is found. See "Model bin-range diagnostic" below. |
| `netlist_title_line` | [#5433](https://github.com/2AMLogic/klayout-tools/issues/5433). The request's `netlist` starts with a SPICE **title line**, which `.include` parses as circuit content (see "Netlist convention" above). Classified from the log after the fact: ngspice echoes the offending source line under its `Error on line N ...` location line, and this code is emitted when that echo is the netlist's own first non-blank line (compared case-insensitively, with internal whitespace folded the way ngspice folds it) and that line is not a `*`/`.`/`+` card. The message names the netlist **file and the line number in it** — not the composed deck's `line N`, which is what ngspice reports — and gives the fix (prefix the line with `*`). Being a deck abort it also carries `analysis_started: false` and collapses the measurement cascade, and it replaces the `ngspice_fatal` and `model_bin_range` readings of the same abort (a title beginning with `m` otherwise surfaces as a BSIM bin-range problem). Never fires when the netlist is unreadable where classification runs, when the echo is some other line, or when line 1 is a comment/dot/continuation card — each falls through to the classification it had before. A title that parses as a *valid* card is undetectable by construction: there is no abort to classify. |
| `ngspice_fatal`    | The generic shape of an ngspice deck abort — `Error on line N ...`, `Simulation interrupted due to error!` or `fatal error in ngspice` — when no more specific code above (`missing_include`, `netlist`, `model_bin_range`, `netlist_title_line`) matched. The message carries the first matching log line verbatim. For a bare `fatal error in ngspice` line the message also appends up to two cause lines from the log (`can't find model ...`, `Undefined parameter ...`, or the first `Error`/`warning` line) as `[cause: ...]`. For an `Error on line N ...` header the same suffix instead carries the header's continuation block — the echoed offending card and the cause printed under it, in log order (e.g. `could not find a valid modelname` without an `Error:` prefix, which no cause pattern matches) — so a remote unit's failure reason is readable from the report without a local rerun; each line is bounded in length so an overlong card cannot consume the cause line's slot, and the block stops at the abort trailer or the next error header ([#7032](https://github.com/2AMLogic/klayout-tools/issues/7032)). For an `Error in netlist line no. N` location the message instead gains that abort's cause: the first non-blank line after the location that is not another location header, the abort trailer or an interruption notice (e.g. `Undefined parameter [foo]`). ngspice-47 separates the two with a blank line and never echoes the offending card itself — only its line numbers are reported ([#9463](https://github.com/2AMLogic/klayout-tools/issues/9463)). When the log shows no analysis ever began, the cause diagnostic (this code or one of those three) also carries `analysis_started: false` and notes that `runtime_s` is wall-clock before the failure, and the per-measurement `produced no value` diagnostics are collapsed (the measurement results stay `status: error`). Batch runs back-fill it from the retrieved `ngspice.log` ([#3879](https://github.com/2AMLogic/klayout-tools/issues/3879)). The `Error in netlist line no. N` reading is dropped when that alternative is the log's only fatal evidence *and* the run demonstrably completed (an analysis banner plus the `ngspice-N done` exit banner): ngspice-47 prints that line mid-analysis for a `.meas ... param='...'` whose referenced measure produced no value ("Cannot compute substitute"), so the corner fails only through its per-measurement diagnostics ([#6401](https://github.com/2AMLogic/klayout-tools/issues/6401)). On off-host (`batch`/`remote`) runs, when the message shows `Undefined parameter [expr]` or `Expression err: expr(` (a model-library `expr()` parameter the runner's ngspice cannot evaluate), one sentence is appended: the same library may load on a newer local ngspice, so compare `environment.remote.runner_klt_version` / `environment.engine_version` and update the runner image (an infra change); `--backend local` never gets it ([#4891](https://github.com/2AMLogic/klayout-tools/issues/4891)). |
| `unsupported_model_level` | ngspice's `Only MOS device levels ... are supported in this binary` (e.g. ASAP7 BSIM-CMG `level = 72` without an OSDI module); reported as `prerequisite missing: ...` and suppresses the follow-on `model_bin_range`. See "ASAP7 FinFET (BSIM-CMG) simulation". |
| `osdi_abi_mismatch` | `NGSPICE only supports OSDI v0.N but ...` — ngspice too old for the compiled module's OSDI ABI. |
| `osdi_load_failed` | `Error: Library <x>.osdi couldn't be loaded!` — the module is unreadable or not loadable by this ngspice. |
| `analysis_aborted` | The engine's own abort trailer (`... simulation(s) aborted`; Xyce: `Simulation aborted due to error`) is in the log: the analysis never completed. The message quotes the engine's error line(s) (e.g. `Error: TSTOP is invalid, must be greater than zero.`), and it is reported *in addition to* the per-measurement `measurement` diagnostics, so a harness can tell "the simulator never ran" from "the event never happened" (issue #2846). Always `severity: "error"`, even if some or all `measurements[]` values were parsed before the abort: the trailer means no trustworthy result. A corner whose singular-matrix/nonconvergence narration was recovered by stepping (issue #205) has no trailer and so never gets this code. |
| `timeout`          | The per-corner `options.timeout_s` budget was exceeded; the process is killed. |
| `engine_killed`    | The engine process died from a signal the harness did not send (OOM killer, host reaper, reclaimed worker). `corners[].engine_killed_by_signal` names it (issue #2848). Always `error`; accepted by `options.fail_on_diagnostic`. A harness `timeout` is never reported this way. The message quotes the last ~20 lines of engine output (issue #3067) and names the pool width and host memory (`MemAvailable` of `MemTotal`); on a `SIGKILL` it says whether a memory kill is the reported or the probable cause, and the corner gains `memory_kill` -- see "Memory-kill classification" under "Execution backends" (issue #8357). |
| `engine_aborted`   | The engine exited with a non-zero code (`corners[].engine_exit_code`) without a classifiable cause in its log. (A clean exit that wrote no log, or a non-zero exit with no log file at all, is reported as `unknown` with the exit status and output tail, issue #3016.) Always `error`; accepted by `options.fail_on_diagnostic`. The message carries the exit code and the last ~20 lines of engine stderr/stdout/log, also with `keep_artifacts: false` and on the batch backend. When a corner carries `engine_aborted` or `engine_killed`, its per-measurement `measurement ... produced no value` diagnostics are omitted (the measurement results stay `error`), so `diagnostics[0]` names the cause (issue #3067). |
| `measurement`      | A declared `.meas` produced no value (missing, not a `"fail"` — see below). |
| `measurement_absent` | Issue #2925. An `optional: true` measurement produced no value (`severity: "info"`; the measurement is `status: "absent"` and the corner is not graded `error` for it). Selectable in `options.fail_on_diagnostic` to grade a corner `inconclusive` when absence should not be accepted. See "Optional measurements". |
| `par_call_cap`     | Issue #4084. ngspice aborts a file at its 99-calls-per-file `par()` limit (`ERROR: More than 99 function calls to par()`); every measurement then reports only `produced no value`. Emitted as an `error` classified from the log, and as a `warning` before ngspice runs when the emitted deck holds more than 99 `par(` calls. Workaround: expose the current as a node voltage through a 1 ohm CCVS and `FIND v(node)`, or capture the sweep with `options.waveforms`. |
| `no_such_vector`   | ngspice's own `Error: no such vector as ...` — emitted *alongside* `measurement` when the missing signal's name never resolved to a vector at all (issue #2521). See "Saved signal set (`save all`)" above for what this can and cannot tell you. |
| `step_failed`      | An `analysis_steps[]` step's analysis produced no plot of its own (it failed, or the run ended before it) — read from `klt`'s own step markers in the log, never inferred from measurements. The step's own measurements are reported `value: null`/`status: "error"` under this one diagnostic (issue #2482). See "Several solves per corner" above. |
| `derived_input_unavailable` | A measurement computed from other results (a derived measurement, or a step `expr` reading an earlier step) was **not graded** because at least one of its inputs produced no value in this corner (issue #2482). Distinguishes "an input was missing" from a derived expression that itself failed, which is an ordinary `measurement` diagnostic. |
| `save_all_supersedes` | Issue #5622. The generated `save all` supersedes a restricting `.save` card in the netlist body while `options.waveforms` is on, so `waveform.raw` holds every node rather than the body's restricted set; a card whose only argument is `all`, or a bare `.save`, restricted nothing and does not warn. Request-level (not per-corner), always `severity: "warning"`; emitted in `--dry-run` too. See "Warning when `save all` supersedes a body `.save`" above. |
| `supply_v_near_miss` | Issue [#9463](https://github.com/2AMLogic/klayout-tools/issues/9463). Report-level only (top-level `diagnostics[]`, never on a corner), `severity: "warning"`: a `corners.supply_v` key names no element among the netlist declarations this host could read while a readable voltage source is a near-miss of it (`clkhi` against `Vclkhi`, whose key is `vclkhi`), and an `.include`/`.lib` reference could not be resolved — so absence could not be proven and the key was not refused as an unknown key (#2894). `key` is the request's own spelling and `candidates` the lower-cased source names, the key-without-its-type-letter match first. Emitted in `--dry-run` too; never changes a status or the exit code. Fix the key (it is the source's full element name) or make the include resolvable so the full check runs. |
| `waveform_vectors_missing` | **Emitted, never selectable.** Issues #8317, #10026. The selected `options.waveform_vectors` write produced no `waveform.raw`, and the ngspice log reports an unavailable vector that matches a selector or contains `no writable vector found`. The warning lists the matching selectors when available and the whole selection otherwise. Always `severity: "warning"`. Measurements and `status` are unaffected. See "Exporting a subset" above. |
| `waveform_vectors_unsupported_worker` | **Emitted, never selectable.** Issue #8317. An off-host corner report did not echo `options.waveform_vectors`: the worker predates the option and exported every vector. Always `severity: "warning"`; measurements and `status` are unaffected. |
| `waveform_too_large` | **Emitted, never selectable.** `waveform.raw` exceeded `options.waveform_max_bytes`, so the `waveform.raw.json` conversion was skipped (issue #3211). On a `noise` corner the same code also fires, naming `waveform_spectrum.raw`, when the spectrum rawfile alone is over the cap (issue #7866; `artifacts.waveform_spectrum` is then `null`). Always `severity: "warning"`; measurements and `status` are unaffected. Attached after the corner is graded (and only under `keep_artifacts: true`), so it cannot disqualify a corner: naming it in `options.fail_on_diagnostic` is an application error (exit 1), not an accepted no-op (issue #8552). See "Waveform size guard" above. |
| `pass_failed` | An `analysis.passes` pass left no AC-analysis rawfile (the solve failed or never ran); the corner grades `error` (issue #3159). See "Multi-pass AC acquisition" above. A `tian` measurement naming that pass reports `[tian_pass_missing]` (issue #3160). |
| `op_metastable` | `analysis.op_check` (issue #5077): a declared node of an `op` solution sits within `band * supply` of mid-rail, so the engine may have converged onto the unstable solution of a bistable circuit. `severity: "warning"` — grade unchanged unless listed in `options.fail_on_diagnostic`. See "Detecting a metastable operating point" above. |
| `noise_mechanism_incomplete` | A `noise.mechanism` share decomposition failed its completeness assertion (issue #5553): the per-contributor leaf power-sum disagrees with the plot's `onoise_spectrum` by more than `1e-3` relative, or unclassified generator families (gate leakage, junction shot noise) carry power. `severity: "warning"` — the value is still reported as a sound **lower bound** on the requested share; grade unchanged unless listed in `options.fail_on_diagnostic`. See "Per-mechanism shares (`noise.mechanism`)" above. |
| `unknown`          | Anything else that prevented a trustworthy result (e.g. ngspice not installed/spawnable). |
| `budget_exceeded`  | The corner never started: the sweep's own `options.wall_clock_budget_s` was exceeded first. See "Wall-clock budget, orphan safety, and resume" above. |
| `orphaned`         | The corner never started: the launching process exited before its turn. See "Wall-clock budget, orphan safety, and resume" above. |
| `lost_shard`       | The corner's `hosts > 1` shard never returned (Epic #375). A batch capacity refusal also carries `cause_code` (`batch_no_capacity` or `batch_concurrency_cap`), including after shard retry passes are exhausted. See "Fleet sharding" above. |
| `batch_launch_credentials` | AWS credential resolution failed during a batch upload, lookup, or provisioner launch. The message identifies the operation and gives recovery guidance. On a sharded run, healthy siblings can finish and affected corners stay outstanding for `--resume`. See “Waiting, job id, and re-attaching” for retry bounds and “Fleet sharding” for metadata settings. |
| `batch_job_failed` | The corner never started, or its report was never written: the `batch` backend's fleet job reached a terminal `failed` state with an exit code outside `klt sim`'s own `0`/`3`/`4` (see "Batch backend" above). |
| `batch_job_timeout` | The corner never completed: the `batch` job exceeded its own `timeout_seconds` on the fleet instance and was killed by 2am's harness. |
| `all_units_at_timeout` | Report-level only (`environment.job_diagnostic`, never on a corner): every unit of a ≥2-unit run hit the time budget — see "Timeout-budget hint". |
| `ngspice_model_selection_init_hint` | Warning on a local, remote, or batch ngspice model-selection abort with no request-declared init lines. Appears in report diagnostics for corners or in the affected raw deck unit. Gives the request setting for a library-specific compatibility mode. |
| `batch_ngspice_init_unverified` | Report-level warning. Corner-mode batch workers lack simulator acknowledgement for explicit `options.ngspice_init`. See the per-job request identities in `diagnostics[].jobs`. |
| `batch_runner_request_feature_unverified` | Report-level warning. The batch image identity is unavailable for verifying the mandatory features listed in `features`. Worker-side enforcement still applies. |
| `batch_runner_request_feature_predated` | Report-level only (top-level `diagnostics[]`, never on a corner or a deck unit), `severity: "warning"`: under `batch.runner_version_check: "warn"` the request uses fields the fleet runner `klt` predates. Emitted for corner and deck-list `batch` reports alike — a blocking run, `--dry-run` or `--submit-only`, one job or sharded — and each of those documents carries `diagnostics[]` only when an entry was lifted ([#9040](https://github.com/2AMLogic/klayout-tools/issues/9040)); see "Request-feature capability check". |
| `batch_max_workers_mismatch` | Deck-list `batch` reports only, `severity: "warning"`, under `environment.remote.pool_diagnostic` (never on a unit; [#8243](https://github.com/2AMLogic/klayout-tools/issues/8243)): the worker ran the list on a pool (`observed`) other than the requested `options.max_workers` (`requested`). Evidence only; see "Deck-list jobs and the fleet's whole-job ceiling". |
| `expr_runner_may_predate` | Report-level only (top-level `diagnostics[]`, never on a corner), `severity: "warning"` ([#4097](https://github.com/2AMLogic/klayout-tools/issues/4097)): a missing off-host expression value on an older or unidentified runner. `measurements` lists the affected names. |
| `expr_no_value` | Report-level warning for missing off-host expression values when every identified runner supports expressions. Includes client and worker versions, affected names, and the first matching corner diagnostic for a step or top-level derived measurement. The warning appears in the report’s top-level `diagnostics[]`. Selecting `expr_no_value` in `options.fail_on_diagnostic` leaves corner verdicts unchanged. |
| `mismatch_scale_unreached_family` | Report-level only (top-level `diagnostics[]`, never on a corner), `severity: "warning"` ([#5486](https://github.com/2AMLogic/klayout-tools/issues/5486)): `monte_carlo.mismatch_scale` on a scanned family (sg13g2) scales only the MOS mismatch sigmas, and the run also selected a `*_mismatch` section for another device family the netlist instantiates — `families`/`sections` name them. Their magnitudes are unscaled, so the run is not a clean control for them; select that family's plain (non-`_mismatch`) section via `corners.process` to switch it off instead. Absent for a switch family (sky130, gf180mcu) and when only `mos_*_mismatch` sections are selected. |
| `mc_no_spread` | Report-level only (top-level `diagnostics[]`, never on a corner), `severity: "warning"` ([#9441](https://github.com/2AMLogic/klayout-tools/issues/9441)): `monte_carlo.vary` is `"mismatch"` or `"both"` and every sample of the named measurements is identical within each population (each `by_corner[]` row), so their `stddev` is `0` because nothing varied — typically the deck's model-level mismatch switch (`sw_stat_mismatch` on gf180mcu) stayed at its off default because no `mismatch_scale` was declared. `measurements` lists them (rollup order) and `mismatch_switch` is the family's switch (`null` for a family without one). Absent for `vary: "process"`, without a `monte_carlo` block, when any `by_corner[]` population of a measurement spreads (the pooled block is judged only when there are no rows), and when no population has `n >= 2` trusted samples. Never changes a status or the exit code. See "Monte Carlo statistics". |
| `mc_frozen_stat_param` | Report-level only (top-level `diagnostics[]`, never on a corner), `severity: "warning"` ([#9655](https://github.com/2AMLogic/klayout-tools/issues/9655)): a static check, made once before any corner is dispatched and only when the request carries a `monte_carlo` block. The model-library closure the decks' `.lib <file> <section>` cards pull in (`models.lib` and the per-corner library refs, following `.include` and `.lib`) holds a `gauss(...)` or `agauss(...)` call with fewer than three top-level, comma-separated arguments — typically a PDK `*_stat` card that dropped the comma before its third argument (`gauss(p_norm, 0.0235  num_sigmas)`). ngspice accepts that two-argument form and evaluates it to the nominal value in every sample, so the parameter is never randomised, its contribution is missing from every reported sigma, and the status still reads `pass`. `calls[]` names every such call in the order the library walk meets them: `file` (`$PDK_ROOT/<relative>` inside the PDK, checkout-relative inside the request's checkout, else the basename — never a host directory), `line` (1-based physical line), `param` (the name the call is the value of, `null` when none), `function` (`gauss` or `agauss`) and `args` (the argument count); `message` spells out the first five. It reads arguments, not sampled values: a three-argument call whose deviation resolves to `0` is `mc_no_spread`'s to report, not this code's. Only the sections the request selects are read, a library this host cannot read contributes nothing, the request's own netlist is not scanned, a call that several selected sections reach is reported once, and the walk keeps the budget the `monte_carlo.instances` declaration scan has (128 files, 16 `.include`/`.lib` levels deep), so a call in a file past it is not seen. Never changes a status or the exit code; also present on `--dry-run`, which reads the same inputs. Absent without a `monte_carlo` block, so a plain run's report is unchanged. Additive: `schema_version` is unchanged. The cards are named, not fixed. See "Monte Carlo statistics". |
| `process_leg_check` | Report-level only (top-level `diagnostics[]`, never on a corner), `severity: "warning"` ([#5385](https://github.com/2AMLogic/klayout-tools/issues/5385)): two or more `corners.process` legs returned bit-identical values for every finite measurement at each supply/temperature, so they may not have been applied; `legs` lists the identical groups. Absent with one leg or when legs differ. The text output also prints a per-corner value table under each measurement (JSON already carries it in `corners[].measurements[]`). |
| `batch_convergence_all_failed` | Report-level only (top-level `diagnostics[]`, never on a corner), `severity: "warning"` ([#6720](https://github.com/2AMLogic/klayout-tools/issues/6720)): every unit (at least two) of a `batch` run errored with `singular_matrix` or `nonconvergence`. The message quotes the worker-reported fields to compare against a `--backend local` run and names the one-corner canary; additive `unit_count` and `workers[]` (one per job or `fleet[]` shard: `fleet_index`, `capture`, `engine_build_comparison`, `ngspice_init` as `{source, sha256}`, `omp_num_threads`, `threads_per_worker`) carry the same values as the worker reported them, `null` where the report has no worker capture, never the client's values. Absent when any unit is ok, on any other backend and for other codes. A valid `options.fail_on_diagnostic` code, but a no-op (it never sits on a corner, so it matches none), like its report-level siblings. See "Transient convergence differs between local and batch". |
| `batch_poll_timeout` | The corner's result was never observed: `batch.poll_timeout_s` elapsed with the job still non-terminal, or the job never published a `status.json` within 1800s (the message says it never started). The job may still be running on the fleet — this is what the client knows, not a claim the run failed. |
| `batch_job_interrupted` | The corner's result was never observed: the job stayed `interrupted` (Spot-reclaimed, no re-launch seen) for longer than `batch.interrupted_grace_s`, so polling stopped before `poll_timeout_s`. Distinct from `batch_poll_timeout`; the job may still be recoverable on the fleet and the client does not re-launch it. |
| `timeout_budget_unreachable` | The corner never started: `options.fail_fast_probe`'s calibration probe measured a rate implying `options.timeout_s` cannot plausibly cover the full analysis window, so the whole grid was aborted before dispatch (issue #1694). Carries additional `reached_s`/`fraction` fields — an *estimate* of how far this corner would have gotten, derived from the measured rate, not a real per-corner recovery. See "Timeout-budget preflight" above. |
| `convergence_retry` | **Emitted, never selectable.** The record of an opt-in retry (`options.retry_on_convergence_error`, issue #2973): the unit's first attempt ended in a `nonconvergence` error, so it was re-run with tighter solver options. The message names the `.options` card used and whether the retry recovered. `severity: "warning"` for a retry; `severity: "info"` (`not retried: ...`) when the option was set but the unit's error class is not a nonconvergence failure. Informational, it never changes the unit's status: it is attached after the unit is graded, so naming it in `options.fail_on_diagnostic` is an application error (exit 1), not an accepted no-op (issue #8552). See "Retrying a non-converged unit" above. |
| `inconclusive` | **Emitted, never selectable.** The marker this command attaches to a corner it graded `status: "inconclusive"` because `options.fail_on_diagnostic` named a code the corner emitted (issue #2492) — the message names those code(s), so the report says *why* a corner whose numbers look fine is not being reported as a pass. `severity: "warning"`. See "Grading a recovered diagnostic as inconclusive" below. |
| `implausible_solution` | **Emitted, never selectable.** A measurement was graded `inconclusive` because its value fell outside its declared `options.node_voltage_bounds`/`measurements[].plausible_range` (issue #2493); see "Plausibility bounds" above. `severity: "warning"`, never `"error"`. |
| `margin_ambiguous` | **Emitted, never selectable.** A third route to `status: "inconclusive"` (issue #3088): a `measurements[].transfer` margin metric met its limit but the AC band cannot support a pass (`ambiguity[]` in the entry's `transfer.margins`); see "Margins at every crossing". `severity: "warning"`, never `"error"`. |
| `engine_log_not_retained` | **Emitted, never selectable.** With `--backend batch` and `options.keep_artifacts`, the corner reported no log or its reported log was absent from this job's collected files ([#7905](https://github.com/2AMLogic/klayout-tools/issues/7905)). Added by the client after collection, so it never reaches `options.fail_on_diagnostic` matching. `severity: "info"`, never regrades the corner; additive `job_id` names the job (one per shard) whose `outputs/` prefix to inspect. Not emitted for a unit that never started an engine. See "Getting the per-corner deck and ngspice log through klt". |

**The `measurement` code's lookup is case-insensitive** (issue #2546): a
`.meas`/`.measure` card's own name is folded to lower-case by both engines
in their report output (ngspice already prints it lower-case; Xyce's own
upper-cased form is normalized by this command's parser), so `measurements[]`
matches a declared `name` (e.g. `"Vout"`) against the log's folded name
(`vout`) case-insensitively rather than requiring a byte-identical spelling.
The response still echoes the caller's own original `name` spelling — only
the internal lookup is case-folded.

The last three rows explain why a corner was graded `inconclusive`.
`implausible_solution` and `margin_ambiguous` describe measurements that
are already inconclusive when corner grading begins. Grading adds
`inconclusive` when a selectable diagnostic matches
`options.fail_on_diagnostic`. The three markers appear separately in
`diagnostic_counts.by_code`.

The recovery, retry and waveform records marked **Emitted, never selectable**
arrive after the corner's status is settled (`dc_homotopy_recovery`,
`convergence_retry`, `waveform_too_large`, `waveform_vectors_missing`,
`waveform_vectors_unsupported_worker`). Naming any of these records or the
three grading markers in `options.fail_on_diagnostic` raises an application
error (exit 1). The message identifies the selected code and lists the
emitted-only vocabulary (issue #8552).

**A `diagnostics` entry at `severity: "error"` makes that corner
`status: "error"`**, which always outranks everything else — `error` means
no trustworthy number exists; `fail` means the simulator produced a
trustworthy number and the design missed a limit; `inconclusive` (issues
#2492/#2493 — see "Grading a recovered diagnostic as inconclusive" and
"Plausibility bounds") means the simulator produced a number but the run
will not vouch for it, so it is not graded against `limits` as if it were a
result. `error` > `inconclusive` > `fail` > `pass` is the full precedence, at
both the per-corner `status` and the per-measurement `status` inside it.
Conflating `error`/`fail` is the specific defect this command exists to avoid
(see the spike's "Semantics and guarantees"); conflating `inconclusive` with
either is issues #2492/#2493's addition to the same discipline.

`singular_matrix`/`nonconvergence` are a documented exception, downgraded to
`severity: "warning"` (recorded, but non-fatal) rather than `"error"` when
the run recovered: ngspice's own gmin/source-stepping recovery narrates its
*intermediate* stepping attempts failing (`Warning: singular matrix`,
`... stepping failed`) even on a corner that goes on to complete
successfully — that narration alone is not evidence the analysis failed
(issue #205). The downgrade only applies when every one of the request's
`measurements[]` actually came back with a value for this corner *and*
ngspice's own `simulation(s) aborted` trailer is absent from the log; a
measurement that produced no value, or that trailer, keeps
`singular_matrix`/`nonconvergence` at `severity: "error"` and the corner at
`status: "error"`, exactly as before.

For waveform capture without `measurements[]`, the original `waveform.raw`
can establish that the analysis completed. A transient must reach the stop
time in `analysis.args`. For ngspice AC, the frequency samples must cover the
requested linear, decade or octave grid. For example, `oct 3 10 850` ends at
approximately 806.35 Hz. For logarithmic grids, the check uses the length of
ngspice’s original frequency vector, including any extra points selected by
the effective `reltol`. It works with or without `complex_vectors`.
A missing, unreadable, wrong-axis or truncated waveform leaves the stepping
errors fatal. The abort trailer also keeps them fatal.

The warning message identifies the completed analysis. Other errors, including
a missing requested vector, still fail the corner. The `netlist`, `timeout`,
`measurement`, `unknown`, and `timestep_too_small` errors remain fatal. An
explicit `options.fail_on_diagnostic` selection still grades an otherwise
recovered corner as inconclusive.

A downgraded diagnostic still counts: `diagnostic_counts` (issue #2491, see
the top-level fields table above) rolls up every `corners[].diagnostics[]`
entry across the whole grid — by `code` and by `severity` — regardless of
whether the corner it came from ended up `pass`, `fail`, `error`, or
`inconclusive`. A `pass`ed corner with a recovered
`singular_matrix`/`nonconvergence` warning
still increments `diagnostic_counts.by_severity.warning` and
`diagnostic_counts.corners_with_diagnostics`, so a caller reading only the
top-level report — never `corners[]` itself — can still see that a
100%-`pass` grid recovered from engine trouble along the way.

`.meas` cards are also validated against ngspice's own supported analysis
types (`dc`/`ac`/`tran`/`sp`) before a request ever reaches ngspice: ngspice
has no `.MEASURE OP` — an operating point has no sweep variable for a
measurement to search over the way DC/AC/TRAN/SP do — so a `.meas op` card
(regardless of the request's own `analysis.kind`) is rejected up front with
an actionable `SimError` instead of failing deep inside an ngspice parse
error. Declare the quantity as a `measurements[].expr` expression instead (the
first-class answer — see "Measurements that are not `.meas` cards" above), or
use `analysis.kind: "tran"` with a short single-step transient and
`.meas tran ... at=<t>` to read back an operating-point-like value.

### Known limitation: `trnoise()` with non-DC control sources

A transient whose deck contains ngspice `trnoise()` voltage sources cannot
in practice also contain a control stimulus that is quiet and then changes
— a gated enable (`PWL`, one-shot `PULSE`, `EXP`, or a B-source on `time`)
or a finite supply ramp. ngspice (42 and 46 both reproduce, local or batch
backend alike) aborts at the first noise sample-clock edge with
`Timestep too small; time = <first sample edge>, timestep = 5e-23: trouble
with node "<some vsource>#branch"` (issue
[#2918](https://github.com/2AMLogic/klayout-tools/issues/2918)). This is an
engine limitation — the source breakpoints collide with `trnoise`'s
sampling — not something `klt sim` can work around. Observed:

- the identical deck with the `trnoise()` sources replaced by plain `dc 0`
  sources runs to completion;
- the identical deck with **zero-amplitude** `trnoise(0 ...)` (source still
  present) **still aborts**;
- a noise-free, always-oscillating dummy circuit added to keep the global
  timestep small does not help;
- the same noisy deck with **every control source a bare DC source** (the
  circuit self-starting from the `uic` all-zero state) **runs to
  completion**.

So stochastic transient noise and any stimulus that is not DC from t = 0
are mutually exclusive in practice: characterising a noisy circuit after an
enable edge or during a supply ramp is not currently supported. What `klt
sim` does guarantee is that the abort is *visible*: the corner (or Monte
Carlo unit) is `status: "error"` with a `timestep_too_small` diagnostic
carrying `time_s`/`node` (see the table above), and when the request's
netlist contains `trnoise` the message points here. Note also that ngspice
generates no device/resistor noise in a transient at all — only the
explicit `trnoise()`/`trrandom()` sources contribute; see issue
[#2985](https://github.com/2AMLogic/klayout-tools/issues/2985) for that
coverage disclosure.

**Counting aborted Monte Carlo units.** `statistics.<measurement>.errored`
stays a per-measurement count of unextractable samples, whatever the cause;
the per-cause split is already in the top-level `diagnostic_counts.by_code`
(issue #2491), so `diagnostic_counts.by_code.timestep_too_small` is the
number of units whose transient aborted, distinguishable from units whose
measurement merely produced no value (`measurement` without
`timestep_too_small`). No separate `statistics` counter is added for it.

### Transient startup failure after source stepping ([#9182](https://github.com/2AMLogic/klayout-tools/issues/9182))

`Timestep too small` ends two different failures: a transient that ran and
then could not shrink its timestep any further, and a transient that never
started because ngspice could not find its initial operating point. Both are
`status: "error"` with `timestep_too_small` at `severity: "error"`; the
`message` tells them apart. When a transient logs `Warning: source
stepping failed` and then the terminal `Error: Transient op failed, timestep
too small`, the message says ngspice aborted the transient *at startup*:
source stepping failed, no initial operating point was found, and the
analysis produced no result past `t = 0`. It asks you to compare the ngspice
build that ran the deck (version banner and binary hash) with a run of the
same deck known to start. The message names no report field, because the same
classifier text also reaches `op-lint` and `op-sanity` reports, whose
`environment` has no `engine_build`. On a `klt sim` report that build is in
`environment.engine_build` (`version_banner` and `binary_sha256` of the
ngspice that ran the unit; the worker's on an off-host report).

Read it as the failure *phase*, not the fault. The log says where the solve
gave up, not whether the circuit, its PDK or the simulator build is
responsible — that takes an independent comparison, which is why the
suggested next step is the build comparison rather than a deck change.

Nothing else about the diagnostic changes. No code is added or removed:
`nonconvergence` is still reported beside it for the stepping text and stays
`severity: "error"`, exactly as for any aborted run; `time_s`, `timestep_s`
and `node` are still present, each `null` here because ngspice's startup line
carries no time, timestep or node; the corner is still `status: "error"`;
and `diagnostic_counts` counts exactly what it did. The `trnoise()` note is
not appended to this message: it describes an abort at a positive simulated
time.

What does *not* get the startup message:

- an abort at positive simulated time (`Timestep too small; time = <t>,
  timestep = <dt>: ...`), even when source stepping failed earlier in the
  same analysis and the operating point was then found anyway;
- `Transient op failed` in an analysis whose own log block holds no `source
  stepping failed` — with `.options srcsteps=0`, for instance, which skips
  source stepping. The message then stays the generic one only for a
  transient or an analysis that cannot be identified; an identified `dc`,
  `ac` or other non-transient analysis gets the operating-point message
  instead (`could not find the operating point for the <kind> analysis`;
  the paragraph below covers how the analysis is identified). Either way,
  narration from an earlier analysis in the same log is never borrowed to
  explain it;
- a run that recovered from stepping, including one that also prints a
  model's thermal NaN warning: it has no `timestep_too_small` at all (see
  the recovered-stepping rule above).

The diagnostic describes the first `Timestep too small` line. ngspice also
prints `Transient op failed` when its fallback solver fails during an `op`,
`ac`, or other analysis. The report identifies the analysis from its own
engine output or the requested command for that step. For example, when an
`op` fails and a later `tran` succeeds, the diagnostic names the failed
operating point and the transient measurements keep their values. With only
a log excerpt and no identifiable analysis, the message quotes the failed
solve and explains what it would mean for a transient. For a batch run,
"Transient convergence differs between local and batch" (above) lists the
worker-side evidence to compare.

### Grading a recovered diagnostic as inconclusive (`options.fail_on_diagnostic`)

The downgrade above is the right default — a recovered solve usually *is* a
good solve — but it is a judgement call the caller may not share. A corner
whose operating point only converged after gmin/source stepping is graded
exactly like a corner that converged on the first Newton pass: the
diagnostic becomes a `warning` and `status` comes purely from the
measurement-vs-`limits` comparison.

`options.fail_on_diagnostic` (issue #2492) is how a caller opts out of that
default for specific codes:

```json
{ "options": { "fail_on_diagnostic": ["singular_matrix", "nonconvergence"] } }
```

Any corner that emitted a listed `diagnostics[].code` is graded
**`status: "inconclusive"`** instead of `pass`/`fail`. The match is taken on
the `code` **before** the recovered-stepping downgrade runs, which is the
entire point: the "recovered" case is precisely the one this option exists
to let you distrust. `inconclusive` says *the solve did not convincingly
converge* — a distinct claim from `fail` (*the circuit missed its spec*) and
from `error` (*no number was produced at all*).

- **Precedence is `error > inconclusive > fail > pass`**, at the corner
  level and in the per-measurement rollup alike. `inconclusive` outranks
  `fail` for the same reason `error` already does: a limit miss computed
  from numbers the caller has declared untrustworthy is not a defensible
  claim about the design, so it is not reported as one. It sits *below*
  `error` because an errored corner produced no number at all — strictly
  less information than a number you decline to trust. (Like `error`, one
  inconclusive corner therefore masks a concurrent clean `fail` in the
  *aggregate* `measurements[].status`; `corners[]` and the top-level
  `failed`/`inconclusive` counts keep the per-corner detail.)
- **Top level**: the corners are counted in the `inconclusive` field (and
  `sim__corner__inconclusive_count`), and the aggregate `status` becomes
  `"inconclusive"` at exit `4` — whose documented meaning is already "the
  sweep is incomplete or **untrustworthy**" — unless some corner also
  errored, in which case `"error"` wins. This is a real top-level token, not
  a remapping onto `"error"`:
  [`docs/json-contract.md`](../json-contract.md) frames status/exit codes as
  *additive per verb* ("a command may ship a new code above `2` in a later
  release … the new code is a *new verdict*"), and `klt lvs` already ships
  this exact token at this exact exit code (issue #1370). Keeping it distinct
  is what lets a consumer tell "the simulator broke" (`"error"`) from "I do
  not trust these numbers" (`"inconclusive"`) without having to read the
  counts — and it keeps this option symmetric with the plausibility bounds
  above, which reach the same status by the other route. Gate on `status`,
  not the exit code (see "Exit codes" below).
- **Monte Carlo**: a sample drawn from an inconclusive corner is **excluded
  from that measurement's statistics entirely** — `mean`, `stddev`,
  `min`/`max`, `quantiles`, and therefore the `sigma_window` computed from
  them — and counted in the statistics block's own new `inconclusive` field,
  exactly the way an unextractable sample is counted in `errored`.
  `n + errored + inconclusive` always equals the number of samples drawn.
  Keeping distrusted samples in would let a draw the caller has explicitly
  disowned move the very mean and sigma the window verdict rests on. The same
  field also counts samples excluded by a plausibility bound — see "One
  status, two reasons" above.
- **Opt-in only.** Unset or `[]` (the default) is today's behaviour exactly:
  every count, status, and statistic is unchanged for a request that does
  not declare it. The `inconclusive` fields still count any inconclusive measurements.
- **An unrecognised code is an application error** (exit `1`), not a silent
  no-op: a typo like `"singular-matrix"` that quietly matched nothing would
  hand you a report full of confident `pass` corners while you believed you
  had opted into stricter grading. Listing a *valid* code that this
  particular run never emits is fine and stays a no-op — that is a standing
  policy, not a mistake. The accepted vocabulary is the `code` column of the
  classification table above, excluding every row marked **Emitted, never
  selectable**.
- The `--fail-on-diagnostic <code>` CLI flag (repeatable) overrides the
  request field, and — like `--fail-fast-probe` — applies to the
  `local`/`local-parallel` backends; an off-host (`remote`/`batch`) shard
  re-invokes `klt sim` from the forwarded request document and reads
  `options.fail_on_diagnostic` there itself.

### Model bin-range diagnostic (`model_bin_range`)

Some PDKs' BSIM model cards enforce an undocumented per-instance width *bin
range* — a device sized past it fails ngspice with a generic
`Error: could not find a valid modelname`, which says nothing about width
and reads like the device name is wrong or the model library never loaded.
gf180mcu's `nfet_06v0`/`pfet_06v0` hit this at roughly 100–110 µm of
instance `w`. Selection keys on `w` **as written**, not on `w * nf`
(issue #4976): observed on ngspice 42/46, `w=2u nf=64` passes while
`w=128u nf=1` and `w=128u nf=64` both abort. (An earlier observation,
`w=50u nf=450` aborting, is consistent with neither reading and remains
unexplained.) **ngspice 47 is unverified.** Only `m=` (the
parallel-*instance* multiplier, applied outside that check, with each
instance's own `w=` kept under the ceiling) reliably works around it
(issue #1214).

`klt sim` scans the netlist text the same way (it never needs ngspice's log for
this) and, when an instance's `w` is at/above the ceiling, adds a
**non-fatal** top-level `diagnostics[]` entry. `klt sim --dry-run` computes it
without running anything; on a normal run the report carries the same
preflight warning, attached at report assembly (after the corners finish), so
it is present even when every corner passed. The entry has `severity: "warning"`,
`code: "model_bin_range_preflight"`, and `instance`, `model`, `w_um`, `nf`
fields. It never rejects the run; a `w` given as an expression is skipped.

A `w` literal's unit follows the card it sits on (issue #5802). A literal that
carries a **unit suffix** (`50u`, `100n`, `128u`) is read as written — an
absolute SPICE quantity in metres, converted to µm for `w_um` — on every card
kind. A **bare** literal — no suffix, including plain exponential notation
(`13`, `150`, `1e-4`) — is read as micrometres on an `X` subckt call, the
convention PDK device wrappers with micrometre parameters use (sky130: `W=13`
is 13 µm, and the genuinely oversized `W=150` still warns at `w_um: 150`), and
as metres on an `M` card (`w=1e-4` is 100 µm), matching SPICE's bare-number
convention for primitive MOS cards.

When ngspice's log matches this failure, `klt sim` re-scans the corner's own
netlist for MOS-shaped instances (`M`/`X` cards) and picks out the one with
the largest `w` as written (`nf` is not multiplied in) that does not
already use `m=` — the most likely culprit — and reports it by name in the
`model_bin_range` diagnostic's `message`, e.g.:

```
ngspice reported "could not find a valid modelname" -- likely cause:
instance 'X5' (nfet_06v0) with w=128u nf=64 exceeds the model card's
per-instance width bin range (undocumented, ~100 um on gf180mcu, keyed on w
as written; nf= does not widen it); use m= to parallel multiple
smaller-width instances instead of a single large w= (see issues #1214,
#4976)
```

This is a heuristic over the netlist text, not a validated PDK limit: the
100 µm figure is an empirical floor observed on gf180mcu, not a value this
tool derives from the model file itself (the root cause — the PDK's model
cards not documenting their own bin ranges — is upstream, not something this
repo can fix). When no such instance is found, `message` falls back to
ngspice's raw log line, same as every other `code`.

## Waveform artifact (optional, first-class)

When `options.waveforms` is true, each corner's `.control` block adds
`save all` (issue #2521 — see "Saved signal set" above), `set
filetype=ascii`, and `write <rawfile>` before running the declared analysis;
the resulting ngspice ASCII rawfile is parsed into a small, documented
waveform JSON shape and referenced (not inlined) from the corner's
`artifacts.waveform`:

```json
{
  "plotname": "Transient Analysis",
  "variables": [
    { "index": 0, "name": "time", "type": "time" },
    { "index": 1, "name": "v(out)", "type": "voltage" }
  ],
  "points": [[0.0, 0.81], [1e-11, 0.81], ...]
}
```

`variables[0]` is always the sweep variable (`time` for `.tran`, frequency
for `.ac`, the swept source for `.dc`); each `points[]` entry has one value
per declared variable, in `variables[].index` order. Waveform data is never
inlined into the response — only `artifacts.raw` (the rawfile itself) and
`artifacts.waveform` (its parsed JSON) paths are.

The rawfile stays ASCII (`set filetype=ascii`) and the waveform JSON shape is
unchanged (issue #3360): the rawfile is stream-parsed and the JSON written one
point at a time, so `klt sim`'s peak memory converting it does not scale with
rawfile size. A binary rawfile reader was considered and rejected because it
would change the `artifacts.raw` format.

### Capture-only runs (`options.capture_only`, [#3158](https://github.com/2AMLogic/klayout-tools/issues/3158))

A request with `options.waveforms: true` and an empty `measurements` list
runs every corner and writes the waveform artifacts, but checks nothing, so
it reports `status: "not_checked"` and exits 4 — the same code as a refusal.
A caller that post-processes the raw traces itself declares that intent with
`options.capture_only: true` (boolean, default `false`):

```json
{ "options": { "waveforms": true, "capture_only": true } }
```

Each corner that ran clean then counts its capture as checked work, the
report rolls up as `status: "pass"` (exit 0), and `coverage.capture_only` is
`true` — the field to read to tell a capture-only pass from a graded one.
The option is a request error (exit 1) unless `options.waveforms` is true
(or `--plot` is given), `measurements` is empty, and the value is a boolean.
It waives only "nothing was checked": a corner `error` (including
`nonconvergence`) still exits 4, and an empty corner matrix is still
`not_checked`. A request that does not set the option is unchanged. Coverage
is computed client-side after the corners are collected, so the option
behaves the same on the `batch` and `remote` backends.

### Complex-valued (`ac`/`sp`) rawfiles

An `ac`/`sp` rawfile declares `Flags: complex` in its header, and ngspice
writes every value in the `Values:` section as a comma-separated `real,imag`
pair rather than a bare float. `points[]` always holds plain real-valued
floats (per the JSON contract's additive-only convention — the shape never
changes to `[real, imag]` tuples), so for a `Flags: complex` rawfile each
column's value is reduced to its **magnitude** (`hypot(real, imag)`) before
being written into `points[]`. This is applied uniformly to every column,
including the sweep variable (frequency): its imaginary part is always `0`
in practice, so its magnitude and real part are the same value. `tran`/`dc`
rawfiles (`Flags: real`) are unaffected and continue to report bare floats.

### Swept families: capture, don't spell out `.meas` cards (issue #4084)

A DC family or AC response is one `options.waveforms: true` run (with
`options.capture_only: true` when there are no scalar measurements), not one
`.meas ... AT=` card per point. Per-point `par()` measurements also hit
ngspice's 99-call cap (`par_call_cap`, above). Two failures that used to
surface only as `produced no value` now name their cause: a `.meas ac ... AT=`
on a sweep with fewer than 2 data rows (e.g. `ac lin 2 ...`) says the sweep is
too sparse and suggests a denser `dec` sweep, and a deck over the `par()` cap
gets the `par_call_cap` diagnostic.

## Waveform plots (`--plot <dir>`, issue #1723)

`--plot <dir>` renders one self-contained, dependency-free SVG per
non-sweep signal per corner to `<dir>` — the same no-plotting-library,
string-built SVG approach `klt trajectory --plot` uses for its
objective-vs-turn plot, applied to a `tran`/`ac`/`dc` waveform instead. It is
the *visual* half of diagnosing a measurement miss (a stuck comparator, a
saturating integrator, a ring oscillator that never starts) — issue #56
covers the *numeric* half (threshold-crossing extraction) separately.

`--plot` forces `options.waveforms`/`options.keep_artifacts` on for the
run, regardless of the request's own settings — a waveform can only be
plotted once captured and persisted to disk. Filenames are deterministic:
`<plot_dir>/<corner_slug>__<signal_slug>.svg`, where `<corner_slug>` mirrors
a corner's own artifact-directory slug (e.g. `ss/1.620V/125C` →
`ss_1p620V_125C`) and `<signal_slug>` is the waveform variable name with
non-alphanumeric characters collapsed to `_` (e.g. `v(out)` → `v_out`).

Every written file is listed in the response's top-level `plots` field and
in each corner's own `artifacts.plots`:

```json
{
  "plots": [
    { "corner_id": "tt/1.800V/27C", "signal": "v(out)", "path": "/abs/plots/tt_1p800V_27C__v_out.svg" }
  ]
}
```

`ac` plots use a log10-scaled sweep (frequency) axis; `tran`/`dc` use a
linear one. On a `tran` analysis, a measurement whose `.meas` card's own
signal matches a rendered signal additionally gets that measurement's
`from=`/`to=` extraction window shaded on the plot, and its `WHEN
<signal>=<value>` threshold drawn as a dashed reference line — the two
pieces of visual context a flat/stuck signal's plot needs to explain why it
missed.

**On a measurement miss, the miss report names the plot.** Every entry in
the top-level `measurements[]` rollup gets a `plot` field (a path, or
`null` when no rendered plot matches that measurement's own signal) —
present only when `--plot` was used, pointing at the SVG for that
measurement's own `worst_case` corner:

```json
{ "name": "startup_time", "status": "error", "worst_case": { "corner_id": "tt/1.800V/27C", "value": null, "margin": null }, "plot": "/abs/plots/tt_1p800V_27C__v_out.svg" }
```

so an agent (or a skill, e.g. `design-sizing`'s Loop A) reading a miss knows
exactly which picture to open next, without re-deriving which signal a
`.meas` card was even about.

## Stability margins at every crossing (`analyze_margins`, issue #3088)

`klayout_tools.sim_transfer.analyze_margins` reduces a complex loop gain
`T = numerator / denominator` to margins at **every** crossing. The reducer is
a pure helper; `klt sim` exposes it through the `phase_margin_min_deg`,
`gain_margin_min_db` and `encirclement_count` tokens of `measurements[].transfer`
(see "AC return-ratio metrics" for the request, grading and exit codes).
Existing first-crossing metrics from `analyze_transfer` are unchanged.

| Field | Meaning |
|---|---|
| `phase_margins[]` | `{freq_hz, direction, phase_margin_deg}` per 0 dB crossing (rise and fall). PM is `wrap(phase + 180)` into (-180, 180]: distance to the nearest -180 line, modulo 360, never from unwrapped phase. |
| `gain_margins[]` | `{freq_hz, direction, gain_margin_db}` per -180 deg crossing (mod 360); `-dB(|T|)`, so negative when `|T| > 1`. |
| `phase_margin_min_deg`, `gain_margin_min_db` | The scored values: the minimum over the lists. `null` plus a `reasons` entry (`no_zero_db_crossing`, `no_phase_crossing`, plateau) when absent -- no -180 crossing is neither a failure nor infinite margin. |
| `encirclement` | Clockwise encirclements of -1 (`2 x` net signed crossings of the ray left of -1), or `"indeterminate"`. 0 means stable for an open-loop-stable loop. |
| `band` | `f_min_hz`, `f_max_hz`, `mag_below_unity_at_top`, `low_freq_mag_db`, `min_samples_per_decade_near_crossing`, `crossings_bracketed`. |
| `ambiguity[]` | Why the band cannot support a pass: `top_not_below_unity`, `crossing_not_bracketed` (under 10 samples/decade or over 90 deg phase step at a crossing; tunable), `invalid_samples`, plateaus, `low_frequency_on_negative_real_axis`. |

`grade_margins(report, min_phase_margin_deg=, min_gain_margin_db=,
require_no_encirclement=)` returns `pass`, `fail` or `ambiguous`. A violation
among crossings actually found is a sound `fail`; `pass` needs an empty
`ambiguity`; otherwise `ambiguous`, which is never `pass` and never `fail`.
Corner status, rollup, exit code and schema treatment of `ambiguous` are part
of the follow-up wiring (tracked on #3088).

## Post-layout verification (`netlist_source`)

`request.netlist_source` (optional, `"schematic"` | `"extracted"` |
`"gate-level"`) lets a
caller declare which side of the design loop a given `netlist` represents. It
is a plain data field — `klt sim` never tries to infer provenance from the
netlist file itself (a schematic-level netlist and one extracted from a
laid-out design can be syntactically indistinguishable), so the caller states
it explicitly, the same pattern already used for `engine`/`backend`. When
provided, it is echoed back verbatim in the response's
`environment.netlist_source`; when omitted, `environment` has no such key and
every other field is unaffected — this is an additive, backward-compatible
change.

`"schematic"` is the pre-layout declaration and `"extracted"` the post-layout
one (below). `"gate-level"` (issue #5638) declares the third kind of
provenance a mixed-level campaign needs: a netlist assembled from a
structural (post-synthesis or post-route) netlist plus a timing library —
event-driven primitives (e.g. XSPICE `d_*` models with `adc_bridge`/
`dac_bridge`) whose delays were reduced from a Liberty deck — so a digital
block can be co-simulated beside an analog macro without claiming either
that a schematic produced it or that layout extraction did. `klt sim` builds
no such netlist itself; the value only states, truthfully, where the one in
`request.netlist` came from. For a gate-level deck that shares the solver
with analog elements, see "Gate-level decks beside an analog partition"
below.

The intended use is the post-layout re-verification pass: after Loop B
converges (DRC/LVS clean), run `klt extract` on the layout and re-run the
*same* testbench/corner-matrix request — same stimuli, same measurement
limits — against the extracted netlist, this time with
`netlist_source: "extracted"`. Comparing that run's `environment` block
against the earlier `netlist_source: "schematic"` run (or a request that
omitted the field, treated as pre-layout by convention) is how a caller
distinguishes "simulation-verified pre-layout" from "simulation-verified
post-layout" results for the same design. `klt sim` applies no extra
pass/fail gating based on this field — a corner matrix run with
`netlist_source: "extracted"` passes or fails on exactly the same per-corner
measurement limits as any other run. For the full workflow (why this matters,
how it fits the extract→sim handoff, and what it does and does not prove
before RC-parasitic extraction lands) see
[`.claude/skills/design-extraction/SKILL.md`](../../.claude/skills/design-extraction/SKILL.md)
and [`docs/design/design-pipeline.md`](../design/design-pipeline.md)'s S9/S10
stages.

### Gate-level decks beside an analog partition ([#8340](https://github.com/2AMLogic/klayout-tools/issues/8340))

**Note dated 2026-11-30. Reported, not reproduced here.** One reporter
observed a lost output transition in a timed-delay XSPICE gate-level deck
(`d_genlut`/`d_dff`, one rise/fall delay per cell from a Liberty deck)
co-simulated with a transistor-level analog partition across
`adc_bridge`/`dac_bridge`. A 3-input `d_genlut` had two inputs move about
10.8 ps apart, inside the gate's delay. It emitted the output change due to
the first input and never the one due to the second, and the next flop
captured a wrong value. Every `.meas` resolved and the unit graded `pass`.
The reporter saw this at 3 of 75 edges on one deck. Which edges failed
moved whenever the saved or bridged node set changed.

What is and is not established:

- **Engine version.** The reporter stated ngspice-47. The run's own
  `environment` engine banner was not quoted, and the fleet bootstrap
  default is ngspice-42, so the version that failed is unconfirmed. This
  repo has not run the reporter's deck on any version.
- **Cause.** Unconfirmed. No reproducer is public (the reporter offers one
  on request) and no fixed ngspice release is known. This note does not
  change `klt sim`'s engine pin.
- **Results depend on the deck and the solver's steps.** Per the reporter,
  the digital inputs and the timepoints through the second input's event
  were identical at failing and passing edges. Only the analog solver's
  step pattern afterwards differed.

**Cross-check the reporter demonstrated.** The same gate cards, driven by
PWL sources in a standalone gate-level deck with no analog partition,
handled every such input pair correctly. So did an isolated replica of
just those cells with the same clock tree. That held with `tmax` of 1, 2,
5 and 20 ps, and with a 1 GHz analog source loading the solver. The report
rests on comparing a mixed deck's digital node values against that
standalone deck. This repo has not tested that comparison as a general
detector, and it is not a fix.

**The warning.** On an ngspice run whose request declares
`netlist_source: "gate-level"`, `klt sim` scans the deck. If it finds both
a gate model and an analog element, the report gets one non-fatal
top-level `diagnostics[]` entry. `klt sim --dry-run` emits the same entry.
The entry is advisory. `status`, corner grades, measurements and the exit
code are exactly what they would be without it. It does **not** mean this
run lost a transition, because the tool cannot detect that. Fields (an
additive diagnostic code, so no `schema_version` bump):

| Field | Meaning |
|-------|---------|
| `severity` | `"warning"` |
| `code` | `"gate_level_mixed_signal_caveat"` |
| `message` | The caveat, attributed to issue #8340's report |
| `gate_model_types` | Sorted gate model types in scope at the top level or in a subcircuit reached from a top-level `X` call (`"d_dff"`, `"d_genlut"`). A type declared only in an unreached subcircuit is not listed |
| `analog_element` | Name of the first analog element card found outside any subcircuit |
| `analog_element_file` | Present only when that card sits in an `.include`d file: the file's repo-relative label |
| `not_scanned` | Present only when part of the include closure could not be resolved or read: `{target, reason}` entries, as in `environment.device_multiplier` |

What the scan counts:

- **Gate model:** a `.model` card whose type token is `d_genlut` or `d_dff`,
  declared at the top level or inside a subcircuit that a top-level `X`
  call reaches (directly or through other calls). A gate model declared
  only inside a subcircuit that no top-level `X` call reaches does not
  count. A mention in a `*`/`;`/`$` comment, a `.control` block or a
  parameter value does not count either.
- **Model scope and `A`-card lookup:** a `.model` inside a `.subckt` is
  local to that subcircuit. An `A` card inside a subcircuit looks its model
  up in that subcircuit first, then at the top level. A top-level `A` card
  looks only at the top level. A local `.model` therefore shadows a
  top-level model of the same name, and a model declared in an unused
  subcircuit cannot change how a top-level card is classified.
- **Known limitation: nested `.subckt` definitions.** Subcircuit names share
  one flat namespace in the scan, so a nested subcircuit does not see a
  model declared locally in its enclosing subcircuit. It sees only its own
  models and the top level's. ngspice binds the enclosing subcircuit's
  model, so the scan can be wrong in **both** directions:
  - **Missed advisory.** A nested `A` card uses a model declared as analog
    (e.g. `gain`) in an enclosing subcircuit. The scan never sees that
    declaration. It uses the top level's model of that name if there is
    one, and otherwise treats the card as non-analog. Either way it can stay
    silent while ngspice uses the analog model. This needs no name reuse:
    a uniquely named model declared only in the enclosing subcircuit is
    missed too.
  - **Extra advisory.** The enclosing subcircuit declares a digital or
    bridge model, the top level declares an analog model of the same name,
    and the nested card uses it. The scan resolves the analog top-level
    model and warns, though ngspice used the bridge. This direction needs
    the name reuse.

  Checked on ngspice 47 (IIC-OSIC-TOOLS 2026.11) with the same clocked
  `d_dff`, reached `outer` and nested `inner`. Every run measured 0 V before
  and 1.8 V after the clock edge. A nested gain-×2 card measured 3.6 V and,
  with the enclosing model changed to gain-×3, 5.4 V, so ngspice uses the
  enclosing model. The scan stayed silent both when the top level declared
  a bridge of that name and when it declared nothing of that name. A nested
  `adc_bridge` followed by `dac_bridge` measured 1.8 V and warned when the
  enclosing bridge shadowed a top-level gain (extra warning). The controls
  that were classified correctly declare the model in `inner` itself, or at
  the top level (3.6 V, warned), or declare an enclosing bridge with no
  same-named top-level model (1.8 V, silent). Removing the last declaration
  of the model made ngspice report the model as not found, and the CLI
  exited 4.

  Avoiding name reuse prevents only the extra advisory. To keep the
  advisory reliable, declare the model inside the nested subcircuit itself
  or at the top level.
- **Analog element:** a card instantiated outside every `.subckt`, other
  than:
  - an independent `V`/`I` source (an ordinary stimulus);
  - an XSPICE `A` instance of a `d_*` or `adc_bridge`/`dac_bridge` model;
  - an `X` call to a subcircuit, defined in the scanned closure, that holds
    no analog element.

  A purely digital control (gates, PWL stimuli and bridges) is therefore
  silent. A single resistor or capacitor counts. An `X` call to a subcircuit
  the closure does not define counts as analog, because a sky130 transistor
  is such a call into the PDK library.
- **Files scanned:** the netlist and its `.include` closure, resolved the
  same way as for `environment.device_multiplier`. The request's
  `models_lib` is not scanned.

No warning is emitted when `netlist_source` is absent or not
`"gate-level"`, when the engine is not ngspice, or when the deck has no
gate model or no analog element.

## Evidence discipline: records, supersession, and pinning are repo-owned

`klt sim` is a stateless, single-invocation command: `provenance` and
`environment` pin the inputs a *given* run used (netlist hash, model-library
hash, PDK version, engine version) but nothing persists across runs, chains
one run to the next, or enforces a policy from a previous run's result. That
scope decision — and how a caller should build append-only evidence records,
supersession chains, PDK-pin enforcement, subset-reason requirements, and
cross-corner spread checks on top of the existing per-corner data — is
decided in
[`docs/design/sim-evidence-discipline-spike.md`](../design/sim-evidence-discipline-spike.md).
The mechanical declared-vs-observed corner check is shipped as
[`klt corner-matrix check`](corner-matrix.md); the repo still commits the matrix.

Short version: four of those five are entirely a documented repo-level
convention built from fields `klt sim` already emits (the same
report-not-judge precedent `measurements[].limits` already sets); one — a
per-corner netlist snapshot — is a genuine contract gap tracked by
[#356](https://github.com/2AMLogic/klayout-tools/issues/356).

## Operating-point lint (`--op-lint`)

`klt sim --op-lint <request.json>` answers a different, much cheaper
question than the corner sweep: **"which MOSFET in this netlist is not doing
its job, and why?"** It runs a single `.op` analysis at one corner, walks
every MOS instance in the netlist, and reports per-device findings — the
first thing to run when a measurement misses, *before* spending another Loop
A sizing pass (issue #1718).

It takes the **same request document** the sweep takes — only `netlist` is
required; `models`/`corners` are read exactly as documented above;
`analysis`/`measurements` are not needed for the analysis itself (this mode
always runs a plain `op`). A `measurements` that *is* supplied must still be
an array of objects, as in the sweep (issue #6590): `null`, a scalar, a
string, an object, or a non-object entry is refused with the error envelope
(exit `1`, no ngspice launch) naming `request.measurements` or
`measurements[<i>]` and the offending Python type, instead of being skipped
or escaping as a traceback. An absent key or `[]` is still accepted.
A `--op-lint` run never runs the corner matrix,
never writes artifacts, and emits its own envelope (below) instead of the
sweep response.

```
klt sim <request.json> --op-lint [--op-lint-corner <corner_id>|all] [--format text|json]
```

- `--pdk-root DIR` — pin the PDK install root for the lint, exactly as on the
  graded path ([#5751](https://github.com/2AMLogic/klayout-tools/issues/5751)):
  folded into `models.pdk_root`, so it wins over the request's own field and a
  relative `DIR` resolves against the CWD. Use it on a host with more than one
  install of the same PDK so the lint reads the install the grid will.
- **Resolved PDK reporting** — the lint reports which PDK it resolved:
  `provenance.pdk` in JSON (unchanged), and in `--format text` a
  `pdk: <name> <version> (via <source>)` line. When more than one
  install holds the variant and none was pinned, it also prints the same
  one-line stderr ambiguity warning as the graded path and a `pdk: WARNING`
  text line.
- `--op-lint-corner` — which expanded `corner_id` from the request's own
  matrix to bias at. Defaults to the **first** expanded corner. Exactly one
  corner is run either way: this is a diagnostic meant to be cheap enough to
  run on every miss, not a second sweep.
- `--op-lint-corner all` — also biases every other expanded corner and adds a
  `corner_margins` array (`null` without `all`): one entry per corner with
  `corner_id`, `worst_device`, `worst_margin_v` (min over MOS of
  `|Vds| - |Vdsat|`; devices lacking either value are skipped, and the margin
  is `null` — never fabricated — when none answered or the `.op` failed),
  `triode_count` (devices with a negative margin) and the corner's error
  `diagnostics`. Entries are sorted worst margin first (text output prints
  the same table). The top-level `corner`, `devices` and `findings` still
  describe the **first** corner; the exit code follows that report plus any
  corner-level error. A corner naming `corners.params`/`corners.options` is
  refused, as for a single corner. Corners run **sequentially**, one short
  `ngspice -b` `.op` each, locally (op-lint never uses the batch backend), so
  cost scales with the corner count.

### What it checks

| `check` | Severity | Condition |
| --- | --- | --- |
| `off` | `error` | `\|Vgs\| < \|Vth\|` **and** `\|Id\|` at or below `thresholds.off_current_a` (default `1e-9` A). A device conducting real current below `Vth` is weak inversion — a legitimate design point — and is reported as `region: "subthreshold"` with no finding. |
| `triode` | `warning` | `\|Vds\| < \|Vdsat\| + margin`, where the margin is **corner-aware**: `thresholds.triode_margin_kt` (default `2`) thermal voltages `kT/q` at *this corner's* temperature — ~40 mV at −40 °C, ~52 mV at 27 °C, ~69 mV at 125 °C. `thresholds.triode_margin_v` pins it absolutely instead. |
| `drain_tied_to_rail` | `error` | An NMOS whose drain node is ground, or a PMOS whose drain node is the positive supply — the drain voltage can never move. |
| `gate_shorted_to_source` | `error` | Gate and source are the same node: `Vgs` is 0 by construction. |
| `bulk_not_tied` | `warning` | Bulk is tied to neither the device's own source nor the matching rail. A warning, not an error — a deep-nwell/isolated device may genuinely want this. |
| `missing_node` | `error` | A declared I/O node (`op_lint.nodes`, or any `v(<node>)` reference inside the request's own measurements — `spice` cards and `expr` expressions alike) that does not appear in the netlist at all — the usual cause of a measurement that silently reads 0 V. |
| `floating_node` | `warning` | A node with exactly one element terminal on it and no DC path. Behavioural `B` sources count as two terminals, and each `v(<node>)` in a `B` expression counts as a terminal on that node. This is the *structural* counterpart of the singular-matrix / gmin-stepping narration the sweep classifies from the log ([#205](https://github.com/2AMLogic/klayout-tools/issues/205)); that classification is reused here verbatim rather than re-implemented, so the two never disagree. |

**Hierarchy.** A `.subckt` defined in the netlist body (or in a file it
`.include`s, resolved relative to the netlist) is expanded wherever an `X`
line instantiates it: its MOS devices are reported with hierarchical names
(`Xdut.M1`), probed at ngspice's `@m.xdut.m1[...]` path, and checked like
top-level devices. A definition nothing instantiates contributes nothing; `.lib`
sections and `params:` value propagation are not followed — and neither is the
model library: the hierarchy walk does not read `models.lib`'s own include
closure, which is where an open PDK ships its non-MOS device primitives (a
resistor as a `.subckt` wrapper, say), so an instance of one cannot be
expanded. An `X` instance that is neither a recognised MOS model nor a
resolvable subcircuit gets a `unsupported_hierarchy` warning in
`diagnostics[]` naming it — when a `models.lib` was resolved, saying the
definition may live in the model library rather than implying the netlist
alone was searched — and is counted in `unexpanded_instance_count`, so a
resistively biased design cannot read as silently "clean". A netlist
with no enumerated device and such an instance reports `status: "findings"`,
never `clean`. Expansion is bounded: nesting depth 16, 64 `.include`d files,
and 20 000 expanded subcircuit instances in total. A hierarchy that would
expand further stops at the cap and emits a single `unsupported_hierarchy`
warning naming the cap; devices reached before it are still linted.

Every threshold comparison is on **magnitudes**: BSIM4 reports a PMOS's
`vgs`/`vds`/`vth`/`vdsat` as positive numbers while a bare SPICE level-1
device reports `vdsat` negative for the same device, so only `abs()`
comparisons classify both consistently.

`Vth` is always read **from the model** (`@m...[vth]`), per device — never a
constant — which is why a device's reported `vth_v` differs between channel
types and between W/L bins on the same PDK.

Rails are identified from the request, not guessed: the keys of
`corners.supply_v` name the source elements `klt sim` `alter`s, so each
one's positive terminal is a declared supply rail; ground is `0` plus the
conventional spellings (`gnd`, `vss`, …) and anything a 0 V source ties to
them. A testbench's own stimulus source (`Vin in 0 DC 0.9`) is deliberately
*not* promoted to a rail. `op_lint.rails.supply`/`.ground` override both.

The **structural** checks (`drain_tied_to_rail`, `gate_shorted_to_source`,
`bulk_not_tied`, `missing_node`, `floating_node`) need no simulator, so they
are still reported when the operating point itself fails to converge — which
is exactly when an agent most needs them.

### Optional `op_lint` request block

```json
"op_lint": {
  "thresholds": { "off_current_a": 1e-9, "triode_margin_kt": 2.0 },
  "nodes": { "inputs": ["inp", "inn"], "outputs": ["out"] },
  "rails": { "supply": ["vdd"], "ground": ["0", "vgnd"] },
  "models": {
    "nfet_03v3": { "kind": "nmos", "op_point_element": "m0" }
  },
  "timeout_s": 120
}
```

Every key is optional. `models.<model>.op_point_element` names the *inner*
element of a PDK device subcircuit, which is a per-PDK convention rather
than a standard: sky130 names it `m` + the subcircuit name
(`msky130_fd_pr__nfet_01v8`), gf180mcu names it `m0`. Both are probed
automatically — the generated deck `print`s every candidate path and an
unknown vector name is a harmless log line in ngspice batch mode — so this
override is only needed for a PDK following neither convention. When a PDK
device cell wraps an **OSDI (Verilog-A) instance** instead of a built-in
MOS element, ngspice exposes its vectors under the `n.` prefix rather than
`m.`, and the drain saturation voltage is named `vdss` rather than `vdsat`
(a PSP103-class model exposes no `vdsat` at all); every candidate path is
probed under both prefixes and both saturation-voltage spellings parse into
`values.vdsat_v`. Written with a prefix — `"op_point_element": "n.nsg13_hv_pmos"`
— the override pins the element type as well as the name, which is the way
to reach an OSDI inner element directly; a bare name is tried under both
prefixes. When no candidate answers for a device, a `op_point_unavailable`
diagnostic names the device and the paths that were tried instead of
silently reporting nothing. `models.<model>.kind` likewise resolves a model
name this tool cannot classify as n- or p-channel.

### Response

```json
{
  "schema_version": 1,
  "status": "findings",
  "netlist": { "path": "examples/design-pipeline/ota_5t.spice", "scope": "repo" },
  "corner": { "corner_id": "ss/1.620V/125C", "process": "ss", "supply_v": { "vdd": 1.62 }, "temperature_c": 125 },
  "device_count": 6,
  "unexpanded_instance_count": 0,
  "finding_count": 1,
  "error_count": 0,
  "warning_count": 1,
  "thresholds": { "triode_margin_v": 0.06862, "off_current_a": 1e-9 },
  "rails": { "ground": ["0"], "supply": ["vdd"] },
  "devices": [
    {
      "name": "XM5",
      "kind": "nmos",
      "model": "sky130_fd_pr__nfet_01v8",
      "op_point_element": "m.xm5.msky130_fd_pr__nfet_01v8",
      "nodes": { "drain": "tail", "gate": "nbias", "source": "0", "bulk": "0" },
      "values": { "vgs_v": 0.72, "vth_v": 0.64, "vds_v": 0.166, "vdsat_v": 0.097, "id_a": 1.83e-5 },
      "region": "triode"
    }
  ],
  "findings": [
    {
      "check": "triode",
      "severity": "warning",
      "device": "XM5",
      "kind": "nmos",
      "node": null,
      "nodes": { "drain": "tail", "gate": "nbias", "source": "0", "bulk": "0" },
      "values": { "vgs_v": 0.72, "vth_v": 0.64, "vds_v": 0.166, "vdsat_v": 0.097, "id_a": 1.83e-5 },
      "message": "XM5 (nmos): |Vds| 0.166 V is below |Vdsat| 0.097 V + 69 mV margin -- the device is in triode, not saturation",
      "suggestion": "give node `tail` more headroom above `0` ..."
    }
  ],
  "node_voltages": { "out": 0.892, "tail": 0.166, "vdd": 1.62 },
  "diagnostics": [],
  "environment": { "engine": "ngspice", "engine_version": "46", "models_lib": { "path": null, "scope": "external" }, "models_lib_sha256": "…", "netlist_sha256": "…", "runtime_s": 48.05 },
  "provenance": { "…": "the shared block (docs/json-contract.md)" }
}
```

| Field | Meaning |
| --- | --- |
| `status` | `"clean"` (no findings), `"findings"` (at least one, of any severity), or `"error"` (the operating point itself produced no trustworthy result). |
| `finding_count` / `error_count` / `warning_count` | Totals. `error_count` is what the exit code and the `klt eval` gate key off; `finding_count` is the headline number. |
| `unexpanded_instance_count` | `X` instances the hierarchy walk could not expand — their `.subckt` was in neither the netlist body nor its `.include` closure, and they are not recognised MOS models. Typically PDK passive primitives defined only in `models.lib`, which the walk does not read (see "Hierarchy" above); `0` on a fully expanded netlist. Describes the netlist, not a corner. |
| `devices[]` | Every MOS instance found at the netlist body's top level, in netlist order, with its four terminal nodes, model-reported values (`null` for any the model does not expose), the resolved `op_point_element`, and its `region` (`off`/`subthreshold`/`triode`/`saturation`/`unknown`). |
| `findings[]` | One entry per finding, in device-then-node order. `device`/`kind`/`nodes`/`values` are `null` on a node-level finding and `node` is `null` on a device-level one — every key is always present. |
| `node_voltages` | Every probed node's DC voltage, for the agent's own reasoning. |
| `diagnostics[]` | The same `{severity, code, message}` shape the sweep's per-corner diagnostics use, plus this mode's own `op_point_unavailable` / `device_kind_unknown` codes. |
| `thresholds` | The thresholds this run actually applied, including the corner-derived `triode_margin_v` — so a finding is reproducible without re-deriving the margin. |

Exit codes keep the same meaning as the sweep's: `0` ran with no
`error`-severity finding (warnings alone do **not** fail), `1` could not run
at all, `3` at least one `error`-severity finding, `4` `status: "error"`.

The same entry point is available as a `klt eval` gate kind, `op-sanity` —
see [`docs/cli/eval.md`](eval.md).

## JSON schema (the contract)

**JSON is the API.** Human-readable text output is a courtesy; the schema
below is the stable contract, subject to the same rules as every other `klt`
verb — see [`docs/json-contract.md`](../json-contract.md) for the envelope
(`schema_version`, error shape, exit codes) shared across all commands.

**The response's `netlist`, `environment.resume.checkpoint_path`, and
`environment.models_lib` report `{path, scope}`, never a raw path string**
(`schema_version` `2` for the first two, issue #1261; `schema_version` `3`
added `environment.models_lib`, issue #1274; `schema_version` `4`, issue
[#9226](https://github.com/2AMLogic/klayout-tools/issues/9226), gave the
deck-list and command-list reports' top-level `outdir` the same shape —
see "Resolving a list report's `outdir`"). All are normalised via
`env_provenance.repo_relative_path` — the same primitive and shape
[`env-provenance.md`](env-provenance.md) documents: `scope: "repo"` with a
repo-relative `path` when the input sits inside the invocation's repo, else
`{"path": null, "scope": "external"}` (or `{"path": null, "scope":
"absent"}` when nothing was resolved) — the absolute path is never echoed. A
committed evidence record wraps a `klt sim` response unmodified
(`docs/design/sim-evidence-discipline-spike.md`), so an absolute path in any
of these fields used to leak the run's own filesystem layout (author's home
directory, a Loom worktree number) into every such record. The **request**'s
own `netlist`/`models` fields (below) are unaffected — this only changes what
the *response* echoes back.

### Request

```json
{
  "netlist": "testbench.spice",
  "engine": "ngspice",
  "models": { "lib": "corner.lib" },
  "corners": {
    "process": ["tt", "ss"],
    "supply_v": { "vdd": [1.62, 1.98] },
    "temperature_c": [-40, 125]
  },
  "exclude": [{ "process": "ss", "temperature_c": -40 }],
  "analysis": { "kind": "tran", "args": "1n 5u" },
  "measurements": [
    {
      "name": "vout",
      "spice": ".meas tran vout FIND v(out) AT=5u",
      "unit": "V",
      "limits": { "min": 0.75, "max": 1.05 }
    }
  ],
  "options": { "timeout_s": 30, "keep_artifacts": false, "waveforms": false }
}
```

| Field                    | Type              | Description                                                                                                                                                             |
| ------------------------ | ----------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `netlist`                | string, required  | Path to the circuit-body netlist under test (see "Netlist convention" above). Relative paths resolve against the request file's directory.                            |
| `engine`                 | string            | Engine selector. Defaults to `"ngspice"`; `"xyce"` (Sandia's Xyce, the cross-validation oracle — issue #2016) is implemented for DC/OP/TRAN analyses, process/temperature corners, and the local backends — see the "Xyce engine" section below. Any other value is an application error.                                                                                                |
| `backend`                | string            | Execution backend for the corner matrix. Defaults to `"local"` (runs corners sequentially in-process); `"local-parallel"` runs the same matrix across a bounded local worker pool; `"remote"` provisions an EC2 instance and runs it there; `"batch"` submits an S3 job contract to 2am's EDA batch fleet (see "Execution backends", "Remote backend", and "Batch backend" above). Overridable with the `--backend` CLI flag. |
| `remote.*`               | object            | Request fields for the `remote` backend (`region`, `key_name`, `ssh_key_path`, `launcher_cidr`/`launcher_cidrs`/`security_group_id`, `subnet_id`, `ssh_user`, `provider`, `spot`, `max_hourly_cost_usd`, `ssh_ready_timeout_s`, `ssh_timeout_s`, `ami_manifest`) — see "Remote backend" above. Only read/validated when `backend: "remote"` is selected. |
| `batch.*`                | object            | Request fields for the `batch` backend (`provision_script_path`, `bucket`, `jobs_prefix`, `region`, `profile`, `poll_interval_s`, `poll_timeout_s`, `capacity_wait_s`, `interrupted_grace_s`) — see "Batch backend" above. Only read/validated when `backend: "batch"` is selected. |
| `remote.hosts`           | integer           | Shard the expanded unit list across this many hosts and merge the per-shard reports. Defaults to `1` (today's single-host behaviour, byte-identical). Must be a positive integer, and (for `backend: "remote"`) no greater than the unit count. `local`/`local-parallel` shard in-process; `backend: "remote"` provisions a real `hosts`-instance EC2 fleet ([#906](https://github.com/2AMLogic/klayout-tools/issues/906)). Overridable with the `--hosts` CLI flag, same precedence rule as `backend`/`--backend`. See "Fleet sharding" above. |
| `models.lib`             | string            | Model library to bind process-corner `.lib` sections from. Required only when `corners.process` is set **and** at least one selected section reads from it (a bundle whose every section names its own `lib` needs none — issue #2522). See "Model library resolution" above. |
| `models.pdk`/`pdk_root`  | string            | Resolve `models.lib` — and any per-section `lib` — through `klt pdk find` instead of a literal path.                                                                    |
| `models.param_file`      | string            | Optional SPICE parameter file `.include`d **before** the `.lib` cards of every generated deck (ngspice, Xyce, `--op-lint`) — e.g. gf180mcu's `libs.tech/ngspice/design.ngspice`, which defines the globals (`fnoicor`, `sw_stat_global`, …) its model sections reference. Resolved exactly like `models.lib` (PDK-variant-relative when `models.pdk` is set, else `$VAR`/`~`/request-dir-relative) and existence-checked up front (`model parameter file not found`). Staged for `batch`/`remote` like `models.lib`. Echoed in `environment.models_param_file` / `models_param_file_sha256` when set; decks are byte-identical when unset. Example: `"models": {"pdk": "gf180mcuD", "lib": "libs.tech/ngspice/sm141064.ngspice", "param_file": "libs.tech/ngspice/design.ngspice"}`. |
| `corners.process`        | array\<string \| {name, sections: array\<string \| {lib, section}\>}\> | Process-corner axis. Each entry is either a bare `.lib` section name (single `.lib` card) or a bundle object `{"name": str, "sections": [...]}` (one `.lib` card per section, in order). Each `sections[]` entry is a bare section name (read from `models.lib`) or `{"lib": str, "section": str}` naming its own model library for that section (issue #2522 — `$VAR`/`~` expand, relative refs resolve like `models.lib`; each must exist, checked before any corner runs, exit 1 otherwise). See "Corner axes" above. |
| `corners.supply_v`       | object            | Supply axis, keyed by voltage-source name (not a `.param`); arrays sweep together by index.                                                                            |
| `corners.variants`       | array\<object\> | Issue #3252. Named correlated source arrangements `{name, sources: {src: number \| expr}}`; each is its own corner unit (`corner_id` suffix `/@<name>`, report field `variant`). See "Corner axes" above. |
| `corners.temperature_c`  | array\<number\>   | Temperature axis, degrees Celsius. Defaults to `[27]`.                                                                                                                 |
| `corners.params`         | object            | Issue #3035. Numeric design-parameter axis: SPICE parameter name → equal-length nonempty array of finite numbers, zipped by index and expanded innermost (after temperature). Applied with `alterparam` + `reset`; each corner echoes `params` and its `corner_id` gains `/params:<pairs>`. See "Corner axes" above. |
| `corners.options`        | object            | Issue #3125. Solver-tolerance axis: numeric `.options` name (`reltol`, `abstol`, `vntol`, `itl1`..`itl4`, `gmin`, ..., and `seed`, #9014) → equal-length nonempty array of finite numbers, zipped by index and expanded innermost (after `params`). `seed` takes integers 1..2147483647 only and is refused together with `monte_carlo`. Emitted as one `.options` card ahead of the body; each corner echoes `options` and its `corner_id` gains `/options:<pairs>`. See "Corner axes" above. |
| `exclude`                | array\<object\>   | Partial corner specs (`process`, `temperature_c`, `supply_v`, `params`, `options`) dropped from the expansion.                                                                      |
| `monte_carlo.n`          | integer           | Number of samples per expanded corner point. Positive integer, required when `monte_carlo` is present. See "Monte Carlo sampling" above.                              |
| `monte_carlo.seed`       | integer           | Base seed the sample sequence derives from. Required when `monte_carlo` is present.                                                                                    |
| `monte_carlo.vary`       | string            | `"mismatch"`, `"process"`, or `"both"` — which axis the sample sequence varies. Required when `monte_carlo` is present.                                                 |
| `monte_carlo.mismatch_scale` | number        | Optional; finite, `>= 0`. Scales per-instance mismatch sigma (`0` = off): via the PDK family's switch (sky130, gf180mcu — echoed with `mismatch_param`), or, for sg13g2, via one `.param` per MOS mismatch-sigma read from the selected `mos_*_mismatch` section's libraries (MOS-only reach — echoed with `mismatch_params`; the sg13g2 cards' effect on sampled `stddev` is not yet measured against the real models, [#5503](https://github.com/2AMLogic/klayout-tools/issues/5503)). Any other family is an application error. See "Monte Carlo sampling" above. |
| `monte_carlo.seed_scope` | string            | Optional; `"per_corner"` (default), `"shared"` or `"point"`. Selects what keys each sample's seeds. See "Seed scope" above.                                        |
| `monte_carlo.seed_mode`  | string            | Optional; `"derived"` (default) or `"sequential"` (`rndseed = seed + sample_index`, needs `1 <= seed` and `seed + n - 1 < 2147483647`). See "Seed mode" above.     |
| `monte_carlo.quantiles`  | array\<number\>   | Percentiles in `[0, 100]` reported per measurement. Defaults to `[5, 50, 95]`. See "Monte Carlo statistics" above.                                                      |
| `monte_carlo.k_sigma`    | number            | Run-wide sigma multiple `k` for the `mean ± k*stddev` limit-window check. Omit for no window check. Must be a non-negative number.                                      |
| `monte_carlo.window_scope` | string          | `"pooled"` (default) or `"per_corner"`: which `mean ± k*stddev` window gates status. `"per_corner"` fails a measurement if any `by_corner[]` window fails and adds `failing_corners` to its `monte_carlo` block; see "Pooled vs. per corner". |
| `analysis`               | object            | `kind` (e.g. `"op"`, `"dc"`, `"ac"`, `"tran"`) and `args`, the engine-syntax analysis-card arguments. One analysis per corner. `"op"` is a valid `kind`, but see `measurements[]` below — it cannot be paired with a `.meas op` card; measure an operating-point quantity with `measurements[].expr` instead. Required unless the request declares `analysis_steps` instead; declaring both is an application error (exit 1). |
| `analysis_steps[]`       | array\<object\>   | Issue #2482. Additive alternative to `analysis`: an ordered, non-empty sequence of named solves run inside each corner's one deck — each step `{name, analysis: {kind, args}, alter?, reset?, measurements?}` (`alter` values are a finite number, or `{"pwl": [t0, v0, ...]}` for a `pwl`-declared source). With it, the top-level `measurements[]` are **derived** `expr`s over `<step>.<measurement>` results. ngspice only (refused for `engine: "xyce"`); refuses `options.waveforms`/`--plot`. See "Several solves per corner (`analysis_steps[]`)" above for the full rules. |
| `measurements[]`         | array\<object\>   | Each entry requires a `name` (stable response key) and **exactly one measurement form**. Declaring two or more forms, or none, is an application error (exit 1). See [Measurements that are not `.meas` cards](#measurements-that-are-not-meas-cards-measurementsexpr) and the form-specific sections that follow for accepted forms and their fields. Optional fields include `unit`, `optional` (issue #2925 — boolean, default `false`; `true` grades a value-less result `status: "absent"` instead of `error`, `spice`/`expr` on the scalar `analysis` only — see [Optional measurements](#optional-measurements-measurementsoptional)), `limits` (`min`/`max`, either optional), `k_sigma` (per-measurement override of `monte_carlo.k_sigma`), `population_limits` (issue #6967 — `{max_k_sigma, [quantization_variance]}`, a bound on each `by_corner[]` population's `k·σ` dispersion with worst-corner aggregation; requires `monte_carlo` and a resolvable `k_sigma`; see [Population limits](#monte-carlo-statistics) under "Monte Carlo statistics"), and `plausible_range` (issue #2493 — `min`/`max`, either optional but at least one required; per-measurement plausibility bound, unscoped by `unit`; overrides `options.node_voltage_bounds` when both apply), and `spec_row` (issue #3778 — non-empty string, the spec row this measurement grades, echoed on the rollup entry only when declared; `klt signoff` item 5 derives a citation's row coverage from it, see `docs/cli/signoff.md` "Derived coverage". Same meaning as `spec_row` in `klt pex` delta rows). Optional `on_unreached` (issue #3108 — `"error"` (default) or `"null"`, `spice` only; see [Unreached `.meas` targets](#unreached-meas-targets-measurementson_unreached)). No `limits` -> reported, never fails; no `plausible_range` (and no applicable `options.node_voltage_bounds`) -> plausibility check never runs, exactly as before this issue. `spice`'s declared analysis type must be one ngspice's own `.MEASURE` implements (`dc`/`ac`/`tran`/`sp`) — there is no `.MEASURE OP`; a `.meas op` card is rejected up front (`SimError`), regardless of the request's own `analysis.kind`. `expr` must reduce to a single real scalar, must be one line, must have a name matching `[A-Za-z_][A-Za-z0-9_]*` unique across `measurements[]`, and is refused for `engine: "xyce"`. An entry may also be a **template**: write `{case}` where a copy's own names go and declare the scopes under `options.measurement_cases`, and `klt sim` expands the entry into one ordinary measurement per case before any of the rules above run — see [Measurement templates over a case list](#measurement-templates-over-a-case-list-optionsmeasurement_cases-issue-5731). |
| `options.node_voltage_bounds` | object       | Issue #2493. Run-wide plausibility default (`min`/`max`, either optional but at least one required) — see "Plausibility bounds" above. **Voltage-scoped**: only auto-applies to a measurement declaring `unit: "V"` that has no own `plausible_range`. Omit for no default (today's behaviour, unchanged). |
| `options.timeout_s`      | number            | Per-corner wall-clock budget. Defaults to `120`. Exceeding it kills the process and yields an `error`-status corner.                                                    |
| `options.keep_artifacts` | boolean           | Retain per-corner logs/rawfiles on disk under `--outdir` (or its default) and reference them from the response. Defaults to `false`.                                   |
| `options.waveforms`      | boolean           | Capture the optional waveform artifact (see above). Defaults to `false`.                                                                                               |
| `options.max_workers`    | integer           | Worker-pool size for the `local-parallel` backend; ignored by `local`. Must be a positive integer. Defaults to a conservative estimate derived from the local CPU count (see "Execution backends" above). Overridable with the `--max-workers` CLI flag, and capped by the host's `KLT_SIM_MAX_WORKERS` when set (a larger value is clamped, not refused). |
| `options.mem_per_worker_mb` | number         | Per-worker memory footprint in MiB (positive). When set, the `local-parallel` pool is lowered to what fits the running host's available memory less 2 GiB headroom (never raised); unset changes nothing. Corner and deck-list requests alike. Forwarded unevaluated to `remote`/`batch` workers. On `batch`, also the demand of the pre-submit instance-memory assessment (`options.max_workers` × this value, against the fleet's admitted instance types; refused under `job_ceiling_check: "enforce"`, else warned). See "Memory cap" and "Batch: pre-submit instance-memory assessment" under "Execution backends". |
| `options.threads_per_worker` | integer       | OpenMP threads each ngspice worker may use (`OMP_NUM_THREADS`). Positive integer. Defaults to `1` when more than one worker runs concurrently, otherwise the ambient environment. Corner and deck-list requests alike; a deck unit gets the pin as the first line of the `.spiceinit` klt writes in its directory. `engine: "ngspice"` only; validated but accepted-and-ignored for `"xyce"` (neither `OMP_NUM_THREADS` nor the `.spiceinit` pin is applied). See "Threads per worker" under "Execution backends". |
| `options.wall_clock_budget_s` | number       | Overall wall-clock budget in seconds for the whole sweep. Must be a positive number. Defaults to unbounded (today's behaviour). Overridable with the `--budget-s` CLI flag. See "Wall-clock budget, orphan safety, and resume" above. |
| `options.resume`         | boolean           | Resume from a matching on-disk checkpoint under `--outdir`, skipping corners already completed by a prior interrupted run of this same request. Defaults to `false`. Overridable with the `--resume` CLI flag. Not supported with `backend: "remote"` (application error, exit 1). See "Wall-clock budget, orphan safety, and resume" above. |
| `options.fail_fast_probe` | boolean          | Two-pass fail-fast probe (issue #1694): run a bounded calibration `tran` slice on the grid's first corner before dispatching any real corner, and abort the whole grid if the measured rate implies `options.timeout_s` cannot plausibly cover the full analysis window. Defaults to `false`. Overridable with the `--fail-fast-probe` CLI flag. Only applies to `kind: "tran"` analyses on the `local`/`local-parallel` backends. See "Timeout-budget preflight" above. |
| `options.fail_on_diagnostic` | array\<string\> | Issue #2492. Diagnostic `code`s whose presence makes a corner `status: "inconclusive"` rather than `pass`/`fail` — matched on the code *before* the recovered-stepping severity downgrade, so it is how a caller says they do not trust a solve that needed gmin/source stepping to converge. Defaults to unset/`[]` (no behavior change: every count, status and statistic is exactly as before). An unrecognized code is an application error (exit 1), and so is any code marked **Emitted, never selectable** in the classification table above (issue #8552); a valid code this run never emits is a no-op. Repeatable `--fail-on-diagnostic <code>` CLI flag overrides it. See "Grading a recovered diagnostic as inconclusive" above. |
| `options.osdi_preload`   | array\<string or {pdk_relative}\>   | Issue #2513. Compiled OSDI (Verilog-A) shared libraries to load with `pre_osdi`, emitted in declared order at the top of the generated `.control` block. `$VAR`/`~` expand; relative paths resolve against the request file's directory. Each must exist (checked before any corner runs; exit 1 otherwise). Refused for `backend: "remote"`/`"batch"` unless `options.stage_model_inputs` is `true` — except runner-resolved entries (literal `$PDK_ROOT/<rel>` or under `models.pdk_root`, issue #3819), which are forwarded unchecked — and always for `engine: "xyce"`. Defaults to unset (no `pre_osdi` lines — the deck is unchanged). See "OSDI (Verilog-A) model preload" above. |
| `options.stage_model_inputs` | boolean       | Issue #2668. For `backend: "remote"`/`"batch"`, upload `models.lib`, per-section corner libraries and `options.osdi_preload` binaries — with their full `.include`/file-bearing `.lib` closure — and point the worker request at the staged copies. Defaults to `false` (models resolve on the runner image, unchanged). A non-boolean is an application error (exit 1); no effect on `local`/`local-parallel`. See "Staging the request's model inputs" above. |
| `options.pdk_revision`   | string            | Issue #5325. Caller-asserted PDK revision/stamp for a run with `options.stage_model_inputs` on an off-host backend; echoed as `environment.pdk_revision_asserted` (`{value, scope: "caller-asserted"}`), separate from the worker-observed `worker_environment.pdk`. The value is **validated on every run** — a non-string, empty or whitespace-only value is an application error (exit 1) whatever the backend and whether or not staging is on — but it is only *echoed* by a run that actually stages model inputs off-host; on any other run (staging off, or a `local`/`local-parallel` backend) a valid value is **accepted and ignored**, exactly as `options.stage_model_inputs` itself is a no-op on-host, and the report carries no `pdk_revision_asserted` field. Unset: no field. Issue #5593: on the `batch` backend, a declared value additionally yields the advisory `environment.pdk_revision_comparison` (see "Staging the request's model inputs" above) whenever a worker stamp is readable — matched by `stamp_sha256` or the `SOURCES` revision token, `mismatch` otherwise, `not_comparable` without a readable stamp; it never changes the run's outcome. |
| `options.ngspice_binary` | string            | Issue #2423. Explicit `ngspice` binary name or path, overriding `$KLT_NGSPICE_BINARY` and the bare `ngspice` name on `$PATH`. A path containing a separator resolves relative to the request file's own directory. Only read for `engine: "ngspice"` (the default) — see "Which ngspice binary is run" above. |
| `options.save_mode`      | string            | Issue #2732. `"all"` (default; omitted means the same) keeps the generated `save all`; `"netlist"` suppresses it so the netlist's own `.save` cards decide the resident vector set, and the caller owns measurement/waveform coverage. Any other value (including `null`) is an application error (exit 1); an explicit value is refused for `engine: "xyce"`. Off-host workers must include this implementation. See "Opting out: `options.save_mode`" above. |
| `options.waveform_vectors` | array\<string\> | Issue #8317. The vectors the waveform artifact carries (the ngspice `write` operands); the saved set and every measurement are unchanged, and `options.waveform_max_bytes` is judged on the subset. A device current saved as `.save @dev[param]` is accepted as `i(@dev[param])` (its artifact name) or `@dev[param]` (issue #10026). Needs `options.waveforms` (or `--plot`) and `engine: "ngspice"`. Absent: every vector of the plot, decks byte-identical. See "Exporting a subset: `options.waveform_vectors`" above. |
| `options.ngspice_options` | object | Issue #3111. Solver/convergence `.options` (`gmin`, `gminsteps`, `srcsteps`, `itl1`, `itl2`, `itl4`, `noopiter`, `method`, `reltol`, `abstol`, `vntol`, `pivtol`, and the transient tolerances `chgtol`, `trtol` — issue #7007) rendered as one `.options` card after `.temp` in every corner deck and echoed verbatim as `environment.ngspice_options`. Values are numbers, booleans or bare-token strings; an unknown key or other value is an application error (exit 1) naming it; refused for `engine: "xyce"`. Unset: no card, no echo. See "Solver options: `options.ngspice_options`" above. |
| `options.nodeset`        | array\<object\>  | Issue #3036. Initial-guess rules `[{"match": {process?, temperature_c?, supply_v?, params?}, "values": {node: volts}}]` selected per retained corner point and rendered as file-scope `.nodeset v(node)=volts` cards after the netlist `.include`; echoed as `nodeset` on each hinted corner report. Overlapping rules, a rule matching no retained point, an unsupported node spelling or a non-finite value are application errors (exit 1) before any run; an unknown node fails its corner with an `error` diagnostic; refused for `engine: "xyce"`; an off-host worker that does not echo the maps fails with `nodeset_unsupported_worker`. Unset or `[]`: no change. See "Initial-guess hints: `options.nodeset`" above. |
| `options.transient_noise_seed` | integer, 1 through 2147483647 inclusive | Issue #5772. Pins the `trrandom` stream of a transient-noise run: the value is emitted as `setseed N`, the **first** command of every corner deck's `.control` block (the measured placement — `.spiceinit` and `.options seed=` do not reach the generator), and echoed as `environment.transient_noise.seed`. It makes **`trrandom` measurements replayable** (bit-identical at the same seed, distinct per seed); it does **not** make `trnoise` reproducible — no known ngspice route pins that generator, and `environment.transient_noise`'s `reproducibility_note` (present on every qualifying run, with or without a `monte_carlo` block) says so per kind found. Zero, negative values and values above 2147483647 are refused before simulation. Refused for `engine: "xyce"`; an off-host runner that predates the field fails the collected report by name rather than returning unpinned noise. Unset: no `setseed` card, decks byte-identical. Two scope limits (issue #7709): the seed is issued once per deck, so `analysis_steps[]` steps share one advancing stream (a later step's noise can change at an unchanged seed when an earlier step is edited or reordered), and a `decks` request composes no `.control` block, so the option is ignored there — not refused — like every other corner-only `options.*`. See "How a per-unit seed reaches a transient-noise stream" above. |
| `options.initial_conditions` | array\<object\> | Issue #3881. Transient start states, same `[{match, values}]` rules as `options.nodeset`, rendered as file-scope `.ic v(node)=volts` cards plus `uic` on the `tran` command; echoed as `initial_conditions` on each affected corner report. Requires a single `tran` analysis; refused for `engine: "xyce"`; an off-host worker that does not echo the maps fails with `initial_conditions_unsupported_worker`. Unset or `[]`: no change. See "Transient start states" above. |
| `options.measurement_cases` | array\<string\> | Issue #5731. Case scopes for templated `measurements[]` entries: every `{case}` occurrence in a templated entry's `name`/`spice`/`expr` is substituted with each scope in turn, expanding it into one ordinary measurement per case, each result carrying a `case` provenance field. Non-empty, unique strings matching `[A-Za-z0-9_]+`; a placeholder in any other field, a case list with no templated entry, a placeholder with no case list, and templated entries combined with `analysis_steps[]` are all request errors (exit 1) naming the offending field. Resolved client-side before dispatch — the forwarded document carries only the expanded plain measurements, so a `remote`/`batch` runner needs no new capability. Unset: no change. See "Measurement templates over a case list" above. |
| `options.ngspice_init`   | array\<string\>   | Issue #2520. Lines materialized as a `.spiceinit` file inside each corner's own artifact directory (`cwd=` for that corner's `ngspice` invocation), most commonly `["set ngbehavior=hsa"]` to select a compatibility mode for vendor decks written in HSPICE style. Defaults to unset — no `.spiceinit` is written (no behavior change). `engine: "ngspice"` only; accepted-and-ignored for `"xyce"`. See "ngspice's working directory, and `.spiceinit` compatibility mode" above. |
| *(CLI-only)* `--plot <dir>` | string         | No request-document equivalent (like `trajectory --plot`) — writes one waveform SVG per non-sweep signal per corner to `<dir>`, forcing `options.waveforms`/`keep_artifacts` on for this run. See "Waveform plots" above. |
| `mismatch_sensitivity`   | object            | Optional (issue #10179). Deterministic per-instance mismatch slopes for one scalar `tran` measurement: `measurement` (a `measurements[].name`) and `probes[]` of `{instance, parameter: "delvto"\|"mulu0", step?}`. Each PVT point runs `1 + 2 × len(probes)` units with random variation off, and the report gains a top-level `mismatch_sensitivity` object with signed slopes, model-resolved sigmas and a per-point quadrature budget. gf180mcu, ngspice, local backends only. See "Deterministic per-instance mismatch slopes". |
| `expect_netlist_identity` | string           | Optional (issue #3074). The `environment.netlist_identity` stamp of the record this run is compared against. When present and different from the identity computed for this request, `klt sim` refuses before simulating (application error, exit 1) with a message naming both stamps. Absent or matching changes nothing. Also refused if the identity cannot be computed (see `netlist_identity_error`). |
| `netlist_source`         | string            | Optional caller-declared provenance of `netlist`: `"schematic"` (pre-layout, e.g. an S6 sizing netlist), `"extracted"` (post-layout, from `klt extract`), or `"gate-level"` (a netlist assembled from a structural post-synthesis/post-route netlist plus a timing library — event-driven primitives with Liberty-derived delays; issue #5638). Omit for unchanged behavior — the field is purely additive. An unrecognized value is an application error (exit 1). See "Post-layout verification" above. |
| `decks[]`                | array\<object\>   | Issue #2804. **Deck-list request**: declares pre-composed caller-owned ngspice decks to transport, instead of the corner matrix above. When present, `netlist`/`corners`/`analysis`/`measurements` and friends must be absent, and the report takes the deck shape (`mode: "decks"`). Per-unit fields (`id`, `deck`, `inputs`, `outputs`, `timeout_s`) and the preservation/isolation contract are documented in "Pre-composed decks" above. |

### Response

```json
{
  "schema_version": 4,
  "netlist": { "path": "testbench.spice", "scope": "repo" },
  "status": "pass",
  "corner_count": 8,
  "passed": 8,
  "failed": 0,
  "errored": 0,
  "inconclusive": 0,
  "diagnostic_counts": {
    "by_code": { "singular_matrix": 1 },
    "by_severity": { "warning": 1 },
    "corners_with_diagnostics": 1
  },
  "metrics": {
    "sim__corner__count": 8,
    "sim__corner__passed_count": 8,
    "sim__corner__failed_count": 0,
    "sim__corner__errored_count": 0,
    "sim__corner__inconclusive_count": 0
  },
  "environment": {
    "engine": "ngspice",
    "engine_version": "46",
    "ngspice_binary": "/usr/bin/ngspice",
    "models_lib": { "path": null, "scope": "external" },
    "models_lib_sha256": "3ccce27a...",
    "netlist_sha256": "71d273ab...",
    "netlist_sha256_scope": "staged",
    "netlist_closure": [
      { "path": "tb/top.spice", "scope": "repo", "sha256": "71d273ab..." },
      { "path": "tb/shared.spice", "scope": "repo", "sha256": "9c1e07f2..." },
      { "target": "$PDK_ROOT/models.spice", "sha256": null, "unhashed_reason": "env_var" }
    ],
    "netlist_source": "extracted",
    "monte_carlo": {
      "n": 300,
      "seed": 20260801,
      "vary": "mismatch",
      "family_mismatch": [
        { "family": "mosfet", "active": true, "note": "..." },
        { "family": "resistor", "active": false, "note": "..." }
      ]
    }
  },
  "provenance": {
    "klt_version": "0.4.2",
    "klayout_version": "0.30.10",
    "pdk": { "name": "sky130A", "source": "volare", "version": "<stamp>" },
    "deck": { "name": "corner.lib", "content_hash": "sha256:<hex>" },
    "input": { "content_hash": "sha256:<hex>", "role": "netlist" }
  },
  "measurements": [
    {
      "name": "vout",
      "unit": "V",
      "limits": { "min": 0.75, "max": 1.05 },
      "status": "pass",
      "worst_case": { "corner_id": "ss/1.620V/-40C", "value": 0.753488, "margin": 0.003488 }
    }
  ],
  "corners": [
    {
      "corner_id": "tt/1.620V/-40C",
      "process": "tt",
      "supply_v": { "vdd": 1.62 },
      "temperature_c": -40,
      "params": { "rload": 2000 },
      "status": "pass",
      "runtime_s": 0.082,
      "measurements": [
        { "name": "vout", "value": 0.81, "unit": "V", "status": "pass", "margin": 0.06 }
      ],
      "diagnostics": [],
      "artifacts": { "log": null, "raw": null, "waveform": null, "deck": null },
      "monte_carlo": null
    }
  ]
}
```

A sample corner (only present when the request declares `monte_carlo`)
carries a non-null `monte_carlo` block and a `/mc<sample_index>`-suffixed
`corner_id`:

```json
{
  "corner_id": "tt/1.620V/-40C/mc0",
  "process": "tt",
  "supply_v": { "vdd": 1.62 },
  "temperature_c": -40,
  "status": "pass",
  "runtime_s": 0.079,
  "measurements": [ /* ... */ ],
  "diagnostics": [],
  "artifacts": { "log": null, "raw": null, "waveform": null, "deck": null },
  "monte_carlo": {
    "sample_index": 0,
    "seed": 1732958821,
    "process_seed": 90210,
    "mismatch_seed": 552013
  }
}
```

#### Top-level fields

| Field           | Type            | Description                                                                                                   |
| --------------- | --------------- | --------------------------------------------------------------------------------------------------------------- |
| `schema_version`| integer         | Version of this command's JSON shape (`4` as of issue #9226, which moved the deck-list and command-list reports' `outdir` to the `{path, scope}` shape; `3`, issue #1274, extended issue #1261's path-normalization to `environment.models_lib`; per-command, per `docs/json-contract.md`).                 |
| `netlist`       | object          | `{path, scope}` — the resolved `netlist` path, normalised via `env_provenance.repo_relative_path` (issue #1261): `scope: "repo"` with a repo-relative `path` when it sits inside the invocation's repo, else `{"path": null, "scope": "external"}`. The absolute path is never echoed. |
| `status`        | string          | Aggregate: `"pass"`, `"pass_partial"`, `"fail"`, `"inconclusive"`, `"error"`, or `"not_checked"`. Precedence (issue #2109's common rollup rule, extended by issues #2492/#2493): `error` > `inconclusive` > `fail` > `not_checked` > `pass_partial` > `pass`. `pass_partial` is a real, exit-`0` result — every executed check passed — that also has a nonempty `coverage.skipped` (a typo'd `limits` key beside a recognised one, a corner with no requested measurements, …); it is never reported as the unconditional `pass`. `inconclusive` is reachable only when the request declares `options.fail_on_diagnostic` and a corner emitted a listed code, or declares `options.node_voltage_bounds`/`measurements[].plausible_range` and a measured value fell outside it — see "Grading a recovered diagnostic as inconclusive" and "Plausibility bounds" above. It is the same token/exit-code pair `klt lvs` already ships (`status: "inconclusive"`, exit `4`, issue #1370): `klt sim`'s CLI exit code is `4` here, same as `error`/`not_checked`, but the token stays distinct from `"error"` — `error` means the simulator broke, `inconclusive` means it produced numbers the run will not vouch for. See "`coverage`" below. |
| `corner_count`  | integer         | Number of entries in `corners` after expansion and `exclude` — always `== len(corners)`.                        |
| `passed`/`failed`/`errored` | integer | Corner counts by status.                                                                                  |
| `inconclusive`  | integer         | Issues #2492/#2493. Corners graded `"inconclusive"` because a selected diagnostic matched or a measurement was inconclusive. The marker in `diagnostic_counts.by_code` identifies the reason (`inconclusive`, `implausible_solution`, or `margin_ambiguous`). Always present. The counts satisfy `passed + failed + errored + inconclusive == corner_count`. A nonzero count makes the aggregate status `"inconclusive"` (exit 4) unless a corner errored. |
| `diagnostic_counts` | object      | Rollup of every `corners[].diagnostics[]` entry across the whole grid (issue #2491), counted regardless of each corner's final `status` — a `pass`ed corner with a recovered `severity: "warning"` diagnostic is still counted, as are the `inconclusive`/`implausible_solution` grading markers (issues #2492/#2493), which is how the two reasons for an `inconclusive` corner stay distinguishable. `{by_code: {<code>: N, ...}, by_severity: {<severity>: N, ...}, corners_with_diagnostics: N}`. Always present; `by_code`/`by_severity` are `{}` and `corners_with_diagnostics` is `0` for a diagnostic-free grid, never omitted. See "Failure classification" above for the `code`/`severity` vocabulary. |
| `metrics`       | object          | Declared-namespace re-keying of `corner_count`/`passed`/`failed`/`errored`/`inconclusive` (issues #1849, #2492). See below. |
| `coverage`      | object          | What this `status` was actually graded over (issue #1996) — always present, purely additive. See "`coverage`" below. |
| `environment`   | object          | Reproducibility block: engine name/version, `engine_host` (issue #3110 — `"local"` or `"worker"`; for off-host runs `ngspice_binary` and `engine_build` are the worker's observed path and build or `null`, and the submitter's build probe is `client_engine_build` (issue #5566; its binary path is not recorded, issue #9187); see "Which machine ran it" above), `ngspice_binary` (issue #2423 — the absolute path of the `ngspice` executable that produced this sweep's corners, as resolved from `options.ngspice_binary` / `$KLT_NGSPICE_BINARY` / `ngspice` on `$PATH`; always present-but-nullable, `null` for `engine: "xyce"` — see "Which ngspice binary is run" above), `models_lib` (the resolved model library as `{path, scope}`, issue #1274 — `{"path": null, "scope": "external"}` for the usual out-of-repo PDK, `"absent"` when nothing made one necessary — either no process axis at all, or a `corners.process` bundle whose every section named its own `lib` (issue #2522); never an absolute path) + its SHA-256, netlist SHA-256 plus `netlist_sha256_scope` (issue #5569 — `"staged"` when the digest was captured before this run dispatched any work, `"client-at-collection"` for `--attach` or a collection-only batch `--resume`; see "Netlist digest scope" below), and (for a single batch job or a collection-only run with a resolved closure) `netlist_closure_scope` (issue #8400 — how the client established the include closure for that run; see "Netlist digest scope" below), and (when the request declares them) `osdi_preload` (issue #2513 — one `{name, path, scope, sha256}` per preloaded `.osdi`, in load order; see "OSDI (Verilog-A) model preload" above), `corner_section_libs` (issue #2522 — one `{name, path, scope, sha256}` per distinct per-section corner library a `corners.process` bundle named, in first-appearance order; see "Per-section corner libraries" above), `staged_model_inputs` (issue #2668 — only when `options.stage_model_inputs` staged model files for an off-host backend: one `{name, field, kind, sha256, source_sha256, rewritten[, transform]}` per file the worker received; `pdk_revision_asserted` (issue #5325 — `{value, scope: "caller-asserted"}`, only with `options.pdk_revision`), plus `pdk_revision_comparison` (issue #5593 — the advisory result of checking that value against each worker-observed stamp on the `batch` backend: `{status, worker_stamp}` with `match`/`mismatch`/`not_comparable` semantics, per-`fleet[]` under sharding; never fails the run); `models_lib_sha256_scope` (`"client"` off-host, `"local"` otherwise) qualifies `models_lib_sha256`; see "Staging the request's model inputs" above), `netlist_source`/`monte_carlo` (`{n, seed, vary}` echoed from the request, plus `seed_scope`/`seed_mode`/`quantiles`/`k_sigma`/`mismatch_scale` (with `mismatch_param` for a switch family, or `mismatch_params` — name -> value written — for a scanned one, issue #5486) when declared, `family_mismatch` when `vary` includes `"mismatch"`, and `unseeded_sources`/`unseeded_sources_note`/`unseeded_sources_not_scanned` when the netlist declares `trnoise`/`trrandom` sources the seed does not govern (issue #2963) — see "Monte Carlo sampling" above), `transient_noise` (`{engine, sources[{name, kind}], intrinsic_device_noise, intrinsic_resistor_noise, reproducibility_note}` (issue #5772 — the note states, per kind found, what is and is not replayable; present on every qualifying run, with or without a `monte_carlo` block) plus `seed` (issue #5772 — the effective `options.transient_noise_seed`, echoed when declared) and `sources_not_scanned` when part of the include closure was unscannable, only when an ngspice transient's netlist declares `trnoise`/`trrandom` sources, issue #2985 — see "Transient noise coverage" above), `device_multiplier` (issues #5779/#6684 — the device-multiplier lint's `findings` for instance cards of the netlist and its scanned `.include` closure (warning-only, never a failing exit; a closure-file finding carries `file`), plus `note` when the netlist's own instances name a subcircuit absent from the scanned closure and `unevaluated` for their non-numeric `m=`/`mult=` values, and `not_scanned` when part of the closure was unscannable; only when there is something to disclose — see "Device multiplier warnings" above), `budget` (when `options.wall_clock_budget_s` was declared), `orphaned: true` (only when the always-on parent-death check actually fired), and `resume` (when `options.resume` was requested — `resume.checkpoint_path` is the same `{path, scope}` shape as `netlist`, issue #1261) — see "Wall-clock budget, orphan safety, and resume" above. Also carries `timeout_preflight_warning` (string, issue #1686) when the coarse pre-grid `options.timeout_s` sanity check has something to say about a `tran` analysis's declared step/window — advisory only, never blocks the sweep, and absent for the common case — and `fail_fast_probe` (object, issue #1694) when `options.fail_fast_probe`/`--fail-fast-probe` opted in and the calibration probe ran and came back conclusive (present whether or not it aborted the grid); see "Timeout-budget preflight" above for both fields' shapes. |
| `provenance`    | object          | Shared reproducibility block (`klt_version`, `klayout_version`, `pdk`, `deck`, `input`) defined once in [`docs/json-contract.md`](../json-contract.md). `pdk` is best-effort from `models.pdk` (else `null`), and carries the additional `ambiguous_sources` key when the resolved variant was installed more than once on this host (issue #2564 — see "Model library resolution" above); `deck` pins the resolved model library (`name` = its filename, `content_hash` = `sha256:` digest) when a process axis resolved one, else `null`. `input` (issue #2039) pins the netlist under test — `{content_hash, role: "netlist"}` — always present, deliberately duplicating `environment.netlist_sha256` (equal by construction since issue #5569: both cite the same pre-dispatch capture, so a mid-run file edit cannot make them disagree) so `klt signoff --manifest`'s generic `provenance.input.content_hash` staleness gate and role-scoped cross-check can see a `klt sim` report the same way it already sees `klt lvs` (issue #1969 precedent); the `netlist` role means signoff never compares it against a `layout`-role hash from a `drc`/`lvs` report in the same bundle — but `klt lvs`'s pre-extracted (`layout.netlist`) request shape, `klt place-and-route`, and `klt sta`'s `verilog` request are *also* `netlist`-role (see [`docs/json-contract.md`](../json-contract.md)'s `role` table), so a bundle pairing `klt sim` with one of those **is** compared, and is refused unless both pin the same netlist file. That is the intended binding for a post-layout simulation of an extracted netlist; a schematic-level `klt sim` (this verb's usual mode) should not be bundled with a `netlist`-role `lvs`/`place-and-route`/`sta` citation of a different design stage. Complements the sim-specific `environment` block, which hashes the same library alongside the netlist. |
| `measurements`  | array\<object\> | The optional grid-statistic entry carries `statistic: "probit_sigma"` and has no per-draw observation (see “Noise sigma from binary decisions at two stimuli”). For sampled measurements, the rollup across corners carries `name`, `unit`, `limits`, aggregate `status` (`"pass"`/`"fail"`/`"error"`, plus `"absent"` when an `optional` measurement had no value at every corner — issue #2925 — and `"inconclusive"` when one of the contributing corners was graded so, or when this measurement's own value fell outside its plausibility bound — issues #2492/#2493, precedence `error > inconclusive > fail > pass`), and `worst_case` (the worst corner and its margin; still scanned over every corner, distrusted ones included, so an inconclusive rollup stays debuggable). **For a measurement with no `limits`, `worst_case` is not an extreme** (every margin is `null`, so it names the first non-absent corner); use `min`/`max`. Additive (issue #5221): every entry carries `min` and `max`, each `{corner_id, value}` over the corners with a **finite** numeric value (absent/errored corners skipped, as are booleans, NaN and +/-infinity -- issue #5580; ties resolve to the first corner in expansion order), or `null` when no corner has one. `klt sim-merge` output carries them too (shared rollup). Additive/optional (issue #2482): the same `step`/`derived_from` provenance fields as the per-corner entries, for an `analysis_steps[]` request. Additive/optional (issue #2493): also carries `plausible_range` when this measurement declared (or inherited from `options.node_voltage_bounds`) one. Additive/optional (issue #5731): the same `case` provenance field as the per-corner entries, for a measurement expanded from a `{case}` template (`options.measurement_cases`). Additive/optional (issue #7184): an entry declared with `derive` is reduced across corners, carries a `derive` block (`{from, axis, reduce, group_by, reference?, divisor?, expected_axis_values, groups[]}`), and its `worst_case.corner_id` repeats the binding group's `group_id` — see "Cross-corner derived measurement" above. A measurement that ran under `monte_carlo` additionally carries a `monte_carlo` statistics block (`{n, errored, inconclusive, mean, stddev, min, max, quantiles, sigma_window, by_corner}`) — see "Monte Carlo statistics" above. Additive/optional (issue #1723): only present when `--plot` was used, each entry also carries `plot` — the SVG path for that measurement's own signal at its `worst_case` corner, or `null` if no rendered plot matches. See "Waveform plots" above. |
| `corners`       | array\<object\> | One entry per expanded corner, always `corner_count` entries, in the deterministic expansion order.             |
| `mismatch_sensitivity` | object    | Additive/optional (issue #10179): only present when the request carries `mismatch_sensitivity` — per probe the instance, input, step, units and model-resolved sigma; per PVT point the nominal reading, each signed central-difference slope with its contribution, and the quadrature `sigma_total` (`null`, with `complete: false`, when a requested term is missing). See "Deterministic per-instance mismatch slopes". |
| `plots`         | array\<object\> | Additive/optional (issue #1723): only present when `--plot` was used — every SVG actually written, as `{corner_id, signal, path}`, in corner/signal order. See "Waveform plots" above. |

#### `metrics` object

Introduced by issue #1849, adopting `klayout_tools.metrics`'s declared
metric namespace registry (issue #247 — see
[`../design/metric-namespace.md`](../design/metric-namespace.md) and
[`../json-contract.md`](../json-contract.md)'s "Declared metric namespace"
section) into `klt sim`'s own top-level payload, following `klt drc`'s own
adoption (issue #1847). **Purely additive**: a re-keying of
`corner_count`/`passed`/`failed`/`errored` (plus `inconclusive`, issue
#2492) under their declared,
METRICS2.1-style hierarchical names — it never replaces or changes those
fields, which stay exactly as documented above. Always present.

| Key                            | Source field   | Description                                                                                                    |
| ------------------------------- | -------------- | ------------------------------------------------------------------------------------------------------------------ |
| `sim__corner__count`            | `corner_count` | Total number of corners in the sweep; `aggregator: "sum"`, no declared quality polarity in the registry.       |
| `sim__corner__passed_count`     | `passed`       | Number of corners that passed; `aggregator: "sum"`, `higher_is_better: true` in the registry.                  |
| `sim__corner__failed_count`     | `failed`       | Number of corners that failed; `aggregator: "sum"`, `higher_is_better: false`, `critical: true` in the registry. |
| `sim__corner__errored_count`    | `errored`      | Number of corners that errored; `aggregator: "sum"`, `higher_is_better: false`, `critical: true` in the registry. |
| `sim__corner__inconclusive_count` | `inconclusive` | Issue #2492. Number of corners graded inconclusive by `options.fail_on_diagnostic`; `aggregator: "sum"`, `higher_is_better: false`, `critical: true` in the registry — for the same reason `errored` is critical: no trustworthy result exists for those corners. Always `0` for a request that does not opt in, so an existing `klt signoff` bundle is unaffected. |

**`measurements[].name` stays permanently out of scope for this registry.**
Each measurement's `name` (e.g. `"vout"`, `"gain_db"`) is defined by the
*caller's own request spec* above, not by `klt` — `klt` has no way to
declare ahead of time what a caller will choose to measure, so there is no
`measurements__*`-style declared name for an individual measurement's value
or status. A future corner-qualified convention for declaring the *shape*
of a caller-supplied measurement (e.g. METRICS2.1's
`timing__setup__ws__corner:ss`-style corner qualifier) remains an open
design question for a future issue, not resolved here — only the four fixed
corner-sweep rollup fields above are declared.

#### `corners[]` entries

| Field            | Type             | Description                                                                                                                   |
| ---------------- | ---------------- | ----------------------------------------------------------------------------------------------------------------------------- |
| `corner_id`      | string           | `<process>/<supply>V/<temp>C` (e.g. `ss/1.620V/125C`); `<process>` is `"default"` and `<supply>` is `"novdd"` when that axis is absent from the request. Multiple supply rails join as `key=value` pairs. A Monte Carlo sample appends `/mc<sample_index>` (e.g. `ss/1.620V/125C/mc7`). |
| `process`        | string \| null   | Process-corner section used, or `null` when the request declares no process axis.                                              |
| `supply_v`       | object           | Supply values for this corner, keyed by voltage-source name (`{}` when the request declares no supply axis).                   |
| `temperature_c`  | number           | Temperature for this corner.                                                                                                  |
| `status`         | string           | `"pass"`, `"fail"`, `"error"`, or `"inconclusive"` (issues #2492/#2493 — only reachable when the request declares `options.fail_on_diagnostic` or a plausibility bound; see "Grading a recovered diagnostic as inconclusive" and "Plausibility bounds" above). Precedence `error > inconclusive > fail > pass`. |
| `runtime_s`      | number           | Engine wall-clock time for this corner (or time-to-timeout, on a killed run).                                                  |
| `engine_exit_code` | integer \| null | Additive (issue #2848): the simulator process's exit code (`0` or nonzero). `null` when the engine was killed by a signal, when the harness's own `timeout` ended it, when it never launched, and for corners that never ran (`budget_exceeded`, `orphaned`, `lost_shard`, …). A nonzero exit alone does not change `status`. Rides in `report.json` unchanged on `--backend batch`/`remote`. |
| `noise_representation` | string | Additive (issue #3006), `noise` corners only: `"power"` when the rawfile's integrated-noise plot is squared (`Integrated Noise - V^2 or A^2`, `voltage^2` variables — ngspice `sqrnoise` set), else `"amplitude"`. Omitted for other analyses and when no rawfile was parsed (needs `options.waveforms`/`keep_artifacts`). No `schema_version` bump. |
| `engine_killed_by_signal` | string \| null | Additive (issue #2848): the signal name (e.g. `"SIGKILL"`) when the engine process was killed by a signal the harness did not send; such a corner also carries an `engine_killed` error diagnostic. `null` otherwise, including on a harness `timeout`. |
| `memory_kill`    | object           | Additive/optional (issue #8357): present only when `engine_killed_by_signal` is `"SIGKILL"` and a basis applied. Every record includes `basis`, `workers` and `host_memory_bytes`. Either basis includes `mem_per_worker_mb` when the request declares `options.mem_per_worker_mb`. Only `kernel_oom_counter` includes `oom_kill_delta`, the observed increase in the host cgroup's `oom_kill` count. The `declared_footprint_exceeds_host` basis records a probable memory kill when `workers x mem_per_worker_mb` exceeds `host_memory_bytes`. `workers` is the pool width (`environment.max_workers`); `host_memory_bytes` is `MemAvailable` (fallback `MemTotal`) as read when the pool was bound, `null` when unreadable. Neither basis names a victim unit or an RSS. See "Memory-kill classification" under "Execution backends". |
| `measurements[]` | array\<object\>  | `name`, `value` (number, or `null` when unextractable), `unit`, `status` (`"pass"`/`"fail"`/`"error"`, plus `"absent"` for an `optional` measurement with no value — issue #2925, `value`/`margin` `null`, info diagnostic `measurement_absent` — and `"inconclusive"` when this value fell outside its declared plausibility bound — issue #2493), `margin` (`null` on that `"inconclusive"` path — `limits` never ran). An `options.fail_on_diagnostic` disqualification (issue #2492) leaves each measurement's own `status` alone — it applies to the whole corner — so a `pass` measurement inside an `inconclusive` corner is expected, and is exactly what the corner's marker diagnostic explains. Additive/optional (issue #2482, `analysis_steps[]` requests only): a step-scoped entry also carries `step` (its source step's name; its `name` is `<step>.<measurement>`), and any entry computed from other results carries `derived_from` (the `name`s of its inputs, in first-reference order). Absent for every scalar-`analysis` request. Additive/optional (issue #5731): a measurement expanded from a `{case}` template (`options.measurement_cases`) carries `case` (its scope string) on every result entry; absent for every request that declares neither the option nor a placeholder. Additive/optional (issue #2868): an entry declared with `crossings` carries `value` = the crossing count and a `crossings` object `{times, edges, truncated}` (see "Threshold-crossing time series" above); absent on every other entry and when no series was extracted. Additive/optional (issue #2947): an entry declared with `cycle_mean` carries `value` = the cycle-aligned mean and a `cycle_mean` object `{t_start, t_end, cycles_used}` (see "Cycle-aligned mean" above); absent on every other entry and when no mean was computed. Additive/optional (issue #3033): an entry declared with `energy` carries `value` = the net energy (J) and an `energy` object `{net, gross, recovered, charge, from, to}` (see "Source energy over a transient window" above); absent on every other entry and when nothing was extracted. |
| `steps`          | array\<object\>  | Additive/optional (issue #2482): present only on a corner of an `analysis_steps[]` request that was dispatched to the engine — one `{name, kind, status}` per declared step, in declaration order, `status` `"ok"` when that step's analysis produced its own plot and `"error"` otherwise (it failed, or the run was killed before reaching it). Absent for scalar-`analysis` requests and for corners that never started (`budget_exceeded`, `orphaned`, …). |
| `diagnostics`    | array\<object\>  | `{ "severity": "error"\|"warning"\|"info", "code": "...", "message": "..." }` — see the classification table above. `"warning"` occurs for a recovered `singular_matrix`/`nonconvergence` (does not affect `status`) and for the two grading markers, `inconclusive` and `implausible_solution` (issues #2492/#2493) — neither marker *causes* the status by itself; each records which of the two reasons graded this corner `inconclusive`. `waveform_too_large` (issue #3211) and `noise_mechanism_incomplete` (issue #5553) are also always warnings. `dc_homotopy_recovery` records a completed DC stepping method at `"info"` severity. A few codes carry additional code-specific fields beside these three (additive, no `schema_version` bump): `timeout_budget_unreachable`'s `reached_s`/`fraction`, `timestep_too_small`'s `time_s`/`timestep_s`/`node` (issue #2918). Empty for a clean run. |
| `artifacts`      | object           | `{"log": ..., "raw": ..., "waveform": ..., "deck": ...}`, each an absolute path or `null`. All `null` unless `options.keep_artifacts` is true; `raw`/`waveform` additionally require `options.waveforms`. `deck` is the exact per-corner ngspice deck synthesized for this corner (`.lib`/`.temp`/`alter` lines included) -- the file ngspice actually consumed, not a hash of the unexpanded source netlist (see `environment.netlist_sha256` for that). Raw log text is **never** inlined into the JSON. Additive/optional (issue #5622): `raw_bytes` (integer, the rawfile's size in bytes) is present only when a rawfile was kept. Additive/optional (issue #1723): also carries `plots` (array of `{signal, path}`) when `--plot` was used and this corner's waveform rendered at least one signal. Additive/optional (issue #7866): `waveform_spectrum` (path to `waveform_spectrum.raw.json`, the per-frequency `Noise Spectral Density Curves` plot) on a `noise` corner whose rawfile was kept (`options.waveforms` + `options.keep_artifacts`); `null` when it was not produced, absent for every other corner -- see "Noise spectrum: `artifacts.waveform_spectrum`". |
| `monte_carlo`    | object \| null   | `null` unless this corner is a Monte Carlo sample, else `{sample_index, seed, process_seed, mismatch_seed}` (plus `seed_scope`/`seed_mode`/`mismatch_scale` when the request declared them) — this sample's index and its derived seed components (`seed` is the combined value written as `.options seed=` in the generated deck). See "Monte Carlo sampling" above for the seed contract and the scope of the negative control (it does not cover decks that draw mismatch from ngspice's own RNG). |

### `coverage`

The [common v1 coverage contract](../coverage-contract.md) reports actual
corner/measurement work alongside the existing `corners_simulated`,
`measurements_declared`, `measurements_with_limits` and
`unrecognized_limit_keys` fields. `corners_simulated == corner_count` includes
errored attempts. A declared `probit_sigma` adds one to both measurement
counters and contributes one grid-wide bound. Coverage lists an evaluated bound in
`checked` and an undefined fit in `skipped` as `undefined_grid_statistic`.
Other checked work includes applied per-corner bounds and deliberate observations.

Each corner contributes to exactly one of `passed`, `failed`, `errored` and
`inconclusive`. Their sum equals `corner_count` even when a population bound
changes the report verdict. An inconclusive simulation uses exit 4, following
the `klt lvs` convention for results that cannot establish a verdict. See the
[JSON contract](../json-contract.md).

An empty corner matrix (`empty_corner_matrix`), no requested measurements,
unavailable measurement values, null bounds, and unrecognized limit keys
are explicit skips. Only `min` and `max` are applied. A typo such as
`{"maximum": 1.8}` cannot count as an applied bound. Partial valid bounds
and skipped bounds remain distinguishable by identity.

`klt signoff` does not count an envelope with `measurements_declared > 0` and
`measurements_with_limits == 0` as passing corner-verification evidence
(reason `no_limits_checked`, issue #3769); the `klt sim` status and
`coverage` are unchanged.

A deliberate no-limit characterization counts a produced measurement as
checked and its omitted limit as inapplicable. A launched corner alone does
not count. With no failure/error, `klt sim` derives the top-level `status`
from [the common rollup rule](../coverage-contract.md#the-common-rollup-rule-version-2109)
(`coverage_rollup()`/`rollup_status()`, issue #2109) applied to this
`coverage` block: zero actual checks yields `status: "not_checked"` and
exit 4; successful checks alongside a nonempty `skipped` list — an
unrecognized `limits` key beside a recognised one on the same
measurement, an empty corner matrix, a corner with no requested
measurements, an unavailable measurement value, or a `null` bound — yields
`status: "pass_partial"` and exit 0, never the unconditional `pass`; only
known, nonempty checked work with nothing skipped earns `status: "pass"`.
Real corner errors and failed bounds (including Monte Carlo sigma windows)
retain precedence over coverage and their existing exit codes. `klt signoff`
refuses zero/unknown/malformed common coverage and never reads a
`pass_partial` run as fully qualifying evidence (`partial_coverage`); see
[`coverage-contract.md`](../coverage-contract.md)'s "Signoff qualification"
section.

### Semantics and guarantees

Carried over from the spike's proposed contract (see the spike document for
the full reasoning):

- **`fail`, `error`, and `inconclusive` are always different.** `error`
  means no trustworthy number exists (nonconvergence, singular matrix,
  timeout, netlist error, an unextractable measurement); `fail` means the
  simulator produced a trustworthy number and the design missed a limit;
  `inconclusive` (issues #2492/#2493) means the simulator produced a number
  the run will not vouch for — either its solve emitted a diagnostic code the
  request listed in `options.fail_on_diagnostic`, or a measurement fell outside a
  plausibility bound or had an ambiguous AC margin — and so is not known to be trustworthy enough
  to say either. See "Grading a recovered diagnostic as inconclusive" and
  "Plausibility bounds" above, and "One status, two reasons" for why both
  reasons share the one token.
- **Aggregate precedence: `error` > `inconclusive` > `fail` > `pass`**, at
  both the corner level (any `error`-severity diagnostic forces `error`,
  regardless of measurement outcomes) and the response level (any errored
  corner makes the whole run `error`). A selected diagnostic or an inconclusive
  measurement can make a corner `inconclusive`. The three grading markers
  in the failure-classification table identify the reason. A
  declared Monte Carlo sigma window that falls outside the limits is the one
  way the response can be `fail` with every *corner* passing — it is a
  statement about the sampled population, not about any single run (see
  "Monte Carlo statistics" above). It never overrides `error` or
  `inconclusive`.
- **Deterministic expansion and ordering** — `corners` is the full cross
  product of the declared axes minus `exclude`, in axis-declaration order
  (process outermost, temperature innermost), so output is byte-stable
  across runs given the same request and the same ngspice version (`
  runtime_s` and `engine_version` are the only fields that legitimately vary
  run-to-run/machine-to-machine).
- **`margin` sign convention** — signed distance to the nearest violated or
  nearest binding limit, in the measurement's units: positive is headroom,
  negative is violation. `null` when `value` is `null`.
- **A missing measurement is an error, not a pass.** If a `.meas` yields no
  value, that corner is `"error"` with a `"measurement"` diagnostic, and the
  measurement's `value` is `null`.
- **Every corner is reported** — `corners.length == corner_count` always,
  including errored corners (with their diagnostics).
- **`errored == corner_count` means zero measurements, not `corner_count`
  rows of evidence.** `passed`/`failed` corners are the ones that actually
  produced a trustworthy result; `errored` corners (timeout, nonconvergence,
  a never-dispatched `budget_exceeded`/`orphaned` corner, …) and
  `inconclusive` ones (issue #2492 — a number the caller declared
  untrustworthy) did not (issue
  [#1686](https://github.com/2AMLogic/klayout-tools/issues/1686)). A
  response where every corner errored — the exact shape an unmeetable
  `options.timeout_s` budget produces — is a record with **no** measurement
  data in it; a downstream reader (human or agent) should treat it as "the
  sweep produced no evidence", never mistake its `corner_count` for a count
  of usable rows.
- **Reproducibility is in-band** — `environment` hashes the netlist and
  resolved model library so a stored result can be checked against the
  inputs that produced it; a `monte_carlo` request additionally makes the
  derived per-sample seed integers themselves reproducible from
  `monte_carlo.seed` alone — the draws ngspice makes from them are only
  reproducible on the same engine build (see "Seed contract." under "Monte
  Carlo sampling" above).

## Output-directory ownership

**Output-directory ownership (issue #2770).** A `klt sim` run that writes
persistent artifacts -- `options.keep_artifacts`, `--resume` (the
checkpoint), `--plot` (the plot directory, also owned), or the
`remote`/`batch` backends that collect results locally -- owns `--outdir`
(default `.klt/sim/` next to the request) for the whole run. A second
cooperating run on the same directory (any relative or symlink alias of it)
-- or on an ancestor or descendant of it -- fails immediately with error
code `outdir_locked`: exit `1`, empty stdout, the standard error envelope on
stderr, and nothing under the directory modified. A run that uses only
temporary directories writes nothing there and takes no lock;
sharded/parallel workers inside one run share the run's ownership. A killed
or crashed run releases ownership automatically; a leftover owner record
never blocks the next run. `outdir_lock_unavailable` (same exit/streams)
means locking itself is not possible here. An `--outdir` that exists but is
not a directory -- a regular file, or a symlink whose target is missing --
is refused for a deck-list or command-list request the same way (exit `1`,
empty stdout, the error envelope naming the path, the path left untouched); a
fresh path, or a symlink to an existing directory, is accepted (issue #9320).
Full policy, library exceptions and platform scope:
[json-contract.md](../json-contract.md) "Output-directory ownership".

## Exit codes

| Code | Meaning                                                                    |
| ---- | ---------------------------------------------------------------------------- |
| `0`  | Checked at least one measurement/bound and no corner or rollup failed. Aggregate `status` is `"pass"` (nothing requested was skipped) or `"pass_partial"` (issue #2109 — every executed check passed, but `coverage.skipped` is nonempty). For a **deck-list request** ("Pre-composed decks" above): every unit ran to completion with engine exit 0.                                                         |
| `1`  | Failed to run at all — bad/malformed request, unresolvable netlist or model library, unsupported engine, unknown backend. |
| `2`  | Usage error (missing argument, bad `--format` value) — from argparse.        |
| `3`  | Ran successfully; at least one measurement failed a limit (aggregate `status: "fail"`), every corner produced a usable result. Includes a declared Monte Carlo `mean ± k*sigma` window falling outside the limits, even when every individual sample passed. Cannot arise for a deck-list request (no graded measurements). |
| `4`  | No actual measurement/bound was checked (`status: "not_checked"`), at least one corner errored (aggregate `status: "error"`), or at least one corner was graded `"inconclusive"` (aggregate `status: "inconclusive"` — `options.fail_on_diagnostic` named a code the solve emitted, issue #2492, or a measured value fell outside a declared `options.node_voltage_bounds`/`measurements[].plausible_range`, issue #2493; see "Grading a recovered diagnostic as inconclusive" and "Plausibility bounds" above) — the sweep is incomplete or untrustworthy. Also covers a corner that never ran because `options.wall_clock_budget_s` was exceeded, the launching process exited, or `options.fail_fast_probe` aborted the grid (`budget_exceeded`/`orphaned`/`timeout_budget_unreachable` diagnostics) — those corners are `"error"` too, not silently omitted; see "Wall-clock budget, orphan safety, and resume" and "Timeout-budget preflight" above. For a **deck-list request**: at least one unit errored or timed out — per-unit exit codes, streams, and missing-output lists say which and why. |

Under `--op-lint` the same four codes keep the same *meanings* against that
mode's own verdict: `0` ran with no `error`-severity finding (a
warnings-only run still exits `0`), `3` at least one `error`-severity
finding, `4` the operating point itself produced no trustworthy result. See
"Operating-point lint" above.

This resolves the open question the spike flagged (a pass/fail/error
trichotomy doesn't fit `klt drc`'s two-way clean/violations split): rather
than reusing `drc`'s `3` for a different meaning, `sim` takes `3` for its
closest analogue (a clean run with findings) and adds `4` for the outcome
`drc` doesn't have — a broken/incomplete run that isn't a usage error. `0`/`1`/`2`
mean the same thing as every other `klt` verb.

**Gate on `status`, not the exit code.** These codes are additive — a
future release may add a new one above `4` — and the exit code is only a
shortcut derived from the payload's own `status` field, which is
authoritative. See [`docs/json-contract.md`](../json-contract.md#exit-codes)'s
"Exit codes" section.

On error (exit `1`), a concise message is written to **stderr** and nothing is
written to stdout — no Python traceback, ever.

- `--format text` (default): a plain-text line prefixed `klt sim:`.
- `--format json`: the documented JSON error envelope (see
  [`docs/json-contract.md`](../json-contract.md)):

  ```json
  { "schema_version": 1, "error": { "command": "sim", "message": "netlist not found: /abs/path/testbench.spice" } }
  ```

## Worked example

See `examples/sim/`: `generate.py` writes `testbench.spice` (a resistor
divider — no real PDK dependency, see the module's docstring for why),
`corner.lib` (a synthetic two-corner `tt`/`ss` library), and `request.json`
(a 2×2×2 process/supply/temperature matrix with one `.meas`-backed
measurement). Unlike `examples/drc/`, there is no committed golden JSON
output — `runtime_s`/`engine_version` make a byte-exact fixture flaky by
construction (see
[`../design/numeric-fixture-comparison-convention.md`](../design/numeric-fixture-comparison-convention.md)
for the repo-wide convention this follows: declare which regions of a
numeric fixture are byte-exact vs. tolerance-compared, never a blanket
comparison style for the whole artifact) — but running

```
klt sim examples/sim/request.json --format json
```

reproduces the illustrative response above (deterministic `vout` values,
since the fixture's resistor divider has no engine-version-dependent
behavior).

`request-monte-carlo.json` is the Monte Carlo variant: one `tt` corner
sampled `n=20` times against `testbench-mc.spice`, whose `R1` is drawn from
`agauss(1, 0.05, 1)` — seeded by the `.options seed=` card `klt sim` writes,
the same mechanism a mismatch-aware PDK model library's own `AGAUSS`/`GAUSS`
device parameters go through, so the sample→statistics path is exercised end
to end with no PDK dependency. It declares `quantiles: [5, 50, 95]` and
`k_sigma: 3`, so

```
klt sim examples/sim/request-monte-carlo.json --format json
```

emits 20 sample corners plus the `measurements[].monte_carlo` block
documented above (mean ≈ 0.905 V, sigma ≈ 0.020 V, a `mean ± 3*sigma` window
of roughly `[0.844, 0.967]` — comfortably inside the measurement's
`[0.75, 1.05]` limits, so `sigma_window.status` is `"pass"`).

`examples/sim-remote/` is the backend-comparison companion to this example:
a real sky130 workload (31-stage ring oscillator, minutes of ngspice per
corner) run as the same 5-corner matrix on `local` and on `remote`, with
both reference reports committed — see
[the "Remote backend" section above](#remote-backend) and
[`examples/sim-remote/README.md`](../../examples/sim-remote/README.md).

### `environment.netlist_closure` (issue #2799)

`environment.netlist_sha256` digests only the top-level `netlist`. Additively,
`environment.netlist_closure` lists the resolved `.include`/`.inc` closure --
the netlist first, then each include in resolution order -- using the same
resolver the `remote`/`batch` backends stage with (issue #2485), so local and
off-host reports of one request describe the same set. A resolved file is
`{"path", "scope", "sha256"}` (`path`/`scope` as in `models_lib`; `sha256` is
of the file's on-disk bytes). A directive left to the executing host is
`{"target", "sha256": null, "unhashed_reason"}` with reason `env_var` or
`pdk_root`. If the closure cannot be resolved (e.g. a missing include),
`environment.netlist_closure_error` carries the message instead and the report
is otherwise unchanged.

A `scope: "repo"` path is relative to the checkout containing the request
file -- the nearest `.git` ancestor of the request -- and each entry is
decided on its own: a file the repository excludes (`git check-ignore`)
reports `{"path": null, "scope": "external", "sha256": ...}`, while a tracked
or un-ignored one keeps `scope: "repo"` (issues #9454, #9460). From a
`.git`-less copy of a checkout staged under an unrelated repository -- a
sandbox at `<repo>/loom-nt/<id>/<run>/baseline/` -- every entry of the copy is
excluded, so none carries the sandbox prefix (it would name nothing in the
checkout the report is committed into). From a request in an ignored scratch
directory, `scratch/top.spice` is `external` while a committed
`design/dut.spice` it `.include`s stays `{"path": "design/dut.spice",
"scope": "repo"}`. The `sha256` pins each file's identity either way. The
top-level `netlist` is decided the same way. See `docs/json-contract.md`,
"Which checkout is 'the checkout containing the request file'".

Like `netlist_sha256` itself, the closure (and each entry's `sha256`) is
captured once, before the run dispatches any work (issue #5569 -- see "Netlist
digest scope" below). The entries describe the files at that moment even when
one changes on disk before the report is assembled. `netlist_closure_scope`
below says whether that moment is also the one the job was staged at.

### `environment.netlist_sha256_scope` (issue #5569)

`environment.netlist_sha256` is the digest a consumer cites to bind a recorded
result to the circuit that produced it, so it is captured once -- before the
run dispatches any corner -- and the report cites that capture, never a
re-read of the file at report-assembly time. Without this, a netlist edited
between submission and collection (a window of minutes to hours on `batch`)
would silently change what the report claims to have pinned.

`netlist_sha256_scope` (always present) says which moment the digest
describes:

- `"staged"` -- the digest was captured before dispatch. This covers local
  and remote runs, batch submit-and-collect runs, and batch resumes that
  submit or launch any job.
- `"client-at-collection"` -- the digest describes the file the client found
  when resolving a request for an earlier submission. This covers `--attach`
  and a batch `--resume` that re-attaches to existing work without submitting
  or launching any job. The original staging happened in another process.

`provenance.input.content_hash` is the same digest (`sha256:`-prefixed) --
equal by construction, including for a mid-run edit, so `klt signoff
--manifest`'s staleness gate and the environment block can never disagree
inside the drift window.

### `environment.netlist_closure_scope` (issue #8400)

`netlist_sha256` covers the top deck only, so a receipt that keyed just that
digest let a nested `.include` change between `--submit-only` and `--attach`
unnoticed: the collected job had run the *submitted* bytes, the report
presented them against the *edited* closure, and a divider that now failed
still read as a pass. The single-job receipt and the collected report now both
pin the closure:

- **The receipt records the closure.** Both unsharded corner-job receipts --
  the blocking submit's and `--submit-only`'s -- carry `netlist_closure`: the
  shared resume key ([#8395](https://github.com/2AMLogic/klayout-tools/issues/8395))
  over the submitted inputs, as an ordered list of `{"sha256"}` entries, one
  per included file in resolution order, top deck excluded (`[]` for a deck
  without includes). An include this host cannot read (a `$PDK_ROOT/...`
  target, a missing file) is keyed so it matches no later run. Each single-job
  upload uses the bytes captured for its receipt, including verbatim leaf files.
  Receipts written before this issue have no such field and verify nothing.
- **`--attach <job_id>` checks it first.** A matching receipt whose
  `netlist_closure` differs from the closure of the files on disk now refuses
  with `error.code: "resume_fingerprint_mismatch"` (exit `1`) before any
  poll, collection or launch -- the same refusal, and the same remedy
  (restore the original files), as an edited top deck. An unchanged closure
  collects with zero launches. A receipt whose closure holds unverifiable
  entries refuses with the same `error.code` but a different diagnostic,
  whether or not verified digests sit beside them (issue
  [#8697](https://github.com/2AMLogic/klayout-tools/issues/8697)): it states
  that `--attach` cannot verify the closure on this host and names each
  `host_resolved` / `unresolved` entry, since those are keyed to never match
  a later run -- restoring files cannot change that. `--resume` applies the
  same rule to implicit reuse: a changed closure submits afresh and grades the
  edited deck instead of re-attaching. Attach captures the source and staged
  inputs before polling. Resume takes receipt evidence from the receipt that
  selected the job.
- **The runner's report decides when the receipt cannot.** No receipt (an
  empty artifacts dir, one for another job), an unreadable one, or one
  predating the field lets collection proceed under the existing rules. If
  the runner's own report carries include digests, the client checks them even
  when the separate top-deck digest is absent. It compares them with the staged
  inputs (including rewritten directives and flattened names) and a conflict refuses with `error.code:
  "batch_netlist_digest_mismatch"` (exit `1`; a `--batch-set` member records
  `exit_code: 4`, as for a top-deck mismatch) after exactly one collection,
  before anything is graded or a passing report is written. A legacy runner
  that reported no closure is checked against its top-deck digest only, as
  before.

`netlist_closure_scope` describes the evidence for the recorded include files.

- `"staged"` means a single batch job uploaded the captured inputs, or its
  worker report or submit receipt verified them during collection.
- `"client-at-collection"` means an attach or collection-only resume scanned
  the client's files without verifying the combined closure. This includes
  collection from a shard map. Each shard reports its own evidence under
  `environment.remote.fleet[]`.

Fresh sharded, local and SSH runs read files separately from the client's
initial scan. Their reports retain the scanned digests and omit the scope.

`netlist_sha256_scope` keeps its own meaning unchanged (an `--attach` is
still `client-at-collection` for the top deck even when the closure is
corroborated, since the digest names the *source* deck, not the staged one).

Two additive keys on `environment.remote` (and each `fleet[]` member) carry
the evidence, so a later client scan cannot overwrite it:

- `runner_netlist_closure`: the `environment.netlist_closure` the runner's
  own `klt sim` reported, in its resolution order -- `{"sha256"}` per staged
  file, or `{"target", "sha256": null, "unhashed_reason"}` per directive left
  to the executing host -- with the worker's `path`/`scope` dropped, since
  they name staged files on the worker. `null` when the runner reported none.
- `netlist_closure_verified_by`: `"worker"` when those reported digests
  matched the staged inputs, `"receipt"` when the submit receipt recorded the
  same closure key and the runner reported none. Absent when neither -- the
  `client-at-collection` case above.

### `environment.corner_coverage` (issue #3794; `unknown_devices` issue #5663)

A multi-corner sweep can look complete while some device flavours never move —
or while the deck evidence cannot decide. When `models.pdk` resolves to a PDK
whose corner data is per-flavour (see
[`klt pdk corners`](pdk.md#klt-pdk-corners) and its `devices[].skew` for the
classification evidence) and the request has non-typical process corners,
`environment.corner_coverage` lists, per requested process section, two
**disjoint** flavour lists (`<flavour>` placeholders — on today's supported
PDKs both lists are empty, so the key is absent; see below):

```json
"corner_coverage": {
  "pdk": "gf180mcuD",
  "sections": [
    { "process": "ss", "unmoved_devices": ["<flavour>"] },
    { "process": "ff", "unknown_devices": ["<flavour>"] }
  ]
}
```

`unmoved_devices` are flavours `klt pdk corners` reports as
`skew: "typical"` — provably bound to their typical model at that corner.
`unknown_devices` are flavours it reports as `skew: "unknown"` (issue
#5663): `.param` values differ from typical but the flavour's sub-library
body cannot be resolved in the deck, so whether it skews is undecidable —
reported here rather than silently claimed as unmoved. Either key is
omitted when empty.

Additive: absent when there is no `models.pdk`, the PDK is not found, it has
no per-flavour corner data (e.g. sky130), or nothing is unmoved or
undecidable. On gf180mcuD as of issue #5663 that is the common case: its
5/6V MOSFETs (`06v0`, `06v0_nvt`) are skewed *by `.param` overrides* the
corner sections apply (reported `"param"`, not `"typical"` — the tokens
still point at typical-named sub-libraries, but those sub-libraries consume
the overridden parameters), so they no longer appear here.
No `schema_version` bump (docs/json-contract.md: new fields and enum values
are additive pre-1.0).

### `environment.netlist_identity` (issue #3074)

`environment.netlist_sha256` and `netlist_closure` hash raw bytes, so a comment
edit or a moved include changes them. `environment.netlist_identity` is the
comparable stamp: `sha256:<hex>` over the netlist and its resolved
`.include`/`.inc` closure (resolution order, as in `netlist_closure`) after
dropping `*` comment lines and trailing `;`/`$` comments and blank lines,
folding `+` continuations, collapsing whitespace, folding case, and omitting
the *target text* of `.include`/`.inc` directives (content, not location).
Line order is **not** normalised (`.param`/`.model` order can matter), so a
reorder is a mismatch: a false mismatch is safe, a false match is not.

The identity is `null`, with `environment.netlist_identity_error`, when the
closure cannot be fully read (an unresolvable include, or an env-var/PDK-rooted
include left to the executing host). It is computed client-side, so `local`,
`remote` and `batch` report the same value for one request; like
`netlist_sha256`, it is computed once, before the run dispatches any work
(issue #5569), and is comment-insensitive where that digest is not.
`klt sim` stays
stateless: to guard a comparison, copy the earlier report's stamp into the new
request's `expect_netlist_identity`.

**Existing stamps can change (issue #5438).** Normalization strips inline
comments with the package's shared `_spice_text` rule: everything from the
first `;`, or from the first `$` that is itself a whole whitespace-delimited
token (a `$` that merely *begins* a token, as in the `$3` of an anonymous-net
name or in `.include $PDK_ROOT/...`, is content and survives). Versions
before #5438 instead cut each line at the first whitespace-preceded `$` or
`;`, so a card using KLayout's anonymous-net names (`X$1 $3 $4 inv`) collapsed
to its first token — two different circuits shared one identity — and a `;`
attached to the previous token (`R1 a b 1k; load`) was kept as content. An
identity stamped by those versions can therefore change for a netlist whose
bytes did not move. A run guarded with the old stamp fails loudly with the
existing `expect_netlist_identity` mismatch error; refresh it by copying
`environment.netlist_identity` from a report generated with the corrected
version. `klt sim --check <report>` diagnoses exactly this case — every raw
`sha256` matches while the identity does not — as `normalization_changed`
(see `--check` above). A `null` identity that `--check` cannot recompute
either is a `not_recorded` row, not drift (see "A PDK-root include is
accepted on the report's PDK stamp" under `--check`). The stamp format and
the JSON fields do not change.

## Peak memory and timeout progress (issue #4867)

Each unit report includes `runtime_s`. On platforms with `resource`, a unit
that runs alone and raises the harness's `RUSAGE_CHILDREN` high-water mark
also reports `peak_rss_bytes` (engine peak resident set size). Local workers
and local shards share that mark. When a dispatch can run multiple corners
at once, every corner omits `peak_rss_bytes` from its checkpoint and final
report. A single corner or a sweep limited to one corner at a time can still
report the estimate.

**Simulated-time-reached on timeout is not available.** Measured on
ngspice 46 in `-b` mode: no periodic progress output is emitted to the log or
stdout during `tran`; `bg_run` is not built in; and `stop when` / `resume`
segmentation prints nothing reliably in batch mode while also altering the
solver's breakpoints. A timeout diagnostic therefore still carries no
`time_reached_s`, and no `options.progress_interval_s` exists.
