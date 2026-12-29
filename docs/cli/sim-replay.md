# `klt sim-replay`

Grade whether two `klt sim` Monte Carlo reports **replay** each other: the same
seed list, the same ngspice init settings, and the same value sample by sample
within a declared tolerance. It reads the two saved reports and runs no
simulation.

```
klt sim-replay <report_a.json> <report_b.json>
               [--tolerance X] [--measurement-tolerance NAME=X]...
               [--measurement NAME]... [--format text|json]
```

Both inputs are `klt sim --format json` reports, plain or gzipped (the form
`klt sim --report-out report.json.gz` writes). Neither is modified.

```sh
klt sim request.json --format json > run_a.json
klt sim request.json --format json > run_b.json
klt sim-replay run_a.json run_b.json --tolerance 0 --format json
```

This compares two runs sample by sample. It does not compare distributions, and
it cannot make a source that does not take the seed replay: see "How a per-unit
seed reaches a transient-noise stream" in [`sim.md`](sim.md).

## Pairing

Samples are the `corners[]` entries that carry a `monte_carlo` record. They are
paired by `corner_id` (the corner plus `/mc<sample_index>`), each pair's
`monte_carlo.seed`, `process_seed` and `mismatch_seed` must be equal, and both
reports must have drawn under the same ngspice init settings (see "Ngspice
init settings" below).

A sample list that differs or is incomplete is an **error** naming the first
mismatch. The overlapping part is never compared on its own. That covers:

- a sample in one report and not the other;
- a seed that differs, or is missing;
- a corner that does not hold samples `0` to `n-1` for the report's own
  `environment.monte_carlo.n` (so two reports truncated the same way do not
  pass each other);
- a `corner_count` that disagrees with `corners[]`.

With the default `monte_carlo.seed_scope: "per_corner"`, a corner's seeds
depend on its position in the grid, so reordering the grid is a seed mismatch.

### Ngspice init settings

Equal seeds are the same draws only under the same ngspice init settings.
What `options.ngspice_init` declares (or a worker's `~/.spiceinit` when
nothing is declared) is part of the request, and a compatibility mode such as
`set ngbehavior=hsa` changes the draws an unchanged seed produces while the
seeds stay identical: on ngspice 47, seeded sky130 `tt_mm` samples moved by 1
to 3 % with and without it. See "Seed contract" in
[`sim.md`](sim.md#monte-carlo-sampling). So pairing also reads each report's
`environment.ngspice_init` (its `observed` block on a batch report) and
compares the physical lines of the init file ngspice read. An entry can hold
several lines. Ngspice 47 executes the command after a `*#` prefix. The prefix
must start in column one on the first physical line. On later lines it may be
indented with spaces or tabs. A second `*` immediately after the recognized
prefix starts a comment. For example, `  *#set ngbehavior=hsa` sets the
mode even after a blank line. As the first line, it passes the literal command
name `*#set` to the interpreter. Replay ignores blank lines in comparisons
except when they change how ngspice interprets an indented `*` line.

klt writes its own `set num_threads=N` pin as the first line, following the
host's load rather than the request. That leading line is set aside only when
nothing after it could read the value: every later command is `set`, `unset`,
`option(s)`, `optran`, `osdi` or `pre_osdi`, with no `$` or backquote
substitution. With an `if $num_threads ...` or any other command, the pin can
change which settings apply, so it is compared like any line. Every later
`set num_threads=N` is the request's own assignment and is always compared.

- Settings **known to differ** are an **error** (exit `1`, `error.code:
  "init_settings_differ"`) naming the difference: a difference in
  `ngbehavior` is reported as different draws when both values can be read
  from direct `set`/`unset` commands (the first assignment on one `set`
  command wins; case is ignored). Any other differing line, an init that
  branches or substitutes (or
  two different home init files, compared by `sha256` because their contents
  are not recorded) is reported as settings whose draws are not known to agree.
- Nothing is **confirmed** when a report records no usable settings (an older
  report without the block, `source: "runner"` without `observed`, a `null`
  block, a digest that is not `sha256:` plus 64 lowercase hex digits), when
  one report records lines and the other only a digest, or when equal records
  do not fix the settings. That last case covers two equal home digests (the
  file may `source` another) and equal lines that use any command other than
  the ones listed above and `if`, `else` and `end` (`source`, `.include`, a
  script's name), a backquote, or a `$` (`$num_threads` excepted when the
  first line is `set num_threads=N`). The
  values are still compared, `init_settings.status` reads `unknown`, and the
  verdict and exit code are those of the values.
- Settings that agree and are fixed by what is recorded read `match`, and the
  verdict and exit code are what they are without this check.

## Tolerance

The tolerance is **absolute**, in the measurement's own unit, and there is no
default: every selected measurement needs one.

- `--tolerance X` applies to every selected measurement.
- `--measurement-tolerance NAME=X` (repeatable) overrides it for one
  measurement. Naming a measurement that is not selected is an error.
- `0` means exact equality.

A pair differs when `abs(a - b) > X`, computed in IEEE double precision on the
values as the reports record them. A negative or non-finite tolerance is
refused.

## Selection

`--measurement NAME` (repeatable) picks the measurements to compare. Without
it, every measurement either report samples is selected. A selected measurement
missing from either report is an error.

A figure computed over the whole grid (a `derive` entry, a `probit_sigma`
entry) has no per-sample value. It is left out of the default selection, and
naming it is an error.

## Verdict

| `status` | Exit | Meaning |
| --- | --- | --- |
| `pass` | `0` | every selected sample value was compared and none differs |
| `fail` | `3` | at least one difference is above tolerance |
| `inconclusive` | `4` | no difference above tolerance, but at least one selected pair could not be compared, or nothing was compared |
| (none) | `1` | could not compare: bad input, different or incomplete seed list, ngspice init settings known to differ, missing measurement, missing or bad tolerance |
| (none) | `2` | usage error, including a `--measurement-tolerance` that is not `NAME=X` |

A pair is **not compared** when, on either side:

- the sample's corner status is `error` or `inconclusive`;
- the measurement's status is `error` or `inconclusive`;
- the measurement has no finite value (including `not_reached` and an `absent`
  optional measurement).

Status is screened at both levels because a corner can be `inconclusive` (for
example under `options.fail_on_diagnostic`) while its measurement still reads
`pass` with a value. One errored measurement makes its corner `error`, so none
of that sample's measurements are compared.

A measurement that `fail`ed its `limits` still carries a real value and is
compared. `klt sim-replay` grades agreement only, not `limits`.

`inconclusive` exits `4` and not `0`, because exit `0` would read as "replay
proven".

## JSON output

The [shared envelope](../json-contract.md): the payload on stdout for exits
`0`, `3` and `4`; the error envelope on stderr with stdout empty for exit `1`.

| Field | Type | Meaning |
| --- | --- | --- |
| `schema_version` | integer | `1` |
| `status` | string | `pass`, `fail` or `inconclusive` |
| `reports.a`, `reports.b` | object | `{path, content_hash}`: `path` is the `{path, scope}` [envelope](../json-contract.md#path-fields-envelope-vs-plain-string-issue-2073) against the checkout containing report A; `content_hash` is `sha256:<hex>` of the input file's bytes |
| `sample_count` | integer | samples paired |
| `compared_count` | integer | sample values compared, over all selected measurements |
| `difference_count` | integer | compared values above tolerance |
| `not_compared_count` | integer | selected pairs that could not be compared |
| `init_settings` | object | `{status, a, b}`: whether both reports drew under the same ngspice init settings (see "Ngspice init settings"). `status` is `match` (both record lines or no init file, they agree, an unread leading `set num_threads=N` pin aside, and nothing they read is left out) or `unknown` (anything not confirmed). `a` and `b` say what each records: `lines`, `none` (no init file), `digest` or `unrecorded`. Settings known to differ are an error, so `status` is never `differ` |
| `measurements` | array | per measurement: `name`, `status`, `tolerance`, `compared_count`, `difference_count`, `not_compared_count`, `max_abs_difference` (`null` when nothing was compared) |
| `differences` | array | one per value above tolerance: `measurement`, `corner_id`, `sample_index`, `value_a`, `value_b`, `abs_difference` (`null` if it overflows), `tolerance` |
| `not_compared` | array | one per pair not compared: `measurement`, `corner_id`, `sample_index`, `value_a`, `value_b` (`null` when there is none), `reason` |

```json
{
  "schema_version": 1,
  "status": "fail",
  "reports": {
    "a": {"path": {"path": "run_a.json", "scope": "repo"}, "content_hash": "sha256:..."},
    "b": {"path": {"path": "run_b.json", "scope": "repo"}, "content_hash": "sha256:..."}
  },
  "sample_count": 2,
  "compared_count": 2,
  "difference_count": 1,
  "not_compared_count": 0,
  "init_settings": {"status": "match", "a": "lines", "b": "lines"},
  "measurements": [
    {"name": "vout", "status": "fail", "tolerance": 0.001, "compared_count": 2,
     "difference_count": 1, "not_compared_count": 0, "max_abs_difference": 0.25}
  ],
  "differences": [
    {"measurement": "vout", "corner_id": "tt/1.800V/27C/mc1", "sample_index": 1,
     "value_a": 1.0, "value_b": 1.25, "abs_difference": 0.25, "tolerance": 0.001}
  ],
  "not_compared": []
}
```
