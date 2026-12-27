# `klt yield`

Turn a Monte Carlo **sample set** plus its **spec limits** into a yield
estimate — with a confidence interval, a distribution fit, Cpk/sigma-to-spec,
and a sample-size verdict. Phase 1a of the statistical/yield epic
([#710](https://github.com/2AMLogic/klayout-tools/issues/710)), delivered by
[#816](https://github.com/2AMLogic/klayout-tools/issues/816). Phase 1b
([#817](https://github.com/2AMLogic/klayout-tools/issues/817)) adds the two
self-checks described below: a **negative control** and an **analytic
cross-check**. Phase 2a ([#906](https://github.com/2AMLogic/klayout-tools/issues/906))
adds `klt yield-campaign`, a sibling command that **launches and manages the
MC campaign itself** — see "Campaign orchestration" below — rather than
requiring a pre-run sample set.

```
klt yield <samples> [--limits <file>] [--confidence <c>]
                    [--target-ci-halfwidth <h>] [--min-samples <n>]
                    [--measurement <name>]... [--format text|json]
klt yield --check <report.json> [--format text|json]
```

- `<samples>` — a `klt sim --format json` **Monte Carlo report**, or a plain
  **sample-set document**. Auto-detected; see "Input" below. A sample-set
  entry may also be a **count entry** — an operating point whose binary
  counts are graded as given, each against a named criterion; see
  ["Count entries"](#count-entries-per-operating-point-binary-counts).
  Required unless `--check` is given; the two cannot be combined.
- `--limits` — a **spec-limits file** supplying (or overriding) each
  measurement's `min`/`max`/`target_yield`, plus optional run-level defaults.
  Required when the sample document carries no limits of its own.
- `--confidence` — two-sided confidence level for every reported interval,
  strictly between 0 and 1 (default `0.95`).
- `--target-ci-halfwidth` — the interval half-width, in absolute yield, the
  sample-size verdict is measured against (default `0.01`, i.e. ±1
  percentage point).
- `--min-samples` — minimum usable samples per measurement (default and hard
  floor `2`).
- `--measurement` — restrict the analysis to this measurement. Repeatable,
  and comma-separated names are accepted.
- `--check <report.json>` — **re-verify a finished report's inputs without
  running the statistics** ([#10807](https://github.com/2AMLogic/klayout-tools/issues/10807)):
  re-hash the samples file (and `--limits` file) that a committed `klt yield
  --format json` report names, and compare each with the digest the report
  recorded. No native extension, PDK or network; nothing is written. Exit
  `0` match, `3` drifted, `1` unreadable report — see
  ["Verifying a committed report: `--check`"](#verifying-a-committed-report---check).
- `--format` — `text` (default) or `json`.

The command is headless and safe in CI, **except** that an analysis
requires the `klt_yield_native` Rust extension to be built and importable —
see "Building the native extension" below. `--check` does not: it only
hashes files.

## Never a bare point estimate

A yield number with no stated sample size and no confidence interval is worse
than no number: it looks like evidence and cannot be checked. Epic #710 makes
that a rule, and this command **enforces it rather than advising it**:

- **Every** yield number in the payload is an object carrying `estimate`,
  `confidence`, `confidence_interval` (`{low, high}`), and `n`. There is no
  shape in which an estimate travels without them — the Rust response types
  make it unrepresentable, and a final guard rejects a non-finite or inverted
  interval before anything is serialised.
- A request that could only produce a bare point estimate is an **error**
  (exit `1`), not a warning:

  | Request | Result |
  | --- | --- |
  | A measurement with fewer than 2 usable samples | error — no sample standard deviation, no interval |
  | `--min-samples 1` (or `0`) | error — below the hard floor of 2 |
  | `--confidence 1` (or `0`) | error — admits no finite interval |
  | A measurement with neither `min` nor `max` | error — no limit to estimate a yield against |

- A run with **zero observed failures** is reported as an interval bounded
  only from below (`[low, 1]`), plus a warning that spells out the honest
  statement: *"at least 98.7779% at 95% confidence, N = 300"*, not *"100%
  yield"*.

There is deliberately no flag to turn any of this off.

## Input

### `klt sim` Monte Carlo report (no intermediate format)

The primary input is the record format the canary blocks' MC harnesses
already produce: a `klt sim --format json` response whose request declared a
`monte_carlo` block ([`docs/cli/sim.md`](sim.md#monte-carlo-sampling)).
`klt yield` reads it directly.

```bash
klt sim mc-request.json --format json > mc.json
klt yield mc.json --limits spec-limits.json --format json
```

- **Samples** come from `corners[]` entries carrying a non-null
  `monte_carlo` block. Deterministic (non-sampled) corners in the same report
  are ignored — they are not draws from any distribution.
- **A `null` measurement value** counts into `errored` and is excluded from
  every statistic, exactly as `klt sim`'s own `monte_carlo` rollup does. Any
  non-zero `errored` count raises a warning saying the empirical yield is
  conditional on the samples that produced a value — see
  ["Errored samples and conditional yield"](#errored-samples-and-conditional-yield),
  which also covers what to do when a missing value *is* the failure, and
  the optional `failed_unmeasurable`/`censored` counts those two fields can
  be reported through.
- **A measurement or corner `klt sim` graded `"inconclusive"`** counts into
  `inconclusive` and is excluded from every statistic — the exclusion `klt
  sim`'s own Monte Carlo rollup already applies to the same draw. Unlike the
  three categories above, this one *is* derived from the report (`klt sim`
  states the distrust verdict itself), and it is derived at **two** levels,
  because `klt sim` grades the two reasons at different levels:
  `corners[].status == "inconclusive"` (a corner disqualified by
  `options.fail_on_diagnostic`, whose measurement can still read `pass`/`fail`
  — it was graded before the corner was disqualified) and
  `corners[].measurements[].status == "inconclusive"` (a value outside a
  declared `plausible_range`/`options.node_voltage_bounds`). Either one
  excludes the sample. A draw disqualified at both levels counts once. See
  ["Errored samples and conditional yield"](#errored-samples-and-conditional-yield)
  and [`docs/cli/sim.md`](sim.md#plausibility-bounds-optionsnode_voltage_bounds--measurementsplausible_range).
- **`failed_unmeasurable`/`censored`** are optional integers on a rollup
  `measurements[]` entry — like `negative_control`/`analytic_cross_check`/
  `sampling` below, they are metadata about the measurement rather than
  something derivable from a corner's `value` (a sim report's per-corner
  value has no way to distinguish a tooling failure, a design failure, and an
  unmet measurement precondition). See
  ["Errored samples and conditional yield"](#errored-samples-and-conditional-yield).
- **Spec limits** come from the report's own `measurements[].limits`, unless
  `--limits` overrides them.
- **`source_corners`** echoes the originating (pre-sampling) corner ids, with
  `klt sim`'s `/mc<i>` suffix stripped, and **`sample_corners`** carries the
  same origin for each sample, positionally. Pooling a draw across more than
  one originating corner raises a warning: each corner is its own population,
  and pooling **averages** across them — it can hide a corner that fails on
  its own, and is not a bound on the worst one (`klt sim`'s "Pooled vs. per
  corner" states the same caveat). To hold every corner to `target_sigma` on
  its own draw, declare
  [`target_sigma_scope: "per_corner"`](#sigma-target-and-converged-n).
- **A negative control cannot come from `klt sim` itself.** `klt sim` never
  writes a `negative_control` onto its rollup, so a report read directly
  always grades without one. To grade a control from a second, known-bad
  campaign, derive a sample set from both reports with
  [`klt yield-samples`](#deriving-a-sample-set-from-two-klt-sim-reports-klt-yield-samples)
  — never by hand-editing a committed response. A
  [`klt yield-campaign`](yield-campaign.md#negative-control) spec can declare
  the control itself (`negative_control`) and run both campaigns in one call.

### Sample-set document

For a draw that did not come from `klt sim`:

```json
{
  "measurements": [
    {
      "name": "vref",
      "unit": "V",
      "samples": [1.2035, 1.1987, 1.2101, "..."],
      "errored": 0,
      "failed_unmeasurable": 0,
      "censored": 0,
      "inconclusive": 0,
      "limits": { "min": 1.15, "max": 1.25, "target_yield": 0.99 }
    }
  ]
}
```

| Field | Type | Description |
| --- | --- | --- |
| `name` | string | Measurement key, required. |
| `unit` | string | Optional, echoed back. |
| `samples` | array\<number \| null\> | The draw. A `null` entry counts into `errored` rather than being analysed. |
| `errored` | integer | Optional extra count of samples that produced no usable value (added to the `null`s found in `samples`). Any non-zero total raises a warning that the empirical yield is conditional on the samples that produced a value — see ["Errored samples and conditional yield"](#errored-samples-and-conditional-yield). |
| `failed_unmeasurable` | integer | Optional count of draws that failed the limit *without* producing a value — a design failure (a circuit that left the regime the measurement is only defined in), not a tooling failure. Unlike `errored`, these **are** counted as failures in `yield.empirical` below; they are still excluded from `distribution`/`capability`, since there is no value to fit. See ["Errored samples and conditional yield"](#errored-samples-and-conditional-yield). |
| `censored` | integer | Optional count of draws whose measurement precondition (a conditioning event, e.g. reaching a settled/converged/acquired state) was never satisfied inside the analysis window — neither a tooling failure nor a design failure charged to this row. Gets `errored`'s denominator treatment (excluded from both the numerator and denominator of `yield.empirical` below), while still excluded from `distribution`/`capability` like both other categories. See ["Errored samples and conditional yield"](#errored-samples-and-conditional-yield). |
| `inconclusive` | integer | Optional count of draws whose value *existed* but was not trustworthy — the only category here that is not a missing value. On the `klt sim` report path this is **derived** from the report's own `"inconclusive"` status grading (see above); a plain sample-set document has no per-sample status channel, so the count is supplied here instead, exactly like the three fields above it. Gets `errored`'s denominator treatment (excluded from both the numerator and denominator of `yield.empirical`), and excluded from `distribution`/`capability` — a number nobody trusts must not move the mean, sigma, or Cpk. See ["Errored samples and conditional yield"](#errored-samples-and-conditional-yield). |
| `limits` | object | `min`/`max`/`target_yield`, each optional — but at least one of `min`/`max` must be resolvable (here or via `--limits`). Optional `exclusive_min`/`exclusive_max` booleans (default `false`) make the corresponding bound *strict* (`>`/`<` instead of the default `>=`/`<=`) — for spec rows ratified as strict inequalities. Setting one with no corresponding `min`/`max` value is an error. |
| `source_corners` | array\<string\> | Optional; the originating corners the draw was pooled from. |
| `sample_corners` | array\<string \| null\> | Optional; the originating corner of each entry of `samples`, positionally — same length and order as `samples` *as written*, so a `null` sample's entry is dropped along with it, and `null` marks a sample the document cannot attribute. A `klt sim` report carries it automatically (above); a hand-written document supplies it to use [`target_sigma_scope: "per_corner"`](#sigma-target-and-converged-n). |
| `spec_row` | string | Optional; an opaque label tying this measurement to a ratified spec row / decision record. Echoed verbatim on the report entry, never graded. See ["Run provenance and `spec_row`"](#run-provenance-and-spec_row). |
| `negative_control` | object | Optional; see "Negative control" below. |
| `analytic_cross_check` | object | Optional; see "Analytic cross-check" below. |
| `sampling` | object | Optional; see "Sampling strategies (variance reduction)" below. |

A `klt sim` Monte Carlo report accepts the same fields on its own
`measurements[]` rollup entries (alongside `limits`) — a negative control, an
analytic model, a sampling strategy, or a `failed_unmeasurable`/`censored`
count is metadata about the measurement, not a corner, so each is supplied
the same way regardless of which input shape carries the draw. **`inconclusive`
is the one exception**: on the sim-report path it is derived from the report's
own per-corner/per-measurement `status`, not read from the rollup entry, since
there `klt sim` has already stated the verdict. Setting `inconclusive` on a
sim report's rollup entry has no effect.

`negative_control` (below) takes `errored`/`failed_unmeasurable`/`censored`
but **not** `inconclusive`: a negative control is a caller-supplied variant
draw with no status channel of its own. When the control *is* taken from a
`klt sim` report — via [`klt yield-samples`](#deriving-a-sample-set-from-two-klt-sim-reports-klt-yield-samples)
— its screened `inconclusive` draws are **added to its `errored`** count,
which gives them the identical treatment (excluded from both the numerator
and denominator of the control's `yield.empirical`, never counted as a design
failure), and the two original counts are disclosed in that document's
`derivation` block.

### Count entries (per-operating-point binary counts)

Issue [#9989](https://github.com/2AMLogic/klayout-tools/issues/9989). A
seeded simulation often reports the result at one operating point as
**counts** — 39 packets delivered out of 40, 2 transactions lost out of 100 —
and the specifications on those counts are not all the same comparison. One
requires the confidence upper bound on an error rate to be *strictly* below a
limit; another qualifies the same point with an inclusive ceiling on the
*observed* loss fraction over a second denominator. Neither can be stated on
a sample array. Expanding each point's counts into binary samples preserves
the exact (Clopper-Pearson) interval, but `limits.target_yield` always
compares the **lower** bound with `>=`, and `exclusive_min`/`exclusive_max`
apply to individual samples. Treating a completed point's rate as one sample
instead changes `N` to the number of operating points.

A sample-set entry that carries `criteria` instead of `samples` is therefore
a **count entry**: an operating point whose counts are graded as given —
supplied by the caller, never derived — with each criterion naming the
statistic it compares and how.

```json
{
  "measurements": [
    {
      "name": "link_tt_1p80V_27C",
      "seed": 20261219,
      "stop": {"outcome": "capped", "cap": 1000},
      "criteria": [
        {
          "name": "delivery",
          "unit": "packet",
          "numerator": 39,
          "denominator": 40,
          "statistic": "lower_bound",
          "comparator": ">=",
          "threshold": 0.975
        },
        {
          "name": "transaction_loss",
          "unit": "transaction",
          "numerator": 2,
          "denominator": 100,
          "statistic": "observed",
          "comparator": "<=",
          "threshold": 0.02
        }
      ],
      "negative_control": {
        "unit": "packet",
        "numerator": 0,
        "denominator": 10,
        "description": "ack gated off: no control packet is delivered"
      }
    }
  ]
}
```

That is `examples/yield/count-criteria.json`: one operating point held to a
delivery claim on its lower confidence endpoint and, over a second
denominator, to an observed loss ceiling.

| Field | Type | Description |
| --- | --- | --- |
| `name` | string | The operating point. Required. |
| `criteria` | array\<object\> | Required and non-empty: one entry per specification on this point's counts. Criteria at one point may count different events over different denominators. |
| `criteria[].name` | string | Required; unique within the operating point. |
| `criteria[].unit` | string | The **sample unit** — what one trial is (`"packet"`, `"transaction"`). Required, echoed back so a reader knows what the fraction is over. |
| `criteria[].numerator` | integer | The trials in which the counted event occurred. |
| `criteria[].denominator` | integer | The trials. Must be positive, with `numerator` no larger than it — otherwise an error (exit `1`), never a graded verdict. |
| `criteria[].statistic` | string | What is compared: `"observed"` (the fraction `numerator / denominator`), `"lower_bound"` or `"upper_bound"` (an endpoint of the two-sided exact binomial interval on that count pair). |
| `criteria[].comparator` | string | `"<"`, `"<="`, `">"` or `">="` — strict or inclusive, spelled as the operator itself. |
| `criteria[].threshold` | number | The literal target, a fraction in `[0, 1]`. |
| `seed` | integer \| string | Optional; the simulation seed, carried through to the report. An integer may range from `-2^63` to `2^64 - 1` — the signed and unsigned 64-bit ranges combined (issue #11110) — and is echoed as that exact integer; pass a larger value as a string. |
| `stop` | object | Optional; the trial sequence's stopping/cap outcome: `outcome` (a non-empty string — by convention `"completed"`, `"stopped"` when a stopping rule fired, or `"capped"`) and an optional `cap` on the number of trials. Carried through, never graded. |
| `negative_control` | object | Optional; a second count population with its own `unit`, `numerator` and `denominator` (the same validity rule) and an optional `description`. It is reported as a **distinct population with its own denominator** and its own interval, never merged into the criteria. A `{"not_applicable": true, "reason": "..."}` disposition (issue #4523) is accepted here too. |

What governs a count entry:

- **The selected statistic is compared at full precision** — no tolerance in
  either direction. For 1 error in 40 trials, a strict `upper_bound < limit`
  criterion **fails** when the limit equals the endpoint that calculation
  emits and passes once the limit is above it. For 2 losses in 100 attempted
  transactions, an observed ceiling of `0.02` **passes on equality** and a
  ceiling of `0.019` fails.
- **Same exact interval as the expanded sample.** A criterion's fraction is
  the same `clopper-pearson` computation `yield.empirical` runs, so 39/40
  grades to the interval `[0.8684141415172346, 0.9993672550679507]` — exactly
  what the 40 binary samples `[1, ..., 1, 0]` against `min: 1` produce. The
  exact interval is defined from a single trial, so the two-sample floor a
  *sample standard deviation* needs does not apply; only a positive
  denominator does.
- **Precision is judged on each criterion's own denominator.** Every
  criterion carries the run's `target_ci_halfwidth` evaluated at its own `n`,
  as a precision-only `sample_size` block (`required_n_for_target` is `null`
  — the criterion itself is the claim). A shortfall warns and never fails the
  criterion, exactly as for a sample measurement.
- **`--limits` does not apply to a count entry**: each criterion carries its
  own threshold. `--measurement` selects an operating point by name like any
  other entry, and both entry kinds may share one document.
- A count entry is read from a **sample-set document**. `klt sim` never
  writes one; the count input grades simulation results supplied by the
  caller.

```bash
klt yield examples/yield/count-criteria.json
```

```
samples: examples/yield/count-criteria.json
source: sample-set  samples_analyzed: 140
confidence: 0.95  target_ci_halfwidth: 0.01
status: fail  measurements: 0  operating_points: 1

link_tt_1p80V_27C  status: fail  criteria: 2
  seed: 20261219
  stop: capped (cap 1000)
  criterion delivery [packet]: 39/40 lower_bound=0.868414 >= 0.975 -> NOT met
    interval [0.868414, 0.999367] at 95%, N=40; precision insufficient (+/-0.065477 vs target +/-0.01)
  criterion transaction_loss [transaction]: 2/100 observed=0.020000 <= 0.02 -> met
    interval [0.002431, 0.070384] at 95%, N=100; precision insufficient (+/-0.033976 vs target +/-0.01)
  negative control (ack gated off: no control packet is delivered) [packet]: 0/10 = 0.000000 [0.000000, 0.308497] at 95%, N=10
  warning: operating point 'link_tt_1p80V_27C' criterion 'delivery': N = 40 resolves the fraction only to +/-0.0655 at 95% confidence; 937 trials are needed for the requested +/-0.01
  warning: operating point 'link_tt_1p80V_27C' criterion 'transaction_loss': N = 100 resolves the fraction only to +/-0.0340 at 95% confidence; 753 trials are needed for the requested +/-0.01
```

The run exits `3`: the observed delivery rate is `0.975`, but what 39 of 40
support at 95% confidence is *at least 0.8684*, which does not reach the
declared `0.975`. The loss ceiling, an inclusive comparison on the observed
fraction, is met on equality. Each criterion is reported where it was
specified, so a consumer can re-check every target and its
confidence/precision qualification — the populated shape is under
[`operating_points[]`](#operating_points-entries).

### Deriving a sample set from two `klt sim` reports (`klt yield-samples`)

Issue [#2563](https://github.com/2AMLogic/klayout-tools/issues/2563). A
negative control (below) is a **second campaign** — the same testbench with a
deliberate defect seeded in — and `klt sim` cannot attach one campaign's
samples to another's report. `klt yield-samples` does it without any
caller-written extraction code:

```bash
klt yield-samples nominal.json --negative-control known-bad.json \
    --description 'seeded defect' --format json > samples.json
klt yield samples.json --format json > yield.json
```

```
klt yield-samples <nominal> --negative-control <report>
                  [--description <text>] [--measurement <name>]...
                  [--format text|json]
```

- `<nominal>` / `--negative-control` (required) — two **unedited** `klt sim
  --format json` Monte Carlo reports. Anything else (a sample-set document,
  a report with no `monte_carlo` corner, malformed JSON) is an error.
- `--description` — optional; recorded as every derived control's
  `description`.
- `--measurement` — derive only these nominal measurements (repeatable,
  comma-separated names accepted — the same convention as `klt yield`'s).
  Default: every measurement in the nominal report's rollup.
- `--format` — `text` (default, a summary) or `json`. **The `--format json`
  output is the sample-set document**: redirect it to a file and pass that
  file to `klt yield`. No unwrapping step is needed.

The command neither runs a simulation nor grades yield, and needs no native
extension.

**How the two populations are read.** Both reports go through the exact
reader `klt yield` applies to a sim report directly (above), so the rules
live in one place: only corners carrying a `monte_carlo` block are draws; a
`null` value is `errored`; a corner- or measurement-level `"inconclusive"`
grade excludes the draw once (a draw distrusted at both levels counts once);
`failed_unmeasurable`/`censored` come from each report's rollup entry. The
nominal measurement is exported in the sample-set shape above with its
`limits`, `source_corners`, `sample_corners`, all four counts,
`analytic_cross_check` and `sampling` intact, so **`klt yield samples.json`
reproduces `klt yield nominal.json`'s `distribution`, `capability`, `yield`,
`sample_size`, counts and per-corner `sigma_target` exactly** — the only
difference is the populated `negative_control`.

**Matching.** Measurements match by **exact name**, never by position.
Every selected nominal measurement needs exactly one companion measurement of
the same name with the same `unit` (two absent units match; an absent and a
present one do not). Extra companion measurements are ignored. Each of these
is an error naming the file and measurement: a missing companion, a name that
appears twice in either rollup, a unit mismatch, a measurement with no draw
at all in either report (not one sampled corner reports it — a control made
entirely of rollup `failed_unmeasurable` is still a valid draw), and a nominal
measurement that **already declares a `negative_control`** (it is never
silently replaced; deselect it with `--measurement` instead).

**Limits.** The control is always graded against the **nominal**
measurement's limits. The companion report's own limits are never read into
the derived document.

**The derived control.** `samples` are the companion's screened numeric
values; `failed_unmeasurable`/`censored` are its own counts; `errored` is
its `errored` **plus its `inconclusive`** count (the negative-control schema
has no `inconclusive` field; see the note under "Sample-set document" above
for why this is the same treatment, not a reclassification).

**The output.** The flat `--format json` payload is a sample-set document
plus two additive top-level keys `klt yield` ignores:

```json
{
  "schema_version": 1,
  "measurements": [
    {
      "name": "vos", "unit": "V",
      "samples": [0.0012, -0.0031, "..."],
      "errored": 1, "inconclusive": 4, "failed_unmeasurable": 2, "censored": 1,
      "limits": { "min": -0.5, "max": 0.5 },
      "source_corners": ["tt/1.800V/27C"],
      "negative_control": {
        "samples": [0.6012, 0.5969, "..."],
        "errored": 3, "failed_unmeasurable": 3, "censored": 2,
        "description": "seeded defect"
      },
      "analytic_cross_check": null,
      "sampling": null
    }
  ],
  "derivation": {
    "nominal": { "path": "nominal.json", "content_hash": "sha256:9f2c..." },
    "negative_control": {
      "path": "known-bad.json",
      "content_hash": "sha256:41ab...",
      "description": "seeded defect"
    },
    "measurements": [
      {
        "name": "vos",
        "negative_control": {
          "source_corners": ["ss/1.620V/125C"],
          "errored": 1,
          "inconclusive": 2,
          "errored_reported": 3
        }
      }
    ]
  }
}
```

| Field | Description |
| --- | --- |
| `schema_version` | This command's own payload version (`1`). |
| `measurements[]` | Sample-set entries, in nominal-rollup order (or `--measurement` order). See "Sample-set document" above. |
| `derivation.nominal` / `derivation.negative_control` | Each source's `path` as given on the command line, and the `sha256:` hash of **the exact bytes that were parsed** (each file is read once). Pass repo-relative paths if the document will be committed — see [`docs/json-contract.md`](../json-contract.md)'s committed-artifact rule. |
| `derivation.measurements[].negative_control` | Per measurement: the companion's `source_corners`, its original `errored` and `inconclusive` counts, and `errored_reported` (their sum, as written into the derived control). |

The output is deterministic — no timestamps; identical input bytes and
arguments give identical output bytes — and the inputs are only ever read.

**What `klt signoff` hashes.** A `klt yield` citation's freshness pin is the
hash of the single document its `samples` field names. In this workflow that
is the **derived sample set**, not the nominal campaign: adopting a negative
control moves the pin from `nominal.json` to `samples.json`. The derived
document carries both populations and both source hashes, so any change to
either campaign that is **re-derived** changes the pin and a stale expected
`content_hash` is rejected. The limitation: **`klt signoff` does not
recursively re-hash the campaigns `derivation` names.** Editing a source
report without re-running `klt yield-samples` leaves the pin satisfied — the
recorded source hashes are an audit trail for a reader (or a CI job that
re-derives and byte-compares), not live verification. Re-run the derivation
whenever either campaign changes.

Exit codes: `0` derived (document on stdout); `1` could not derive (any
error above; JSON error envelope on stderr under `--format json`, stdout
empty); `2` usage error (argparse — e.g. `--negative-control` missing).

### Run provenance and `spec_row`

T1 Monte Carlo evidence needs a recorded seed, sample count, negative control
and a statement of which process corners the MC was combined with. The report
carries these itself, so the committed artifact `klt signoff` cites states
them ([#2840](https://github.com/2AMLogic/klayout-tools/issues/2840)).

A sample-set document or sim report may carry an optional run-level **`provenance`** object
(deliberately not named `campaign`: `klt yield-campaign` already emits a
differently-shaped top-level `campaign` object). It is echoed verbatim
(unknown keys included) into the report's `source.provenance`; only the types
are validated, nothing is graded:

| Field | Type | Description |
| --- | --- | --- |
| `seed` | integer | RNG seed of the draw (`0` is valid). |
| `request_seeds` | object | Maps request names (typically `corner_matrix` entries) to integer RNG seeds, e.g. `{"tt": 101, "ss": 102}`. An empty object is valid. |
| `rng` | string | Simulator / generator identity. |
| `draws_per_population` | positive integer | Draws in each population (nominal, negative control). |
| `common_random_numbers` | boolean | Whether the same draws were reused across populations. |
| `corner_matrix` | array\<string\> | The process corners the MC was combined with (may be empty). |

For a multi-request campaign, `request_seeds` records the actual seed used by
each request. Use `seed` for the campaign's base seed if it has one, or omit it.

A malformed field (`seed: "abc"`, `corner_matrix: "tt"`) is a `YieldError`:
exit `1`, JSON error envelope.

`spec_row` (string, optional) may be set on a `measurements[]` entry of the
sample-set document or of a sim-report rollup entry, or on a `--limits`
measurement (the `--limits` value wins). It is echoed as
`measurements[].spec_row` (`null` when unset). Use a stable id for the
ratified row; it is the field a signoff consumer can match against a declared
row set (consumption is tracked separately in #2908).

**Sim report vs sample set.** A `klt sim` report input echoes its own
`environment.monte_carlo` (`{n, seed, vary}`) into `source.monte_carlo`, and
`source.provenance` is `null` unless the report also carries a top-level
`provenance` object. A sample-set input has `source.monte_carlo: null` and
takes its seed from `provenance`. `klt yield-samples` copies the nominal
report's `environment.monte_carlo` into the derived document's `provenance`
(`seed`, and `n` as `draws_per_population`) when well-typed, so the seed
survives the two-step flow; add `rng`, `corner_matrix` etc. by hand.

**Schema version: no bump.** Both additions are optional, additive keys
(`source.provenance`, `measurements[].spec_row`, both `null` when absent)
added outside the native response, whose `schema_version` check is
unchanged; grading is untouched.

### Ingesting a caller-driven transient-noise campaign

A waveform reducer can supply one value per draw to `klt yield` through a
sample-set document. For example, suppose a campaign writes `draws.csv` with
columns `metric,draw,value`. Each row contains the same metric, the integer
seed used for that draw, and its measured mean absolute voltage. This example
uses one valid row per seed and grades an upper limit of 0.1 V.

Capture the simulator identity and input digest when the harness runs. Here
the harness used ngspice 46, started its seed sequence at 42, and supplied
the same `noise.cir` to each draw. Use the identity your harness recorded.

```python
import hashlib
import json
from pathlib import Path

netlist = Path("noise.cir")
run = {
    "seed": 42,
    "engine": {"name": "ngspice", "version": "46"},
    "netlist_sha256": hashlib.sha256(netlist.read_bytes()).hexdigest(),
}
Path("campaign.json").write_text(json.dumps(run))
```

Import the waveform reducer's values. The resulting document records the
digest of `draws.csv` in `derivation.csv.content_hash`.

```sh
klt yield-csv draws.csv --group-by metric --value value --draw-col draw \
    --unit V --max 0.1 --format json > samples.json
```

Attach the campaign record and the spec row to that document. The draw seeds
below follow the order of the rows in this single-metric CSV.

```python
import csv
import json
from pathlib import Path

samples = json.loads(Path("samples.json").read_text())
run = json.loads(Path("campaign.json").read_text())
with Path("draws.csv").open(newline="") as stream:
    run["draw_seeds"] = [int(row["draw"]) for row in csv.DictReader(stream)]
samples["provenance"] = run
samples["measurements"][0]["spec_row"] = "transient_noise_mean_abs"
Path("campaign-samples.json").write_text(json.dumps(samples))
```

```sh
klt yield campaign-samples.json --format json > yield.json
```

In `yield.json`, check `measurements[0].n` against the number of draws and
`measurements[0].spec_row` against the declared row. The estimator echoes
the recorded engine, seed sequence and netlist digest in `source.provenance`.
These fields describe the caller's simulation. The `klt yield-csv` digest
identifies the CSV bytes used to derive the sample set.

### Deriving a sample set from a per-draw CSV (`klt yield-csv`)

Supply `--negative-control control.csv` to attach known-bad draws using the same
columns and nominal group names. Add `--description` to identify the injected
fault. The optional `--seed`, `--rng` and `--draws-per-population` flags carry
run settings into `source.provenance`. [Command example](yield-csv.md#paired-controls-and-run-provenance)


A Monte Carlo harness that is not a `klt sim` request (a shell-driven ngspice
campaign, say) usually persists one CSV row per draw. `klt yield-csv` turns
that file into the sample-set document above, so nobody hand-writes (and
quietly diverges on) the converter
([#2931](https://github.com/2AMLogic/klayout-tools/issues/2931)). **Shape
chosen: a derive step, mirroring `klt yield-samples`** — `klt yield`'s input
contract is unchanged, the sample-set document stays the single internal shape
into the estimator, and the ingest needs no native extension.

```bash
klt yield-csv trials.csv --group-by metric --value result \
    --status-col status --pass-value ok --draw-col draw_index \
    --unit V --min 1.15 --max 1.25 --format json > samples.json
klt yield samples.json --format json > yield.json
```

| Option | Meaning |
| --- | --- |
| `--group-by COL` | Each distinct value becomes one measurement (named after it), in first-seen order. |
| `--value COL` | The draw's value. |
| `--status-col COL --pass-value V` | Given together. A row whose status is not `V` counts `errored`; its value cell is not read. |
| `--draw-col COL` | Optional. A repeated (group, draw) pair is rejected. Without it duplicates are accepted as separate draws. |
| `--unit U`, `--min`, `--max`, `--target-yield` | Optional, applied to every measurement (`--limits` on `klt yield` still wins). |

Before the CSV header, lines starting with `#` are harness metadata. The
source hash covers the complete file, including this preamble, a UTF-8 BOM
and the original line endings. After the header, an unquoted record starting
with `#` is an error. Quote a first field that begins with `#`, including a
header name. A `#` inside a quoted multiline field is ordinary field data.

A passing row whose value is empty, non-numeric or non-finite (`nan`, `inf`)
counts `errored` — never dropped, never a sample.
Samples keep file order; the counts `klt yield` grades do not depend on it. A
missing column, empty file, header-only file or a group with no usable draw is
exit `1` with the JSON error envelope on stderr and stdout empty.

The `--format json` output is the sample-set document plus `schema_version` and
a `derivation.csv` block: `path` (as given; pass a repo-relative path if the
document is committed), `content_hash` (`sha256:` of the CSV bytes), `rows`,
and the column mapping used.

**What `klt signoff` hashes.** Same as the two-report flow above: the pin is
the hash of the **derived `samples.json`**, not the CSV. Re-deriving after the
CSV changes moves the pin; editing the CSV without re-deriving is not
re-checked (`derivation.csv.content_hash` is an audit trail, not live
verification). Re-run `klt yield-csv` whenever the CSV changes. A runnable
example lives in [`examples/yield/`](../../examples/yield/README.md).

### Spec-limits file (`--limits`)

The statement of what the design is being held to. It **wins** over whatever
limits the sample document carried — it is the caller's explicit spec.

```json
{
  "confidence": 0.95,
  "target_ci_halfwidth": 0.01,
  "min_samples": 2,
  "target_yield": 0.99,
  "measurements": {
    "vref":  { "min": 1.15, "max": 1.25, "target_yield": 0.99 },
    "iq_ua": { "max": 10.0 },
    "iss":   { "min": 0.0, "exclusive_min": true }
  }
}
```

- `measurements` (object, required) — keyed by measurement name. Each value
  may also carry a `spec_row` string (echoed, see above).
- The four run-level keys are defaults; a CLI flag beats the file, which
  beats the documented default. A run-level `target_yield` applies to every
  measurement that does not state its own.
- `target_sigma` and `min_converged_samples` (optional; per measurement or
  run-level default, per-measurement wins) declare a parametric qualification
  criterion and a minimum converged-sample count — see
  ["Sigma target and converged-N"](#sigma-target-and-converged-n). Invalid
  values (non-number or boolean, `target_sigma <= 0`, a negative or
  non-integer `min_converged_samples`) are an error (exit `1`).
- `target_sigma_scope` (optional; `"pooled"` — the default — or
  `"per_corner"`, per measurement or run-level default like `target_sigma`,
  and only applied to a measurement that has a `target_sigma`) says which
  population the sigma target is judged on — see
  ["Sigma target and converged-N"](#sigma-target-and-converged-n). Anything
  other than those two strings is an error (exit `1`).
- A measurement present in the sample document but **not** in this file keeps
  whatever limits it already had. A measurement that ends up with neither
  `min` nor `max` is skipped with a warning — unless it was named explicitly
  via `--measurement`, in which case it is an error.
- `exclusive_min`/`exclusive_max` (booleans, optional, default `false`) make
  the corresponding bound strict — `iss` above requires a sample to be
  *strictly* greater than `0.0`, not merely `>= 0.0`. A spec-limits file's
  `exclusive_min`/`exclusive_max` overrides the sample document's, the same
  way `min`/`max`/`target_yield` do. Setting either flag with no matching
  `min`/`max` value in the **merged** limits is an error, since a strictness
  flag with no bound to make strict is meaningless.

## What is computed

### Distribution fit

A **normal** fit (the only family Phase 1a fits; `model` exists so a later
family is additive rather than a shape change), reported with `mean`,
`stddev` (Bessel-corrected sample standard deviation, matching `klt sim`'s
own estimator), `min`/`max`/`median`, `skewness`, and `excess_kurtosis`.

Alongside it, an **Anderson-Darling** normality verdict with both parameters
estimated (`A2*`, Stephens' finite-`n` adjustment), against the 5% critical
value `0.787`:

| `verdict` | Meaning |
| --- | --- |
| `consistent` | The sample set is not inconsistent with a normal. |
| `rejected` | `A2*` exceeds the critical value — a warning says so, and the parametric estimate and Cpk should be treated as indicative only. |
| `insufficient_samples` | `N < 8`, below where the critical values apply; normality was **not** tested. |
| `degenerate` | Zero sample spread; the statistic is undefined. A bit-identical sample set, or one whose sample standard deviation is at or below `1e-12 * max(abs(mean), tiny)` (a floating-point rounding residue, e.g. 100 copies of `1.800306041`), counts as zero spread. A genuine relative spread of `1e-9` does not. |

### Two yield estimates, side by side

They fail in opposite directions, and disagreement is the useful signal:

| | `yield.empirical` | `yield.normal` |
| --- | --- | --- |
| `method` | `clopper-pearson` | `normal-delta` |
| Estimate | Fraction of samples inside the limits | The fitted normal's probability mass inside the limits |
| Interval | **Exact** binomial (Clopper-Pearson) | Delta method, propagating `Var(mu_hat) = sigma^2/n` and `Var(sigma_hat) = sigma^2/(2n)` |
| Assumes | Nothing about the distribution | Normality (check the verdict above) |
| Blind spot | Cannot see past the samples it has — with zero failures it can only bound from below | Extrapolates into a tail the samples never visited |

Clopper-Pearson rather than Wald/Wilson because a yield estimate lives
exactly where the normal approximation is worst: `p` near 1, often with zero
observed failures, where a Wald interval degenerates to the useless `[1, 1]`.
The parametric interval is clamped to `[0, 1]` (a probability cannot leave
it); a clamped endpoint is a signal that the approximation is being pushed
past where it is informative.

### Capability

| Field | Definition |
| --- | --- |
| `cp` | `(USL - LSL) / (6 sigma)` — `null` unless **both** limits are declared. |
| `cpk` | `min(USL - mu, mu - LSL) / (3 sigma)`, over whichever sides are declared. |
| `cpk_confidence_interval` | Bissell's normal approximation, `Cpk ± z * sqrt(1/(9n) + Cpk^2 / (2(n-1)))`. |
| `sigma_to_spec` | `3 * cpk` — the distance from the mean to the nearest limit, in sample standard deviations. |
| `sigma_to_spec_confidence_interval` | `3 ×` the `cpk` interval. |
| `limiting_side` | `"lower"` or `"upper"` — which limit `cpk` is measured against. |

All are `null` when the sample spread is zero (the fit is degenerate), using the same relative floor (`stddev <= 1e-12 * max(abs(mean), tiny)`) as the `degenerate` normality verdict.

### Degenerate (zero-spread) input

The threshold is defined once, in the `degenerate` row of the normality table
above: a bit-identical sample set, or a rounding-residue spread, counts as
zero spread. When it applies, the outcomes are:

| Field | Value |
| --- | --- |
| `distribution.stddev` | `0.0` |
| `distribution.normality.verdict` | `"degenerate"` |
| `distribution.normality.statistic` | `null` |
| `yield.normal` | `null` |
| `capability.*` (`cp`, `cpk`, their intervals, `sigma_to_spec`, `limiting_side`) | `null`; a `target_sigma` check reports `met: null` with `reason: "degenerate_fit"` |
| `yield.empirical` | Unaffected — still computed (Clopper-Pearson) from the samples |

The exit code and `status` are unchanged, and `schema_version` stays `1`:
`yield.normal` was already permitted to be `null`, so these are values the
existing contract allows, covered by the no-bump policy in
[`docs/json-contract.md`](../json-contract.md).

**Before 0.8.0** (#2909) a zero-spread sample set was reported differently:
`yield.normal` was a block (estimate `1.0`, interval `[1, 1]`), `stddev` was a
rounding residue such as `8.9e-16`, and the normality verdict was `rejected`.
A CI job that diffs committed reports across that boundary will see this as a
change in `yield.normal`, `stddev` and `normality`; it is the intended
classification change, not drift. Compare reports with `provenance` and the
`klt` package version pinned (see [`CHANGELOG.md`](../../CHANGELOG.md)).

### Sample-size verdict

Two different questions, answered separately, because they have different
answers:

| Field | Question |
| --- | --- |
| `required_n` | **Precision**: how many samples the interval needs to reach `target_ci_halfwidth` at the observed pass rate. |
| `required_n_for_target` | **The claim**: how many samples the *lower* bound needs to reach the declared `target_yield` at the observed pass rate. `null` when no `target_yield` was declared, or when the observed pass rate is already at or below it — in which case no sample count helps, and it is the design falling short, not the campaign. |
| `verdict` | `sufficient` only when both are satisfied; `insufficient` otherwise. |
| `method` | How `required_n` was derived: `clopper-pearson-zero-failures` or `normal-approximation`. |

`required_n` uses the exact zero-failure form when nothing failed — the
Clopper-Pearson interval is then `[(alpha/2)^(1/n), 1]`, so a half-width
`<= h` needs `n >= ln(alpha/2) / ln(1 - 2h)` — and the standard
`n = z^2 p(1-p) / h^2` otherwise. `required_n_for_target` is searched
directly against the same exact interval the report publishes, so the two can
never disagree.

### Pass / fail

A measurement that declares a `target_yield` **passes only if the lower
confidence bound reaches it** — a claim at the stated confidence, not a point
estimate that happened to clear the bar. A measurement with no `target_yield`
is `reported`: it can never fail, exactly as an unlimited measurement in `klt
sim` is reported and never failed. A measurement may additionally declare a
[`target_sigma` and/or `min_converged_samples`](#sigma-target-and-converged-n),
which can fail it or leave it `insufficient_evidence`.

That lower-bound comparison is inclusive and unchanged: a `target_yield`
equal to the emitted lower bound passes. A
[count entry](#count-entries-per-operating-point-binary-counts) is graded the
way each of its criteria says — the statistic it names against its literal
threshold, strictly or inclusively — and passes only when every criterion
does; one failed criterion fails the run.

### Sigma target and converged-N

Two optional, append-only criteria (issue #2873). A spec that declares
neither produces a byte-identical envelope to one from before they existed:
the `limits` echo, the `sigma_target`/`converged_n` blocks and the changed
statuses below appear **only when the corresponding key is declared**.

**`target_sigma: k`** — the sample mean ± `k` sample standard deviations must
lie inside `[min, max]`, which is exactly `capability.sigma_to_spec >= k`
(one-sided limits work: the limiting side is the declared one). It is a
comparison against an existing statistic, not a new one. The measurement
gains:

```json
"sigma_target": {
  "k": 4.0, "sigma_to_spec": 4.31, "lower_bound": 3.92,
  "gate": "lower_bound", "met": false
}
```

- **Gate rule: the lower bound, not the point estimate.** `met` is
  `capability.sigma_to_spec_confidence_interval.low >= k`, consistent with how
  `target_yield` gates on its lower bound — a claim at the stated confidence.
  Both numbers are reported so a consumer can see the point estimate cleared
  `k` while the bound did not (`gate` names the quantity judged on). The
  bound is the lower end of the two-sided `confidence` interval (Bissell's
  Cpk interval × 3).
- **Not evaluable ⇒ `met: null` plus a `reason`, never a pass.**
  `"degenerate_fit"` (zero sample spread: `sigma_to_spec` is `null`, not
  infinity) and `"importance_sampled"` (`capability` is computed from the
  unweighted draws, which are not a sample of the target distribution, so the
  criterion does not apply to importance-weighted measurements). A declared
  but non-evaluable criterion makes the measurement `insufficient_evidence`.
- `met: false` makes the measurement `fail` even when its `target_yield` is
  met or absent.

**`target_sigma_scope: "per_corner"`** (issue #9408) — the gate above runs
once on the pooled draw, and pooling *averages* across corners, so a
multi-corner Monte Carlo draw can pass it while one of its corners is below
`k` on its own. Declaring the scope `"per_corner"` (a spec without the key
keeps `"pooled"`, byte for byte) runs the same lower-bound rule once per
originating corner, on **that corner's own draw at that corner's own sample
count** — a corner with few draws gets the wide interval it has earned,
never a free ride on the pool's. The block gains a `corners` array, and
`met` becomes their conjunction:

```json
"sigma_target": {
  "k": 3.0, "sigma_to_spec": 3.38, "lower_bound": 3.29,
  "gate": "lower_bound", "met": false,
  "corners": [
    { "corner": "tt/1.800V/27C", "n": 2000, "sigma_to_spec": 7.99,
      "lower_bound": 7.70, "met": true },
    { "corner": "ss/1.620V/125C", "n": 2000, "sigma_to_spec": 2.50,
      "lower_bound": 2.41, "met": false }
  ]
}
```

- `sigma_to_spec`/`lower_bound` at the top stay the **pooled** figures — the
  ones the failing corner hid behind. Each `corners[]` entry carries
  `corner`, `n` (usable samples attributed to it), `sigma_to_spec`,
  `lower_bound` and `met`, plus `reason` when its `met` is `null`; corners
  follow first-seen order — `source_corners`' order first, then any corner
  only `sample_corners` names. Such a corner can only come from a
  hand-written sample set (a `klt sim`-derived draw fills both lists from the
  same corner ids); it is gated like the rest, and counts toward the
  more-than-one-corner test that decides whether the per-corner gate runs at
  all.
- **`met` is `false` if any corner is `false`; `null` if any corner is
  `null` and none is `false`; `true` only when every corner is `true`.** A
  definite failure is never masked by a shortfall of evidence, exactly as
  elsewhere, and each failing corner is named in a warning.
- **A corner with fewer draws than `min_samples` is `met: null` with
  `reason: "insufficient_samples"`** — never a pass. `min_samples` (default
  `2`) is the floor the whole measurement is already held to; raise it to
  insist on more draws per corner. A corner the input names but attributes
  no sample to has `n: 0` and the same outcome. `"degenerate_fit"` (zero
  spread within the corner) and `"importance_sampled"` apply per corner too;
  with several unevaluable corners the top-level `reason` is the first one's.
- The scope needs to know which sample came from which corner: the
  per-sample `sample_corners` a `klt sim` report carries (or a hand-written
  sample set supplies). A draw naming more than one corner without it is
  `met: null`, `reason: "attribution_missing"` — `insufficient_evidence`,
  never a silent pooled verdict. A draw from a single corner has nothing to
  tell apart, so it is judged once on the pooled figures and emits no
  `corners`; the `limits` echo still records the declared scope.
- Declaring a scope with no `target_sigma` to scope is an error (exit `1`),
  like an `exclusive_min` flag with no `min`.
- **Small per-corner `n` is the thing to plan for.** The bound is Bissell's
  interval at the corner's own `n`, so a corner with a handful of draws
  fails a `3` target on the width of its interval alone — the same "claim at
  the stated confidence" rule the pooled gate applies, at a smaller `n`.
  Read a failing corner's `sigma_to_spec` next to its `lower_bound`: a point
  estimate well above `k` with a bound below it is a draw that needs more
  samples, not necessarily a bad corner. Budget draws per corner, not per
  pool.
- Only `target_sigma` is scoped. `yield`, `distribution`, `capability` and
  `target_yield` stay pooled statements about the whole draw.

**`min_converged_samples: N`** — distinct from `min_samples` (a hard floor
that makes the run exit `1`). The measurement gains:

```json
"converged_n": {
  "n_requested": 120, "n_converged": 100,
  "min_converged_samples": 110, "verdict": "insufficient"
}
```

`n_requested` is the full draw, `n + errored + failed_unmeasurable +
censored + inconclusive`; `n_converged` is `n` (numeric-valued samples).
`errored`/`censored`/`inconclusive`/`failed_unmeasurable` draws therefore
reduce `n_converged` but never `n_requested`. `n_converged < N` ⇒
`verdict: "insufficient"` (`"sufficient"` otherwise) and the measurement is
`insufficient_evidence`. This reuses the `sufficient`/`insufficient`
vocabulary of [`sample_size.verdict`](#sample-size-verdict).

**Status precedence** (per measurement and for the run):
`fail` > `insufficient_evidence` > `pass` > `reported`. A definite failure is
never masked by a shortfall of evidence elsewhere. `insufficient_evidence`
means "nothing failed, but the evidence cannot decide" — it is **not** a pass
and **not** an error (exit `1`): the report is written and exits `4`.

**Schema policy: no `schema_version` bump.** Every new input key and output
field is additive-optional and absent unless declared. The two outcomes a
consumer can newly see — `status: "insufficient_evidence"` (exit `4`) and
`status: "fail"` caused by a `target_sigma` — can only occur for a spec that
opted in by declaring a new key, so no pre-existing spec changes verdict.
Consumers gate on `status` (see [Exit codes](#exit-codes)); `klt signoff`
treats `insufficient_evidence` as not passing (reason `undersized_sample`).
Issue #9408's `target_sigma_scope` and `sigma_target.corners` follow the same
rule — both absent unless the scope is `"per_corner"` — so a per-corner `fail` or
`insufficient_evidence` can only occur for a spec that opted in.
`klt yield-campaign` accepts all three keys in per-measurement `limits`
(run-level defaults are `klt yield --limits` only). `klt yield-samples`
output feeds `klt yield` unchanged and carries `sample_corners`, so the
per-corner gate survives that hop.

### Errored samples and conditional yield

A sample that did not contribute a usable number can mean one of four
different things, and `klt yield` distinguishes them with four separate
counts. The first three are all "no value was produced"; the fourth
(`inconclusive`) is the one where a value *did* exist and was set aside
anyway:

- **`errored`** — a **tooling** failure (the simulator crashed, the log was
  unparseable). Those draws carry no information about the design either way,
  so they are excluded from every statistic, *including the empirical yield's
  own denominator*: **`n`, not `n + errored`, is the yield denominator**.
  `yield.empirical` is therefore a *conditional* quantity when `errored > 0` —
  the fraction of the samples that produced a value which met spec, not the
  fraction of the whole draw.
- **`failed_unmeasurable`** — a **design** failure: the measurement's
  functional failure mode *is* the absence of a value — an extraction only
  defined while the circuit is in the regime the measurement assumes, a
  search that reports "no operating point in range" rather than a number at
  the endpoint, a `.meas` that simply does not trigger when the circuit
  misbehaves. For those, "no value" *is* the failure, so it is **counted as
  one**: `n + failed_unmeasurable` is the empirical yield's denominator, and
  every `failed_unmeasurable` draw is a non-passing draw in the numerator's
  complement. Like `errored`, it is excluded from `distribution`/`capability`
  — there is no value to fit a mean, stddev, or Cpk to.
- **`censored`** — neither of the above: the measurement's own **precondition**
  (a conditioning event, e.g. reaching a settled/converged/acquired state) was
  never satisfied inside the analysis window. Nothing failed in the tooling
  (the simulator ran cleanly), and no value-defining event was violated (the
  failure, if any, belongs to a *different* spec row — the one that bounds
  reaching the state at all) — the row being graded is simply **undefined**
  for this draw, not violated by it. `censored` gets **`errored`'s
  denominator treatment**, not `failed_unmeasurable`'s: it is excluded from
  both the numerator and denominator of `yield.empirical` (`n`, not
  `n + censored`, is the yield denominator), and — like both other
  categories — excluded from `distribution`/`capability`, since there is no
  value to fit.
- **`inconclusive`** — the draw produced a **real number**, and `klt sim`
  declined to vouch for it: either the value fell outside a declared
  `measurements[].plausible_range`/`options.node_voltage_bounds` (the solve
  converged somewhere physically impossible), or its whole corner was
  disqualified by `options.fail_on_diagnostic` (the solve narrated trouble the
  run does not trust). See
  [`docs/cli/sim.md`](sim.md#plausibility-bounds-optionsnode_voltage_bounds--measurementsplausible_range).
  Because the number exists, this is the one category the old
  `value is not None` filter could not catch — and the one where letting the
  draw through is actively dangerous rather than merely incomplete: a compact
  model evaluated far outside its fitted range can return a 500 V node
  voltage, which would drag the mean, inflate the sigma, and collapse the Cpk
  a spec verdict rests on. `inconclusive` therefore gets **`errored`'s
  denominator treatment**, not `failed_unmeasurable`'s: excluded from both the
  numerator and denominator of `yield.empirical` (`n`, not `n + inconclusive`,
  is the yield denominator), and excluded from `distribution`/`capability`.

  *Why `errored`'s treatment and not `failed_unmeasurable`'s* — the choice
  turns on what the draw is evidence **of**, not on whether a number arrived.
  `failed_unmeasurable` counts as a failure because the absence of a value
  *is* the design's failure mode: the draw is positive evidence the design
  missed spec. An inconclusive draw is the opposite: nobody knows whether the
  design passed or failed, because the only observation available is one the
  simulator itself disowns. Counting it as a failure would charge a tooling /
  model-validity problem to the design (a plausibility bound set slightly too
  tight would read as a yield loss); counting it as a pass would be worse.
  Excluding it makes `yield.empirical` an explicitly *conditional* quantity —
  the yield among draws that produced a trustworthy value — which is the only
  claim the data supports. This is also exactly what `klt sim`'s own Monte
  Carlo rollup already does with the same draw
  ([`docs/cli/sim.md`](sim.md#monte-carlo-statistics)'s `inconclusive` field),
  so the two verbs report the same population over the same report.

`klt yield` cannot tell the first three apart from the sample value alone (all
three start as `null`) — the caller states which one it is, and the tool says
which reading it published either way. `inconclusive` is different: on the
`klt sim` report path `klt yield` derives it from the report's own `status`
grading and the caller states nothing
([#1082](https://github.com/2AMLogic/klayout-tools/issues/1082),
[#1095](https://github.com/2AMLogic/klayout-tools/issues/1095),
[#2468](https://github.com/2AMLogic/klayout-tools/issues/2468),
[#2507](https://github.com/2AMLogic/klayout-tools/issues/2507)):

- **Any non-zero `errored`** (there is no threshold to cross) adds a
  per-measurement warning naming the errored fraction, stating that the
  estimate is conditional on the `n` samples that produced a value, and
  giving the whole-draw figure the yield would have if every errored sample
  were counted as a failure — so both readings are visible and the published
  one is an explicit upper bound on the other.
- **Any non-zero `failed_unmeasurable`** adds a distinct per-measurement
  warning naming the fraction and stating that, unlike `errored`, these draws
  are already counted as failures in `yield.empirical` below — not merely
  excluded and reported as a warning.
- **Any non-zero `censored`** adds its own distinct per-measurement warning
  naming the fraction (against the full draw, including `errored`/
  `failed_unmeasurable`, so a campaign's conditioning rate is visible) and
  stating that the measurement's precondition was never satisfied — not a
  tooling failure, and not a design failure charged to this row.
- **Any non-zero `inconclusive`** adds its own distinct per-measurement
  warning naming the fraction (against the full draw, like `censored`'s) and
  stating that a value existed but `klt sim` did not trust it — never
  "produced no value", which is the other three categories' premise.
- **The run-level `warnings`** array carries a matching line for each,
  so a reader scanning the top of the report is pointed at the measurement
  rather than having to notice a non-zero count next to the interval.
- **A measurement where every draw is `errored`/`failed_unmeasurable`/
  `censored`/`inconclusive`** (no trustworthy numeric sample survives) has
  nothing to fit a distribution to, so it does not produce a report at all: it
  fails the `min_samples` floor and the resulting error names all four counts,
  rather than reporting the draw as merely small. That is exit `1`, not a
  silent pass.
- **The full draw is always accounted for**: `n + errored +
  failed_unmeasurable + censored + inconclusive` is the total number of draws,
  on both input paths. No category silently shrinks the population without
  saying by how much — and on a `klt sim` report the same identity holds in
  `klt sim`'s own rollup (`n + errored + inconclusive`), over the same draws.

**If a missing value is a failure for your measurement, use
`failed_unmeasurable` to count it as one directly; if instead it means your
measurement's own precondition was never satisfied, use `censored`** — this is
what each field exists for. The earlier workaround (mapping a failing draw
onto a numeric sentinel value outside the limits before analysis) still works
and is not removed, but it pollutes `distribution`/`capability` with a
magnitude that was never measured; `failed_unmeasurable`/`censored` are now
the honest way to say "this draw failed the limit without producing a value"
versus "this draw's own precondition was never reached." Note that both
(like `negative_control`/`analytic_cross_check`/`sampling`) are metadata on
the measurement, so they are available on both the sample-set and `klt sim`
report input paths — unlike the sentinel-value workaround, which is only
possible on the sample-set path, since by the time a `klt sim` Monte Carlo
report exists the failed samples are already `null` and their identity is
gone unless the report's own rollup entry states a `failed_unmeasurable`/
`censored` count.

Making `klt yield` itself count *`errored`* samples as failures (an
`errored_policy` field, or a second yield block reported over the whole
draw) is deliberately **not** implemented here — that is a different,
still-tracked idea for the tooling-failure case specifically (see #1082);
it does not overlap with `failed_unmeasurable`, since a tooling failure
still carries no design information regardless of how it is counted.

### Negative control

Phase 1b ([#817](https://github.com/2AMLogic/klayout-tools/issues/817)): a
yield statistic that has never been shown to detect a bad design is not
evidence, it is an assumption. `negative_control` supplies a **seeded,
known-bad variant's own samples** — the same distribution a caller would draw
if the deliberate defect (a forced offset, a mismatch seed pushed past spec,
a corner known to fail) were injected — and `klt yield` checks that it
actually shows up as degraded yield, not just a lower point estimate:

```json
"negative_control": {
  "samples": [1.32, 1.34, "..."],
  "errored": 0,
  "failed_unmeasurable": 0,
  "censored": 0,
  "description": "vos forced to 0.6 V (12x the 0.05 V spec sigma)"
}
```

The negative control's own samples are analysed against the **same limits**
as the nominal measurement (its own `empirical`/`normal` yield estimate,
carrying its own confidence interval and `n` — the "never a bare point
estimate" rule applies here too). The verdict requires more than a lower
point estimate:

| `verdict` | Meaning |
| --- | --- |
| `detected` | The negative control's empirical yield is lower **and** its exact (Clopper-Pearson) confidence interval does not overlap the nominal measurement's — a difference too large to be sampling noise. |
| `not_detected` | The point estimates may differ, but the intervals overlap (or the control isn't even lower) — the deliberate defect did not show up as a statistically distinguishable degradation. |

| `not_applicable` | Not computed: the measurement **declared** that the seeded defect cannot degrade it by construction (see below). |

**Declaring "control not applicable"** ([#4523](https://github.com/2AMLogic/klayout-tools/issues/4523)):
a measurement the seeded defect can only *improve* (a one-sided defect applied
to a measurement it pushes the other way) can say so instead of carrying a
control that reads `not_detected`:

```json
"negative_control": {"not_applicable": true, "reason": "defect is one-sided; it can only improve this measurement"}
```

`reason` is required and must be a non-empty string, and `samples` cannot be
given alongside `not_applicable` — either is a `YieldError` (exit 1). The
report's `negative_control` for that measurement is then
`{"verdict": "not_applicable", "reason": "..."}` (no `yield`, `n` or
`nominal_empirical_estimate` keys — consumers that only match `detected` /
`not_detected` must handle this third value). `klt yield` does not judge
whether the reason is valid; `klt signoff` discloses it (see
[signoff.md](signoff.md)).

To build this block from a second `klt sim` campaign rather than by hand, see
["Deriving a sample set from two `klt sim` reports"](#deriving-a-sample-set-from-two-klt-sim-reports-klt-yield-samples).

`negative_control` is `null` when a measurement declares none. **A campaign
where no measurement declares a negative control at all — or whose negative
control is `not_detected` — is flagged with a run-level warning**, not
silently accepted; there is no exit-code change for this (see "Exit codes"
below), only the warning, so existing automation is not broken by adopting
this discipline.

**`failed_unmeasurable` gets the same treatment here as it does for the
nominal measurement** ([issue #1095](https://github.com/2AMLogic/klayout-tools/issues/1095)):
a negative control's `failed_unmeasurable` draws are counted as failures in
its own `yield.empirical`, not excluded. This matters specifically because a
deliberate defect can be *so* effective that it drives every negative-control
draw out of the measurable regime — before this issue, every such draw
vanished into `errored`, so the control's surviving samples were only the
ones that happened to still produce a value, and the self-check could report
`not_detected` for a defect that was working exactly as intended. A negative
control seeded entirely with `failed_unmeasurable` (`samples: []`,
`failed_unmeasurable: 20`) is a valid, checkable report — its `n` (the
numeric-sample count backing `yield.normal`) is `0` and `yield.normal` is
`null`, but `yield.empirical` is still well-defined (`0` numeric passes out
of `failed_unmeasurable` draws) and correctly reports `detected` when that
empirical yield is statistically below the nominal's.

**`censored` has the opposite polarity here**
([issue #2468](https://github.com/2AMLogic/klayout-tools/issues/2468)): a
negative control's own `censored` draws are excluded from both the numerator
and denominator of its `yield.empirical`, exactly like `errored` — they are
*not* counted toward the self-check's floor. A deliberate defect that only
ever drives negative-control draws into `censored` (rather than a real,
countable failure) carries no information about a degradation either way, so
there is nothing to report a `detected` verdict from; a negative control
seeded entirely with `censored` (`samples: []`, `censored: 20`,
`failed_unmeasurable: 0`) falls through to the same below-`min_samples` error
the nominal measurement would raise, naming the `censored` count for
diagnosis, rather than reusing `failed_unmeasurable`'s all-failure handling.

### Analytic cross-check

Also Phase 1b: where a closed-form distribution exists, `klt yield` compares
the empirical draw against it directly, rather than trusting the Monte Carlo
result on its own. `analytic_cross_check` names one of two models:

| `kind` | Fields | Prediction |
| --- | --- | --- |
| `ktc_noise` | `capacitance_f` (required), `temperature_k` (default `300`), `analytic_mean` (default `0`) | Thermal (`kT/C`) sampled-capacitor noise: `sigma = sqrt(kB * T / C)`. |
| `mismatch_offset` | `sigma` (required), `mean` (default `0`) | A mismatch-dominated offset/spread with a known sigma the caller has already evaluated (e.g. a Pelgrom-model prediction), in the measurement's own units. |

```json
"analytic_cross_check": { "kind": "ktc_noise", "capacitance_f": 1e-12 }
```

The check compares the analytic mean and stddev against the measurement's
own empirical mean/stddev, each with a confidence interval built from the
same asymptotic approximation the `normal` yield estimator's delta method
already relies on (`Var(mu_hat) = sigma^2/n`, `Var(sigma_hat) =
sigma^2/(2n)`):

| Field | Description |
| --- | --- |
| `analytic_mean`/`analytic_stddev` | The model's prediction. |
| `empirical_mean`/`empirical_stddev` | The sample's own fit (same numbers `distribution` reports). |
| `empirical_mean_confidence_interval`/`empirical_stddev_confidence_interval` | Confidence intervals for the two empirical numbers above, at the report's own confidence level. |
| `stddev_relative_delta` | `(empirical_stddev - analytic_stddev) / analytic_stddev`. |
| `mean_delta` | `empirical_mean - analytic_mean`, in the measurement's own units. |
| `verdict` | `consistent` only when **both** the analytic mean and stddev fall inside their empirical confidence intervals; `inconsistent` otherwise (with a warning). |

`analytic_cross_check` is `null` when a measurement declares none — there is
no requirement that every measurement have a closed form to check against;
only that when one exists, it is checked rather than assumed.

### Sampling strategies (variance reduction)

Phase 2b of epic #710
([#907](https://github.com/2AMLogic/klayout-tools/issues/907)): plain random
Monte Carlo needs sample counts that scale badly for a rare-event (high-sigma)
yield question — brute-forcing a 5-6 sigma tail estimate is impractical for
most canaries. `sampling` declares which strategy a measurement's `samples`
were drawn with, as an alternative to Phase 1's plain random Monte Carlo (the
default when `sampling` is omitted, or stated explicitly as
`{"strategy": "plain_random"}`):

| `strategy` | Fields | What it buys |
| --- | --- | --- |
| `plain_random` | (none) | Phase 1's baseline — every sample is an independent, equally-weighted draw. |
| `latin_hypercube` | `replicates` (integer, >= 2) | Stratified coverage: `samples` is `replicates` consecutive equal-sized Latin-hypercube designs, in that order. Replication is what makes the design's own variance estimable (McKay, Conover & Beckman 1979) — a single unreplicated LHS draw's within-sample proportion has a genuinely *smaller* true variance than an iid draw the same size (the whole point of stratifying), so scoring it with the plain Clopper-Pearson formula (which assumes iid) would understate what the design earned. |
| `importance` | `weights` (array\<number\>, one positive finite weight per sample, same order as `samples`) | Rare-event / high-sigma estimation: `samples` are drawn from a biased proposal distribution concentrated in the failure region, and `weights[i]` is the importance weight (`f_target(x_i) / f_proposal(x_i)`) that reweights draw `i` back to the target distribution. |

```json
"sampling": { "strategy": "latin_hypercube", "replicates": 6 }
```

```json
"sampling": { "strategy": "importance", "weights": [0.87, 1.42, "..."] }
```

A non-`plain_random` strategy adds a **third**, strategy-aware yield estimate
alongside `yield.empirical`/`yield.normal` (the "Two yield estimates" table
above is unaffected — the plain estimates are computed exactly the same way
regardless of `sampling`):

| `sampling.strategy` | `yield.variance_reduced.method` | Point estimate | Interval |
| --- | --- | --- | --- |
| `latin_hypercube` | `lhs-replicated` | Mean of each replicate's own empirical pass fraction | Normal approximation from the **across-replicate** spread — `se = stddev(replicate proportions) / sqrt(replicates)` |
| `importance` | `importance-weighted` | Horvitz-Thompson estimator: `sum(w_i * pass_i) / sum(w_i)` | Normal-approximation delta-method interval on the ratio estimator (the standard sandwich/robust variance for a self-normalized importance-sampling estimator; Hesterberg 1995) |

`null` for `plain_random` — `yield.empirical` already is that estimate, so
there is nothing to add. Every `variance_reduced` estimate still carries its
own `confidence_interval` and `n` — the "never a bare point estimate" rule
applies here exactly as it does everywhere else in this payload.

Each measurement also always carries a `sampling` report (even for
`plain_random`, so the strategy is never ambiguous by its absence):

| Field | Type | Description |
| --- | --- | --- |
| `strategy` | string | `"plain_random"` / `"latin_hypercube"` / `"importance"`. |
| `replicates` | integer \| null | Echoed from the request; `null` unless `strategy == "latin_hypercube"`. |
| `effective_sample_size` | number \| null | Kish's effective sample size for an importance-weighted draw — `(sum w)^2 / sum(w^2)`, "how many equally-weighted samples this reweighted draw is worth". Equals `n` exactly when every weight is equal, and falls toward `1` as the weight mass concentrates on a few draws. `null` unless `strategy == "importance"`. A campaign whose weights are highly concentrated (`effective_sample_size` under 5% of `n`) is flagged with a warning — the reweighted estimate then has far less statistical power than `n` alone would suggest. |

**The sampling strategy's effect on the sample-size verdict is surfaced
too**, not just the point estimate: `sample_size.variance_reduced` (`null`
unless `yield.variance_reduced` exists) is the same *precision* verdict as
`sample_size.observed_ci_halfwidth`/`required_n`, recomputed from the
strategy-aware estimate instead of the plain empirical interval:

```json
"sample_size": {
  "...": "the Phase 1 fields, unchanged",
  "variance_reduced": {
    "observed_ci_halfwidth": 0.0021,
    "target_ci_halfwidth": 0.01,
    "verdict": "sufficient"
  }
}
```

**Validated, not just implemented**: `native/yield/src/estimate.rs`'s own
test suite includes a matched-sample-count comparison against a known
analytic distribution for each strategy — `latin_hypercube` reaches a
measurably tighter confidence interval than plain random Monte Carlo at the
*same* total sample count (so it needs fewer samples than plain MC for the
same CI width, not just a coincidentally narrower one), and `importance`
resolves a one-sided 4-sigma tail (`Phi(4) = 0.99996833...`, a fail rate
~3.17e-5 that a 5000-sample plain-MC run at the same budget essentially never
observes even once) correctly centered on the analytic answer, using **fewer**
total samples than that plain-MC run. Both tests build their own sample sets
with a small, dependency-free, deterministically-seeded PRNG (no external
`rand` crate, per this crate's "dependency-free numerics" convention) —
genuinely random draws, not the exact quantile-grid construction Phase 1's
own tests use, since a variance-reduction claim has to be checked against
sampling noise, not sidestepped around it.

## Worked example

`examples/yield/` ships a synthetic, seeded 300-sample campaign for a
bandgap-shaped reference (`vref`, a two-sided 1.15–1.25 V window) and its
quiescent current (`iq_ua`, a one-sided 10 µA max), in **both** input shapes
over the identical draw:

| File | What it is |
| --- | --- |
| `mc-samples.json` | The sample-set document |
| `sim-report.json` | The same draw as a trimmed `klt sim` Monte Carlo report |
| `spec-limits.json` | The spec limits, with `target_yield: 0.99` on both |
| `generate.py` | Regenerates all three, byte-identically (fixed seed) |

```bash
klt yield examples/yield/mc-samples.json --limits examples/yield/spec-limits.json
```

```
samples: examples/yield/mc-samples.json
limits: examples/yield/spec-limits.json
source: sample-set  samples_analyzed: 600
confidence: 0.95  target_ci_halfwidth: 0.01
status: fail  measurements: 2

vref [V]  status: fail  N: 300
  limits: min(>=)=1.15 max(<=)=1.25 target_yield=0.99
  fit (normal): mean=1.2015 stddev=0.0159719 normality=consistent
  yield (empirical, clopper-pearson): 1.000000 [0.987779, 1.000000] at 95%, N=300
  yield (normal, normal-delta): 0.998172 [0.996626, 0.999718] at 95%, N=300
  capability: cp=1.0435 cpk=1.0122 [0.9227, 1.1016] sigma_to_spec=3.0365 limiting=upper
  sample size: insufficient (N=300, required>=183, observed +/-0.006110 vs target +/-0.01)
    to claim target_yield=0.99: N>=368
  negative control: none declared
  warning: measurement 'vref': no sample fell outside the limits, so the empirical
    yield is bounded only from below -- "at least 98.7779% at 95% confidence,
    N = 300" is the honest statement, not "100% yield"
  warning: measurement 'vref': the observed pass rate clears the 0.99 target, but
    N = 300 is too small to *claim* it at 95% confidence (the lower bound is
    0.987779); 368 samples at this rate would support the claim

...

warnings:
  no measurement declared a negative_control -- this campaign has no seeded,
    known-bad variant demonstrating that the statistics above can actually
    detect a degraded design; see docs/cli/yield.md#negative-control
```

This example deliberately declares no `negative_control`, so `klt yield`
flags it — the point being made in "Negative control" above: an unflagged
campaign is not the same thing as a checked one.

**Read the verdict, not the point estimate.** Not one of the 300 `vref`
samples missed the window, and a tool that stopped there would report "100%
yield". What is actually supported at 95% confidence is *at least 98.78%* —
which does **not** clear the declared 99% target, so the run exits `3`. The
campaign is not wrong; it is 68 samples short of being able to make the claim,
and the report says exactly that. Running `sim-report.json` instead produces
the identical statistics — the point of consuming the MC record format
directly.

## Real canary evidence

Phase 1c of epic #710
([#818](https://github.com/2AMLogic/klayout-tools/issues/818)) ran `klt
yield` end to end against a real canary's existing Monte Carlo campaign,
rather than the synthetic data above, to prove the statistical T1-row
evidence this command produces is actually consumable by a signoff
aggregator — not just by its own worked example.

**Canary and campaign chosen**: `2AMLogic/gf180-sar-adc`'s
`sim/mc-cdac-mismatch/` — CDAC unit-capacitor mismatch → INL/DNL, against
the block's **ratified** spec row ("INL / DNL, < 1 LSB baseline / < 0.5 LSB
stretch, untrimmed, 3σ Monte Carlo mismatch"). This was the more complete of
the two candidate canaries' existing MC records at the time: `N = 20000` raw
per-trial samples (vs. the bandgap canaries' `N = 300`), a ratified spec
window to grade against (vs. `sky130-bandgap`'s still-DRAFT spec), and the
source experiment's own closed-form Pelgrom-law sigma prediction already on
record — a ready-made analytic cross-check input, not one this exercise had
to invent.

**What was real, what was new**: the `N = 20000` DNL/INL draw
(`sim/mc-cdac-mismatch/runs/20260801-093800-c033611/trials_n20000.csv`) is
the canary's own pre-existing, committed simulation output — reused as-is,
reformatted (not re-simulated) into `klt yield`'s sample-set shape. The one
genuinely new simulation is the negative control: the same experiment's own
`mc_cdac_mismatch.py` tool, re-run with the unit-cap mismatch sigma forced
to 3x the calibrated design value (`sigma_u = 2.211629342323457 %`,
`N = 2000`, seeded) — a real, re-runnable defect injection, not a synthetic
offset.

**Result** (`klt yield mc-samples.json --limits spec-limits.json --format
json`, run from the evidence bundle below):

| Measurement | Limits | Status | `sigma_to_spec` | Negative control | Analytic cross-check |
| --- | --- | --- | --- | --- | --- |
| `dnl_at_256_lsb_baseline` | ±1.0 LSB | pass | 5.975 | detected | consistent (Δ +0.37%) |
| `dnl_at_256_lsb_stretch` | ±0.5 LSB | **fail** | 2.986 | detected | consistent |
| `inl_at_256_lsb_baseline` | ±1.0 LSB | pass | 11.954 | **not_detected** | consistent (Δ +0.27%) |
| `inl_at_256_lsb_stretch` | ±0.5 LSB | pass | 5.975 | detected | consistent |

Two findings are worth calling out because they are exactly what "read the
verdict, not the point estimate" (above) means in practice on a real
campaign, not a synthetic one:

- `klt yield`'s independently-computed `sigma_to_spec` (5.975 DNL / 11.954
  INL, ±1 LSB baseline) agrees with the source experiment's own
  bespoke-script `sigma_at_spec` (5.978 / 11.957,
  `summary_n20000.json`) to 3 significant figures — an independent
  cross-check that neither tool's arithmetic is wrong, computed two
  different ways from the same raw draw.
- The negative control is `not_detected` on `inl_at_256_lsb_baseline`: a 3x
  sigma-scale defect is not big enough to push INL's yield measurably below
  1.0 against the *loose* ±1 LSB limit (it does show up against the tighter
  ±0.5 LSB stretch limit, on the same samples). This is the honest, expected
  behavior the negative-control mechanism is supposed to surface — a defect
  detector's power depends on the limit it is checked against, and a single
  campaign-wide "detected/not detected" summary would have hidden exactly
  this.

**Evidence bundle**
([2AMLogic/gf180-sar-adc#149](https://github.com/2AMLogic/gf180-sar-adc/pull/149),
record
[`20260812-132011-f613571.md`](https://github.com/2AMLogic/gf180-sar-adc/blob/main/sim/mc-cdac-mismatch/records/20260812-132011-f613571.md)):
`sim/mc-cdac-mismatch/yield-evidence/` carries `build_yield_evidence.py`
(the deterministic, re-runnable script that reformats the real CSVs into
`klt yield`'s input shape — it invents no numbers), `mc-samples.json`,
`spec-limits.json`, and the committed `klt-yield-report.json`/`.txt`
outputs, recorded in the canary's `sim/` directory per its own append-only
evidence convention (new record, nothing edited or superseded).

### Consumable by a signoff aggregator without bespoke parsing

`klt-yield-report.json` is a stock `klt yield --format json` envelope —
`klt signoff --manifest`'s Phase 2a binding
([`signoff.md`](signoff.md#tier-verdict-report---manifest), issue #870)
already classifies this exact shape by content (`measurement_count` + a
`source` object), so a block manifest can cite it with **zero
canary-specific parsing**, either command-backed:

```json
"6": {
  "command": ["klt", "yield", "mc-samples.json", "--limits", "spec-limits.json", "--format", "json"],
  "cwd": "sim/mc-cdac-mismatch/yield-evidence/"
}
```

or file-backed, to grade against the exact committed report without
re-running anything:

```json
"6": {"file": "sim/mc-cdac-mismatch/yield-evidence/klt-yield-report.json"}
```

### Checked against the T1 statistical-row bar

[`docs/design-evidence-tiers.md`](../design-evidence-tiers.md) item 6
("Statistical claims carry Monte Carlo evidence") requires a recorded seed,
sample count, a deterministic negative control, and results **combined
with (not instead of) process corners**. This evidence bundle satisfies the
first three plainly (seeds `20260801` nominal / `99109901` negative
control; `N = 20000` nominal / `N = 2000` negative control; a real, seeded,
detected-on-3-of-4-rows negative control) but is honest about the fourth:
it is the **mismatch leg only** — `sim/mc-cdac-mismatch/`'s own scope
statement excludes the PVT-corner axis by design (mismatch is not a
supply/temperature-corner phenomenon), and combining it with
`sim/adc-inl-dnl/`'s separate process-corner leg into one verdict is not
done here. Per the doc's own "Coverage honesty" rule, that gap is part of
the claim, not hidden by it: this bundle is complete, real, T1-row
statistical evidence for the mismatch leg of item 6, not yet a closed
item-6 claim for the full ratified spec row.

## JSON schema (the contract)

```json
{
  "samples": "examples/yield/mc-samples.json",
  "limits": "examples/yield/spec-limits.json",
  "samples_sha256": "sha256:979a9897e896480b2b78d526bff6fa55f63223f07d975d2b51ba2181ba1dc8e4",
  "limits_sha256": "sha256:9c4d36aa772a80479de9f8ede0c839285a0be690c2826c29475cced21b4c58d7",
  "source": {
    "kind": "sample-set",
    "netlist": null,
    "monte_carlo": null,
    "provenance": null,
    "sample_count": 600,
    "native": {"module": "klt_yield_native", "version": "0.2.0"}
  },
  "schema_version": 1,
  "confidence": 0.95,
  "target_ci_halfwidth": 0.01,
  "min_samples": 2,
  "status": "fail",
  "measurement_count": 2,
  "measurements": [
    {
      "name": "vref",
      "unit": "V",
      "n": 300,
      "errored": 0,
      "failed_unmeasurable": 0,
      "censored": 0,
      "inconclusive": 0,
      "limits": { "min": 1.15, "max": 1.25, "target_yield": 0.99 },
      "source_corners": [],
      "distribution": {
        "model": "normal",
        "mean": 1.201501763333333,
        "stddev": 0.015971884739161467,
        "min": 1.163617,
        "max": 1.249805,
        "median": 1.201084,
        "skewness": 0.0711006078204,
        "excess_kurtosis": -0.2162306276710,
        "normality": {
          "test": "anderson-darling",
          "statistic": 0.2171564757018,
          "critical_value": 0.787,
          "significance": 0.05,
          "verdict": "consistent"
        }
      },
      "yield": {
        "empirical": {
          "method": "clopper-pearson",
          "estimate": 1.0,
          "confidence": 0.95,
          "confidence_interval": { "low": 0.987779025305707, "high": 1.0 },
          "n": 300
        },
        "normal": {
          "method": "normal-delta",
          "estimate": 0.998172285990072,
          "confidence": 0.95,
          "confidence_interval": { "low": 0.9966262637409, "high": 0.9997183082392 },
          "n": 300
        },
        "variance_reduced": null
      },
      "capability": {
        "cp": 1.043500309378121,
        "cpk": 1.0121584993192079,
        "cpk_confidence_interval": { "low": 0.9226947359884, "high": 1.1016222626500 },
        "sigma_to_spec": 3.036475497957624,
        "sigma_to_spec_confidence_interval": { "low": 2.7680842079653, "high": 3.3048667879500 },
        "limiting_side": "upper"
      },
      "sample_size": {
        "n": 300,
        "observed_ci_halfwidth": 0.0061104873471465,
        "target_ci_halfwidth": 0.01,
        "required_n": 183,
        "required_n_for_target": 368,
        "verdict": "insufficient",
        "method": "clopper-pearson-zero-failures",
        "variance_reduced": null
      },
      "negative_control": null,
      "analytic_cross_check": null,
      "sampling": {
        "strategy": "plain_random",
        "replicates": null,
        "effective_sample_size": null
      },
      "status": "fail",
      "warnings": ["..."]
    }
  ],
  "warnings": ["..."]
}
```

`negative_control` is `null` above because the worked example declares
none — see "Negative control" for its populated shape
(`{"description", "n", "errored", "failed_unmeasurable", "censored", "yield",
"nominal_empirical_estimate", "degradation_detected", "verdict"}`) and
"Analytic cross-check" for
`analytic_cross_check`'s (`{"kind", "analytic_mean", "analytic_stddev",
"empirical_mean", "empirical_stddev",
"empirical_mean_confidence_interval", "empirical_stddev_confidence_interval",
"stddev_relative_delta", "mean_delta", "verdict"}`). `yield.variance_reduced`
and `sample_size.variance_reduced` are likewise `null` above because the
worked example declares no `sampling` strategy — see "Sampling strategies
(variance reduction)" for their populated shapes
(`{"method", "estimate", "confidence", "confidence_interval", "n"}` and
`{"observed_ci_halfwidth", "target_ci_halfwidth", "verdict"}` respectively).

### Top-level fields

| Field | Type | Description |
| --- | --- | --- |
| `schema_version` | integer | Version of this command's JSON shape (starts at `1`; per-command, per [`docs/json-contract.md`](../json-contract.md)). |
| `samples` | string | Echo of the `<samples>` argument. |
| `limits` | string \| null | Echo of `--limits`, or `null`. |
| `samples_sha256` | string | `sha256:`-prefixed SHA-256 of the **exact bytes** of the `<samples>` file that were parsed — the file as stored, so a gzip-compressed input is hashed compressed. What [`--check`](#verifying-a-committed-report---check) re-hashes. Additive, no `schema_version` bump; a report written before [#10807](https://github.com/2AMLogic/klayout-tools/issues/10807) carries neither digest. |
| `limits_sha256` | string \| null | The same for the `--limits` file, or `null` when none was given. |
| `source` | object | `kind` (`"sim-report"` or `"sample-set"`), `netlist` (string \| `null`), `monte_carlo` (echoed from a sim report, else `null`), `provenance` (the echoed [run provenance](#run-provenance-and-spec_row) block, else `null`), `sample_count` (usable samples analysed across every reported measurement, plus the `denominator` of every count criterion), and `native` (e.g. `{"module": "klt_yield_native", "version": "0.2.0"}`). The version comes from the loaded extension, including for source builds without distribution metadata. |
| `confidence` | number | Effective two-sided confidence level. |
| `target_ci_halfwidth` | number | Effective sample-size target. |
| `min_samples` | integer | Effective per-measurement minimum. |
| `status` | string | `"pass"`, `"fail"`, `"insufficient_evidence"` or `"reported"` (no measurement declared a `target_yield`, `target_sigma` or `min_converged_samples`, and no count entry was graded). Precedence `fail` > `insufficient_evidence` > `pass` > `reported`. |
| `measurement_count` | integer | `== len(measurements)`. |
| `measurements` | array\<object\> | One entry per analysed measurement, in input order. |
| `operating_points` | array\<object\> | **Only when [count entries](#count-entries-per-operating-point-binary-counts) were graded:** one entry per count entry, in input order — see [`operating_points[]` entries](#operating_points-entries). Omitted, not emitted empty, from a sample-array report (additive, no `schema_version` bump). |
| `warnings` | array\<string\> | Run-level warnings (skipped measurements, no `target_yield` declared, no measurement declared a `negative_control`, one that did not detect degradation, one that [excluded errored samples](#errored-samples-and-conditional-yield) from its denominator, one that [counted `failed_unmeasurable` draws as failures](#errored-samples-and-conditional-yield), or one that [excluded `censored` or `inconclusive` draws](#errored-samples-and-conditional-yield) from its denominator), followed by the core's own. |

> **`source.netlist` is always a plain string (or `null`).** From `klt sim`'s
> `schema_version` 2 onward, a sim report's own top-level `netlist` field is a
> `{path, scope}` object rather than a raw path string (it stops absolute paths
> outside the invocation's repo from leaking into committed evidence — see
> [`sim.md`](sim.md)). `klt yield` unwraps it: `source.netlist` carries the
> resolved repo-relative path string, or `null` when the netlist lives outside
> the repo. Schema-v1 sim reports (a raw string) are echoed unchanged, so this
> command's own contract is unchanged in either direction.

### `measurements[]` entries

| Field | Type | Description |
| --- | --- | --- |
| `name`/`unit` | string / string \| null | Echoed from the input. |
| `n` | integer | Usable **numeric** samples — the population `distribution`/`capability` are computed over. Not the same as `yield.empirical.n` once `failed_unmeasurable` is non-zero — see below. `censored`/`inconclusive` never change it. |
| `errored` | integer | Samples excluded because they had no usable value (a tooling failure). Excluded from `yield.empirical`'s denominator too: `n + errored` is part of the total draw, not the yield denominator. Non-zero adds two `warnings` entries: the exclusion itself, and that the yield is conditional on the `n` samples that produced a value — see ["Errored samples and conditional yield"](#errored-samples-and-conditional-yield). |
| `failed_unmeasurable` | integer | Draws that left the measurement's regime and produced no value (a design failure, not a tooling one). **Counted as failures** in `yield.empirical`'s numerator's complement and denominator — `yield.empirical.n == n + failed_unmeasurable` — while still excluded from `distribution`/`capability` like `errored`. Non-zero adds a per-measurement warning and a matching run-level one — see ["Errored samples and conditional yield"](#errored-samples-and-conditional-yield). |
| `censored` | integer | Draws whose measurement precondition was never satisfied inside the analysis window (neither a tooling failure nor a design failure charged to this row). **Gets `errored`'s denominator treatment**: excluded from both the numerator and denominator of `yield.empirical` (unlike `failed_unmeasurable`), and excluded from `distribution`/`capability` like both other categories. Non-zero adds its own distinct per-measurement warning (naming the rate against the full draw) and a matching run-level one — see ["Errored samples and conditional yield"](#errored-samples-and-conditional-yield). |
| `inconclusive` | integer | Draws whose value *existed* but was not trustworthy — `klt sim` graded the measurement, or its whole corner, `"inconclusive"` (a plausibility-bound violation, or an `options.fail_on_diagnostic` disqualification). The only category here that is not a missing value, and the only one derived from the input report rather than supplied by the caller (on the sim-report path). **Gets `errored`'s denominator treatment**: excluded from both the numerator and denominator of `yield.empirical`, and from `distribution`/`capability` — the same exclusion `klt sim`'s own Monte Carlo rollup applies to the same draw, so the two verbs report the same population. Non-zero adds its own distinct per-measurement warning (naming the rate against the full draw) and a matching run-level one — see ["Errored samples and conditional yield"](#errored-samples-and-conditional-yield). |
| `limits` | object | The **merged** limits actually used (`min`/`max`/`target_yield`/`target_sigma`/`target_sigma_scope`/`min_converged_samples`, each present only when set — `target_sigma_scope` only when it is `"per_corner"`, so a declared `"pooled"` is omitted like the default; `exclusive_min`/`exclusive_max` are echoed back only when `true` — the default `false` is omitted). |
| `source_corners` | array\<string\> | Originating corners the draw was pooled from. |
| `spec_row` | string \| null | Echo of the input's `spec_row` label (the `--limits` one wins), else `null`. |
| `distribution` | object | See "Distribution fit" above. |
| `yield` | object | `empirical` (always present -- its own `n` is `n + failed_unmeasurable`, not `n` alone, once `failed_unmeasurable` is non-zero; `censored`/`inconclusive` never change it), `normal` (`null` when the fit is degenerate), and `variance_reduced` (`null` unless `sampling.strategy` is `latin_hypercube`/`importance`) — see "Two yield estimates" and "Sampling strategies (variance reduction)". |
| `capability` | object | See "Capability" above. |
| `sample_size` | object | See "Sample-size verdict" above; its own `variance_reduced` field is `null` unless `yield.variance_reduced` exists — see "Sampling strategies (variance reduction)". |
| `negative_control` | object \| null | `null` unless the input declared one — see "Negative control" above. |
| `analytic_cross_check` | object \| null | `null` unless the input declared one — see "Analytic cross-check" above. |
| `sampling` | object | Always present, even for the `plain_random` default — see "Sampling strategies (variance reduction)" above. |
| `sigma_target` | object | **Only when `limits.target_sigma` is declared:** `k`, `sigma_to_spec`, `lower_bound`, `gate` (`"lower_bound"`), `met` (`true`/`false`/`null`) and, when `met` is `null`, `reason` — see ["Sigma target and converged-N"](#sigma-target-and-converged-n). Under `target_sigma_scope: "per_corner"` on a draw naming more than one corner it also carries `corners[]` (`corner`/`n`/`sigma_to_spec`/`lower_bound`/`met`, plus `reason` when `met` is `null`); the top-level figures stay pooled and `met` is the corners' conjunction. |
| `converged_n` | object | **Only when `limits.min_converged_samples` is declared:** `n_requested`, `n_converged`, `min_converged_samples`, `verdict` (`"sufficient"`/`"insufficient"`). |
| `status` | string | `"pass"`, `"fail"`, `"insufficient_evidence"` or `"reported"`. |
| `warnings` | array\<string\> | Per-measurement warnings (non-normal fit, a one-sided interval, an insufficient `n`, [excluded errored samples and the conditional yield](#errored-samples-and-conditional-yield), [`failed_unmeasurable` draws counted as failures](#errored-samples-and-conditional-yield), [`censored`/`inconclusive` draws excluded from the denominator](#errored-samples-and-conditional-yield), pooled corners, a corner failing or not evaluable under a per-corner `target_sigma`, a negative control that did not degrade, an inconsistent analytic cross-check). |

### `operating_points[]` entries

Present only when [count entries](#count-entries-per-operating-point-binary-counts)
were graded — the report of `examples/yield/count-criteria.json` above:

| Field | Type | Description |
| --- | --- | --- |
| `name` | string | Echoed from the input. |
| `seed` | integer \| string \| null | The supplied simulation seed, carried through verbatim — an integer in the range `-2^63` to `2^64 - 1` is echoed as that exact integer; `null` when none was supplied. |
| `stop` | object \| null | The supplied stopping/cap outcome: `outcome` and, when supplied, `cap`. `null` when none was supplied. Never graded. |
| `criteria` | array\<object\> | One entry per declared criterion, in input order — see below. |
| `negative_control` | object \| null | `null` unless one was supplied. A count population carries `unit`, `numerator`, `denominator`, `description` and `estimate` (`{method, estimate, confidence, confidence_interval, n}` with the control's **own denominator** as `n`) — a distinct population, never merged into the criteria. A `not_applicable` disposition carries `verdict: "not_applicable"` and `reason`. |
| `status` | string | `"pass"` when every criterion passed, else `"fail"`. |
| `warnings` | array\<string\> | Per-criterion precision shortfalls (each names its criterion and denominator). |

Each `criteria[]` entry reports the comparison where it was specified:

| Field | Type | Description |
| --- | --- | --- |
| `name`/`unit` | string | Echoed from the input; `unit` is the sample unit the fraction is over. |
| `numerator`/`denominator` | integer | The graded count pair. |
| `statistic` | string | Echoed: `"observed"`, `"lower_bound"` or `"upper_bound"`. |
| `value` | number | The selected statistic at full precision — the observed fraction, or the interval endpoint `statistic` names. |
| `comparator` | string | Echoed: `"<"`, `"<="`, `">"` or `">="`. |
| `threshold` | number | Echoed literal target. |
| `verdict` | string | `"pass"` when `value comparator threshold` holds, else `"fail"`. |
| `estimate` | object | `{"method": "clopper-pearson", "estimate", "confidence", "confidence_interval": {"low", "high"}, "n"}` for the count pair: `n` is `denominator`, and the interval is the two-sided exact binomial interval at the run's `confidence` — the same one the expanded binary sample produces. |
| `sample_size` | object | The precision qualification evaluated on this criterion's **own** denominator: `n`, `observed_ci_halfwidth`, `target_ci_halfwidth`, `required_n`, `verdict` (`"sufficient"`/`"insufficient"`), `method`, `required_n_for_target` (always `null` — the criterion is the claim) and `variance_reduced` (`null`) — see "Sample-size verdict". |

## Verifying a committed report: `--check`

A yield report is only trustworthy for as long as the files it was computed
from are still the files on disk — and until
[#10807](https://github.com/2AMLogic/klayout-tools/issues/10807) a report
said only *where* its inputs were: `samples` and `limits` were paths, with
nothing to compare against. `klt yield` now records a digest of each input
(`samples_sha256`, `limits_sha256` above), and `--check` is the reader half:
the command an item-8 `envelope_checks` entry runs over a cited yield report
([`signoff.md`](signoff.md)).

```bash
klt yield --check yield-report.json
klt yield --check yield-report.json --format json
```

**Which bytes are hashed.** Each input is read once and the digest is over
those exact bytes — the file **as stored**. A gzip-compressed input is
therefore hashed compressed (the same bytes `klt signoff` re-hashes for a
yield citation), and `--check` applies the identical rule, so the two sides
always compare like with like. The digest answers *"is this the file that was
analysed?"*, not *"are the statistics the same?"*: re-saving a plain file as
gzip, or a whitespace edit, changes it although no parsed value moved.

**Where the inputs are looked for.** `samples` and `limits` are recorded
exactly as typed, and `--check` resolves a relative one against the
**current working directory** — the convention `klt drc --check`
established — never against the report's own directory. Run `--check`, and
write the `cwd` of an `envelope_checks` entry, where the original `klt yield`
was run. When a missed input does exist beside the report, the row's
`input_not_found` block says so.

**Payload.** The shared `--check` payload — `schema_version`, `mode:
"check"`, `report`, `status`, `checks[]` — with one row per recorded input:

```json
{
  "schema_version": 1,
  "mode": "check",
  "report": "yield-report.json",
  "status": "match",
  "checks": [
    {
      "field": "samples_sha256",
      "file": "examples/yield/mc-samples.json",
      "expected": "sha256:979a9897e896480b2b78d526bff6fa55f63223f07d975d2b51ba2181ba1dc8e4",
      "actual": "sha256:979a9897e896480b2b78d526bff6fa55f63223f07d975d2b51ba2181ba1dc8e4",
      "match": true
    },
    {
      "field": "limits_sha256",
      "file": "examples/yield/spec-limits.json",
      "expected": "sha256:9c4d36aa772a80479de9f8ede0c839285a0be690c2826c29475cced21b4c58d7",
      "actual": "sha256:9c4d36aa772a80479de9f8ede0c839285a0be690c2826c29475cced21b4c58d7",
      "match": true
    }
  ]
}
```

| Exit | `status` | Meaning |
| --- | --- | --- |
| `0` | `match` | Every input the report names re-hashes to its recorded digest. |
| `3` | `drifted` | An input was edited, cannot be located, or has no recorded digest. The failing row's `field` names which file — `samples_sha256` or `limits_sha256`; a missing one carries `input_not_found` (the path looked for, and where to run from), a report without the digest reads `status: "not_recorded"`. |
| `1` | — | The report itself is missing, unreadable or not JSON. |

- `--check` takes no `<samples>` argument and no analysis option
  (`--limits`, `--confidence`, `--target-ci-halfwidth`, `--min-samples`,
  `--measurement`); each combination is a usage error (exit `2`).
- It needs no `klt_yield_native` extension, PDK or network, and writes
  nothing — safe on a CI runner or inside an `envelope_checks` entry.
- A report written before the digests existed has nothing to compare:
  `--check` exits `3` and each of its rows reads `not_recorded`. It is never
  reported as `match`. Re-run `klt yield` on the same inputs and cite the
  new report.

**What `--check` does not cover.** It verifies the files the report names
directly, and nothing behind them:

- A **derived sample set** — from
  [`klt yield-samples`](#deriving-a-sample-set-from-two-klt-sim-reports-klt-yield-samples)
  or [`klt yield-csv`](#deriving-a-sample-set-from-a-per-draw-csv-klt-yield-csv)
  — records the campaigns it was derived from in its `derivation` block,
  with their own hashes. Those campaigns are **not** re-hashed here; only the
  derived file is.
- A `klt sim` **Monte Carlo report** used as the samples input is hashed as
  one file. The **netlist** behind it is not: [`klt sim --check`](sim.md)
  re-hashes that closure, and is the freshness command for the netlist.
- A [`klt yield-campaign`](yield-campaign.md) report names the
  **generated** sample-set file under its output directory, and its
  `limits` is `null`: a `--check` of one covers that file, not the campaign
  spec that launched it.

## Why Rust

The statistics core follows
[`docs/ARCHITECTURE.md`](../ARCHITECTURE.md)'s "Where Rust code lives"
convention. It is dependency-free numerics: `erfc` (Cody's rational
Chebyshev approximations), the inverse normal CDF (Acklam + a Halley
refinement), Lanczos log-gamma, and the regularized incomplete beta by
modified-Lentz continued fraction — the last of which is what makes the
*exact* Clopper-Pearson interval available at all, rather than only a
normal approximation. Each is a published, citable algorithm with its own
closed-form unit test, so the numbers are checkable rather than trusted.

Phase 2b ([#907](https://github.com/2AMLogic/klayout-tools/issues/907)) adds
the variance-reduction estimators described in "Sampling strategies (variance
reduction)" above — still dependency-free (no `rand` crate; the crate's own
test suite ships a small seeded PRNG, test-only, to validate them against
sampling noise rather than a noise-free quantile grid). Campaign
*orchestration* (Phase 2a, see "Campaign orchestration" below) is pure Python
glue over `klt sim`/`remote_fleet` and needs none of it. Sensitivity ranking
(Phase 3, [#923](https://github.com/2AMLogic/klayout-tools/issues/923)) has
shipped as [`klt yield-sensitivity`](yield-sensitivity.md), reusing this same
crate (standardized-regression/correlation numerics, still dependency-free).

## Building the native extension

`klt yield` requires the `klt_yield_native` extension. **Install it with the
extra**: `pip install 'klayout-tools[yield]'`, `uv tool install
'klayout-tools[yield]'`, or `uvx --from "klayout-tools[yield]" klt yield ...`.

This version requires `klt-yield-native>=0.2.0,<0.3`. The 0.1.0 wheel can
silently ignore count entries alongside samples or pool corners despite
`target_sigma_scope: "per_corner"`. Re-run affected reports after upgrading.
`klt yield`, `klt yield-campaign`, and `klt yield-sensitivity` reject an
incompatible or unversioned extension before analysis with exit code `1`.
`yield-campaign` checks before it dispatches the simulation. A local build
label such as `0.2.0+local.1` is accepted when its release number is in range.
With `--format json`, the error on stderr includes the required and found
versions and upgrade instructions.

Upgrade with `pip install --upgrade 'klayout-tools[yield]'`. The
[release workflow](../releasing-native.md) builds wheels for Linux x86_64
and macOS arm64. If a compatible wheel is unavailable, build from the
checkout as shown below.

> **What the extra does and does not reach.** A bare `uv tool install
> klayout-tools`/`pip install klayout-tools`, `uvx --from "klayout-tools==X"`
> without `[yield]`, and the git-pinned form (`uv tool install "klayout-tools
> @ git+https://github.com/2AMLogic/klayout-tools@<ref>"`) install only the
> pure-Python package and fail with "the klt_yield_native extension is not
> installed"; add `[yield]`. Other platforms (Linux aarch64, Windows, Intel
> macOS) have no wheel: use the **full repo checkout** build shown below.
> `klt mom` and `klt synthesize --restructure-timing` have the same from-source gap
> for their own Rust extensions — see [`docs/cli/mom.md`](mom.md).

To build it:

```bash
# From a repo checkout, with a Rust toolchain installed. `yield` is a PEP 735
# dependency group in the top-level pyproject.toml, resolved from native/yield/
# via [tool.uv.sources]; uv drives maturin to compile and install it.
uv sync --extra dev --group yield
uv run klt yield examples/yield/mc-samples.json --limits examples/yield/spec-limits.json
```

Equivalently, without uv:

```bash
pip install maturin   # or: uv tool install maturin
cd native/yield
maturin develop --release   # builds + installs into the active venv
```

> **Rebuilding after a Rust change**: the crate's version does not change when
> you edit its source, so `uv sync` will happily reuse the cached wheel and
> your edit will appear to have no effect. Force it with
> `uv sync --extra dev --group yield --reinstall-package klt-yield-native`, or
> use `maturin develop` (which always rebuilds).

If `klt_yield_native` cannot be imported, `klt yield` fails cleanly with exit
code `1` and a message pointing back to this section — never a bare
`ImportError` traceback.

### Running the Rust tests

```bash
cd native/yield
cargo fmt --check
cargo clippy --all-targets -- -D warnings
cargo test
```

`cargo test` works from the same manifest as the maturin build because
`Cargo.toml` deliberately does **not** enable pyo3's `extension-module`
feature; `native/yield/pyproject.toml`'s `[tool.maturin] features` turns it on
for the wheel build only.

## Campaign orchestration

Phase 1 above consumes an **already-run** MC sample set. `klt yield-campaign`
([#906](https://github.com/2AMLogic/klayout-tools/issues/906), Phase 2a of
epic #710) closes the loop on the input side: it launches the campaign
itself, then runs the exact Phase 1 pipeline above against the result --
unmodified.

```
klt yield-campaign <spec.json> [-o|--out-dir <dir>] [--backend <name>]
                   [--hosts <n>] [--seed <n>] [--confidence <c>]
                   [--target-ci-halfwidth <h>] [--min-samples <n>]
                   [--measurement <name>]... [--format text|json]
```

A distinct top-level verb, not a `klt yield` sub-subcommand -- mirrors `klt
gen`/`klt gen-compose`'s split. `klt yield`'s own single-positional-argument
shape (a sample-set/report path) is unchanged.

### Campaign spec

`<spec.json>` is a [`klt sim` request document](sim.md) with a **mandatory**
`monte_carlo` block -- a spec without one is just a `klt sim` request; run
`klt sim` directly instead. Every other field is exactly `klt sim`'s own
schema: `netlist`, `analysis`, `measurements[]` (with each measurement's
`limits.min`/`max`/`target_yield`, already a `klt sim` field -- yield's own
pass/fail vocabulary needs no new one here), `corners` (device/PVT ranges;
optional, defaults to a single nominal corner), `monte_carlo.vary`
(`"process"`/`"mismatch"`/`"both"` -- the device-mismatch axis), `backend`,
and `remote`. Three additional top-level fields are `klt yield`'s own
run-level defaults, mirroring a `klt yield --limits` spec file's
`confidence`/`target_ci_halfwidth`/`min_samples` (there is no separate
limits file in this flow, so they live on the campaign spec's own top
level):

```json
{
  "netlist": "amp.sp",
  "models": {"pdk": "sky130A", "lib": "libs.tech/ngspice/sky130.lib.spice"},
  "analysis": {"kind": "tran", "args": "1n 1u"},
  "measurements": [
    {
      "name": "vref",
      "spice": ".meas tran vref FIND v(out) AT=1u",
      "limits": {"min": 1.15, "max": 1.25, "target_yield": 0.99}
    }
  ],
  "monte_carlo": {"n": 300, "vary": "mismatch"},
  "confidence": 0.95,
  "backend": "local-parallel"
}
```

### Seed management

If `monte_carlo.seed` is omitted, one is derived deterministically from the
spec's own sampling-relevant content (netlist, analysis, measurements,
corners, `monte_carlo.n`/`vary` -- never `backend`/`remote`/`options`, which
affect *how* the campaign runs but never *what* is sampled). The exact same
spec file, re-run any number of times -- on one host or sharded across a
fleet -- reproduces the exact same sample set: this reuses `klt sim`'s own
Monte Carlo seed contract (`docs/cli/sim.md`'s "Monte Carlo sampling")
unchanged, deriving every per-sample seed from one base value. The resolved
seed and its source (`"cli"`/`"spec"`/`"derived"`) are always echoed in the
response's `campaign` block, so a derived seed is exactly as auditable as an
explicit one. `--seed` overrides the spec's own `monte_carlo.seed` (or its
derived default) for a caller that wants a specific value.

### Dispatch

`--backend`/`--hosts` override the spec's own `backend`/`remote.hosts`
fields, the same precedence rule `klt sim --backend`/`--hosts` use, and are
handed straight to `klt sim` -- this command adds no scheduling logic of its
own. That means the campaign's corner x Monte-Carlo-sample grid is sharded
exactly as any other `klt sim` sweep is (`docs/cli/sim.md`'s "Fleet
sharding"): `local`/`local-parallel` shard in-process across a worker pool,
and `backend: "remote"` with `hosts > 1` shards across a real, guarded
EC2 fleet (Epic #375's K-instance launch, fleet-level cost gate, vCPU quota
pre-check, and one-shard retry).

One spec field is *not* handed through: a measurement's
`limits.target_yield` is `klt yield`'s bound, never one `klt sim` applies,
so it is held out of the dispatched request the same way the run-level
`confidence`/`target_ci_halfwidth`/`min_samples` fields are. `klt sim`
grades its own [measurement coverage](sim.md) against the limit keys it
recognises (`min`/`max`) and files anything else as *uncovered* work, which
would otherwise downgrade every campaign's `sim_status` to `"pass_partial"`
for a bound `klt sim` was never asked to check. The key is restored on the
collected report below, so the yield half still sees the claim it grades.
Any *other* unrecognised limit key is left in place deliberately -- that is
a spec bug, and `klt sim`'s coverage report is where it should surface.

### Collection

The dispatched `klt sim` report -- already shaped exactly like any other
`klt sim` Monte Carlo report -- is written to `<out-dir>/sample-set.json`
(with each measurement's `limits.target_yield` restored, see "Dispatch"
above) and handed to the exact `klt yield` reader/pipeline described earlier
in this document, unmodified: the same `klt sim` report auto-detection, the
same distribution fit/CI/Cpk/negative-control/analytic-cross-check pipeline.
The response is Phase 1's own yield-report JSON (see "JSON schema" above)
with one added `campaign` block:

```json
{
  "campaign": {
    "spec": "spec.json",
    "seed": 2122464451,
    "seed_source": "derived",
    "requested_samples": 300,
    "vary": "mismatch",
    "backend": "local-parallel",
    "hosts": 4,
    "sim_status": "pass",
    "corner_count": 300,
    "sim_report_path": ".klt/yield-campaign/sample-set.json",
    "request_path": ".klt/yield-campaign/sim-request.json"
  }
}
```

`--out-dir` overrides where the dispatched `klt sim` request, its report,
and its artifacts are written (default: a `.klt/yield-campaign/` directory
next to the spec file). Exit codes match `klt yield`'s own (see "Exit
codes" below): `1` if the campaign never runs (a bad spec, a `klt sim`
dispatch failure -- bad netlist, a refused fleet cost/quota gate, ...), `3`
if it runs but a measurement's `target_yield` claim is not supported at the
stated confidence.

## Scope and limitations

Phase 1a's bar is "a defensible yield statement from a sample set", not the
whole epic:

- **One distribution family.** Normal only, with an honest normality verdict
  and a warning when it is rejected. Lognormal/skew fits and mixture models
  are follow-on work.
- **Pooled, not per corner** — for everything but `target_sigma`. A draw
  spanning several originating corners is pooled into one population, with a
  warning that pooling averages across corners and can hide a failing one.
  `target_sigma` can be judged on each corner's own draw
  ([`target_sigma_scope: "per_corner"`](#sigma-target-and-converged-n)); a
  per-corner breakdown (`klt sim`'s `by_corner`) of the yield, distribution
  and capability figures is not yet reproduced here.
- **No adaptive sampling.** `klt yield-campaign`
  ([#906](https://github.com/2AMLogic/klayout-tools/issues/906), Phase 2a, see
  "Campaign orchestration" below) launches and manages a fixed-`n` Monte Carlo
  campaign directly from a spec, with deterministic seed derivation and
  dispatch across `klt sim`'s local/fleet backends; `sampling`
  ([#907](https://github.com/2AMLogic/klayout-tools/issues/907), Phase 2b) lets
  that same campaign draw its samples via a Latin-hypercube design or an
  importance-sampling proposal instead of plain random Monte Carlo, for a
  tighter interval or better rare-event-tail coverage at a matched sample
  count. Neither phase adjusts the sample count *during* a run based on
  interim results — a campaign's `n`/`replicates` are fixed for its whole
  duration.
- **The negative-control and analytic cross-check are opt-in, not
  mandatory.** Phase 1b ([#817](https://github.com/2AMLogic/klayout-tools/issues/817))
  makes `klt yield` *flag* a campaign that omits a negative control or whose
  negative control doesn't degrade as expected, and *report* an analytic
  discrepancy when a cross-check is supplied — but there is no flag or exit
  code that turns either into a hard failure. Neither block is required for
  a measurement to `pass`/`fail` its own `target_yield`.
- **No sensitivity ranking here.** Which device mismatches drive the spread
  is a separate command, [`klt yield-sensitivity`](yield-sensitivity.md)
  (Phase 3, issue [#923](https://github.com/2AMLogic/klayout-tools/issues/923)).
- **Errored (tooling-failure) samples are warned about, never counted as
  failures.** [#1082](https://github.com/2AMLogic/klayout-tools/issues/1082)
  makes a conditional yield say so (see
  ["Errored samples and conditional yield"](#errored-samples-and-conditional-yield)),
  but there is no `errored_policy` switch that folds `errored` samples into
  the denominator as failures, and no second yield block reported over the
  whole draw. Both would change what a `pass` means rather than only what
  the report says about it, so they are separate, still-open work. This is
  deliberately unrelated to `failed_unmeasurable`
  ([#1095](https://github.com/2AMLogic/klayout-tools/issues/1095)), which
  *does* enter the yield as a failure — that field exists precisely because
  a design failure with no value is not the same "no value" as a tooling
  failure, so it gets a different, non-optional treatment rather than an
  opt-in policy switch over the same `errored` bucket.
- **`censored` ([#2468](https://github.com/2AMLogic/klayout-tools/issues/2468))
  is a third, distinct no-value category, not a synonym for either of the
  above.** It shares `errored`'s denominator treatment (excluded from both
  the numerator and denominator of `yield.empirical`) but not its wording —
  a censored draw's measurement precondition was never met, which is not a
  tooling failure, so it gets its own label and warning text rather than
  being folded into `errored`. It is also not `failed_unmeasurable`: nothing
  failed and no value-defining event was violated for the row being graded,
  so counting a censored draw as a failure the way `failed_unmeasurable`
  does would charge this row with a failure that belongs, if anywhere, to a
  different spec row (the one that bounds reaching the precondition at all).
- **`inconclusive` ([#2507](https://github.com/2AMLogic/klayout-tools/issues/2507))
  is the fourth category, and the only one where a value existed.** It shares
  `errored`'s denominator treatment for a different reason: not "no
  observation was made" but "the observation cannot be trusted." `klt yield`
  does not decide this itself — it mirrors `klt sim`'s own `"inconclusive"`
  grading, at both the levels `klt sim` grades it (a corner disqualified by
  `options.fail_on_diagnostic`, or a measurement outside a declared
  plausibility bound). Making `klt yield` apply plausibility bounds of its
  own, over a sample-set document with no status channel, is deliberately
  **not** implemented: the bound belongs with the run that produced the
  numbers, where the corner and diagnostic context still exist. For a
  hand-authored sample set, state the count directly in `inconclusive`.

## Exit codes

| Exit code | Meaning |
| --- | --- |
| `0` | Analysis ran; every declared criterion (`target_yield`, `target_sigma`, `min_converged_samples`, and each [count criterion](#count-entries-per-operating-point-binary-counts)) was met at the stated confidence (or none was declared). |
| `1` | Failed to run: input file not found/unreadable, an unrecognised document shape, no measurement with spec limits, a sample set too small to carry a confidence interval, a degenerate `--confidence`, an invalid count pair or criterion threshold, or the `klt_yield_native` extension is not installed. With `--check`: the report itself is missing, unreadable or not JSON. |
| `2` | Usage error — missing/invalid arguments: neither `<samples>` nor `--check` given, the two combined, or an analysis option combined with `--check`. |
| `3` | Analysis ran; at least one measurement's yield or sigma claim, or at least one operating point's count criterion, was not supported at the stated confidence (`status: "fail"`). With `--check`: an input was edited, cannot be located, or has no recorded digest (`status: "drifted"`). |
| `4` | Analysis ran; nothing failed but the evidence cannot decide (`status: "insufficient_evidence"` — fewer converged samples than `min_converged_samples`, or a `target_sigma` that is not evaluable). Only emitted for a spec that declares one of those keys. |

Exit `3` matches [`klt sim`](sim.md#exit-codes)'s "ran successfully, a limit
was missed" precedent rather than inventing a new number; `--check`'s `0`
match / `3` drifted / `1` unreadable are [`klt sim --check`](sim.md)'s own.

**Gate on the payload's own verdict, not the exit code.** These codes are
additive — a future release may add a new one above `3` — and the exit code
is only a shortcut derived from the payload's own fields, which are
authoritative. See
[`docs/json-contract.md`](../json-contract.md#exit-codes)'s "Exit codes"
section.

## See also

- [`docs/cli/sim.md`](sim.md#monte-carlo-sampling) — the Monte Carlo request
  and the report shape this command consumes directly, and
  [sim.md#fleet-sharding-remotehosts](sim.md#fleet-sharding-remotehosts) —
  the shard/merge engine `klt yield-campaign`'s dispatch reuses unchanged.
- [#710](https://github.com/2AMLogic/klayout-tools/issues/710) — the parent
  statistical/yield epic ([#817](https://github.com/2AMLogic/klayout-tools/issues/817)
  delivered the negative control and analytic cross-check above;
  [#907](https://github.com/2AMLogic/klayout-tools/issues/907) delivered the
  Latin-hypercube/importance sampling strategies above;
  [#906](https://github.com/2AMLogic/klayout-tools/issues/906) delivered
  campaign orchestration, "Campaign orchestration" above;
  [#923](https://github.com/2AMLogic/klayout-tools/issues/923) delivered
  sensitivity ranking, [`klt yield-sensitivity`](yield-sensitivity.md);
  [#924](https://github.com/2AMLogic/klayout-tools/issues/924) delivered
  design centering, [`klt design-centering`](design-centering.md)).
- [`docs/cli/yield-samples.md`](yield-samples.md) — `klt yield-samples`,
  deriving a negative-control sample set from two `klt sim` reports.
- [`docs/cli/yield-sensitivity.md`](yield-sensitivity.md) — Phase 3: which
  device/process parameters drive the spread.
- [`docs/cli/design-centering.md`](design-centering.md) — Phase 3: turning
  that ranking into re-centering candidates against a sized device.
- [`docs/design-evidence-tiers.md`](../design-evidence-tiers.md) — the T1
  statistical-row bar this command produces evidence for.
- [`docs/json-contract.md`](../json-contract.md) — the shared envelope,
  `schema_version` policy, and error shape.
