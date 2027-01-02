# Changelog

`klt` has not yet reached `1.0`; per [`docs/json-contract.md`](docs/json-contract.md),
`schema_version` only bumps for non-additive (breaking) shape changes to a
command's own payload, and is versioned **per command** — so one command's
breaking change never forces a bump on another, nor on the package version.
Additive behavior changes — including new `mismatches[].category` values
`klt lvs` can emit — land within a package version and are recorded here
instead. This file and the [archive for 0.1.0 through 0.9.2](CHANGELOG-archive.md)
record which categories exist as of a given date. Pin `provenance.deck`
(sha256) and `provenance.klayout_version`,
not `klt --version`, if you need to detect this kind of drift. See
[`RELEASING.md`](RELEASING.md)'s "Release cadence" section for when the
`## Unreleased` entries below actually ship to PyPI.

## Unreleased

- **`klt sim --cancel <dir>/set-manifest.json` cancels every job a stopped
  `--batch-set` recorded** (#12616, additive). Every distinct ID in
  `requests[].job_ids` is cancelled once, so the earlier attempts of a retried
  member and all shards of a sharded one are reached, which a per-member
  `batch-receipt.json` does not name. Each outcome is reported and written
  into the manifest, the command exits `4` while any job is unresolved or
  unrecorded, and a repeat sends only those. Before the first cancel, klt
  checks each member's receipt, shard map, archived deck jobs and effective
  request settings against the fleet. For jobs whose bucket or prefix remains
  uncertain, klt checks for `job.json` in that store. A conflict or failed
  check stops the run
  (`batch_set_manifest_invalid`, `batch_set_destination_unverified`). A bare
  `set-manifest.json` argument now names that file; it was sent as a job ID
  before. The job-ID and shard-map forms are otherwise unchanged.
- **A running `klt sim --batch-set` owns its `set-manifest.json`** (#12616).
  A second set that would write the same manifest now exits `1` with
  `outdir_locked` before it submits anything; before, each overwrote the
  other's record of its jobs. Sets started at once from requests in one
  directory share the default manifest, so give each its own `-o`. A set
  also refuses to start if its manifest path is a symbolic link.
- **`klt sta` reads `engine_version` from its own corner sessions, and says so
  when it cannot name the engine** (#12595, additive — `schema_version`
  unchanged). `engine_version` came only from the one-shot `openroad -version`
  probe, which has a fixed 5 s budget. Behind the container wrapper on a loaded
  host the probe timed out while every corner completed, and the report was
  `status: "ok"` with `engine_version: null` and nothing saying why. Every
  corner session opens its output with the engine's `OpenROAD <version>`
  banner, so that line is now read first, as `klt place-and-route` reads its
  stage logs (#10155): when the sessions name one build, that build is
  `engine_version` and the probe is not launched. The probe remains the
  fallback for a run whose sessions printed no banner. A new top-level
  `warnings` field is present only when `engine_version` is `null`, with one
  entry: `engine version unresolved: …` when no session printed a banner and
  the probe failed, or, on a `corners[]` response, `engine version mixed: …`
  naming each build and its corners when the sessions name more than one.
  `status` stays `"ok"` and the exit code `0`; `--format text` prints the entry
  as a `warning:` line under `status:`. A report that names its engine omits
  the key, so `--check --rerun` of a report committed before this change still
  reads `match`; `--rerun` compares `warnings`, so a run that cannot name its
  engine where the committed one could reads `drifted` there. See
  [`docs/cli/sta.md`](docs/cli/sta.md), "Engine version".

## 0.10.19 (2027-01-02)

## 0.10.18 (2027-01-01)

- **`klt sim --cancel <dir>/batch-shards.json` cancels every uncollected job of
  a sharded run** (#12375, additive). Each `submitted`, `launching` and
  `launched` job is cancelled once, its outcome is reported and written into
  the map, and the command exits `4` while any job is failed, unknown or
  otherwise unresolved. The single job-ID form is unchanged.

## 0.10.17 (2026-12-30)

- **`klt lvs` discloses that a diode's area and perimeter were not compared**
  (#12000, additive — `schema_version` unchanged). `kdb.DeviceClassDiode`
  declares `A`/`P` and marks *neither* primary, and `kdb.NetlistComparer`
  compares primary parameters only, so with default options nothing about a
  diode is compared on any `reference.form`: a reference card
  `D1 vsubs c dantenna A=1P P=6U` against a layout whose extracted junction
  is `A=2P P=6U` reported `status: "match"`, `error_count: 0`, an empty
  `device_parameter_coverage` and no finding about the class — the one
  geometry-disclosure gap `device.geometry_not_compared` (issue #2461) did
  not cover, because the diode was in neither of `lvs_coverage.py`'s
  class-kind tables. A diode class is now a geometry-disclosure kind beside
  resistor and capacitor: the run reports `status: "match"` with one
  `severity: "warning"` `device.geometry_not_compared` entry naming `A` and
  `P` as NOT verified, and a `device_parameter_coverage` entry with
  `device_kind: "diode"` (a new value for that field), `compared: []` and
  both parameters `reason: "secondary"`. The warning's "nothing was
  compared" sentence now says which of its two causes is true: for a class
  whose every parameter is secondary (a diode) it says so, instead of
  pointing at a `device.placeholder_value`/`device.parameter_excluded`
  entry that does not exist; the wording for a `subckt-call` resistor is
  unchanged. `options.compare_parameters: {"dantenna": ["A", "P"]}` still
  compares them and raises no warning for them. Declared diode pairs report
  the grouped layout classes' scopes under every name of the group. When
  those scopes differ, KLayout does not guarantee which one applies, so the
  parameter is not listed as `compared`; `varies_by_layout_class` records
  each class's configured scope, including `not_declared` when only some
  members declare the parameter. When two `compare_parameters` keys reach
  one class and a later one re-enables a parameter, that parameter is no
  longer reported as excluded, for any device class, and a difference in it
  is classified as `device.property`. When the two netlists spell unrelated
  classes alike (a layout `DB` paired away while reference `DB` pairs with
  another layout class), each keeps its own exclusions, so a scope on one no
  longer hides or re-reports a parameter of the other. Otherwise resistor,
  capacitor and MOS coverage and warnings are unchanged. The comparer's
  verdict never changes.

- **`klt place-and-route` writes asap7 streams at the packaged FinFET deck's
  `0.00025 µm` dbu by default** (#12081, additive — `schema_version`
  unchanged). The pinned `asap7_tech.lef` declares `DATABASE MICRONS 1000`,
  so an ASAP7 route with no `request.output_dbu_um` was written at
  `0.001 µm` — a stream the packaged `asap7` extraction deck refuses
  outright (`finfet_dbu_mismatch`) — and `klt extract`, `klt lvs` and the
  request's own `post_route_spef` all failed until the request set
  `output_dbu_um: 0.00025`. asap7 now declares its required stream dbu
  (`0.00025`, `pdk_output_dbu._REQUIRED_STREAM_DBU_UM`), the same family
  policy gf180mcu's `0.001` already uses: the DEF is still read and every
  repair pass still runs at the tech LEF's dbu, and the finished stream is
  refined onto the deck's grid in the `dbu_refine` pass — a lossless x4
  integer refinement, so on this version the default `gds_path` is
  byte-identical to the one an explicit `output_dbu_um: 0.00025` writes
  (the bytes can differ from what an earlier release wrote for that same
  request). The refinement (this default, and
  any finer explicit `output_dbu_um`) keeps every cell's name: a master
  placed in several orientations is no longer split into `<name>$VAR<n>`
  copies, which `--from-def --gds` read as a DEF/GDS mismatch, and stored
  paths stay paths. `gds_dbu_um` reports `0.00025` on
  the route stage and `--from-def`; an explicit `output_dbu_um` still wins
  (including `0.001`, which keeps writing the LEF-native stream the deck
  refuses), and a non-integer ratio is still rejected before any repair
  pass. Because the policy is shared, `klt gen` now writes every asap7
  stream at `0.00025` even when the install ships a readable tech LEF
  (before: the LEF's `0.001`, unreadable by the deck), and `klt
  gen-compose` refines coarser blocks onto `0.00025` for asap7 instead of
  writing at the finest input block's dbu. Both refinements are refused,
  with nothing written, when a stored value (including a path centerline
  point that lies outside the drawn outline) would not fit the signed
  32-bit coordinate range once scaled, or when a single shape would become
  wider or taller than `2147483647` dbu, which KLayout can read back as
  empty. These checks apply to every family's `gen-compose` refinement and
  to any finer explicit `output_dbu_um`; otherwise gf180mcu and undeclared
  families are unchanged.
  See [`docs/cli/place-and-route.md`](docs/cli/place-and-route.md)
  (`output_dbu_um`) and [`docs/cli/pdk.md`](docs/cli/pdk.md)
  ("Stream vs. tech-LEF dbu resolution").

## 0.10.16 (2026-12-29)

- **`klt sim-reassess` re-grades an archived `klt sim` report offline after a
  `.meas` `on_unreached` policy change** (#11395, additive — the `klt sim`
  report's `schema_version` unchanged). A new verb takes the request that
  produced a report, the saved report and `--on-unreached-null NAME` (repeatable)
  for top-level `spice` cards, and re-grades each archived miss under
  `on_unreached: "null"` by reading the corner's retained ngspice log
  (`options.keep_artifacts`) with the runtime's own eligibility check; nothing
  is simulated. The output is the source report with the confirmed misses
  `not_reached`, every aggregate recomputed, and one additive top-level
  `reassess` block (`schema_version` 1) naming the source by `content_hash`,
  the applied policy and each candidate's outcome -- a candidate whose evidence
  is missing or inconclusive keeps its archived grade with a `reason`. Exits
  with `klt sim`'s own verdicts (`0`/`3`/`4`), `1` (a request that does not
  correspond to the report, out-of-scope input) or `2` (usage). The source
  report and its artifacts are never written, and `--report-out` creates a new
  file and never replaces one. `klt sim` reports gain an additive
  `environment.request_identity`, which `sim-reassess` compares with the
  request it is given, and, for a `corners.process` bundle, an additive
  `corners[].process_sections` and
  `corners[].process_section_lib_sha256`. The netlist, model library, parameter file,
  section library and subckt replacement contents must match too. See
  [`docs/cli/sim-reassess.md`](docs/cli/sim-reassess.md).

- **`klt sim --backend batch` warns before submitting a minimum
  `engine_version` pin to a runner that may not know the form** (#11264,
  additive — `schema_version` unchanged). A `">=MAJOR"` / `">=MAJOR.MINOR"`
  pin (#11215) is forwarded unchanged, and a runner `klt` built before the
  form rejects it as an invalid request after launch: the job is paid for, no
  corner simulates, and the post-run check fails closed with
  `engine_version_unreported`. The submit now reads the runner identities the batch
  image pointer already published (no second read) and, under either
  `batch.runner_version_check`, warns on stderr before any S3 write or
  launch (under `--format json` the line is deferred until the report, as
  every warning is; `--dry-run` shows the finding first), naming the published `klt` version, the support boundary and the
  remedy; the same finding is a top-level `diagnostics[]` entry on the
  `--dry-run` report, the `--submit-only` payload and the collected report:
  `batch_runner_lacks_engine_version_minimum` (a candidate image runs a
  released `klt` known to predate the form) or
  `batch_runner_engine_version_minimum_unverified` (no published identity, an
  unreadable version or a development build, whose version does not show its
  ancestry), each listing the old or unknown
  candidates under `images[]` with their `support` -- a current candidate
  does not clear the request, since the fleet chooses the image. The form
  first shipped in 0.10.14 (`first_supporting_release`), so released runners
  through 0.10.13 warn. A retry that only
  launches already-uploaded inputs warns before that launch, and a split deck
  list describes every image its per-job pointer reads returned. Advisory only:
  the submission proceeds, the existing refusals come first, and exact pins,
  unpinned requests, `local` / `remote` runs and `--attach`, `--job-status`
  and `--job-cancel` are unchanged.

## 0.10.15 (2026-12-28)

- **`klt pex` multi-top mode accepts `--resume`, `--submit-only` and
  `--attach`** (#11583, additive — `schema_version` unchanged). Two or more
  `--top` values no longer refuse the batch-recovery family with
  `pex_multi_top_unsupported`; the two stated grounds had both gone stale. A
  sharded leg's resume fingerprint already content-hashes every `.include`d
  file (#8395) and the extracted leg's DUT `.include` names the *combined*
  netlist, so a retained shard map or completion record written for one
  `--top` list is refused for another's with `resume_fingerprint_mismatch`
  and nothing of the first list's is reused; re-extracting the same layout
  with the same list gives a byte-identical combined netlist, so `--resume`
  accepts its own run. The schema-2 manifest already round-trips `top` as a
  list in its `request` block and compares the combined netlist's hash, so a
  bare `--attach` restores every top in order and an `--attach` with another
  list is refused -- including a `--top` list typed on a bare `--attach`,
  which was previously restored over (single-`--top` runs too). A multi-top
  run now reads, hashes and simulates its own
  `<outdir>/extracted-dut.combined.spice`, so a concurrent run publishing to the same
  default `-o` cannot change what it simulates or resumes. `--dry-run
  --resume` validates a multi-top request;
  `--dry-run` with `--submit-only`/`--attach` keeps the dry run's own
  refusal. The other multi-top refusals are unchanged.

- **`klt extract --resistance-graph` names each terminal's convention and
  splits every pair value into sheet and per-cut parts** (#11573, additive
  -- `schema_version` unchanged; one default changes). Each
  `parasitics.nets[].resistance_graph` gains `terminal_details[]`
  (`{name, site, roles}` per terminal), `pair_sheet_resistance_ohm` /
  `pair_cut_resistance_ohm` (the two parts of every `pair_resistance_ohm`
  entry, which add up to it to rounding) and `selected_resistance_split_ohm`;
  `klt pex --resistance-graph` echoes them under
  `extraction.resistance_graph.nets[]`, and `parasitics.model` gains
  `resistor_terminal` when the new convention applied. **Default change:**
  a drawn resistor whose card value carries the compact model's end term
  (the deck entries with `fixed_offset_ohm` / `end_term_ohm_um`: sky130
  `res_high_po`, sg13g2 / sg13cmos5l `rsil` / `rppd` / `rhigh`) now has its
  graph port at the contacted end -- the conductor its head's contact lands
  on -- so the head poly and the contact are no longer added to the net
  resistance on top of the model's term; before, every such net counted
  them twice. Its inter-device net resistance drops accordingly (a sky130
  `res_high_po` chain loses about `2 x poly_contact` plus the head poly per
  link). Multi-cut heads use the full contacted pad, including one-sided
  Metal1 contacts on SG13G2. With `--defer-resistor-fixed-offset`, the
  report identifies the end correction as deferred to the consumer.
  See `docs/cli/extract.md`, "Drawn-resistor terminal convention".

- **`klt functional-verification` locates its outputs when the request's
  directory is git-ignored** (#11483, additive — `schema_version` unchanged).
  A request kept in a directory the repository excludes (a `scratch/` sweep
  directory, or a `.git`-less copy of a checkout staged under an unrelated
  repository) has every output envelope withheld as
  `{"path": null, "scope": "external"}` (#9454, #9460), which left a JSON
  consumer with no machine-readable path to the JUnit report it was asked to
  publish. Each such envelope — `environment.results_xml`, `test_log`,
  `build_log`, `coverage.info_path`, `initial_state.runs[].results_xml`,
  generated SDF artifacts and each mutation `log_path` — now carries an
  additive `request_dir_path`: the file's location relative to the request's
  directory, never absolute and never naming anything above it. It is `null`
  for `-o/--outdir` outside that directory, and absent whenever the handle is
  kept, so every other report is byte-identical. The `klt: warning:` line of
  #10993 names this verb's own layout for such a run
  (`.klt/functional-verification/`, or `-o/--outdir`).

## 0.10.14 (2026-12-27)

- **`klt lvs` inherits the deck that extracted a pre-extracted
  `layout.netlist`** (#11045, additive — `schema_version` unchanged). A new
  request key `layout.extract_report` (pre-extracted shape only) names the
  curated-deck `klt extract` report that wrote `layout.netlist` (a runset
  engine report or a malformed deck hash is refused); once its `netlist_sha256`
  is shown to be the netlist's digest, its `provenance.deck` is recorded
  under `provenance.extraction_deck` (`{name, content_hash, report}`), beside
  an unchanged `provenance.deck`. `klt lvs --check` compares that hash under
  `provenance.extraction_deck.content_hash` and `--check --rerun` replays the
  report. An `lvs` citation's `deck_drift` in `klt signoff` reads the
  inherited deck — `current`/`stale` instead of a permanent `unverifiable` —
  and, when `layout.deck` is also recorded, takes the worse state and reports
  both entries under `deck_drift.decks`. Report-only: `status`, `reason` and
  `tier` do not change. A request, report or citation without the key is
  unchanged.

- **`klt yield` count entries accept an integer `seed` up to `2^64 - 1`**
  (#11110). The `seed` of an operating point in a count entry was typed
  `integer | string` from its first release (0.10.8), but an integer above the
  signed 64-bit maximum (`9223372036854775807`) -- where an unsigned 64-bit seed
  derived from a hash often lands -- was refused with `invalid yield request
  JSON: data did not match any variant of untagged enum Seed`. The whole range
  `-2^63` to `2^64 - 1` is now accepted, and the report echoes the seed as that
  exact integer, not a string or a rounded float. Negative and string seeds are
  unchanged; a larger value is still refused as an integer and must be passed
  as a string.

## 0.10.13 (2026-12-26)

## 0.10.12 (2026-12-25)

## 0.10.11 (2026-12-24)

- `klt drc --engine both` accepts `--repeat N` and `--keep-deck-artifacts DIR`
  (#10170). The cross-check records native stability and the retained file
  manifest under `reports.native`. Native run 1 supplies the comparison and
  retained files. The curated deck runs once.

## 0.10.10 (2026-12-21)

- **Request documents accept the `_comment` annotation on every verb**
  (#10096): `klt lvs` refused a top-level `_comment` from 0.10.1 (#9675)
  through 0.10.9 while `klt gen-compose` accepted the same key. `klt lvs`,
  `klt drc`, `klt extract` and `klt route` now accept and ignore it, as
  `klt synthesize`, `klt place-and-route` and `klt sta` already did; every
  other unknown key is still rejected with the same error.
- **Fixed** (#10090, additive — `klt sim` `schema_version` unchanged): under
  `options.stage_model_inputs`, `pdk_stamp_comparison`
  (`basis: "staged_model_inputs"`) now covers a model closure as large as the
  stager accepts. The worker capture hashed at most 64 staged files, so
  sky130's 319-file model library always read `not_comparable` /
  `worker_model_inputs_truncated`; it now hashes every staged file (up to the
  512-file cap) and reports `worker_environment.model_inputs_closure`
  (`{count, sha256}`, a digest over the sorted `(name, sha256)` pairs) that
  the client recomputes from `environment.staged_model_inputs`, while
  `model_inputs` / `runner_model_inputs` keep a bounded 64-entry sample that
  names differing files. A closure mismatch beyond the sample reports
  `mismatch` with `worker_file_count` and no `differing`. The comparison also
  fails closed: a `staged_model_inputs` entry without `name` or `sha256` is
  `not_comparable` / `client_staged_inputs_incomplete` (it was dropped, so
  `[{a, sha}, {b, null}]` against `[{a, sha}]` read `match`), and a worker
  whose `pdk.variant` is not the request's `models.pdk` is `not_comparable` /
  `variant_differs`, like the stamp basis. The capture program ships inside
  the client-generated job command, so a client release reaches every runner
  without a rebake; a capture written by an older client still reads
  `worker_model_inputs_truncated` past 64 files.

## 0.10.9 (2026-12-20)

- `klt place-and-route` retries fully blocked GCell crossings with a verified
  CUGR detour (#10002). For the single sky130-riscv-soc#37 and sky130-npu#43
  retries, pin this release with OpenROAD `26Q3-1510-g6cb3f2b704`.

## 0.10.8 (2026-12-19)

## 0.10.7 (2026-12-17)

## 0.10.6 (2026-12-16)

## 0.10.5 (2026-12-15)

## 0.10.4 (2026-12-14)

## 0.10.3 (2026-12-13)

## 0.10.2 (2026-12-11)

- **`klt signoff` no longer refuses a matching IHP runset LVS report whose
  reference states one multiplied device as parallel unit cards** (#9753,
  2026-12-10): `sg13g2.lvs` and `sg13cmos5l.lvs` simplify their reference, so
  N identical parallel unit cards become one device with a summed `m`, but
  `device_census.reference_source` counted one per card and signoff item 4
  reported `source class 'CAP_CMIM' requires 70 converted device cards, but
  the reference accounts for 69` on a `status: match` report. For those two
  decks `reference_source` now counts cards identical in device class, nets
  and `key=value` parameters once (not when `deck_vars.no_simplify` is `true`,
  unless `combine_devices` is also `true`). The fold is narrower than the
  runset's on purpose: series chains, cards that differ in a parameter, the
  generic RF classes and a call the runset cannot convert are never folded, so
  a genuinely lost card is still reported. Checked against all 41 IHP unit
  controls: one source census changes (`rfcmim_combiner_cases`, 11 to 10
  against the runset's 9). Every other deck is unchanged. Existing reports
  keep their old counts; re-run `klt lvs` to pick the fix up.

## 0.10.1 (2026-12-10)

- **`--check --format text` prints a drifted check's identity label on an
  ASCII stdout, instead of a traceback** (#9718, 2026-12-10): the
  `--attest ... --check` text report labels a drifted check's entry with its
  identity (`attestation.checks.2.name  [audit command café]:`), and #9706
  fitted only the two value lines under that heading. A passing audit check
  renamed from `ci` to `café` (same `argv`) therefore still killed the report
  with `UnicodeEncodeError` and exit 1 under a C locale (`LC_ALL=C
  PYTHONUTF8=0`), where the drift exit 3 was owed. The label is now fitted
  with the same helper as the values, so the heading reads `[audit command
  caf\xe9]` on that stdout, keeps `café` on a UTF-8 one and prints `caf?`
  under an explicit `PYTHONIOENCODING=ascii:replace`; the report is complete
  with exit 3 in each case. The field name before the label, the report path
  and the JSON report (which keeps `café` in both `check.name` and `fresh`)
  are unchanged, and so is the layout of an entry that carries no check
  label. This retires the "check labels ... are not escaped" clause of the
  #9706 entry below: drift `field` names and the report path stay unescaped.

- **`klt signoff --attest --format text` prints a report whose description or
  check name is not ASCII on an ASCII stdout, instead of a traceback**
  (#9708, 2026-12-10): on the C-locale stdout of #9706 (`LC_ALL=C
  PYTHONUTF8=0`, ASCII with the `surrogateescape` handler) the attestation's
  own text report still died with `UnicodeEncodeError` and exit 1 -- a
  *passing* inventory whose `description` was `café` at its `description:`
  line, after the envelope was written, where exit 0 was owed, and an audit
  check named `café` at its check line, where exit 3 was owed. Every content
  line of the two `--attest` text renders now goes through the shared
  encoder: the input disclosure, the check lines with their output tails,
  the notes, the skipped `local_only` checks and the pin remedy. Only the
  characters the stream's own handler cannot encode are escaped (`caf\xe9`);
  the UTF-8 report, a caller-selected `replace` handler (`caf?`), the exit
  statuses, the JSON report and the `-o` envelope are unchanged. The shared
  drift report fits its heading's check label separately (#9718).

- **`--check --format text` prints a drift report whose value is not ASCII on
  an ASCII stdout, instead of a traceback** (#9706, 2026-12-10): under a C
  locale with UTF-8 mode off (`LC_ALL=C PYTHONUTF8=0`) Python's stdout is
  ASCII with the `surrogateescape` handler, which `_printable_stdout` leaves
  alone by design and which cannot encode `é`. `render_rerun_drift` printed
  each drift entry's `committed`/`fresh` with `repr()`, which keeps printable
  non-ASCII, so the report died mid-way with `UnicodeEncodeError` and exit 1
  where the drift exit 3 was owed. The two value lines now escape only the
  characters the stream's own handler cannot encode (`\xe9`, `リ`), also
  inside a list or mapping; everything the stream can write, an explicitly
  chosen `replace` handler and the UTF-8 rendering are unchanged, and the JSON
  report keeps the original strings. The escape follows the spans the encoder
  reports for the whole value, so a sequence the codec writes only as a unit
  (`shift_jis_2004`, `euc_jis_2004` and `iso2022_jp_2004` write `か` + `゚` as
  one code) stays intact next to an escaped emoji, and only `surrogateescape`
  is fitted: a handler the caller registered still runs once per value. The
  renderer is shared by `klt signoff --check`/`--attest --check` and the
  `--rerun` text of `klt drc`, `erc`, `equiv`, `extract`, `lvs`,
  `place-and-route`, `sta` and `synthesize`. Drift `field` names, check labels
  and the report path are not escaped.

- **`klt functional-verification` refuses an SDF whose dropped `COND`-expression
  arc has no unconditional `IOPATH`** (#9513, 2026-12-09): the
  `iopath_cond_expression` drop (#5296) removes `(COND ~D (IOPATH ...))`
  entries that Icarus rejects, and the cell's bare `IOPATH` on the same
  `from`/`to` is what then supplies the arc's delay. An arc with none ran at
  zero delay in a run reported `annotated: true`; on one ASAP7 post-route SDF
  the reporter counted 20 such arcs (#9512, klt 0.10.0, not re-verified). The
  run now refuses before the build, exit 1, and
  `error.sdf.dropped.iopath_cond_expression` names the twinless arcs
  (`count` the twinless entries, `arcs` sorted `{celltype, from, to}`). The twin
  is looked up per `CELL` (instance), with the edge qualifier and bit-select
  removed; simple `COND D` and `CONDELSE` entries are not twins. A run whose
  removed arcs all have twins is unchanged. Confirmed live on Icarus 13.0 that
  the twin's delay annotates once its conditional siblings are removed. There is
  no flag to waive it: add the unconditional `IOPATH` to the SDF.
- **`klt gen-compose` accepts a `direction_deg`-only `pins[].request` on a port
  that `connectivity[]` routes** (#9629, 2026-12-09): it was refused with
  `port_request_on_connectivity_port`, so a block whose terminals are wired
  inside it could not state which side each faces for its parent (#9523).
  A direction moves nothing, so the request now composes: the promoted port
  reports the stated `direction_deg`, the router's own label stays the only
  one, and the stream matches the same composition without `request`. The
  nearer-half guard (`port_request_direction_inward`) still applies. A
  request naming `x_um`, `y_um` or `layer_role` on a routed port is still
  refused with the same code; the message now says "coordinate or layer
  request". A request on a routed port that names none of those keys is now
  validated like any other request (`port_request_invalid` for a malformed
  one) instead of being refused as `port_request_on_connectivity_port`.
- **`klt sta` `constraints.power_activity_pins` no longer enumerates every pin
  of the design per corner** (#9601, 2026-12-09): the in-session existence
  check listed all pins (`get_pins -hierarchical *`) to validate the few names
  a request gives. On OpenROAD `26Q3-1510-g6cb3f2b704` (a flat sky130
  gate-level netlist, one single-threaded session, shipped Tcl timed against
  the old block in the same session) that was 1.1 s at 250k pins and 3.5-3.9 s
  at 750k pins (13-17 % of a load + link + `report_power_metric` probe session;
  a full `klt sta` session does more, so the share there is smaller), once per
  analyzed corner; it is now 1.3-1.5 ms at both sizes. Each name is resolved with `get_pins -quiet
  <name>`, accepted only when it returns exactly one pin whose full name is
  the requested string, and any name that lookup does not accept is decided
  against the full-name enumeration (built lazily, never for a request whose
  names all resolve). Acceptance and rejection are unchanged: an exact
  `inst/PIN` is accepted, a glob, a top-level port and a nonexistent pin are
  rejected with the same `[ERROR KLT-POWER-PINS]` message. The fallback is
  deliberate, not defensive: on that build `get_pins` reads a name starting
  with `-` as an option (`STA-0562`) and a `*`/`?` in a real instance name as
  a wildcard, so the lookup alone crashed on, or wrongly rejected, pins the
  exact lookup accepts. A request without the field emits a byte-identical
  script. Additive: no `schema_version` bump, no new field.
- **`klt sta` `electrical_checks` survive a large violator set and say why a
  class is unreadable** (#9589, 2026-12-09): on a design with thousands of
  max-slew violators the engine session printed the whole `report_check_types`
  table in one `puts`, and on OpenROAD `26Q3-1510-g6cb3f2b704` that spliced
  bytes between neighbouring rows (102 of 18 000 rows on a synthetic
  3 000-violator set; `sta::redirect_string` itself was clean). One unreadable
  row degraded the whole class to `coverage: "unsupported"` with null counts.
  Each table is now printed line by line, which returned exact counts
  (`checked`, 3 000 and 12 000 violators) on the same set. A class that is
  still `"unsupported"` because rows were unreadable additionally carries
  `readable_violation_count`, `unparsed_row_count` and a bounded
  `unparsed_sample` (at most 5 rows, 200 characters each); the counts stay
  `null`, so a partial table never reads as `checked`. A corrupted
  `min_pulse_width` / `min_period` number is now reported as unreadable too,
  where it raised. Additive: no `schema_version` bump, and a `checked`,
  `not_run` or rejected-command class is byte-identical. See
  [`docs/cli/sta.md`](docs/cli/sta.md) "Electrical limit checks".
- **`klt pex --submit-only` / `--attach` carry `--device-only-leg`** (#9558,
  2026-12-09): the parasitic-free third leg was refused with
  `pex_async_unsupported` because it called `run_sim` directly, outside the
  submit/attach router, so a three-leg run had no collect-later form and
  blocked for the whole fleet wait. The leg is now routed like the schematic
  and extracted ones: `--submit-only --device-only-leg` submits a third `klt
  sim` leg per testbench, recorded in `pex-submit.json` as `side:
  "device-only"` and counted in `leg_count`, and `--attach` collects it into
  the same report a blocking run builds (`representation_delta_pct`,
  `parasitic_delta_pct`, `device_only_*`). An interrupted submit resumes as
  before: recorded legs are replayed and only the missing device-only leg is
  submitted. The manifest and the command must agree on the flag:
  `--device-only-leg` against a two-leg manifest is `pex_manifest_incomplete`
  (naming the missing legs; re-running `--submit-only --device-only-leg`
  submits only those), and a three-leg manifest attached without the flag is
  `resume_fingerprint_mismatch` instead of silently dropping the leg. A
  device-only leg that fails to collect on attach still nulls only the
  device-only fields. Still refused with the async forms: `--measure-command`,
  `--extract-only`, `--resume` and a non-`batch` backend. Additive: the
  manifest's `schema_version` stays `2` — the new `side` value is the only
  new data — and a run without `--device-only-leg` is byte-identical. See
  [`docs/cli/pex.md`](docs/cli/pex.md) "Separating device representation
  from parasitics (`--device-only-leg`)".
- **`klt extract --parasitics` keys coupling capacitors by net id, so
  same-labelled islands each keep their own** (#9516, 2026-12-08): when one
  drawn label sits on several unconnected nets (a sub-cell instanced twice,
  each carrying the same label on an internal node), KLayout's SPICE writer
  keeps them apart as `Y`, `Y$1`, ..., but the coupling pass keyed its pairs
  by *label*. Every capacitor between `X` and a `Y` island therefore shared
  one device name (`Ccc_X_Y`), and since KLayout's netlist keeps one device
  per name the written netlist carried a single card -- on whichever island
  registered last, with the pairs' *summed* value -- while the other
  islands' capacitors vanished; `parasitics.nets[].coupled[]` listed the
  union for every `Y` island, so the report could not be used to repair the
  netlist; and `--spef` gave each `*D_NET Y` block the same merged coupling
  list. Overlap between two same-labelled nets was skipped outright (left
  on ground). No warning was emitted: `status` stayed `extracted` and
  `cc_count` was simply low. Coupled pairs, the hub maps and the per-net
  `coupled[]` lists are now keyed by `net_id`: each pair is its own `cc_*`
  card on the right two hubs with its own value (a pair whose name an
  earlier same-named pair already took gets `_dup<n>`, the per-net
  instance-name convention of #765), and a same-labelled pair is a real
  capacitor between two distinct nodes. On the `gcd` corpus block `cc_count`
  goes from 4867 to 9266 and `total_coupling_capacitance_ff` from 66.73 to
  67.10 fF (the 83 formerly skipped same-named pairs). Additive: each
  `coupled[]` entry gains `net_id` (the counterpart's
  `parasitics.nets[].net_id`); no field is removed or renamed and
  `schema_version` is unchanged. Values change on layouts with a repeated
  label, so `parasitics.model_revision` is bumped to `3`; a layout without
  one produces a byte-identical netlist, SPEF and report apart from the new
  field. See [`docs/cli/extract.md`](docs/cli/extract.md)
  "Vertical-overlap coupling capacitance".

- **`klt sim` `monte_carlo.family_mismatch` answers for sg13g2 capacitors
  and HBTs instead of `active: null`** (#9494, 2026-12-08): a `vary:
  "mismatch"` request on `ihp-sg13g2` whose netlist instantiates MIM
  capacitors (`cap_cmim`/`cap_rfcmim`) or SG13G2 HBTs (`npn13G2*`) reported
  `capacitor` / `bipolar` as "not independently verified" whatever sections
  it selected, although `cornerCAP.lib` (`cap_<corner>_mismatch`) and
  `cornerHBT.lib` (`hbt_<corner>_mismatch`) select per-instance mismatch with
  the same `<prefix>_<corner>_mismatch` section mechanism #9479 covered for
  MOS and resistors. Both families are now section-dependent entries judged
  from their own sections: `capacitor` from the `cap_*` sections and
  `bipolar` from the `hbt_*` sections (`*_mismatch` -> `active: true`, plain
  `cap_<corner>`/`hbt_<corner>` and `cap_typ_stat`/`hbt_typ_stat` ->
  `false`; none selected or mixed -> `null`). The mechanism is re-derived
  per family rather than copied from the resistor row: the MIM mismatch deck
  scales the core by an `mm_ok`-gated `cap_carea_mm` `agauss()` term that
  the plain deck replaces with a constant scale, and the HBT mismatch deck
  applies an `mm_ok`-gated `qarea` `agauss()` as the BJT `area` that the
  plain deck omits (`pnpMPA` carries no such term in either deck). Without
  `corners.process` the new static entries fall back to `null` with a "set
  corners.process" note, like MOS and resistor. Additive: the
  `family_mismatch` entry shape is unchanged; other PDK families are
  untouched. Internally the sg13g2 section-family table and its resolver
  move verbatim to `sim_mismatch_sg13g2.py` (the per-file size ratchet) and
  stay re-exported from `sim_mismatch_activity`. See
  [`docs/cli/sim.md`](docs/cli/sim.md) "Known-good mismatch mechanisms".
- **`klt sim` `monte_carlo.family_mismatch` answers per family on ihp-sg13g2
  instead of `active: null` for everything** (#9479, 2026-12-08): on a
  `vary: "mismatch"` request that selects sections of several device
  families -- `corners.process` in the explicit `{name, sections: [{lib,
  section}]}` shape, e.g. `mos_tt_mismatch`, `res_typ_mismatch`, `dio_tt` --
  the curated `mosfet` entry tested *every* selected section for the
  `_mismatch` suffix, saw a mix, and fell back to "the selected section could
  not be determined (set corners.process)" although `corners.process` was
  set. Each family is now judged from its own sections only: `mosfet` from
  the `mos_*` sections, and a new section-dependent `resistor` entry from the
  `res_*` sections (`res_<corner>_mismatch` -> `active: true`, plain
  `res_<corner>` / `res_typ_stat` -> `false`); a family with no selected
  section, or a mix of its own, stays `null`. A new static `diode` entry
  reports `active: false` with a note naming the model files: IHP-Open-PDK
  v0.3.0 has no diode mismatch section (`cornerDIO.lib`), models the ESD
  diodes as plain `.MODEL` cards (`sg13g2_esd.lib`) and says "NO statistics"
  on the antenna diodes (`diodes.lib`), so a "no model exists" answer no
  longer reads like "not verified". Additive: the `family_mismatch` entry
  shape is unchanged, only `active` / `note` values for sg13g2 `mosfet` /
  `resistor` / `diode` change; other PDK families are untouched. Not part of
  this change: a request-side `monte_carlo.expect_mismatch` and classifying
  IHP's native `rsil` / `rppd` / `rhigh` / `dantenna` subcircuit names as
  `resistor` / `diode` (they are still reported as `other`). See
  [`docs/cli/sim.md`](docs/cli/sim.md) "Known-good mismatch mechanisms".
- **`klt lvs --engine klayout-runset` names the cause when a layout's ports
  extract with no pin** (#9438, 2026-12-08): the PDK runset names nets from
  *its* own text layers (IHP: `Metal1.text` 8/25), not from the curated
  deck's label purpose (`Metal1.pin` 8/2), so a stream drawn to the curated
  convention extracted with no named net and no pin -- and strict-port mode
  then failed an otherwise-correct compare with one `port.name_mismatch`
  error per port, or, against a reference that mismatches elsewhere, said
  nothing beyond its `pin.unmatched` warnings. The report showed only
  `counts.pins.layout == 0`. When the compared top's layout side carries 0
  pins while its reference declares some, the engine now writes one
  `warnings` entry (the channel the `klayout` engine's label-coverage
  advisories already use; always present on this engine now, `[]` when
  there is nothing to disclose) naming the text layers the runset's deck
  reads (followed through its `# %include` closure, named from the deck's
  variable or the PDK's `.lyp`), the layout's labels on layers it does not
  read, and what follows for the port rows. Written from evidence: a
  layout with no text, one whose labels already sit on the runset's
  layers, or a deck declaring no `labels(...)` each gets its own wording.
  The disclosure never grades -- `status`, `mismatches[]`, `mismatch_count`
  and `category_counts` are unchanged, so `--check --rerun` does not read
  it as drift -- and the layout text scan runs only on this path. The
  request-level pin binding (`layout.pins` / `layout.label_layer`) the
  issue also asked for is not part of this change. Additive; no
  `schema_version` bump. Docs: `docs/cli/lvs.md`'s "Zero layout pins under
  a runset" paragraph.

- **`klt extract --parasitics` flags unequal star leg resistances across
  matched devices on one net** (#9407, 2026-12-08): the lumped star sizes each
  terminal's leg from its layout position, so a current mirror whose sources
  share one net got unequal source-leg resistances -- a source-degeneration
  mismatch that exists only in the extractor's star, not in the layout's
  current path, and showed up as a post-layout current shift with no physical
  cause. Every `rc_model == "lumped"` net's leg terminals are now grouped by
  (device model, W, L, terminal role); a group of two or more whose largest
  leg R exceeds its smallest by more than 1.5x gains one `warnings` entry
  (the net, each member terminal with its leg R, and
  `--distributed-rc --critical-net <net>` as the cross-check) and an entry in
  the new additive `parasitics.leg_resistance_spread` (group key, min/max
  ohm, ratio, members). "Matched" is inferred from layout geometry -- the
  extractor has no schematic at this stage -- and the warning says so.
  Distributed-ladder and reduced-network nets, `drop-r`/`drop-r-body`
  hub-only terminals (R = 0) and single-member groups are never flagged, no
  extraction number changes, and a run with nothing to flag adds neither the
  field nor a warning, so its output is byte-identical to before. Additive;
  no `schema_version` bump. Docs: `docs/cli/extract.md`'s "Leg-resistance
  spread across matched devices" section.

- **`klt lvs` resolves a quoted relative `.include` of a `subckt-call`
  reference against the reference file's directory** (#9313, 2026-12-07): the
  #4605 quoting pass made only *unquoted* include paths absolute, and a
  `reference.form: "subckt-call"` reference is converted and read back from a
  scratch file in the temp directory, so a quoted target such as `.include
  "../../pdk/devices.spice"` reached KLayout relative to that scratch file and
  the read failed with `could not parse reference netlist '<ref>': Unable to
  open file: /tmp//pdk/devices.spice (errno=2)`. For that form only, a single-
  or double-quoted relative `.include`/`.inc` target is now joined to the
  original reference directory and re-quoted with its own quote character. An
  absolute target, a `~`-relative one (the reader expands the home directory
  itself), a quoted URI the reader opens itself (`file:///…`, `data:…`,
  `http:…`, `pipe:…`) and every other reference form are unchanged, and the
  reference file on disk is never modified. For that form, a relative include
  (quoted or not) is joined to the directory the reference *resolves to*
  (`realpath`), not the directory of the path as given, as KLayout does when it
  reads a reference in place: a symlinked `subckt-call` reference, or one under
  a symlinked directory, no longer loads the include from the symlink's own
  tree. The plain-element form keeps the directory of the path as given, so
  layout-plan port recovery is unchanged. No JSON field changes.

- **`klt place-and-route` pitches gf180mcu tapcells at 15 µm by default — a
  behaviour change to placement output** (issue #9238, 2026-12-07;
  `schema_version` unchanged — no field shape changes,
  `power.tapcell_distance_um` just echoes a different number): the
  per-library `tapcell -distance` for `gf180mcu_fd_sc_mcu9t5v0` and
  `gf180mcu_fd_sc_mcu7t5v0` was ORFS's own `tapcell.tcl` value, 100 µm,
  which the bundled deck rejects. Both are 5 V libraries whose devices carry
  `Dualgate`, so `klt drc --deck gf180mcu` applies its 15 µm 5 V/6 V
  `comp.tap_distance.{nwell,psub}.mv.1` reach (DRM `DF.13_MV`/`DF.14_MV`;
  the 20 µm 3.3 V `_lv_` rules are `inapplicable` for them), and a default
  `request.power` run reported `status: "ok"` with
  `route_drc_violation_count: 0` and then failed the deck on essentially
  every diffusion — the #7311 `warnings[]` entry was the only signal. The
  default is now the deck's own 15 µm reach, the exact value at which that
  warning goes silent. Measured on a routed `gcd` (`gf180mcuD`,
  `gf180mcu_9t_6M` preset): 100 µm → 603 `comp.tap_distance.*.mv.1` hits and
  a 49.7 µm worst diffusion-to-tap distance; 15 µm → 0 hits and 7.5 µm
  (30 µm → 0 hits too, but 14.9 µm, within 0.2 µm of the limit). A gf180mcu
  `request.power` run therefore places several times more `filltie`
  instances than before (222 vs 18 on that `gcd`).
  `power.tapcell.distance_um` overrides `library.tapcell.distance_um`,
  which in turn overrides the built-in pitch. An effective pitch above
  15 µm still adds the #7311 entry. The defaults for sky130 (14 µm),
  asap7 and sg13g2 are unchanged. A test pins each gf180mcu table pitch
  `<=` the deck's limit. See `docs/cli/place-and-route.md`, "Tapcell pitch".

## 0.10.0 (2026-11-22)

- **`klt sta` `spef_annotation.annotation_warning` names a re-extraction
  recipe that works on a FinFET deck** (issue #7808, 2026-11-24, additive —
  `klt sta` `schema_version` unchanged; only the wording of an existing
  string changes): the hint on a name-mismatched SPEF told the caller to
  re-run `klt extract` with `--def-net-names` and `--def-pins <routed.def>`,
  but `--def-pins` is refused by name on a FinFET deck (`asap7`) and the
  flag that attaches parasitics to pins, `--def-net-connections`, was never
  named, so following it left every path unannotated. The hint now names
  `--def-net-names`, `--def-net-connections <routed.def>` and the declared
  pins (`--def-pins <routed.def>` on a planar deck, `--pins <A,B,...>` from
  the routed DEF `PINS` section where `--def-pins` is refused). The
  `delay_changed: false` reason now also points at
  `--def-net-connections <routed.def>`, since a SPEF without instance
  `*CONN` attaches nothing to any pin. `klt extract` flag support is
  unchanged.
- **`klt sim` `environment.pdk_revision_comparison` matches the `SOURCES`
  revision token case-insensitively** (issue #6362, 2026-11-24, additive —
  `klt sim` `schema_version` unchanged): the `stamp_sha256` arm already
  ignored case but the `open_pdks <token>` arm was an exact compare, so a
  declared `options.pdk_revision` spelled in a different case than the
  worker's token (e.g. upper-case hex) reported a spurious advisory
  `mismatch` plus a `warning` on a worker that *has* that revision. Both
  arms now fold case. Matching stays otherwise exact: an abbreviated
  revision (a 7-character prefix) is still a `mismatch`, and the advisory
  field still never changes a run's outcome. See `docs/cli/sim.md`.
- The `klt lvs` report category `device.implausible_dimensions` has severity
  `warning` and can appear on either side of a matching comparison (#7494).
- **`klt sim` rejects a malformed `batch.poll_interval_s` /
  `batch.poll_timeout_s` through the error envelope** (issue #7543,
  2026-11-23): the last two `request.batch` seconds knobs still parsed with
  a bare `float()` in `_resolve_batch_config` now go through validating
  resolvers (`sim_batch_job_timeout.resolve_poll_interval_s` /
  `resolve_poll_timeout_s`, beside the sibling `resolve_job_timeout_s`), the
  same early-refusal discipline as every other `batch.*` knob. A
  non-numeric, `bool`, non-finite or negative value — previously a raw
  `ValueError`/`TypeError` traceback past the JSON envelope, or silently
  accepted (`true` read as `1.0`, `nan`, negatives) — is now a documented
  `{"error": {...}}` envelope with exit 1 on both the dry-run and submit
  paths, before any S3 write, carrying the new `error.code:
  "batch_poll_knob_invalid"`; the dry-run runner check re-raises that code
  so a dry run refuses exactly what the submit refuses. `0` stays accepted
  for both and absent keys keep the same defaults. **Additive —
  `schema_version` unchanged:** no success payload field changes, but a
  request that previously "worked" with `true`/`nan`/negative poll knobs
  now refuses.
- **`klt place-and-route` warns on two deck-known gf180mcu power configurations**
  (issue #7311, 2026-11-23): a `request.power` on `gf180mcu_fd_sc_mcu9t5v0`/
  `gf180mcu_fd_sc_mcu7t5v0` that applies `power.connects[].split_cuts`
  (explicitly, or by overriding a preset's `connects`), or whose effective
  `power.tapcell_distance_um` exceeds 15 µm (the libraries' 100 µm default
  included), now adds a `warnings[]` string beginning `gf180mcu deck warning
  (issue #7311)`. The `split_cuts` entry names the applied value and strap
  pair, the seven `klt drc --deck gf180mcu` rule ids it was measured to trip
  (#4301) and that other values are unverified; the tap entry names
  `comp.tap_distance.{nwell,psub}.mv.1`, the effective pitch and whether it is
  the per-library default or a `power.tapcell.distance_um` override (the 15 µm
  limit is read from the deck's own rule table). Both are derived from the
  request alone — no DRC runs inside place-and-route — and go to stderr like
  every other `warnings` entry. **Additive — `schema_version` unchanged:**
  `status`, the exit code and `route_drc_violation_count` keep their meanings
  and no existing field changes, but a full-PDN gf180mcu run's `warnings` is
  no longer `[]` by default; a consumer asserting an exact empty list on such
  a run must expect the tap-distance entry. The `split_cuts` field, the
  presets and the default tapcell pitch are unchanged.
- **`klt version --format json` lists the install's commands** (#7324): the
  payload gains an additive `commands` field — one `{"name", "summary"}`
  object per top-level verb, sorted by `name`, derived from the live parser
  so it cannot drift from what `klt <cmd>` actually accepts. A downstream
  toolchain pin check can now verify which subcommands an install provides
  from the JSON contract instead of scraping `klt --help`'s argparse
  rendering (coupled to argparse's formatting, and silently empty on
  formatting drift — which reads as a pin violation rather than as a broken
  probe). Verbs hidden from `klt --help` are hidden here too; nested
  subcommands are not listed. `--format text`, `klt --version`, and
  `schema_version` are unchanged.
- `klt lvs` adds the warning category `hints.layout_short_nets_applied`
  for each layout-side net group joined at the caller’s request (#5632).

- **Fixed** (#5663): `klt pdk corners`' `devices[].skew` and `klt sim`'s
  `environment.corner_coverage` no longer claim a device flavour sits at its
  typical model when only its include tokens are unchanged. gf180mcuD's
  `06v0`/`06v0_nvt` MOSFETs are now reported `"param"` at `ff`/`ss`/`fs`/`sf`
  (their typical-named sub-libraries consume `.param` values the corner
  sections override; attribution is by consumption, with a name-prefix
  fallback for unresolvable sub-libraries), a differing `.param`
  attributable by neither rule reports the new `"unknown"` value (surfaced
  as `environment.corner_coverage`'s `unknown_devices` key, never folded
  into `unmoved_devices`), and non-device flavours (`fets_mm`,
  `noise_corner`) are no longer listed in `devices[]` at all.
  **Additive-compatible — `schema_version` unchanged:** the
  `devices[].skew` value set grows and `"typical"` narrows per
  docs/json-contract.md's pre-1.0 caveat (the old answer was factually
  wrong about the deck), but consumers pinning on `"typical"` will see
  different output for the same PDK.

- **`klt sim` `options.ngspice_options` accepts `chgtol` and `trtol`** (#7007,
  2026-11-21): the solver-option allowlist gains ngspice's two remaining
  transient tolerance knobs, so a request can carry the common
  `reltol`/`abstol`/`vntol`/`chgtol` quartet and `environment.ngspice_options`
  echoes the run's full tolerance set. Additive; a misspelt key is still an
  application error naming it. `NGSPICE_SOLVER_OPTIONS` moved to
  `klayout_tools.sim_corner_axes` and is re-exported from `klayout_tools.sim`.
  Off-host runners that predate this release reject the new keys with the same
  named error (a loud failure, not a silent drop).

- **Changed** (#5784, breaking — `klt functional-verification` `schema_version`
  2 → 3): the three request-resolved *input* paths the response echoes no
  longer leak the producing checkout's absolute layout. `environment.sdf.file`
  and `environment.initial_state.netlist` are now the hashed
  `{path, scope, sha256}` envelope (`path` relative to the request's repo —
  the #6762 anchor every other envelope of this verb uses — `{"path": null,
  "scope": "external"}` outside it), and `environment.source_defines`
  is retyped from an absolute-path-keyed object to a list of
  `{"source": <envelope>, "defines": {...}}` (`[]` when absent) — an envelope
  cannot be a JSON object key, and a source outside the repo has no path to
  key on. Both response builders (cocotb and Verilog-bench) emit the new
  shape. These three echoed inputs now pass provenance lint. Path *resolution* is unchanged — the engine still
  receives the absolute path (the `$sdf_annotate` shim, the define wrappers)
  — and `--format text` still prints the real absolute paths, via the
  `local_paths` side-channel. Consumers reading these three fields as
  strings (schema-2 evidence) must adapt; completing #4279.

- **`klt extract --deck gf180mcu` resolves marker-scoped MOS capacitors ~2x
  faster on marker-rich layouts** (#6527, 2026-11-20): the bulk-algebra
  resolver #5807 introduced memoized its layer *read* (`region_of`) but not
  the `islands.interacting(region)` claim set, so the same full-island-set
  `interacting()` re-ran once per deck entry per layer — on the gf180mcu
  deck, 248 calls over 21 distinct layers (11.8x redundancy), since the 12
  entries draw their `excludes`/`requires` layers from one small shared set.
  `touching()` is now memoized per layer (a `functools.cache` on the nested
  closure, so the cache is per resolver call, never module-level), and the
  `islands - in_well` complement is hoisted out of the entry loop. Measured
  on the 800-cell flat fixture of `tests/test_extract_scaling.py` with
  `MOS_CAP_MK` (166/5) drawn over the whole array (4800 active islands),
  resolver only, min of 3 runs: 0.994 s → 0.438 s (the issue reported
  1.133 s → 0.562 s), with identical results — claimed entries
  `[0, 2]` (`cap_nmos_03v3`, `cap_pmos_03v3`), `remaining` empty,
  `recognised` 4800, `dropped` 0. Layouts drawing no MOS-cap marker are
  unaffected (#5807's empty-marker short-circuit skips the entry loop
  before `touching` is ever called); this is a constant-factor saving on
  the marker-rich path, which #5807 already made linear. A differential
  test (`tests/test_extract_scaling.py`) pins result identity against an
  unmemoised reference over a marker-rich fixture — no polygon may move
  between entries. No JSON-contract change.
- **`klt gen mos_array` rejects an sg13g2 ring opening that would draw a
  sub-rule pSD notch** (#6790, additive — a new `GenError`, no
  `schema_version` bump): the guard-ring opening was validated only against
  the generic 0.4 µm same-layer floor, but the tap ring's pSD implant
  extends 0.18 µm into the opening from each cut face, so the drawn pSD
  opening is the snapped cut width minus 0.36 µm and a request below ~0.67 µm
  could draw a DRC-dirty `psd.space.1` (0.31 µm) notch. Where the cut faces
  snap decides the outcome near the boundary: on the default 0.001 µm grid,
  at offset 0, `ring_gap_um=0.66` draws 0.300 µm (rejected) and `0.665` draws
  0.310 µm (accepted), while `0.665` at `ring_gap_offset_um=0.0025` draws
  0.305 µm (rejected). The drawn opening — snapped and margin-inset on the
  PCell's own drawing grid, then converted to the output stream's database
  unit, and checked against the curated deck's own rule — is now validated
  before GDS is written (a tech LEF declaring `DATABASE MICRONS 2000` changes
  the output grid but not the PCell's); the error names `ring_gap_um`, the
  rule, and the remedy. Closed-ring, ring-less, PFET, and standalone
  `guard_ring` requests are unchanged. Other PDKs and `diff_pair` are
  deliberately untouched (out of #6790's scope).

- **Added** (#6614, `klt gen diode`; additive — no `schema_version` bump):
  the `diode` generator now runs on gf180mcu. `voltage_class` accepts
  `"06v0"` there (the `Dualgate` 6V flavour, the only one the curated deck
  recognises); `kind="n_psub"` extracts as `diode_nd2ps_06v0` and
  `"p_nwell"` as `diode_pd2nw_06v0`, both DRC-clean and LVS-matching. An
  *omitted* `voltage_class` now resolves to the PDK's own flavour (still
  `"05v5"` on sky130, so sky130 output is unchanged); naming the other
  family's flavour is a `GenError`. The declared `voltage_class` default stays
  `"05v5"`, so on gf180mcu `klt gen --list` shows a default that is not the
  one applied. The `Dualgate` and `Nwell` margins are not deck-verified.

- **`klt sim` complex-vector save-mode refusal names the waveform-limiting
  remedy** (#6749, 2026-11-19): an AC request combining
  `options.complex_vectors` with `options.save_mode: "netlist"` was refused
  before launch, but the message only said to omit `options.save_mode`, so a
  caller following it literally accepted a waveform of every node. The
  refusal now also directs the caller to `options.save_vectors` with each
  requested complex vector listed there, and spells out the corrected
  options for the request (e.g. `{"complex_vectors": ["v(out)"],
  "save_vectors": ["v(out)"]}`). Message-only: the refusal still fires
  before launch and no JSON field moves. Docs: `docs/cli/sim.md`'s "Complex
  AC vectors" section.
- **`klt mcp serve` tool descriptions for `klt_sim_merge` and `klt_sim_plan`
  link to their manual sections** (#6793, 2026-11-19): both descriptions ended
  in `(CLI docs: …/docs/cli/sim-merge.md)` / `…/sim-plan.md`, pages that do not
  exist. They now point at the "Merging per-request reports" and "Planning
  shards" sections of `docs/cli/sim.md`; every other tool's link, including
  `klt_sim`'s plain `sim.md`, is unchanged. Description text only: no tool name,
  input schema or JSON field moves. A test now checks every catalog docs link
  against the checkout, fragment included.
- **`klt sim --resume` no longer refuses a sharded resume that has fewer
  outstanding units than `--hosts`** (#6685, 2026-11-18): after `--resume`
  reused finished shards, the replacement dispatch still asked for the
  originally requested fleet size and tripped the `remote.hosts (N) exceeds
  the number of units to dispatch (M) -- an idle fleet member would still be
  billed` refusal, stranding a half-finished sweep (e.g. `--hosts 2` with one
  shard collected and one lost). A resume that reused units now caps the fleet
  at the units still outstanding; a fresh run (or a resume that reused nothing)
  with `hosts` above its unit count is refused exactly as before. No JSON field
  changes.

- **`klt gen mos_array`'s auto tap ring now meets gf180mcu's native
  medium-voltage well/Dualgate rules** (#6503, 2026-11-18): a `pfet` +
  `medium_voltage` array's ring Nwell was sized off the ring's *nominal*
  outer box, so on the emitted GDS it enclosed the drawn `Comp` edge by only
  0.15um -- 10nm short of the `gf180mcu.drc` runset's `DF.4d_MV` (0.16um
  Nwell overlap of NCOMP) at the default `ring_padding_um`, a further
  manufacturing-grid step short on off-grid paddings (also tripping
  `nwell_OFFGRID`), while the
  core-anchored `Dualgate` marker traded `DV.6` (0.24um enclose COMP) for
  `DV.7`/`DV.3` inside a 1.05..1.28um rule-swapping window no padding
  sweep could monotonically escape. The ring's well is now grown from the
  ring's final grid-snapped edge (the same snap-then-grow discipline
  `_insert_implant_ring` uses) by an MV-gated 0.16um margin, and the marker
  grows to enclose that same edge by `DV.6`'s 0.24um -- clearing
  `DF.4d_MV`/`DV.6`/`DV.3`/`DV.7` at every padding from 0.5 to 2.0um while
  keeping non-medium-voltage and non-gf180mcu arrays unchanged, including at
  off-grid paddings (the snap-then-grow well is applied only to the
  gf180mcu medium-voltage case).
  Ringless MV pfet tap pads also need `DF.4d_MV`'s 0.16um well margin:
  their well grows 0.01um per side, with pads and marker unchanged.
  An nfet MV ring gets the marker growth too, and still draws no Nwell.
  Other families resolve no ring margin; 3.3V-only gf180mcu rings and
  tap pads keep their 0.15um default.
- **`klt deck info` reports `enforced_rule_count`, and labels a curated
  deck's hash truthfully** (#5843, 2026-11-17): each entry gains an additive
  `enforced_rule_count` field — how many rules the deck's curated DRC rule
  table enforces, the same count as the `rules:` header of `klt deck rules`
  — so a provenance row built from `deck info` alone can state deck
  coverage, not just its `NOT ENFORCED` remainder. It is `null` (present,
  never omitted, never `0`) for a deck with no curated rule table
  (`asap7`), keeping "enforces nothing" distinct from "has no rule table".
  Text output prints `enforced_rules: N` directly above the existing
  `NOT ENFORCED` line, and for a deck whose `provides` includes
  `curated_drc` (sky130, gf180mcu, sg13g2, sg13cmos5l) relabels the deck
  source hash `deck content_hash (extraction + curated DRC rule table)` — the pin
  covers the primary module and its declared rule sources, so the hash is the identical value `klt deck
  hash` and `klt deck rules` report and `deck info` alone is sufficient for
  a provenance citation. `asap7`'s two-artifact rendering is unchanged. The
  JSON field name `content_hash` does not change; `schema_version` stays
  `1`.


- **`environment.netlist_identity` no longer truncates cards that use KLayout
  `$N` anonymous-net names** (#5438, 2026-11-18): the normaliser behind `klt
  sim`'s netlist identity cut every line at the first whitespace-preceded `$`
  or `;`, so `X$1 $3 $4 inv` and `X$1 $7 $4 nand` both collapsed to `x$1` —
  two different circuits shared one identity, and `expect_netlist_identity`
  passed when it should have refused. Normalization now strips inline comments
  with the shared `_spice_text` rule (everything from the first `;`, or from
  the first `$` that is a whole whitespace-delimited token; a `$` that only
  begins a token, such as the `$3` of `X$1 $3 $4 inv`, is a net name and
  survives; `R1 a b 1k; load` now matches
  `R1 a b 1k`). **Identity stamps can change** for netlists whose bytes did
  not move: a stored `expect_netlist_identity` from an older version that now
  mismatches fails loudly with the existing mismatch error; refresh it from a
  report generated with the corrected version. `klt sim --check` diagnoses
  the case (raw `sha256` match + identity mismatch) as
  `normalization_changed`. The stamp format and JSON fields do not change.
  Docs: `docs/cli/sim.md`'s "`environment.netlist_identity`" section.
- **`klt extract` now extracts a net labelled `nc_<name>` instead of failing
  the netlist write** (#6732, 2026-11-18): KLayout's stock SPICE writer throws
  `Unexpected text after numeric value` from `Netlist.write` for any net whose
  name *starts with* lowercase `nc_` unless the rest is a number (`nc_a`,
  `nc_ab`, `nc_A`, `nc_a,vss` failed; `nc_1`, `NC_a`, `nca`, `a_nc` did not), so
  `klt extract` exited 1 with a header-only SPICE file, no report, and a message
  naming neither the label nor the net. Only that one writer error now takes a
  fallback: the affected nets are written under an unused placeholder prefix and
  `nc_` is restored in the written SPICE, so the `.SUBCKT` pin and every device
  terminal carry the layout's own label (the writer's usual escaping, such as
  `-` → `\x2d`, still applies) and `nets[]`/`devices[]` in the JSON report are
  unchanged. Netlists that wrote before are written exactly as before, and any
  other write error keeps its own message. Not covered here: the separate
  `--subcircuit` slice write still fails the same way for such a label, and the
  `klt lvs` and runset-SPICE writers use the same writer setting and were not
  changed.
- **`klt sim --backend batch`: a grid where every unit fails to converge now
  says where to look** (#6720, 2026-11-18). When every unit (at least two) of a
  `batch` run errors with `singular_matrix` or `nonconvergence`, the report's
  top-level `diagnostics[]` gains one `batch_convergence_all_failed` warning
  that quotes the worker-reported fields to compare with a `--backend local`
  run (`engine_build_comparison.status`, `ngspice_init.source`/`.sha256`,
  `omp_num_threads`, and `environment.ngspice_options`) and names a one-corner
  canary. Additive only: no existing field changes, nothing is emitted when any
  unit is ok, on another backend or for other codes, and no new flag or
  worker-side `--dry-run` is added (`--dry-run` still never contacts the
  worker). The code is report-level and registered in `DIAGNOSTIC_CODES`, so
  `options.fail_on_diagnostic` accepts it but it never matches (a no-op).
  Docs: `docs/cli/sim.md`'s "Transient convergence differs between local and
  batch".

- **`klt extract --deck gf180mcu` no longer scales quadratically with device
  count on flat arrays** (#5807, 2026-11-17): the gf180mcu MOS-capacitor
  recogniser (#2919, dfc9ae034) walked every `active` island and ran one
  full-layout `interacting()` per island per marker/implant layer, and
  `klt extract`'s unsupported-device diagnostic re-ran that walk plus a
  second per-island flavour sweep (#4587) — so an ~8k-cell flat SRAM array
  went from 202 s on v0.5.0 to unfinished after 1831 s on v0.8.0, with the
  cost attributed to `device_extraction`. Both paths now resolve their claim
  sets with bulk island-set region algebra (one `interacting()` per layer
  over the merged region, first-claim-wins preserved by an ordered entry
  sweep), and the per-gate flavour split only visits islands touching the
  flavour marker. Equivalence with the per-island form: merged islands are
  mutually disjoint, so `&`/`-` between island unions stay island-granular,
  and the ordered entry sweep with a cumulative `taken` union reproduces
  first-claim-wins exactly; the gate predicate keeps its area-overlap
  semantics (`island & poly` non-empty) by testing islands against
  `poly & islands` — the overlap fragments, disjoint islands sharing none —
  rather than `poly` itself, whose mere edge-touch would widen it to a touch
  test; empty `requires` layers claim nothing and empty `excludes` layers
  are a no-op, matching the old `touches()` predicate. Extraction output is
  byte-identical: the netlist (and its normalized hash) is unchanged on
  plain and marker-rich fixtures. The previously unattributed
  unsupported-device block is now timed as its own
  `timing.stages.unsupported_devices` key (additive; no `schema_version`
  bump). A 4x-larger flat array now costs ~4x the recognition block instead
  of ~16x (`tests/test_extract_scaling.py`).

- **`klt extract` gf180mcu deck: an SB.10-compliant (SAB-enclosed) poly
  resistor now extracts as a two-terminal device instead of silently
  vanishing** (#5889, 2026-11-17). The DRM's own SB.10
  (`poly2.enclosing.sab.1`) *mandates* that Poly2 extend >= 220 nm beyond
  every SAB edge, so a DRC-clean `ppolyf_u`/`ppolyf_u_1k` drawing carries an
  unmarked 220 nm Poly2 band around the recognised body on every side; that
  band wraps the body and merged both contacted leads into ONE terminal
  component, so `DeviceExtractorResistorWithBulk` found a single contact
  region ("Expected two polygons on contacts interacting with one resistor
  shape") and formed no device — the device count dropped (29 -> 27 on the
  issue's block layout) while `klt drc` stayed clean. Both poly entries now
  declare the new `ResistorDevice.terminal_enclosure_um=0.22`:
  `_resolve_resistors` narrows the terminal region to the Poly2 within
  220 nm of Poly2 drawn *beyond* the mandated band (each lead plus its
  channel through the band) and severs the band's side flanks from the
  terminal conductor's connectivity, so each lead lands on its own net and
  the extracted L/W/R are exactly the marked body's own geometry (6.0
  squares -> 2100 Ω at 350 Ω/□ on the reproducer). A drawing with no band
  (exact-body markers, the pre-#5889 fixture style) extracts bit-for-bit as
  before; a halo that is itself a conductor path around the body still
  forms no device. Other decks are untouched (the field defaults to `0.0`).
  The gf180mcu deck hash changes (the two poly entries gain the new field),
  so a consumer pinning `provenance.deck.content_hash` for gf180mcu re-pins
  to the value reported by `klt deck resolve --deck gf180mcu --version 0.10.0`.
  No JSON field added or removed; `schema_version` unchanged.

- **Changed** (#5640, grading rule — new `signoff --manifest` reason): an
  item-1 envelope that enumerates attested members but binds only its
  inventory (the pre-0.9.0 producer's `provenance.input` shape, no
  `provenance.input.paths`) now grades `unmet`/
  `provenance_narrower_than_attested` instead of `met`, with `detail`
  naming the breadth gap (`missing`, `attested_members`, `bound_paths`).
  The floor is derived from the envelope's own `attestation.checks[]`, so
  #4764's `paths`-binding envelopes are unaffected, as are hand-written
  envelopes without an `attestation` block, attestations listing no
  `present` check, and items 2, 8, 9 and 10 (single-artifact binding by
  design). **A committed pre-0.9.0 item-1 envelope flips `met` -> `unmet`;
  the remedy is one re-attest with klt >= 0.9.0 plus the manifest re-pin.**
  No `schema_version` bump: a new value in the existing `reason` enum, the
  same additive class as #2718's `unanchored_evidence`/`wrong_item`.

- **`klt signoff`: a declared-but-never-checked evidence hash is now
  disclosed** (#6403, 2026-11-17). A `generic`/`model-run` envelope that
  records `provenance.input.content_hash` but names nothing verification
  can answer — no usable `provenance.input.path`, or a `paths` set that
  never answered (malformed, empty, or on a `model-run` envelope, whose
  set is not member-verified) — has that hash silently never re-hashed:
  its `met` citation rendered `input_verified: null`
  identically to an envelope declaring no hash at all. Those citations now
  carry the additive `input_verified_note: "declared_hash_unbound"`
  (`input_verified` unchanged at `null`, no item verdict moves, no
  `schema_version` bump), and `--format text` prints an
  `input note: declared_hash_unbound -- …` line under the `input:` one.
  A well-formed `paths` set answers through its members and never carries
  the note. Documented in `docs/cli/signoff.md`'s `input_verified` table
  and the generic-evidence section, and in `docs/json-contract.md`'s
  `provenance.input` notes.

- **`klt signoff --attest` inventory path lists accept `{"glob":
  "<pattern>"}` members** (#5614, 2026-11-17): a `sources` (item 1) or
  `hygiene` (item 10) entry may be a glob object instead of a literal path,
  expanded at attest time to the **git-tracked** files matching it (never a
  filesystem walk, so the envelope stays byte-deterministic across hosts).
  Each expanded member gets its own `present` check and hash, so the
  previously-undetectable case — a file added to a covered directory after
  the envelope was committed — is now drift: `--attest --check` re-expands
  and exits non-zero. A zero-match glob, a glob colliding with a literal
  entry, an absolute/`..` pattern, a symlinked member, and a glob in a
  `schema_version: 1` inventory are all refused; inventory schema version 2
  carries the new form and this build reads `{1, 2}` (a v1 inventory attests
  byte-identically to before).

- **`klt drc` no longer files an `ongrid` marker under a clean child cell**
  (#6447, 2026-11-17): `ongrid` runs on the merged layer, so a top-level shape
  with an off-grid edge overlapping an on-grid child put a T-vertex on the
  child's boundary, and bounding-box containment attributed that marker to the
  child (`source_cell`/`source_path`) -- misfiling a block that drew nothing
  off-grid, and letting a `--waivers` entry for that child hide it. A native
  physical-layer `ongrid` marker is now attributed to the one placement whose
  own source edges supply the offending coordinate(s) at that point (a
  horizontal edge supplies Y, a vertical edge X, in checked-cell coordinates,
  placements told apart by transform), and both fields are `null` when that
  evidence is absent, conflicting (overlapping placements, or X and Y from
  different placements) or unprovable (a diagonal edge through the point). A
  child's own corners, and T-vertices its own edge supplies, keep their
  attribution. Detection is unchanged: the same markers at the same
  coordinates, and no JSON field or `schema_version` change. Spacing,
  enclosure and other rule kinds, and derived-layer rules, keep the
  bounding-box rule. The attribution code moved to
  `klayout_tools.drc_attribution` (`drc._attribute_to_instance` still resolves).

- **`klt sim --resume` harvests a retained shard map before dispatching**
  (#5775, 2026-11-17): a sharded `batch` run keeps `batch-shards.json` even
  without `--resume` (issue #3896), but `--resume` only ever read
  `checkpoint.json` -- which a run without `--resume` never writes -- so
  resuming a partial sharded run reported `resume: reused 0 checkpointed
  corner(s)` and re-submitted every shard as a new job, re-billing the units
  that had already passed. `--resume` now harvests the map first: each
  recorded shard's remote `status.json` is read once (never waited on, never
  launched), a terminal shard is collected through the plain attach
  machinery, and its units are recorded into the checkpoint and counted in
  the `resume: reused N` summary; only unlaunched/unfinished/failed shards
  are submitted again. A map written for a different request still refuses
  with `error.code: "resume_fingerprint_mismatch"`. Shard map entries now
  also record their ordered unit ids (`units`, additive), so a later harvest
  or `--attach` can recover a job's units without re-deriving the partition
  that minted it. `--resume` alone is now enough for the
  `environment.remote.resumable: true` recovery the report advertises;
  `--attach <map> --collect-partial` remains the non-blocking form.
  Harvested reuse is reported in `environment.resume.resumed_corners`,
  not as `environment.remote.fleet[]` entries with `resumed: true`;
  `fleet[]` lists only shards dispatched after the harvest. A zero-unit
  off-host corner request now returns `status: "not_checked"`, empty
  `corners`, and no `environment.remote` instead of submitting a billed
  job, even without `--resume` (#6540).

- **`klt drc --engine klayout`: `provenance.klayout_version` names the binary
  that ran the deck, not klt's own pip wheel** (#5660, 2026-11-17): the
  standalone `klayout` application `--engine klayout` launches and the
  `klayout` wheel inside klt's own environment are separate installs, but the
  envelope recorded the wheel's version for a deck the application ran -- so a
  committed report misnamed its engine whenever the two diverged, and
  `klayout_version_mismatch` fired (with a `--with klayout==` remedy that
  cannot reproduce the run) on decks whose engine *was* the tested version.
  The binary's own `-v` version is now probed exactly once per run and
  recorded as `klayout_version` -- tracking `--klayout-binary`/
  `$KLT_KLAYOUT_BINARY` -- with the mismatch advisory and its stderr warning
  computed from that same value (the warning's remedy names the application,
  not the wheel). The wheel's version survives as the additive
  `provenance.klayout_module_version`, and `environment.klayout_binary`
  (previously emitted only under an override) now records the resolved binary
  on every `--engine klayout` run, as an absolute path where resolvable. A run
  with no `--min-klayout-version` still probes but fails *soft*: an
  unresolvable probe records `klayout_version: null` instead of failing; with
  a floor declared, probe failures stay fatal exactly as before.
  `--list-rule-categories --engine klayout` records the same fields.
  `--engine curated`, `klt lvs` and every other provenance caller are
  byte-identical (the wheel genuinely is the engine there), and `klt drc
  --check` in cheap mode is unaffected (it compares content hashes only).
  `klt drc --check --rerun` excludes both new fields
  (`environment.klayout_binary`, a host-local path, and
  `provenance.klayout_module_version`) from its drift diff, and -- because the
  change also redefines the input of `provenance.klayout_version_mismatch`
  (wheel before, binary after) -- reports that flag in `not_compared`, not as
  drift, when the committed report predates the change. A report committed
  before this change therefore still re-runs as `match`, including on a host
  where the wheel and the binary disagree. Between two post-change reports
  (and for `--engine curated`) the flag is compared as before. No
  `schema_version` bump: both fields are additive and
  `provenance`'s `$defs` block is `additionalProperties: true`.

- **`klt extract --report-parasitics slim` slims the JSON `parasitics`
  report beside a `--spef` file** (#5816, 2026-11-17): `--spef` and the
  JSON report describe the same measurement twice — the SPEF's
  `*CAP`/`*RES` rows are a verbatim translation of `parasitics.nets[]`, and
  each coupling capacitor appears in the JSON once from *each side of the
  pair* — so a caller who wants the complete measurement and a committable
  report had to commit the same numbers in two formats (~94% of a ~4 MB
  report was `parasitics.nets[]`, almost all of it SPEF-carried data or one
  constant repeated per net). The new `--report-parasitics {full,slim}` flag
  (default `full`, byte-identical to the pre-#5816 output; request-form
  field `report_parasitics`) drops from each `nets[]` entry the data the
  SPEF beside it already carries (`coupled[]`, `hub_net`, and the
  empty/constant lumped-model `terminals`/`segments`/`pin_order` and
  `integrity` sub-keys — populated distributed-ladder fields and real
  integrity findings are kept), and adds `parasitics.report_shape: "slim"`
  plus a `parasitics.coupling_by_layer_pair` histogram that counts each
  capacitor once per layer pair it spans, including same-layer coupling.
  `slim` requires `--spef` (a clean `ExtractError`
  otherwise); a slim run's SPEF and written SPICE are byte-identical to a
  full run's. No `schema_version` bump: the default shape is unchanged and
  every new field is additive.

- **`klt functional-verification`: the response records a shared `provenance`
  block, and a signoff `content_hash` pin binds the RTL, not the report's
  bytes** (#5550, 2026-11-17): the response carried no `provenance` key, so a
  `klt signoff` manifest citing the report as item 5/7 evidence could only
  hash-pin it through the #4893 evidence-file re-hash — binding the report's
  own bytes, blind to any RTL edit underneath it, with command-backed pinned
  citations grading `unverifiable_provenance`. The response now carries the
  shared block: `provenance.input.content_hash` (role `source`) digests
  `request.sources` as resolved *before* the SDF/initial-state shims,
  escaped-divider renames, and scoped-define wrappers are substituted, using
  the same content-only combined scheme `klt
  synthesize`/`klt equiv` record — so the digest is byte-identical for the
  same RTL under a different checkout path or `-o` directory, excludes the
  cocotb testbench, the SDF, and every generated wrapper, and the report
  joins `_provenance_consistency`'s per-role cross-check against
  `synthesize`/`equiv` citations over the same sources. `options.from_synthesize`
  runs record `input: null` (their netlist is already pinned by
  `from_synthesize.netlist_sha256`). Grading change, disclosed: a pinned
  citation now compares against the RTL digest; the `evidence_file` basis
  applies only where the envelope has no `provenance.input` — a legacy
  envelope with no `provenance` key, or an `options.from_synthesize` report
  (which keeps the #4893 file-bytes binding it always had; a command-backed
  pin of one stays `unverifiable_provenance`, with a note naming that cause)
  — so a manifest pinned under #4893 (the report's byte hash) grades
  `stale_evidence` against a new report that records a source digest —
  re-pin against `provenance.input.content_hash`. No
  `schema_version` bump: the block is additive by contract.

- **`klt signoff --repin -o FILE` is now a usage error instead of a silent
  no-op** (#6147, 2026-11-17): `--repin` exited `0`, printed the envelope to
  stdout and never created `FILE` — the one mode that dropped a flag the user
  typed, while every other `klt signoff` mode honours `-o`. `-o`/`--output`
  now joins `--fleet`, `--attest`, `--check` and `--describe-grader` among the
  forms `--repin` refuses by name (exit `2`, before the manifest is read or
  rewritten). `--repin` still writes no output file; the JSON envelope is on
  stdout as before. The other report/attest inputs `--repin` ignores
  (`--tiers-doc`, `--inventory`, `--input`, `--allow-generator-exec`,
  `--generator-approvals`) are unchanged.

- **`klt signoff --repin` re-pins a block manifest's stale `content_hash`
  entries** (#5527, 2026-11-13): after an attestation inventory changed,
  `klt signoff --attest` regenerated the envelope but the manifest's pin
  still named the old input hash, so the next `--manifest` run silently
  graded the item `unmet`/`stale_evidence` — and the only fix was a hand
  edit of JSON. `klt signoff --repin --manifest <file>` now rewrites those
  pins in place from the evidence they name. It rewrites a pin **only** when
  the grader re-derived the live hash from the artifact itself
  (`input_verified: true`) — the gate is that flag, never the evidence
  kind, so a `drc`/`lvs`/`extract`/`sim` pin is re-pinned too whenever its
  artifact resolves. A stale pin it could not re-verify (for example a `drc`
  report whose named layout does not resolve here, where the pin is the
  manifest author's independent claim about which revision was checked) is
  left intact and reported as skipped, and an entry that pins nothing is
  never given a pin.
  A manifest with nothing to re-pin is not written at all. The JSON payload
  (`schema_version: 1`) lists one record per changed and per skipped entry;
  `--repin` requires `--manifest` (not `-`) and is a usage error combined
  with the envelope `<file>` arguments, `--fleet`, `--attest`, `--check` or
  `--describe-grader`. See
  [`docs/cli/signoff.md`](docs/cli/signoff.md)'s "Re-pinning a stale hash"
  section.

- **`klt gen-compose` label-derived-port landing search (`ports_from_labels`
  `access`) rejects a same-net notch (#5608)**: a landing pad wider than the run
  it lands on protrudes past it, and the merged polygon's concave gap —
  net-agnostic and intra-polygon to the deck's `space` rule — is a real
  `met*.space.*` finding the search used to certify as legal. Every pad layer of
  the ladder is now also notch-checked at its own pad size and spacing
  (`self_notch`, a new category in the no-legal-landing error's per-category
  counts), so the search can no longer certify a point `compose()`'s own #1520
  self-notch check (or signoff DRC) later rejects. `derived_ports[].landing`
  gains an additive `pad_sides_um` map (`"layer/datatype"` -> pad side
  certified) so a caller drawing the ladder itself draws exactly the checked
  footprint. `schema_version` is unchanged.
- **`klt lvs` names the preparation stage if its KLayout worker exits early**
  (#5630). The stderr diagnostic identifies layout resolution, FinFET bulk
  join, layout flatten and FinFET combine, or reference read. The CLI exits 1
  with empty stdout. With `--format json`, the stage is in `error.message`.
  See `docs/cli/lvs.md` for the original routed ASAP7 crash and the measured
  no-reproduction cases.
- **`klt signoff --attest 2` inventories can pin the generator's input files**
  (#5724, 2026-11-17): an item-2 inventory may declare `inputs`, a non-empty
  list of repo-relative paths. Each becomes a hash-pinned `{"check": "present",
  "role": "input"}` entry (path order, after the built-in checks, before the
  `role: "audit"` commands; a missing input fails the envelope, exit `3`) and a
  role-tagged member (`"role": "stream"` / `"input"`) of
  `provenance.input.paths`, bound by the set digest in
  `provenance.input.content_hash`. Editing an input with the stream untouched
  grades the manifest row `unmet` / `stale_evidence` and makes `--check` report
  drift even when every command is `local_only`. `checks` is now optional when
  `inputs` is declared (an inventory declaring neither is refused). Additive;
  an envelope without `inputs` is byte-identical. **Pin change:** an envelope
  that declares `inputs` reports `provenance.input.paths` instead of
  `provenance.input.path`, so a manifest citing it must re-pin. No grader
  change. Docs: `docs/cli/signoff.md`, "Pinning the generator's inputs".
- **`klt power` judges EM on a split arm's cross-section, not row by row**
  (#6449, 2026-11-17, additive — no `schema_version` bump): where two arms of
  one merged polygon join, the mesh's vertex grid cuts the wider arm
  lengthwise into parallel rows, and a pad/load snapping to one node can put
  the whole port current through a single row against a *row-width* limit —
  an over-limit `em_verdict` finding on metal whose true cross-section
  density is within limit. For each cut perpendicular to the flow, the
  signed sum of the crossing branches is now compared against
  `current_limit_a_per_um *` the contiguous conducting width, when the cut's
  branches tile all the polygon's metal there and every member has a solved
  current and a limit (never across a gap, layer or polygon; a true narrow
  neck keeps its own width). `em_verdict` entries judged this way gain
  `basis: "cross_section"`, `width_um` and `section_edge_ids`; every other
  entry (vias, rectangular rails, edges on no eligible cut) is byte-identical
  to before, and `coverage`/edge counts are unchanged. A cross-section can
  relax a per-row finding, never tighten one, so a layout that failed only
  because of the row split now passes while a real over-limit still fails.
  Distributed pad/load injection and the IR solver are unchanged.
- **`klt gen --pdk-pcell` refuses `--cell-name` equal to the vendor PCell's
  own name** (#6128, 2026-11-17): the vendor child keeps its own name (no
  `<cell-name>__core` rename), so an equal `--cell-name` made KLayout
  uniquify the **top** to `<name>$1` while the report still said
  `cell_name: <name>` — the stream's top cell silently differed from both
  the flag and the contract field. The request now fails before anything is
  written, with an application error naming the collision and the flag. The
  default (`<cell>_0`) and every non-colliding name behave exactly as before.
- **`klt env-provenance lint-envelope --json-stream` lints concatenated JSON
  document streams** (#5887, 2026-11-17): each FILE argument is parsed as a
  single JSON document, so a file holding several whitespace-separated
  documents (e.g. one `json.dumps(...)` printed per record) failed with
  `Extra data` / `... is not valid JSON` -- indistinguishable at the CLI
  surface from a corrupt file, leaving such repositories no `lint-envelope`
  validity gate. The new opt-in `--json-stream` flag reads each FILE as one
  or more whitespace-separated JSON documents (`raw_decode` walk; no
  separator required between documents, bare strings/numbers allowed -- a
  document stream, not JSON Lines) and runs the lint over every document;
  per-document findings gain an additive 0-based `document` key, `field`
  stays relative to its own document, and the text report names the index
  (`FILE[i]: field: match`). Default mode is unchanged: single-document
  parse, no `document` key, exit `1` on a concatenated stream. A truncated
  or corrupt document anywhere in the stream, or an empty/whitespace-only
  FILE, is still exit `1` under `--json-stream` -- never a silent clean
  verdict. No `schema_version` changes.
- **`klt-pdk.json` liberty lists merge on field-equal headers, and header
  conflicts are named** (#5625, 2026-11-17): a `liberty` corner's list of
  cell-group `.lib` files was compared as one whole header string, so a real
  vendor split (e.g. ASAP7 `asap7sc7p5t_28`) whose per-file headers differ
  only in the `date` timestamp was refused with an opaque "Liberty headers
  differ". The comparison is now field by field: the `library (<name>)` name,
  lexical comments, and the free-text `date`, `revision` and `comment`
  attributes are ignored; any other differing field (units,
  `operating_conditions`, `default_max_transition`, ...) raises an error
  naming the field and both files' values, and a field present in only one
  file is reported as missing. Additive: merges that used to fail now
  succeed; the merged output, template union, duplicate-cell check and cache
  paths are unchanged.
- **`openroad` Docker wrapper keeps `/tmp` mounted when `$TMPDIR` differs**
  (issue #5878, 2026-11-17): the wrapper `scripts/install-openroad-docker.sh`
  writes, mounted only `${TMPDIR:-/tmp}`, so while `$TMPDIR` was unset (or
  `/tmp`) that mount incidentally made `/tmp` visible as a whole — but the
  moment a caller exported any other `TMPDIR` (this fleet's daemon exports
  one for every child process), `/tmp` stopped being mounted and an input
  under `/tmp` failed inside the container with an opaque
  `[ERROR STA-0340] cannot open '<path>'` for a file the caller could read
  on the host. The wrapper now also mounts `/tmp:/tmp` whenever `$TMPDIR`
  resolves to anything else (skipped when it equals `/tmp`, including
  trailing-slash forms like `/tmp/` or `/tmp//`, since docker rejects a
  duplicate mount point). Hosts with an older wrapper should re-run
  `scripts/install-openroad-docker.sh` to upgrade it in place.
- **`klt sim --dry-run` validates batch request settings and runs the
  batch ceiling/split plan** (#5674, 2026-11-17; widened by #6437,
  2026-11-18): the single-request batch dry run now reaches the same
  `plan_batch_job` the submit path runs, so a request the fleet would
  refuse is refused by the dry run with the submit path's own
  `error.code` and message — `batch_max_units_per_job_invalid` for a
  malformed `batch.max_units_per_job` or one combined with
  `job_ceiling_check: "enforce"` (both used to dry-run clean), and
  `batch_job_ceiling_exceeded` for a request whose bound exceeds
  `max_job_seconds` under `"enforce"` (never checked on this path at
  all). The dry run now checks `batch.job_ceiling_check`, `max_concurrent_jobs`,
  `runner_version_check`, `max_job_seconds`, `capacity_wait_s`,
  `capacity_retries`, `job_timeout_s` and `interrupted_grace_s` before
  resolving fleet configuration. Malformed values produce the submit path's
  existing error code and message even without a provision script or bucket.
  Polling values (`poll_interval_s`, `poll_timeout_s`) are parsed only after
  both resolve, so malformed polling values can still dry-run as valid on an
  unconfigured host. The dry-run report gains an additive `job_ceiling` field — the
  `environment.remote.job_ceiling` name and shape, including
  `split`/`effective_hosts` when a split mode is active — present only
  when a batch configuration resolves on this host. The warn / serial-bound (#4982) /
  split stderr notices print as a submit would print them. `hosts` keeps
  its meaning (the request's `remote.hosts`; the planned shard count is
  `job_ceiling.effective_hosts`, never a redefinition), and `--format
  text` prints a `batch plan:` line with the unit count and planned job
  count. `schema_version` is unchanged; the field is additive.
- **Added** (#5850): an item 9 `testbenches` entry may declare `depends_on` —
  repo-relative paths the bench depends on (a helper it imports, a model
  card it includes) — and each declared dependency is hashed into the
  envelope as its own `present` check (role `testbench_dependency`,
  carrying its bench), so editing a helper a shipped testbench depends on
  is caught by `klt signoff --attest 9 --check` (exit 3) instead of
  passing green. Member binding stays shallow — undeclared dependencies
  are not resolved — and every member now emits a passing
  `dependency_binding` check recording how many edges it declared, so the
  envelope says whether binding happened instead of implying completeness.
  A dependency may be shared across entries (and may itself be an
  inventoried member); a repeat within one entry is refused (exit 1).
  An envelope committed before this change no longer reproduces under
  `--check` (every member now emits the `dependency_binding` disclosure
  row that older envelopes lack), so it is drift until re-attested once:
  run `klt signoff --attest 9 --inventory <inv> -o <envelope>` and commit
  the new envelope. Additive; `schema_version` unchanged. First ships in
  `klt 0.10.0` (which refuses `depends_on` as an
  unknown field).
- **Behaviour change for consumers locating `klt synthesize` artifacts by
  path: they moved from flat `.klt/synthesize/` to
  `.klt/synthesize/<run_id>/`, and the response now carries `run_id`**
  (#6228, 2026-11-17; the layout itself shipped with #2119): since #2119
  each invocation exclusively creates its own directory beneath the request
  file's `.klt/synthesize/`, so the artifacts that previously landed flat at
  `<request-dir>/.klt/synthesize/<hdl_toplevel>_synth.v` and
  `.klt/synthesize/synth_<hdl_toplevel>.ys` are now written at
  `<request-dir>/.klt/synthesize/<run_id>/<same names>`. The response
  carries that run's `run_id` (additively; a caller-supplied `run_id`
  request key also exists and exclusively reserves the directory), and all
  existing `{path, scope}` fields still point at this invocation's files —
  including the `{"path": null, "scope": "external"}` shape an
  out-of-repository request reports, where the artifacts are still at
  `<request dir>/.klt/synthesize/<run_id>/`. A flow driver that resolves
  its netlist by the old documented flat path now fails to find it, and one
  that globs `.klt/synthesize/` newest-first can silently pick up a previous
  run's netlist; resolve via the response's paths or `run_id` instead,
  never by newest-mtime globbing. There is no mutable `latest` alias, by
  design — it would reintroduce the cross-run ambiguity the per-invocation
  isolation fixed; a pipeline that needs a stable path should set
  `outputs.dir`. See
  [`docs/cli/synthesize.md`](docs/cli/synthesize.md)'s
  "Artifacts written to `.klt/synthesize/<run_id>/`" section. Additive JSON
  only; no `schema_version` bump.
- **Fixed** (#6227, `klt route`; no JSON field changes): a `routing.width_um`
  or `pins[].direction_deg` too large for a float (e.g. `10**400`) raised an
  uncaught `OverflowError` instead of the contract's `RouteError`; both now
  use the shared finite-number check. `width_um` of `inf`/`nan`, previously
  accepted, is now rejected with the same `RouteError`.
- **gf180mcu-family streams are written at the family's required stream dbu
  `0.001`, not the tech LEF's `DATABASE MICRONS 2000` (0.0005)** (#5721,
  2026-11-17): gf180mcu's native DRC runset enforces an exact-equality `DBU`
  rule (`rule_decks/geom.rb`: `extent.output('DBU', ...) if dbu != 0.001`),
  so every `klt gen`/`klt gen-compose` stream this flow produced for the
  family carried a whole-cell `DBU` marker under the PDK's own deck and could
  not be handed to it without a rewrite. `klt gen` now writes at
  `pdk_output_dbu.resolve_output_dbu`'s answer — the family's required stream
  dbu (`0.001` for gf180mcu, the only declared entry today), falling through
  to the tech LEF `DATABASE MICRONS` for families with no requirement
  (byte-identical to the pre-#5721 stream for every such family), and to the
  historical `0.001` default when neither resolves. `klt gen-compose` targets
  the family's *declared* requirement only (`pdk_output_dbu.required_stream_dbu`,
  no fall-through), keeping its #1514 finest-across-blocks target — and
  therefore its streams byte-identical — for every family with no declared
  entry (sky130/asap7/sg13g2 unchanged), even when their installs ship a
  readable tech LEF. `pdk.resolve_pdk_dbu` is **unchanged** and remains the
  tech-LEF truth a DEF reader must use (`klt place-and-route` keeps reading
  DEFs at it). `gen-compose` targeting gf180mcu coarsens a finer
  (0.0005 `place-and-route`-style) block onto `0.001` — but only after
  measuring every polygon vertex, stored path parameter, text position/size
  and instance/array vector in
  the block against the target grid (`kdb.Region.grid_check`, the `ongrid`
  primitive): an off-grid coordinate raises `GenComposeError` naming the
  block, the layer and one offending coordinate, writing no output — never a
  silent round. Non-integer-ratio dbu mismatches still refuse outright.
  Drawn geometry in micrometres is unchanged for every generator at default
  params (all sit on the 0.001 µm grid); the stream's integer grid and the
  reported `dbu_um` change for gf180mcu only. No JSON field is added,
  renamed or removed; no `schema_version` bump.

- **`klt gen diff_pair` gains `strap_splits` (issue #5557)**: an opt-in
  (default `false`, so every existing report and stream is unchanged) that
  straps each matched device's `splits` sub-instances together in-cell on
  the family's second routing plane (sky130: met1 rails + mcon cuts, with
  vertical trunks in grown core margins) and reports one `Q1_S`-style
  S/D/G port triple per device instead of one triple per sub-instance —
  making the generator's port list match the netlist's device list and
  closing the mirrored-row-order strap trap for callers who strapped the
  splits by hand. Requires `gate_contact` and a device width the S/D strap
  tracks fit (`w_um` >= `2.35` µm); verified on sky130 only — any other
  family is rejected with a named error before any geometry is drawn.
  `klt layout-plan execute` derives `strap_splits: true` for a `diff_pair`
  group resolving `splits > 1` at a strap-fitting width (explicit
  `params.strap_splits` override wins, divergence warned), so the plan's
  connectivity binds the device-level ports with no change to its
  k-th-device ↔ k-th-candidate binding rule. A plan too narrow to strap
  derives nothing and says so in a `warnings[]` entry (the unstrapped
  binding leaves `splits - 1` sub-instances per device floating), never
  silently. DRC-clean and
  extract-verified (one net per leg, six pairwise-distinct nets) on sky130
  for `splits` in {2, 3, 8}, nfet and pfet, with and without the
  automatically-sized guard ring.
- **`klt drc` gf180mcu deck: `DF.1c` (MOSCAP COMP min width) is now checked,
  and `comp.width.mv.1` exempts `MVSD`/`MVPSD`-marked LDMOS drains** (#5719,
  2026-11-17). New rule `comp.width.moscap.1` (`DF.1c`, 1.0 um,
  `Comp AND MOS_CAP_MK` via `DerivedLayer`'s `"sized_intersection"` AND,
  `voltage_independent`): before it, a MOSCAP-marked `Comp` island below
  1 um — e.g. `klt gen mos_array`'s own 0.42 um `w_um` floor — reported
  `status: clean` with `166/5` listed under
  `coverage.layers_in_stream_without_rules`, i.e. an undisclosed miss; the
  marker now reads as a checked deck layer and the rule as covered.
  `comp.width.mv.1` (`DF.1a_MV`) now excludes whole `Comp` polygons touching
  the `mvsd` (210/0) / `mvpsd` (11/39) drain markers, matching the PDK
  deck's `comp_56v.not(mvsd.or(mvpsd))` wherever the PDK's own LDMOS PCells
  draw (the `nfet_10v0_asym` 0.22 um drain stripe was a confirmed false
  positive); a marker-straddling polygon is dropped whole where the official
  boolean clip would check its clipped remainder — a disclosed approximation,
  the only shape this engine can give that rule. Verified against the native
  runset (`--engine both`): curated/native now agree on the PCell
  (`comp.enclosing.contact.1` x16 ↔ `CO.4` x16, a real finding — see
  `docs/cli/drc.md`'s corrected waiver guidance; `DF.6_MV`/`PL.4_MV` remain
  disclosed unmodeled), and `DF.1c` flags the same narrow MOSCAP fixture both
  engines report. A consequence for `klt gen mos_array`: its MOSCAP-marked
  devices reported the genuine `comp.width.moscap.1` finding (the native
  deck flags the same shapes) until the generator fix (#6170). No JSON
  field added or removed; `schema_version` unchanged.

- **HDL verbs expand `$VAR` / `~` in request path fields** (#5678, 2026-11-17):
  `klt functional-verification`, `synthesize`, `formal` and `equiv` resolved
  `sources` (and `liberty`, `netlist_path`, `testbench.search_path`,
  `options.includes`, `options.sdf.file`, `baseline.*` paths) with a hand-rolled
  `isabs`/`join`, so a committed request naming `$PDK_ROOT/...` could not run
  as-is. They now use the same `_resolve_relative` convention `klt lvs` / `drc` /
  `extract` / `sim` document, and an unset `$VAR` is a request error naming the
  variable instead of a bare "not found". Additive: a literal path keeps its
  meaning, no `schema_version` bump.
- **Changed** (#5593, additive — `klt sim` `schema_version` unchanged): a
  batch run's surfaced `could not find a valid modelname` diagnostic
  (`model_bin_range`/`ngspice_fatal`, from the retrieved engine log) is now
  self-attributing: with a usable `worker_environment` capture it names the
  fleet's observed PDK `variant` and `stamp_sha256` (plus the `SOURCES`
  revision token when parseable), the `pdk_stamp_comparison` status (and
  `reason`), and names `options.stage_model_inputs: true` as the remedy --
  instead of advising a comparison against the submitter's own bin cards,
  which a local-pass/fleet-fail abort has typically already ruled out. A run
  that already staged its models is not told to stage again; without a
  usable capture the message is byte-for-byte unchanged. A declared
  `options.pdk_revision` on a `batch` run with a readable worker stamp
  additionally records the advisory `environment.pdk_revision_comparison`
  (`match` by `stamp_sha256` or revision token, `mismatch`, or
  `not_comparable`; per-`fleet[]` under sharding) beside
  `pdk_revision_asserted` -- it never changes the run's outcome. See
  `docs/cli/sim.md`.
- **`klt drc --deck gf180mcu` reports fully orphan cuts** (#5915, 2026-11-17):
  the eight single-population conductor-over-cut enclosure rules
  (`metal1.enclosing.contact.1`, `metal1.`/`metal2.enclosing.via1.1`,
  `metal2.`/`metal3.enclosing.via2.1`, `metal3.`/`metal4.enclosing.via3.1`,
  `metal5.enclosing.via4.1`) now set `require_containment` (#2726), so a
  Contact/Via1-Via4 drawn entirely outside its conductor is reported instead
  of passing `clean` (the legacy zero-overlap term only saw cuts that touch the
  conductor). The four multi-population sides (`poly2.`/`comp.enclosing.contact.1`,
  `metal4.enclosing.via4.1`, `mim.enclosing.via4.1`) keep the legacy behaviour.
  A layout that previously reported `clean` with an unlanded gf180mcu cut can
  now report `violations`. Both checked-in layout trees were enumerated at
  merge base and at head: the three `tests/corpus/gf180mcu` cells are
  unchanged, and of the 16 `blocks/gf180*/output/*.gds` snapshots only
  `blocks/gf180-bandgap/output/bandgap_top.gds` moves (`clean` ->
  `violations`, `metal1.enclosing.via1.1` 0 -> 1) — a true positive: a Via1
  landed on Metal2 above with no Metal1 below, filed upstream
  (2AMLogic/gf180-bandgap#504). `docs/cli/drc.md` also records that asap7
  has no such gap (its `V*.AUX.1` rules already contain every via). No JSON
  field or `schema_version` changes; the deck's `provenance.deck` hash
  changes.
- **`klt gen-compose` gains `routing.landing_pad_size_um` — a request-level
  landing-pad size override — and names pad-vs-pitch conflicts as such**
  (#5803, 2026-11-17): every via-drop's landing pad was a fixed 0.42 µm
  square (contact-enclosure convention, grown per `(landing, via)` pair by
  the #2072/#2074 area/enclosure floors), independent of the route's own
  width — so a generator family whose terminals are pitched *finer* than
  that footprint (e.g. `mos_array`'s 0.335 µm terminal columns) deposited
  overlapping pads on every plane the ladders share, with no parameter on
  either side to reconcile them, and the resulting rejections surfaced as
  generic "crosses already-routed net" / "comes within N um" messages that
  read as backbone problems:
  - **`routing.landing_pad_size_um`** sets the pad side from the caller's
    side. Validated against each drawn `(landing, via)` pair's own deck
    floor — an override below the floor is an application error (exit 1)
    naming the binding rule id and threshold (a smaller pad would be a
    guaranteed `klt drc` violation, so it is never silently grown back);
    where the floors allow it, pads draw at exactly the override, and the
    route-vs-route collision checks measure the same footprint. Omitted ⇒
    default pads, byte-for-byte unchanged.
  - **Pad-vs-pitch conflicts are named.** A route-vs-route conflict whose
    geometry is a landing pad now reports the pad footprint, the terminal
    pitch, and the deck's spacing rule, with the override named as the
    escape hatch — instead of a generic crossing/spacing rejection on a
    plane the caller never assigned anything to. Backbone-only conflicts
    keep the generic (accurate) messages.
  Request/response shape change is additive only (a new optional
  `routing.*` request field; no response field changed).
- **`klt sim --op-lint` honors `--pdk-root` and reports its resolved PDK**
  (#5751, 2026-11-17): `--pdk-root` was refused with `--op-lint` ("has no
  effect") although the lint's resolution already reads `models.pdk_root`; it is
  now folded in exactly as on the graded path (`--job-status` still refuses it).
  An unpinned lint on a multi-install host now prints the same stderr ambiguity
  warning as the graded path, and `--format text` prints the `pdk:` /
  `pdk: WARNING` lines; `--format json` is unchanged. The `batch`
  `models_pdk_root_host_path` refusal now names `$PDK_ROOT`, the client-side pin
  that does work there (code and refuse-before-submit behavior unchanged).

- **Fixed** (#5664, `klt lvs` `--engine klayout-runset`; no JSON field
  changes, `schema_version` stays 3): a `pin.unmatched` finding whose pin
  pair KLayout's own comparer graded `Match`/`MatchWithWarning` — a
  reference pin with no layout counterpart, i.e. an *unlabelled* layout pin,
  the shape a runset global like IHP sg13g2's `ignore_top_ports_mismatch`
  exists to accept — is now disclosed with `severity: "warning"` instead of
  `error`, so it no longer flips the wrapper's verdict to `mismatch`
  (exit 3) on a compare the wrapped runset itself reports as PASS. The
  finding stays listed in `mismatches[]` and `category_counts`, but
  `error_count`/`category_error_counts` and the `status` now agree with the
  engine's own grade; `counts.pins` still reports structural pin presence,
  and a pin pair the comparer itself graded otherwise remains an error.
- **`klt sim` accepts `request.netlist_source: "gate-level"`** (#5638,
  2026-11-17): a third caller-declared provenance for `request.netlist`
  beside `"schematic"` (pre-layout) and `"extracted"` (post-layout) — a
  netlist assembled from a structural post-synthesis/post-route netlist plus
  a timing library, i.e. event-driven primitives (XSPICE `d_*` models behind
  `adc_bridge`/`dac_bridge`) whose delays were reduced from a Liberty deck,
  the shape a digital block co-simulated beside an analog macro needs —
  without claiming either that a schematic produced the netlist or that
  layout extraction did. `klt sim` builds no such netlist itself; the value
  only declares provenance, is echoed back verbatim in
  `environment.netlist_source`, and every other field is unaffected (an
  unrecognized value remains an application error, exit 1). Additive enum
  value; no `schema_version` bump. See
  [`docs/cli/sim.md`](docs/cli/sim.md)'s "Post-layout verification
  (`netlist_source`)" section.
- **`klt lvs --deck` is the command-line spelling of the request's
  `layout.deck` field** (#5899, 2026-11-17): the curated extraction deck for
  inline layout extraction, the same knob `klt extract --deck` sets (issue
  #5733). A request document that already sets `layout.deck` is refused with
  a clean error (exit 1) — a flag never silently overrides a request
  document — and the flag is refused with `--check`. It never sets
  `reference.deck` (the reference-netlist rewriting deck, configured through
  a separate request field). Additive request
  surface; no `schema_version` bump.
- **Inventory-driven `klt signoff --attest` envelopes record the klayout
  engine version** (#6043, 2026-11-17): `build_attestation` (items 1, 8, 9
  and 10, issue #5690) hardcoded `provenance.klayout_version: null` where its
  stream twin (`--attest 2 --hash-kind …`) already recorded the engine. It
  now populates the field the same way: the `klayout` build resolved into the
  attesting process — the engine a declared `checks[].argv` command that
  imports `klayout.db` actually ran against — and `null` when `klayout` is
  not importable. Emission-affecting and additive; no `schema_version` bump.
  Like `klt_version`, the field sits in the `--check`/`--rerun` exclusion
  set, so committed evidence re-checked across a klayout upgrade still
  reports `match`.
- **`klt sim --attach <batch-shards.json>` accepts a map written by a
  `--hosts N` / `remote.hosts: N` run** (#5777, 2026-11-17): `--attach` and
  `--collect-partial` refused every `hosts != 1` request with "requires backend
  'batch' with a single job", contradicting `--help`, and even once past that
  gate a `hosts > 1` dispatch would have submitted a fresh fleet instead of
  attaching. A shard map now attaches under any `hosts` (the shard count is read
  from the map); a bare job id still requires `hosts = 1`. Additive: a call that
  used to fail now succeeds.
- **`klt pex` `delta[]` rows are self-describing: new `testbench` and
  `measurement` fields** (#5681, 2026-11-17): `spec_row` is the bare
  measurement name for a one-testbench run but `<stem>.<name>` for several, so
  a single-testbench row named no bench and a consumer keying on
  `(bench, measurement)` matched nothing. Every `delta[]` row (including the
  extraction-failed error rows) now also carries `testbench` -- the request's
  filename stem, identical whether the bench ran alone or with others, `null`
  for `--measure-command` (no testbench file) -- and `measurement`, the bare
  `measurements[].name`. Additive: `spec_row`, `coverage`, `status` and the exit
  code are unchanged and `schema_version` does not bump. See
  [`docs/cli/pex.md`](docs/cli/pex.md) "`delta[]` entries".
- **`openroad` Docker wrapper mounts the klt cache root** (issue #5626,
  2026-11-17): the merged `.lib` that a descriptor's list-form `liberty`
  entry produces is written under the klt cache root (`$KLT_CACHE_DIR`
  itself when set, else `${XDG_CACHE_HOME:-$HOME/.cache}/klt`) and embedded
  as an absolute path in the generated Tcl, but the wrapper
  `scripts/install-openroad-docker.sh` writes mounted only `$PWD`,
  `$PDK_ROOT` and `$TMPDIR` — so every `klt place-and-route` /
  `klt post-route-sta` run against a list-form corner failed at its first
  OpenROAD stage with `cannot read file <cache>/liberty-merged/merged-*.lib`.
  The wrapper now resolves the cache root exactly as
  `klayout_tools.liberty_merge.cache_root()` does, `mkdir -p`s it before
  `docker run` (Docker otherwise creates a missing bind-mount source as
  root, issue #3151), mounts it `:ro`, and skips the mount when the path
  duplicates `$PWD`/`$PDK_ROOT`/`$TMPDIR` (a duplicate mount point is a
  hard `docker run` error). The mount-coverage hint for an unreadable path
  under the cache root no longer advises "run from a common ancestor"
  (unachievable for a cache path); it names the cache root instead. Hosts
  with an older wrapper must re-run `scripts/install-openroad-docker.sh`
  to regenerate it (or set `KLT_CACHE_DIR` under an already-mounted
  directory, e.g. `$TMPDIR/klt-cache`).
- **`klt sim --fail-fast-probe` reads the same `.spiceinit` as the corners it
  screens** (#6047, 2026-11-17): `_run_corner` pins the thread count by writing
  a run-directory `.spiceinit`, which *replaces* `$HOME/.spiceinit`, but the
  probe was handed the unpinned init and so fell through to `$HOME` -- an init
  setting that changes device interpretation (e.g. `set wnflag=1`) could apply
  to the probe and not the corners, or the reverse. The probe now receives the
  same thread-pinned init lines (pin first, then any `options.ngspice_init`).
  When no pin applies (a single local corner with no explicit
  `options.threads_per_worker`) nothing is written, as before. No new request
  option or response field.

- **`klt lvs --omit-mismatches`: a compact-response mode for failing
  compares** (#5610, 2026-11-15): the verb had no way to bound, summarise or
  omit the top-level `mismatches[]` array, so on a failing compare of a
  flattened gate-level block the array *is* the report — the only workflow
  for committing it verbatim was post-processing with `jq`, which leaves the
  committed document something other than what the tool emitted. The new
  `--omit-mismatches` flag (and the request document's top-level boolean
  `omit_mismatches`; the flag wins when both name it, mirroring `klt erc
  --omit-antenna-tables` / `antenna_tables_omitted`) emits `mismatches` as
  `[]` — the key stays present, it is schema-required — beside an
  always-present `mismatches_omitted` echo (`false` without the flag),
  while `status`, `mismatch_count`, `error_count`, `category_counts`,
  `category_error_counts` and every exit code keep their full-run values:
  the compare still runs in full and the per-category tally still runs over
  the complete list, so a reader reaches the same verdict from kilobytes
  instead of tens of megabytes. Applied for all three engines. Text mode
  prints a `mismatches_omitted: True (--omit-mismatches)` line rather than
  degrading into a clean report's tail. Cheap `klt lvs --check` verifies a
  compacted report as-is (it never reads `mismatches[]`), and
  `--check --rerun` replays the omission from the report's own echo, both
  in `_reconstruct_lvs_request` and — explicitly, so a runset report does
  not rerun uncompacted — in `_reconstruct_runset_request`; a report
  committed before the echo existed has the field excluded from its drift
  diff. `docs/schemas/lvs-response.schema.json` gains the required
  `mismatches_omitted` boolean; `schema_version` stays `3` (additive,
  opt-in). The committed `examples/signoff/` evidence was regenerated for
  the new echo field.

- **`klt functional-verification` reports name what they simulated** (#5771,
  2026-11-17): the report recorded the engine, results and environment but not
  the simulated files, so an RTL run and a gate-level run of the same testbench
  module differed only in `real_time_s` jitter. `environment.sources` is a new
  additive array -- one `{path, scope, sha256}` entry per resolved source, in
  build order (the `options.from_synthesize` netlist first), on both the cocotb
  and the Verilog-top path. `path`/`scope` is the repo-relative shape, so a
  source outside the repo reads `{"path": null, "scope": "external"}` and never
  leaks a host path. No `schema_version` bump.
- **`klt sim` gains `analysis.post_commands`** (#6080, 2026-11-17): an additive,
  opt-in list of control commands (first token `linearize` or `fft` only) that a
  scalar `tran` analysis emits after the analysis, `write` and `linearize`
  lines and before the `expr` lets, so FFT-class benches read spectrum bins
  without packing a multi-line string into `analysis.kind`. Refused (exit 1)
  for non-`tran`, `analysis_steps[]`, `engine: "xyce"`, non-`expr`/`spice`
  measurements, and malformed entries. A request using it needs a batch runner
  at klt 0.9.3 or later. Requests without the field render a byte-identical deck.
- **`klt signoff --attest 9`: a `cold_start` may be a list — several named
  cold starts over one inventoried file** (#5641, 2026-11-17): an item-9
  `testbenches[]` entry's `cold_start` now also accepts a non-empty list of
  `{name, argv, ...}` command objects (`name` a non-empty string, unique
  within its entry; an empty list, a non-object member, a missing/empty
  `name` or a duplicate `name` is refused, exit `1`). Each member yields its
  own `command` check (`role: "cold_start"`) carrying `testbench` **and**
  `name` with its own `exit_status`/`passed`, while the entry's file is still
  inventoried exactly once — so N benches sharing one implementation module
  can each have a graded cold start over the same file, instead of minting
  one hollow wrapper file per bench (which carried the attested hashes while
  the module implementing every graded behaviour carried none). Members are
  emitted in `name` order after benches sorted by path; `name` joins the
  carried-check identity, so `--attest --check` and `--skip-local-only`
  deliver a `local_only` member's committed outcome to the right member even
  when two members declare identical `argv`. Text output labels a listed cold
  start by its `name` and the stderr progress lines carry it. Additive: the
  single-object form emits the envelope it always did (no `name` key), so a
  committed envelope re-checks `match`; no `schema_version` bump. Repeating
  one path across item-9 object entries is still refused, and the refusal now
  points at the list form. See `docs/cli/signoff.md`.
- **`klt sim --capacity-retries N` now works on a sharded single request**
  (#5567, 2026-11-16): a sharded batch run whose `--wait-for-capacity` budget
  ran out left the refused shards as `lost_shard` corners, recoverable only
  by a second `--attach` / `--resume` invocation. With `--capacity-retries N`
  the shards lost to `batch_no_capacity` / `batch_concurrency_cap` are
  launched again, in up to `N` further passes after the other shards finish,
  with doubling backoff and a fresh capacity-wait budget per pass; their
  already-submitted jobs are launched, never re-submitted. Default `0` is
  unchanged, and `--batch-set` behaves as before.
- **Added** (#5644, 2026-11-16): `klt sim --op-lint` now reports an additive
  top-level `unexpanded_instance_count` — the number of `X` instances whose
  `.subckt` was found in neither the netlist body nor its `.include` closure
  and which are not recognised MOS models (typically PDK passive primitives
  defined only in `models.lib`, which the hierarchy walk does not read), so
  lint coverage is measurable without parsing `diagnostics[]`. When a
  `models.lib` was resolved, each such instance's `unsupported_hierarchy`
  warning now says its definition may live in the model library instead of
  implying the netlist alone was searched; without a model library the
  wording is unchanged.
- **`klt signoff --attest 2 --check` re-checks the committed regeneration claim
  without the flags** (#5572 / PR #5611, 2026-11-16): `provenance.regeneration`
  is part of what `--check` compares, but the fresh envelope was built only from
  its command-line arguments — so a flag-less `--check` of a committed item-2
  envelope carrying a regeneration claim reported `drifted` (exit 3) on
  `provenance.regeneration` unless `--generator` / `--regenerated-hash` (and
  `--hash-kind` for a geometry claim) were retyped verbatim, meaning the claim
  lived a second time outside the evidence chain and an item-2 envelope could
  not be verified from the repo alone. A flag-less `--check` now adopts the
  committed claim as recorded and reports `match` (exit 0). Passing any of the
  three flags is unchanged and is now an explicit cross-check: a value
  differing from the committed claim, or flags against a claim-less envelope,
  still reports drift (exit 3). No JSON field is added, renamed or removed and
  no `schema_version` changes; an envelope written by the previous version
  re-checks clean without being re-attested. **Migration:** if your CI treated
  exit 3 from a flag-less `--check` as "needs re-attest", a fresh repository no
  longer triggers that; and if you worked around the old behaviour by copying
  the committed hash into the `--check` invocation, that duplicate literal can
  now be dropped.
- **Added** (#5808, additive — no `schema_version` bump): `klt gen` reports a
  top-level `subcell_naming_scheme` string id (`"core-suffix-v1"`: the PCell
  sub-cell is `<cell_name>__core`; `"pdk-cell-v1"`: sg13g2 `bjt_array` keeps
  the PDK cell's own name; `null`: output flattened, no sub-cell remains) so
  callers committing generated GDS can detect naming drift mechanically.
  Sub-cell naming itself changed earlier (#4251) from KLayout's default
  variant name (e.g. `mos_array`, or `$N`-suffixed in older builds) to
  `<cell_name>__core`. The scheme id must change whenever the naming changes.

- **`klt erc`: a substrate assertion reaching over a drawn well can no longer
  fabricate a `erc.supply_short`, and substrate shorts name the geometry that
  performed the merge** (#5745, 2026-11-17): the substrate/well body-merge
  pass attributed a tie's tap sites to bodies without asking where each site
  physically was. A `ties[]` entry declaring the #2255 form
  (`well_layer: null` + `well_boxes`) whose asserted region reached over a
  *different* supply's drawn well captured that net's own well tap into the
  shared `vsubs` body -- a tap inside a drawn well taps the well (junction-
  isolated from the substrate), not the substrate -- so the union-find welded
  the two supply clusters and reported a fabricated `erc.supply_short` via
  `substrate` on inputs that grade clean. Non-drawn-well ties now subtract
  every drawn-well tie's (selected) well region before attributing substrate
  bodies, so the repro shape grades clean; drawn-well ties keep their own
  sites by construction. Additively, every `erc.supply_short` via
  `"substrate"` now carries `body.joins` -- one `{net, tie, bbox}` entry per
  tap site that welded that net to the body, with `well_box` (0-based index
  into that tie's `well_boxes`, lowest when several overlap) when the site
  came from an assertion -- so a finding names its evidence instead of
  inviting a pass/fail bisection. Existing fields are unchanged; a spec
  without the repro shape grades byte-identically except for the new
  `joins` key. `schema_version` is unaffected (additive, per
  `docs/json-contract.md`); `provenance.klt_version` tells which build
  graded a committed report.

- **`klt sim` refuses `measurements[].transfer` declared beside `noise`**
  (#5695, 2026-11-14): the mutually exclusive measurement forms each carried a
  hand-maintained list of "every *other* exclusive form", and `transfer`'s
  predated `noise` and never gained it. Because the form validators return on
  the first match, an entry declaring both was accepted as a plain `transfer`
  entry and the `noise` request was silently dropped -- one measurement came
  back where two were asked for. All seven lists are now derived from one
  ordered registry (`sim_forms.FORMS`), so every pair of forms is refused in
  both declaration orders. A request declaring `transfer` together with
  `noise` now fails validation with the usual "alternative forms of a
  measurement" error instead of running; every other refusal and message is
  byte-identical. `klt sim`'s `schema_version` is unaffected.
- **`klt sim`: an off-host report's `environment.engine_build` now describes
  the worker, not the submitting client** (#5566, 2026-11-13): on an
  `engine_host: "worker"` report (`--backend batch`/`remote`),
  `environment.engine_version` has always been the worker's, while
  `engine_build` was the submitter's own `ngspice --version` probe — so one
  report could pair a worker-sourced version with a client-sourced banner
  naming a different ngspice, and a consumer recording both emitted
  self-contradicting simulator provenance. `engine_build` is now taken from
  `environment.remote.worker_environment.simulator.version_banner` under the
  same rule `ngspice_binary` uses (capture `"ok"`; a sharded run only when
  every member agrees), with `binary_sha256: null` because the worker capture
  carries no digest, and `probe`/`reason` explaining any missing banner rather
  than falling back to the client's. The client's probe is kept verbatim under
  the new `environment.client_engine_build`, present only on off-host reports.
  This is the same correction #3110 made for `ngspice_binary` and is treated
  as a bug fix against the already-documented `engine_host` contract, not a
  new one — but it **changes what `environment.engine_build` means on an
  off-host report**: a consumer that read it as the client's build must read
  `client_engine_build` instead. Keys are otherwise unchanged;
  `worker_environment.engine_build_comparison` still compares the worker's
  banner with the client's probe, `engine_host: "local"` reports are
  identical, `engine: "xyce"` keeps `engine_build: null`, and deck-list
  reports gain no field. No `schema_version` bump (additive key; the
  re-pointed field is a correction).
- **`klt yield`: a damaged gzip input is an error envelope, not a traceback**
  (#5543, 2026-11-13): a gzip samples or `--limits` file whose deflate stream
  is *corrupt* — as opposed to truncated, or carrying a bad CRC trailer, both
  of which already reported correctly — made `klt yield` print a raw
  `zlib.error` traceback and exit 1 with no JSON on either stream, breaking
  the error contract in [`docs/json-contract.md`](docs/json-contract.md) for a
  caller that parses the envelope. `yield_analysis._load_json` converted
  `(OSError, EOFError, UnicodeDecodeError, json.JSONDecodeError)` into
  `YieldError`, and `zlib.error` subclasses none of them, so it escaped
  `yield_cmd.run`'s handler. It is now in that tuple: the input reports
  `could not read samples '<path>': …` like every other unreadable input, and
  `run_yield` raises `YieldError` rather than leaking `zlib.error` at the
  library surface. No output-shape change; no `schema_version` bump.

- **`klt signoff --manifest` item 6: a `reported` yield campaign now covers an
  unratified spec row** (#5490, 2026-11-13): a `klt yield` measurement that
  declares no `target_yield` has `status: "reported"` — it made no claim, so
  nothing could fail — but item 6's derived-row reader credited a row only
  from a `status: "pass"` tagged measurement. A row honestly declared
  `ratified: false` and cited with a real campaign therefore came back in
  `detail.uncovered_rows`, as if nobody had measured it, and the only
  workaround was to invent a `target_yield` the campaign was known to clear.
  A tagged, `limits`-bearing `reported` measurement of a `yield` envelope now
  covers its row **when that row is `ratified: false`**, recorded
  `row_sources: "derived"` like any other derived row. Deliberately scoped: a
  ratified row is unaffected, `fail` / `insufficient_evidence` / no-`limits`
  measurements still credit nothing, a citation the #2467 gates refuse still
  credits nothing, and item 5 is untouched (`klt sim` never emits
  `reported`). No item verdict changes anywhere — only the `detail` lists —
  and such an item stays `unmet` / `partial_coverage` through
  `unratified_rows`. No new JSON field; no `schema_version` bump. See
  `docs/cli/signoff.md`.
- **`klt pex` and `klt sim --monte-carlo` now read a SPICE card the same way
  the flattener does: `w = 1` and `w=(2 * 1u)` are parameters, not device
  names** (#5461, 2026-11-13): three hand-rolled card tokenizers lived in
  `spice_flatten`, `pex` and `sim_mismatch_gate`. The two lesser copies
  understood neither a space around `=` (ngspice accepts `w=1`, `w =1`,
  `w= 1` and `w = 1` for one assignment) nor a parenthesised value
  expression, while both fed "the model is the last token without `=`"
  logic. `klt extract`'s own output is always unspaced, so a klt-generated
  netlist never tripped this — but a **hand-written or xschem-netlisted**
  file could, on two user-supplied inputs:
  - `klt pex --reference`: a reference card `XM1 d g s b nfet w = 1 l = 0.15`
    tallied its model as `0.15`, producing a phantom `model_mismatch`
    (`kind: "model_set"`) against an extracted side naming the same device;
    the same rule also decides `_reference_is_hierarchical`, so the
    diagnostic's hierarchy-artifact caveat could be suppressed.
  - `klt sim` `monte_carlo.instances`: an instance card `Xa n1 n2 sub w = 1`
    read `w` as the subcircuit name and counted `sub` as an extra node, so
    the generated mismatch-off wrapper got one pin too many.

  All three now share `split_spice_tokens` (the flattener's implementation,
  which was already the strict superset). **Behaviour change**: a gated
  instance's parameters are re-emitted in the canonical unspaced spelling —
  `w = 1` comes back as `w=1`, equivalent to ngspice. No JSON field is added,
  renamed or removed; no `schema_version` bump.
- **`klt extract --pins` orders the top `.SUBCKT` header by component label,
  not whole name** (#5534, 2026-11-13): `--pins`' documented ordering rule
  (#5255 — declared pins first, in the given order) compared each header token
  as a whole string, while the same flag's *matching* rule is per component
  label (#1687 — a net matches when any of its comma-joined labels is
  declared). On a layout where KLayout joins labels, a pin promoted through a
  component label (`Y|ybar` matching declared `ybar`) was therefore never
  hoisted, so the header was neither the declared order nor the pre-#5255
  order. Ordering now uses the same any-component-label match as promotion: a
  joined-label port is hoisted into the slot of the earliest declared name it
  carries, and a port carrying two declared names is emitted once, at the
  earlier. The token's text is unchanged (`Y|ybar` moves but is still written
  `Y|ybar`), ports matching no declared name keep their relative order, and
  without `--pins` the written netlist is byte-identical to before.
  **Re-baseline note**: this moves the header once more for joined-label
  layouts, so a committed extracted netlist produced with `--pins` on such a
  layout needs regenerating once; after that the header depends only on
  `--pins`, subject to the #2000 disconnected-label exception. A single
  drawn `Y|ybar` label orders its escaped token `Y\x7cybar` (#6021).
  With two distinct labels `Y` and `ybar`, declare a component to promote
  the net and order its `Y|ybar` token.
  `docs/cli/extract.md` also now records that *without* `--pins` the
  top-level port order is the extractor's own and is not a cross-build
  contract, alongside the existing `$N` caveat (#1063). Additive; no
  `schema_version` bump.

- **`klt sim` refuses capability-gated request fields before the grid runs,
  not after** (#5645, 2026-11-16): five request fields whose only worker
  guard was a post-run `*_unsupported_worker` echo check are now registered
  in `REQUEST_FEATURE_MIN_RUNNER_VERSION` (all **mandatory**, mirroring their
  echo checks' severity), so a submit against a fleet whose AMI-manifest
  images predate the field is refused with `batch_runner_feature_unsupported`
  before any S3 write or instance launch, `--dry-run` reports the refusal,
  and the `remote` backend refuses pre-launch the same way:
  `analysis.op_check` (minimum `0.9.2`), `analysis_overrides` (`0.9.1`),
  `options.nodeset`, `options.initial_conditions`, `corners.options`
  (`0.8.0`). Previously an old runner image ran the whole grid and the
  result was then refused wholesale, with nothing reported -- and
  `--dry-run` reported `status: valid`, because the registry had no row to
  compare. The post-run echo checks stay unchanged as the backstop for an
  unreadable manifest or disagreeing images. A new ratchet test
  (`tests/test_sim_runner_feature_registry_coverage.py`) fails when a new
  `*_UNSUPPORTED_WORKER_CODE` echo check lands without a registry row or a
  reasoned waiver, so the next capability-gated field cannot repeat the gap.
  No `schema_version` bump: the fields appear only as new values inside the
  existing `runner_request_features.required` / `missing` arrays and as the
  existing `batch_runner_feature_unsupported` error code.
- **`klt mcp serve` serves the `docs/schemas/` JSON contract as MCP
  resources** (#5420, 2026-11-13): the server now advertises the resources
  capability and lists one resource per `docs/schemas/*.schema.json` at
  `klt://schemas/<file name>` (MIME type `application/json`), so a client can
  fetch the schema for a verb's request document without a checkout of this
  repository. `resources/read` returns the schema verbatim; a URI that is not
  in the listing — including a traversal attempt — is refused with
  `InvalidParams`. The schemas are force-included into the wheel
  (`klayout_tools/data/schemas`), so a wheel-only install serves the same
  listing as a source checkout. Tools, their names and their schemas are
  unchanged. See `docs/guides/mcp-server.md`.
- **`klt extract --engine klayout-runset`: a device family only the PDK
  runset recognises can now reach an extracted netlist** (#5481, 2026-11-13):
  `klt extract` had one engine, the curated `--deck`, so a device class that
  deck does not declare was simply not extracted — IHP's `pnpMPA` on
  `sg13cmos5l` came back `device_count: 0`, and no `klt` verb could produce a
  simulatable netlist containing it. `klt lvs` could already run the PDK's own
  runset for such a family (#2849), but a verdict is not a netlist. The new
  engine runs that same runset through the same launcher (`--deck-file`,
  `--deck-var`, `--runset-timeout`) and reads the extracted netlist back out
  of the `.lvsdb`. Measured on the PDK's own `pnpMPA` testcase:
  `device_count: 2`, `device_counts: {"pnpMPA": 1, "ptap1": 1}`, and the
  written netlist completes an ngspice `.op` against the PDK model library.
  Every device is written as an `X` subcircuit call onto its class name
  (KLayout's default `Q`/`R` cards name a `.model` no PDK library declares and
  do not bind); measured parameters are **not** carried onto the call and each
  dropped parameter is named in `warnings[]`. **Additive**: `--engine` defaults
  to `klayout`, a curated-deck report is byte-identical and does not even carry
  the new top-level `engine` field, so no `schema_version` bump (`klt extract`
  stays at 4). The runset report adds `engine`, `deck_file`, `deck_vars` and
  `provenance.runset` (the block `klt lvs` already emits). No parasitics, so
  `klt pex` cannot use this engine and it does not by itself make
  `docs/design-evidence-tiers.md` T1 item 7 citable; every curated-engine-only
  flag, and `--backend batch`, is refused by name with exit 1 rather than
  silently ignored. See `docs/cli/extract.md` → "Engine".
- **Added** (#5875): `klt signoff --attest N --inventory F --check ENV` now
  reports an additive `build_drift` object (same shape as envelope
  aggregation, #4223) and a `build_drift: <state>` text line; the opt-in
  `--require-build-match` fails the check (exit 3, `status: "drifted"`) when
  ENV's `provenance.klt_version` is from a different build. Report-only
  without the flag.
- **Added** (#5684): `klt functional-verification` accepts
  `request.options.from_synthesize` (`{"report", "netlist"}`) to re-simulate
  the netlist a `klt synthesize` run produced. The netlist is re-hashed against
  the report's `netlist_sha256` before any build and the run is refused (exit
  1) on a mismatch, a missing hash, an unresolvable netlist, or an
  `hdl_toplevel` mismatch. `sources` may be empty/omitted only with this key.
  Additive `from_synthesize` response block; no `schema_version` bump.

- **Changed** (#5583, additive-compatible — `klt stats` `schema_version`
  unchanged): `geometry_digest` is now opt-in via `klt stats
  --geometry-digest` and is `null` by default (text output `geometry_digest:
  -`). Computing it re-reads and walks the whole layout (~2.5x the rest of
  the report on large flat layouts). The field and its `["string","null"]`
  schema type are unchanged; consumers that relied on the default value (e.g.
  the `klt signoff --attest 2 --hash-kind geometry` recipe) must now pass the
  flag.
- **Changed** (#5788, breaking — `klt array-check` `schema_version` 1 ->
  **2**): the record's `file` field is now the committable
  `{path, scope}` object `env_provenance.repo_relative_path()` builds
  (`{"path": "<repo-relative POSIX path>", "scope": "repo"}` inside the
  invoking repo, `{"path": null, "scope": "external"}` outside), not the raw
  input string — so a committed verdict no longer embeds the producing
  host's absolute path. The bump is attributable to that re-shape alone:
  the same change also adds the shared `provenance` block
  (`klt_version`, `klayout_version`, `pdk`/`deck` always `null` here,
  `input.content_hash` pinning the checked layout), which is additive per
  `docs/json-contract.md` and carries no bump of its own. `--format text`
  still prints a path (`<outside repo>` for an external input), never the
  envelope object.
- **Changed** (#5666, emission-affecting, **no** `schema_version` bump): a
  `klt lvs` report from `engine: "klayout-runset"` now emits `layout` as the
  committable `{path, scope}` envelope `env_provenance.repo_relative_path()`
  builds from the **resolved** layout path — the same file
  `environment.layout_sha256` hashes (`{"path": "<repo-relative POSIX path>",
  "scope": "repo"}` inside the invoking repo, `{"path": null, "scope":
  "external"}` outside) — not the request's bare-string echo. No bump:
  `docs/cli/lvs.md` already documents `layout` as an unconditional object at
  `schema_version: 3`, so the string was the non-compliance and this is a
  compliance fix. `reference` is unchanged and still the documented
  bare-string echo. A newly produced report for an out-of-repo layout reads
  `{"path": null, "scope": "external"}` and needs an explicit `--layout` to
  `--rerun` (already-committed old reports still resolve: the committed-path
  reader accepts the bare string). `--format text` (the default) no longer
  crashes with an `AttributeError` on a runset report.

- **`klt synthesize`'s `netlist_sha256` no longer depends on the build root
  or on `run_id`** (#5594, 2026-11-15): Yosys names function-derived nets
  (`$func$…`) after the source path spelling its script used, and since the
  #1844 path rewriting that spelling is repo-relative for in-repo sources —
  a form the #4872 normalizer never stripped, so in-repo netlists embedded
  the repo-relative directory (sv2v intermediates: the run directory itself,
  which defaults to a random `run-<uuid>`, making the digest differ on every
  run). The normalizer now strips each source's repo-relative directory as
  well as its absolute one, so a `$func$` net name always collapses to the
  bare basename: the same request synthesizes byte-identical netlists and an
  equal `netlist_sha256` from any build root, in or out of a git repository,
  at any depth inside one, and with a defaulted `run_id`. **In-repo
  digests change once**: a `netlist_sha256` recorded by an in-repo run of a
  previous version will not match a run of this version (out-of-repo
  digests are unchanged); callers holding a recorded digest for the
  `signoff --check` freshness pattern should re-record it from a run of
  this version. No JSON field changes.
- **`klt lvs` retroactive records: the `device.property` count-granularity
  change of issue #4729, and six `mismatches[].category` values that shipped
  unlisted** (#4729, 2026-11-16): this file's header designates it the source
  of truth for which `mismatches[].category` values exist as of a given date,
  and a consumer who followed that policy while comparing two `klt lvs`
  reports across versions found it silent on exactly the delta they were
  looking up. Two retroactive records, both shipped before this entry;
  neither changes any current output. (1) **`device.property` count
  granularity** (landed in `v0.9.0`, 2026-11-05): the geometry-derived
  `as`/`ad`/`ps`/`pd` parameter differences on a matched device pair whose
  `w_um` also differs are no longer reported as their own `device.property`
  entries — they are folded into that pair's `w_um` entry, preserved in its
  `details.derived`. A pair whose `w_um` agrees keeps its derived entries as
  they were. A width-only
  difference on a matched MOS pair therefore emitted **five** `device.property`
  entries before `v0.9.0` and emits **one** after (observed on the two builds
  that surfaced this: `category_counts["device.property"]` `5` -> `1`, with
  `status` and the per-class `counts` identical in both). Because every
  `device.property` entry is `severity: "error"`, `mismatch_count` and
  `error_count` move the same way for such an event (`5` -> `1` each) — only
  the redundancy was removed; `status` is unchanged. (2) **Six
  `mismatches[].category` values shipped without an entry here**:
  `device.unmerged_fingers`, `device.flavour_mismatch`,
  `topology.hierarchy_mismatch` and `topology.dangling_output_ambiguous`
  (all first released in `v0.9.0`, 2026-11-05),
  `hints.constant_nets_declared` (first released in `v0.8.0`, 2026-10-24),
  and `pin.unmatched` (first released in `v0.2.0`, 2026-08-04 — the one
  predating this file's category-record policy, listed for completeness).
  Each is documented in [`docs/cli/lvs.md`](docs/cli/lvs.md) (four have their
  own per-category sections; `pin.unmatched` and `hints.constant_nets_declared`
  are covered in its field tables). No `schema_version` changes.

- **`klt sim --batch-set` names member directories after the request stem**
  (#5633, 2026-11-15): a member request named `<stem>.request.json` -- the
  repo's own documented request naming convention -- used to land in
  `<outdir>/<stem>.request/` (only the last filename suffix was stripped), so
  a caller deriving `<outdir>/<stem>/report.json` the obvious way found no
  report and proceeded to a reduction with zero inputs while the envelope
  still reported `status: "pass"`. The member directory now strips a trailing
  `.request.json` from the request basename, so `<stem>.request.json` ->
  `<outdir>/<stem>/`; any other basename is unchanged (`foo.sim.json` ->
  `foo.sim`, `sim_request.json` -> `sim_request`). `requests[].report` and
  `set-manifest.json`'s per-request `dir` are unchanged in shape and always
  name the directory actually written -- read them from the envelope rather
  than re-deriving the path. Consumers spanning 0.9.2 and later can resolve
  each member report through `set-manifest.json`’s `requests[].dir`, written
  since 0.8.0. **Migration:** a set started on 0.9.2 or
  earlier and resumed with the new version finds no `batch-shards.json` in
  the renamed directory and re-runs every member from scratch; move the old
  directory first (`mv <outdir>/<stem>.request <outdir>/<stem>`) to resume
  from the recorded shard state. No `schema_version` changes.

- **Every batch job exports a fallback `HOME`, and `klt signoff`'s generator
  path reports an envelope for an unpinnable client version** (#5654,
  2026-11-14): the five `--backend batch` job assemblers (`klt extract`,
  `klt netlist`, `klt place-and-route`, `klt signoff --generator`, `klt sim`'s
  command jobs) each built the same job shell by hand and had drifted. Two
  divergences were user-visible. (1) The fleet runner can leave `$HOME` unset,
  which killed xschem's Tcl init outright; the fix had landed in the
  `klt netlist` job only, and now applies to all five, so a runner without
  `$HOME` no longer breaks a tool that reads it. (2) When the submitting
  client's own `klt` version cannot be pinned against the runner, the
  preflight raises an error that `klt extract`, `klt netlist` and
  `klt place-and-route` each translated into their own class -- but
  `klt signoff`'s generator path did not, and nothing on that path caught it,
  so it escaped as a Python traceback instead of
  [`docs/json-contract.md`](docs/json-contract.md)'s error envelope. It is now
  a `package_failed` generator outcome in the signoff report. The generated
  job command is otherwise byte-identical for all five backends, and every
  job's wall-clock cap is unchanged (`klt place-and-route`'s stays exactly
  `request.batch.job_timeout_s`, as documented). No `schema_version` changes.
- **`klt signoff --attest 9`: `documented_argv` records a validation-only cold
  start** (#5463, 2026-11-13): an item-9 `cold_start` (top-level or per-bench)
  may declare `documented_argv`, the full invocation that reproduces a bench
  whose declared `argv` only validates it — the usual case for a bench measured
  by a corner grid or Monte Carlo run on a batch fleet. It is recorded and
  never executed; `argv` still runs and still gates. The emitted
  `attestation.checks[]` entry then carries `reproduces: "validates"` and the
  `documented_argv`, and text output marks it `(validates only; documented:
  ...)`. Additive: without the key the envelope is unchanged, grading is
  unchanged, no `schema_version` bump. The key is refused on any non-item-9
  command. See `docs/cli/signoff.md`.
- **`klt signoff --attest --check`: a drift entry names the check that
  drifted, not only its list index** (#5460, 2026-11-13): a `drift[]` entry
  pointing at one `attestation.checks[]` entry gains an additive `check`
  object — the check's `role` plus whichever identity keys its kind carries
  (`path`, `target` / `name` / `testbench`, `row`, `corner` + `metric`); a
  check with no identity beyond its role gets `{"role": …}`. `--format text`
  appends it as a bracketed label after the pointer
  (`attestation.checks.17.content_hash  [testbench sim/bin/sim_common.py]:`),
  so a CI log names the file that moved without opening the committed
  envelope and counting entries — an index that is not even stable, since
  file-presence checks are sorted by path. `field` / `committed` / `fresh`
  are unchanged and the key is absent on an entry naming no single check (a
  whole-list `attestation.checks` entry, `status`, every other verb's drift),
  so additive with no `schema_version` bump. Details in
  `docs/cli/signoff.md`'s "CI usage: `--check`".

- **`klt extract --pdk` / `klt pex` on `sg13g2`: the antenna diodes are now
  written as calls on their real PDK subcircuits** (#5491, 2026-11-13):
  `dantenna`/`dpantenna` were emitted as bare `D` cards naming the device
  class (`D$133 PAD VDDIO dpantenna A=20.25P P=18U`), but IHP-Open-PDK
  defines both names *only* as `.subckt`s in
  `libs.tech/ngspice/models/diodes.lib` — there is no `.model` of either name
  — so ngspice stopped at netlist load with `could not find a valid
  modelname` and `klt pex` reported `ngspice_fatal` on the extracted leg of
  every `delta[]` row for any pad-connected cell. Under `--pdk` each is now
  `X<n> <anode> <cathode> <class> l=<len> w=<wid>`, the unit-suffixed style
  `rsil`/`rppd`/`rhigh` already use on this deck, with `(l, w)` the rectangle
  carrying the junction's extracted area and perimeter (`A=20.25P P=18U` →
  `l=4.5U w=4.5U`). That is exact, not an approximation: both subcircuits use
  `l`/`w` only through `DEV_A=(l*w)/1p` and `DEV_P=(l+w)/0.5u`. `klt lvs`
  reads the same call back as `A = l·w`, `P = 2(l+w)`. Unchanged: `sg13g2`
  extraction without `--pdk` (still a bare `D` card), sky130's and gf180mcu's
  diode cards, the `area=`/`pj=` rewrite `klt pex` applies to `D` cards
  (#5178), and the JSON `devices[]` entry (`area_um2`/`perimeter_um`). No
  JSON field is added, renamed or removed; no `schema_version` bump.
- **`klt components` answers "which component does this point land on?"**
  (#5552, 2026-11-14): a repeatable
  `--probe 'name=<id>,layer=<conductor>,x=<um>,y=<um>'` -- the same spec
  grammar `klt extract --probe` takes, with `layer` naming one `--conductors`
  entry instead of a deck role -- adds a top-level `probes[]` array of
  `{name, layer, x_um, y_um, found, component_id}`. `component_id` is always
  one of the same report's `components[].id`, so two pads prove they are one
  island when they share it, and the report can finally separate two
  interleaved nets whose `bbox_um` overlap (`labels` only helped where the
  point carried its own unique text, and a `--region` around the point loses
  the component's whole-layout identity). A point on empty space, on a
  different conductor only, or outside `--region` is `found: false`, not an
  error; `--probe` needs a single top cell in scope (`--top` on a multi-top
  stream). Deck-free, so unlike `klt extract --probe` it needs no
  `--deck`, takes an arbitrary conductor/via stack with `and`/`not`
  qualifiers, and -- because this engine never purges -- still names the
  component of a floating island. Additive; `klt components`'
  `schema_version` stays `1` and a run with no `--probe` differs only by
  `"probes": []`.

- **`klt extract --omit-dead-metal`: a committable report without the
  per-cluster dead-metal list** (#5545, 2026-11-13): `dead_metal[]` carries one
  entry per routing-stack cluster that joins no extracted net, and under
  `--abstract-cells` that is one entry per *instance* — cell abstraction keeps
  each matched cell's `contact`/`metals`/`vias` while erasing its device
  layers, so every abstracted cell's internal wiring is correctly reported as
  dead. On a standard-cell block the list scales with the instance count and
  dominates a report committed as a provenance record (the document
  `klt extract --check` reads). The new opt-in flag (request field
  `omit_dead_metal`) emits `dead_metal` as `[]` with `dead_metal_omitted: true`
  and keeps the counts in the new, **always-present** per-layer
  `dead_metal_summary` (`clusters`, `shapes`, `area_um2`, `by_layer[]`), which
  is byte-identical with and without the flag. The aggregate dead-metal
  `warnings[]` line keeps its counts and layers and points at that summary
  instead of at `dead_metal[]`; the netlist, `devices[]`, `nets[]`, every other
  field and the exit code are unchanged. `--check` passes on a flagged report
  and `--check --rerun` replays the flag from the committed
  `dead_metal_omitted`, so it shows no drift. Detection itself is unchanged, as
  is every run without the flag. Mirrors `klt erc --omit-antenna-tables`;
  additive and opt-in, no `schema_version` bump.

- **`klt layout-plan execute` ties a MOS group's body to the net the netlist
  already puts it on** (#5546, 2026-11-13): a `mos_array` / `diff_pair` /
  `esd_device` group's `B`/bulk terminal was deliberately left out of the
  per-device terminal map, so the group's own contacted tap pads (`TAP_PAD<k>`,
  #4143) and guard-ring taps stayed floating. The plan reported itself fully
  routed and `klt drc` reported 0 violations on a layout that could not pass
  LVS: every PMOS body extracted onto an anonymous `$<n>` well net, every NMOS
  body onto the deck-synthesized substrate net, and `klt lvs` came back
  `unmatched` on every MOS. The body net is now derived from the digest and
  bound group-level — one pin per group, on the first `TAP_PAD<k>` pad, or on
  the first `TAP_<side>` port when the group draws its own ring instead. A
  group whose declared devices disagree on their body net is an application
  error (exit 1) naming the group and the nets, rather than a silent short; a
  group with a body net and no tie port at all (a ring-less sky130 array)
  binds nothing and earns a `warnings[]` entry, suppressed when a `guard_ring`
  group's `net` (#5095) already names that net. No request or response field
  is added, removed or renamed; no `schema_version` bump. **Behaviour change:**
  a gf180mcu plan gains a pin per MOS group on its bulk net, so a plan that
  exited `0` can now exit `3` with that net in `unrouted_nets[]` and a reason
  in `unrouted_reasons[]` — an honest report of a tie that was previously
  missing. A group enclosed by its own ring typically needs
  `routing.cross_block_layer_role` for the tie to route out.
- **`klt evidence canonicalize`: ask for the view `--rerun` diffs, instead of
  copying the exclusion list** (#5541, 2026-11-13): `klt evidence canonicalize
  REPORT --kind {drc,lvs,erc,extract,synthesize,place-and-route,equiv}` emits a
  report reduced to exactly the fields that verb's `--check <report> --rerun`
  compares — the kind's by-path exclusion set *and* its bookkeeping
  canonicalizer (`run_id`, `script_path`, `blackbox_path`, `engine_logs`,
  `elapsed_s`, `extract`'s `net_id`/anonymous-`$N` normalization), with
  verdict-bearing fields untouched and keys sorted at every depth so the bytes
  are a function of content alone. A repo that commits a report as regenerable
  evidence can now commit *that* and diff the whole file, instead of
  hand-maintaining a copy of an exclusion list that grows per release and whose
  newer entries are nested rather than top-level — the failure that makes a
  staleness guard report a difference on every run, including two back-to-back
  runs of a byte-identical request. `provenance.pdk.ambiguous_sources` (#2564),
  present only on a machine carrying more than one PDK store for the variant,
  is removed for every kind. Equal canonical views of one kind mean that
  kind's `--rerun` reports no drift; the converse does not hold — `--rerun`'s
  comparison is directional and pair-dependent (committed-only `provenance`
  leaves surface as `not_compared` per #5866, `drc` drops the redefined
  `klayout_version_mismatch` flag across the #5660 boundary, and `klt lvs`'s
  pair-dependent tolerance #1952/#2692), so a whole-file diff of canonical
  views is the stricter check; the caveats are documented in
  [`docs/cli/evidence.md`](docs/cli/evidence.md). The pairing of a kind with
  its exclusion set and canonicalizer now lives in exactly one place
  (`src/klayout_tools/evidence_canonicalize.py`) which every verb's own
  `--rerun` reads, so the two cannot diverge. `--format` defaults to `json`
  for this sub-verb (the payload *is* the document); `--rerun` behavior and
  every report's own fields are unchanged, and no `schema_version` moves.

- **ASAP7 DRC now checks the upper-metal via end caps** (#3147, 2026-11-24).
  `V0.M1.EN.1`, `V1.M2.EN.2` and `V2.M3.EN.2` require the metal above the
  via to enclose it by at least 5 nm at one of two opposite ends and by
  5 nm or 0 nm at the other. The default deck reports 271 rule categories.

- **ASAP7 DRC now checks V1 enclosure by M1** (#3147, 2026-11-23).
  `V1.M1.EN.1` requires at least 5 nm and 2 nm on opposite sides of
  each via, in either order. The default deck reports 268 rule categories.

- The ASAP7 DRC deck now checks that V3 spans the local width of its
  horizontal M4 track. The default deck reports 272 rule categories
  (#3147, 2026-11-24).

- **`klt sim --cancel JOB_ID` cancels a batch fleet job** (#4351, 2026-11-23). The new job-by-id mode shells out to 2am's `batch-fleet-provision.sh cancel <job-id> --apply` (2am#6502), needs no request file (like `--job-status` since #5810), and exits `0` with the job's cancelled identity — or `error.code: "batch_cancel_nothing_to_cancel"` when the fleet has nothing live to terminate. `cancelled` is now a recognised terminal `status.json` state: `--job-status` reports `terminal: true`, and `--attach`/blocking polls fail fast with `error.code: "batch_job_cancelled"` instead of waiting on or collecting a job whose results will never come.

- **SG13G2 native LVS compares inductor and HV svaricap subcircuit-call references** (#5406, 2026-11-23).
  The runset receives its three-terminal L and four-terminal C cards with the original terminal order and parameters.

- **`klt sim --backend batch`: attest the models a per-section-corner-library
  request executed** (#5457, 2026-11-13): a request that selects its corners
  with `corners.process[].sections[].lib` (#2522) declares no `models.lib`, so
  #5321's `runner_models_lib_sha256` / `models_lib_comparison` pair was `null`
  and `not_comparable` by construction — the one request shape the docs
  recommend for off-host portability could never attest what it ran against.
  `environment.remote` (and each `fleet[]` member) now also carries
  `runner_corner_section_libs` (`[{name, sha256}]` lifted from the runner's own
  `environment.corner_section_libs`, `null` when unreported) and, when either
  side reported per-section libraries, `corner_section_libs_comparison`
  (`match` / `mismatch` with the unmatched `names` / `not_comparable` with a
  `reason`), compared by `(name, sha256)` pair membership so a shared basename
  or a `--batch-set` shard subset is not a mismatch. `models_lib_comparison`
  gains the `no_models_lib` reason, which previously read as the fixable-by-
  updating-the-image `runner_hash_unavailable`. Text output prints a
  `corner_section_libs:` line next to `models_lib:`. Missing data is never a
  proven mismatch and klt never fails a run on the verdict. Additive; no
  `schema_version` bump. See `docs/cli/sim.md` "Worker-observed environment".

- **`klt sim`: `monte_carlo.mismatch_scale` now works on ihp-sg13g2 (MOS)**
  (#5486, 2026-11-13): the scale resolved through one curated table of global
  mismatch switches (`mc_mm_switch` for sky130, `sw_stat_mismatch` for
  gf180mcu), so sg13g2 — which has no global switch at all — was refused, and
  an sg13g2 Monte Carlo campaign could not seed a scaled-sigma variant from
  the request and so could not declare a `yield_campaign.negative_control`
  for `klt signoff` item 6. sg13g2's MOS mismatch magnitudes are plain
  library `.param`s instead, so `klt` now **reads them out of the resolved
  model libraries at request time**: every `.param <name>_mm = <number>`
  reachable from the selected `mos_*_mismatch` section(s) is re-emitted as
  `.param <name>=<nominal × scale>` after the corner `.lib` cards, where the
  single-switch card already goes. Names and nominals are never hardcoded in
  `klt`, so a PDK pin bump cannot leave a stale value behind. **Additive
  JSON**: `environment.monte_carlo.mismatch_params` (object: parameter name →
  value written) accompanies `mismatch_scale` for a scanned family;
  sky130/gf180mcu responses, including `mismatch_param`, are unchanged, and a
  request that omits the field is unchanged. The reach is **MOS-only** — a
  selected `*_mismatch` section for another device family the netlist
  instantiates raises a new report-level warning
  `mismatch_scale_unreached_family`. Refused before any corner is dispatched
  when no `mos_*_mismatch` section is selected, when the libraries cannot be
  read on the submitting host, when they define no `_mm` sigma, or when a
  sigma they do define is not a plain numeric literal (an expression or a
  reference to another parameter — a scale-factor suffix such as `4n` is
  read normally), so a partially scaled run is refused as loudly as an
  unscaled one; off-host, the resolved cards ride the pushed points and
  `mismatch_params` is a **mandatory** runner feature, so a runner too old to
  apply them refuses the job rather than running it unscaled. The deck
  contents are verified byte-for-byte, but the effect on an ngspice run's
  sampled `stddev` is **not yet measured** against the real sg13g2 models
  (#5503). No `schema_version` bump. See `docs/cli/sim.md` →
  `monte_carlo.mismatch_scale`.

- **`klt extract --engine klayout-runset` can carry measured device
  parameters onto its `X` calls** (#5513, 2026-11-17): the new repeatable
  `--device-param CLASS:PARAM=NAME[:SUFFIX]` (request field `device_params`)
  appends `NAME=<value><SUFFIX>` to every call of `CLASS`, where `<value>` is
  the measured KLayout parameter, unscaled. The caller states the name and the
  SPICE suffix; there is no built-in per-PDK table. Before, every call was
  parameter-free, so a MOS or resistor drawn at a non-default size simulated at
  its subcircuit's default (an `sg13_hv_nmos` measured at 1.0 µm × 1.0 µm ran at
  0.35 µm × 0.34 µm). An unknown `PARAM` for its class is an error (exit 1), and
  the flag is refused under the default engine. `warnings[]` and the netlist
  header now name only what is *still* uncarried: a class with every parameter
  declared gets no dropped-parameter warning. The report gains a top-level
  `device_params` echo, **absent** (not `null`) without the flag. Additive; with
  no `--device-param` the netlist, header, `warnings[]` and report are
  byte-identical to before. `docs/cli/extract.md` also corrects the implication
  that the class terminal order always matches the subcircuit's pin order
  (true for `pnpMPA`, false for MOS: `S G D B` against `d g s b`), and gives
  the MOS recipe that cross-declares `AS`/`AD`/`PS`/`PD`. No
  `schema_version` change.

- **`klt characterize`: asynchronous set/reset arcs for sequential cells**
  (#5520, 2026-11-13): a sequential cell may now declare its async pins with
  `cell.async_pins` (an array of `{"pin", "kind": "clear"|"preset",
  "active": "low"|"high"}`, requiring `cell.clock_pin`). Each declared pin is
  held at its **inactive** level for the existing clock-to-output and
  setup/hold measurements, and gains two new kinds of Liberty group: a
  `preset`/`clear` propagation arc into each output it forces (one direction
  only -- `cell_rise`/`rise_transition` where the output is driven high,
  `cell_fall`/`fall_transition` where it is driven low), and `recovery_*` /
  `removal_*` constraint groups against the clock, found with the same
  lockstep bisection setup/hold uses. Which way each output is forced is
  *measured*, not inferred from `kind`, so a clear pin reads `clear` on `Q`
  and `preset` on an inverted `QN`. Removal passes on the clock edge being
  *ignored* (no output transition), so its entries report
  `reference_delay_ns` and `degradation` as `null`. Additive: the cell
  response gains `constraints[]` entries of `kind` `recovery`/`removal` and,
  **only for a cell that declares `async_pins`**, an `async_arcs[]` list --
  a request without them emits a byte-identical `.lib` and response. No
  `schema_version` bump. Worked example:
  `examples/characterize/request-dffsr.json`. Constraint probe decks now
  carry `.options abstol=1e-10`: a probe on the metastability boundary made
  ngspice 42 abort the whole transient at the release ramp's PWL breakpoint
  (`Timestep too small`), losing every probe batched into that deck. The
  emitted `.lib` is byte-identical with and without the card, on ngspice 42
  and 47 alike.

- **Simulation batch requests can select the longer-running `simlong` fleet profile with `batch.image_profile`** (#5578, 2026-11-24).

- **A huge JSON number is refused through the error envelope across the last
  inline finiteness guards** (#5580, 2026-11-24): the remaining inline
  "number, not a bool" guards moved onto the shared `_jsonnum` predicates,
  whose finiteness test returns `False` for an integer too large for a float
  where the inlined `math.isfinite(value)` / `float(value)` raised an uncaught
  `OverflowError`. A 400-digit integer literal in `klt em`
  (`mesh.length_unit_m`, `eps_r`, check limits, `options.timeout_s`),
  `klt fill` (`--spacing`, `--window`, `--fill-size`, `--fill-gap`),
  `klt gen-compose`'s placement-gate boxes, `klt place-and-route` /
  `klt post-route-sta` (`input_delay_ns`, `output_delay_ns`) and `klt sim`
  `slope_band` numbers now fails request validation with the usual message
  instead of a traceback. Two sites that tested finiteness as `0 < value <
  inf` — `klt lvs` `options.compare_timeout_s` and the `klt sim` noise
  `at_hz` / `band_hz` edges — accepted such an integer; they now refuse it as
  non-finite. Error `code`/`message` text is unchanged and `schema_version`
  is unaffected. Also adds `tests/test_jsonnum_inline_guards.py`, an AST walk
  that fails CI on any new inline number-not-bool guard outside `_jsonnum`.

- **`klt place-and-route` / `klt sim`: a huge JSON number is non-finite, not a
  crash** (#5580, 2026-11-17): the remaining private copies of the shared
  JSON-number predicates (`place_and_route_groups._is_finite_number`,
  `sim_process_legs._is_finite_number`, `route_request._is_number`) moved onto
  `_jsonnum`, whose finiteness test survives an integer too large for a float —
  it returns `False` where the inlined `math.isfinite(value)` raised
  `OverflowError`. A `region_um` coordinate or `order.pitch_um` beyond float
  range now fails `klt place-and-route` request validation with the usual
  message instead of a traceback, and the `klt sim` process-leg diagnostic
  treats such a measurement as non-finite and skips it. Error `code`/`message`
  text is unchanged; `schema_version` is unaffected.

- **One acceptance rule for every `LAYER/DATATYPE` parser** (#5605,
  2026-11-15): the five hand-rolled `"<layer>/<datatype>"` string parsers
  disagreed on what they accept -- the four `split("/")`-based copies took
  signed numbers (`-68/20` parsed as layer -68, `+68/20` as layer 68) while
  `klt tap-distance`'s regex rejected them. They now all delegate to one
  public shared-core rule (`klayout_tools._paths.parse_layer_datatype`,
  exposed to CLI flags as `klayout_tools.cli._parsing.parse_layer_spec`),
  which accepts digits only and tolerates surrounding whitespace. This is a
  user-visible tightening on six shipped verbs. Three are CLI flags: `klt
  stats --window-layer`, `klt seam-check --layer` and `klt interface-check
  --pin-layer-a`/`--pin-layer-b` now reject `-68/20`, `68/-20` and `+68/20`
  with a clean exit-1 error instead of silently accepting a layer that can
  match no geometry. The other three are spec-file fields: the shared helper
  the `klt erc`, `klt mom` and `klt power` spec validators already called was
  itself one of the loose `split("/")` copies, so their layer fields
  (`stackup[].layer`/`label_layer`/`active_layer`, `vias[].layer`, the
  `ties[]` layer fields, `devices[].body_layer`, `mom`'s stackup `layer`)
  accepted a signed spec too and now report it as malformed. `klt
  tap-distance` behaviour is unchanged (its parsers were already strict,
  including `--net-spec` layer fields, whose error message now comes from
  the shared helper). No `schema_version` changes: payload shapes are
  untouched, only flag/spec *validation*.

- **`klt gen` draws the sky130 low-Vt marker** (#5607, 2026-11-17).
  `mos_array` and `diff_pair` draw `lvtn.drawing` (125/44) alone over the
  device footprint when `params.voltage_flavor="lvt"` on `sky130`, for both
  `flavor="nfet"` and `"pfet"`. `klt extract --deck sky130` classifies the
  resulting devices as `sky130_fd_pr__nfet_01v8_lvt` and
  `sky130_fd_pr__pfet_01v8_lvt`, respectively. Previously this value resolved
  to no layer and produced a `drc_hints.notes` entry. No JSON fields changed.

- **`klt gen-compose` now reports composed-frame mirrors on every
  `blocks[].derived_ports[]` entry** (#5609, 2026-11-17): the entry's
  `label_um` and `landing.x_um`/`y_um` were the only per-block coordinates
  still in the **source cell's own** frame — un-oriented, un-translated —
  so a caller driving its own router or via-drop from them placed geometry
  at the wrong coordinates for any block not placed at the origin. Each
  entry now additionally carries `label_composed_um: {x, y}` and, when
  `landing` is non-null, `landing.x_composed_um`/`y_composed_um`, oriented
  by the block's `orientation` and translated by its `offset_um` (the same
  transform as `bbox_um` and the composed `ports[]`). The source-frame
  fields keep their exact values, so no JSON field changes meaning or moves
  — additive only, no `schema_version` bump.

- **`klt synthesize` accepts an abstract-less macro** (#5612, 2026-11-16):
  a `request.macros[]` entry may omit `lef` when it gives `verilog_blackbox`;
  identity comes from `cell` or the blackbox's single module, the instance
  count is keyed on it, and the response echoes `lef` as
  `{"path": null, "scope": "absent"}`. Additive; `schema_version` unchanged.
  `klt sta` and `klt place-and-route` still require `lef`.

- **`klt sim --attach` / `--resume` no longer report a credentials or
  throttling failure as "never submitted"** (#5613, 2026-11-19): the
  `job.json` existence probe behind the `--attach` precondition, shard-resume
  reconciliation and the deck-split attach paths read any non-zero `aws s3 cp`
  exit as "no such job", so an `AccessDenied`, an expired credential or an S3
  throttle surfaced as `batch_unknown_job` and sent the user looking for a job
  that exists. It is now the same `s3api head-object` probe `--job-status`
  already used: only a 404 / `Not Found` / `NoSuchKey` means "absent"; any
  other failure, timeout or spawn error raises a `batch backend failed: …`
  error carrying the AWS CLI's message (no `batch_unknown_job` code). The probe
  is bounded to 60 s (was 900 s) and no longer downloads the object body. A
  shard-resume that cannot tell whether a `pending` shard's job was uploaded
  now stops instead of resubmitting it. **Behaviour change** for callers that
  keyed on `batch_unknown_job` to detect a transport failure: that was never
  its meaning, and those cases now carry no `batch_unknown_job` code.

- **`klt em` extracts capacitance from labelled GDS regions using the PDK stackup and Geode/Gmsh** (#5617, 2026-11-18).

- **`klt sim` warns when the generated `save all` supersedes a body `.save`
  while waveforms are on, and reports `artifacts.raw_bytes`** (#5622,
  2026-11-17): the default `save_mode: "all"` silently widened a netlist body's
  `.save v(a) v(b)` to every node of the design, turning a 4.7 MB rawfile into
  7.9 GB with nothing in the report. A request-level `save_all_supersedes`
  warning (also in `--dry-run`) now names both facts and the remedies
  (`save_mode: "netlist"`, `save_vectors`); it fires only for a top-level
  `.save` with `save_mode` `"all"`, no `save_vectors` and `options.waveforms`
  on. `corners[].artifacts.raw_bytes` is added when a rawfile is kept. Additive;
  no emitted deck changes and the default `save_mode` is unchanged.

- `klt extract --abstract-cells --abstract-cell-lef` warns when the extracted
  substrate global connects only to LEF-merged substrate pins. The warning
  identifies the net and counts affected instances and cell types. A verified
  physical tie can be disclosed with `hints.layout_short_nets` for LVS, or
  drawn and labelled for extraction (#5632).

- **Added** (#5632, 2026-11-18): `klt lvs` accepts `hints.layout_short_nets` — the
  layout-side dual of `hints.short_nets`: `{"nets": [["vsubs", "VGND"], ...]}`
  merges each named group of **layout** nets on the layout's selected top
  circuit into one net (`Circuit.join_nets()`) before the comparer is built,
  and before `options.flatten_layout`, the `options.combine_devices*` steps
  and the gate-level power-only prune, so the tie survives all of them. Its
  reason to exist is the abstract-`--abstract-cell-lef` substrate case
  (#3749/#4571): the deck's synthesized substrate global (`vsubs`) is an
  isolated node when the tap cell is itself abstracted, so a PG-pin
  `gate-level-verilog` reference that ties body pins to the rails cannot
  match without the caller asserting the tie. Every applied group emits one
  new additive `mismatches[].category`, `hints.layout_short_nets_applied`
  (always `severity: "warning"`, `side: "layout"`), disclosing that the tie
  was asserted by the request, not read from the layout — a request whose
  only finding is this entry reports `status: "match"` with a nonzero
  `mismatch_count`. A net name that does not resolve, a malformed entry, a
  non-object value, or an object naming no `nets` key is an application
  error (exit 1), never a silent no-op; `"engine": "klayout"` only. Absent
  by default: a request without the key behaves byte-identically to before.
  Both changes are additive per `docs/json-contract.md` — a new optional
  request key and a new warning category — so **no `schema_version` bump**.

- Unconstrained placement skips timing-driven buffering, so a structural Liberty with no timing arcs can reach detailed routing (#5672).

- **`klt signoff --attest 8` now requires recognised evidence for every citation** (#5688, 2026-11-19).
  A spec row’s `citation` check passes only if the row cites at least one path
  and the classifier shared with `--manifest` grading recognises every cited
  file as an evidence envelope. Citing prose or schema-less JSON can therefore
  turn a previous `pass` into a `fail`. Recognition requires no particular
  envelope kind or verdict and does not verify hashes.
  Item 8 emits one `envelope` check (role `evidence`) per distinct cited path.
  Its `kind` is the recognised kind on success and `null` on failure.
  Item 9 adds a `reason` to the failed `pin` check (role `pdk`) when
  `pins.pdk` is present with a value other than a JSON object. These JSON
  additions use the existing `schema_version`.

- **`klt signoff --manifest` renders a per-spec-row table** (#5691,
  2026-11-17): a block manifest citing many `klt sim`/`klt yield` envelopes
  against a declared row set had no verb that produced the one artifact a
  pre-silicon reader wants — each spec row's limit, worst value, binding
  corner, verdict, yield estimate and the cited file behind each number — so
  every consuming repo wrote its own aggregator and re-derived the same joins
  (binding instance by *relative* margin, row attribution, cross-campaign
  reduce). When the manifest declares a top-level `spec_rows` map, the tier
  report now gains one additive top-level `spec_rows[]` block: one record per
  declared row, in declaration order, with `state` (`graded`/`gap`/
  `no_evidence`/`unattributable`), `worst` and `yield` quoted byte-equal off
  the cited envelopes, the binding measurement picked by minimum **relative**
  margin (`margin / |active bound|`; absolute-margin fallback with
  `relative_margin: null` when the bound is `0` or `limits` is absent;
  `error > inconclusive > fail > insufficient_evidence > pass` precedence),
  declared gaps carried as explicit no-evidence records, disagreement in
  limits listed under `limit_disagreement[]` instead of reconciled, and
  `sources[]` naming the file and measurement behind every number.
  `--format text` renders the same records as a table. A manifest that
  declares nothing omits the key entirely — no item verdict, `tier`,
  `row_coverage` or grading rule moves, and `--check` reports no drift on an
  upgrade alone. Additive: no `schema_version` bump.

- **LVS accepts escaped scalar ports in gate-level Verilog references** (#5693, 2026-11-23). A port such as `\O[0]` keeps its literal name through reference conversion and comparison.

- **`klt array-check` abutment: correct arrays no longer report false
  violations; the declared pitch is honoured and placements are checked per
  lane** (#5698, 2026-11-17): the abutment mode projected *every* placement
  of the unit cell onto one axis and tested each consecutive pair's gap
  against zero, so a unit cell placed on a 2-D grid reported spurious
  full-cell-width overlaps between stacked rows, and `--pitch P` was
  satisfiable only when `P` equalled the unit cell's extent along
  `--direction` — a mirror-abutted seam (`pitch < width`) or a spaced array
  (`pitch > width`) reported a false `gap`/`overlap` on every seam plus a
  false `length`, and raising `--tolerance` past a whole cell width to
  suppress the noise would have masked real defects of the same size.
  Placements are now grouped into lanes by their perpendicular extent and
  each lane is checked independently: `--count` is the per-lane population,
  the expected seam gap is derived from the declared pitch (`pitch - width`),
  `--tolerance` bounds the deviation from that expectation, and the lane
  extent is `(count - 1) x pitch + width` (the old `count x pitch` was right
  only when `pitch == width` masked the off-by-one-cell). Abutment violations
  carry an additive `lane` index and the record an additive `lanes` count; no
  `schema_version` bump. Arrays that previously reported `violated` on a
  geometrically perfect layout now report `clean`, and `kind` for `gap` /
  `overlap` names the deviation direction from the expected seam gap rather
  than a physical intersection. When pitch equals the cell’s extent, `expected_um`
  stays zero and `measured_um` keeps the positive gap or overlap magnitude
  and its existing description. For a nonzero expected seam gap,
  `measured_um` and `expected_um` are the signed actual and design gaps.
  Their difference is the deviation, and the description says how much
  wider or narrower the seam is than expected.

- **Changed** (#5704, 2026-11-20, `klt gen res_array` on sky130A `flavor`
  `high`/`xhigh`; drawn-geometry change, no JSON field changes,
  `schema_version` unchanged): the contacted end heads are now drawn
  **2.16 µm** long along the current-flow axis instead of the
  enclosure-derived 0.39 µm, meeting open_pdks `sky130A.tech`'s
  precision-resistor contact-extension rule (`extend xpc/a xhrpoly,uhrpoly
  2160`, "poly contact extends poly resistor by < 2.16um", `licon.1c +
  li.5`) that the PDK's own Magic DRC reported once per head under both
  `drc(fast)` (its default style) and `drc(full)`; verified live
  (2026-11-17, Magic 8.3.683, open_pdks `c6d73a35f524`) that the reproducer
  cell reports `No errors found.` in both styles after the change. The
  2.16 µm value is the foundry's own (`sky130A.tcl`'s `res_to_endcont
  1.985` + `end_contact_size/2` 0.095 + `poly_surround` 0.08), resolved
  from a new per-(PDK, flavor) table with no new request parameter, so a
  unit's total length grows 2 × (2.16 − 0.39) = **3.54 µm** per
  `high`/`xhigh` unit and the unit pitch moves accordingly. The recognised
  body segment (`poly.res` span, so the extracted `L`/`R`), the 0.19 ×
  2.0 µm licon slots and the 2.2 µm pad height are unchanged; every other
  family/flavour (sky130 `generic`, gf180mcu, sg13g2) and every
  `metal_level` request draws identical geometry to before.

- **`klt formal` now rejects an unreadable RTL source at request validation**
  (#5718, 2026-11-18): `klt synthesize`, `klt equiv` and `klt
  functional-verification` probed each `request.sources` entry with
  `open(path, "rb")` and raised a named request error, but `klt formal`'s own
  copy of that loop only checked that the file existed. An existing-but-unreadable
  source (for example a `chmod 000` file) therefore passed `klt formal`
  validation and failed later, outside request validation, instead of getting
  the clean error its siblings give. All four verbs now resolve each source
  through one shared `resolve_readable_files` helper in `request_paths.py`, so
  they cannot drift apart again. **New request-error path, no JSON field
  changes:** `klt formal` raises `FormalError: could not read source
  '<entry>': <OSError>`. Every existing message is byte-identical (`RTL source
  not found: …`, `source not found: …`, `<label> source not found: …`), and
  `klt formal`'s optional `sources` (`null` / `[]` with `netlist_path`) is
  unchanged.

- **`klt drc --engine both` now carries the first verified rule group and a
  structured `comparison.reason`** (#5720, 2026-11-17): the shipped
  `drc_crosscheck.RULE_MAPPING` was empty, so every real cross-check reported
  `state: "not_comparable"` with `groups: []` and every rule `unmapped` —
  telling the caller nothing about whether the two decks agree. It now ships
  exactly one verified group for `gf180mcu`, curated
  `comp.enclosing.contact.1` ↔ native `CO.4` (verified on a live `gf180mcuA`
  run: the same 16 contact-enclosure markers on both sides, overlapping
  exactly), so `groups` is non-empty and that pair's own verdict is reported.
  Curated `comp.width.mv.1` ↔ native `DF.1a_MV` stays deliberately unmapped:
  since #5719 both sides exclude the `mvsd`/`mvpsd`-marked LDMOS drains, but
  by different mechanisms (the PDK deck's boolean clip
  `comp_56v.not(mvsd.or(mvpsd))` vs. the curated `DerivedLayer`
  whole-polygon context stage), so the two still diverge on a
  marker-straddling polygon — a documented but unverified divergence, not a
  verified equivalence. The overall state is unchanged — an unmapped rule can
  never produce `agree_*`, so a real gf180mcu run is still
  `not_comparable` — but a new optional `comparison.reason`
  (`mapping_empty` | `group_not_covered` | `unmapped_rules_ran`,
  most-fundamental-first precedence) now says which of the three causes
  applied, on `not_comparable` only, in both the JSON schema
  (`docs/schemas/drc-response.schema.json`) and the `--format text` render.
  Additive; no `schema_version` bump; the six `comparison.state` tokens and
  their precedence are untouched. See `docs/cli/drc.md`'s `--engine both`
  section.

- **`klt extract` reports `nets[].structural_id`, a stable handle for
  anonymous nets** (#5735, 2026-11-17): every `nets[]` entry now carries the
  net's numbering-independent structural identity — the `$anon<...>` token
  `netlist_normalized_sha256` (#3407) and `--check --rerun` already derive
  from the net's sorted `<device>.<terminal>` attachment list, now also
  emitted per net. A testbench probing an unlabeled internal node can pin
  its measurement to that token and join an older report to a re-extraction
  on it, instead of re-deriving the node from device cards after every run
  (a renumbered `$N` probe still *resolves* — to a plausible but wrong
  node). `null` for a named net and for an anonymous net with zero device
  terminals. `--check --rerun` strips the field alongside `net_id` (it is
  content class, but a pre-field committed report lacks the key — stripping
  is backward compatibility), so `netlist_normalized_sha256` is
  byte-identical across the field's introduction and reports committed
  before it still verify `match`. `parasitics.nets[]` is untouched.
  Additive; no `schema_version` bump.

- **sky130 now reports a fully orphan via/contact cut** (#5737, 2026-11-18). Eight
  single-population `enclosing` rules opt in to `require_containment`
  (`li1.enclosing.licon1.1`, `met1.enclosing.mcon.1`, `met1.`/`met2.enclosing.via.1`,
  `met2.`/`met3.enclosing.via2.1`, `met4.enclosing.via3.1`, `met5.enclosing.via4.1`),
  so a cut sitting entirely off its conductor -- previously `clean` because the
  enclosure term only sees cuts that touch the metal -- now reports on its rule id.
  The seven multi-population sides (`diff.`/`tap.`/`poly.enclosing.licon.1`,
  `met3.`/`capm.enclosing.via3.1`, `met4.`/`capm2.enclosing.via4.1`) keep the legacy
  behaviour. A `licon1` with no `li1` above it is now itself reported, so a bare
  contact placed at a `klt gen` gate port needs an `li1` landing (0.08 um enclosure
  clears every generator case; generator output itself is unchanged and still
  clean). The off-grid rule block moved to `decks/sky130_offgrid.py` (re-exported
  from `decks/sky130.py`). No rule id, `DrcRule` field or schema change.

- **`klt lvs` `body_verification` reports what it inspected, and never reads
  `"verified"` when it inspected nothing** (#5749, 2026-11-16): the block
  gains an `inspected_count` integer (present in every branch, `0` for
  `"unchecked"`) and two dishonest `"verified"` renders are closed. (1) The
  check selected devices by exact equality with the deck's generic
  `nfet_class`/`pfet_class` only, so under `options.compare_mos_flavour:
  true` — where `split_layout_mos_flavours` has already renamed every
  flavoured device to `{base}__{flavour}` (e.g. `nfet__nvt`) before the body
  check runs — it inspected nothing yet reported
  `status: "verified"`, `device_count: 0`, indistinguishable from a block
  whose every body tie was drawn. Flavoured classes are now inspected like
  the generic ones: the same layout that used to read vacuously `"verified"`
  under `compare_mos_flavour: true` reads `"unverified"` with a non-zero
  `device_count`, agreeing with the `compare_mos_flavour: false` run of the
  identical GDS and deck, and `device_classes` names the extracted class
  (`nfet__nvt`). The `device.body_unverified` warnings and the block still
  come from one determination and now agree per flavoured class too. (2) A
  passives-only layout (no MOS device at all) also read the vacuous
  `"verified"`; zero eligible devices now reads `"unchecked"` with a `reason`
  naming the deck's MOS class names. Genuinely verified layouts are
  unchanged apart from the new field (e.g. `inspected_count: 2` on the
  gf180mcu drawn-tie inverter). The block remains a disclosure field: no
  `status` value is added or removed, and the block does not feed grading —
  `status`, `error_count` and `category_error_counts` are untouched. But
  the previously-skipped flavoured warning now fires, so on a
  `compare_mos_flavour: true` run over a layout with untied flavoured
  bodies `mismatch_count` increases by one per newly-seen class and
  `category_counts` gains a `device.body_unverified` key. A consumer that
  read `body_verification.status: "verified"` as "this run inspected
  bodies" must now also read `inspected_count`, because a pre-#5749
  `"verified"` may have inspected nothing. No `schema_version` change (`docs/schemas/lvs-response.schema.json`
  describes the new field). The determination moved from `lvs_mismatch.py`/
  `lvs_power.py` into the new `klayout_tools/lvs_body.py` with no behavior
  change beyond the above.

- **`klt sim` can pin the `trrandom` transient-noise stream and discloses
  transient-noise reproducibility on every qualifying run** (#5772,
  2026-11-16): a request-level `options.transient_noise_seed` (integer from 1
  through 2147483647 inclusive, ngspice only) emits `setseed N` as the first command of every corner
  deck's `.control` block — measured on ngspice-47 to be the one placement
  that replays a `trrandom` stream (`.spiceinit` and `.options seed=` do not
  reach the generator) — and is echoed as
  `environment.transient_noise.seed`; the same seed reproduces measurements
  bit-identically and different seeds differ. The option pins `trrandom`
  only: `trnoise` remains unreplayable by every known route, and the new
  `environment.transient_noise.reproducibility_note` (present on every run
  whose netlist declares such sources, including runs with no
  `monte_carlo` — where the MC-scoped `unseeded_sources_note` never reached)
  states that scope per kind found, replacing the old wording's two
  half-truths. The MC-scoped note, its stderr warning and the
  `monte_carlo` field placement are unchanged; decks are byte-identical
  without the option; `engine: "xyce"` refuses it; off-host runners that
  predate the field fail the collected report by name
  (`check_transient_noise_seed_echo`). No `schema_version` bump (additive
  request field + additive `environment` members).

- **`klt synthesize` gains `--yosys-timeout-s` and `KLT_YOSYS_TIMEOUT_S`** (#5773, 2026-11-17): the per-invocation Yosys wall-clock watchdog (default 300 s) previously had no override that survives the way the flow is actually driven — a repo script, a CI step, or a `--check` freshness gate that fixes the argv. The request document's `yosys_timeout_s` field (0.9.2) required authoring a document; on a shared host under load a legitimate synthesis could exceed 300 s and be killed mid-`abc` with no user-controllable remedy short of monkey-patching the installed constant. Three sources now set the budget, resolved as `--yosys-timeout-s` > `$KLT_YOSYS_TIMEOUT_S` > `request.yosys_timeout_s` > the 300 s default — env beats the request field because the variable is a property of the *host*, not of the design (#5809: a `--check`-style gate fixes both argv and request, so the environment is the operator's only lever). Unlike `klt sim`'s clamping `KLT_SIM_MAX_WORKERS` this is a straight override: every *provided* source is validated against the shared `YOSYS_TIMEOUT_MAX_S = 3600` cap with one error shape naming that source, and unset **or empty** env means "no override" (matching `KLT_SIM_MAX_WORKERS`' convention). The watchdog kill message now names all three remedies (`raise --yosys-timeout-s, $KLT_YOSYS_TIMEOUT_S or request.yosys_timeout_s to allow more time`) so a watchdog kill is distinguishable from a Yosys failure. The budget reaches every entry point — the CLI, a direct `run_synthesize(...)` library call, and `--check --rerun` (both re-bind per run; the flag must be re-passed on `--rerun`, like `--equiv-timeout-s`) — and the echoed `yosys_timeout_s` / `provenance.yosys_timeout_s` report fields now appear when the budget came from the flag or the env var too (absent when no override anywhere, so committed reports are unchanged). In the `--check --rerun` diff the budget is run-scoped bookkeeping, not a verdict field: raising it on a rerun is not drift. The `help abc` capability probe deliberately keeps the 300 s default (it never raises). Unchanged: the default itself, the per-trial payment under `arithmetic: auto`, `klt techmap` (no Yosys through this path). No `schema_version` bump. See `docs/cli/synthesize.md`'s "Yosys budget overrides" section.

- **`klt sim` names device instances whose vendor `mult` and acting `m=`
  disagree** (#5779, 2026-11-17): sky130's device subcircuits declare a
  vendor `mult` parameter and never forward it to the inner primitive as a
  device multiplier, so a netlist carrying `mult=6` and no `m=` simulates a
  **1x** device with no signal from any step of the flow. After the corners
  run, `klt sim` lints the netlist's instance cards against the device
  subcircuit texts of the scanned `.include` closure (text-driven — a body
  `m=` referencing `mult` is forwarding; a mismatch expression like
  `sqrt(l*w*mult)` is not) and reports three verdicts: `mult=N` (N>1) with
  no `m=` → finding `drive_1x` (simulates 1x); `m=M` with `mult` absent (M≠1) or
  unequal → finding `drive_mismatch_disagreement` (the drive and vendor
  multiplier settings differ); `mult=N m=N` → clean. Findings are **warning-only**
  in a new additive `environment.device_multiplier` (`findings`, plus
  `note` when the closure cannot verify an instance, `unevaluated` for
  non-numeric `m=`/`mult=` values, `not_scanned` for unread closure parts):
  the exit code and every existing field are unchanged. Keep `m=N` and
  `mult=N` for an N-times device. The effect of `mult` on Monte Carlo
  mismatch depends on the model. For example, the sky130 `nfet_01v8`
  uses `sqrt(l*w*mult)` in its mismatch sigma denominator. Non-numeric
  values and subcircuits absent from the closure are disclosed, never guessed. See
  [`docs/cli/sim.md`](https://github.com/2AMLogic/klayout-tools/blob/main/docs/cli/sim.md)'s "Device multiplier warnings" and
  [`docs/json-contract.md`](https://github.com/2AMLogic/klayout-tools/blob/main/docs/json-contract.md).

- **Added** (#5791): `klt power`'s spec schema accepts the resistance
  counterparts of `current_limit_source` — `stackup[].sheet_resistance_source`
  and `vias[].resistance_ohm_source` (named to avoid colliding with the
  shipped `vias[].resistance_source` deck-provenance output field), free-text
  citations of where each resistance number came from. Both are echoed per
  contributed edge as `islands[].edges[].resistance_ohm_source` (`null` when
  the contributing role declared none). A via giving
  `resistance_ohm_source` without `resistance_ohm` is rejected: under
  `--deck` the number would come from the deck, so the citation would assert
  false provenance. Additive — `klt power`'s `schema_version` stays `1`.

- **`klt lvs --engine klayout-runset` now echoes the caller's own
  `--deck-file` form, and `environment.klayout_binary` records a basename**
  (#5795, 2026-11-17): a *relative* `--deck-file` used to come back
  absolutized in both `deck_file` and `provenance.runset.deck_file` — the
  only path echoes in that envelope that discarded the caller's form — so a
  report built from repo-relative inputs still failed
  `klt env-provenance lint-envelope` unless the caller also knew to declare
  `--allow-prefix`. Both echoes now preserve the caller-given relative string
  (resolution is unchanged: the flag still resolves against the current
  directory, and `--check`/`--check --rerun` of such a report must run from
  that same directory — the anchor caveat the relative `layout`/`reference`
  echoes already carry). An absolute `--deck-file`, or a `deck_file` set in
  the request document, echoes byte-identically to before.
  `environment.klayout_binary` now records the binary's basename (e.g.
  `"klayout"`) in default mode — the form portable mode already chose in
  #3991 — so the portable-only special case is gone; the version stays in
  `environment.engine_version` and
  `provenance.runset.klayout_application_version`, and an override remains
  visible in the echoed `options`. A default-mode runset report built from
  repo-relative inputs now lints clean with no declarations, and
  `lint-envelope`'s recommendation names `request.portable_paths: true` as
  the first-choice remedy for a `klt`-produced envelope. No field is added,
  removed or retyped; no `schema_version` bump.

- **`klt equiv` / `klt synthesize`: a WASI yosys dying as a bare wasm trap
  now names the ~4 GiB memory ceiling and the native-build remedy**
  (#5804, 2026-11-17): when the resolved `yosys` is a WASI/wasm build
  (e.g. `yowasp-yosys`), a heavy query — `sat -seq <depth>` over a large
  flattened netlist — can exceed the wasm32 guest's ~4 GiB linear-memory
  ceiling and die mid-run with a bare `wasmtime._trap.Trap … thrown Wasm
  exception` traceback: exit 1, no yosys `ERROR:` line, so both verbs'
  error formatters fell through to the generic tail-of-output branch and
  the caller was handed `yosys exited with code 1:  Caused by:     thrown
  Wasm exception`, naming no cause, no engine, and no remedy. The new
  shared `wasm_trap_hint_if_applicable` helper (in the new
  `_yosys_error_messages` module, which now co-hosts both verbs'
  formatters `_yosys_error_message` and `_synthesis_error_message` so the
  detection cannot diverge between the verbs — the #1755 lesson; the
  extraction keeps `equiv.py`, `synthesize.py`, and `_provenance.py`
  within the per-file size ratchet) is appended by the no-`ERROR:`
  tail branch of both formatters when the captured output carries the trap
  signature: the hint names the WASI build, the ~4 GiB ceiling, and
  `request.yosys_binary`/`$KLT_YOSYS_BINARY` as the native-build remedy.
  A run that *does* carry a yosys `ERROR:` line is unchanged (the
  `ERROR:` line still wins), as is output with neither a trap signature
  nor an `ERROR:` line. Error-message text only; no JSON field changes and
  no `schema_version` bump.

- **`klt lvs` records PDK-rooted `provenance.pin_order_sources[].path` as
  `"$PDK_ROOT/<relative>"` by default** (#5812, 2026-11-17): the default report
  echoed the absolute install path of each library pin-order file, so a
  committed report leaked a home-directory path that `klt env-provenance scan`
  flags. Files under the resolved PDK root now use the same token
  `portable_paths: true` already produces; `reference.pin_order_files` entries
  outside the PDK root stay absolute. The value changes, the type does not: no
  `schema_version` bump, no new fields. This is a narrow exception to #3798's
  byte-identical-by-default rule for this one field. Chip repos whose committed
  LVS records now fail `klt lvs --check` should re-mint them, not hand-edit.

- **Added** (#5817, 2026-11-19): every `klt signoff --attest` command check that actually
  launched -- passing, failing and timed-out alike -- now carries an additive
  `duration_s` number (observed wall time in seconds, one decimal) in the
  live `--format json` result, and `--format text` names it on the check's
  line (`... (exit 0) in 99.6s`), so a check drifting toward its declared
  `timeout_s` budget is visible before the timeout fires. Live-only, exactly
  like `output_tail` (#4698): never written to an `--output` envelope, never
  in the `--check` diff, so the committed bytes and their content hash stay
  reproducible across runs; a command that never launched
  (`error: "launch_failed"`) and a skipped or carried `local_only` command
  omit the field. Additive, so no `schema_version` bump.

- **`klt sta --check REPORT` / `--rerun`** (#5841, 2026-11-17): a committed
  `klt sta --format json` report can now be re-verified against its request, as
  `klt place-and-route` and `klt synthesize` already allowed (#2224). Cheap mode
  re-hashes the geometry source and liberty(ies) against the report's
  `provenance` digests (naming the moved corner on a multi-corner report);
  `--rerun` re-runs the analysis and diffs verdict fields, excluding version
  echoes, `engine_log` and the non-reproducible `sdf.content_hash`. Exit `0`
  match, `3` drifted. Additive: the `sta` report and its `schema_version` are
  unchanged.

- **Added** (#5847): `klt signoff --manifest/--fleet` renders — and the same
  modes' `--check` — accept `--require-grading-ruleset sha256:<hex>`: the
  command refuses (exit 1, the error envelope on stderr, zero bytes on
  stdout, no evidence command run) unless the running build's
  `grading_ruleset_id` equals the given id, checked before the manifest is
  read. On a match the output is byte-identical to the same run without the
  flag. Print the id with `--describe-grader` or
  `klt version --format json`; refused with `--attest`,
  `--describe-grader` and plain envelope aggregation, or for a value that is
  not `sha256:` + 64 hex digits. No `schema_version` bump.

- **`klt functional-verification --check` verifies a committed report's request, sources, synthesized netlist, and original SDF without running a simulator** (#5855, 2026-11-18).

- **`klt signoff --attest 8` accepts `uncited_rows`: a known, owned spec-row
  gap can stay visible instead of failing the attest or hiding the row**
  (#5856, 2026-11-17): item 8's inventory had no counterpart to item 9's
  `unbenched_rows`. Every declared row needed a citation, and the only way
  to keep `--attest 8` green while a row had no citable evidence yet was to
  drop the row from `spec_rows` — making the gap invisible to the grader,
  exactly what `unbenched_rows` exists to prevent for item 9. An item-8
  inventory may now declare `uncited_rows: [{"row": "<id>", "issue":
  <positive int>}]`; each entry emits a **passing** `uncited_row` check
  (role `row`, fields `row`, `issue`) in place of the row's failing
  `citation` check, and renders in text output, so the coverage boundary is
  visible without diffing `spec_rows` against `citations`. The row must be
  declared in `spec_rows` and carry no citation — a row both cited and
  listed, an undeclared row, or a malformed entry is refused (exit `1`)
  exactly as item 9 refuses a malformed `unbenched_rows`. Whether an
  uncited row should fail T1 item 8 is a grading-policy decision this
  producer does not make. On `main` only: `klayout-tools==0.9.2` refuses
  `uncited_rows` as an unknown field.

- **`klt sim`: sub-milli `corners.supply_v` values no longer collapse into
  one corner** (#5870, 2026-11-17): a supply rail value finer than three
  decimals used to be spelled into the `corner_id` with `.3f`, so any two
  grid points differing only below 1e-3 resolved to one `corner_id`, shared
  one artifact directory and one `--resume` key, and one simulation was
  silently mis-attributed to every colliding point. The supply label is now
  lossless — `.3f` when that spelling round-trips (every existing label,
  and every example in `docs/`, is byte-identical), the shortest round-trip
  decimal otherwise, the rule `corners.params` set in #3035. The crossed
  expansion now also refuses two points that resolve to one `corner_id`
  (mirroring `corners.units`; a `corners.variants` override collapsing two
  rungs to one ID is refused the same way, and `klt corner-matrix` reports
  such a request as invalid instead of diffing it), and on `remote`/`batch`
  a grid containing such a value must be answered by a runner that echoes
  the dispatched IDs — a legacy-`.3f` runner response fails with error code
  `supply_precision_unsupported_worker` instead of returning duplicated
  measurement sets.

- **`klt signoff` accepts repeatable `--artifact-manifest PATH` with `--manifest` or `--fleet`** (#5882, 2026-11-19).
  If signoff cannot fetch or verify the bytes for a cited `artifact:<key>`, it
  grades the item `unmet` with reason `artifact_unavailable`. The report records
  the artifact URI in `detail.artifact` and the diagnostic in `detail.problem`.
  The new reason is additive within the existing `schema_version`. Grading is
  unchanged when both the flag and an `artifact:` citation are absent.

- **`klt extract` no longer spends ~95% of its wall time re-walking every
  active island on marker-flavoured decks** (#5893, 2026-11-17): three
  Python-level scans around KLayout's `LayoutToNetlist` pass intersected
  whole-chip unmerged regions once per active island — the MOS-capacitor
  claim scan (inside `device_extraction`), the unsupported-device
  diagnostic's flavour-island re-scan, and the per-gate flavour split's
  gate build. Each now computes its whole-chip region once (merged, and
  restricted to islands that can actually claim), and the split returns a
  wholly-inside-the-marker island without touching gate geometry. The new
  `timing.stages.unmodeled_marker_diagnostic` complements the existing
  `unsupported_devices` stage so both diagnostic costs are visible.
  Measured on the 166 KB ttgf0p2 `tt_um_MATTHIAS_M_PAL_TOP_WRAPPER` block
  (33,582 devices): 2,262.7 s → 83.6 s total, netlist byte-identical; the
  2x2 `tt_um_2048_vga_game` (66,459 devices) went from a 300 s timeout to
  112.0 s on the same host. The extra timing stage is additive and keeps the
  current `schema_version`.

- **Added** (#5894, 2026-11-17): `klt pex --resistance-graph` echo entries
  (`extraction.resistance_graph.nets[]`) now also carry `terminals` and the
  full `pair_resistance_ohm` matrix, copied verbatim from `klt extract`'s own
  per-net graph. The lumped `resistance_ohm` a `legacy` net keeps is a series
  sum of all the net's fragments, so a tree-routed net's total can overstate
  the terminal-to-terminal path (stub arms to terminals that carry no DC
  current, e.g. MOS gates, are summed in), and nets with three or more
  terminals always keep `legacy` — the pair matrix is what a caller reads
  for the path resistance between two named terminals. Echo fields only; no
  solver or netlist change. Output without the flag is byte-identical; no
  `schema_version` bump. See `docs/cli/pex.md`, `docs/cli/extract.md`'s
  "Terminal-aware resistance graph" and "Known limitations of the series
  sum" notes, and `docs/json-contract.md`.

- **`klt gen --pdk-pcell` child-cell naming documented** (#5933, 2026-11-17):
  `docs/cli/gen.md`'s `--cell-name` bullet now states that under `--pdk-pcell`
  the child keeps the vendor PCell's own name (e.g. `cap_mim`), independent of
  `--cell-name` -- unlike built-in generators' `<cell-name>__core`. Docs and
  a hierarchy test only; no generated bytes change.

- **`klt formal` now uses the same multi-source input hash as `klt equiv` and
  `klt synthesize`** (#5959, 2026-11-18). For two or more input files,
  counting both the netlist and any sources, `provenance.input.content_hash`
  changes once to match the shared scheme from #1112. Regenerate any report
  that pins the old multi-source hash. Single-input reports keep their
  existing hash.

- **`klt signoff --manifest`: a `yield` evidence entry can pin its samples
  companion through a committed artifact-store manifest, offline
  (#5963, 2026-11-18)**: a file-backed entry may now carry
  `artifact_manifest` (repo-relative path to a committed
  `*.manifest.json`) plus optional `artifact_member`. When the samples
  document the `klt yield` report names is not on disk, the grader reads
  the named member's recorded `sha256` from the committed manifest — the
  same manifest reader `klt artifact verify` uses — and compares it
  against the entry's `content_hash` pin: `verified` or `stale_evidence`
  exactly as a disk re-hash would, with no broker, no environment and no
  network at grade time. The citation discloses
  `content_hash_basis: "artifact_manifest"` and `input_verified: null`
  (the bytes were not re-hashed; `klt artifact get`/`verify` remain the
  byte-level check). A store-resolved hash never supplies a verdict: the
  envelope itself stays committed and file-backed (operator ruling
  2026-11-17, option `a`). An unreadable/invalid manifest, or a missing,
  duplicate-named or basename-ambiguous member, leaves the hash unresolved
  with a named `content_hash_unresolved` reason (`manifest_unreadable`,
  `manifest_invalid`, `member_missing`, `duplicate_member`,
  `ambiguous_member`); a non-string key value renders that one item
  `invalid_evidence`. Entries without the new keys, and samples files
  present on disk, grade byte-identically to before.

- **A 400-digit JSON integer is a documented error envelope, not an
  `OverflowError` traceback, across every request-JSON number guard**
  (#5994, 2026-11-17): `math.isfinite` raises `OverflowError` when handed the
  `int` the stdlib JSON parser produces for a huge integer literal, so any
  request field guarded by the hand-rolled
  `isinstance(..., bool) or not isinstance(..., (int, float)) or not
  math.isfinite(...)` chain crashed with a traceback instead of the verb's
  documented error (the same defect class #5891 fixed in five validators).
  All 28 raw-JSON guard sites now route through
  `_jsonnum.is_finite_number`, which catches the overflow: the eight curated
  sites (`sim_corners` nodeset volts, `sim_passes` alter values,
  `sim_batch`'s `max_job_seconds` / `capacity_wait_s` / `interrupted_grace_s`,
  `keepout_check --margin`, `sim_settled` `tol_pct`,
  `constraints.power_activity`) plus the same-shaped guards found by
  re-reviewing every `math.isfinite` hit (`clock_uncertainty_ns`,
  corner-matrix measurements, ERC antenna ratios, place-and-route request
  numbers, resistance-graph resistors, attestation timeouts, ngspice options,
  nodeset matches, `mismatch_scale`, corner-point params, crossings levels,
  step alters/pwl vectors, supply-relative fractions, Tian starts, abc_constr
  loads, yosys timeouts, yield target sigmas). Exception types and wording
  are unchanged for ordinary input. Engine-float `isfinite` uses are
  untouched; no output-shape change; no `schema_version` bump.

- **The `klt gen-compose` reference explains how its declared placement envelopes can understate drawn geometry and how to measure the output GDS with `klt cells --top`** (#5998, 2026-11-18).

- **LCOV artifact paths** (#6005, 2026-11-22).
  Breaking change to `klt functional-verification` response schema 4. `coverage.info_path` now identifies the LCOV file by its request-repository-relative path, scope, and SHA-256 digest. Text output prints the local filename. With waveform tracing enabled, `trace.path` remains an absolute path and can trigger a provenance lint finding.

- **`klt extract --pins` orders a drawn pin label containing a literal pipe**
  (#6021, 2026-11-17). A single label drawn as `Y|ybar` can be declared as
  `Y|ybar`; its escaped SPICE token `Y\x7cybar` occupies the declared slot.
  When `Y` and `ybar` are two labels on one net, declare either component
  to promote it. Declaring only their joined display spelling leaves it
  internal. The promoted pin keeps the writer's `Y|ybar` token. Ordering
  also accepts whole tokens already present in the header. For disconnected
  same-label nets (#2000), all matching ports stay promoted in their existing
  relative order, so `pin_count` can exceed the number of declared pins.

- **`klt gen-compose`'s new `routing.minimal_ladder` sizes a via-drop ladder's
  intermediate pads at their own deck floors** (#6058, 2026-11-19): a
  multi-hop ladder draws a landing pad on every plane it crosses, each at
  least the fixed contact-derived 0.42 µm baseline even where the resolved
  deck's own rules for that `(landing, via)` pair allow less. With
  `routing.minimal_ladder: true` (default `false`), every *intermediate* hop
  pad — the levels between the backbone's plane and the pin's own layer —
  resolves to its per-pair floors (minimum area, minimum width, plain
  enclosure, and two-adjacent-edges enclosure), dropping the baseline; the
  two terminal pads per endpoint keep today's sizing. On sky130A a met1
  intermediate pad over via1 shrinks from 0.42 µm to 0.32 µm
  (`met1.enclosing_adjacent.via.1`), enough to route a neighbouring net past
  the ladder where the default pads violate `met1.space.1`, with the full
  curated deck still clean on the composed GDS. The route-vs-route collision
  checks measure the same shrunk footprints drawing inserts; a pair whose
  deck declares no enclosure rule keeps the baseline (never shrunk on
  missing information). `nets[].legs[].via_drops[]` entries gain an additive
  `terminal_landing_layers` field naming the subset of each hop's
  `landing_layers` that are terminal planes. The flag cannot be combined
  with `routing.landing_pad_size_um` (application error naming both fields),
  and a request with it omitted or `false` composes byte-for-byte today's
  output.

- **`klt drc --check --deck-file` on a curated report is now an error** (#6070,
  2026-11-17): `--check` silently ignored `--deck-file` for a single-engine
  curated report while `--check --rerun` rejected it, so the same input had two
  contracts. `--check` now exits `1` with the standard error envelope
  (`--deck-file cannot be combined with --check on a curated report`), matching
  `--rerun`. A `klayout`-engine report and an `--engine both` report (the
  override still reaches the native side only) behave as before. No JSON field
  changed.

- **A met item-8 citation echoes the attestation's scope `description`** (#6111, `klt signoff`; additive — no `schema_version` bump, 2026-11-19): `citation.attestation` on a met item-8 generic citation now carries `description` when the cited `klt signoff --attest 8` envelope has a non-empty `attestation.description`, so the claimant's scope disclosure reaches the tier record as it already does for items 1, 2, 9 and 10 via `artifact_binding`. The key is omitted otherwise, and a `tool_produced: false` block is unchanged.

- **STA report verification rejects unknown top-level request fields** (#6151, 2026-11-22).
  Fresh runs and `--check` now return the same request error for a misspelled field.

- **`klt gen mos_array --mos_cap` on gf180mcu now draws DRC-clean MOS
  capacitors (`DF.1c`)** (#6170, 2026-11-17). The `MOS_CAP_MK` marker covered
  the array's whole `voltage_flavor` margin box, which reached the 0.42 um
  guard-ring `COMP` and made every array report four ring-wide
  `comp.width.moscap.1` violations; it now covers only the unit devices (the
  device `COMP` itself was already >= 1 um at `w_um` >= 1.0). Because the
  channel is `w_um` wide, no S/D geometry can pass a 1 um width rule below
  that, so `mos_cap` now rejects `w_um` < 1.0 with a `GenError` naming
  `comp.width.moscap.1` (previously 0.22 um LV / 0.30 um MV were accepted and
  emitted a violating device). Non-`mos_cap` output is unchanged. No JSON field
  added or removed; `schema_version` unchanged.

- **Fixed** (#6218, `klt extract --distributed-rc --spef`): SPEF export now
  writes the reported ladder's segment resistances and per-node ground
  capacitances instead of raising `KeyError: 'resistance_ohm'` on a
  distributed terminal. Lumped SPEF output and the JSON report shape are
  unchanged; no `schema_version` bump.

- Monte Carlo reports and warnings now state which transient-noise sources replay when a separate transient-noise seed is set (#6225).

- **`klt sim`: an off-host `environment.engine_build.probe` now reports
  `"error"`, not `"absent"`, when sharded members failed the worker
  `--version` probe for different reasons** (#6260, 2026-11-17): a sharded
  `--backend batch` run whose members each recorded a different probe
  failure code folded the whole cluster into `"absent"` — the code that
  means "no capture at all". `probe` is now `"error"` with every member's
  code named in `reason`, so `"absent"` always means no worker probe code
  was reported. Only this one shape changes: `status`, exit codes and every
  numeric result are unaffected, single-code failures keep their own code,
  and the submitter's probe stays verbatim under
  `environment.client_engine_build`.

- **`klt lvs` preserves included subcircuits that share a deck's drawn-resistor or MoM-capacitor class name** (#6268, 2026-11-18).

- **`klt gen-compose` pad self-notch check rejects only a notch the pad
  introduces, and no longer merges the whole layer per candidate** (#6314,
  #7718, 2026-11-24): the `ports_from_labels` landing search's `self_notch`
  test (#5608) and `compose()`'s own-block pad check (#1520) now share one
  decision. It runs `notch_check` on just the layer polygons the pad touches,
  before and after dropping the pad in, and counts only edge pairs present
  after and absent before. Two consequences. A notch the macro already carries
  elsewhere on the layer (a legitimate clean macro can present one: the deck
  does not model sky130's `m1.3ab` wide-metal exception) no longer fails every
  candidate with a misattributed `pad ... notches the net's own metal`, and
  search and `compose()` agree on such a layer. And the per-candidate cost
  follows the touched polygons instead of the layer's polygon count (2.76 ms
  -> 0.047 ms per candidate on a 2000-polygon layer, about 59x, measured on
  one host; 0.020 ms at 10 polygons, so nearly flat). A pad that narrows or splits
  a pre-existing notch still rejects. Whole polygons are selected rather than
  clipping the layer to a window around the pad because clipping cuts a
  polygon that crosses the window edge and drops notches between pieces of
  what is one polygon on the whole layer. Additive: no JSON field changes,
  `schema_version` unchanged.

- **The `.meas` signal-position refusal's suggested card now replaces an
  existing `{...}` / `'...'` / `par("...")` wrapper instead of nesting
  `par('...')` inside it** (#6335, 2026-11-18): `klt sim` refuses these cards
  (none of the three works in ngspice) and still does, but the rewrite it
  offered kept the author's wrapper -- `{v(a)-v(b)}` suggested
  `{par('v(a)-v(b)')}`, `'v(a)-v(b)'` suggested `'par('v(a)-v(b)')'`, and
  `par("v(a)-v(b)")` suggested `par('par("v(a)-v(b)")')` -- each a card that
  aborts the deck. All three now suggest `par('v(a)-v(b)')`, with spaces
  inside the wrapper dropped. The quoted expression is the bare one, and in a
  `.control` block the `let` helper line and the `expr` measurement no longer
  carry the `par("...")` wrapper text. Message text only: the set of refused
  cards is unchanged, and no JSON field or `schema_version` changes.

- Batch image selection and simulator reports now use the same component comparison for engine version pins (#6378, 2026-11-22).

- **Liberty checks across SPEF corners** (#6384, 2026-11-22).
  For map-form SPEF requests, `klt sta --check` verifies the Liberty digest for every Liberty/interconnect corner pair and identifies missing or drifted entries by both corner names.

- **`klt gen-compose` label-derived-port landing search (`ports_from_labels`
  `access`) rejects a sub-spacing gap to the port net's own separate shapes
  (#6440, 2026-11-24)**: the sibling of #5608's notch test. A pad landing
  between two *non-touching* shapes of its own net (e.g. met2 islands
  0.0..2.75 and 3.25..10.0 um, port at x=3.0) leaves a gap to each that the
  deck's net-agnostic `met*.space.*` rule flags, but it is an inter-polygon
  gap, so `self_notch` (`notch_check`, intra-polygon) never saw it and
  `clearance` skips the net's own metal. Every pad layer is now also checked
  against the non-touching polygons within its `space` rule
  (`self_space`, a new category in the no-legal-landing error's per-category
  counts); a shape the pad overlaps is the intended landing and stays legal.
  The check is pad-relative and windowed, so a gap that already exists
  elsewhere on the layer rejects no candidate. `compose()`'s own #1520
  `_pad_self_notch_violation_um` is unchanged -- the search is intentionally
  stricter than that late check. `schema_version` is unchanged.

- **`.meas` signal-position refusal now suggests a rewrite the lint accepts, and
  one that computes the author's number** (#6444, 2026-11-18): for a group of
  references, a call, or a two-node `v(a,b)` with an outer operator beside it
  (`2*abs(v(a)-v(b))`, `v(a)-v(b)*2`, `2*(v(a)-v(b))`, `(v(a)-v(b))*2`,
  `-v(a)+v(b)`), the first suggested `par('...')` span left the operator
  outside, so the suggestion was itself refused and only the second pass
  converged. The span now holds the whole local expression on the first pass.
  The second pass also lost parentheses (`2*v(a,b)` became
  `par('2*v(a)-v(b)')`, a lint-clean card that ngspice evaluates to a different
  crossing time); a two-node reference or inner `par('...')` span bound to an
  outer operator is now quoted parenthesised (`par('2*(v(a)-v(b))')`) where the
  operator would otherwise rebind it. The set of refused cards is unchanged and
  no JSON field changed; only the text of the refusal message differs.

- **`klt extract` severs SB.10 enclosure bands in time linear-ish in
  recognised resistor bodies** (#6493, 2026-11-18): `_sever_terminal_enclosure_bands`
  (`src/klayout_tools/extract_passive_regions.py`) now judges each recognised
  body's cut against the **whole** terminal-layer conductor polygons
  interacting with that body's ring grown by two enclosure widths — a window
  that provably contains every polygon whose `outer.sized(enc_dbu)` dilation
  can reach the band (`sized` offsets by the square metric, whose
  convex-corner reach is at most sqrt(2)x the offset) — instead of running a
  full-layer subtraction and a full-layer sizing per component. Selecting
  whole polygons rather than clipping them keeps the polygon decomposition
  the full-layer loop sizes, so the cuts are geometrically identical for
  conductor at any angle, 45-degree routing included (#6688 review: the
  earlier clip-to-`ring.sized(enc_dbu)` window could leave a corner patch
  that bridged two conductor components the reference keeps apart).
  Regression-gated by an empty-symmetric-difference equivalence test against
  the previous full-layer loop over randomised Manhattan, 45-degree and
  off-axis staircase fixtures
  (`tests/test_extract_sever_enclosure_local_window.py`),
  while the helper-level cost stays ~flat per body: median 5-repeat timings
  on synthetic separated halo+lead structures (Python 3.14.9, KLayout
  0.30.12, `scripts/sever_enclosure_bench.py`) went from 2.83 s total at 500
  bodies (5.66 ms/body, rising ~80x from the 1-body figure) to 0.025 s
  (0.050 ms/body, flat within noise) — ~113x at 500 bodies, ~48x at 200. No
  schema, CLI, deck, or connectivity change; behaviour for every existing
  fixture (ordinary, wide-lead, exact-body, flavour, shared-halo) is
  unchanged.

- **`klt sim` captures model library, OSDI preload, and corner section library hashes before dispatch.** Reports retain those hashes if a file changes or is deleted during the run (#6508, 2026-11-18).

- **`klt power` reports the drawn cross-section density beside the per-row
  one** (#6525, 2026-11-18): each `ir_drop_map.nets[].islands[].edges[]`
  entry gains `cross_section_density_a_per_um` — `abs(Σ signed branch
  currents) / Σ row widths` of the highest-density eligible multi-branch
  section the edge lies in, `null` for an edge in no such section (a single
  row, a via, an ineligible cut, a member with no solved current, an unsolved
  island) and `0.0` for an eligible section with zero net current. #6475
  fixed the EM *verdict* on a lengthwise-split arm but left
  `current_density_a_per_um` — the per-mesh-row solver diagnostic — reading
  2× the drawn density on the stair-step case (0.0014 against 0.0007 A/µm;
  that is an example, not a bound); that field is unchanged, and the new one
  needs no declared limit, so a role the PDK publishes no limit for gets the
  drawn-section number too.
  Additive: no `schema_version` bump, and `em_verdict`, `coverage` and exit
  codes are byte-identical for identical inputs.

- **`klt signoff` identifies the file or store manifest used to check an evidence pin** (#6558, 2026-11-20). A stale evidence-file pin names the file to re-hash. An empty `artifact_manifest` path marks the affected item as `invalid_evidence`.

- **`klt gen-compose` `ports_from_labels` access search clears the landing pad that compose draws, so a pad exactly at the deck's spacing is no longer rejected for a one-DBU rounding difference** (#6572, 2026-11-18).

- **`klt functional-verification` labels combined request and proposal errors as `--mutations input`** (#6577, 2026-11-18).

- `klt pdk corners` reports an undecidable GF180 device flavour as `unknown` when a missing sub-library could consume a changed parameter (#6581).

- **`klt drc --check` names the positional `<file>` override in its JSON hint for a missing layout** (#6582, 2026-11-18).

- **`klt sim --op-lint` refuses a malformed `measurements` through the error
  envelope** (#6590, 2026-11-18): the default `klt sim` mode already rejected a
  non-array `measurements` or a non-object entry (#6245), but `--op-lint` read
  the same request without that check. A numeric `measurements` (`5`, `1.5`,
  `true`) escaped as a `TypeError` traceback, and `null`, a string, `{}`,
  `false`, `0` or a non-object entry were silently dropped, so one document was
  accepted by one mode and refused by the other. `--op-lint` now shape-checks a
  supplied top-level `measurements` with the shared validator before it starts
  ngspice: exit `1`, empty stdout, and the shared error envelope on stderr
  naming `request.measurements` or `measurements[<i>]` and the Python type. An
  absent key, `[]` and valid measurement objects behave as before, and
  `analysis` stays optional. No JSON field of a successful report changed;
  step-scoped measurements keep their existing lenient scan (#6412).

- **`klt pex --engine klayout-runset --deck <curated>` joins runset devices with curated parasitics by geometric net correspondence** (#6606, 2026-11-20). The runset leg is re-extracted as usual, a curated deck runs with parasitics, and the two are joined on strictly interior metal-geometry probe points (layer-identity matched, ≥99% by area); the curated lumped R/C network is merged into the leg. Unmatched nets and split/merge disagreements between the two engines are disclosed in `extraction.net_correspondence`, never silently dropped or merged. The measured decision and the refuted alternatives: `docs/design/runset-pex-net-correspondence.md`.
- **`klt signoff` refuses a parasitic-free pex leg for item 7** (#6606, 2026-11-20). A citation whose envelope discloses `extraction.parasitics_carried: false` (a plain `--engine klayout-runset` run) renders `unmet` with the new reason `no_parasitics` — the remedy is re-running the same artifact with `--deck`; a merged leg grades exactly as a curated one. The `pex_extraction` disclosure itself is unchanged.

- **`klt --help` and subcommand help point to the installed CLI reference pages in wheel installations** (#6624, 2026-11-18).

- **Clarified gf180mcu native DRC coverage.** The CLI can run the PDK's DRC deck. The golden-pair manifest fixtures still await a native-engine cross-check (#6632, 2026-11-18).

- **`klt draw` can patch a hierarchical layout in place.** Set `params.keep_hierarchy` to `true` with `base_gds` to preserve child instances when adding shapes and labels to the top cell (#6640, 2026-11-18).

- **`klt gen diode` now warns when `width_um`/`length_um` is off the
  manufacturing grid** (#6643, 2026-11-18): an off-grid size such as
  `width_um=2.003` drew `*.ongrid.*`-dirty geometry (`klt drc` →
  `violations`: `diff.ongrid.1`, `li1.ongrid.1`, `licon1.ongrid.1`, ...) with
  an empty `warnings[]`, while `mos_array`, `res_array` and `diff_pair` already
  warned for the same mistake. `warnings[]` now carries one `manufacturing
  grid` entry per off-grid edge, naming the grid (0.005 µm on sky130) and the
  nearest representable values below/above, read from the curated deck's own
  `ongrid` rule via the shared `_mfg_grid_warnings` helper. **Additive, but
  visible on sky130:** a request that previously returned `warnings: []` for an
  off-grid size now returns a non-empty list. Advisory only — the geometry is
  drawn exactly as requested and `klt drc` stays the authority; on-grid sizes
  are unchanged.

- **`klt signoff --attest` docs add the exec-wrapper `python3` PATH recipe for importing venv modules, and why a symlinked `python3` fails** (#6653, 2026-11-18).

- **`klt erc --check`'s `input_not_found` block now carries five keys, the
  same set as `klt drc --check`** (#6655, 2026-11-18): an echoed `file` or
  `spec` that names no existing file now attaches `path`, `resolved`,
  `found_relative_to_report`, `resolved_against` and `hint` — the shape
  `_report_verify_hints.input_hash_check` already gives `klt drc --check`
  and, as its first five keys, `klt lvs --check` (whose three entries add a
  sixth, `resolved_repo_root`, that ERC does not emit) — instead of ERC's own
  three-key copy (`path`, `resolved`, `found_relative_to_report`). The local
  copy is deleted; `erc.py` calls the
  shared helper. Because `--check` is mutually exclusive with `klt erc`'s
  positional inputs, the verb offers no input-override flag, so the `hint`
  names only the report's directory to run from — no "or pass …" clause for
  a flag that does not exist. Additive: the three existing keys are
  unchanged, `expected`/`actual`/`match`/`status` are untouched, and `klt
  lvs`/`klt drc --check` output is byte-identical. The deck line
  (`provenance.deck.content_hash`) still carries no such block. No
  `schema_version` change.

- **MCP tool and argument descriptions and standalone artifact verifier help link to CLI documentation on GitHub** (#6660, 2026-11-18).

- **The signoff guide shows how to re-attest evidence with CI’s pinned Git commit when `uvx` hangs** (#6663, 2026-11-18).

- **File-size ledger mismatch messages identify the candidate file, its ledger entry, and the comparison revision** in local runs and CI (#6518, #6683, 2026-11-23).

- **`klt sim` checks device multipliers inside included DUT files**
  (#6684, 2026-11-19). An `X` instance with `mult=6` and no `m=` can now
  produce a `drive_1x` warning when it appears in an included subcircuit.
  A finding from an include carries a `file` field to identify its source.
  Calls and definitions inherit the scope of their include site. Calls in
  parameterized DUTs are checked, including calls to sky130 primitives.
  Included calls between sky130 primitive-library members are omitted.
  The top-level netlist retains the #5779 findings and disclosures. See [Device multiplier warnings](https://github.com/2AMLogic/klayout-tools/blob/main/docs/cli/sim.md)
  and the [JSON contract](https://github.com/2AMLogic/klayout-tools/blob/main/docs/json-contract.md).

- **`klt report` shows each DRC engine’s status and violation total in cross-check reports** (#6700, 2026-11-20). When only the native engine finds violations, the report explains why the curated table is empty.

- **`klt lvs` preserves a subcircuit reached through a corner-selected `.lib '<file>' <section>` line when it shares a deck's drawn-resistor or MoM-capacitor class name** (#6705, 2026-11-23).

- **`klt synthesize` rejects a request-supplied ABC driving cell that matches a resolved `dont_use` pattern before running Yosys** (#6716, 2026-11-18).

- **`klt extract --deck sg13g2` extracts the spiral inductor as a three-terminal
  `inductor` device instead of merging its terminals** (#6726, 2026-11-18): an
  IHP `inductor2` winding is plain TopMetal2 under an `IND` marker, so its two
  terminals came out as one net (`merged_net_labels` `a|b`) with no device and no
  warning. The deck now recognises the winding (marker 27/0, `inductor2*` text,
  `LA`/`LB` pins), cuts it out of the top metals, and extracts `devices[].class`
  `inductor` with terminals `a`/`b`/`sub` (`sub` is the NWell net over a well,
  otherwise `vsubs`); `device_classes` gains `inductor`. `klt lvs` reads the
  `XD_$n a b vsubs inductor` card back as that device given a deck, so a bridge
  between the ports is a mismatch. Additive: a marker with an `inductor*` label
  that is not recognised (`inductor3`, an `LC` pin) keeps the old merge and adds
  a `warnings[]` entry. `27/25` and `63/0` move from `ignored_layers` to
  `device_recognition_only_layers`. Connectivity only -- `w`/`s`/`d`/turns are
  not measured.

- **`klt drc`/`klt lvs`/`klt extract` now parse `--deck-var` with one shared
  parser** (#6738, 2026-11-18): `klt drc` and `klt lvs` each kept a private
  copy of the `NAME=VALUE` parser `klt extract` already shared, and the copies
  had drifted (`klt drc` accepted a blank name, so `--deck-var =v` forwarded a
  nameless `-rd =v` global to KLayout). All three verbs now go through
  `cli/_parsing.parse_deck_options`. **Visible changes, all inside `--deck-var`
  input validation:** `klt drc --deck-var =v` is now an error (exit 1), as it
  already was for `klt lvs`/`klt extract`; whitespace around the name **and
  value** is now stripped by `klt drc`/`klt lvs` (`--deck-var "feol = true"`
  used to send the name `feol ` and the value ` true` verbatim; a value that
  genuinely needs leading or trailing whitespace can no longer be passed, as
  was already so for `klt extract`); and the error text for a malformed entry is now
  `--deck-var entry 'X' is not KEY=VALUE -- e.g. --deck-var poly_res=2k`
  (was `invalid --deck-var 'X': expected 'name=value' ...`) for all three. The
  error envelope's shape and exit code (1) do not change, and valid entries
  (including a repeated name, last-one-wins, and a value containing `=`) parse
  as before. Docs: `docs/cli/drc.md` and `docs/cli/lvs.md`'s `--deck-var`
  paragraphs.

- A sharded batch simulation marks a shard with missing remote metadata as lost and reports its shard index and job ID. Its unverified measurements stay out of the resume checkpoint (#6740).

- **Named deck pins include sibling rule sources** (#6741, 2026-11-18). Regenerate `sky130` and `sg13g2` pins when upgrading. Historical release hashes still resolve.

- **Fixed** (#6742, 2026-11-21). `klt extract --abstract-cells` connects
  routes that reach different pads of the same abstracted pin. Its warnings
  identify joined nets and any conflicting layout or DEF names that kept
  route trees separate.

- LVS now identifies extracted inductor X cards in a bare layout netlist and asks for the layout deck needed to recover the devices (#6743).

- **Item 9 verifies the pinned klt version** (#6758, 2026-11-19).
  `klt signoff --attest 9` and `--check` compare a declared `pins.tools.klt`
  with the running build, including development suffixes. A stale pin exits
  3 and reports both versions. A running build with an unknown identity
  records the comparison as unverifiable. Re-attest older envelopes that
  declare the pin to record the new `tool_version` check.

- **Functional-verification reports use portable RTL source locations in cocotb failure messages.** The raw JUnit XML retains the simulator’s original diagnostic (#6760, 2026-11-19).

- **`klt functional-verification` uses the request's base directory to select the
  repo for its `{path, scope}` envelopes** (#6762, 2026-11-19).
  `environment.sources[]`, `environment.{results_xml,test_log,build_log}`,
  per-seed `environment.initial_state.runs[].results_xml` and mutation
  `mutation_testing.results[].log_path` previously used the repo containing
  the invoking directory. They now use the repo containing the request file's
  directory by default. For stdin and inline JSON without `--base-dir`, the
  invoking directory is the base for relative request paths, so envelopes can
  differ between working directories. A fixed absolute `--base-dir` pins the
  classification repo for every request form. A relative `-o/--outdir` still
  follows the invoking directory, so output paths and scopes can change even
  with a fixed base. Present paths outside the selected repo have scope
  `external`, as do all present paths if the base lies outside every repo.
  The schema version, fields and digest calculation are unchanged.
  `klt em` and the OpenROAD engine logs keep their cwd anchor.

- **`klt em` artifacts and the retained OpenROAD log records use the request's
  repo for their `{path, scope}` envelopes** (#6764, 2026-11-21).
  `klt em`'s `artifacts.{mesh,spec,report,log}` and the OpenROAD engine log
  fields (`engine_logs[]` on `klt place-and-route`; `engine_log` /
  `corners[].engine_log` on `klt sta`, plus the corner-sweep and SPEF-STA
  invocations and the record embedded in launch-failure diagnostics)
  previously used the repo containing the invoking directory. They now use
  the repo containing the request file, so the same request over the same
  retained files yields one committed report from any working directory.
  Present paths outside that repo have scope `external` — including a mesh
  or `options.output_dir` in a second checkout even when the invoking
  directory is that checkout, and a request outside every repo (all
  artifacts `external`). Unavailable log fields keep `scope: "absent"`.
  Retained `invocation.json` files agree with the returned records. The
  schema versions, field names and digest calculations are unchanged;
  committed reports can change for runs whose invoking directory was in a
  different repo than the request (previously `repo`, now `external`, or
  vice versa). This retires the "keep their cwd anchor" note of #6762.

- **Gen-compose accepts sky130A 2×2 via arrays at the minimum cut spacing** on layers 69/44 and 70/44 (#6780, 2026-11-19).

- **`gen-compose` `ports_from_labels` lands correctly on a pin pad that lives
  in a translated child cell** (#6788, 2026-11-19): the label's net was
  resolved by a hierarchical connectivity probe, so a net that exists only
  inside a child cell came back in that child's own frame while the label and
  the clearance obstacles are in the macro's. On gf180mcuA the search then
  either returned a landing *off the pad* (`(1.21, 1.21)` µm for a pad
  centred at `(4, 3)`) or, with disconnected metal near that spot, rejected
  every candidate for clearance (`7225 candidate(s) rejected`); the same
  geometry flattened was always right. Connectivity now runs flat, so each
  occurrence of a child cell is its own net in the macro's frame and a
  hierarchical macro gives the same landing as its flattened copy. One
  consequence: the same label text on two *disconnected* instances of one
  child cell is now reported as ambiguous (two nets), exactly as it already was
  for flat geometry, instead of silently resolving to the first instance. No
  field is added, removed or retyped; no `schema_version` bump. The original
  host incident in #6572 is not attributed by this change (its GDS was never
  available).

- **`klt lvs --check` suggests `--reference` when it finds the missing reference beside the report** (#6802, 2026-11-19).

- **`klt sim`'s device-multiplier lint reads the subcircuit's declared
  `mult` default instead of assuming 1** (#6812, 2026-11-19): on a
  declaring-not-forwarding subcircuit, an instance that omits `mult=` now
  compares its `m=` against the header's declared default, matching how
  ngspice resolves the parameter (confirmed on ngspice 47 against a header
  `mult=4`: `m=4` with no `mult=` is the clean pair, `m=1` the
  disagreement). Before, the lint hard-coded an effective `mult` of 1,
  flagging the first as a false positive and missing the second as a false
  negative on any subcircuit whose default is not unity. No supported PDK
  ships one today (all 55 declaring subckts in sky130A/B declare `mult=1`;
  gf180mcuD declares none), so current closures lint exactly as before. An
  explicit instance `mult=` still wins over the header, a nonnumeric
  declared default (an `{expression}`) keeps the unity assumption, and the
  finding kinds, fields and raw instance echo are unchanged.
  `docs/cli/sim.md`'s "Device multiplier warnings" rule table now states
  the omitted-`mult=` cases in terms of the declared default.

- **MCP schema-resource descriptions link to CLI documentation on GitHub** (#6819, 2026-11-19).

- **Native KLayout DRC findings preserve attached RDB measurements** (#6823, 2026-11-21). Reports include the original value strings in `violations[].values` and detect changes on rerun.

- **`klt gen` checks the drawn guard-ring opening on gf180mcu MOS arrays**
  (#6827, 2026-11-21). It reports the implant spacing rule and the opening
  before writing GDS when a cut leaves less than 0.40 µm on the NFET p-plus
  implant or the PFET n-plus implant.

- **`klt extract --abstract-cells` no longer duplicates a hard macro's bus
  pins when the LEF and the GDS labels spell the bit index differently**
  (#6843, 2026-11-21): a macro's LEF declares an indexed pin `DATA[0]`
  while its own GDS label text spells the same bit `DATA<0>`, and the LEF
  merge (`_merge_lef_pins`) compared names literally — so the LEF spelling
  was appended as a *second* pin whose PORT rectangle then wired wherever it
  happened to land. On the SG13CMOS5L protocol emulator's SRAM macro
  (`RM_IHPSG13_1P_256x16_c2_bm_bist`) that duplicated all 96 indexed pins
  (205 emitted pins vs the macro's 109) and tied every copy to `VPWR`,
  taking as-routed LVS from 0 errors at `f979a965` to 227. The merge now
  compares through a per-bit alias key — bracket style (`<>` vs `[]`),
  leading zeros, and stacked dimensions (`A[1][0]` ≡ `A<1><0>`) normalize,
  distinct indices stay distinct — so the label's own pin name and access
  points win and the LEF spelling is never appended. Distinct indices and
  genuinely LEF-only ports (including #3749's substrate pins) merge exactly
  as before.

- **Fixed** (#6845). On SG13G2, `klt gen diff_pair` reports the drawn pSD
  opening and the `psd.space.1` spacing rule before writing an NFET
  guard ring with an undersized implant opening. A centered 0.665 µm west
  gap in the default pair draws a legal 0.310 µm opening.

- Landing-pad size errors identify the native GF180 top-metal runset or the resolved deck and report the required square side (#6849).

- **`klt sim` requires an array of objects wherever `measurements` is supplied**
  (#6856, 2026-11-21). This applies to top-level `measurements` in both
  `analysis` and `analysis_steps` requests and to `analysis_steps[].measurements`
  (#6245, #6412). Omit the key or use `[]` for no measurements. Explicit `null`
  is invalid.

- **Batch corner reports retain each worker's simulator launch thread pin alongside its preflight OpenMP setting** (#6857, 2026-11-20).

- **`klt signoff --format text` now discloses `content_hash_basis` on the
  `cite:` line** (#6861, 2026-11-20). A citation carrying
  `content_hash_basis` (issue #4893's `evidence_file`; any future token,
  e.g. a store-manifest pin, alike) rendered in text exactly like a digest
  the grader re-hashed off disk, because only the JSON format carried the
  basis. The text `cite:` line now renders `content_hash_basis=<token>`
  inside the existing parentheses, right after the `content_hash=` it
  qualifies, verbatim for any token and with no allow-list. A citation
  without the key (absent or `null`) renders the same line as before,
  byte-for-byte. Disclosure only: no verdict, JSON field or
  `schema_version` changes.

- **The batch convergence warning reports each worker’s simulator launch thread pin alongside its OpenMP setting** (#6869, 2026-11-21).

- **`klt pex --resistance-network` writes a multi-terminal net's resistance from the graph** (#6899, 2026-11-23): every net whose `--resistance-graph` solve is `ok` with three or more terminals and whose device terminals map one-to-one onto its graph terminals carries the Kron-reduced terminal network (one resistor per terminal pair, reproducing every `pair_resistance_ohm` by construction; two terminals of one device cannot be told apart by position and a drop that would disconnect the terminals is refused, both keeping the star with a reason) in place of the star, so tree-routed stub arms such as MOS gate straps stop adding series resistance to the current path. Per net, `extraction.resistance_graph.nets[].network` reports which network was written (`reduced`/`scalar`/`legacy`) and why any fallback happened; `extraction.model.resistance_network` states the mode for signoff citations. Off by default — byte-identical without the flag.

- **LVS layer and port diagnostics** (#6900, 2026-11-22).
  LVS reports ignored geometry layers for inline extraction, identifies misplaced top-cell label text, and lists one-sided port names with full counts and bounded samples.

- **ASAP7 provisioning can produce a self-contained descriptor root with Liberty, cell views, the KLayout routing layer map, and per-file source hashes** (#6901, 2026-11-21).

- **`klt signoff` grades runset device recognition on evidence, not on the zero-instance proxy; `klt lvs --engine klayout-runset` records reference-source device evidence; the sky130 LVS runset is pinned** (#6902, 2026-11-21). A matching sky130 runset report could never grade item 4 met: the #2870 proxy failed on any non-empty `coverage.declared_not_recognized` (classes with zero instances anywhere — no real block instantiates every class a PDK runset declares), the census compare was case-sensitive (sky130 with `convert_subckts` reads layout lower-case against reference upper-case), and `sky130.lvs` was not pinned. The grader now compares the per-class census case-insensitively and reads a new additive `device_census.reference_source` map (instance counts over the reference source re-read with the plain SPICE reader, `DEVICE_LIST` subcircuit calls plus primitive cards, upper-cased): a source card the converted reference does not account for is a device dropped on both sides and still fails `runset_unrecognised_device` (the grader checks each source class and credits the pinned SKY130 `special_nfet_01v8` rename only for recorded subcircuit calls converted by that deck); a report without the field fails closed — re-run `klt lvs` (the pinned digest equals the `sha256:5b4ede4b...` the committed sky130-usb2-phy reports record, so those re-runs are for the field only). `declared_not_recognized` stays in the report as disclosure. Failing items carry `detail.runset_device_gaps`. The pin adds `efabless/sky130_klayout_pdk@13d2572` `tech/sky130/lvs/sky130.lvs` to `pinned_runsets`.

- **`klt lvs --engine klayout-runset` never reports `match` beside a runset
  failure, the runset's strict top-port findings are first-class, and the
  mirrored-`inductor2` terminal-order defect is named** (#6903, 2026-11-21).
  A PDK runset may check more than its compare: IHP sg13g2's runs
  `compare && flag_missing_ports` by default (klt passes no
  `ignore_top_ports_mismatch`), and `flag_missing_ports` logs
  `Port mismatch '<layout>' vs. '<reference>'` entries into the `.lvsdb`
  cross-reference's log block — on a compare whose pairs are all `Match`.
  Those findings now appear verbatim as error-severity `port.name_mismatch`
  entries (`provenance.runset.xref_log` records the log,
  `strict_top_port_mode` the mode), and while any stands, `status` is never
  `match` — previously such a run read `status: "match"` next to the
  runset's own `Netlists don't match`. A mirrored, correctly wired
  `inductor2` additionally gets a warning `topology.known_limitation` entry
  (`mirrored-inductor2-terminal-order`): the runset orders the winding
  terminals by port x position, so the mirror extracts terminal-reversed;
  `klt signoff` renders the named reason `runset_inductor_terminal_order`
  for items 4 and 11 instead of a bare `check_failed`/`lvs_did_not_pass`,
  and never grades such a report `met`.

- **`klt pdk osdi` verifies a resolved installation's declared ngspice OSDI models** with portable file digests, optional exact pins and an isolated device-registration probe (#6904, 2026-11-21).

- `klt place-and-route` checks required signal and clock terminals against the
  final GDS. The route report names physically split nets and affected pins,
  fails on confirmed open routing, and records incomplete evidence as unchecked (#6905).

- **`klt functional-verification` accepts `testbench.plusargs` on the cocotb
  path** (#6906, 2026-11-21): the field the Verilog-bench form gained in
  #5006 now also works with `testbench.module` — one argv element per entry,
  forwarded to the simulator run (`Runner.test(plusargs=...)`; on Icarus they
  land after the `.vvp` path), so a DUT that loads a ROM image, seed or mode
  through `$value$plusargs` is verified unedited instead of gaining a
  tool-specific ifdef. Same shape rules and error messages as the
  Verilog-bench field; a plusarg *named* `klt_init_seed` is exit 1 (that name
  belongs to `options.initial_state`'s own generated plusarg) whether or not
  `initial_state` is set, and with `initial_state.mode: "random"` each
  per-seed run receives the user entries followed by its own
  `+klt_init_seed=<n>`. Entries are not path-rewritten: the simulator's cwd
  is the output directory (`<request_dir>/.klt/functional-verification` by
  default), so file arguments are absolute or relative to that directory.
  Plusargs apply under `options.sdf` and to `--mutations` baseline and
  variants alike, and `--check` validates the field offline. The report
  echoes them as `environment.plusargs` (`[]` when absent — the only change
  to an existing report); `provenance.input.content_hash` stays
  RTL-sources-only and does not hash a plusarg-referenced file. Additive; no
  `schema_version` change.

- **`klt place-and-route` (ASAP7): a post-merge `power_stack_repair` pass clears the `asap7sc7p5t` preset's `V4.M4.EN.1`/`V4.M5.EN.2`/`M3.S.2` residuals** (#6909, 2026-11-21). The pdngen M2→M5 stack's wide-V4 cut has a zero-enclosure M4 landing (tech-LEF `ENCLOSURE 0 0 0 0`), its endmost cut sits flush with the M5 strap end, and its ≤36 nm M3 stub side edge makes the adjacent 36 nm track's 18 nm gap a tip-to-side case — none reachable from any `power.*` request field. The DEF→GDS merge now extends each failing cut's M4 landing 12 nm left/right (across-track geometry untouched), extends the strap 12 nm past the endmost cut, and lengthens short stubs to 44 nm, each M4/M5 patch drawn only when its new metal plus the family spacing ring holds no other same-layer polygon, and each M3 strip only when the deck's M1–M3 spacing rules (`S.1`–`S.6`) gain no violation; reported as the additive `power_stack_repair` response field (`status`/`patches`/per-family `targets`/`repaired`/`left`). Live before/after on the 97-inverter preset block: 17/4/1 → 0/0/0 with no other rule family rising. Non-ASAP7 PDKs report `"skipped"` and their GDS is byte-identical.

- **GF180 native DRC reports identify selected, omitted, and started deck IDs.** A zero-finding subset now yields partial coverage and cannot earn full signoff credit (#6910, 2026-11-21).

- **`klt layout-plan execute` derives a MOS group's `flavor` from its
  declared `device_class`** (#6912, 2026-11-23): a `mos_array`/`diff_pair`
  group whose `params` do not name a `flavor` now reads it
  from the netlist digest's declared class — `PFET` draws `pfet` (the
  flavor that draws its own well), `NFET` draws `nfet` — mirroring #6919's
  `res_array` derivation. Pre-derivation, a `device_class: "PFET"` group
  silently drew the `nfet` default: no well, wrong polarity, a layout that
  could never LVS-match its netlist. The derivation is recorded in
  `resolved_params` plus one `warnings[]` entry; an explicit
  `params.flavor` still wins; mixed classes in one group warn and use the
  first; any other class name derives nothing. `esd_device` is left
  alone: it declares no `flavor` param (always an NMOS-style device), so
  nothing is derived or injected for it.
- **The router's automatic plane climb (#6920) now also lifts the
  self-net pad-crossing classes (#433/#453/#1527) and the
  guard/collector-ring classes (#199 case 2 / #434)** (#6912, 2026-11-23):
  a leg refused for crossing its own block's pad metal, or for crossing a
  guard/collector ring's loop or missing its declared opening, is retried
  on each higher metal before the net is reported unroutable. Safe because
  both families are already plane-conditional — the pad checks skip a pad
  on another physical layer and the drawn-metal reads read the obstacle's
  geometry on the route layer, while the ring admission re-proves, per
  attempt, that the climbed backbone and every via-drop landing pad share
  no conductor with the ring's trace (#1960's `_leg_plane_clears_ring`).
  A net that names its own plane (`connectivity[].layer_role` /
  `routing.nets[].layer_role`, #1655 "explicit wins") still never climbs,
  so the same-plane rejections and messages stay observable verbatim.
  Together these let `layout-plan execute` place own-ringed pfet groups in
  a mixed row (their inner S/D/G ports route over their tie rings) and
  close #6912's fixture: the six-device mixed sky130 `glitch_filter` block
  now routes under default routing, `klt lvs` reports `match` as a
  four-terminal compare (resistor as the declared `res_xhigh_po` with its
  well tie on `GND`, pfet bodies on `VDD33`, nfet bodies on `GND`, body
  check `verified` — nothing ignored or waived), and `klt drc --deck
  sky130` is `clean` as drawn. The fixture's substrate tie uses
  `guard_ring` with `params.add_well: false`: at the default `add_well:
  true` every tap is a *well* tie, so a `net: "GND"` ring leaves the NFET
  bodies (and a precision resistor's `W` terminal) on the deck's
  synthesized `vsubs` global. `docs/cli/layout-plan-execute.md` names this
  block as the largest mixed-device sky130 block verified to route,
  LVS-match and run DRC-clean end to end. No `schema_version` change: the
  new `warnings[]` entries are additive strings.

- **Synthesis requests can select fast ABC mapping on both passes or provide a content-hashed Liberty mapping script.** Reports, replay checks and signoff citations record the requested mapping effort (#6915, 2026-11-21).

- **Native gf180mcu DRC checks metal slotting on 3LM** (#6916, 2026-11-20). The family deck loads a packaged Metal4 fallback and records its SHA-256 in the report.

- **Synthesis can retain a generic-gate checkpoint when ABC times out.** Set `synthesis.abc_timeout_s` to receive the pre-ABC Verilog and cell counts with an inconclusive verdict and exit 4 (#6918, 2026-11-22).

- **Layout plans select resistor-array material from the netlist class** (#6919, 2026-11-21).
  A sky130 `RES_XHIGH_PO` group now draws the `xhigh` resistor body when the plan
  omits both `flavor` and `metal_level`. The report records the inferred material
  and warns when devices grouped together call for different materials.

- **`klt sta` applies and measures register multicycle paths**
  (#6921, 2026-11-21, additive — no `schema_version` bump): the new
  `constraints.multicycle_paths` list declares a `{from, to, setup, hold,
  through?}` multiplier pair on a selected set of register-to-register
  paths, emitted as paired `set_multicycle_path -setup`/`-hold` over the
  identical engine-resolved selection in every analyzed corner and both
  input modes. Each entry's response record (`multicycle_paths[]`, flat
  and per `corners[]` entry) reports the worst setup/hold slack of the
  **selected paths** with the entry applied and with it omitted (one extra
  session per entry that keeps every other entry in place), plus the
  distinct matched endpoint count; a selector matching nothing, an
  unclocked register, a malformed entry, or a selection with no timed path
  is a request error naming the entry index. Omitted or `[]` leaves the
  generated Tcl and response byte-identical. See
  [`docs/cli/sta.md`](docs/cli/sta.md)'s "Multicycle paths".

- **STA checks multicycle SDC drift and identifies exception-backed signoff evidence** (#6922, 2026-11-23). Reports with multicycle paths carry the request SHA-256. Item 5 cites the applied selection and multipliers per corner.

- Place-and-route applies paired multicycle setup and hold exceptions in each timing session and validates their connectivity at floorplan (#6923).

- **Mapped-netlist multicycle timing in synthesis** (#6924, 2026-11-23). Requests with named clocks and `constraints.multicycle_paths` run standalone STA on the emitted Verilog and return `constrained_timing` with measured setup and hold results.

- Standalone STA accepts structured generated clocks and reports each derived clock's measured period and register count (#6925).

- **`klt signoff` composes a parent block from its sub-block manifests
  (`composed_of`, #6927, 2026-11-23).** A parent manifest may name its
  sub-block manifests (the `--fleet` `blocks` entry shapes); their met
  item 3/4 verdicts render as a new `met_by_composition` row status with
  `composed_from` per sub-block, disclosed as `t1_composed_count` in the
  tier report and the fleet row. Composition is visible evidence, never
  T1: composed rows stay outside the tier-satisfying statuses, the parent
  reaches T1 only by citing its own item 3/4 evidence, and a parent's own
  failing citation is never masked. Additive per the pre-1.0 caveat — no
  `schema_version` bump.

- **Powered ASAP7 RVT routes can omit the library overrides** (#6932, 2026-11-23). Both `asap7sc7p5t_rvt` and `asap7sc7p5t_28_R` supply the verified cell, routing and wire-RC defaults. Explicit request keys take precedence.

- `klt functional-verification` recognizes separately assigned output bus bits in ANSI gate-level netlists, counts zero-delay SDF arcs across these joins, and names unsupported nonzero arcs before running Icarus (#6937).

- **Mixed-signal signoff can scope item 6’s digital statement to its assigned spec rows** (#6938, 2026-11-23).
  The grader validates assignments against the complete ratified spec and checks analog yield evidence independently.

- `klt cell-hash --cell NAME LAYOUT` prints the canonical geometry digest for a foundry-cell exception from a standalone or embedded cell in a GDSII or OASIS layout. (#6946)

- **Export a split xschem hierarchy with `klt netlist --output-dir DIR`**. Local single-file generation warns when it omits per-symbol netlists (#6947, 2026-11-21).

- `klt erc` distinguishes missing tap geometry from unknown substrate isolation
  on ASAP7 layouts. A spec can declare `common_native_substrate: true` to check
  for supply shorts through drawn taps in a shared native substrate (#6948).

- **`klt place-and_route` reports per-region congestion aggregates over the full report** (#6949, 2026-11-21): `congestion.global_route.overflow_by_region` groups every `global_route -congestion_report_file` violation by direction (`horizontal`/`vertical`) and region (`inside_footprint`, `keepout_band`, `elsewhere` — the same GCell-centre attribution `overflow_regions` computes per cell), each group carrying `overflow_sum`, `violation_tile_count`, `zero_capacity_tile_count` and `zero_capacity_overflow_sum`. Until now the worst-20 `overflow_regions` sample was the only in-response view and its overflow did not sum to `total_overflow`, so a floorplan comparison's regional and zero-capacity shares needed an external report parser. The counter sums are the full-report reference totals (measured from report records; `total_overflow` still comes independently from the router log); `null` with a `null_reasons` entry when no report was written or it held no violation.

- **`klt yield-threshold` grades fitted sigma and measured separation margins** against the upper profile-likelihood bound at the requested confidence (#6950, 2026-11-21).

- **`klt place-and-route` exposes structured congestion diagnostics on a
  failed route stage** (#6952, 2026-11-21): a route stage that exits nonzero
  (`GRT-0116` above all) still exits `1` with empty stdout, but its JSON
  error envelope now carries `error.congestion.global_route` — the `GRT-0096`
  per-layer table parsed from that attempt's captured stdout plus the
  worst-20 `overflow_regions` from the `*_route_congestion.rpt` report with
  macro attribution — using the same field names and `null_reasons` shape as
  the success response's `congestion` block, plus `congestion_report_path`
  naming the raw report. The table and the report are independent inputs,
  each `null` with a field-specific reason when that attempt did not produce
  it; any report file left by a prior attempt in a reused output directory is
  cleared before the route stage launches OpenROAD and never named as this
  attempt's evidence. The OpenROAD wrapper also now preserves structured error fields
  (`code`/`job_id`/`details`) when it appends the invocation record to a
  stage error, where they were previously dropped. Additive; the error
  message, exit code and stdout are unchanged for every non-route failure.

- **Homotopy recovery diagnostic** (#6955, 2026-11-22).
  `klt sim` reports the ngspice stepping method that recovered a DC operating point in an informational corner diagnostic. Corner grading and measured values are unchanged.

- **SG13G2 passive-device pairing** (#6960, 2026-11-22).
  LVS reports model and terminal differences observed during SG13G2 resistor and MIM capacitor pairing on the curated and native engines.

- **`klt pex` names the cause when a flat DUT or reordered pins prevent an extracted-side simulation** (#6963, 2026-11-21). `delta[].error` reports the `flat_dut_mismatch` or `pin_order_mismatch` code, its detail, and the `execute` stage. The stderr summary includes the same cause.

- **`klt extract` and `klt pex --resistance-graph` can raise the resistance
  graph's four build caps** (#6964, 2026-11-21): `--resistance-graph-max-terminals`
  (default 64), `--resistance-graph-max-cells` (4096), `--resistance-graph-max-nodes`
  (5000) and `--resistance-graph-max-edges` (20000) expose the builder's own
  keyword arguments, which no flag reached. A power rail with 65 or more terminals,
  or a poured polygon needing more than 4096 mesh cells, stayed
  `graph_too_large` on the legacy series-sum scalar. Each flag is a positive
  integer that changes only its own limit and requires `--resistance-graph`
  (request fields `resistance_graph_max_*`); a `graph_too_large` diagnostic names
  the cap exceeded and the value applied. `klt pex` passes them through and, when
  any was given, records all four effective values under
  `extraction.resistance_graph.caps` -- absent otherwise, so existing output is
  byte-identical. Raising a cap costs time and output size, not a different
  model: the terminal matrix is `T x T` from `sum(T_c - 1)` injection solves per
  net. Additive; no `schema_version` change.

- **`klt sim` `measurements[].population_limits` bounds the Monte Carlo
  dispersion itself** (#6967, additive): a per-measurement
  `population_limits: {max_k_sigma[, quantization_variance]}` grades each
  `by_corner[]` population's `k·σ_net` — σ net of the optional declared
  quantization variance, `sqrt(max(σ² − v, 0))` — against the upper bound,
  worst corner first. The worst corner (smallest margin, first in corner
  order on ties) is named in the additive `monte_carlo.population_limits`
  block (`statistic`/`k`/`max`/`quantization_variance`/`status`/`margin`/
  `worst_corner`/`by_corner`), and a population `fail` fails the measurement
  and the run (exit 3) unless `error`/`inconclusive` outrank it. The mean,
  the pooled population, per-sample `limits`, `sigma_window`, and
  `window_scope` semantics are untouched: a corner with `n < 2` trusted
  samples is not graded, and omitting the field keeps responses
  byte-identical. Invalid declarations (non-object, missing/negative/
  non-numeric `max_k_sigma`, bad `quantization_variance`, unknown key, no
  `monte_carlo`, no resolvable `k_sigma`) are `SimError`s naming the field,
  raised before any corner is dispatched. No JSON-contract change (additive
  only, no `schema_version` bump).

- **Monte Carlo simulation can grade grid-wide comparator noise** (#6968, 2026-11-22).
  Declare two binary measurements and their stimulus levels in
  `monte_carlo.probit_sigma` to bound the mean or worst PVT-corner sigma.
  The simulation records the populations, grade and spec row for signoff item 5.

- **`klt signoff` grades a joint PVT-grid row across several benches** (#6969, 2026-11-22).
  A `spec_rows` row on item 5 may carry `joint_grid`: an explicit `members`
  list of the item's citations plus the PVT axes of a `klt sim` `corners`
  block. The row counts as `derived` coverage only when every named member
  graded `met`, its envelope's `corners[]` covers the full grid with every
  corner at each point `pass`, and it carries a passing, `limits`-bearing
  condition probe tagged with the row id. Otherwise the item is
  `unmet`/`partial_coverage` with `detail.joint_rows` naming each member's
  missing points and missing probe; citing the row on one bench's `rows`, a
  malformed form, an uncited member name, or a Monte Carlo member is
  `invalid_evidence`. The per-spec-row table renders the row as a `joint`
  record with the per-member projection.

- **SPEF coverage for driver-only nets** (#6970, 2026-11-22).
  Standalone STA excludes confirmed driver-only internal nets from design-side SPEF name coverage. Nets with sinks or connected top-level ports still count, as do nets whose connectivity could not be verified.

- PEX testbench runs can associate a differently named schematic subcircuit with the layout top using `--schematic-top`, including when flattening a hierarchical schematic (#6971).

- `klt sim --backend batch` reports the captured worker ngspice executable SHA-256 when all shards agree. The sim guide documents numeric reproducibility across hosts and builds (#6973).

- Monte Carlo CSV sample sets can include a known-bad control population and run provenance (#6974).

- Violating GF180 antenna nets now report whether Metal1 contacts diffusion outside the gate (#6975).

- ERC matches PDK antenna limits case-insensitively and reports the stackup
  and PDK layer names when none of their non-gate levels match (#6976).

- **Provenance checks for compressed files** (#6979, 2026-11-22).
  `klt env-provenance scan` and `lint-envelope` inspect gzip-compressed files and report damaged streams as read errors.

- **ERC ties can require a named contact** (#6982, 2026-11-21).
  Set `ties[].through` to a via on the tie's `connect_to` role to keep
  uncontacted metal crossings electrically separate from tap diffusion.

- **Unavailable LVS and extraction inputs** (#6983, 2026-11-22).
  `klt lvs --check` and `klt extract --check` report unavailable inputs as `unverifiable` (exit 4). Changed hashes still report `drifted` (exit 3), including when another input is missing.

- **`klt signoff` accepts a `structural` disposition on `spec_rows[]`
  rows** (#6985, 2026-11-22): a row whose claim is a design constant the
  bench itself wires in, or a structural property checked by inspecting a
  deck or layout, is not a measured quantity -- no producible envelope
  can ever carry a covering measurement, so such a row could only be
  asserted through some envelope's `rows` (a false claim) or declared a
  `gap`, and a gap reads identically whether the row is unevidenced or
  evidenced by a real structural check the grader cannot see. The new
  object form `{"id", "structural": {"claim", "artifact":
  {"file", "content_hash"}}}` makes the row representable and distinct:
  the artifact is freshness-pinned by content hash and checked at grading
  time (`structural_artifact_unreadable` / `structural_artifact_stale`
  when missing or changed), the row is listed under
  `detail.structural_rows` — never in `declared_gaps`,
  `justified_gaps`, `uncovered_rows` or `row_sources` — and rendered as
  a `structural` state in the `spec_rows[]` table with its claim and
  artifact hash. The hash pin proves the artifact is unchanged, not that
  the property holds. A citation naming a structural row is
  `invalid_evidence`, as is a malformed object or `structural` beside
  `gap`. The roll-up is deliberately unchanged: a declared structural
  row keeps the item `unmet` / `partial_coverage` exactly like a
  justified gap (whether it may ever satisfy item 5 is a separate
  operator-level ruling in the #5858 family). Item 6 rows share the
  reader and grading branch. Additive: no `schema_version` bump; every
  new report field is omitted when unused, so a manifest declaring no
  structural row renders byte-identically.

- LVS can flatten a reference rooted at a subcircuit inside a wrapper, including
  when keep globs preserve part of the selected hierarchy (#6988).

- **The SG13G2 model installer checks the pinned compiler before compiling** (#6989, 2026-11-22).
  If the compiler cannot start, the installer reports its path and the loader’s
  diagnostic. Cached model runs continue to verify each OSDI in ngspice.

- PEX testbench measurements can select the schematic side for internal nodes.
  The report retains each observation and identifies the unrequested comparison in coverage (#6990).

- **Powered place-and-route reports honor explicit tapless and named-tap declarations**, so signoff item 11 can grade a caller-declared tapless library (#6993, 2026-11-21).

- **Verilog STA reports the wire-load model and mode for each timing session** (#6995, 2026-11-22).
  The report identifies unset defaults on the pinned OpenROAD build and records
  the source of each setting.

- STA, synthesis, and place-and-route reports now identify the PDK search root or
  environment setting that supplied a fallback standard-cell library (#6996).

- **`klt sim`: documented, verified recipe for a nested PSP103 device's
  current** (#6997, 2026-11-22): `docs/cli/sim.md` now gives the OSDI
  instance-vector form — `@n.<subckt path>.<inner element>[ids|ide]` listed in
  `options.save_vectors` and read back by a `measurements[].expr` — for
  operating-point and DC analyses, with the measured values, how to derive the
  inner element name from the PDK wrapper subcircuit, and why PSP103 has no
  `[id]`. A new live regression test (`tests/test_sim_osdi_instance_op.py`,
  skipped without ngspice and a compiled `psp103.osdi`) cross-checks the device
  current against an independent supply-current measurement in both analyses.
  Documentation and tests only; no JSON fields or behavior changed.

- ERC specs can reserve rectangular corridors on selected stackup conductors.
  Findings locate intersecting geometry, and coverage records undrawn roles and empty selections (#6999).

- **ASAP7 RVT power and parasitic extraction** (#7001, 2026-11-22).
  Place-and-route accepts the ASAP7 RVT descriptor key `asap7sc7p5t_28_R` for the named PDN preset and post-route SPEF/SDF extraction.

- **`klt gen-compose`'s exhausted same-block detour `reason` now names the explicit-plane levers, and the reference documents the interleaved same-block (cross-coupled pair) pattern** (#7003, 2026-11-23): when a leg's #1393 bbox-loop lanes all still conflict, the unroutable `reason` keeps its `crosses already-routed net '<net>'` wording and detour note and additionally points at `connectivity[].legs[].layer_role` / `legs[].waypoints_um`. `docs/cli/gen-compose.md` gains "Interleaved same-block pads: the cross-coupled pair", with a request verified to compose DRC-clean. Message text only; no routing behaviour, JSON field or `schema_version` change.

- **GF180 extraction binds eight MOS capacitor classes to their PDK subcircuits** (#7004, 2026-11-22).
  PEX reference comparisons now recognize their models and preserve the gate and diffusion pin order.

- Standalone STA text reports flag the frequency estimate's opposite-edge limitation. The field reference explains which paths contribute to the OpenROAD metric (#7005).

- **`klt signoff` grades configuration coverage for spec rows with a declared sweep extent** (#7006, 2026-11-21). Items 5 and 6 list missing slices and keep a partial campaign below T1.

- **Evidence for errored simulation corners** (#7008, 2026-11-22).
  Corner-matrix report checks now list errored corners with evidence that the simulator ran, so characterization reports can distinguish solver failures from lost shards.

- **`klt synthesize` recovers ABC timing on WASI engines (#7010, 2026-11-23)**: the
  YoWASP/WASI Yosys wheels run ABC in-process and lose its redirected
  stdout, so the `stime -p` summary never reached the captured
  `<top>_abc.log` and `timing` was unconditionally `null` with a
  `timing_unavailable` warning even though the mapping completed. On the
  constrained mapping path, `klt synthesize` now stages the engine's own
  documented constrained script (parsed from `help abc`, so the selected
  mapping commands — `-D` substitution included — are preserved verbatim;
  the mapped netlist is byte-identical) with the `stime` tail widened to
  `stime -pd`, and executes Yosys from the run directory so ABC's
  statistics dump (`stats.txt`) lands beside that invocation's own
  artifacts. A single-region design then reports `timing` with
  `"source": "abc_stime_stats_file"`, an integer `critical_path_ps`
  (truncated by ABC; echoed as the additive `precision_ps: 1`), `null`
  `wire_load` (unknown, not "none"), and the region's module from the ABC
  log banner. The captured log stays authoritative — native engines keep
  the full-precision per-region `abc_stime` report unchanged — and
  anything ambiguous stays honestly `null` with the warning: multi-region
  designs on WASI engines (the dump's later records are percentages, not
  delays), a missing dump, or an engine whose help does not document the
  constrained script (the capture silently does not stage and today's
  behaviour stands). Each eligible arithmetic `auto` trial can recover its own single-region timing
  from its own statistics dump (#7504).

- **List-form Liberty merge reports every header difference at once** (#7011, 2026-11-21): a refused `klt-pdk.json` Liberty list now names all differing header fields between the first file and the offending one (up to 10, then `... and K more`), prints long group values as windows around their first difference, and reports a group renamed between files (`operating_conditions (typ)` vs `(slow)`) as one entry. A single difference keeps the existing one-line message.

- **`klt sta` accepts `constraints.timing_derate`** (#7014, 2026-11-21). A
  request can now carry the `set_timing_derate -early/-late` factors a
  flow's SDC applies: `{"early": 0.95, "late": 1.05}` (either side optional,
  each a finite number `> 0`, `1.0` neutral) emits one global
  `set_timing_derate` per supplied side in every analyzed corner of both
  `def` and `verilog` mode. The response gains an always-present top-level
  `timing_derate` block (`{"applied": false}` when omitted) so a derated
  slack is distinguishable from an un-derated one. Omitting the field leaves
  the generated script byte-for-byte unchanged. Additive; no
  `schema_version` change.

- **Ideal clock slew in STA** (#7015, 2026-11-22).
  STA accepts `constraints.clock_transition_ns` to set the primary ideal clock’s slew in each analyzed corner. The report records the applied value.

- **Static timing can model the primary clock driver** (#7016, 2026-11-21). Set `constraints.clock_driving_cell` to a Liberty cell and output pin. Timing reports echo the selected driver for both single-corner and multi-corner requests.

- **`klt sta` records unsupported SDC forms in `unchecked` and compares every parsed value without inferring a missing constraint from an unreadable command** (#7017, 2026-11-21).

- **STA reports identify the input SPEF by its SHA-256 digest** (#7018, 2026-11-21). A shared SPEF has one top-level digest. Timing sweeps over an interconnect map record the selected file's digest on each corner.

- **`klt yield-csv` accepts leading `#` metadata lines in per-draw CSVs** (#7019, 2026-11-21). The provenance hash covers the full input. Unquoted comment records after the header report an error.

- `klt sim` accepts `measurements[].windowed` for minimum, maximum, mean, RMS and peak-to-peak reductions of an ngspice transient expression between two times (#7020).

- ERC reports now record the cell analysed in `top`, changing new report bytes once. `--check --rerun` replays the saved selection, including on multi-top streams. Earlier single-top reports still replay with automatic selection (#7022).

- **`klt gen-compose` rejects a fallback via landing that shares a conductive edge with another net** (#7024, 2026-11-21). The rejected leg identifies the conflicting net in the composition report.

- **Inline LVS can connect same-named nets by label** (#7030, 2026-11-22).
  Set `layout.join_same_named_nets` to `true` to compare a layout using implicit
  top-level connections. The report records this assumption in a warning and
  replays it with `--check --rerun`. The default follows drawn connections.

- AC passes now reject a source that is absent from a fully resolved netlist before starting simulation. Steps and passes use the same include-aware check (#7033).

- Place-and-route instance groups can set `enforce_region: true` to constrain exact-name standard cells to their `region_um` rectangle (#7034).

- `klt place-and-route` accepts `instance_groups[].order.fixed_origin_um` with a positive pitch to fix an ordered row or column of standard cells before global placement (#7035).

- **`klt sim --attach` names the selected backend and gives the `--backend batch` retry flag when collection resolves to a different backend** (#7036, 2026-11-21).

- Allow `klt sim` OSDI preload entries to select a compiled library relative to the request’s PDK variant on the executing or staging host (#7039).

- Blocking batch simulations stage only the decks submitted in each job. A
  fully resumed request skips staging, and the full request still gets validated (#7054).

- **Local ngspice corners use the resolved PDK root** for netlist includes and the simulator environment, including when the shell points at another store (#7057, 2026-11-21).

- `klt erc --pnr-response run.json` generates a Sky130 HD supply spec from a routed PDN, including verified rail aliases and a contact-aware n-well tie (#7058).

- Batch dry-runs and submissions warn before launch when the AMI manifest has no candidate image for checking mandatory runner features (#7062).

- Single-top PEX comparison and extract-only reports identify each substrate DC tie written by the extractor, including its reference node, resistance and mode (#7066).

- **Stepped eye measurements and sample phase** (#7070, 2026-11-22).
  Transient analysis steps can measure eyes independently, and scalar or stepped eye heights can be sampled at an explicit phase within each unit interval.

- **`klt sim` honors `on_unreached: "null"` on `analysis_steps[]` step-scoped
  `.meas` cards** (#7072, 2026-11-21): a weak corner can complete its
  transient solve without ever crossing the requested threshold, and a
  step-local card carrying the opt-in still made that corner an `error`
  (exit `4`) where the scalar `analysis` path already grades
  `status: "not_reached"` (#3108). The step grader now classifies a
  value-less step card the same way — `value`/`margin` `null`, `step`
  provenance, the `measurement_not_reached` info diagnostic, the top-level
  `not_reached` count, skipped-limit coverage (`pass_partial` for a mixed
  run, `not_checked`/exit `4` when every requested bound was unreached) —
  on failure evidence scoped to that step's own log region: ngspice prints
  both the `out of interval` reason and the failed control-command echo
  *after* the step's `klt_step_end` marker and before the next step's
  `klt_step_begin`, so two steps reusing a local card name can never pair
  one step's evidence with the other's result. Without the opt-in, and for
  a failed step, a non-interval `.meas` reason, an incomplete evidence
  pair, a solver-error diagnostic, or a derived result reading the
  unreached value (`derived_input_unavailable`), behavior is unchanged.
  Step-log evidence parsing lives in the new `sim_step_evidence.py` (split
  from `sim_steps.py` for its file-size ratchet; `step_outcomes` and the
  no-value message moved there behaviour-preserving). No JSON-contract
  change beyond the additive members #3108 already defined.

- **Unsharded corner jobs submitted with a capacity override can be collected using the original request.** New batch receipts also verify the top-level netlist bytes before collection (#7088, 2026-11-21).

- **`klt sim` explains missing off-host expression values using the runner version and corner diagnostic** (#7113, 2026-11-22). A runner with verified expression support reports `expr_no_value` and identifies the first failing measurement when available.

- **Sharded batch simulations report completion and observed launches across resume rounds** (#7117, 2026-11-23).

- A capture-only ngspice AC corner that completes its frequency sweep now reports recovered stepping as warnings, including when no complex-vector sidecar was requested (#7120).

- **ASAP7 M1 via landing spacing** (#7122, 2026-11-21).
  On ASAP7, `place-and-route` can resolve M1 tip spacing between opposing V1 landings by extending their placed pad edges while preserving cut coverage and conductor isolation. The merge reports the number of pairs it repaired in `via_pad_trim.m1_landing_pairs_extended`.

- **STA reports clock uncertainty as unapplied when every supplied side is null** (#7124, 2026-11-21). The JSON report now agrees with the generated Tcl in single- and multi-corner runs. A numeric zero still applies a 0 ns constraint.

- **Gen-compose checks via landings on the written layout grid** (#7128, 2026-11-21). The own-block notch check now catches a 299 nm metal-3 gap on SKY130 while permitting the 300 nm boundary.

- **STA marks unreadable maximum-transition and capacitance reports as unsupported** (#7161, 2026-11-22).
  A malformed violation row clears the affected limit’s counts and worst-pin result.

- Batch simulation checks the runner’s netlist digest against the staged input before accepting results. Batch-set members also receive distinct report directories when generated names or symlinks collide (#7180).

- **ASAP7 well-tap connectivity** (#7182, 2026-11-22).
  ASAP7 extraction now connects PMOS bulk to a routed supply through a drawn N+ n-well tap. A missing tap contact leaves its well island isolated even when the well and rail have matching labels.

- `klt place-and-route` accepts `library.dont_use` cell patterns, applies them in each post-floorplan OpenROAD stage, and reports the effective exclusions (#7183).

- **`klt sim`: `measurements[].derive` grades a figure reduced across a swept axis** (#7184, 2026-11-23). A trim knob's range or step resolution, or a box-method temperature spread, is now one limited, `spec_row`-taggable measurement per remaining-axis group (`range`, `range_rel`, `box_spread`, `max_abs_step`), reduced in Python over the corners of the same request: no deck changes, both engines, every backend, and `klt signoff` item 5 credits the row as derived.

- LVS can flatten a layout netlist rooted at a selected subcircuit inside a wrapper (#7191, 2026-11-22).

- **Machine-readable place-and-route output** (#7202, 2026-11-22).
  Place-and-route sends native KLayout DEF reader warnings to stderr, keeping stdout parseable as a single JSON report.

- **Resuming outstanding batch corners** (#7208, 2026-11-22).
  Batch simulation now resumes only the outstanding corners when they fit in one replacement job. Seeded Monte Carlo draws keep their original indices and seeds, and the final report retains previously completed measurements.

- **`klt gen-compose` rejects a route or landing pad that meets another net at a corner** (#7221, 2026-11-22). `kdb.LayoutToNetlist` connects two conductors that share a single point, so a corner-only meeting composed `routed: true` while `klt extract` read the two nets as one node. The contact test now runs on every entry, with or without a same-layer space rule, and the rejected leg names the conductive corner.

- `klt sim-merge` preserves measurement spec rows and cases and rejects disagreement between shards. Signoff can verify a shared netlist digest and derive item 5 coverage from the merged report (#7225).

- **Physical rebuilds retain failed-corner diagnostics** (#7230, 2026-11-22). Local `place-and-route` rebuilds across PDK corners now include routing congestion evidence and any reported error code or job ID on the failed corner.

- **`klt signoff --attest 8` accepts `unmeasured_metrics`, a declared metric gap** (#7259, 2026-11-22).
  A digital inventory's `corners`/`metrics` block was all-or-nothing per
  pair: one `metric` check per corner x required metric, a missing binding a
  failed check -- so a characterization that measured some but not all of
  `area`/`fmax`/`power` had to choose between a red attestation that bound
  its measured values and a green metrics-free one that bound none. The
  inventory may now list `[{"corner", "metric", "reason"}]` for each required
  metric nobody measured. The pair's slot in `attestation.checks[]` holds a
  passing `unmeasured_metric` check (role `digital`, carrying `corner`,
  `metric` and `reason`, no `value`) in place of the failed `metric` check,
  so the attestation passes with the measured subset bound and every gap
  visible -- item 9's `unbenched_rows` is the precedent. Text output renders
  `[PASS] digital ss fmax: unmeasured (<reason>)`. A declaration excuses only
  the pair it names: the same metric missing at another corner, an invalid
  bound value, and citation or freshness failures still fail. Refused (exit
  `1`) as a malformed inventory: a non-list, an entry that is not exactly
  `{corner, metric, reason}`, an unknown corner or metric, a blank reason, a
  duplicate pair, a pair that `metrics` also binds, and the field on an
  inventory without `corners`/`metrics`. Inventories that omit the field
  produce byte-identical envelopes. Additive; no `schema_version` bump --
  earlier builds refuse `unmeasured_metrics` as an unknown field.

- **In-flow SPEF coverage excludes driver-only nets** (#7267, 2026-11-22).
  The in-flow `klt place-and-route` `spef_sta` design-side SPEF coverage now excludes confirmed driver-only internal nets, the same definition standalone `klt sta` uses (shared as one fragment, so the two verbs' `annotation_complete` verdicts cannot drift); nets with sinks or connected top-level ports still count, as do nets whose connectivity could not be verified.

- **`klt artifact delete` docs state the `key_mismatch` pre-flight** (#7300,
  2026-11-22): `docs/cli/artifact.md`'s `## delete` section described only
  the `still_referenced` refusal that stops a batch before the first delete
  call. It now says the same of `key_mismatch`: every `REF` is `stat`ed first,
  the key `stat` returns must name the requested digest and, for an
  `artifact:<key>` URI or a `MANIFEST[#SELECTOR]` entry, be the `REF`'s key,
  and a disagreement exits `1` with `error.code: "key_mismatch"` having
  deleted nothing, with or without `--yes`. Docs only; the behaviour dates
  from #6725.

- **gen-compose rejects a landing pad touching another net's block geometry** (#7325, 2026-11-23). A via-drop landing pad (intermediate or terminal) or stub-widen box that shares an edge, corner or overlap with a placed block hosting no pin of its net now fails the leg closed instead of composing `routed: true` while `klt extract` reads one merged node; the rejection is climbable, so the automatic plane climb can lift the leg to a plane that clears the block.

- **`klt version --require` gates on the commands an install provides**
  (#7331, 2026-11-23): `--require <command>[,<command>…]` (repeatable) checks
  the `commands` list #7324 added and exits `3` when a required top-level
  verb is missing — the normal payload is still emitted, with an additive
  `required_commands` field (`{required, missing}`, input order,
  de-duplicated) present only when the flag is passed. An unknown name is the
  signal, not a usage error; a `--require` that names nothing is a usage
  error (exit `2`). On a miss, stderr names the missing commands and, when
  `reinstall_spec` is not `null`, the command that re-obtains the running
  build. A consumer can now gate a pin with two existing verbs — `klt version
  --require drc,lvs && klt pdk check --expect-version <rev>` — instead of
  scraping `klt --help` or hand-rolling a preflight. No new verb, no pin-file
  reader and no PDK flags; without the flag nothing changes and
  `schema_version` stays `1`. See `docs/cli/version.md` "Requiring commands".

- Synthesis preserves trailing comments when computing the banner-normalized netlist digest (#7355, 2026-11-22).

- `klt place-and-route` includes the missing DEF layer-map warning when
  post-route SPEF extraction or timing fails after an unmapped GDS merge (#7366).

- Standalone STA and in-flow SPEF coverage exclude internal nets with no pins or ports from the design-side counts and missing-net sample. Nets with a port or an unresolved connectivity query remain in the comparison (#7367).

- Batch ngspice reports with explicit init lines now identify each job's request digest evidence and disclose that simulator application is unverified (#7368).

- **`klt artifact` docs list `key_mismatch` among the exit-`1` causes** (#7369,
  2026-11-23): `docs/cli/artifact.md`'s `## Exit codes` table read as an
  exhaustive list of what `1` means but never named `key_mismatch`, which
  `put`, `get` and `delete` all emit when the broker answers a key naming
  another digest (for `get` and `delete`, also a key other than the one in
  the `artifact:<key>` URI or `MANIFEST[#SELECTOR]` entry). `put` also emits
  it, before sending a byte, when the broker binds the upload to an
  `x-amz-checksum-sha256` that is not the file's digest. The `1` row now
  says so. Docs only; no behaviour change.

- Grade measurement limits against each simulation corner’s supply with `{"frac_of": "vdd", "fraction": 0.9}` and report the numeric bounds in `limits_resolved` (#7370).

- **Release preparation resolves availability notes outside `docs/cli/signoff.md`** (#7376, 2026-11-23). "First/next release after `vPREV`" notes in pending `changelog.d/` fragments and in the `## Unreleased` body of `CHANGELOG.md` are now resolved to the release being cut instead of shipping stale in the assembled release section. A note anchored on a release older than `PREV` can never resolve again, so `prepare` refuses (exit 2) naming the source file and its physical line before any file is written; historical `CHANGELOG.md` sections are left untouched.

- Batch simulation offers `--portable-paths` to omit the submitter's binary path and keep member report references usable after moving a report bundle (#7381, 2026-11-24).

- **`klt place-and-route` discloses whether `library.dont_use` was actually
  checked: `cell_exclusions.validated`** (#7388, 2026-11-23): a supplied
  `library.dont_use` is checked for zero-match patterns against the resolved
  Liberty's own cell names, but when that cell list could not be established
  (unreadable/unparseable Liberty, or one with no `cell (...)` groups) the
  check was skipped silently — unlike `klt synthesize`, whose
  always-present `cell_exclusions` block reports the same skip as
  `validated: null` "rather than passing off an unchecked list as a checked
  one". A caller mirroring one `dont_use` list between the two verbs (which
  `docs/cli/place-and-route.md`'s "Library cell exclusions" section invites)
  got a check-performed signal from one verb and none from the other. The
  block — still present only when `library.dont_use` is supplied, a
  deliberate presence divergence from synthesize's always-present block now
  recorded in `docs/json-contract.md` — gains the same tri-state
  `validated`: `true` when each requested pattern was matched against the
  cell names, `null` when the list could not be established and the check
  was skipped. Additive; no `schema_version` bump.

- On ASAP7, `klt place-and-route` can repair M1 tip spacing between a cut-flush V1 landing and a facing wire, including a wire in library geometry. The separate `via_pad_trim.m1_landing_pad_wire_pairs_extended` count reports successful repairs (#7397).

- **`klt sta`: per-port I/O delays can name their reference clock** (#7399,
  2026-11-23): every `constraints.input_delays`/`.output_delays` entry
  accepted only `min_ns`/`max_ns`, and the emitted
  `set_input_delay`/`set_output_delay` was always relative to the first
  (primary) clock — so a source-synchronous (DDR-style) capture path could
  not be constrained against its strobe at all: the pins feeding
  strobe-clocked registers stayed unconstrained endpoints (the reporter's
  8 data pins in `sim/hyperram/records/sta-postroute.json`, klt 0.9.2).
  Each entry now accepts an optional `clock` key — a non-empty string
  naming a clock declared in the same request (the primary
  `clock_port`/`clocks[0]` or any `constraints.clocks` entry, #4241) — and
  that entry's `-min`/`-max` lines are emitted `-clock` that clock instead
  of the primary. Omitted, the primary is used and the generated Tcl is
  byte-identical (naming the primary explicitly is accepted and emits the
  same Tcl); an undeclared/non-string/empty `clock`, or an entry with
  `clock` but no bound, is a request error (exit 1) naming the field and
  the declared clocks, raised before the engine runs. The scalar
  `input_delay_ns`/`output_delay_ns` defaults keep the primary clock, and
  a mapped port still never receives the scalar. `sdc_check` now compares
  the SDC command's `-clock` against the request's reference for that
  subject (the entry's `clock` for a mapped port, else the primary): a
  clock disagreement is a `sdc_drift` mismatch carrying additive
  `sdc_clock`/`request_clock` keys, never a false `match`. The validation
  and emission helpers live in the new `_sta_io_delay_clock` module (the
  per-file size ratchet; `post_route_sta.py` shrinks). Additive; no
  `schema_version` bump. See `docs/cli/sta.md` "Per-port I/O delays and
  worst-path identity".

- **SPEF extraction preserves the routed DEF spelling of bus indices and literal brackets in internal nets and instance names.** STA warnings report the number of distinct unresolved net names alongside the discarded record count (#7401, 2026-11-23).

- **`via_pad_trim.tip_check` reports per-hit marker boxes** (#7405, 2026-11-23):
  each `rules[]` entry on ASAP7 now carries `markers` — one per hit, the
  edge pair's bounding box in microns in top-cell coordinates (`box_um`)
  with that pair's own `via_pad`/`router_fill` flags, sorted by box and
  capped at 200 per rule (`markers_truncated` when the cap cut the list) —
  beside the unchanged full counts, so a residual can be attributed without
  rebuilding the checks with `klayout.db`. Additive; no `schema_version`
  bump.

- **`klt sta` / `klt place-and-route`: surface the OpenSTA Liberty warnings
  that discard timing models (#7411, 2026-11-23)**: a Liberty whose timing
  table names an undefined `lu_table_template` makes OpenSTA warn
  (`STA-1253`) and drop the table, leaving the timing group model-less
  (`STA-1311`) and discarding it too — so the arc has no delay model and the
  reported slacks silently omit the paths it would have launched (for a
  sequential cell's CLK-to-Q group, typically every register-launched path),
  while the response still reads `status: "ok"` / `timing_status:
  "constrained"`. `klt sta` now carries an additive, always-present
  `liberty_warnings` block (`{count, by_code, sample, sample_limit,
  truncated}`) on every response and every `corners[]` entry, attributed to
  the corner whose own session emitted it; the verbatim sample quotes the
  deck by its report identity (#2879's rule), never an absolute host path.
  `klt place-and-route` appends one `warnings[]` entry naming the per-code
  counts when any stage's Liberty read discarded a model — deduplicated
  across stages (every stage script re-reads the same deck; a `--resume`d
  stage's lines are recovered from its retained `openroad-logs`), and
  byte-identical `warnings` on a clean deck. Only `STA-1253`/`STA-1311`
  count; both streams are scanned (OpenROAD builds differ in which the
  logger writes to). A warning, never a refusal: `status`, `timing_status`,
  exit codes and `signoff` grading are unchanged; no `schema_version` bump.
  See `docs/cli/sta.md` "Liberty model warnings" and
  `docs/cli/place-and-route.md` "Measured power delivery".

- **`klt sta` reports the true clock sink count** (#7417, 2026-11-23).
  `corners[].clock_propagation.clock_sinks` was derived from the pins named
  in the `report_clock_latency` dump -- but that report prints only the
  min- and max-latency sink per transition table (≤ 2 pins each), so a
  routed design with hundreds of sequential cells reported `5` while
  `clock_sinks_sample` happened to match it. The propagated-clock session
  now also runs OpenSTA's own sink-count query
  (`all_registers -clock [get_clocks <port>] -clock_pins`,
  live-verified on the pinned build to follow the clock through the CTS
  buffers) in a marker-delimited, `catch`-wrapped block, and `clock_sinks`
  is that engine-queried number. `0` keeps its "propagation could not be
  established" meaning (the query returns zero, or — on a count-marker-less
  stdout — the latency section printed with no rows); `null` means unknown
  (query absent/errored and no tree-less shape) — the latency report's
  distinct-pin count is never substituted, which is exactly the bug.
  `clock_sinks_sample` keeps its name and cap but is documented as the
  report-named min/max-extreme pins, not a sink enumeration;
  `max_network_latency_ns` is unchanged, as is every field name (no
  `schema_version` bump: the count under an already-shipped key changing
  what it counts is additive under the pre-1.0 policy,
  docs/json-contract.md § "Pre-1.0 caveat").

- **`klt sta` `violating_endpoints` (#7418)**: the request gains an optional
  `constraints.max_violating_endpoints` positive-integer knob, and when it is
  set the response (single-corner and every `corners[]` entry) gains
  `violating_endpoints` — the bounded, worst-first list of violating
  endpoints `{check_type, engine_check_role, startpoint, endpoint, slack_ns,
  path_group}` per side that `setup_violation_count` / `hold_violation_count`
  only count, with `setup_truncated` / `hold_truncated` separating "all of
  them" from "first N". Rows are unique per endpoint per path group (the same
  population the counts measure), so untruncated the list length equals the
  count; a disagreement is reported as `status: "inconsistent"` with a
  reason rather than a silently short list, and a failed engine query as
  `status: "unavailable"` with empty lists. The emitter iterates
  `sta::path_group_names` querying cap+1 rows per group (live-verified
  against OpenROAD 26Q3-1510: `-slack_max` is inclusive at the boundary, so
  a strict slack < 0 filter keeps zero-slack endpoints out;
  `-group_path_count` caps per path group; `-path_group` is list-valued, so
  multi-word group names must be `[list]`-quoted or the filter silently
  disables — the capture fixture records all three). **Additive —
  `schema_version` unchanged:** an omitted knob emits no Tcl and the
  response is byte-identical.

- **`klt erc` skips a tie whose `connect_to` role never touches its taps**
  (#7419, 2026-11-23): a `ties[]` entry with no `through` whose `connect_to` stackup
  role has zero plan-view interaction with any of its own tap sites is
  recorded in `erc_coverage.skipped` under the new reason
  `degenerate_connect_target` — the direct overlap join is the only way
  such a tie can pass, so zero interaction means it cannot pass by
  construction, yet the per-well `erc.missing_tie` findings it emits are
  byte-identical to a genuinely untied layout. The canonical case is ASAP7
  without LISD (a tap reaches M1 only through SDT -> LISD -> V0, so
  `connect_to: "M1"` against a stackup without LISD never overlaps the
  tap). The findings are deliberately unchanged — whether the stackup
  omits the conductor path or the block really is untied is a fact about
  the stream the envelope cannot decide, so a genuinely untied block can
  legitimately carry both the skip and the findings. The existing
  well/tap degeneracy reasons keep precedence when more than one holds,
  and a `through` tie (contact-qualified join) is never graded by this
  test. `erc_status` rolls up as for the other reasons (`violations`
  still wins when findings exist). Additive; `schema_version` unchanged.

- `klt place-and-route` rejects a floorplan-only request that specifies a fixed instance-group origin. Select `place`, `cts`, or `route` to apply the placement (#7422).

- On ASAP7, `klt place-and-route` also repairs `M1.S.2` tip spacing between a cut-flush V1 landing's short face and a long M1 edge within 25 nm (library metal included) by growing only the landing edge to the long class; the existing `via_pad_trim.m1_landing_pad_wire_pairs_extended` count covers these repairs too (#7426).

- `klt sim` records a characterization-only derived observation as skipped when an inconclusive source prevents its group from producing a value (#7430).

- **`build.grading_ruleset_id` now covers every shipped `signoff*.py`
  grading module, not just `signoff.py`** (#7434): the id is a content hash
  of the whole `signoff*.py` family in the package directory (each file's
  basename mixed into the digest before its bytes, so a rename or a content
  move between leaves changes the id too), closing the coverage gap where
  an edit confined to a leaf module — e.g. a `reason`-string change in
  `signoff_power_delivery.py` — left the id, and therefore `klt signoff
  --check`'s `ruleset` skew classification, unchanged. The id's value moves
  once for every install; that is the field doing its job, not a contract
  break — a grading-rule change, recorded here, with no `schema_version`
  bump (the `build.grading_ruleset_id` hash moves, which is what it is
  for).

- **`klt functional-verification` accepts OpenSTA SDF paths with no delay operands** (#7481).
  The Icarus annotation copy omits entries such as `(IOPATH CLK Q)`.
  The SDF receipt reports partial annotation and records their count and
  affected cell arcs under `iopath_empty_delay`.

- **`klt env-provenance lint-envelope` recognizes remote worker observations on both PEX simulation sides** (#7484).
  The same rule covers sharded fleets and JSON streams. Client-side paths
  and other fields in the PEX envelope still receive the usual checks.

- **`klt pex` resolves relative OSDI preloads from the testbench request directory** (#7485).
  Extracted, device-only and flattened schematic simulations can use the same
  model files as standalone `klt sim`, including with a custom artifact directory.

- `klt lvs` reads escaped scalar pin names such as `\DOUT[0]` in gate-level
  Verilog instance connections and matches them to their library pin order (#7491).

- **Release preparation resolves hand-wrapped availability notes and refuses newer anchors in consumed text** (#7493, 2026-11-24). A note whose words are split across one soft line break (with any indentation) is now matched by both the resolver and the stale-anchor guard instead of shipping verbatim; a blank line still separates paragraphs. A pending fragment, the `## Unreleased` body and the late inputs `refresh` collects are written into a release section and never read again, so an anchor newer than the previous release there is refused (exit 2, naming the source file and the physical line the note starts on) before any file is written. `docs/cli/signoff.md` keeps passing a newer anchor through for a later cut.

- `klt lvs` identifies the instance and parsed width or length when a device
  reaches one metre, to help diagnose missing SPICE suffixes (#7494, 2026-11-23).

- `klt erc -o PATH` saves the full report from a fresh layout run, including
  completed failing verdicts. ERC, DRC, LVS, PEX and simulation report-file
  writes through the shared JSON writer now publish atomically (#7497, 2026-11-23).

- **Fixed** (#7501, 2026-11-23). `klt gen-compose` now rejects a route whose backbone forms a sub-minimum notch with its own landing pad. The rejection reports the measured gap and the deck spacing rule.

- **Fixed** (#7505, 2026-11-23). A Liberty list merge now compares every occurrence of a repeated top-level header group. A later declaration can no longer conceal a different or missing earlier declaration.

- **Fixed** (#7507, 2026-11-23). The STA SDC drift check reports a missing input or output delay bound on a secondary clock even when the primary clock's wildcard delay matches the request.

- Curated DRC now uses the selected cell and its descendants for rule applicability and layer coverage when running with `--top` (#7509).

- **Release branches can refresh notes for changes merged after the version was prepared** (#7514, 2026-11-23).
  The release PR check detects pending fragments, Unreleased entries and availability notes for that version.

- **SG13G2 PFET arrays now draw the source/drain implant and enclose it in NWell** (#7531, 2026-11-23).
  The curated DRC report also identifies cells with unimplanted gate-crossed
  active inside NWell in both text and JSON output.

- **Split Liberty files can share a template name with different index values** (#7533, 2026-11-23).
  Each referencing table must provide its own grid. A table that inherits
  an axis produces an error naming the input file, template and missing index.

- **Added** (#7534, 2026-11-23): `klt functional-verification` with
  `options.sdf` now rewrites a top module's separately assigned multi-bit
  output (`wire b0, b1; assign y[0] = b0; assign y[1] = b1;` — the spelling
  P&R netlist writers emit) into the equivalent whole-vector
  `assign y = {b1,b0};` in a build-dir copy of the source
  (`.klt/functional-verification/klt_sdf_output_concat_sources/<n>/<file>`,
  the same normalization posture the SDF itself already gets), so the nonzero
  `INTERCONNECT` arcs onto those bits — typed-refused per #6937's bound —
  annotate and the run reaches a graded verdict without touching the
  caller's netlist or SDF (both stay byte-identical). The rewrite is
  disclosed as an additive `environment.sdf.output_assign_rewritten` list of
  `{port, bits, file}` entries (the file as its `{path, scope, sha256}`
  envelope), never sets `partial` and adds no `dropped` class: no timing is
  discarded, only respelled — **no `schema_version` bump** per
  `docs/json-contract.md`. Strictly gated: it fires only when the SDF
  carries at least one nonzero `INTERCONNECT` onto a bit of the port (an
  all-zero run keeps #2285's `zero_delay_alias_port_interconnect` drop,
  `partial: true` and `klt_sdf_alias_dropped.sdf` byte-identical to before)
  and only for a port klt can prove equivalent — every bit `0..N` of a plain
  `[N:0]` range assigned exactly once, each right-hand side a bare scalar
  identifier, and no other statement in the module driving or reading any
  bit (an instance port connection `.x(y[i])` counts as a driver), for ANSI
  and non-ANSI headers alike. Every other shape — a bit not assigned,
  assigned twice, or cell-driven, a non-identifier right-hand side, a range
  other than `[N:0]`, a top module not found — keeps #6937's typed
  pre-build refusal, simulator build never started. Direct cell-to-port
  connections and whole-vector assigns are unchanged (no copy, no new
  field). Verified live against Icarus 13.0 (`v13_0`) + cocotb 2.1.0.

- **`klt place-and-route` raises request-level validation errors once, before any `rebuild_corners` unit starts** (#7538, 2026-11-23).
  A defect in any corner-independent field (`target_stage`, `floorplan`,
  `io`, `output_dbu_um`, `post_route_sdf`, ...) used to be recorded once per
  corner in `corner_runs[].error` under `pdk.rebuild_corners`; it now raises
  a single `PlaceAndRouteError` carrying the same message the single-corner
  path gives, and no unit directory is written. Corner-dependent failures are
  still recorded per corner.

- `klt sta` reports `violating_endpoints.status` as `"inconsistent"` when the engine returns more rows than the violation count, even when the endpoint list is truncated (#7554).

- STA reports the number of engine sessions used for multicycle timing in `multicycle_engine_sessions` for each analyzed corner (#7564).

- **SG13G2 PFET differential pairs draw their source/drain implant and enclose device active in NWell** (#7567). The implant hint now reflects the streamed geometry for both LV and HV pairs.

- **`klt place-and-route --backend batch` validates the request before upload**
  (#7583, 2026-11-24): the shared batch preflight now runs the same
  corner-independent request validation as `--backend local` (#7538) — engine,
  `target_stage`, `floorplan`, `constraints`, `seed`, `output_dbu_um`,
  `post_route_sdf` and the rest — for both a `pdk.rebuild_corners` sweep and a
  single unit. A defective request is one `PlaceAndRouteError` with the local
  backend's message and no job submitted, instead of being packaged, launched
  and rediscovered inside every remote job. A request defect is reported before
  a packaging or fleet-config problem. No new flags or fields; the error
  envelope is unchanged. See `docs/cli/place-and-route.md` "Physical rebuild
  per corner".

- The place-and-route response exposes per-pin library slew and capacitance violation reports for the combined sweep and each corner through `library_limit_report_path` (#7588).

- Gate-level Verilog LVS reports saved with `portable_paths` can now replay PDK and repository pin-order inputs on the verifying host (#7589).

- Local and batch ngspice reports suggest declaring a vendor library’s required compatibility mode when model selection aborts and the request has no init lines (#7590).

- **Signoff includes the input hash and verification state for each graded citation and power-delivery group** (#7598, 2026-11-23).

- **Gen-compose reports an invalid routing.minimal_ladder value before searching for a legal landing pad** (#7600, 2026-11-23).

- **`klt gen compose` checks endpoint blocks for conductive pad contact with other nets' ports** (#7603, 2026-11-23). An intermediate landing or widened stub touching metal connected to another declared port can trigger a reroute or refusal, including when the other net appears later in the request.

- **`klt sim` reports a field-specific JSON error when a corner request supplies a
  non-object `options` or `monte_carlo`** (#7604, 2026-11-24). A non-null
  malformed value now raises `SimError` naming the field and its received type
  before measurement templates expand, CLI overrides apply or a backend is
  prepared, so the CLI exits 1 with the shared error envelope instead of
  leaking an uncaught `AttributeError`. Null and omitted values keep their
  existing behavior, and a valid Monte Carlo object still receives the existing
  sample-count checks.

- **Off-host sim regrades accept selected Monte Carlo samples with non-default seeds or mismatch scale** (#7609, 2026-11-23).
  The worker checks that the supplied points match the full ordered selection and retains the seeds, scale and tightened settings.

- **Sim regrades identify the first unexpected worker corner** (#7610, 2026-11-23).
  Equal-length reports name the expected and returned IDs at the first differing
  position. Missing or extra reports still show the selected and returned counts.

- **`klt signoff` records an optional `upstream_source` pin for a block
  consumed from another repository** (issue #6972, PR #7065, 2026-11-23): a
  block manifest of any `kind` may declare
  `"upstream_source": {"repository": "...", "commit": "..."}` — where the
  block's design sources live, at a full hexadecimal Git commit ID (40 hex
  digits, or 64 in a SHA-256 repository; case-insensitive, reported
  lowercase). The pin is echoed once at the top level of the tier report
  (`upstream_source`) and on each fleet roll-up row (`blocks[].upstream_source`,
  beside the row's `source`); an undeclared pin is omitted from both, never
  `null`. `--format text` prints `upstream source: <repository> @ <commit>`
  under the `block:`/`kind:` header of a tier report and
  `upstream: <repository> @ <commit>` on a fleet row. `--check` flags a
  changed pin as `"drifted"` (exit `3`) even with the evidence held fixed,
  naming `upstream_source.commit` (or `upstream_source.repository`) on a tier
  report and `blocks.0.upstream_source.commit` on a fleet roll-up. **Reported,
  never graded** — the pin records provenance (`klt signoff` never contacts
  the remote or attests the evidence was generated from that commit) and moves
  no item's `status` and no block's `tier`; a manifest that declares nothing
  renders a byte-identical report, so `--check` sees no drift on an upgrade
  alone. A branch, tag, shortened SHA, incomplete pair or unknown member is
  refused by name (exit `1`) rather than silently dropped. **Additive —
  `schema_version` unchanged.** See
  [`docs/cli/signoff.md`](docs/cli/signoff.md) → "The declared upstream
  source".

- **ASAP7 extraction reports the total and per-class device counts across instantiated cells** (#7615, 2026-11-23).

- **Remote corner reports and failed raw-deck units suggest checking ngspice init settings after a model-selection abort** (#7616, 2026-11-23). The conditional warning accompanies the original failure when the request has no declared init lines.

- **CI rejects changelog fragments that are not a bullet with an issue reference** (#7619). `scripts/check_changelog_fragments.py` requires each `changelog.d/*.md` fragment to start with `- ` and contain a `#<issue>` reference; a date is not required. `release_prep.py prepare` copies fragments verbatim, so before this a bare paragraph or an unreferenced bullet reached `CHANGELOG.md` untraceable. `changelog.d/README.md` now states the enforced rule.

- `klt signoff --attest --check` accepts a scope description first echoed by a different producer build when both envelopes pin the same inventory. Changed checks, inventory bindings and explicit disclosures still report drift. (#7627)

- **The JSON contract guide documents the curated FinFET and runset hierarchy counts** (#7632, 2026-11-23).

- **Hierarchical curated FinFET PEX reports include instantiated device counts** (#7633, 2026-11-23). The direct count remains available beside the hierarchy totals.

- **SG13G2 discloses the unchecked pSD implant-to-active rules** (#7640, 2026-11-24).
  A stream drawing pSD (14/0) now lists `pSD.c`, `pSD.c1`, `pSD.d` and `pSD.d1`
  under `coverage.unchecked_rules` with each rule's well, implant relation and
  threshold. Additive; `status`, `violation_count` and the pSD width/space/area
  checks are unchanged.

- **Simulation measurement limits support strict bounds** (#7645, 2026-11-23). With `exclusive_min` or `exclusive_max`, a value equal to the bound fails with zero margin.

- **PEX testbench runs accept a per-corner simulation timeout override** (#7646, 2026-11-23). `--timeout-s` applies to each simulation leg and is recorded as `simulation_timeout_s`.

- **`klt sim` shares raw waveform readers across ten sidecar measurement forms** (#7647, 2026-11-23).

- **Signoff item 7 can require a manifest-declared PEX corner box** (#7649, 2026-11-23). Cited reports can jointly cover the required measurements. The report lists missing corners and preserves limit failures.

- **Place-and-route reports `power_stack_repair.status: "violations"` when targets remain after repair** (#7653, 2026-11-23).

- **Native DRC reruns restore the recorded deck variables** so replaying a report with an unchanged layout and deck preserves the selected rules (#7656, 2026-11-23).

- **Failed report writes no longer name the `.klt-<uuid>.tmp` staging file**:
  the error keeps the destination and the errno text, the `klt erc/drc/lvs/pex`
  and `klt sim` docs state the writable-parent-directory requirement of the
  atomic replace, and ERC's rejected-flag lists include `--output`
  (#7658, 2026-11-24).

- **Simulation diagnostics distinguish unary and binary ngspice extrema** and the sim guide includes tested scalar-spread recipes (#7659, 2026-11-23).

- **Abstract leaf pins connect across abutting poly terminals** (#7663, 2026-11-23). `--top-cell-pins` keeps generated open-pin nets internal while retaining their diagnostics.

- **`klt sim` refuses a one-argument `.lib <token>` inside the selected
  `mismatch_scale` section** (#7671, 2026-11-24): the sg13g2 sigma scan
  treated every single-argument `.lib` line as a section opener, so inside an
  already-selected section a `.lib <file>` include form silently ended the
  scan — the run was accepted with a partial card set, a `mismatch_scale: 0`
  run that was not a sigma=0 control, with nothing downstream flagging it
  (the same hazard class #5504 closed for non-literal sigma values). Such a
  line is genuinely ambiguous (a section name or an include) and SPICE
  sections do not nest, so `klt` now raises a `SimError` naming the file and
  the offending line instead of partially scaling; the fix is to write the
  include as `.include <file>`, or a two-argument `.lib <file> <section>`
  (both already followed). Top-level `.lib <section>` openers outside the
  selected section are skipped exactly as before, and no vendored sg13g2
  corner file uses the form inside a section (verified), so existing
  resolutions are unchanged.

- **Signoff can re-attest an item-9 inventory at the running tool pin and record the previous version** (#7673, 2026-11-23).

- **Signoff grader JSON lists the input flag and envelope kind for each attestable T1 item** (#7675, 2026-11-23).

- **FinFET SPEF extraction preserves dotted DEF net names** and their instance connections, including port nets whose design pin has a different name (#7694, 2026-11-24).

- **`klt functional-verification` resolves cell models for descriptor-declared PDK roots** — a `klt-pdk.json` `views.<cell_library>.verilog` file list is prepended by `request.pdk` in declared order, so an ASAP7 root from `scripts/assemble-asap7-pdk-root.py` (which now stages the five TT behavioural model groups per flavour) no longer refuses with `pdk_no_verilog_view` (#7695, 2026-11-24).

- **A declared item-7 `corner_box` now names itself when it changes a refusal** (#7700, 2026-11-24). A bare `"7"` box that refuses a mixed-signal block's digital `functional-verification` citation as `wrong_kind` carries a `detail.problem` naming `corner_box` and the `"7.analog"` scoping. A box with no item 7 citation at all is `no_evidence` with `detail.corner_box`, not `partial_coverage`. Grading is unchanged.

- **`klt signoff` grades a `sta` envelope's own `status`; opt-in
  `require_routed_geometry`** (issue #7711, 2026-11-24): item 5 graded a cited
  `klt sta` envelope `met` from per-corner timing alone, so an envelope
  declaring `status` other than `"ok"` (which `klt sta` never emits; only a
  hand-edited or foreign envelope can) still counted as passing. It now grades
  `unmet`/`check_failed` with `detail.sta_status`, in `--manifest` and
  aggregation mode. `geometry_source` is deliberately **not** part of the
  default predicate (item 5 is the pre-layout timing item, and `klt sta`
  characterises pre-route DEFs), so existing `met` verdicts on
  `placement_estimate`/`netlist_estimate` envelopes are unchanged; an evidence
  entry may now set `"require_routed_geometry": true` to grade `unmet`
  (`check_failed`, `detail.sta_geometry_not_routed`) unless it is literal
  `"routed"`. Off by default; a non-boolean value is `invalid_evidence`. Every
  `sta` citation additively carries `detail.geometry_source`. No
  `schema_version` change; `grading_ruleset_id` changes with the grading code.
  See `docs/cli/signoff.md`.

- **`klt place-and-route --from-def <routed.def>` runs only the DEF→GDS
  merge on a committed routed stream** (issue #7721, 2026-11-24): a new
  local entry point for the merge-time repair family
  (`min_area_repair`, `via_pad_trim` with `tip_check`/`router_fill_scan`,
  `power_stack_repair`) that `klt drc` re-grades never invoke and
  `--resume` cannot reach without the stage `.odb` checkpoints and
  `*.commit.json` records a committed result set does not carry. It
  resolves the LEF/GDS/macro views from the request (same resolution as a
  placement run, issue #4204 default-variant substitution included;
  `--pdk`/`--pdk-root` honored), runs the existing merger unchanged with
  no OpenROAD process, and writes `<stage_root>/<top>_from_def.gds` — its
  own name, so the committed `<top>.gds` being compared against is never
  overwritten, and a populated `outputs.dir` is allowed. Only
  `hdl_toplevel` and `pdk.cell_library` are required in the request; the
  original run's request works unchanged. The response reports the
  merge's own fields (`layer_map`, `def_net_names`, `min_area_repair`,
  `via_pad_trim`, `power_stack_repair`, `pin_conductor`,
  `gds_dbu_um`) plus an additive `from_def` block (the supplied DEF's
  path and `def_content_hash`, the resolved `tech_lef`/`cell_lef`/
  `cell_gds`/`macro_lefs`/`macro_gds`); routing, stage timing and ODB
  metrics are absent — they exist only when a placement run produced
  them. Refused by name: `--check`/`--rerun`/`--resume`/`--backend`
  combinations and a `post_route_spef` request (needs the route stage's
  OpenSTA checkpoint). **Additive — `schema_version` unchanged:** a new
  flag and a new response shape for it; every existing invocation and
  payload is untouched.

- Batch preflight identifies runners that cannot honor `on_unreached: "null"` on step-scoped SPICE measurements before starting the solver (#7770).

- **PDK Git revision stamps ignore untracked files** and retain the `-dirty` suffix for staged changes and edits to tracked files (#7771, 2026-11-24).

- Runset PEX now attaches parasitics to matched resistor nets when a
  derived terminal strip lies entirely on that net's identified metal.
  Ambiguous metal roles and strips extending onto unproven geometry still
  withhold the match (#7786, 2026-11-24).

- Merged runset PEX supports `--pins` and `--rename-declared-pins` using
  the curated deck's matched pin labels. It writes the ordered interface to
  SPICE and reports unresolved requested ports before simulation
  (#7787, 2026-11-24).

- An ngspice expression that fails to evaluate now reports a missing measurement even when a circuit node has the same name. Its voltage can no longer satisfy the failed expression’s limit or signoff item 5 (#7794).

- On ASAP7, `klt place-and-route` repairs eligible M1 enclosures at individual placed V1s and reports repaired and remaining enclosure counts in `via_pad_trim` (#7798).

- Repair two additional ASAP7 M1 spacing cases during the post-route merge. A placed V1 landing can grow opposite a long wire with another via outside the facing span, and a routed edge can grow opposite a partially exposed landing on the same conductor. (#7799)

- **`klt signoff` item 5: an evidence member can assert the run scope it must cover with `requires`** (#7807, additive — `klt signoff` `schema_version` unchanged). A citation's `content_hash` pins the request netlist, which is byte-identical across a 2-coordinate probe and the complete matrix minted from the same request (or a tighter-tolerance companion), so a reduced-coverage run graded `met` exactly like the complete one. A member may now carry `requires.grid` (the `joint_grid` axis shape, read by the same code) and/or `requires.ngspice_options` (a subset check against `environment.ngspice_options`; an absent echo is unmet, and so is a corner whose own `corners[].options` overrides a required option to another value). A shortfall is `unmet` / `partial_coverage` with `detail.requires_unmet` (`member`, `missing_points`, and `ngspice_options` `{required, observed}` plus `corner_overrides` `[{corner_id, option, observed}]` when a corner overrode one); a malformed `requires` (including a non-finite grid axis value, which `joint_grid` now refuses too), `requires` on any other item in any entry shape (lone object, list or item 11's groups), or a Monte Carlo member under `requires.grid` is `invalid_evidence`. A member without `requires` — and `joint_grid` and item 7's `corner_box` — grade exactly as before. See `docs/cli/signoff.md`.

- **A Liberty list-merge now unions optional `input_voltage` / `output_voltage`
  groups that only some cell-group files declare** (#7809, 2026-11-24). A
  corner that lists a release's split cell-group files no longer refuses over
  `input_voltage(default_VDD_VSS_input)` / `output_voltage(default_VDD_VSS_output)`
  being present in some files and missing in another (the ASAP7 RVT `ff`
  corner's SIMPLE file), so `klt sta` can run it. Files that each declare a
  group still must agree on its body and name, and a file without the group
  whose cells reference its name still refuses. See `docs/cli/pdk.md`.

- **`klt characterize` refuses non-finite numbers in a request** -- a bare `NaN` / `Infinity` / `-Infinity` literal (which `json.loads` accepts) or an integer too large for a float in `corner.supply_v` / `temperature_c` / `nom_process`, `thresholds.*`, the `grid` axes, a pin's `capacitance_pf`, `options.settle_ns` / `tran_step_ns` / `timeout_s` / `constraint_tolerance_ns` / `constraint_window_ns`, or `--timeout-s` now gets the JSON error envelope instead of a malformed SPICE deck, a bisection that runs to its iteration cap, or an uncaught `OverflowError` (#7812).

- **`klt sim --require-pdk-match` grades each batch job against the expected worker PDK revision stamp** (#3462).

- **`klt sim --list-jobs` shows pending and running fleet instances grouped by job, along with available instance and vCPU capacity** (#5531, 2026-11-24).

- **The automated release pipeline now reports and recovers from failed
  prepare/tag runs** (#6911, 2026-11-21): a failed `release.yml` job files or
  refreshes one open "Automated release blocked" issue (failed step,
  diagnostic, run URL) using the workflow's own token, so the report works
  even when the release-PR credential is what failed (native-extras failures
  included); the prepare job checks the PR-creation permission *before*
  pushing anything — a readable `can_approve_pull_request_reviews: false`
  stops the run and names the administrator setting or the
  `RELEASE_BOT_TOKEN` alternative, an unreadable setting proceeds —; and a
  PR-creation failure after a successful push reconciles the exact branch
  that run pushed: an open PR on that head wins, an inconclusive lookup or a
  moved remote SHA keeps the branch, otherwise it is deleted under an
  expected-SHA lease so a retry pushes cleanly. The release-lag report
  additionally names the most recent failed `release.yml` run (new
  additive JSON field `last_failed_run`; exit codes unchanged), and
  RELEASING.md's manual sequence now mirrors the prepare job's order
  (committed bump before the generators, amend before pushing).

- Retired the experimental post-placement congestion estimator, its measurement harness and its dedicated CI job. The original study and subsequent validation results are preserved in [the congestion pre-check study](https://github.com/2AMLogic/klayout-tools/blob/main/docs/design/flute-congestion-precheck-results.md). (#7710)

- On ASAP7, the DEF→GDS merge repairs the router's off-grid M4 (`M4.AUX.1`/`AUX.2` track-grid and `M4.W.3` even-multiple-width markers) with a grow-only band per flagged polygon, reported in the new `m4_grid_repair` response field; a documented no-op (GDS byte-identical) on every other PDK (#7817).

- **`klt lvs` accepts a fixed part-select operand inside an `assign`
  concatenation, and validates a `gate-level-verilog` reference before
  layout extraction** (2026-11-24, additive — `klt lvs`
  `schema_version` unchanged): a Yosys-written
  `assign x = { a[7:0], a };` was refused with "operand 'a[7:0]' is a
  multi-bit part-select, which is not supported inside a concatenation" —
  and only *after* device extraction had finished (minutes on a large
  layout). A concatenation right-hand-side operand may now be a fixed
  part-select of a declared bus in its declared direction (`a[7:4]`, also
  on an escaped base `\bus [7:0]`), including inside a nested or replicated
  operand; the same total-width requirement, and the same rejection for a
  slice with non-integer bounds, an undeclared base, or one against the
  declared direction, apply as for a standalone part-select `assign`
  (issue #2941). Independently, the whole gate-level conversion now runs
  before the extraction stage, so any reference-input error it can raise
  names the failing `reference.netlist` immediately instead of after
  extraction; a valid reference is converted once up front and reused, with
  unchanged pin bindings, warnings, and provenance. See
  `docs/cli/lvs.md`, "Digital gate-level LVS". (#7822)

- **`klt extract` flags KLayout engine drift at run time**
  (#7824, additive — `klt extract` `schema_version` unchanged). The default
  in-process engine now opts into the same `provenance.klayout_version_mismatch`
  comparison `klt drc`/`klt lvs` carry (issue #1490): a run whose resolved
  `klayout` engine differs from the version this `klayout-tools` build/commit
  was tested against records `true` and prints the shared stderr warning
  (naming both versions and the `--with klayout==<expected>` install remedy,
  issue #5601); a match or an unresolvable expected version records `false`
  with no warning, and the report always retains the actual
  `provenance.klayout_version`. The warning's consequence sentence now names
  extraction alongside DRC/LVS — an extracted netlist's measured device
  parameters and parasitic R/C are first-class engine outputs, which is why a
  `klayout-tools==X.Y.Z` pin used as an evidence standard has the same
  engine-drift hole DRC/LVS had. `--engine klayout-runset` reports are
  unchanged (standalone application; out of scope). Replay guidance — the
  paired-pin `uvx --from ... --with klayout==<recorded version>` example,
  distinct from `klayout_version_expected` for new evidence — is in
  `docs/cli/extract.md` → "Engine-version drift".

- SDF preflight now checks cell and interconnect instance names in gate-level netlists that assign concatenations to bus slices (#7831).

- Share the attestation error class across signoff checks and preserve its public import path (#7834).

- `klt sim` now honors `options.max_workers` for local-parallel deck lists and staged workers. An explicit `--max-workers` takes precedence, and the executing host's `KLT_SIM_MAX_WORKERS` cap still applies (#7842).

- **`klt lvs` (`klayout-runset`, `sg13g2.lvs`, `reference.form: "subckt-call"`) converts `cap_cmim` and `rppd`/`rhigh`/`rsil` calls to native `C`/`R` cards** that keep `w`/`l`/`m`/`b`/`ps` and the `(n1, n2, body)` terminal order, so converted capacitors are no longer purged by the deck's `min_caps` and resistor parameters are no longer lost. `device_census.reference_source` is no longer `null` for a reference containing valueless native `C`/`R`/`L` cards, and an unresolved `X` call in the same file is reported again. The source census also folds a CDL `$[model]` wrapper (the PDK's own spelling on a few `rppd`/`rhigh`/`rsil`/`cap_cmim` cards) into the model, so a mixed or native reference no longer makes `klt signoff` report those cards as missing devices (#7855).

- `klt lvs` with `engine: "klayout-runset"` reports `device.connectivity`
  for a mismatched device pair with identical primary parameters. For example,
  shorting a MOS gate to its drain now identifies a terminal connectivity
  error with both sets of dimensions in the report. (#7856)

- `klt sim --attach` names the changed request option when a shard map records it, including `options.max_workers` when a deck list was submitted with a different worker count (#7861).

- Document `device.connectivity` in the LVS response field table and check its category list against the emitted category constants (#7863).

- **`klt sim` keeps a noise run's per-frequency spectrum as
  `artifacts.waveform_spectrum`** (#7866): `options.waveforms` on an
  `analysis.kind: "noise"` request exported only ngspice's current plot, the
  one-point `Integrated Noise` totals, so the full spectrum (`frequency`,
  `inoise_spectrum`, `onoise_spectrum`, one point per swept frequency) could not
  be kept as evidence, including from a batch run. A `noise` corner with
  `options.waveforms` + `options.keep_artifacts` now also writes the spectrum
  plot to `waveform_spectrum.raw` and converts it to
  `waveform_spectrum.raw.json` (same shape, `waveform_max_bytes` guard and
  `waveform_decimate` stride as the main artifact), reported as
  `corners[].artifacts.waveform_spectrum`. Additive: `waveform.raw`,
  `waveform.raw.json` and `noise_representation` are unchanged, decks for other
  analyses and for `noise` without `options.waveforms` are byte-identical, and
  the current plot is restored so `expr`/`noise`/`noise.mechanism` measurements
  resolve as before. Not a runner-gated batch feature (a gate would refuse
  requests that only need the integrated plot); an older runner image writes no
  spectrum, so check that `artifacts.waveform_spectrum` is a path.

- **`klt em` adds steady heat and Joule self-heating on tagged meshes** (#7892).
  Both modes return nodal temperatures and a heat balance in watts.
  Self-heating reports Picard iteration exhaustion and runaway as errors.
  These modes require a Geode CLI that includes geode-fem#1806.

- **OpenROAD stages clean up their Docker container when interrupted** (#5726,
  2026-11-19). A SIGTERM or SIGHUP to the `klt` driver now reaches the isolated
  engine through the driver's cleanup handler. The generated wrapper also kills
  its container when signalled directly. Regenerate installed wrappers with
  `scripts/install-openroad-docker.sh` to pick up this behavior.
  `openroad-logs/<id>/invocation.json` records a running stage at launch and
  names the container once its ID is known, including for diagnosis after SIGKILL.

- **`klt signoff --manifest` re-hashes a `klt sim` citation's recorded `.include` closure** — a changed included file under an unchanged top deck now sets the citation's `input_verified` to `false` and is named in a new `citation.sim_closure` block (the item stays `met`: `input_verified` remains disclosure-only), instead of reading as fresh. Reports without a closure, or with host-resolved includes, keep top-deck-only behaviour and say so (`not_recorded` / `partial`). No `klt sim` report field changes (#7860).

- `klt pex` now attributes an ngspice measurement window miss to the row’s own
  measurement when its diagnostic is available. A completed analysis can report
  a window miss after issuing singular-matrix or stepping warnings. An aborted
  analysis retains its first error diagnostic (#7904).

- **`klt sim` grades an opted-in window miss `not_reached` beside stepping narration** (#7906).
  A corner whose log carries gmin/source-stepping narration but no
  `simulation(s) aborted` trailer no longer refuses `on_unreached: "null"`
  (scalar and `analysis_steps[]` measurements alike). The narration then
  downgrades to `warning` as before, and any other error diagnostic, the abort
  trailer, or a second value-less measurement still grades the corner `error`.

- **Item 1 design-source attestations can bind a file in a separate Git repository by full commit ID, path and raw SHA-256.** Minting and grading read the pinned blob from a local checkout or bare repository (#7919).

- **`klt lvs` (`klayout-runset`) restores commented xschem top headers and aligns headerless `.TOP` decks** (#7918).

- **`klt pex --top` is repeatable: one graded run can extract every drawn
  cell a testbench instantiates** (#5494, 2026-11-13): `klt pex` extracted
  exactly one `--top` per run, so a link bench instantiating two or more
  cells that are *separate tops in the layout* (driver, declared channel,
  receiver) had no single `--top` below the full array and no
  both-ends-extracted leg could be produced at all — the post-layout row
  ([`docs/design-evidence-tiers.md`](docs/design-evidence-tiers.md) item 7)
  stayed a declared gap rather than a measured number, since two one-ended
  deltas do not compose into the both-ends one. `--top A --top B` now
  extracts each top on its own (one `run_extract` call per top, the caller's
  flags unchanged) and concatenates the results into the one `-o` netlist,
  which therefore defines a `.SUBCKT` per top; the testbench's single DUT
  `.include` is re-pointed at that one file, so the exactly-one-`.include`
  rule (#1030, #2871) is untouched and the testbench's own unmodified `X...`
  lines bind each cell on both legs. Each top is extracted independently —
  **no parasitics are modelled between tops**, exactly as two separate
  single-top runs would behave. The schematic DUT must declare a `.SUBCKT`
  for every `--top` (a missing one is an exit-`1` error naming the cell,
  raised before any simulation), and a repeated cell name is a usage error.
  The three static pre-flight diagnostics (`pin_count_mismatch`,
  `flat_dut_mismatch`, `pin_order_mismatch`) now run once per top against the
  combined netlist, each scoped to that top's own `.SUBCKT` header.
  **Additive JSON: one new top-level field, `tops`** — `null` on a zero- or
  one-`--top` run (every other field unchanged there), otherwise one block
  per `--top` in `--top` order carrying `{top, netlist, extraction,
  body_bias, pin_count_mismatch, flat_dut_mismatch, pin_order_mismatch,
  provenance}`, each in the same shape as the top-level field of that name.
  The existing singular fields keep describing the *combined* netlist the
  extracted leg simulated, reduced so they never read cleaner than the worst
  top: `extraction.device_count`/`net_count` and the
  `parasitic_integrity` counters are sums (its `nets[]` concatenated in
  `--top` order), `body_bias.status` is `"unbiased"` if **any** top's is with
  every top's entries concatenated (so `klt signoff`'s verbatim item-7
  citation keeps the disclosure), `extraction.unsupported_devices` (#5477's
  device-coverage disclosure, computed per extracted cell rather than echoed
  from a flag) is concatenated in `--top` order so a clean first top cannot
  hide a flagged second one, `extraction.critical_nets` is passed through
  verbatim when every top echoes the same `--critical-net` request and is
  their union in `--top` order when `--critical-net-pattern` /
  `--critical-net-all` resolved a different set against each top, and each
  mismatch field is the first firing top's block. `--flatten-schematic`, `--device-only-leg`, `--tie-net`,
  `--tie-declared-pins`, `--schematic-top`, `--engine klayout-runset`,
  `--mom-rlc-net`, `--measure-command`,
  `--extract-only`, `--submit-only`/`--attach`, `--resume` and `--dry-run`
  (the last tracked for support in #5511) are each a usage error with two or
  more tops (`error.code: "pex_multi_top_unsupported"`), raised before any
  extraction — refusals, not
  designs. Each curated extraction must be flat; every other flag passes through to every top unchanged, `--pins`
  as the union of the tops' pin names. No existing field is added to, renamed
  or removed; no `schema_version` bump. See
  [`docs/cli/pex.md`](docs/cli/pex.md)'s "Several drawn tops in one run".

- **`klt pex --dry-run` validates multi-top requests instead of refusing two or
  more `--top` values** (#5511, additive — `schema_version` unchanged):
  `--dry-run` is removed from `pex_multi_top_flags.reject_unsupported_flags`
  and now runs extraction preflight once per `--top` in `--top` order (naming
  a missing or failing top cell), enforces the shared multi-top flag refusals
  and duplicate `--top` check, and verifies through the real run's
  `pex_multi_top._require_subckt_per_top` helper that the schematic DUT
  declares a `.SUBCKT` for every `--top` before reporting `status: "valid"`.
  The dry-run report gains an additive `tops` field (`null` on a zero- or
  one-`--top` dry run, or `[{"top": "<resolved cell name>"}, ...]` in `--top`
  order on a multi-top dry run), while `top` stays the string name of the
  first resolved top. See [`docs/cli/pex.md`](docs/cli/pex.md) and
  [`docs/json-contract.md`](docs/json-contract.md).

- **`klt lvs` (`klayout-runset`) makes the `DEVICE_LIST` passthrough
  observable** (#5796, 2026-11-17): `reference_conversion` gains
  `passthrough_callees` / `passthrough_cards` for `form: "subckt-call"` (`[]` /
  `0` when nothing passed through), and a `reference.unresolved_subckt_call`
  error is emitted when cards passed through but the runset recognized no
  reference device — previously the cards vanished and only `device.unmatched`
  showed it. Additive; `schema_version` stays `3`, and the #5402 passthrough
  itself is unchanged.

- Icarus gate-level simulations can now combine `options.initial_state` with
  `options.sdf`. Each seed runs against the annotated design, and an SDF
  diagnostic that indicates annotation failure in any seed fails the run (#7938).

- **ERC checks substrate ties when sparse drawn wells occupy a small fraction of the layout** (#7942, 2026-11-26).

- **Place-and-route carries independent root clocks through CTS, routing and post-route timing.** Declare ports and periods in `constraints.clocks`, optionally group asynchronous domains with `clock_groups`, and inspect the measured periods and register counts in `clock_roots` (#7945).

- Generator approvals now reject paths beginning with a backslash, matching command approvals (#7947).

- **`klt sim` can cap paid fleet launches per batch job** (#7950).
  Set `batch.max_launch_attempts` on corner or deck-list requests to bound the
  initial launch and unattended replacements for each job ID. The client checks
  fleet support before launching each capped job.

- **One `deck_vars` validator for the `klayout-runset` engines** (#7952):
  `klt lvs` and `klt extract` / `klt pex` each carried its own copy of the
  `deck_vars` normalisation loop and of the five engine-owned `-rd` names
  (`input`, `schematic`, `report`, `top`, `topcell`), and `klt pdk decks` read
  the LVS copy to hide those names from a runset's listed globals. All of them
  now share one definition (`klayout_tools.runset_deck_vars`), so a change to
  the reserved names can no longer make deck discovery and execution
  disagree. No behaviour change: each verb still raises its own error class
  with unchanged `message` text, and `schema_version` is unaffected.

- **`klt drc --deck gf180mcu` no longer reports `comp.enclosing.contact.1`
  (`CO.4`) for contacts inside `SRAMCORE`** (#7954): the foundry CO.4 checks
  `contact.not(sramcore)` — for its 0.07 um COMP-enclosure term and for its
  escape term alike — while the curated rule passed the whole `Contact`
  layer. The #5084 campaign measured 55,208 curated `CO.4` markers inside the
  two `SRAMCORE` rectangles of the `tt_um_essen` layout and zero from the
  foundry deck. The new `DrcRule.other_layer_subtract` subtracts drawn marker
  layers from a rule's `other_layer` operand before both terms run; a contact
  partly under the marker is cut at the marker edge rather than dropped, so a
  violation outside the marker is retained at the same place as the unmarked
  one. `SRAMCORE` (108/5, `SramCore`) is now a gf180mcu deck layer: it shows in
  `coverage.deck_layers`, so a stream that draws it no longer lists it under
  `layers_in_stream_without_rules`. Rule id, reporting layer and threshold are
  unchanged; additive JSON only, no `schema_version` bump. Verified on the
  issue's boundary fixtures; the full #5084 corpus campaign was not re-run.

- **`klt drc --deck gf180mcu` `nplus.enclosing.comp.1` no longer flags an NCOMP tap deep inside a pure Nwell.** The rule held every NCOMP edge to the flat 0.16 µm Nplus extension, where the foundry deck's `rule_decks/nplus.drc` holds an NCOMP edge within 0.429 µm of the boundary of a pure Nwell to 0.16 µm (`NP.5di`, `projection` metric) and one deeper inside to 0.02 µm (`NP.5dii`). The rule keeps its id, its `check: "enclosed"` and its 0.16 µm `threshold_dbu`, and now splits its edges three ways through the new `DrcRule.band_spec`: within 0.429 µm of the boundary of an `Nwell` that touches no `DNWELL` polygon the limit stays 0.16 µm, deeper inside such a well it is 0.02 µm, and everything else — no `Nwell` under the edge, no well drawn at all, or a tap touching a `DNWELL` polygon anywhere — keeps the flat 0.16 µm exactly as before. On a 1 µm `Comp` square with 80 nm of `Nplus` the rule now reports 0 markers with a 1 µm `Nwell` margin on every side, 4 with a 250 nm margin, 4 at a 10 nm margin deep inside the well, and 0 at 200 nm — the foundry expressions' own counts. `klt drc --list-rules --format json` gains an additive `edge_band` object on this rule only. **Behaviour change — `schema_version` unchanged:** a tap inside an `Nwell` can lose `nplus.enclosing.comp.1` findings the flat rule reported; no other rule id, field or result changes. See `docs/cli/drc.md` ("Well-band split") (#7955).

- **`klt gen-compose` rejects a route whose backbone lies outside the metals
  stack when its pin lies on it** (#7957, 2026-11-26): a `"poly"`, `"tap"` or
  `"active"` backbone drawn to a pin on `ExtractionDeck.metals`
  (a poly backbone over an li1 pad, say) was reported `routed: true` with
  `unrouted_nets: []` although no contact joined the two layers, so `klt
  extract` recovered the terminals as separate clusters while still
  promoting the route's own label as a named pin. The net is now reported
  unroutable. The reason identifies the effective backbone layer and explains
  how to change or clear a leg or net override, change an inherited default,
  or select a port on the backbone's own layer. A `ports_from_labels`
  `access.up_to` outside the stack is rejected the same way, and its error
  names `access.up_to` (shared or per-name) rather than a routing field.
  Same-layer landings (a
  poly route to a bare-poly gate) and pins on layers outside both the stack
  and the poly/diffusion roles are unchanged. No JSON field is added or
  renamed, and `schema_version` is unaffected.

- **`klt sim --backend batch`: `engine_build_comparison` also says whether the worker ran the client's binary** (#7959).
  The comparison's `status` is the `--version` banner result, so a worker
  built differently from the submitting client reported
  `{"status": "match"}` while `environment.engine_build.binary_sha256` and
  `environment.client_engine_build.binary_sha256` disagreed, and a consumer
  binding a result to the executing binary had to diff the two hashes
  itself. `environment.remote.worker_environment.engine_build_comparison`
  now also carries `digest` (`"match"` / `"mismatch"`) whenever both digests
  are valid: `{"status": "match", "digest": "mismatch"}` is the same ngspice
  version built differently. `digest` is independent of `status` (a missing
  banner still yields `not_comparable` beside it) and is omitted when either
  side has no valid hash — an older worker capture, a hash that failed — so
  those reports are unchanged. Each `fleet[]` member compares its own
  worker's digest. Additive only: no `schema_version` bump, and the
  `batch_convergence_all_failed` hint still quotes `status`.

- **`klt drc --deck gf180mcu` no longer reports `poly2.enclosing.contact.1`
  (`CO.3`) for contacts inside `SRAMCORE`** (#7960): the foundry CO.3 checks
  `contact.not(sramcore)` — for its 0.07 um Poly2-enclosure term and for its
  escape term alike — while the curated rule passed the whole `Contact` layer.
  The rule now carries the `DrcRule.other_layer_subtract` declaration `CO.4`
  received in #7954, so a contact partly under the marker is cut at the marker
  edge rather than dropped: a contact with 100 nm of Poly2 enclosure left
  outside the marker is clean, and one with only 10 nm is still reported. No
  deck layer is added — `SramCore` (108/5) is a deck layer since #7954 — so
  `coverage.deck_layers` is unchanged; `klt deck rules` lists `SramCore` among
  this rule's inputs. Rule id, reporting layer and threshold are unchanged; no
  `schema_version` bump. Verified on the issue's four boundary fixtures, whose
  expected counts were reproduced from the foundry CO.3 expressions under
  standalone KLayout; whether a real layout draws Poly2 contacts inside
  `SRAMCORE` was not measured.

- **`klt artifact get -o PATH` creates the missing parent directories of
  `PATH`** (#7967). A clean checkout can now restore an object at its
  manifest entry name with `klt artifact get MANIFEST#NAME -o NAME` run from
  the repo root; previously the fetch failed with a raw `FileNotFoundError`
  traceback when any parent directory did not exist. The verified bytes still
  land in a temporary file beside the destination and are renamed into place
  only once their sha256 matches.

- **`klt drc --deck gf180mcu` no longer flags the implant geometry of a butted NCOMP/PCOMP pair, nor an NCOMP deep inside an Nwell.** The pinned foundry tables (`rule_decks/{nplus,pplus}.drc`) drop that geometry before measuring; the curated `nplus.space.pcomp.1`, `nplus.space.pcomp.far.1`, `pplus.space.ncomp.1`, `nplus.enclosing.comp.1` and `pplus.enclosing.comp.far.1` kept it. All five keep their ids, check kinds and `threshold_dbu`. The three spacing rules now measure against `other_layer_selection="not_butted"` -- the deck's `nplus.not_interacting(ncomp_butted)`, mirrored for `pplus` -- so the implant of a butted pair is not measured while an unrelated implant with a sub-minimum gap in the same cell still is. `pplus.space.ncomp.1` gains `DrcRule.band_spec`: an NCOMP part at least 0.429 µm inside a pure `Nwell` and under no `LVPWELL` needs 0.08 µm (`PP.3ci`), everything else keeps 0.16 µm, cut by area as the deck cuts it. `NP.5b` and `PP.5di` gain `DrcRule.butted_spec`: the `Nplus` edges coincident with a PCOMP edge, and the PCOMP edges coincident with a `Nplus` edge, are not measured, and what remains is measured by `projection`. On the five Tiny Tapeout layouts of the #5084 campaign the four spacing and far-enclosure categories go from 117, 34, 18 and 11 markers to 0, matching the unmodified pinned tables, and `nplus.enclosing.comp.1` loses its 18 `NP.5b` markers (29 to 11; the rest are `NP.5di`/`NP.5dii` butted edges inside a well, #7955). `klt drc --list-rules --format json` gains an additive `butted_edges` object on the two enclosure rules and an `edge_band` object on `pplus.space.ncomp.1`. **Behaviour change -- `schema_version` unchanged:** layouts can lose findings from these five rules; no other rule id, field or result changes. `pplus.enclosing.comp.1` is unchanged (#7969). See `docs/cli/drc.md` ("Butted-diffusion exclusions") (#7970).

- Batch simulation recognizes fleet capacity exit 75, including exhausted profile vCPU slices, so configured capacity waits retry the same job (#7975).

- **DRC marker perimeter order** (#7979). When an enclosure check produces
  two edges in the same direction, `klt drc` now reports the outline vertices
  in perimeter order. This fixes the crossed quadrilaterals reported by
  gf180mcu `nplus.enclosing.comp.1`. Parallel edges retain all four corners.
  A chamfer or a retraced side can produce a triangle when the outline omits
  an intermediate collinear point. The report keeps its marker bounding boxes, two-point segments and
  null polygons. Existing simple rings keep their vertex order. The four `diff.enclosing.licon.1` markers in
  `examples/drc/example.drc.json` show the corrected order.

- **`klt sim` batch deck jobs report `stamp_scope: "image"` when a deck reads a declared input** (#7981).
  `environment.remote.worker_environment.pdk.stamp_scope` said `executed` for
  a `decks[]` job whose `.include`/`.lib` closure staged one of a unit's
  `inputs[]`, although the engine ran the client's bytes and never the image's
  PDK. One such unit anywhere in the job now reports `image`; the stamp fields
  and `models_staged` keep their worker-observed values. An unrelated declared
  input beside a host-resolved PDK reference leaves the scope `executed`.

- `klt functional-verification` with `options.sdf` now refuses, before the build, an SDF whose `TIMESCALE` differs from the HDL unit Icarus uses for a retained delay, or whose unit cannot be established. Icarus uses the cell's unit for `IOPATH` and the annotation module's unit for `INTERCONNECT`. A `1ps` file on `1ns` cell models could apply path delays 1000x too large while the report said `annotated: true`. A matching run records the SDF's `TIMESCALE` and the unit its delays were applied in as the additive `environment.sdf.timescale` and `environment.sdf.time_unit` on both the cocotb and Verilog-bench paths (#7983).

- **`klt sim` batch deck docs: a staged include does not make `stamp_scope`
  report `image`** (#7985, 2026-11-26, docs only -- no report field, exit
  code or `schema_version` changes): `environment.remote.worker_environment.pdk.stamp_scope`
  can still read `executed` with `models_staged: false` for a `decks[]` job
  whose relative `.include`/`.lib` stages a file beside the deck without a
  `decks[].inputs[]` declaration, even when that file is the model the engine
  ran. `docs/cli/sim.md` "Worker-observed environment" now shows that shape
  beside the field reference, states that the stamp identifies the worker
  image's PDK tree and cannot establish the origin of every model the
  simulator read, and gives the check for the staged bytes: the local file's
  SHA-256 against `key.includes[<name>]` in `<outdir>/<id>/unit.json`.

- **`klt drc --deck gf180mcu` `nplus.enclosing.comp.1` no longer flags an NCOMP edge that coincides with a `Pplus` edge inside a pure Nwell.** After #7955's well-band split the rule dropped the butted `Nplus` edges of `NP.5b` but kept them in the two well-depth classes, where the foundry deck's `rule_decks/nplus.drc` also subtracts `pplus.edges`: `NP.5di` and `NP.5dii` from the checked NCOMP edges, and `NP.5dii` alone from the enclosing `Nplus` edges. The rule keeps its id, its `check: "enclosed"` and both limits, and its `band_spec` now declares `mask_layers` with `Pplus`. The mask is applied per edge segment, so the part of an edge beyond the coincident stretch is still measured, and the band keeps its `Nplus` operand: an NCOMP edge that merely faces a `Pplus`-coincident `Nplus` edge is still held to 0.16 µm there. On the issue's 1 nm fixtures the rule now reports 0, 0, 0 and 1 markers where it reported 1 on each -- the pinned `NP.5di`/`NP.5dii` statements' own results, including the surviving near-band box. On the eight pinned Tiny Tapeout layouts that carry these markers the rule goes from 8, 3, 12 and 33 to 0 on each, matching the unmodified pinned tables, and stays at 0 on the four layouts that reported none. `klt drc --list-rules --format json` gains an additive `mask_layers` array in this rule's `edge_band` object. **Behaviour change — `schema_version` unchanged:** a butted NCOMP edge inside an Nwell can lose `nplus.enclosing.comp.1` findings; no other rule id, field or result changes. See `docs/cli/drc.md` ("`Pplus`-coincident edges") (#7987).

- Simulation coverage reuses the graded groups for each derived measurement, removing a second reduction over the same corners (#7996).

- A calibration probe that cancels a local simulation sweep now returns the diagnostic for each pending corner before entering the sequential or parallel scheduler (#8003).

- **`klt pdk find` and `klt sim` say which bundle placed a PDK tree and where
  it sits** (#8007). A tree under a version-manager store reported only
  `source: "search root: ~/.ciel"` and `layout: "open_pdks"` — a directory
  name and the asset layout, neither of which says what ran there — while the
  tree's `.pdk-store.json` recorded a bundle digest, revision, sync tool and
  sync time that never reached a report. `klt pdk find` (JSON and text) and
  `provenance.pdk` now carry `install`, the nearest marker's
  `{sha256, version, via, synced}` or `null` when there is no usable evidence
  (so the placing tool reads as unknown rather than implied), and
  `store_layout`, the layout the tree was found in (`manager_family`,
  `legacy_manager` or `flat`, measured from the store an enabled symlink leads
  into; `null` when it cannot be established). A batch worker reports its own
  evidence in `environment.remote.worker_environment.pdk` and in each
  `fleet[]` member, so two hosts at one revision show their respective
  recorded bundles; an older worker's capture leaves both `null`. A present
  `SOURCES` file still supplies `version`, the revision-stamp comparison is
  unchanged, and both fields are excluded from `--rerun` drift like `source`.
  Additive; no `schema_version` bump. See `docs/cli/pdk.md` "Install
  provenance".

- **`klt sim` sizes a sharded batch request's whole-job bound by its largest
  shard** (#8011, 2026-11-27): the pre-submit ceiling assessment treated
  every request as one job (`options.timeout_s x units + 120`), so a request
  whose `remote.hosts` already shards it into jobs that each fit was still
  warned about -- and under `batch.job_ceiling_check: "enforce"` refused --
  for the unsharded bound. Three corners at `options.timeout_s: 1800` with
  `remote.hosts: 3` are three 1,920 s jobs, yet `--dry-run` and the
  `--batch-set` preflight reported a 5,520 s bound against the 3,600 s
  ceiling. `--dry-run`, the `--batch-set` preflight and `--submit-only` now
  assess the largest shard, `ceil(units / remote.hosts)` units, by the
  resolved host count (`--hosts` included): that request draws no warning and
  passes an `"enforce"` preflight, while `remote.hosts: 2` reports the real
  two-unit bound (3,720 s) with the three-host recommendation. The
  `job_ceiling` assessment adds `job_unit_count` (the units behind
  `job_bound_s`; `unit_count` stays the request's total) and, for a sharded
  request, `split` / `effective_hosts` with the number of jobs it runs as.
  `remote.hosts: 1` requests, a stated `batch.job_timeout_s`, the opt-in
  auto-split and the blocking submit are unchanged.

- **`klt functional-verification` measures the CPython its Icarus `vvp` actually loads, before the build** (issue #8015, 2026-11-27). On the `engine: "icarus"` cocotb path a throwaway cocotb test runs through the same launcher, loading path, `request.env` and working directory (so a relative `PATH` wrapper resolves the same in both), calls `Py_GetVersion()` inside `vvp` and records the library supplying it -- as a path only when it names an existing file the kernel confirms is mapped there. A confirmed release difference (patch and pre-release included) now stops the run with an error naming klt's version, the measured version and the resolved library path, instead of surfacing after the build as "produced no results file". The cocotb banner (`Using Python X interpreter`, the wheel's compile-time version) and the libpython `cocotb_tools.config --libpython` names are not used as evidence. An inconclusive probe (`vvp` cannot start Python, no `fork`, no scratch space or process group for the probe) lets the ordinary run proceed, and a missing `results.xml` whose transcript carries an embed marker is reported as a lead, not proof of a wrong wheel.

- `klt sim --dry-run --format json` reports the requested per-job paid launch
  limit at `batch.max_launch_attempts` for batch corner and deck-list requests (#8022).

- Local simulation corners omit `peak_rss_bytes` when workers or shards can run corners concurrently and share the same child-process memory counter (#8026).

- `klt netlist` reports xschem disk-undo failures and preserves the destination when a hierarchical export is incomplete (#8029).

- `klt deck rules --deck sky130` now points the 45 rules sourced from
  `sky130A_mr.drc` to the pinned runset in `fossi-foundation/mpw_precheck` (#8033).

- Icarus SDF time-unit verification accepts `-tvvp`, `-M path`, `-P root.parameter=value`, and `-s root` (#8034).

- Deck-backed `klt lvs` comparisons now inspect each eligible MOS body terminal once for both warnings and the body-verification report (#8038).

- `klt lvs` and `klt extract` now share the KLayout runset launcher. Each command
  reports its own timeout option when a runset exceeds its time limit (#8040).

- GF180MCU `well_island` now requires a 0.72 µm minimum opening, matching
  `guard_ring`. The generator snaps the ring and well onto the manufacturing
  grid, checks isolation against the drawn well, and omits contacts with
  insufficient Comp enclosure from the layout and reported count (#8049).

- **A Liberty list-merge no longer lets a complex attribute named like a
  template group swallow the header groups after it** (#8060, 2026-11-28).
  `lu_table_template (x);` or `power_lut_template (x);` in a member header
  is now compared like any other header field, so a member that declares it
  and one that lacks it refuse, and the template groups declared after it are
  unioned by name as intended. Previously the attribute armed the template
  scanner, which dropped it and the next header group from the comparison and
  could write a duplicate `lu_table_template` or `input_voltage` group into
  the merged file.

- `klt ring-check` and `klt keepout-check` now validate `--cells` through one
  shared pair of helpers instead of two identical private copies. Each verb
  still raises its own error class with the same message text (#8065).

- **The SPICE deck input helpers shared by `klt sim` and `--op-lint` are public** (#8071).
  `corner_lib_lines` (re-exported from `klayout_tools.sim`), `resolve_netlist_include`,
  `scale_supply_waveforms` and `supply_alter_lines` drop their leading underscore, and the
  four matching legacy private-symbol grants leave `import-boundaries.json`.

- **`klt lvs` names the ASAP7 RVT port-swap limitation in-band** (issue #8084):
  11 more RVT masters (`AND4x1`, `AO21x1`, `AO21x2`, `AOI32xp33`, `FAx1`,
  `OAI31xp33`, `OAI31xp67`, `OAI322xp33`, `OAI32xp33`, `OAI33xp33`,
  `XOR2x2`; suffix `_ASAP7_75t_R`) join `KNOWN_UNSUPPORTED_ASAP7_CELLS` as
  `"series-order-port-swap"`, bringing it to 28. They match their CDL
  standalone only because the comparer swaps two commutative ports, and
  mismatch once the pins are anchored or a block wires them to asymmetric
  nets; a mismatching FinFET compare involving one now adds the
  `topology.known_limitation` warning for it, still without changing
  `status`.

- **Fixed** (#8104, `klt gen`; no JSON field changes): a `double` generator
  parameter (`params.<name>`) too large for a float (e.g. `10**400`) raised an
  uncaught `OverflowError` instead of the contract's `GenError` envelope, and
  `NaN`/`Infinity` were accepted and handed to the generator as-is. Both now
  fail with the existing `generator '<name>': params.<name> must be a number`
  error and exit code 1. `klt gen --pdk-pcell` shares the check and gets the
  same fix.

- `klt extract --parasitics` and `klt pex` support the four published GF180MCU
  interconnect RC corners through `--deck-option parasitic_corner=NAME`. Extraction
  provenance records the selected corner. Omitting it preserves nominal netlists (#8134).

- **`klt drc --engine klayout` records the KLayout binary's SHA-256 and gains
  `--repeat N`** (#8141): a marker count from the native engine is treated as
  a function of input, deck and KLayout version, and is not one -- two
  official KLayout 0.30.12 builds that print the same `-v` returned 0 and 3
  markers on byte-identical input, and one of them alternated between
  repeated runs of a larger deck. Every `--engine klayout` report now carries
  `environment.klayout_binary_sha256`, the bare-hex SHA-256 of the file
  `environment.klayout_binary` names (`null` when it is not a readable file,
  never a failure), so two builds of one version can be told apart where
  `provenance.klayout_version` cannot. The new opt-in `--repeat N` (request
  field `repeat`, 1-50) runs the deck N times, each in a fresh KLayout
  subprocess, and adds a top-level `repeat` block: `requested`, `stable`
  (exactly one distinct marker set), `distinct_marker_sets`, and each run's
  `violation_count` and `marker_set_sha256` (SHA-256 of the canonical JSON of
  that run's serialized `rule_counts` and `violations`). The rest of the
  envelope -- `status`, `violations`, the exit code -- is run 1's unchanged;
  an unstable set also warns on stderr. `--repeat` is refused with an
  application error for `--engine curated`/`both` and for an out-of-range or
  non-integer N, identically for the flag and the request document.
  `--check --rerun` excludes both new fields, so a report committed before
  this change still re-runs as `match`. Additive; no `schema_version` bump.
  The engine-side cause is not diagnosed and not yet reported upstream; see
  `docs/cli/drc.md`'s "Reproducibility" section.

- **`klt layout-plan` accepts an explicit `null` for `rows[].spacing_um`**
  (issue #8660, 2026-12-02, additive — no `schema_version` change): the
  normalized plan has echoed an omitted `spacing_um` as `null` since #8613,
  but the request parser refused that `null` (`request.rows[N].spacing_um
  must be a number`, exit 2) while the same row's `margin_um: null` was
  accepted, so a response's `rows[]` could not be copied back into a
  request. Omission and `null` now mean the same thing for both fields —
  derive the gap at execute time — and a number, including `0.0`, still
  overrides it. `docs/schemas/layout-plan-request.schema.json` admits
  `number | null` for both `spacing_um` and `margin_um` (the latter was
  already accepted by the parser but rejected by the published schema),
  keeping `minimum: 0`. Strings, booleans and negative numbers remain usage
  errors.

- **`klt layout-plan execute` derives a `cap_array` group's plate from the
  netlist capacitor** (issue #8615, 2026-12-02, no JSON shape change —
  `resolved_params` and `warnings[]` gain values, no new fields): the digest
  carries a capacitor as `A`/`P` (plate area/perimeter), not `W`/`L`, so a
  `W=9 L=9` MIM capacitor drew the generator's 5 x 5 µm default (25 µm² for
  an 81 µm² device) with `resolved_params: {"num": 1}`, no warning, and a
  default `klt lvs` `match` (`A`/`P` are secondary parameters).
  `plate_w_um`/`plate_h_um` are now solved from `A`/`P`, the larger root
  always `plate_w_um`; a `params.plate_*` override still wins and is flagged
  as a divergence. A capacitor whose `A`/`P` are `0.0`/absent or admit no
  rectangle keeps the generator default with a `warnings[]` entry naming it,
  as does a `connect: "parallel"`/`stack: 2` bank (its netlist device is the
  whole bank, not a unit).

- **`klt sim --resume` leaves a shard map `--attach` can read** (issue #8440,
  2026-12-02, no JSON shape change — `batch-shards.json` `schema_version`
  unchanged): a resumed sharded `batch` run re-split the outstanding units into
  replacement shards that took indices `0..hosts-1` and overwrote the entries of
  the shards it had just harvested. The map then described part of the request,
  so `--attach <batch-shards.json> --collect-partial` given the original request
  recovered none of the completed units (all `lost_shard`), and a second
  interruption lost the record of the shards that had finished. The map now
  keeps the harvested shards after the replacement ones, and `--attach` groups
  shards by each entry's recorded `units` (checked against `units_sha256`)
  instead of slicing the request by `hosts`, so contiguous and scattered
  completed shards are both recovered, in request order, with nothing submitted.
  `hosts` counts every listed shard; an unresumed map reads exactly as before.

- **`klt sim --resume` / `--attach` no longer reuse Monte Carlo samples drawn
  from another seed** (issue #8390, 2026-11-30, no JSON shape change — `klt
  sim` `schema_version` unchanged): the resume fingerprint keyed the corner
  ids and `seed_scope`/`seed_mode` but not the drawn seeds, so a request
  differing only in `monte_carlo.seed` matched a checkpoint or shard map
  written at the old seed. Then `checkpoint.json` reuse, the `--resume`
  harvest of a retained `batch-shards.json` and `--attach <batch-shards.json>`
  (on a blocking run's map, which has no `request_sha256`) returned the old
  seed's samples. The fingerprint now also carries a digest of every MC
  sample's drawn `process_seed`/`mismatch_seed`/`rndseed`. A changed seed makes
  a local checkpoint count as absent (fresh run). A shard map is refused with
  `resume_fingerprint_mismatch` before any collect. Non-MC fingerprints are
  byte-identical. **One-time cost:** an MC checkpoint or shard map written
  before this change no longer matches and cannot be resumed.
- **`klt signoff --attest` provenance names the build by commit** (issue
  #8347, 2026-11-30, additive — `schema_version` unchanged): both attest
  producers (item 2 `--input STREAM` and the inventory-driven items 1/8/9/10)
  now write `provenance.klt_git_commit` and `provenance.klt_reinstall_spec`
  from the same helper every other `klt` report envelope uses, so an
  attestation can be bound to a commit-pinned klt like a `drc`/`lvs` report.
  Both are `null` when the build identity is unknown, never fabricated. They
  are already in the `--check` exclusion set, so evidence committed without
  them still reports `match`; `build_drift`/`--require-build-match` are
  unchanged.
- **gf180mcu recognises the 6 V native-Vt NMOS `nfet_06v0_nvt`** (issue
  #8334, 2026-11-30, additive, no `schema_version` change): the curated
  deck ignored `NAT` (5/0), so a native device extracted as a regular
  `nfet_06v0`, and a `subckt-call` reference naming `nfet_06v0_nvt` was
  rejected as "not a known device". A new `06v0_nvt` MOS flavour, declared
  ahead of `06v0`, claims an NMOS gate under `NAT` and `Dualgate` (55/0),
  outside `Nwell` and `DNWELL` (12/0). It binds `nfet_06v0_nvt` under
  `klt extract --pdk`, mirroring the PDK runset's `ngate_nat`. The
  reference reader now accepts the model with no `reference.device_map`,
  and `options.compare_mos_flavour: true` tells it apart from a regular
  6 V NFET. `devices[].class` stays `"nfet"`. Known divergences from the
  runset, which emits no MOS card here: `NAT` without `Dualgate` binds
  `nfet_03v3`, and `NAT` under `DNWELL` binds `nfet_06v0`.
- **`klt sta` no longer flags rounding-only worst-path/aggregate
  differences as `inconsistent`** (issue #8324, 2026-11-30, `klt sta`
  `schema_version` unchanged, no field added or removed): the engine's
  aggregate WNS keeps about six significant digits, so the fixed 1e-4 ns
  comparison marked `worst_setup_path`/`worst_hold_path` as
  `status: "inconsistent"`, `consistent_with_aggregate: false` once |WNS|
  reached the hundreds of ns (e.g. path `-240.71360` vs aggregate
  `-240.714`). The cross-check now allows half a unit in the aggregate's
  last printed digit (1e-4 ns floor), so an adjacent printed value, a 1 ns
  shift and the #4089 1000x unit mismatch are still reported. The
  per-stage table's 1e-4 ns arrival/required gate is unchanged.
- **`klt lvs` echoes the inline-extraction pin restrictions, so `--check
  --rerun` replays them** (issue #8203, 2026-11-30, additive — `klt lvs`
  `schema_version` unchanged): a request whose layout side needed
  `layout.top_cell_pins`, `layout.declared_pins`,
  `layout.pin_source_cells` or `layout.rename_declared_pins` produced a
  correct report, but `klt lvs --check <report> --rerun` always reported
  `status: "drifted"` (exit 3) on it — full mode rebuilt the request from
  the report alone, nothing recorded those four fields, and each was
  reconstructed at its default, so the unrestricted re-extraction promoted
  the pins the option had demoted and the rerun reported the resulting
  `counts.pins.layout`/`counts.pins.matched` difference as drift. The
  response now carries the applied option as a top-level field of the same
  name — `top_cell_pins`/`rename_declared_pins` as `true`,
  `declared_pins`/`pin_source_cells` as the sorted name list — each
  **omitted when not applied**, so every other report (and every report
  committed before the field existed) is byte-identical; `--check --rerun`
  rebuilds the request from those echoes the way it already does for
  `label_layers`/`abstract_cells`/`def_pins`. A historical report carries
  no echo and replays unrestricted exactly as before (use cheap `--check`
  for one that depended on an option). The pre-extracted
  `layout.netlist` shape never applied the options and echoes nothing.
  `docs/schemas/lvs-response.schema.json` documents the four optional
  fields; `reference.device_bulk` remains the one unechoed request field.

- Statime and Techmap now share the Liberty grammar, unit conversion, and NLDM table decoder (#7810).

- **GF180 Pplus enclosure now selects each tap edge by its distance to a well** (#7969). `pplus.enclosing.comp.1` measures the strict `PP.5b` and `PP.5dii` edge portions at 0.16 µm. The far rule combines the outside-band selection with its existing Nplus-coincident edge exclusion and 0.02 µm projection measurement. This removes 445 strict markers on the five #5084 layouts. The two rule IDs and thresholds are stable. Their `derived_layer` entries in `klt drc --list-rules` drop the whole-polygon context fields. The far rule continues to expose its `butted_edges` selection. See “Edge-selected `PP.5`” in `docs/cli/drc.md`.

- `klt drc --engine klayout --keep-deck-artifacts DIR` keeps the raw report database and both full deck logs from the same run. The JSON report records each file’s SHA-256 and byte count (#8137).

- sky130 `well_island` now snaps its tap ring, opening and well onto the
  manufacturing grid like `guard_ring` does, so an off-grid
  `ring_gap_offset_um` or inner dimension no longer emits `ongrid` DRC
  findings. Well isolation is checked against the snapped well, so a request
  whose unsnapped well sat exactly on the 1.27 µm `nwell.2` floor is now
  rejected with a `GenError` instead of writing a DRC-dirty layout (#8138).

- `klt pex --dry-run --extract-only --reference-netlist <schematic.spice>` now
  resolves the explicit reference the way the real run does instead of
  discarding it: a missing file, or one that declares no circuit, is exit 1
  with the real run's own message before anything would be extracted, and a
  valid one is reported in the dry run's `reference_netlist` field (no longer
  `{path: null, scope: "absent"}`). A bare `--extract-only` is unchanged. Both
  PEX entry points now select the reference through the one shared resolver
  (#8156).

- **`klt signoff`'s envelope classifier is its own leaf module** (#8165):
  `_classify` and the typed-shape validation it feeds moved out of the
  6,337-line `signoff.py` into `signoff_classify.py`, and the inline
  `if/elif` chain ahead of the `_STRUCTURAL_KINDS` predicate table (#2839)
  folded into that same table as one `_is_*_shape` entry per kind, in the
  same recognition order. Behaviour-preserving: no JSON field, error
  message or classification result changes, and `build.grading_ruleset_id`
  still covers the code (it hashes every `signoff*.py`). The attestation
  path (`signoff_attest_item8`) now recognises cited envelopes without
  importing the orchestrator, and `_classify`'s complexity-baseline entry
  (15 > 10) is retired. `signoff._classify` still resolves for callers.

- **`klt equiv`'s `yosys-sequential` engine proves pairs whose registers the
  name-based pairing cannot match** (#8185, additive -- `klt equiv`
  `schema_version` unchanged): stage 1 pairs gold/gate wires by name
  (`equiv_make`), so a mapping step that renumbers instances leaves the
  registers under different auto-generated names, the cut-point refinement
  blacklists the true register pairs along with the false ones, and an
  equivalent pair ended `status: "inconclusive"`. A register-transition
  check now runs whenever stage 1 leaves cells unproven (live or resumed):
  it maps the flip-flops one-to-one through stable RTL names aliasing their
  Q nets, requires the same flip-flop type, ports and `init` values on each
  pair, removes the flip-flops and proves every primary output bit and
  flip-flop input bit equal for every state and input in one `sat` run. The
  envelope gains `transition_check` (`status` `proven`/`not_proven`/
  `unsupported`/`inconclusive`, register and compared-bit counts, the
  mapping, the differing bits) and `artifacts.transition_miter_path`/
  `transition_script_path`/`transition_log_path`, plus one diagnostic
  (`equiv_transition_proven`, `equiv_transition_not_proven`,
  `equiv_transition_unsupported`, `equiv_transition_inconclusive`). The
  check is a sufficient proof only: a found model, an unsupported map, a
  timeout or a Yosys error falls through to the bounded stage-2 search
  unchanged, so no pair that was `inconclusive` or `counterexample` becomes
  `equivalent` without this proof. Tiny Tapeout Phase 2's `tt_um_CKPope_top`
  row (169 -> 219 under `abc-area-map`) moves from `unestablished` to
  `equivalent`; the headline is now `mean -22.2097% across 4 designs, 0
  excluded`. A resumed `unproven_cells` run re-proves the pair and matches
  the uninterrupted envelope. See `docs/cli/equiv.md`,
  "Register-transition check".

- Blocking batch simulations with explicit hosts now apply the whole-job timeout policy before launch and report the assessment and planned shard count in `environment.remote.job_ceiling` (#8187).

- **`klt lvs` matches ASAP7 folded-stack and series-order cells under
  `options.normalize_stacks`** (issue #8191): the 28 `KNOWN_UNSUPPORTED_ASAP7_CELLS`
  masters now match their CDL with `options.anchor_top_level_pins: true` when the
  opt-in, FinFET-only `options.normalize_stacks: true` is set. Before the comparer
  runs, every circuit pair the two netlists share is reduced to one canonical
  form -- series chains re-ordered by gate key through nodes that carry nothing
  but two same-class MOS source/drain terminals, parallel series stacks with the
  same gates folded (`NFIN` summed), and the device groups along a path of such
  series cuts sorted -- on the layout and the reference alike, per library cell
  and before any flatten. A pair whose two sides already draw their stacks the
  same way is left untouched, so the 181 masters that match today get no entry; a
  tap, gate, pin or subcircuit pin on a node takes it out of every reduction.
  Each applied reduction adds a `severity: "warning"` `topology.stack_normalised`
  entry to `mismatches[]` (`details`: `circuit`, `kind` of `series-order` or
  `parallel-fold`, `chains`, `devices_before`, `devices_after`, plus `stages` for
  series-order and `status` for parallel-fold), so a match reached this way is
  never indistinguishable from an identity match. The option is echoed as
  `options.normalize_stacks` (`false` when omitted), replayed by `--check
  --rerun`, and refused (exit 1) on a planar deck. A still-mismatching pinned cell
  keeps its `topology.known_limitation` warning, worded for the option's state.
  With the option off every verdict and entry is unchanged.

- **`klt pex` names the reference call-site parameters the extracted cards
  leave out** (#8196): a new additive top-level field
  `instance_params_not_carried` (`{model: [param, ...]}`, `null` without a
  reference netlist, `{}` when every parameter on a shared model is
  carried). A schematic symbol writes call-site parameters the PDK
  subcircuit declares with a default (sky130's `nrd`/`nrs`, computed from
  `W`), while the extractor measures only geometry and writes exactly
  `L`/`W`/`AS`/`AD`/`PS`/`PD` on a bound MOS `X` card — so the extracted
  leg simulated every such device at the subcircuit's own default while the
  reference leg used the symbol's override, with `model_mismatch: null`
  (the same models on both sides) and nothing in the report to say part of
  a `delta[]` was a parameter default rather than parasitics. The field is
  the parameter-*name* set difference over the leaf device models both
  netlists instantiate (matched case-insensitively, keyed by the
  reference's spelling, `.include`s read through, local `.subckt` calls
  followed as hierarchy and never reported as models); values are never
  compared and nothing is carried onto the extracted cards. Reported in
  testbench, `--measure-command`, `--flatten-schematic`, multi-top,
  `--attach` and `--extract-only --reference-netlist` modes under both
  engines; `--format text` prints one line when it is non-empty. Disclosure
  only: `status`, `delta[]`, `coverage`, `extraction` and the exit code are
  unchanged. Additive; no `schema_version` bump.

- **`klt lvs` reports whether top-level pin anchoring ran in a named
  `top_level_pin_anchoring` block** (#8197, 2026-11-30, additive — `klt lvs`
  `schema_version` unchanged): `options.anchor_top_level_pins` in the
  response is the request echo (`null` when the option was omitted), so that
  a committed report round-trips back into the request it came from on
  `--check --rerun`; it could not answer "did anchoring run?", and the only
  trace of the outcome was the informational
  `topology.top_level_pins_anchored` entry in `mismatches[]`. A consumer
  asserting that anchoring ran — the property that stops a bit-reversed
  boundary bus on a black-box macro from comparing clean (#2692) — had to
  pin that entry's presence and `details.pin_count`. The new always-present
  top-level block `{"enabled": <boolean>, "anchored_pin_count": <integer>}`
  states it directly: `enabled` is the option as resolved (the caller's
  boolean, else the form-dependent default — on for
  `reference.form: "gate-level-verilog"`, off for every other form; always
  `false` on `"engine": "netgen"`, which cannot anchor), and
  `anchored_pin_count` is how many top-level pin names were asserted as
  compare anchors for the reported pass — the same number as the disclosure
  entry's `details.pin_count`, `0` when enabled but no pin name is declared
  on both sides. `options.anchor_top_level_pins`, the disclosure entry and
  every verdict are unchanged; `--check --rerun` does not report drift for a
  report committed before the block existed. The block is omitted on
  `"engine": "klayout-runset"`, which has no such option.
  `examples/signoff/lvs.json` is regenerated to carry it.
  `docs/schemas/lvs-response.schema.json` describes the block.

- **`klt signoff --attest 2` docs say which interpreter a declared check gets
  and how to pin `klayout` for it** (#8201, 2026-11-30): `docs/cli/signoff.md`'s
  "Item 2 declared checks" section now states that the tool venv's `bin` is
  stripped from `PATH` whenever klt runs in any virtualenv — including the
  repository's own `.venv` under `uv run`, where a bare `python3` falls
  through to the system interpreter — qualifies the absolute-interpreter-path
  advice (`checks[].argv` is recorded verbatim, so a committed absolute path
  fails `klt env-provenance lint-envelope` — and `scan` when under a home
  directory — and breaks `--attest 2 --check` elsewhere with `launch_failed`), and documents three
  portable recipes for pinning the engine a regeneration check runs under (a
  pinned project venv beside a separate tool env, a non-venv CI Python, or the
  exec-wrapper). `docs/json-contract.md` no longer claims
  `provenance.klayout_version` is the engine a declared command ran against.
  Docs only; no runtime, CLI flag, inventory-schema, envelope-field or
  `schema_version` change.

- **`klt equiv`'s `yosys-sequential` engine still runs the register-transition
  proof after a stage-1 process timeout** (#8204, additive -- `schema_version`
  unchanged): on a large mapped pair stage 1 could spend the whole `timeout_s`
  before the transition check (issue #8185) got a chance, so a pair that check
  proves on its own in well under the budget ended `inconclusive`. The check
  now runs after a stage-1 timeout too, under its own full `timeout_s` (no new
  flag or request key; a timed-out stage 1 plus the check is at most about 2x
  the budget). A timed-out stage still supplies no evidence, so only a `proven`
  check yields `status: "equivalent"`, with the `error` `process_timeout`
  diagnostic retained first and `equiv_transition_proven` after it; `not_proven`,
  `unsupported` and `inconclusive` leave the run `inconclusive`, never
  `counterexample`, because stage 2 does not start on this path. The stage-1
  timeout message now says the stage supplies no evidence of equivalence rather
  than that the run's proof is inconclusive (code and severity unchanged; the
  combinational and stage-2 messages are untouched). The `partial: true` record
  a timeout leaves is still never adopted by `--resume`. The `transition_check`
  block gains `elapsed_s` (seconds the check took on every path), so a run's
  total can be split between its stages; like the envelope's `elapsed_s` it is
  excluded from the `--rerun` diff. See `docs/cli/equiv.md`, "Timeout and the
  inconclusive verdict".

- **`klt pex` no longer reports a false `model_mismatch` when the schematic
  netlist writes the optional `PARAMS:` separator before a device's parameter
  tail** (#8205): the device-model tally, the instantiated-device count and
  the "is the reference hierarchical?" check each took a card's model to be
  its last token without `=`, so a positional `PARAMS:` displaced the real
  model -- `XM1 d g s b sky130_fd_pr__nfet_01v8 PARAMS: NRD=... NRS=...` was
  tallied as a `PARAMS:` device family, the NFET showed up in
  `extracted_only`, and a marked call into a locally defined `.subckt` was
  counted as a device instead of a hierarchy edge. All three now resolve the
  model as the token before the parameter tail, through the same
  `split_card_assignments` reader the instance and multiplier lints use; a
  genuinely different model still reports `model_mismatch`.

- New `scripts/fetch-librelane-corpora.sh` fetches the LibreLane public test
  corpora (`librelane-ci-designs`, `librelane-step-unit-tests`,
  `librelane-metrics`) at the commits pinned in
  `scripts/librelane-corpora-pins.env` into the gitignored
  `.cache/librelane-corpora/` (idempotent, fails closed, never commits or
  redistributes them), and `tests/helpers/librelane_corpus.py` lets a test
  skip with a specific reason when that cache is absent while refusing a
  cache at the wrong commit (the marker and the checkout's real `HEAD` must
  both equal the pin). `docs/design/librelane-corpora.md` inventories
  each corpus: URL, pin, licence, size, PDKs and which `klt` checks apply
  (#8207).

- New `tests/test_librelane_step_layouts.py` runs `klt drc`, `klt diff` and
  `klt lvs` on the layouts of LibreLane's `librelane-step-unit-tests` corpus
  and asserts the verdict class each upstream `handler.py` expects (clean,
  violations or bad input; expectations transcribed at the pin, never
  executed), gated on the #8207 corpus cache, a sky130A install and the
  binaries each engine needs. Two native clean-GDS assertions require
  standalone KLayout ≥ 0.30.12 (#8394). `klayout.drc` (3 cases) and `klayout.xor`
  (6 cases; polygon counts outside each case's ignore list, labels as a
  separate fact) agree with their handlers; `magic.drc` (7 cases: all six
  asserted rows agree, including `005-bad-def` after #8296 fixed #8289; the
  upstream-ignored seventh is listed and recorded, not asserted);
  `netgen.lvs`: the AES case stops at two documented input errors (#8306);
  the two SPM cases reach the comparison on both engines since #8298 and
  report a mismatch (asserted per engine; native Netgen counts kept separate).
  Malformed inputs yield the contract error envelope. Results tables:
  `docs/design/librelane-step-layouts.md` (#8208).

- `docs/design/metric-namespace.md` now says how `klt`'s
  `design__instance__count` differs in scope from LibreLane's metric of the
  same name, that `drc__error__count` is this repo's own family-shaped name
  absent from every upstream report, and quotes a real upstream corner
  qualifier. A new skip-gated `tests/test_librelane_metrics_crosscheck.py`
  checks the metric registry against the pinned LibreLane CI reports (names,
  units, value types) and renders the mapping table in
  `docs/design/librelane-corpora.md`, asserting the table equals its render
  (#8209).

- New `tests/test_librelane_ci_design_layouts.py` runs the layouts
  `librelane-ci-designs` ships (five distinct sky130A GDS files at seven
  paths, three distinct layouts: the `spm` macro, the `user_proj_example`
  design as three byte-distinct files that differ only in header metadata and
  top cell name, and the gzipped `aes_example`) through `klt drc` (the curated `sky130` deck and, where a
  sky130A install and a `klayout` binary exist, the PDK's own pinned
  `sky130A_mr.drc`), `klt extract`, `klt erc` with each layout's own supply
  rails declared, and `klt lvs`. The only completed LVS comparison, `spm`,
  matches its shipped gate-level Verilog on signal and power. The AES comparison
  timed out during extraction. The `spm` tests include rail-bridge (ERC, LVS
  and both DRC decks) and rewired-Verilog negative controls. The native-deck test skips unless the
  `klayout` binary is 0.30.12; 0.30.10 reports 37 findings on the same deck. The `spm` tests are the default tier;
  every check on an 8–16 MB layout carries the existing `slow` marker, and all
  of them skip when the fetched-corpus cache (#8207) is absent.
  `docs/design/librelane-corpora.md` records the inspection, each klt verdict
  with its wall time, the tier of every test and the designs that still need a
  LibreLane run to produce a layout (#8210).

- **LibreLane step unit tests as contract tests for the `klt synthesize` and
  `klt place-and-route` wrappers** (#8211): `tests/test_librelane_step_wrappers.py`
  replays the pinned `librelane-step-unit-tests` cases at the
  request-translation boundary (a case's `config.json` keys mapped onto the
  `klt` request schema, the generated Yosys/OpenROAD script compared with the
  invocation LibreLane's own step Tcl emits), and
  `tests/test_librelane_step_wrappers_live.py` runs them for real against
  Yosys (`slow`) and OpenROAD (`live_openroad`). `docs/design/librelane-corpora.md`
  gains the per-step mapping table and the findings, including #8293
  (`place_pins` fails on a floorplan DEF whose signal pins are already
  placed) and #8295 (a relative `floorplan.def_path` resolves against the
  process cwd, not the request directory); each is pinned by a strict
  `xfail`. No `klt` behaviour changes; tests only.

- **`klt signoff --attest` docs no longer say a bare `python3` resolves to
  "the repo's interpreter"** (#8214, 2026-11-30): `docs/json-contract.md`'s
  "Declared commands see the caller's `PATH`" bullet now says the stripped venv
  `bin` leaves a bare `python3` as whatever comes first on the remaining
  `PATH` — never klt's own interpreter, and the system one when klt sits in
  the repository's own `.venv` — and points at `docs/cli/signoff.md` instead of
  restating it. The `provenance.klayout_version` sentences in
  `docs/json-contract.md` and `docs/cli/signoff.md` no longer treat an
  unchanged or non-venv `PATH` as making the declared `python3` klt's
  interpreter or the recorded engine the one that wrote the bytes. Docs only;
  no runtime, CLI flag, inventory-schema, envelope-field or `schema_version`
  change.

- **`klt drc --engine curated --max-violations N` caps the serialized
  `violations[]` list** (#8215, 2026-11-30, additive — `klt drc`
  `schema_version` unchanged). The curated engine rejected the flag ("the
  curated report is bounded by its rule set"), which a per-vertex
  `*.ongrid.1` rule on a large via array disproves: 1,418,845 markers made a
  673 MB JSON envelope whose verdict-bearing fields were a few KB, so a
  failing dense run could not be recorded as checkable evidence. The
  klayout engine's #4464 contract now holds on both engines: `N` keeps the
  first `N` entries in the report's sort order, `0` is summary-only, and
  `violation_count`, `rule_counts`, `metrics.drc__error__count`, `status`
  (so exit `3` too), `coverage`, `source_cell_rollup` and `waived`/`waived_*`
  carry the true post-waiver totals. A capped report gains
  `violations_truncated: true` and `violations_serialized`; both are absent
  otherwise, and a run without the flag is byte-identical to before. The
  cap applies last — after waivers — and never to the `--negative-control`
  run or to `waived[]`. `--engine both` still rejects the flag, and
  `--check --rerun` does not replay it (the same as the klayout engine).

- **`klt drc --negative-control` accepts a fixture drawn under its own top
  cell name** (#8218): `--top` describes the layout under test, but both
  engines replayed it on the known-bad fixture too, so a generic fixture
  whose top cell was not called what `--top` named failed the whole run with
  `top cell not found in stream: <TOP>` -- an error that read as a wrong
  `--top` on the real input. A fixture without the `--top` cell but with
  exactly one top cell of its own is now checked on that cell, and the
  `negative_control` block records it as an optional `"top"` key (absent
  when `--top` is not given or the fixture has that cell, so existing
  reports and their `--check --rerun` are unchanged). Every other error of
  the fixture run keeps its `error.code` and gains a
  `negative control '<path>': ` message prefix; only
  `negative_control_failed`, which already names the fixture, is unchanged.
  Additive; no `schema_version` bump.

- **`klt drc --check --rerun` forwards `error.code` on a failed replay** (#8220,
  2026-11-30, additive — `schema_version` unchanged): a coded `DrcError` raised
  during a rerun (a recorded negative control that no longer flags, for
  example) reached the JSON error envelope without the `error.code` a fresh run
  emits for the same failure, so a caller branching on the code saw it vanish
  depending on which path reported. The rerun wrapper now forwards the
  exception's fields like the fresh-run handler does; the exit code (`1`) and
  message are unchanged, and an uncoded error still emits no `code` key.

- **`klt drc --check --rerun` replays a capped report's `--max-violations`
  cap** (#8226, 2026-12-01, both engines, no JSON field added —
  `schema_version` unchanged). A report whose `violations[]` was truncated
  by `--max-violations N` could never re-verify: the replay ran uncapped, so
  an unchanged layout and deck always drifted on `violations`,
  `violations_truncated` and `violations_serialized` (exit `3`). Both
  engines already record the cap when it bites (`violations_truncated:
  true` with `violations_serialized == N`, `0` included), so the rerun now
  replays `violations_serialized` as the cap; a report without the pair
  replays uncapped as before, and a malformed pair is an exit-`1` error.
  Real drift still shows: a changed total behind identical first markers, a
  total falling to `N` or below, and a moved serialized marker all exit `3`.
  The recorded `top`, cap and negative control are now assembled once
  (`shared_rerun_kwargs`) for both engine branches. `--max-violations` with
  `--check` (cheap or `--rerun`) is now an exit-`1` error like `--rules`,
  `--waivers` and `--tile`, instead of being silently ignored.

- **`klt extract --top-cell-pins` keeps a disconnected child net internal
  when it shares a drawn name with a top-level port** (#8236). The exported
  port keeps the plain name. A device-bearing island retains its drawn label
  in JSON and gets a distinct node name in SPICE. The same fix applies to
  `klt lvs` requests with `layout.top_cell_pins` enabled.

- **`klt route` routes nets of three or more pins and accepts endpoints by
  position** (#8241). `request.nets[].pins` now takes two or more entries, each
  either a label pin (`label`/`layers`, as before) or a position pin
  (`{"cell", "x_um", "y_um"}` in the child cell's own frame, with an optional
  deck-metal `layer`); a net is routed as one spanning tree on
  `routing.layer_role` and reported as one `routes[]` row. Two-pin rows are
  unchanged; a row for a larger net carries `legs[]` (one entry per drawn leg)
  and all of the net's `endpoints` instead of a top-level `points_um`, with
  `endpoints[].label` `null` for position pins. Unknown (`unknown_pin`) and
  ambiguous (`ambiguous_pin`) positions are request errors. Additive;
  `schema_version` stays `1`. For both pin forms, `direction_deg` is the escape
  direction in the top-cell frame and defaults to 0 (+x).

- **A `device_map` bipolar entry can now state its emitter geometry** (#8242).
  `reference.device_map` object entries with `kind: "bipolar"` accept an
  optional `emitter_area_um2` (square micrometres) and, with it,
  `emitter_perimeter_um`; the converted `Q` card carries `AE=`/`PE=` exactly
  as a curated sky130 `pnp_05v5` cell's does, so a layout BJT matches under
  the default full-parameter compare instead of reporting `AE = 0` against
  the extracted emitter area. Both keys are refused on any other `kind`, and
  a perimeter without an area is an application error (exit 1); an entry
  that states neither converts exactly as before.

- **`klt sim` deck-list `batch` requests get the whole-job ceiling check and
  a requested-vs-observed worker-pool diagnostic** (issue #8243, 2026-11-30,
  additive — `klt sim` `schema_version` unchanged): a `decks[]` submit ran
  none of the corner path's pre-submit ceiling assessment, so
  `batch.job_ceiling_check: "enforce"` was accepted, forwarded and ignored
  and an over-ceiling list was launched only to be killed with every unit
  `batch_job_timeout` — the exact failure the check exists to prevent,
  reached through the deck-list door, while `--batch-set` refused the same
  request. The one deck job is now assessed exactly as the `--batch-set`
  preflight assesses it (`unit_count: 1`, bound = the decks' serial worst
  case or the stated `batch.job_timeout_s`) before any S3 write: `enforce`
  refuses with `batch_job_ceiling_exceeded`, the default `warn` warns and
  submits, and the assessment rides the blocking report as
  `environment.remote.job_ceiling` (synthesized failure reports included)
  and the `--submit-only` payload as `job_ceiling` (no longer `null`).
  `--attach` still assesses nothing. Separately, a fleet runner whose `klt`
  predates the client ignores the forwarded `options.max_workers` and runs
  the list on its own default pool, silently; the worker's report carries
  the pool it used (`environment.max_workers`), so the client now compares
  it with the request after collection and, when they differ, adds
  `environment.remote.pool_diagnostic` (`code:
  "batch_max_workers_mismatch"`, `severity: "warning"`, `requested` /
  `observed`) plus a stderr warning — absent when the pools agree, when no
  `options.max_workers` was requested, or when the report has no pool.
  Evidence only; `status` is unchanged. Behaviour change to note: a `warn`
  deck split (`batch.max_units_per_job`) whose slice's serial bound exceeds
  the ceiling is now refused before any upload, as `--batch-set` already
  refused it, and a batch deck `--dry-run` refuses what the submit refuses.
  See `docs/cli/sim.md`, "Deck-list jobs and the fleet's whole-job ceiling".

- **`klt sim` refuses an over-wide XSPICE bridge card before dispatch**: a `dac_bridge` / `adc_bridge` A-card whose node vector exceeds 128 nodes (the bound established against ngspice-47, which corrupts its own heap from 150 nodes and otherwise surfaces only as a remote `engine_killed`) is refused at request validation on both the corner `netlist` and the `decks[]` paths with `error.code: "xspice_bridge_width_exceeded"`, naming the file, the card, its model and the observed width (#8279).

- Fix Tiny Tapeout draws for empty macro names by retaining integer shuttle addresses, including zero, and their analog pin and author attribution (#8285).

- **The DEF→GDS merge refuses a DEF with an empty statement (a stray
  `;`)** (issue #8289, 2026-11-30): `klt place-and-route --from-def`
  accepted `by_id/magic.drc/005-bad-def/inverter.def` — byte-identical to
  a well-formed DEF except for one statement ending `... STEP 6900 ; ;` —
  merged it, and let both DRC engines grade the result clean, while the
  reference flow refuses the same DEF (Magic reports it as a fatal input
  error). KLayout's own DEF reader tolerates the malformation, so the
  check is klt's: `_merge_def_to_gds` now scans the DEF line by line
  before the read (streaming — a routed DEF is never loaded whole) and
  raises `PlaceAndRouteError` on a `;` with no token before it since the
  previous `;`, naming the DEF path and the 1-based line
  (`DEF '<path>' has an empty statement (stray ';') at line N`). The scan
  skips exactly what KLayout's lexer skips: `#` comments to end of line,
  `"…"` strings (which may span lines and hold `;`), and
  backslash-escaped characters (`\;` inside a name). Legal layouts — `;`
  at end of line, several statements on one line, `;` alone after a
  multi-line statement, CRLF — merge exactly as before (byte-identical
  GDS on the existing fixtures), and the full flow's OpenROAD-written DEFs
  pass through the same check unchanged. **`schema_version` unchanged**:
  no response field is added or altered — this only adds a new refusal of
  input that was previously accepted, through the existing error envelope
  (exit 1), and writes no `_from_def.gds`. Deliberately narrow: no other
  malformed-DEF class is checked.

- **LVS accepts a connectionless instance of an undeclared cell in gate-level Verilog references** (#8291, 2026-11-30).
  `test_cell test_instance();` -- a module with no ports, instantiated with no
  connections, that no pin-order source declares -- no longer aborts
  `reference.form: "gate-level-verilog"` with `no resolvable pin order`: an
  instance that names no pin needs none, so it is written as a pinless
  `.SUBCKT test_cell` / `.ENDS test_cell` stub and a call with no nets,
  keeping the instance in the compare (a layout without it still mismatches).
  The decision is per cell type across every instance; an unknown cell with
  any named pin, `.A()` and `.A(net)` alike, still errors. A `.subckt <name>`
  header with no pins now parses as an explicit zero-pin order instead of
  being skipped.

- **`klt place-and-route` continues from a DEF whose signal pins are
  already placed** (issue #8293, 2026-11-30, behaviour fix, `klt
  place-and-route` `schema_version` unchanged): with `floorplan.method:
  "def"`, the `place` stage always emitted `place_pins`. OpenROAD rejects
  that (`PPL-0106`/`PPL-0107`) when the DEF already places the pins, as
  any post-IO-placement DEF from LibreLane's `OpenROAD.IOPlacement` does.
  The stage now omits `set_io_pin_constraint`/`place_pins` when the DEF's
  `PINS` section places (`PLACED`/`FIXED`/`COVER`) **every** top-level port
  bit of the netlist. Every other request, including a DEF with only some
  ports placed, gets the byte-identical script it got before.
  `io.pin_constraints` on such a DEF is now a request error naming
  `io.pin_constraints` and `floorplan.def_path`, because those constraints
  could not take effect. No request or response field was added.

- **`klt place-and-route` resolves a relative `floorplan.def_path` against the request file's own directory** (#8295, 2026-11-30).
  The `def` floorplan method handed the path to OpenROAD verbatim, so it
  resolved against the process working directory instead of the request's
  own directory, unlike `netlist`: a request failed with `ORD-0003` when
  invoked from any other directory, and a same-named DEF in that directory
  was read silently instead of the requested one. An absolute `def_path`
  and every other floorplan method are unchanged.

- **`klt lvs` gate-level power-pin derivation skips a library cell that
  declares zero pins** (#8297, 2026-11-30): a `gate-level-verilog` reference
  whose library declares an instantiated cell with an empty pin list used to
  contribute an empty set to the every-instantiated-master intersection,
  emptying the power/ground universe and reporting
  `power_connectivity.status: "unchecked"` for the whole design — so
  *declaring* the cell switched the power check off while *not* declaring it
  left it on. Such a master is now treated as no evidence and skipped under
  both the single-library and the per-library rule: it is absent from
  `power_pins_derivation.masters`, `libraries[]` and `master_count`, and the
  derivation equals what it would have been had the reference not instantiated
  it. When every instantiated cell declares zero pins the universe stays empty
  and the status stays `unchecked`, with a `reason` that now names the skip
  instead of claiming the reference instantiates no library cell.

- **`klt lvs --engine netgen` compares `layout.form: "subckt-call"` against
  gate-level Verilog with cell SPICE libraries, and `--check` verifies library
  digests** (#8306). When `layout.form: "subckt-call"` and `reference.form:
  "gate-level-verilog"` run on `engine: "netgen"` without a requested
  KLayout-side transform (flattening, combining, stack normalisation), Netgen
  receives the original layout SPICE, the resolved cell SPICE/CDL libraries in
  declared order, and the reference Verilog directly, matching LibreLane's
  `netgen.lvs/001-success-top-level-pins` AES case (`match`, exit 0) and
  catching a grounded-buffer fault (`mismatch`, exit 3, 1 `net.unmatched`).
  `provenance.pin_order_sources` now records each read library's `sha256`, and,
  for a library that `.include`s other files (which Netgen follows), an
  `includes` closure of `{path, sha256}` records found by Netgen's own rules
  (first token after the directive, relative to the including file, so a
  trailing `$`/`;` comment, quoting, `+` continuation, a set `PDK_ROOT` or a
  missing sibling never hides a readable file). `klt lvs --check` verifies
  both (`drifted` naming the changed library or included file, `unverifiable`
  when missing, `match` when restored); an include it could not pin (a `$VAR`
  target, or one missing or unreadable when the report was written) is listed
  under `skipped`. A report written before the source route existed has no
  digests, and `--check --rerun` replays it on the serialized-SPICE route that
  wrote it, so the build's own improvement is not reported as drift. On this
  route the report no longer discloses `topology.power_only_pruned` or
  `topology.reference_port_alias_joined`: Netgen compares the original files, so
  neither transform reached it, and a power-only filler present on the layout
  alone is reported by Netgen itself.

- **`klt lvs` accepts `layout.form: "subckt-call"`** (#8306, 2026-11-30). A
  pre-extracted simulation-form layout netlist (Magic's, for one) is converted
  with the reference-side converter instead of refused; omitting the field keeps
  the refusal. The conversion is echoed as `layout_conversion` and replayed by
  `--check --rerun`, and sky130's `sky130_fd_pr__pfet_01v8_hvt` is now a
  curated MOS model. The pinned AES case converts fully but still reports a
  mismatch because the planar gate-level reference has pin-only cell stubs; see
  `docs/cli/lvs.md`.

- **`klt drc` (curated engine) reports each slow rule on stderr** (#8307,
  2026-11-30, no JSON change — `schema_version` unchanged): the default
  curated deck checks every rule against the whole layout flattened per top
  cell, so on a ~100 k-placement macro it neither finished in 51 minutes nor
  printed anything — indistinguishable from a hang. A rule that took 5 s or
  more now prints one line to stderr as it finishes, `drc: rule <id> took
  <n>s`, so a long run shows progress and a run that stalls is narrowed by
  elimination (the last line plus the deck's fixed rule order). stdout and
  the JSON report are untouched — elapsed times are not reproducible, and a
  committed report must still replay to `match` under `--check --rerun` — so
  a run with no slow rule is byte-identical to before. The line is progress,
  not a warning, and prints live under `--format json` rather than being
  deferred. `docs/cli/drc.md` gains a "Large layouts" note with the measured
  `librelane-ci-designs` rows (53 k top-level placements: 143 s; 105 k:
  unfinished at 51 min, while `--engine klayout` with the PDK deck took
  282 s) and the guidance to prefer `--engine klayout` above roughly 50 k
  top-level placements; `--tile` does not address size.

- **`klt place-and-route --backend batch` now refuses a floorplan DEF outside the request directory** (#8311, 2026-11-30). `floorplan.def_path` is a declared input, so an outside-tree DEF fails before upload with `batch_input_outside_tree` instead of failing on the fleet.

- **`klt sim` gains `options.waveform_vectors`, exporting a subset as the
  waveform without shrinking what measurements read** (issue #8317,
  2026-11-30, additive — `klt sim` `schema_version` unchanged): under
  `save_mode: "netlist"` the `.meas` coverage and the waveform export were one
  saved set, so a deck with many measurement-only vectors wrote a rawfile over
  `options.waveform_max_bytes` and lost its whole waveform. The new list
  becomes the operands of the ngspice `write`, so `waveform.raw` /
  `waveform.raw.json` carry only those vectors plus the scale and the cap is
  judged on that subset, while `save all` / `save_vectors` / the netlist's
  `.save` cards still decide residency and every measurement (including the
  rawfile-reading forms, which write their own rawfiles) is unchanged. Needs
  `options.waveforms` and the ngspice engine. An unknown name yields a
  `waveform_vectors_missing` warning and no waveform; each corner echoes the
  applied `waveform_vectors`, and an off-host corner without that echo gets a
  `waveform_vectors_unsupported_worker` warning. The `waveform_too_large` hint
  now names `options.waveform_vectors` and offers `options.save_vectors` only
  where it is usable (not under `save_mode: "netlist"`). A stale
  `waveform.raw` left in a reused corner directory is now removed before the
  engine runs, so it can never be reported as the new run's waveform. See
  `docs/cli/sim.md`, "Exporting a subset: `options.waveform_vectors`".

- **`klt place-and-route --backend batch` now runs requests that name in-tree inputs by absolute path** (#8318). An absolute `netlist`, macro `lef`/`gds` or `floorplan.def_path` inside the request directory is staged in each job's request as its archive-relative name. The worker resolves it in its extracted tree instead of failing on a submit-host path, such as OpenROAD `ORD-0003` for the DEF. This applies to both the single job and the per-corner jobs. The request file is left unchanged, and an input outside the request directory is still refused with `batch_input_outside_tree`.

- **`klt lvs` checks abstracted standard cells' n-well body pins**
  (issue #8319, 2026-11-30, additive — `klt lvs` `schema_version`
  unchanged): with `layout.abstract_cell_lef`, `power_connectivity` used to
  set every well/substrate-layer LEF pin aside (`excluded_pins`, #4363), so
  an `expected_nets` naming sky130 `VPB` or gf180mcu `VNW` landed in
  `unchecked_expected_pins`. `klt extract --abstract-cells
  --abstract-cell-lef` now probes an n-well-layer `PORT` box on the
  restored well conductor only (never the metal fallback that picked up
  whatever crossed the box centre), and marks the netlist header; `klt lvs`
  then checks those pins like metal power pins — a cut well tie or a well
  tied to another net is a `mismatch` naming the pin and net — and reports
  the new `power_connectivity.well_pin_method`
  (`{"method": "abstract-well-conductor", "pins": [...]}`, else `null`). A
  pre-extracted netlist without the header comment keeps the #4363
  disclosure, with a re-extract `reason`. Substrate-layer pins (`VNB`,
  `VPW`) stay excluded: they bind to the synthesized substrate global.
  The header comment is per master and pin
  (`* klt: … bound to the restored well conductor: <MASTER> <PIN>`) and is
  written only for pins that landed on the `nwell` conductor through a LEF
  n-well box or a `well_label` text — a pin resolved from a metal label
  (cross-layer fallback) is never marked, nor is another master next to a
  marked one. `abstracted_cells[]` gains `nwell_body_pins` when non-empty.

- **`klt lvs` checks abstracted standard cells' substrate body pins from a
  flat bulk-net analysis** (issue #8325, additive — `schema_version`
  unchanged): after #8319/#8326 a substrate-layer LEF pin (sky130 `VNB`,
  gf180mcu `VPW`) named in `power_connectivity.expected_nets` still landed in
  `excluded_pins` and `unchecked_expected_pins`, because abstract-cell
  extraction binds it to the deck's synthesized substrate global, which
  reads the same whether the substrate is tied, untied or miswired. When the
  layout is a GDS `klt lvs` extracts itself, a second, flat extraction of the
  same file (no abstraction) now reads the NMOS devices' bulk nets and
  answers the pin at pin-name level, graded only on the devices inside a
  placed instance of a cell whose LEF declares it (never the whole layout, so
  another master's or DNWELL island's bodies neither blame nor vouch for the
  pin): tied -> `match`; no substrate tap ->
  `mismatch` naming the pin and `vsubs`; taps on the wrong rail ->
  `mismatch` naming the pin and the net reached; one of two taps cut ->
  still `match`. The new `power_connectivity.substrate_pin_method`
  (`{"method": "flat-device-bulk", "pins": [...]}`, else `null`) names the
  method; `well_pin_method` is unchanged. The flat run happens only when a
  substrate-layer pin is named in `expected_nets` (3.4–4.2 s on a ~6,200-device
  GF180 block). A pre-extracted `layout.netlist`, a failed flat extraction,
  a layout with no NMOS and a pin with no NMOS inside its declaring cells stay
  indeterminate: the pin is kept in `excluded_pins` with a `reason` naming the
  cause, and a pin only an unplaced LEF macro declares stays in
  `unchecked_expected_pins`. A body on the deck's synthesized substrate
  identity (`vsubs`, `vsubs_iso<n>`) never matches a declared rail, even one
  named `VSUBS`; a block whose only checkable pins are body pins keeps the
  resolved `expected_nets` and its unobserved declarations.

- **`klt sta` `sdf_time_unit` and `klt place-and-route`
  `post_route_sdf_time_unit` deliver the SDF in an explicit time unit**
  (issue #8332, 2026-11-30, additive — `schema_version` unchanged on both
  verbs): OpenSTA's `write_sdf` always writes the Liberty `time_unit`
  (`set_cmd_units -time` does not change it), so on a ps-Liberty PDK with ns
  Verilog models — public ASAP7 — `klt functional-verification` refused both
  producers' own export (#7983). The new optional field (`"1ps"`, `"1ns"` or
  `"1us"`, only with `sdf: true` / `post_route_sdf: true`) rewrites the
  written file exactly: the `TIMESCALE` header and every delay and
  timing-check value move by a power of ten as decimal strings, nothing
  else changes, and an unsupported time-bearing construct is an error that
  delivers no file. The report adds `sdf.time_unit`/`converted_from`
  (`klt sta`) or `spef_sta.sdf_time_unit`/`sdf_converted_from`/
  `sdf_content_hash` (`klt place-and-route`), hashing the delivered bytes.
  Omitted, both producers' SDF and JSON are unchanged. Measured on a routed
  ASAP7 pair, a timed Icarus bench sees 0.080 ns / 0.790 ns (0.02 / 0.2 pF)
  with the converted file. See `docs/cli/sta.md`, "Explicit SDF time unit".

- **`klt components` documents a Kelvin-tap (force vs. sense) verification
  recipe** (#8335): a Kelvin resistor's force and sense taps are separate
  Metal1 islands on one poly head, which the gf180mcu deck extracts as one
  end net by design, so `klt lvs` cannot see a force–sense metal strap. The
  new "Kelvin-tap verification (force vs. sense)" section in
  `docs/cli/components.md` gives two copy-pasteable gf180mcu stacks —
  metal-only (Metal1/Metal2/Via1: four taps must land in four components)
  and head-joined (plus `head` = Poly2 minus `RES_MK`, joined by Contact:
  each sense must share a component with its own force) — the strap negative
  control, the misplaced-sense-pad case, and the probe's blind spots (no
  contact-level bridge detection; no four-terminal device compare).
  `docs/cli/extract.md`'s "Drawn resistors" links to it. No CLI, JSON schema
  or deck change; `tests/test_components_kelvin_recipe.py` runs the
  documented commands verbatim so the recipe cannot drift.

- **`klt lef-abstract` merges same-named socket pins into one `PIN`**
  (#8336, 2026-11-30): a socket that declares one pin name at several
  positions (a net tied at two edges) now writes a single `PIN <name>` with
  one `PORT` per entry, each with its own `LAYER` and `RECT`s, in socket order,
  instead of duplicate `PIN` blocks that failed the self-check (`duplicate_pin`,
  exit 3). Same-named entries whose `DIRECTION` or `USE` differ are an
  application error (exit 1) and no file is written. `unroutable_pins[]` now
  reports each entry's own declared layer when a name repeats. The JSON report
  keeps one `pins[]` entry per socket entry, so `pin_count` can exceed the
  number of LEF `PIN` blocks; `schema_version` unchanged.

- **`klt extract` gives a flavoured NMOS inside an isolation island that
  island's body net** (#8337, `klt extract` `schema_version` unchanged): a
  gf180mcu `Dualgate` 6 V NMOS inside a `DNWELL`
  island used to report its body as the deck-wide `vsubs`, while its own P+
  tie resolved to the island net. It now takes the island net,
  `vsubs_iso<n>` or the tie's label, as a default-class NMOS already did, so
  `klt lvs` can match a reference that gives the device its own body
  terminal. Layouts with no flavoured NMOS inside an island extract
  unchanged.

- **`klt drc --engine klayout`: coverage assertions on a narrowed GF180 selection
  require measured deck starts** (#8338). With `--deck-var decks=all,-<tag>`, a
  matching `--expect-rule-categories[-file]` assertion now counts as satisfied
  only when the omitted decks are known and every selected deck started. The
  run then reports `clean_partial`, and `coverage_assertion.omitted_decks` names
  the excluded decks. An unmeasured or partly started selection records
  `satisfied: false` with `unsatisfied_reason: "unmeasured_deck_selection"` and
  stays `coverage_unknown`. A count or set mismatch still fails with exit 1.
  The docs require a fault-fixture control run on the same selection.

- **`klt sim` warns when a gate-level XSPICE deck shares the solver with
  analog elements** (issue #8340, 2026-11-30, additive — `klt sim`
  `schema_version` unchanged): an ngspice run declaring
  `netlist_source: "gate-level"` whose deck has a `d_genlut`/`d_dff`
  model in scope beside an analog element gets one non-fatal top-level
  `diagnostics[]` entry, `code: "gate_level_mixed_signal_caveat"`. It cites
  a single reporter's unreproduced observation of a lost transition (cause
  unconfirmed). Grades, `status` and exit codes are unchanged, and the
  ngspice pin is untouched. `SUPPORTED_NETLIST_SOURCES` moved to
  `klayout_tools.sim_netlist_source` and is still importable from
  `klayout_tools.sim`.

- **`klt sim --backend batch` now honours `max_workers`, and the pool can be
  capped by memory** (#8348, 2026-11-30). `options.max_workers` and
  `--max-workers` used to be dropped before the batch job was staged, so the
  worker always ran `--max-workers "$EDA_PHYSICAL_CORES"`. They now reach the
  staged request on the one-job, sharded, `--submit-only` and `--batch-set`
  member paths (CLI value wins). Deck-list requests are unchanged. The new
  `options.mem_per_worker_mb` lowers the `local-parallel` pool to what fits
  the running host's `/proc/meminfo` less 2 GiB, with one stderr notice.
  Corner reports gain `environment.max_workers` (plus `mem_per_worker_mb` /
  `memory_cap` when the option is set).

- **gf180mcu: 6.0 V-area high-sheet-rho poly resistors extract as `ppolyf_u_<n>k_6p0`** (#8351, 2026-11-30).
  JSON-visible change for layouts that draw a `Resistor`-marked poly resistor
  inside Dualgate (55/0), such as the 5/6 V PCell. `klt extract`/`klt lvs`
  device classes now report `ppolyf_u_1k_6p0`/`_2k_6p0`/`_3k_6p0` (chosen by
  `poly_res`) where they previously reported the base `ppolyf_u_<n>k`, matching
  the foundry runset. Bodies outside Dualgate are unchanged. The
  `subckt-call` reference converter now accepts the three `_6p0` names without
  a `device_map`. A 6 V reference against a 3.3 V layout, or the reverse, is now
  a class mismatch instead of matching through an alias. DNWELL variants are
  tracked in #8355.

- **gf180mcu extraction now reports drawn Metal4 resistors as `rm4`**
  (#8354, 2026-11-30). A Metal4 (46/0) strip under `metal4_res` (110/14)
  used to be treated as plain metal: `klt extract` reported no device and a
  single shorted net. It now appears in `devices`/`device_counts` (and in
  `device_classes`) as `rm4` at 0.09 Ω/□. A `subckt-call` LVS reference
  using `rm4` now matches without a `device_map`, and `--pdk` binds it to
  `.subckt rm4`. Who is affected: 5LM and 6LM gf180mcu layouts that use
  `metal4_res`. They gain one `rm4` device and one extra net per marked strip.
  The curated deck models the 5LM stack, so a 4LM layout's marked Metal4
  is also reported as `rm4`, where the foundry runset reports `tm*`. See
  `docs/cli/extract.md`.

- **gf180mcu: high-sheet-rho poly resistors inside DNWELL extract as `ppolyf_u_<n>k[_6p0]_dw`** (#8355, 2026-12-02).
  JSON-visible change to `klt extract` `devices[]`/`device_counts` and `klt lvs`
  for layouts with a `Resistor`-marked poly resistor near DNWELL (12/0). A body
  fully inside DNWELL used to produce no device at all. It now extracts as
  `ppolyf_u_1k_dw`/`_2k_dw`/`_3k_dw`, or `ppolyf_u_<n>k_6p0_dw` inside Dualgate,
  selected by `poly_res` as the foundry runset does with
  `consider_dn_dw_features=true`. SAB is not required inside DNWELL. Its
  third terminal `w` is the DNWELL net, which a contacted N+ tap (Comp and
  Nplus inside DNWELL, outside LVPWELL and RES_MK, and not touching Poly2)
  names; it is no longer the substrate. The well and tap are only set up when
  a `_dw` body exists, so layouts without one keep their nets. A body that crosses the DNWELL edge used to extract as a shorter
  substrate resistor (750 or 500 ohm for a 1,000 ohm body). It now extracts no
  resistor, like the runset, and the existing unclaimed-marker warning
  reports it. A well beside the body or touching its edge leaves the
  substrate resistor unchanged. The `subckt-call` reference converter accepts
  the six `_dw` names without a `device_map` and computes R from `r_length` and
  `r_width`. `sm141064.ngspice` has no model for them, so simulation netlists
  do not bind them.

- **`klt sim` says whether a `SIGKILL` was a memory kill, on stated evidence**
  (#8357, additive -- `schema_version` unchanged). `engine_killed` used to
  name three equally weighted causes for any signal; it now names the pool
  width and host memory (`MemAvailable` of `MemTotal`) on every kill, and on
  `SIGKILL` the corner gains `memory_kill`: `kernel_oom_counter` when the
  host's own cgroup `oom_kill` counter rose during the run, both samples from
  the same counter file (reported), else
  `declared_footprint_exceeds_host` when `workers x options.mem_per_worker_mb`
  exceeds the host's available memory (inferred, labelled probable). A kill
  matching neither keeps today's message and carries no field; any other
  signal is never a memory kill; neither basis names a victim unit or an RSS.

- **`klt sim --cancel` on a queued, never-launched batch job keeps its refusal
  and says the fleet side must cancel it** (#8359, additive —
  `schema_version` unchanged): a job the fleet accepted but had not yet
  provisioned (`--job-status` reads `state: "pending"`) is refused by the
  fleet's cancel verb with `batch_cancel_nothing_to_cancel`, because that verb
  short-circuits before the `status.json` write that would keep the fleet's
  `reconcile` from launching the job later. The refusal adds `error.hint` only
  if `status.json` explicitly reports `pending`, or if S3 confirms that
  `status.json` is missing and `job.json` exists. Other states and inconclusive
  reads keep the plain refusal. Both forms have the same `error.code` and
  exit code. The `--batch-set` `not_launched`
  messages no longer advise cancelling the job: they name `klt sim --job-status
  <id>` and the attach forms (`--attach <id>`, or `--attach <batch-shards.json>`
  for a sharded run). `docs/cli/sim.md` and `docs/json-contract.md` record the
  limitation and the field. Marking a queued job terminal is a fleet-side
  change (2AMLogic/2am `cmd_cancel`) and is not part of this change.

- **`klt drc --backend batch`**: one layout's DRC can run on the batch runner through the same S3 job contract as `klt extract --backend batch` (default `$KLT_DRC_BACKEND`, else `local`, which is unchanged). The run's request is forwarded field for field from a git-tracked input tree; `--expect-deck-hash` is asserted on the runner; host-path fields (`pdk_root`, `klayout_binary`, `keep_deck_artifacts`) are refused before any upload; `--wait-for-capacity` / `batch.capacity_wait_s` waits through capacity refusals as `klt sim` does; the report gains `environment.remote`, and every batch failure is exit 1 with no local fallback (#8360).

- **`klt gen res_array` draws gf180mcu `rm4` resistors with `metal_level=4` on
  the 5LM variants** (#8363, 2026-12-02, no new parameter, `klt gen`
  `schema_version` unchanged). `metal_level=4` used to fail with "not a
  recognised metal-resistor level" on gf180mcu. On `gf180mcuC` (9K) and
  `gf180mcuD` (11K) it now draws a Metal4 (46/0) body under `metal4_res`
  (110/14) with fixed 0.26 µm Via4 cuts to Metal5 (81/0) landings, which
  `klt extract` reads back as `rm4` at 0.09 Ω/□ (0.36 Ω for a 4 × 1 µm body).
  The Metal5 landings are drawn at least 0.75 µm on both sides (native `MT.1`
  and `MT.4`, which the curated deck cannot check) and spaced at least 0.46 µm
  apart (`MT.2a`), widening a smaller `spacing_um` and its row pitch with a
  `drc_hints.notes` entry. Every landing edge sits on the 0.005 µm
  manufacturing grid. Column spacing rounds up to that grid. An off-grid
  body length or width raises an error before writing GDS, as does a length
  below 0.46 µm, because the two landings of one resistor are exactly
  `length_um` apart. Who is affected: `res_array` requests with
  `metal_level=4` on `gf180mcuA` (3LM) or `gf180mcuB` (4LM) now fail with a
  message naming the variant and the 5LM requirement, before any output file
  is written (on 4LM the same Metal4 strip extracts as `tm11k`: 0.24 Ω against
  0.54 Ω as `rm4` for one six-square strip). Level 5 on gf180mcu, and levels 0
  to 3 on every variant, keep their geometry and ports. One text change:
  `drc_hints.notes` entry for a widened `spacing_um` now names both families'
  rules ("sky130 met5.space.1, gf180mcu MT.2a"). See `docs/cli/gen.md`.

- **`klt extract`'s n-well binding marker docstring states the real rule**
  (issue #8369, 2026-12-02): the `NWELL_BODY_BINDING_MARKER` comment in
  `extract_abstract.py` said a header line is written only for a pin whose
  every access point was a LEF n-well box, and that a pin resolved from an
  in-cell label "gets no line" — but the #8319 code (and
  `docs/cli/extract.md`) marks a `well_label` text point too, whenever every
  instance's winning probe hit the restored `nwell` conductor; a
  `well_label` point that missed the well and reached metal only through the
  cross-layer fallback was already unbound and unmarked (the suspected false
  checked match was refuted by measurement). The docstring now says exactly
  that, and a parameterized regression test pins it: a `64/5` `VPB` text
  parked off the well over parent met1 named `DECOY` or `VPWR` emits no
  marker, keeps `VPB` out of `nwell_body_pins`, and leaves it in `klt lvs`'s
  `unchecked_expected_pins` with `well_pin_method` `null`. Docs and tests
  only; no behaviour change.

- **`klt socket-check` matches a pin on an optional per-pin `label`** (#8370).
  `pins[].name` stays the published interface name -- what `klt lef-abstract`
  writes as `PIN <name>` and what every diagnostic reports -- while a new
  optional `pins[].label` names the physical text drawn in the layout, for a
  block whose internal labels are not its integrator-facing contract. The
  `pins` check and the `power_ports` facts (one shared matcher) look up
  `label` when given, else `name` as before; several pins may share one
  label, each told apart by its own position and layer. A violation's
  `expected` block gains a `label` entry only when one is declared, so a
  descriptor without `label` reports exactly what it always did. The
  schema (`klt.socket/1`, unchanged) accepts `label`; the CLI rejects a
  non-string or empty one.

- **`klt sim` deck lists now honour `options.mem_per_worker_mb`** (#8373,
  2026-12-01). The option reached the corner path only (#8348); a deck-list
  request accepted it and silently ran its `local-parallel` pool from cores
  alone, and an invalid value was not refused. The deck path now resolves its
  pool through the same cap (`min(requested_or_default, memory cap)`, floored
  at one), deck reports gain the same `environment.mem_per_worker_mb` /
  `memory_cap` fields, and a `remote`/`batch` deck job forwards the option in
  its worker request so the job instance applies it to its own memory. An
  invalid value is an application error before any upload or launch. Unset,
  nothing changes. A batch deck report no longer carries the
  `batch_max_workers_mismatch` warning when the worker's own memory cap set
  the pool.

- **`klt sim --resume` re-reports a finished sharded `batch` run instead of
  re-submitting it** (issue #8379, 2026-11-30, behavior fix — `klt sim`
  `schema_version` unchanged, no JSON field added): a sharded run that finishes
  with no unrun unit now writes `<artifacts-dir>/batch-complete.json` (fingerprint,
  per-unit id/sample/seed digest, final corner reports) before removing its shard
  map. A later `--resume` with the same `-o` (including every member of a
  `--batch-set --resume` pass) rebuilds the report locally with nothing
  submitted and no remote read; a record for another request, another Monte
  Carlo seed, or a changed resolved netlist (including a transitive
  `.include`) is refused with `resume_fingerprint_mismatch`, as is one whose
  netlist or `.include` closure cannot be resolved or fully hashed now (an
  include only the executing host holds, recorded with `sha256: null`, is
  never reused on an identity that cannot see an edit to it); a run without
  `--resume` discards it before dispatching.

- `klt functional-verification` with `options.sdf.scope` set to a DUT instance under a bench `hdl_toplevel` now reads the bit-selected top-level input ports for the SDF-text `INTERCONNECT` passes (`zero_delay_bus_port_source_interconnect`, `zero_delay_physical_only_interconnect`, the #1619 split and the #5769 refusal attribution) from the scoped module -- the SDF's root -- instead of from the bench. A bit-selected DUT input the bench ties off to a constant is therefore pre-dropped at zero delay like an exposed one, instead of failing the run with `Could not find intermodpath!`; a non-zero entry from the same source still fails as before. Without a scope, or with one that cannot be resolved, the port set is unchanged, and the generated wrapper still declares the bench's own ports (#8380).

- **`klt drc --engine klayout`: the `klayout -v` version probe's 15 s wall-clock budget is configurable through `$KLT_KLAYOUT_PROBE_TIMEOUT_S`, and a timeout error now says whether the host stalled or the installation broke** (#8383, 2026-12-01). On a loaded shared host the probe was refused with `did not complete within 15.0s. Check the installation.` even though the binary was fine (0.18 s of CPU over ~10 s of wall clock under a load average around 90 on 16 vCPUs), with no way to raise the budget and no way to tell a scheduling stall from a broken install. Set `KLT_KLAYOUT_PROBE_TIMEOUT_S` to a finite number of seconds `> 0` and `<= 600` (unset or empty keeps the 15 s default); both the strict `--min-klayout-version` probe and the soft probe that runs without one honor it, as does `--list-rule-categories`. The timeout error keeps its `cannot verify the minimum KLayout version (...)` prefix and `did not complete within` wording, and now names the budget used, the host's 1-minute load average and logical CPU count where the platform reports them, and the variable to raise. An invalid value (`abc`, `0`, negative, `nan`/`inf`, above `600`) is never ignored: with a minimum declared it is an exit-1 error naming the variable, the accepted range and the value, raised before KLayout starts; without one the run proceeds on the default budget with a `klt: warning:` line (deferred under `--format json`). `--allow-deck-errors`/`--allow-missing-host-tools` still never bypass the strict probe. No `schema_version` change: the JSON envelope is unchanged, only `error.message` text.

- **`klt drc` docs: false `m3.4` on clean sky130A geometry with KLayout 0.30.10
  is a fixed engine regression** (#8394, 2026-12-01): the native sky130A
  deck's `m3.enclosing(via2, 0.065, euclidian)` reports four markers on a
  clean LibreLane inverter with the standalone 0.30.10 application and none on
  0.30.11 or 0.30.12 (flat and deep), while `m3.merged` is clean on every
  build; each false marker sits on a raw metal3 polygon edge internal to the
  merged layer. `docs/cli/drc.md` records the per-build table with binary
  SHA-256s, the marker geometry, the fault control (a real 50 nm enclosure is
  flagged and 100 nm accepted on all three builds), the upstream disposition
  (KLayout #2416/#2423, both fixed in 0.30.11) and the existing guard,
  `--min-klayout-version 0.30.12`. Docs only; no klt behaviour, flag or
  default changes.

- **`klt sim --resume`/`--attach` no longer reuse partial results after a
  transitive `.include` edit** (issue #8395, 2026-11-30, `klt sim`
  `schema_version` unchanged, no field added or removed): the shared resume
  fingerprint hashed only the top deck, so changing a second-level include
  left a partial `checkpoint.json` or a blocking shard map valid and fed the
  old samples into the report (a fresh run failing with exit 3 resumed to a
  pass). The fingerprint now keys the resolved include closure: included
  file bytes (on the local backends a `models.pdk_root` / `$PDK_ROOT`
  include is expanded as the deck writer does and its file and transitive
  closure hashed, so editing or deleting it invalidates the key; off-host its
  bytes cannot be verified, so an unverified target never matches a saved
  checkpoint or shard map), and an unresolvable closure as never matching
  anything, itself included. The closure is walked
  with local semantics, so the off-host staging refusals (more than 64
  include files or 32 MiB, an absolute `.lib` outside `$PDK_ROOT`) do not
  stop it and a nested edit is still seen on such decks. Decks without includes keep
  their fingerprint. Checkpoints and shard maps written earlier for decks
  with includes no longer match: the checkpoint is ignored and the shard map
  is refused with `resume_fingerprint_mismatch`.

- **`klt sim --attach <job_id>` and implicit `--resume` no longer return a
  stale pass after a transitive `.include` edit** (issue #8400, 2026-12-02,
  `klt sim` `schema_version` unchanged; adds the receipt's `netlist_closure`,
  `environment.netlist_closure_scope`, and `environment.remote`'s
  `runner_netlist_closure` / `netlist_closure_verified_by`): the single-job
  submit receipt identified a job by its request digest and top-deck digest
  only, so editing only a nested include between `--submit-only` and
  `--attach` collected the job that ran the *submitted* bytes and presented
  them against the *edited* closure (a divider that now failed read as a
  pass, with the edited include's digest beside the old measurements). Both
  unsharded corner-job receipts (the blocking submit's and `--submit-only`'s)
  now record the shared closure key (#8395): an `--attach` whose matching
  receipt carries a different key is refused with `resume_fingerprint_mismatch`
  before any poll, collection or launch, and a `--resume` whose receipt does
  submits afresh and grades the edited deck. Receipts written earlier have no
  key and verify nothing; there the runner's own report decides -- when it
  carries include digests that conflict with the staged inputs the run fails
  with `batch_netlist_digest_mismatch` after one collection, and a legacy
  runner is checked against its top deck as before. A report whose closure is
  only the collecting client's scan says so with
  `netlist_closure_scope: "client-at-collection"`; a fresh single-job submission, a
  matching receipt or a matching runner report yields `"staged"`. A fresh
  sharded, local or SSH run omits the scope for its pre-dispatch scan.

- Fixed scoped SDF annotation of internal bus connections with Icarus. The zero-delay drop now uses the annotated DUT's nets and instance pins even when the bench reuses those names. (#8405)

- **`klt sim` removes each `crossings_<k>.raw` once its edge list is
  extracted** (issue #8412, 2026-12-01, `klt sim` `schema_version`
  unchanged, no field added or removed): under `options.keep_artifacts:
  true` every corner kept one whole-waveform ASCII sidecar per
  `measurements[].crossings` entry (~15 MB each on a multi-corner batch
  run) although the report already carries the reduced `crossings` series
  and nothing reads the sidecar afterwards, so a record-keeping caller
  paid for the dumps or lost the provenance artifacts. The sidecar is now
  deleted right after a successful extraction, whatever `keep_artifacts`
  is, so a kept corner carries its deck, log and waveform but no
  measurement intermediate; a sidecar whose extraction failed (unresolved
  signal, malformed or empty file) is left in place as the evidence
  behind its `measurement` diagnostic, and a failed unlink (read-only
  directory) is ignored rather than failing the measurement. The other
  sidecar-backed measurement forms (`energy`, `stress`, `cycle_mean`, ...)
  are unchanged. See `docs/cli/sim.md`, "What `klt sim` generates, and why
  it works off-host".

- **`klt signoff --attest`: a command check that audits the committed baseline can take the
  candidate envelope** (#8413). A `command` in an attestation inventory (item 9 `cold_start`,
  item 10 `checks[]`, item 1 `derived[].check`, item 8 `envelope_checks`; item 2 refuses it)
  may declare `"takes_candidate": true` (boolean, default `false`; anything else is refused,
  exit `1`). `--attest` then mints in two passes: the unflagged commands run first and the
  envelope they produce -- with each flagged check standing in as passed -- is the
  **candidate**, written to a run-scoped scratch file outside the repository whose absolute
  path each flagged command reads as `$KLT_ATTEST_CANDIDATE`. The flagged commands run
  once each and gate exactly as before; the envelope is then re-assembled, re-measuring
  every inventoried file, the input binding and the pins *after* they ran, and compared byte
  for byte with the candidate. A flagged command that passed while its own run moved the
  envelope it audited is re-emitted with `exit_status: 0`, `passed: false` and the new
  `error` value `"candidate_mismatch"`, so `status` is `fail` (exit `3`, nothing written).
  A pass is only ever minted when the audit saw exactly the envelope that gets written,
  which gives re-attesting after an inventoried file changed a supported order of
  operations instead of a hand-predicted envelope. The flag is echoed on the emitted
  `attestation.checks[]` entry as `"takes_candidate": true` (part of `--check` drift, and
  taken from the current inventory on a carried `local_only` check); an unflagged command
  never sees the variable; the scratch file is removed on success, failure and timeout and
  its path never enters the envelope. Execution order moves (flagged commands run after
  every unflagged one); declaration order inside the envelope does not. Additive, no
  `schema_version` bump: an inventory without the flag mints the bytes it always did.

- **`klt lvs --check` now catches an edit inside a pre-extracted layout netlist's `.include`d files** (#8424). A `layout.netlist` report records `environment.layout_netlist_closure`, the resolved include closure with one SHA-256 per file. `--check` re-hashes each include and names any that moved. Before this, `environment.layout_sha256` pinned only the top-level file, so a leaf edit that flipped the verdict still checked `match`. A closure the shared resolver cannot record, for example one past its 64-file / 32 MiB limit, is disclosed as `environment.layout_netlist_closure_error` and listed under `--check`'s `skipped`. It never changes the compare. `layout_sha256`, `provenance.input.content_hash`, `layout.file` reports, and reports written before this change are unchanged. With `--layout <B>`, `--check` re-walks the includes from `<B>` (relative from it, absolute as written) instead of hashing the saved report's recorded files.

- **`klt sim` removes the `energy`, `stress`, `cycle_mean`, `settled`, `eye`
  and `step_resolution` measurement rawfiles once they are reduced** (#8425,
  2026-11-30, `schema_version` unchanged, no field added or removed). Under
  `options.keep_artifacts: true` a kept corner used to carry one
  whole-waveform ASCII rawfile per such entry, although the report already
  holds the reduced value and nothing reads the file afterwards (1.06 to
  1.98 MB per file, measured with ngspice at a 10 ps step on a 200 ns
  transient). Each is now deleted right after
  a successful reduction; a rawfile whose extraction failed (unresolved signal,
  malformed or empty file, reduction error) stays as the evidence behind its
  `measurement` diagnostic, and a failed unlink is ignored. The requested
  waveform, `sim_passes` and `complex_vectors` rawfiles, and the
  `transfer`/`snm`/`slope_band`/`noise_mechanism`/`twoport` readers are
  unchanged.

- `klt lvs` can compare the labelled boundary of abstracted GF180 pad cells with the stock runset and report the limits of that comparison (#8427).

- **`klt extract` no longer extracts a gf180mcu N-LDMOS inside `DNWELL`**
  (#8438, `klt extract` `schema_version` unchanged): `nfet_10v0_asym` is now
  derived minus `DNWELL` (12/0), as the foundry `gf180mcu.lvs` does
  (`mos_derivations.lvs`; MDN.14 forbids `MVSD` on `DNWELL`). `DNWELL` is
  subtracted from the device geometry, so a partial overlap narrows or splits
  a finger; a finger left without a gate adjacent to distinct source and drain
  recognition regions (the foundry's `nsd_ldmos`, closed by 0.37 um, so a
  stripe of 0.74 um or less across the gate) yields no device and no
  `nfet_06v0`/`nfet_03v3` fall-through. If every device under an `LDMOS_XTOR` shape is removed, the
  shape is reported in `unsupported_devices[]` (`kind: "ldmos"`). `DNWELL`
  closer than 6 um without overlapping remains a DRC finding only, and the
  device is still extracted. `pfet_10v0_asym` is unchanged.

- **`klt sim --resume` on a sharded batch run no longer leaves stale shards
  in the shard map** (#8440; `batch-shards.json` fields and `schema_version`
  unchanged). A resume re-splits the outstanding units under the new shard
  count, but the rewritten map kept every entry of the prior map: `hosts`
  said 83 while `shards[]` listed 98, the extra entries being old job ids
  whose units the new shards already covered. The map now has exactly
  `hosts` entries with disjoint units; a map written by an older client is
  repaired by the next flush, and the "submitted but never launched" notice
  counts only shards below `hosts`. `--attach --collect-partial` already
  stopped at `hosts` and never probed the tail.

- **CI runs the native-deck cross-checks instead of silently skipping them** (#8443). A new `native-extraction-cross-check` job in `.github/workflows/ci.yml` installs the `klayout` binary (the same cached apt 0.28.16 `.deb` closure `asap7-drc-deck` uses) and provisions `sky130A` and `gf180mcuD` at the pinned open_pdks commit with ciel (library lists `sky130_fd_pr` / `gf180mcu_fd_pr`, cached under a key that carries the pin and both lists), then runs `tests/test_lvs_native_extraction_cross_check.py`, `tests/test_lvs_native_extraction_cross_check_gf180mcu.py` and `tests/test_golden_deck.py` and fails if any test in them skips. Before this the `test` job had neither the binary nor a real PDK install, so all 274 tests in those three files -- every "# agrees with the native deck" verdict that pins the curated decks to the foundry runsets -- were collected and skipped on every CI leg, and a provisioning regression still read as a pass. Measured on the job's first CI run: 274 passed, 0 skipped, on KLayout 0.28.16, 306 s end to end with a cold PDK cache; the job carries a 900 s row in `.github/ci-wall-clock-budget.json`.

- **`klt sim` records `options.mem_per_worker_mb` in `REQUEST_FEATURE_MIN_RUNNER_VERSION` as `unreleased`** (#8445): the option (#8348) rode to `remote`/`batch` corner-job workers with no runner-feature registry row, so a fleet runner image that predates it accepted the staged option and ran its pool from cores alone with nothing refusing it before launch. The row is a `None` placeholder (no tag contains the feature yet) and gates nothing today; it records the release-time obligation to pin the first shipped version, add its `_RELEASED_FEATURE_DETECTORS` row and decide `_MANDATORY_RUNNER_FEATURES` membership. The `docs/cli/sim.md` table gains the matching `unreleased` row. No runtime behavior change.

- **CI runs `tests/test_drc_klayout_engine.py`'s six real-binary tests instead of skipping them everywhere** (#8451). The `asap7-drc-deck` job -- the only one with the standalone `klayout` binary -- now runs that file in its own step (`-vv -rs`, tee'd to a log) and a following step fails the job if that log reports any skip. Before, no workflow ran the file with the binary, so its `@_SKIP_NO_KLAYOUT_BINARY` tier (the only real-binary check of `klt drc --engine klayout`'s preflight/subprocess behaviour) skipped on every leg and a provisioning regression read as a pass. No product code changes.

- **`klt lvs` inline extraction no longer runs the dead-metal pass, and
  `--abstract-cells` label filtering no longer scales with instance count**
  (issue #8453, 2026-12-01, no `schema_version` change, no field added or
  removed): `klt lvs` discarded the `dead_metal` report, yet on a large
  full-chip layout that pass kept the request from finishing. It is now
  skipped for `klt lvs` only; `klt extract` still runs it with unchanged
  output. Separately, removing an abstracted cell's own labels (`klt extract
  --abstract-cells`, `klt lvs` `layout.abstract_cells`) now matches the cell
  patterns once per cell and lets KLayout's recursive iterator skip the
  matched subtrees, instead of walking every instance in Python. The
  resulting labels are unchanged.

- **`klt sim --backend batch` assesses a declared memory footprint before any
  S3 write** (#8457). With `options.mem_per_worker_mb` set, the client asks
  the fleet which instance types a launch would be admitted to request (2am's
  read-only `batch-fleet-provision.sh admission`, 2am#9011), looks each one's
  installed memory up with one `aws ec2 describe-instance-types` call, and
  compares both with `options.max_workers × mem_per_worker_mb` (one worker
  when `max_workers` is unset). A demand no admitted type holds is refused
  under `batch.job_ceiling_check: "enforce"` with
  `error.code: "batch_instance_memory_exceeded"` and warned under `"warn"`
  and `"split"`; a demand that fits only some types is warned in every mode,
  never refused. The assessment rides `environment.remote.job_ceiling` as a
  nested `instance_memory` object; a read that cannot be made records
  `assessed: false` and submits on one notice. Without the option nothing is
  asked of the fleet.

- **`klt lvs` on the curated gf180mcu deck compares Metal4 `rm4` and Metal5
  `tm11k` resistors in one run** (#8462, 2026-12-01, `klt lvs`
  `schema_version` unchanged, no field added or removed, no source change).
  A bank mixing a drawn Metal4 resistor with a top-metal one had no single
  pinned deck that read both classes: the PDK runset isolates every `tm*`
  terminal (#8371) and, before #8362, the curated deck could not read an
  `rm4` card, so the consumer withheld its `resmet_m5` and `vdaisy_v4`
  reference structures. Since #8362 the curated deck carries `rm4` beside
  the `tm*` flavour set; this change pins that on `main` with
  `tests/test_lvs_gf180mcu_rm4_tm.py`. The mixed cell, a shared net through
  a Via4 stack and the alternating Metal4 / Via4 / Metal5 chain (one minimum
  Via4 per turn) each read `status: match`; a doubled reference length, an
  `rm4` ↔ `tm11k` class swap, an open body, a deleted Via4 and a `tm11k`
  reference under the default `metal_top` each read `mismatch`.
  `docs/cli/lvs.md` now records the exact request and states the two options
  it depends on, each a measured false pass when left out:
  `options.anchor_top_level_pins: true` (without it the class swap and a
  deleted Via4 under a port read `match`) and `options.compare_parameters`
  naming `L`/`W` (resistor geometry is otherwise not compared, so a doubled
  length reads `match`). Needs a release containing #8362 (`c417cb7bf`);
  `v0.9.2` does not.

- **`klt place-and-route`: `constraints.setup_margin_ns` / `hold_margin_ns`
  drive `repair_timing`'s own `-setup_margin`/`-hold_margin`** (#8464):
  `repair_timing` ran only in `place` (setup + hold) and `cts` (`-hold`),
  each right after `estimate_parasitics -placement`, and the request had no
  way to ask it for slack margin — so a route whose in-flow `corners[]` read
  met at every corner could still fail `klt sta` on its extracted SPEF at a
  slow low-voltage corner (one gf180mcu block: `+0.97 … +1.39 ns` in-flow
  versus `−0.13 … −0.51 ns` on SPEF at `ss_125C_1v62`), and the only lever,
  a longer `clock_period_ns`, shifted every reported slack, `fmax_mhz` and
  `spef_sta` with it. Each field is independently optional, a finite number
  `>= 0` when given, and requires a clock (an unconstrained run skips
  repair). Both flags are appended to `place`'s `repair_timing` and to
  `cts`'s `repair_timing -hold`, whose setup margin protects the slack
  `place` built from hold-buffer insertion. Reported slack is unchanged:
  the corner sweep and the `post_route_spef` pass still measure true slack
  against `clock_period_ns`. The response gains an additive top-level
  `timing_repair` block (`setup_margin_ns`, `hold_margin_ns`, and
  `parasitic_basis` — `"placement"` when a constrained run reached `place`
  or later, `null` when no repair ran) so a consumer can cite, next to
  `corners[]`, what the repair was enforced against. Omitted, the generated
  Tcl is byte-identical and every number is unchanged. No `schema_version`
  bump. See `docs/cli/place-and-route.md` "Timing-repair margins".

- **The op-sanity expansion-cap regression test bounds the work, not the wall clock** (#8466):
  `test_parse_netlist_fan_out_case_returns_quickly_at_the_default_cap` no longer
  asserts an elapsed time under 2 s, which failed two unrelated PRs on the
  covered Python 3.12 CI job (2.03 s and 2.02 s) while both of its functional
  assertions passed. It now keeps the `expansion_truncated` and exact
  `expanded_instances` checks, counts `_walk_instance` visits against a
  `2 * _MAX_EXPANDED_INSTANCES` budget (20,033 observed at the default cap) and
  keeps a 10 s `time.process_time()` CPU backstop;
  `test_parse_netlist_fan_out_walk_budget_trips_when_the_cap_is_disabled` is the
  negative control proving the budget trips when the cap stops working. Both
  tests now live in `tests/test_op_sanity_fan_out.py`, split out of the
  already-oversized `tests/test_op_sanity.py` so it stays within the file-size
  ratchet. No `klt` behaviour changes; tests only.

- **`klt extract` / `klt lvs` `--progress` announce entry into the long
  GIL-holding `LayoutToNetlist.extract_netlist()` call** (issue #8469,
  2026-12-01, additive — `klt extract` `schema_version` unchanged): KLayout's
  C++ `extract_netlist()` holds the interpreter lock for its whole run, so
  the 30 s heartbeat thread cannot print during it. On the full-die
  gf180mcu layout of #8453 that silent stretch is about 11 minutes (384 s and
  408 s in the two `klt lvs --progress` logs read on PR #8460; not
  re-measured here), and the only line a caller saw beforehand was
  `device_extraction started`, emitted before ~129 s of layer preparation —
  so a slow run and a hang looked the same. The call is now its own nested
  stage, `l2n_extract_netlist`, shared by the planar and FinFET extractors
  and by `klt lvs`'s inline extraction: with `--progress` it writes
  `klt extract: l2n_extract_netlist started (129s total) -- no further output
  until it returns` on stderr immediately before the call and the ordinary
  `l2n_extract_netlist finished in Ns (…s total)` line after it, so the
  silence is distinguishable from a hang without a stack sample.
  `timing.stages` gains the `l2n_extract_netlist` key (exclusive seconds, so
  `device_extraction` shrinks by that amount on the same run and
  `sum(stages) + unattributed_seconds ≈ total_seconds` still holds); the
  default heartbeat-only mode and `--no-progress` emit no new line, and
  stdout is unchanged. Emitting a heartbeat *during* the call would need
  KLayout to release the lock and is out of scope.

- refactor(extract): split `extract_spef.py` into a standard-library-only
  `extract_spef_def.py` (SPEF identifier spelling and the DEF `NETS` scanner)
  and a grown `extract_spef_rc.py` (per-`*D_NET` node planning and
  `*CONN`/`*CAP`/`*RES` block formatting), leaving `extract_spef.py` a
  short orchestrator under the 500-line limit with no complexity-baseline
  debt. No behaviour change: emitted SPEF, DEF parse results and error
  envelopes are byte-identical, and every symbol previously importable from
  `klayout_tools.extract_spef` is still re-exported there (#8471).

- **Signoff attestation** shares a single command launch between adjacent checks with identical arguments, working directory and effective timeout. Each named check records the outcome, including failures (#8480).

- Fixed scoped SDF annotation of separately assigned output bits with Icarus. Alias detection and whole-vector rewrites now follow the annotated DUT, preserving valid delays when the bench has a same-named output. (#8482)

- **CI: a push to `main` whose commit already passed its merge group no longer
  repeats the full suite** (#8483, 2026-12-01): a new fail-closed probe
  (`scripts/ci-merge-group-coverage.sh`) asks the forge for a
  `completed`/`success` `merge_group` run of the push's own SHA; when one
  exists, every `ci.yml` job except `lint` (which keeps the live canary read,
  ruff and the ratchets) and the `tt-corpus-sample.yml` sample are skipped,
  with a `::notice::` naming the covering run. A direct push, a failed or
  still-running group run, or an API error runs everything as before. A daily
  scheduled `ci.yml` run keeps the main-scoped caches warm, and the
  wall-clock budget's baseline now reads `merge_group` runs (the
  `rolling_window.baseline_branch` budget key and `--baseline-branch` flag are
  retired). Required contexts on PRs and merge groups are unchanged.

- **`klt drc`/`klt lvs`: PDK deck paths are recorded as `$PDK_ROOT/<relative>`,
  not the host's mount point** (#8493): `klt drc --engine klayout` now writes
  `deck` and `native_deck.deck_file`, and `klt lvs --engine klayout-runset`
  `deck_file` and `provenance.runset.deck_file`, as the same
  `"$PDK_ROOT/<relative>"` token `provenance.pin_order_sources[].path` already
  used (#5812) whenever the deck sits inside the resolved PDK root -- whether
  that root came from `--pdk-root`, from `$PDK_ROOT`, or was the install the
  deck was found in -- so a committed report no longer changes with where the
  PDK is mounted. A deck outside the root, and a relative `--deck-file` echo
  (#5795), stay as before. `--check`/`--check --rerun` (and `klt signoff`'s
  runset re-hash) place the token again on the verifying host -- its
  `--pdk-root` first, then the recorded variant's install, then `$PDK_ROOT` --
  so a report verifies from a relocated PDK mount; a token no root can place
  is the existing deck-not-found diagnostic, and the deck hash check gains an
  additive `resolved` key naming the file it hashed. `klt drc --check --rerun`
  now also replays a GF180 family-script run's whole `native_deck` block when
  it loaded no 3LM macro (it used to drop the block and report six leaves of
  drift on a report that reproduced exactly). Reports written before this
  change carry absolute paths and keep verifying. Same field types, no
  `schema_version` bump. See `docs/cli/drc.md` "--check" and `docs/cli/lvs.md`
  "klayout-runset".

- **`klt sim --attach` reports a shard map under the wrong basename with its
  own `error.code`** (issue #8503, 2026-12-01, an `error.code` change on a
  single failure path — `klt sim` `schema_version` unchanged, no field
  added or removed): `--attach` routes any `*.json` argument to the
  shard-map path, but both handlers (the corner grid's and the deck list's)
  refused the file unless its basename was literally `batch-shards.json`,
  and reported that as `error.code: "resume_fingerprint_mismatch"` — the
  code `sim.md` defines as a request-digest / fingerprint mismatch — with
  a message ("expected a job id or a batch-shards.json shard map") that
  read as if the caller had passed the wrong kind of input. The refusal
  fired before the file was opened, so a caller who archived maps per
  member as `<member>.batch-shards.json` hit it on every map and was sent
  to check the request digest instead of the filename. The constraint
  itself stays (the corner path re-opens the map as
  `<dir>/batch-shards.json`), but the refusal now carries `error.code:
  "batch_shard_manifest_filename"` and a message naming the required
  basename, the offending one and the fix (copy or rename it to
  `<dir>/batch-shards.json`, or pass a job id); `docs/cli/sim.md` and
  `docs/json-contract.md` document the requirement and the new code. The
  "unreadable" branch of the same handlers keeps
  `resume_fingerprint_mismatch`.

- **`klt env-provenance check-engine FILE…` checks a committed report's
  recorded KLayout engine against the current environment** (#8511).
  `klayout-tools` declares `klayout>=0.30` — a floor, not a pin (decision
  reaffirmed, `docs/design/klayout-engine-version-pin.md`) — so a pinned
  `klayout-tools==X` resolves a different `klayout` wheel over time and a
  report's `provenance.klayout_version` is not reproducible from the klt pin
  alone. The new subcommand reads the recorded engine version from each
  `.json`/`.json.gz` report and compares it with the engine this environment
  would use: for a binary-backed report (`provenance.klayout_module_version`
  present, i.e. `klt drc --engine klayout`) the standalone application's
  recorded `-v` against the selected application (`--klayout-binary`, then
  `$KLT_KLAYOUT_BINARY`, then `PATH`), with the pip wheel compared separately
  and reported as `wheel`. Older standalone DRC reports record only the
  wheel, so the application version is reported as unrecorded. Wheel-backed
  reports are compared to the pip wheel. Exit `0` only
  when every file matches; `3` on a mismatch, an unrecorded engine version or
  an undeterminable current engine; `1` on an unreadable file or an unrunnable
  named binary. README's Install section now documents pinning the engine axis
  with `uvx --from "klayout-tools==X" --with "klayout==Y"`.

- The ERC antenna-ratio limits, gate-level verdicts, remedies and coverage
  calculations now live together in `klayout_tools.erc_antenna` (#8536).

- **`klt lvs --check`: a hashed include recorded `scope: "external"` is
  `unverifiable`, no longer `skipped`** (#8547): `environment
  .layout_netlist_closure` records an include outside the report's git
  repository with a hash but no path (a host path never lands in committed
  evidence), and `--check` used to list it under `skipped` and leave
  `status` to the checks that ran -- so a report whose request, reference,
  top netlist and mid include sat in a repository but whose leaf include sat
  outside it still answered `match` (exit 0) after that leaf was edited. The
  entry is now a `checks[]` result with `actual: null`, `match: false`,
  `status: "unverifiable"` and a `reason`, the same treatment as any other
  recorded digest whose input cannot be read on this checkout, so the report
  is `unverifiable` (exit 4) unless another check drifted it (a known edit
  keeps exit 3, with both entries visible). Consequence: such a report now
  exits 4 under plain `--check` even when untouched; re-anchor the walk with
  `--layout <netlist>`, plus `--reference <ref>` when the top-level inputs
  are outside the repository too. Includes recorded unhashed (a `$VAR` or
  `$PDK_ROOT` target) and a recorded `layout_netlist_closure_error` stay
  under `skipped` with `status` unchanged: no hash was ever recorded for
  them. `klt sim --check` is unchanged. Existing status value, no
  `schema_version` bump. See `docs/cli/lvs.md` "--check".

- **`klt sim` exits `1` when `options.fail_on_diagnostic` names a
  post-grading record** (#8552): `waveform_too_large`,
  `convergence_retry`, `waveform_vectors_missing` and
  `waveform_vectors_unsupported_worker` are attached after a corner's status
  is settled, so the option's match, which runs before grading, could never
  see them. They were nonetheless accepted as selectable codes, and a request
  listing one graded every corner exactly as if the entry were absent -- an
  accepted, inert selection that read as a binding policy. Naming any of the
  four is now an application error, raised up front like a typo'd code:
  `klt sim` fails before any corner is dispatched with
  `options.fail_on_diagnostic cannot select <code> (emitted, never
  selectable codes: ...)` on stderr and exit `1`. The same holds for the
  `--fail-on-diagnostic` flag. **Behaviour change:** a request that exited
  `0` with one of these entries listed now exits `1`. Remove the entry to
  restore the previous behaviour; the grading is identical, because the entry
  never affected it. An unknown code keeps its separate `unknown diagnostic
  code` error, and a selectable code a run does not emit stays a no-op. No
  JSON field changes. See `docs/cli/sim.md` "Failure classification".

- **`klt sim` batch shards capped by `--max-concurrent-jobs` now wait for capacity from their own launch** (#8558): `--wait-for-capacity` / `batch.capacity_wait_s` was one run-wide deadline, so once it was spent every later shard of a capped run that met a fleet-cap refusal made a single no-wait attempt and came back `lost_shard` with nothing on stderr, while the dispatch moved on. Under a cap below the shard count each shard's budget now starts when its own launch does; uncapped fan-out keeps the run-wide deadline. Every refusal that ends a shard's launch is named on stderr (`klt sim: shard <i> (<job id>): launch refused [<code>] -- <why>; shard left submitted, not launched`), and a run that leaves shards unlaunched closes its launch progress with a `K never launched` count instead of a line that reads `0 pending`. JSON fields and exit codes are unchanged; such a run still exits `4` and stays resumable with `--resume`.

- **`klt lvs --engine klayout-runset` gains an opt-in name-binding overlay
  for `layout.abstract_cells`: `options.abstract_cell_name_binding`**
  (#8560, 2026-12-02, additive — `klt lvs` `schema_version` unchanged):
  the boundary-only `abstract_cells` verdict of #8427 runs the foundry
  runset's own compare, which binds no net names, so a die-side swap of two
  labelled pad pins landing on otherwise-equivalent parent nets reported
  `match`. With `options.abstract_cell_name_binding: true`, klt generates a
  wrapper that overrides the engine's `compare`, binds every labelled parent
  net a selected instance's CDL port connects to with `same_nets!` (by parent
  circuit and net name, deduplicated across repeated and transformed
  instances; the substrate port and nets no selected instance reaches are
  never bound), and includes the foundry runset by absolute path — nothing
  is copied, patched or vendored, and the deck and its rule decks stay
  byte-identical. Measured on KLayout 0.30.12 with the pinned GF180 deck
  (`09a4f1f1a6fe1fc1`) and the `gf180mcu_fd_io__asig_5p0` IO pad: the
  equal-load VDD/VSS swap gives `mismatch` with the overlay and `match`
  without; the intact and open controls keep `match`/`mismatch` in both
  modes. `provenance.runset.comparison_mode` (`"foundry_runset"` /
  `"foundry_runset_plus_overlay"`) and
  `provenance.runset.abstract_cell_name_binding` (`bound_parent_nets`,
  `unbound_parent_nets`) record which mode produced the verdict and what it
  bound; `content_hash` keeps hashing the foundry deck itself.
  `abstract_cell_verification` adds `labelled_parent_net_swaps_detected` and
  `unlabelled_equivalent_net_swaps_detected` (always `false` because two unlabelled
  equivalent parent nets can still swap undetected). Because the runset
  silently ignores a `same_nets!` it cannot resolve, a layout label with no
  same-named reference net is a new `abstract_cell.parent_net_unbound` error
  instead (`mismatch`). The option must be `true` or `false` and requires
  `layout.abstract_cells`; a pattern matching no instance keeps the stock
  path. The default report is unchanged. `docs/cli/lvs.md` records the
  operator's exception to the unmodified-runset rule; `docs/json-contract.md`
  and `docs/schemas/lvs-response.schema.json` describe the new fields.

- refactor(trajectory): split the Markdown table and SVG plot renderers out
  of `trajectory.py` into a pure-stdlib leaf `trajectory_render.py`
  (`render_markdown_table`, `render_plot_svg`), re-exported from
  `klayout_tools.trajectory` under the same names, and break
  `_validate_record` into per-section validators so no function in the module
  exceeds cyclomatic complexity 10. No behaviour change: `__all__`, CLI flags,
  Markdown/SVG output and JSON envelopes are byte-identical. Retires
  `trajectory.py`'s file-size and complexity baseline entries and
  `tests/test_trajectory.py`'s file-size entry (#8561).

- refactor(layout_plan): move the `netlist`/`pdk`/`rows`/`abutment` request
  parsers into `layout_plan_fields.py` and the `device_groups[]` shape parsing
  and reference validation into a new `layout_plan_groups.py` leaf, leaving
  `layout_plan.py` under the 500-line limit with no file-size, complexity or
  type-baseline debt. No behaviour change: validation responses, error
  messages, exception classes and exit codes are identical, and
  `LayoutPlanError`, `LayoutPlanUsageError`, `exit_code_for`,
  `validate_layout_plan*` and `REQUEST_SCHEMA` are still imported from
  `klayout_tools.layout_plan` (#8564).

- **The first OpenROAD `invocation.json` snapshot is published atomically**
  (#8565). The launch-time record under `openroad-logs/<id>/` is written to a
  temp file and linked into place, so a concurrent reader finds it absent or
  complete, never empty. A pre-existing record is still preserved and reported
  in `retention_errors`.

- refactor(lvs): split the gate-level Verilog parser out of `verilog_netlist.py`
  into three acyclic `shared-core` leaves -- `_verilog_netlist_expr.py`
  (expressions, constants, ranges, `VerilogNetlistError` and the new
  `ParsedVerilogModule`/`ParsedVerilogInstance` `TypedDict`s),
  `_verilog_netlist_assign.py` (`assign`/concatenation/alias resolution) and
  `_verilog_netlist_parse.py` (module/header/instance parsing and the public
  `parse_gate_level_verilog`/`collect_gate_level_port_aliases`) -- leaving
  `verilog_netlist.py` the SPICE `.SUBCKT` half plus re-exports, under the
  500-line limit. `parse_gate_level_verilog` now returns
  `list[ParsedVerilogModule]`, retiring the file-size, complexity and type
  baseline entries the untyped return carried and the `cast`/`# type: ignore`
  workarounds in `verilog_pin_bind.py`, `verilog_module_names.py` and the
  consumers. No behaviour change: parsed output and SPICE are byte-identical,
  the strict parser still rejects unsupported part-select assigns while the
  SDF inventory still recovers every instance (#7831), and `klayout_tools.verilog_netlist`
  continues to export its public API and the private helpers used by repository
  callers (#8577).

- The `klt verify` action gains an opt-in `publish-release-tag` input (empty
  = off): with `render` in `verbs` it publishes `overview.png` as the asset
  of one rolling release under that tag in the calling repo, replaced in
  place on every run, with notes naming the commit, the layout path, the
  layout's SHA-256 and the DRC verdict read from `drc.json` -- so a README
  can link a stable image URL. Needs `permissions: contents: write`; skips
  with a notice on a fork's `pull_request` (#8580).

- **`klt sim --batch-set`: a frozen `set-manifest.json` row's `job_id` now
  agrees with its own `job_ids`** (issue #8585, 2026-12-02, fix, no
  `schema_version` change): a member's `job_ids` list and its scalar
  `job_id` are written in two flushed steps, so a member abandoned between
  them kept the first shard's id as its single `job_id` while `job_ids`
  already held two. `_Manifest.finalize` now derives the scalar from the final
  list on every freeze — the one id, or `null` for zero or several — matching
  the returned envelope and the rule documented in `docs/cli/sim.md`.

- **`klt gen res_array` draws one folded (serpentine) poly resistor with `params.runs`** (#8605, 2026-12-02). An even `runs` folds a long sky130 `generic`/`high`/`xhigh` poly resistor into one continuous body with both contacted heads on the same side; `length_um` is the total body length (the netlist `L`, so `klt layout-plan` needs no change), and the cell is curated-DRC clean, extracts as **one** device whose `L` equals the request (runs and gaps are counted in grid steps so the sum is exact) and matches a one-resistor schematic in `klt lvs` without `combine_devices`. Odd `runs`, `runs` combined with `num`/`dummy`/`rows`/`series`/`metal_level`, a run too short for the body width, and non-sky130 families are refused with a `GenError`; the achieved run/gap split is in `drc_hints.serpentine`. `runs: 1` (default) output is unchanged; `series: true` + `rows` stays the matched-chain route.

- **`klt characterize` forwards each cell's own netlist closure** (#8612). Every `cells[].simulation` block now carries the `klt sim` report's `environment.netlist_closure` verbatim (`netlist_closure_error` instead when that report could not resolve it; neither for a report predating #2799) -- the generated testbench first, then the cell's resolved netlist and its transitive includes -- so a batch consumer can pin each cell's tables to the exact bytes they were characterized from. Previously only `provenance.input.content_hash` was reported, which pins the first successful cell's netlist alone and stays unchanged when a later cell's own file is edited. Single-cell responses mirror the field at the top level; batch responses keep the top-level `simulation` `null`. Additive, no `schema_version` bump.

- **`klt layout-plan execute` derives `voltage_flavor` for sky130 MOS groups
  from the netlist's device models** (#8614, additive — `schema_version`
  unchanged): a `mos_array`/`diff_pair` group whose `params` omit
  `voltage_flavor` now draws `hvi` for `sky130_fd_pr__*_g5v0d10v5`, `lvt` for
  `*_01v8_lvt` and `nvt` for `*_05v0_nvt`, recorded in `resolved_params` with a
  `warnings[]` entry. Before, a `form: "subckt-call"` netlist of 5 V devices
  without hand-written `voltage_flavor` produced a 1.8 V layout with exit 0
  and a default `klt lvs` `match` (only `compare_mos_flavour` caught it). An
  explicit `voltage_flavor` still wins; one that contradicts the model, or a
  group mixing models that need different markers, now warns. Layouts that
  relied on the missing marker now gain `hvi` (75/20) geometry. Other PDK
  families and the read-only `hvt` model are unchanged.

- **`klt gen cap_array` insets `C<i>_BOT` / `C_BOT` into the bottom plate's
  left margin** (#8616, 2026-12-02): the bottom-plate port sits at
  `x_um = margin / 2` (0.25 µm on sky130, 0.30 µm on sg13g2, 0.53 µm on
  gf180mcu) instead of on the plate's very edge, still facing
  `direction_deg: 180`. A `klt gen-compose` via-drop landing pad centred on
  the edge hung half outside the plate, which the PDK's own
  `sky130A.lydrc` reports as `m3.3ab` (wide-metal spacing) while the curated
  `sky130` deck — which does not model that rule — called the same stream
  clean. `klt gen-compose` also inserts an identical landing-pad box once
  per composed cell instead of once per ladder hop or leg sharing it (the
  mixed sky130 block's top cell carried two copies of the `C0_BOT` met3 pad
  and six of the `C0_TOP` one); differently sized pads at one centre are
  both kept, and `klt route` keeps its per-leg emission. `ports[].x_um`
  keeps its name and meaning — only the bottom-plate ports' value moves.

- **Vendor PCell availability documented per PDK family** (#8620, 2026-12-02):
  `docs/cli/gen.md` now has a note under the "PDK-family support" table saying
  which families' own PCell library `klt gen --pdk-pcell` can reach. sky130A
  is not reachable in a stock environment (missing `gdsfactory`/`kfactory`;
  fall back to `mos_array`/`res_array`), `gf180mcu` varies by install and by
  package, and `sg13g2` needs a provisioned install. Exit `5` from
  `klt pdk pcell-check` means the probe reported at least one unavailable
  package or library. Its JSON output gives the cause in `unavailable[].reason`
  and lists usable libraries in `libraries[]`. The Phase-1 scope table includes
  the open_pdks `gf180mcuD` partial-load example.

- `klt array-check --cells` checks cell order, pitch, alignment and orientation across a row of mixed-size unit cells (#8621).

- **`klt gen` rejects unknown `voltage_flavor` names on families with flavour tables** (#8622).
  `mos_array`, `diff_pair`, `guard_ring`, and `esd_device` now raise `GenError`
  (exit 1, JSON error envelope) when `params.voltage_flavor` is non-empty and
  not in `_PDK_VOLTAGE_FLAVOR_LAYERS[family]`, naming the bad value, the
  resolved PDK family, and its sorted accepted names (e.g. `hvi, lvt, native,
  nvt` on `sky130`). The `drc_hints.notes` "no marker layer resolved" entry is
  reserved for a PDK family with no voltage-flavour table at all.

- **`klt layout-plan execute` / `klt gen-compose` name why an automatic plane
  climb lost** (issue #8625, 2026-12-02, no JSON shape change — no field added
  and no `schema_version` bump): a leg the router tried to lift onto a higher
  metal plane, and that failed on every plane, kept only the pre-climb verdict
  ("route to a `layer_role` with a metal2/via stack instead ...") — advice the
  router had just followed and failed. The leg's `reason` (so
  `nets[].legs[].reason`, `unrouted_reasons[]` and `drc_hints.notes`) now keeps
  that verdict and appends `; plane climb: <plane> rejected: <why>; ...`, runs
  of planes rejected for the same wording collapsed to `<lo>..<hi>` (only
  planes that are neighbours in the metals stack share a run, so a plane the
  cross-block fallback already tried is never swallowed into one), at most
  three runs quoted. `blocking_net` is filled from the nearest rejected plane
  that names a blocker when the verdict named none. A leg the climb never
  attempts (caller-named plane, caller waypoints, a rejection a higher plane
  cannot lift) keeps its reason byte-for-byte. **String-matching consumers:**
  the reason of a climbed-and-lost leg is longer; match on its prefix, not on
  equality.

- **CI rejects relative docs links whose `#fragment` does not resolve** (#8629). `scripts/check_docs_fragments.py` checks every `[x](path.md#frag)` link under `docs/` against the target file's GitHub heading slugs and its `<a id>` / `<a name>` anchors, offline and stdlib-only, as a `lint` job step. GitHub renders a dangling fragment as a normal link that simply does not scroll, so a reworded heading or a deleted anchor used to break readers silently. Seventeen links already broken in ten `docs/` files are repaired, and `docs/cli/drc.md` gains an explicit `where-the-expected-names-must-come-from` anchor.

- `klt socket-check` reports a field-specific error when a pin's `direction`
  or `use` is a JSON array or object. The JSON error envelope includes the
  same list of allowed values as an invalid string. (#8636)

- **`klt layout-plan execute` no longer tells a `cap_array` bank to set the
  plate keys it already set** (#8642). A `connect: "parallel"` / `stack > 1`
  bank skips the netlist plate solve because its `A`/`P` describe the whole
  bank, and warned `set params.plate_w_um/plate_h_um explicitly (the generator
  default applies otherwise)` even when the group set both, so `warnings[]`
  asked for action already taken and claimed a default that did not apply. The
  entry now fires only while at least one of the two keys is missing; the
  wording for that case is unchanged, and `resolved_params` was and is the
  explicit values.

- **`klt gen res_array` serpentines floor each run gap from the shapes facing it** (#8651, 2026-12-02, additive JSON: `drc_hints.serpentine` gains `gap_floors_um`; no `schema_version` bump). The head-clearance floor (`pad_height - width + 0.4`, `1.19`µm at `xhigh`/`1.41`µm) used to be applied to every one of the `runs - 1` gaps, although only `runs: 2` puts the two contacted heads face to face. It is now kept for that one gap only; in a longer fold the two head-adjacent gaps clear the contacted head pad by the `0.4`µm margin (`0.795`µm) and every interior gap is floored at the curated deck's minimum poly spacing (`poly.space.1`, `0.21`µm), read from the deck by layer. The same `600`µm `xhigh`/`1.41`µm body is `8.23`µm high in four runs (was `10.01`µm, −17.8%) and `11.47`µm in six (was `15.22`µm); the two-run geometry, an explicit wide `spacing_um` and the exact on-grid body length are unchanged, and the narrowed cells are curated-DRC clean, extract as one device of the requested `L`/`W` and LVS-match a one-resistor reference with `combine_devices` off. `drc_hints.min_spacing_um` now reports the smallest floor used (was the uniform one) and the `spacing_um widened` note names each widened gap kind.

- **`klt socket-check` refuses a non-finite number in the socket descriptor
  instead of crashing or echoing invalid JSON** (#8657, 2026-12-02): Python's
  JSON reader accepts the non-standard `Infinity` / `-Infinity` / `NaN` tokens,
  and the descriptor validators let them through. A non-finite
  `outline.x0/y0/x1/y1`, `pins[].x/y/tolerance_um` escaped as a raw
  `OverflowError` / `ValueError` traceback with no error envelope, while a
  non-finite `budgets[].value` or `power_ports.edge_band_um` was accepted and
  echoed into the report as a non-standard `Infinity` / `NaN` token. Every
  numeric descriptor field (including `pins[].width_um` / `height_um`) and the
  `--edge-band-um` override now refuse a non-finite value -- and an integer too
  large for a float -- with a `SocketCheckError` naming the field, so
  `--format json` emits the standard error envelope (`error.command ==
  "socket-check"`), exit `1`, empty stdout. `klt lef-abstract` loads the same
  descriptor and surfaces the same message through its own error. **Behaviour
  change:** a hand-written descriptor that currently loads with `inf` in
  `budgets[].value` or `power_ports.edge_band_um` is now refused. Finite
  descriptors are unaffected, `docs/schemas/socket.schema.json` is unchanged
  (JSON Schema `number` already excludes the tokens) and `schema_version` is
  not bumped.

- **`klt drc --deck sky130` now says in plain words that nsdm/psdm implant
  enclosure and overlap are unchecked** (#8663, 2026-12-02): a bare 2 × 2 µm
  box on diffusion (`65/20`) or tap (`65/44`) with no implant drawn reports
  `clean` with zero violations, and the only hint was seven ids
  (`n/psdm.5a`/`5b`/`6`/`7`/`8`/`10a`/`10b`) inside a 348-entry
  `coverage.unmodeled_rules` that the text report cuts off after eight. The
  curated sky130 `coverage` block gains **`unmodeled_notes`**, one
  `{topic, rules, description}` object per group of unmodeled rules; the
  sky130 deck declares `implant_enclosure_overlap`, whose description says the
  deck does not check implant enclosure of diffusion and tap, implant overlap,
  or implant area (`10a`/`10b` are the area rules), and that a clean verdict
  says nothing about them. The text report prints the same wording as a
  `warning:` line. It describes the deck, not any shape, so it appears whether
  or not the stream draws the implant layers. **Additive JSON**: the key is
  absent for every other deck and for `--engine klayout`; `status`,
  `violations`, `rule_counts`, the seven ids in `unmodeled_rules` and exit
  codes are unchanged, so no `schema_version` bump. Nothing is newly checked:
  the implant geometry rules themselves remain unmodeled. See
  [`docs/cli/drc.md`](docs/cli/drc.md)'s "`coverage.unmodeled_notes`".

- **`klt lvs` echoes declared `hints.same_nets` pairs as a top-level
  `same_nets_applied` field and replays them on `--check --rerun`**
  (#8670, 2026-12-02, additive — `klt lvs` `schema_version` unchanged):
  `hints.same_nets` pairs were passed to the comparer on the first compare
  and on every `options.parameter_tolerance` retry pass, but the report
  never recorded them, so `klt lvs --check <report> --rerun` rebuilt the
  request without the anchors and reported a different compare as drift —
  a three-resistor ladder whose rounded values only paired under two
  internal anchors went from `match` (exit 0) to `drifted` with a fresh
  `mismatch` (exit 3) on unchanged inputs. The report now carries the
  declared `[layout_net, reference_net]` pairs, in declaration order and
  by resolved net name, whether the comparer confirmed or refused each one
  (a refusal is still a `hints.rejected` entry), and `--rerun` re-asserts
  them beside `hints.constant_nets` in one `hints` block. The field is
  omitted when no pair was declared and on the `netgen` and
  `klayout-runset` engines, so every other report — and the
  `klt evidence canonicalize --kind lvs` view — is byte-identical;
  `hints_applied` keeps its `hints.equivalent_pins`-only meaning. A report
  committed before the echo existed carries no `same_nets_applied` and
  replays as before, without drift on the new field alone.
  `docs/schemas/lvs-response.schema.json` describes the optional property.

- **`klt synthesize` reads the resolved Liberty once for its leakage and
  missing-area reporting** (#8679, 2026-12-02, behaviour-preserving —
  `schema_version` unchanged): `leakage_power_nw`/`leakage_by_type_nw` and
  `cells_without_area` both derive from the Liberty's `cell (...)` groups, but
  the two calculations each opened and walked the whole library (the parser
  cache spared only the second parse, not the second ~13 MB read for
  sky130). One read and one walk now serve both; empty instance counts still
  read nothing, and the empty, partial-coverage, unavailable and error
  results are unchanged.

- refactor(drc): split the `klayout` engine into leaf modules, retiring all
  three of `drc_klayout_engine.py`'s ratchet entries: RDB report parsing into
  a new `drc_klayout_rdb.py` (`_parse_klayout_rdb_report`, decomposed into
  `_parse_rdb_categories`/`_parse_rdb_item` so no function exceeds cyclomatic
  complexity 10 and the one mypy `[assignment]` diagnostic is gone), deck
  host-command/`-rd` global preflight and deck-tree identity into a new
  `drc_klayout_preflight.py`, and the `coverage` block with the packaged
  ASAP7 gap tables into a new `drc_klayout_coverage.py`; the completion
  judgement (`_check_klayout_run`, `_klayout_deck_output`) moves to
  `drc_klayout_launch.py` and the assertion validation, manifest loader and
  `--rerun` deserialiser to `drc_klayout_assertion.py`. `drc_klayout_engine.py`
  drops from 1,485 to 485 lines and keeps every name callers and tests import
  or monkeypatch through it (`X as X` re-exports), so `klt drc` output, JSON
  envelopes, error messages and exit codes are identical (#8696).

- **`klt sim --attach <job_id>` no longer reports an unverifiable include
  closure as an edit** (issue #8697, 2026-12-03, `klt sim` `schema_version`
  unchanged, no field added or removed; message text only): a receipt whose
  `netlist_closure` holds entries keyed to never match a later run (a
  `$PDK_ROOT/...` or `models.pdk_root` include left to the executing host, or
  an unresolvable closure; see #8400) was refused with "the netlist's include
  closure differs from the submitted one ... supply the original include
  files" -- a cause that was false and a remedy that could not work, since
  every such entry carries a fresh nonce and matches not even an unchanged
  deck. The refusal is unchanged (still `resume_fingerprint_mismatch`, still
  before any poll, collection or launch) and now says `--attach` cannot
  verify the closure on this host, naming each `host_resolved` target with its
  reason and each `unresolved` detail. A receipt holding only verified
  `sha256` entries keeps the edit diagnostic and its restore-the-files remedy.

- **`klt layout-plan`'s published request schema accepts `null` for
  `pdk.variant`, `pdk.root` and `device_groups[].topology`**
  (#8699, 2026-12-02, additive — `klt layout-plan` `schema_version`
  unchanged): the normalized plan echoes an omitted PDK as
  `{"variant": null, "root": null}` and an undeclared group topology as
  `topology: null`, and the request parser already accepted those `null`s
  — but `docs/schemas/layout-plan-request.schema.json` still declared all
  three as non-nullable `string`, so an agent that copied a response's
  request-shaped fields back into a request and validated it against the
  published schema was told the response was invalid input even though
  `klt layout-plan` would have taken it. The schema now declares
  `string | null` for the three fields, `topology`'s enum admits `null`
  beside its four strings, and both PDK members keep `minLength: 1`, so
  an empty string, an unknown topology string, or any other JSON type is
  still a schema error. No parser, placement, or response change; the
  request field table in `docs/cli/layout-plan.md` documents `null` as
  unset for all three. The companion widening for
  `rows[].spacing_um`/`rows[].margin_um` lands separately (#8660).

- The `klt verify` action gains `drc-engine`, `drc-deck-file`, `drc-pdk`,
  `drc-pdk-root`, `drc-deck-vars` and `drc-timeout-s` inputs for the `drc`
  verb: a caller can run a PDK-native deck through the standalone KLayout
  application under a subprocess timeout, as `docs/cli/drc.md` recommends
  for large layouts. Omitted, they keep the `klt` defaults (the curated
  deck). A native-only run that exceeds the timeout is recorded as a DRC error
  and the later verbs still run, so a rolling release still publishes, with
  `DRC: failed to run` in its notes (#8707).

- **`klt signoff` rejects a `power_ports.edge_band_um` that is not a finite,
  non-negative number** (#8708, 2026-12-02, no JSON shape change — no field
  added and no `schema_version` bump): the manifest reader guarded this one
  numeric policy field with `is_number` rather than `is_finite_number`, so an
  in-memory manifest carrying `Infinity` or `NaN` was graded under a
  non-finite band and echoed it into the report as the non-standard
  `Infinity`/`NaN` tokens, and an integer too large for a float (`10**400`)
  escaped `klt signoff --manifest M --format json` as a raw `OverflowError`
  traceback -- empty stdout and no JSON error envelope. The field now uses
  the same finite-number guard as the socket-descriptor loaders (#8657), so
  all four inputs raise the existing field-level `SignoffError` (`block
  manifest 'power_ports.edge_band_um' must be a non-negative number`) before
  grading: exit 1, empty stdout, the JSON error envelope on stderr. An
  omitted or `null` field keeps its `0.0` default; `0`, finite positive
  bands, the exact band boundary, negative bands and booleans are unchanged
  (`-Infinity` already raised the same error by another route). Literal
  `Infinity`/`NaN` and overflowing `1e400` tokens in a manifest *file* were
  already refused earlier by the strict JSON reader and are unchanged.

- **gen-compose rejects a landing pad that merges with foreign metal on a label-derived port's own block** (#8716). A `ports_from_labels` port derived without an `access` block lands at its label, and the via ladder's intermediate pads now clear every plane of the endpoint block against the metal the extracted connectivity keeps outside the port's net, not only the leg's route layer. A pad meeting that metal fails the leg closed -- naming the labelled net it would merge with, even when the request routes nothing to it -- instead of composing `routed: true` with `unrouted_nets: []` while `klt extract` reads one merged node. Metal already tied to the port's own net may still be landed on, and an explicit `access` search relocates the landing as before.

- **`klt lvs --engine netgen`: the "did not produce a report file" error
  shows both of netgen's output streams** (#8717): `netgen -batch` always
  prints its version banner to stdout, so the old `stdout or stderr` chain
  never reached stderr -- the stream a diagnostic such as `Cannot find cell
  <name> in layout netlist` lands on. The error now joins the non-empty
  stdout and stderr text (in that order, one per line, ANSI escapes
  stripped) and no longer guesses that a netlist failed to read. The
  `did not produce a report file` prefix, the exit code, and the JSON error
  schema are unchanged; no verdict is affected.

- refactor(yield): split `yield_analysis.py` (1,232 lines) into sibling
  modules inside the `yield` group — a leaf `yield_base.py` (`YieldError`,
  `SAMPLE_SET_SCHEMA_VERSION`, `_SIM_INCONCLUSIVE_STATUS`),
  `yield_readers.py` (the sim-report / sample-set measurement readers),
  `yield_samples.py` (`klt yield-samples`' `derive_sample_set`) and the
  `klt yield-csv` core (`derive_sample_set_from_csv`) beside
  `derive_csv_samples` in `yield_csv_control.py` — and delete the
  `_yield_error` lazy-import cycle shim. Every moved name is re-exported
  from `klayout_tools.yield_analysis`, so the JSON contracts, CLI and
  import paths are unchanged; retires `yield_analysis.py`'s file-size entry
  and all three `groups.yield` complexity baseline entries (#8724).

- Rolling layout releases show the GF180 native deck selection alongside the DRC verdict, including selectors such as `decks=all,-cup` (#8727).

- **`klt render --no-labels` / `--fit geometry`, and a legible published overview** (#8729). `--no-labels` hides text labels (KLayout's `text-visible`), and `--fit geometry` frames the non-text geometry instead of a whole-layout extent stretched by far-away text anchors; `render.json` gains additive `labels` and `fit` fields, and `klt render`'s defaults are unchanged. The `klt verify` action now renders with both by default, so the `publish-release-tag` overview of a pad-ring die is no longer dominated by overprinted pad names; the new `render-labels: "true"` input restores labels and the original framing.

- `klt lvs --check --rerun` reopens a deck-qualified SPICE layout as a
  netlist when the report records its include closure or a closure diagnostic.
  The replay retains the original deck and honors `--layout` overrides (#8738).

- KLayout version detection now handles undecodable diagnostics from the standalone executable during DRC, environment checks and runset launch (#8747).

- SKY130 strapped differential pairs now keep at least 0.210 µm between gate polysilicon shapes in adjacent rows, including when the requested row spacing is zero (#8758).
