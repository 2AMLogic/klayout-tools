# `klt sim-reassess`

Re-grade the archived corners of a `klt sim` report **offline** after a `.meas`
card's `on_unreached` policy changed (issue #11395). After a costly ngspice
campaign an operator may decide that a target the completed analysis never
reached should have been `on_unreached: "null"` rather than the default
`error`. The archive already holds the observations *and* the evidence the live
eligibility check reads, so the campaign does not run again: nothing is
simulated, no solver or fleet job is started, and neither input is written.

```
klt sim-reassess <request.json> <report.json> --on-unreached-null NAME
                [--on-unreached-null NAME]... [--report-out PATH]
                [--format text|json]
```

- `request` is the request that produced the report.
- `report` is that run's `klt sim --format json` report, plain or gzipped (the
  form `klt sim --report-out report.json.gz` writes).
- `--on-unreached-null NAME` (repeatable, required) names each top-level
  `spice` measurement to grade `on_unreached: "null"` from now on. The
  direction is the opt-in only: an omitted or `"error"` policy becomes
  `"null"`.

```sh
klt sim request.json --format json --report-out report.json.gz   # the campaign, once
klt sim-reassess request.json report.json.gz \
    --on-unreached-null tsettle --format json --report-out reassessed.json.gz
```

## What evidence an archive needs

Run the campaign with `options.keep_artifacts: true`, so every corner keeps
its ngspice log (`corners[].artifacts.log`). That log is the evidence; the
report's own `measurement` diagnostic carries only ngspice's reason and a hint,
which never establish eligibility on their own.

A relative artifact path resolves against the report's directory. A report
written with `klt sim --portable-paths` names its artifacts relative to its
`outdir`, so those resolve there, below the checkout that contains the request.
An `outdir` outside the checkout has no recorded location; the report's
directory is used.

A **candidate** is a `corners[].measurements[]` entry of a selected name that
has `value: null` and an archived status of `error` or `absent`. An optional
card can be `absent` under the original policy. The live grader checks
`on_unreached` before applying that optional fallback.

That includes an `optional` card that declared `on_absent: "inconclusive"`
(issue #11903), whose archived `absent` entry comes from a corner graded
`inconclusive`. A confirmed miss is re-graded `not_reached`, and the corner's
grade and its `measurement_unevaluated` marker are then recomputed from the
request, exactly as at run time -- so the derived report matches a live run
that declared `on_unreached: "null"` from the start. A miss that is not
confirmed keeps the archived `inconclusive` grade.

The re-grade applies the runtime's own check (see "Unreached `.meas` targets"
in [`sim.md`](sim.md)) to the retained evidence, and a candidate is re-graded
only when **all** of the following hold:

| Check | Evidence read | When it fails: `reason` |
| --- | --- | --- |
| The log is retained | `corners[].artifacts.log` names a readable, non-empty file | `log_not_retained` |
| The log belongs to the archived observation | `corners[].log_sha256` matches its bytes when present, and the archived diagnostic agrees with the window miss | `archive_observation_mismatch` |
| The failed card is identifiable | `environment.request_identity` with a matching `log_sha256`; otherwise the retained declaration identifies the card when ngspice substitutes an expression in its echo | `card_identity_unconfirmed` |
| The reused definitions are confirmed | `environment.request_identity`; in a report without it (or a `klt sim-merge` report where **any** shard lacks it), the retained deck confirms the saved vectors, `spice` and `expr` measurements, and the model sections. It cannot confirm `netlist_overrides`. | `definition_unconfirmed` |
| It is a window miss | the log pairs ngspice's `out of interval` reason with that card's own `failed!` line (matched by `klt sim`'s own matcher) | `not_a_window_miss` |
| No engine error remains effective | no error-severity engine diagnostic: a diverged solve (`timestep_too_small`), a timeout or ngspice's `simulation(s) aborted` trailer keeps the miss `error`, exactly as at run time | `blocked_by_engine_error` |
| The grade is attributable to the miss | the corner carries that card's no-value diagnostic (`measurement` for an error or `measurement_absent` for an optional card) | `measurement_diagnostic_missing` |

The one exception is the one the live run makes (#7906): gmin/source-stepping
narration (`singular_matrix` / `nonconvergence`) in a log *without* the abort
trailer is noise on the way to a completed solve, so it does not block the
opt-in; such a corner gets the recovered-stepping downgrade to `warning`, as
at run time.

A candidate that fails a check **keeps its archived grade** and says why: its
row in `reassess.candidates[]` is `outcome: "retained"` with the `reason` from
the table and a `detail` sentence. The other candidates are unaffected.

## What changes, and what does not

A confirmed miss becomes what the live grader writes for an opted-in card:

- the entry reads `status: "not_reached"`, `value: null`, `margin: null`, and
  its original no-value diagnostic is replaced, in place, by the `info`
  `measurement_not_reached` one;
- its `limits` are not evaluated: a declared bound lands in
  `coverage.skipped` with `reason: "not_reached"`;
- the corner is re-graded from its *other* measurements (`pass`/`fail`), after
  the recovered-stepping downgrade and `options.fail_on_diagnostic` are applied
  as at run time. Each corner's `fail_on_diagnostic` records the policy
  used to grade it, including any CLI override applied to that run. Older reports supply the policy
  from the request and any codes named in the archive's inconclusive diagnostics.
  An override that never appeared in those diagnostics is unavailable in older
  reports. Warnings appended after grading, including DC `AT=` lint, stay
  outside that policy. A second measurement that still errored keeps the corner
  `error` even when the selected miss qualifies.
- An informational diagnostic that explains why a convergence retry was skipped
  is updated for the derived grade. Diagnostics about attempts that ran record
  the archived execution history.

For older reports, reassessment restores a missing `transient_op_recovery`
diagnostic from each retained log that matches its archived digest, including
corners where the selected measurement already has a value. If the report
lacks a log digest, a confirmed window miss also qualifies that corner's log.
The corner's effective `fail_on_diagnostic` policy applies to the restored diagnostic.

Every aggregate the source report carries is then recomputed over the
re-graded corners with the helpers `klt sim` itself uses, so they agree with
the derived statuses: `status`, `passed`, `failed`, `errored`, `inconclusive`,
`metrics`, `diagnostic_counts`, `coverage`, the per-measurement `measurements[]`
rollup (including the retained SVG for each derived worst-case corner when
the source had plots) and the top-level
`not_reached` count (present in every derived report; `0` when nothing was
re-graded). Everything else -- `environment`, artifacts, runtimes, waveforms
-- is the source report's own, unchanged.

The source report and its artifacts are never written. `--report-out PATH`
adds a durable copy of the derived report, byte-identical to `--format json`
stdout (gzip-compressed when `PATH` ends `.gz`). It **creates** `PATH` and never
replaces anything: an existing file or link (an input, an artifact, an earlier
derived report) is a usage error (exit `2`), including one that appears while
the reassessment runs. A report does not always record the directory its
artifact paths are relative to, so no existing file is known to be safe to
overwrite.
A write that fails leaves no partial file behind, so the same `PATH` can be
retried.

## Identifying the derived output

The output is a `klt sim` report (`schema_version` `4`) with one **additive**
top-level `reassess` block (its own `schema_version` `1`) that names the
source by content hash. A report without `reassess` was not produced by this
verb; the block's `source_report.content_hash` is `sha256:<hex>` of the source
file's stored bytes, so a reader can tie the derived verdict to exactly the
archive that was re-graded.

## Scope and refusals

The scope is the scalar ngspice corner request and the opt-in direction. These
are refused by name (exit `1`, the error envelope with
`error.command: "sim-reassess"`, nothing re-graded) rather than graded
approximately:

- **The request does not correspond to the report.** A request other than the
  one that produced it (`environment.request_identity`: only
  `measurements[].on_unreached` may differ; `corners` and `exclude` are checked
  against `corners[]`, including the sources scaled by `corners.supply_waveforms`);
  a netlist that is no longer readable or differs from the archive. Each shard
  is checked against its `environment.netlist_identity` when available, and
  against its recorded `netlist_sha256` and `netlist_closure` digests otherwise.
  Nested merges with ambiguous netlist evidence are refused;
  a model library, `models.param_file`, per-section
  library, `osdi_preload` file or `netlist_overrides` replacement whose
  contents differ from the digest the report records, or that cannot be read
  on the reassessing host (a file that a library or parameter file itself
  includes is not digested by the report, so a change inside one is not
  detectable); other model sections under the same process name, or a section
  paired with another of the request's libraries
  (`corners[].process_sections` and `corners[].process_section_lib_sha256`, or
  the retained deck's `.lib` cards); an
  unselected measurement archived `not_reached` or `absent` whose request no
  longer declares `on_unreached: "null"` or `optional: true`; another engine on
  either side; a request whose measurement list differs from the report's
  `measurements[]` rollup; a selected name missing from either input or with
  no `spice` card. Reassessment checks every measurement's archived unit,
  limits, plausible range, spec row and case, along with the expanded corner
  grid. A report without the request identity is also checked against its
  retained deck (the effective analysis command, saved-vector commands, and
  each `spice` or `expr` definition) and its failed card echoes, and its `environment.stimulus` and
  `environment.ngspice_options` echoes must match the request. When ngspice substitutes an evaluated
  value (a bare `.param` name such as `vlimit`, or a `par()` vector), the
  retained deck supplies the original declaration.
  A report without the per-section digests names libraries only by the paths
  in its retained deck: where the request has more than one library and those
  paths do not resolve to them (a moved copy, a worker's staged file), the
  candidate is retained as `definition_unconfirmed`. The same applies to
  digests that match none of the request's libraries.
- **Ambiguous measurement identity.** A name the report rolls up more than
  once, or that a corner reports more than once.
- **Out of scope.** A `monte_carlo` request or report, an `analysis_steps[]`
  request or report (step-scoped cards), a cross-corner `derive` measurement,
  a `decks`/`commands` request, or one using `adapt` (the report pins private
  adapted copies); a `mode:` document (a `--regrade`, `decks` or
  `commands` report) or a report with no `corners[]`.
- **An input cannot be read** or is not a JSON object.

Reversing a prior opt-in (`"null"` back to `"error"`) and any change to a deck
or a measurement definition are out of scope: those need a new run.

The tightened re-run (`klt sim --regrade`, issue #6778) is unaffected and
still works as documented in [`sim.md`](sim.md). The two answer different
questions: `--regrade` runs selected check-failing corners *again* with
tightened solver settings and keeps both observations; `klt sim-reassess` runs
nothing and changes only how an already-archived miss is graded.

## Exit codes

| `status` | Exit | Meaning |
| --- | --- | --- |
| `pass`, `pass_partial` | `0` | every corner passed under the reassessed policy |
| `fail` | `3` | at least one measurement failed a limit |
| `error`, `inconclusive`, `not_checked` | `4` | a corner errored, was graded inconclusive, or nothing was checked |
| (none) | `1` | could not reassess: a request that does not correspond to the report, an out-of-scope input, an unreadable input |
| (none) | `2` | usage error, including a `--report-out` that names an existing path |

A retained candidate is a verdict, not a tool failure: the derived report is
on stdout and the exit is taken from its `status`.

## JSON output

The [shared envelope](../json-contract.md): the derived `klt sim` report on
stdout for exits `0`, `3` and `4`; the error envelope on stderr with stdout
empty for exit `1`.

| Field | Type | Meaning |
| --- | --- | --- |
| `reassess.schema_version` | integer | `1` |
| `reassess.source_report` | object | `path`: the `{path, scope}` [envelope](../json-contract.md#path-fields-envelope-vs-plain-string-issue-2073) of the source report, anchored on the checkout containing it; `content_hash`: `sha256:<hex>` of its stored bytes; `status`, `passed`, `failed`, `errored`, `inconclusive`: the source report's own counters |
| `reassess.request.path` | object | the request's `{path, scope}` envelope, anchored on the same checkout |
| `reassess.policy.on_unreached` | object | `{<name>: "null"}` for every selected measurement |
| `reassess.measurements` | array | one per selected measurement: `name`, `on_unreached` (the policy applied), `request_on_unreached` (what the request itself declares), `status: {from, to}` (its rollup status before and after), `candidates`, `regraded`, `retained` |
| `reassess.regraded`, `reassess.retained` | integer | candidate counts over the whole grid |
| `reassess.candidates` | array | one per candidate: `corner_id`, `measurement`, `outcome` (`"regraded"` or `"retained"`), `measurement_status: {from, to}`, `corner_status: {from, to}`; a retained row also carries `reason` and `detail` |

```json
{
  "schema_version": 4,
  "status": "error",
  "reassess": {
    "schema_version": 1,
    "source_report": {
      "path": {"path": "report.json.gz", "scope": "repo"},
      "content_hash": "sha256:...",
      "status": "error", "passed": 0, "failed": 0, "errored": 2, "inconclusive": 0
    },
    "request": {"path": {"path": "request.json", "scope": "repo"}},
    "policy": {"on_unreached": {"tsettle": "null"}},
    "measurements": [
      {"name": "tsettle", "on_unreached": "null", "request_on_unreached": null,
       "status": {"from": "error", "to": "not_reached"},
       "candidates": 2, "regraded": 1, "retained": 1}
    ],
    "regraded": 1,
    "retained": 1,
    "candidates": [
      {"corner_id": "tt/1.800V/27C", "measurement": "tsettle", "outcome": "regraded",
       "measurement_status": {"from": "error", "to": "not_reached"},
       "corner_status": {"from": "error", "to": "pass"}},
      {"corner_id": "ss/1.620V/125C", "measurement": "tsettle", "outcome": "retained",
       "reason": "blocked_by_engine_error",
       "detail": "an error-severity engine diagnostic remains effective: timestep_too_small",
       "measurement_status": {"from": "error", "to": "error"},
       "corner_status": {"from": "error", "to": "error"}}
    ]
  }
}
```

Only the additive `reassess` block is shown; the rest of the envelope is the
[`klt sim` report](sim.md) of the source, re-graded.
