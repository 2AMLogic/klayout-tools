# `klt yield-threshold`

Probit threshold fit for **binary-outcome decision circuits** — a clocked
comparator, latch, sense amplifier or trip point
([#2976](https://github.com/2AMLogic/klayout-tools/issues/2976)).

Such a circuit never reveals its input-referred offset: each Monte Carlo
sample only reports "decided high / decided low" at the stimulus level it was
driven with. `klt sim`'s `measurements[].monte_carlo` statistics reduce
*continuous* values, and [`klt yield`](yield.md) grades pass/fail against
limits; neither can recover a threshold. `klt yield-threshold` fits

```
P(decided high | stimulus s) = Phi((s - mu) / sigma)
```

to the per-sample outcomes and reports the threshold mean `mu` and sigma
`sigma` with confidence intervals — per corner. Because that fit assumes the
response *is* a normal CDF, each corner also reports a `link_consistent`
verdict on the assumption and distribution-free `crossings`, so a response the
probit link does not describe is recognised rather than quoted as `mu`/`sigma`.

```
klt yield-threshold <records.json> [--confidence 0.95]
                    [--target-error-rate RATE]
                    [--threshold T [--outcome-when above|below]]
                    [--format text|json]
```

Pure Python (stdlib only); it needs no native extension, `ngspice` or KLayout.
It runs no simulations — the caller produces the `(stimulus, outcome)` records
(generating the sweep inside `klt sim` is out of scope).

## Input: the records document

Either a `corners` list …

```json
{"corners": [
  {"name": "tt", "records": [{"stimulus": -2.0, "outcome": false},
                             {"stimulus":  2.0, "outcome": true}]},
  {"name": "ss", "records": [ ... ]}
]}
```

… or a flat `records` list whose records may carry a `corner` (default
`"default"`):

```json
{"records": [{"corner": "tt", "stimulus": 1.5, "outcome": true}]}
```

Each record needs a finite numeric `stimulus` and **either**

- `outcome`: `true`/`false` (or `1`/`0`) — decided high / low, **or**
- `value`: a number, with `--threshold T` on the command line — the outcome is
  `value > T` (`--outcome-when above`, the default) or `value < T`
  (`--outcome-when below`). Use this to derive the outcome from a measurement.

A record with `"status": "errored"` or `"inconclusive"` is excluded from the
fit and counted in `excluded` (the same split `klt sim`'s statistics use). Any
other `status` except `"ok"` is an input error.

The fraction deciding high must rise with the stimulus; otherwise the corner
reports `non_increasing`. For a circuit that decides high on a *falling*
stimulus, negate the stimulus (or flip each `outcome`) before fitting.

## Output

A flat payload through the shared envelope in
[`docs/json-contract.md`](../json-contract.md); `schema_version` is `1`.

| Field | Meaning |
| --- | --- |
| `input` | `path` and `content_hash` (`sha256:…`) of the records document. |
| `confidence` | The level used for every interval. |
| `target_error_rate` | The requested `--target-error-rate`, or `null`. |
| `outcome` | `derived_from` (`"outcome"` or `"value"`), `threshold`, `high_when`. |
| `corners[]` | One entry per corner, in input order (below). |

Each `corners[]` entry:

| Field | Meaning |
| --- | --- |
| `name` | Corner name. |
| `n_samples` | Samples used. |
| `excluded` | `{errored, inconclusive}` counts of excluded records. |
| `levels[]` | Per distinct stimulus: `stimulus`, `n`, `high`, `proportion`, `ci` (exact **Clopper-Pearson** `[lower, upper]` at `confidence`). |
| `fit` | The probit fit (below). |
| `goodness_of_fit` | `null` unless `fit.status` is `ok`; else the block below. |
| `crossings` | Distribution-free `p16`/`p50`/`p84` crossings (below); present whatever `fit.status` is. |
| `target` | `null` unless `--target-error-rate` was given; else the block below. |

### `fit`

| Field | Meaning |
| --- | --- |
| `status` | `ok`, or why there is no estimate — see below. |
| `reason` | `null` when `ok`; otherwise a sentence. |
| `mu`, `sigma` | Maximum-likelihood threshold mean and sigma, or `null`. |
| `mu_ci`, `sigma_ci` | `{lower, upper}` **profile-likelihood** intervals (the likelihood-ratio contour at the chi-square(1) quantile). A `null` bound means the profile did not cross within the search range — the interval is open on that side. |
| `log_likelihood`, `iterations` | Fit diagnostics (`null` when no estimate). |
| `transition_interval` | Present only when `status` is `separated`: `[low, high]` bracketing the transition. |

The chi-square interval on a sample standard deviation does **not** apply
here — the threshold is never observed directly — which is why the intervals
come from the profile likelihood.

**Degenerate data is reported, never faked.** `mu`, `sigma` and both intervals
are `null` (mirroring `stddev: null` for `n < 2` in `klt sim`) and `status` is:

| `status` | Data |
| --- | --- |
| `all_one_outcome` | Every sample decided the same way; the sweep does not bracket the threshold. |
| `insufficient_stimulus_levels` | Fewer than 2 distinct stimulus levels. |
| `separated` | The outcomes do not overlap in stimulus (the likelihood is maximised as `sigma → 0`); only `transition_interval` is known. |
| `non_increasing` | The fraction deciding high does not rise with the stimulus. |
| `non_convergence` | The iteration failed to converge. |
| `no_samples` | No usable samples. |

Without declared limits a degenerate corner still exits `0`. Its `fit.status` explains the result.

### `goodness_of_fit`

| Field | Meaning |
| --- | --- |
| `pearson_chi2` | Pearson chi-square of the observed counts against the fitted normal CDF. |
| `deviance` | Deviance of the same comparison (twice the log-likelihood ratio against the saturated model). |
| `dof` | `levels − 2`. |
| `p_value` | Chi-square reference for `pearson_chi2`; `null` when `dof ≤ 0`. A small value means the response is not a normal CDF in the stimulus. |
| `reliable` | `false` — and `reason` says why — when any expected count (either outcome) is below 5 or `dof ≤ 0`: the chi-square reference is then approximate or absent. |
| `link_consistent` | The verdict on the link itself: `p_value ≥ 1 − confidence`, so `true` means the normal link was **not rejected**. `null` whenever `p_value` is. |
| `reason` | `null`, or why `reliable` is `false`. |

`reliable` and `link_consistent` answer different questions and do not imply
each other. `reliable` says whether the chi-square reference can be trusted
for *any* `p_value`; it is `false` whenever an expected count is below 5,
which is the usual situation around a sharp threshold. `link_consistent` is
still decided then, because a tiny `p_value` rejects the normal-CDF link
whether or not the reference is approximate: a corner can read
`reliable: false` with `link_consistent: false` (reject the link) or with
`link_consistent: true` (nothing in the data against it).

**`link_consistent: true` means "not rejected", not "confirmed".** It says
only that the goodness-of-fit test did not reject the normal link at
`1 − confidence`. With small expected counts (`reliable: false`) the
chi-square reference is approximate and the test has little power: at a few
draws per level a response that is not a normal CDF can easily go undetected.
Read `link_consistent` together with `reliable` as a statement about the
evidence, not about the circuit.

**Which estimate to quote.** Quote the probit `mu`/`sigma` when `fit.status`
is `ok` and `goodness_of_fit.link_consistent` is not `false`; otherwise quote
`crossings`, which assume no link but inherit the interpolation error
described below. `link_consistent: null` means the link was not tested
(`dof ≤ 0`, i.e. only two stimulus levels): the probit estimate is then
unchallenged but unverified.

### `crossings`

Where the **empirical** proportion deciding high reaches 16 %, 50 % and 84 %.
The crossings are order statistics over `levels[]` — no fit, no link — so a
caller whose data fail the goodness-of-fit test still has a threshold that is
not a probit artifact.

| Field | Meaning |
| --- | --- |
| `p16`, `p50`, `p84` | `{"stimulus": s, "ci": [lower, upper]}`, or `null` when the empirical curve never straddles that proportion. |

For a target proportion `p`, the crossing is the **first** adjacent pair of
levels whose proportions straddle it (`prop[i−1] < p ≤ prop[i]`), linearly
interpolated between the two stimuli. "First" is how a non-monotone response
is resolved: a later dip does not move an earlier crossing. The crossing is
`null` when the first level is already at or above `p` (nothing brackets it
from below) or when no level reaches `p`.

**What a crossing estimates.** `p16`, `p50` and `p84` are crossings of the
**piecewise-linear interpolation** through the sampled response — one point
per `levels[]` entry — not of the true response between two levels. The
output carries no measure of how far the true curve bends away from that
chord, so each crossing carries an interpolation error that more trials at
the same levels do not remove.

`ci` applies the same crossing rule to the per-level Clopper-Pearson curves at
`confidence`: the **upper** curve (`levels[].ci[1]`) reaches `p` first and
gives `lower`; the **lower** curve (`levels[].ci[0]`) reaches it last and
gives `upper`. A bound is `null` when its curve does not straddle `p`, so an
interval can be open on either side. The bounds reflect the **sampling**
uncertainty in the interpolated crossing: they come from pointwise, per-level
intervals (not simultaneous ones) and omit the interpolation error between
levels. Do not read `confidence` as the coverage of either the interpolated
crossing or the true response quantile.

**`p84 − p16` against `2 · sigma`.** For a normal threshold 16 % and 84 % are
approximately one sigma either side of the median, so on a grid fine relative
to the transition `p84 − p16` approximates `2 · sigma` without assuming a link.
A coarse grid can give a substantially different spread. The interpolation
follows the chord between two sampled levels. The size and direction of
the shift depend on the curvature of the response around the bracketing
levels. For a unimodal symmetric response such as a normal threshold, the
CDF is convex below its median and concave above it.
When the bracketing levels for 16 % and 84 % lie on their respective sides
of the median, the chord can reach 16 % early and 84 % late, pushing
`p16` and `p84` **outward** and inflating the spread. A bracket spanning
the median can shift a crossing in either direction.

The size of the error depends on both the spacing and the placement of the
levels relative to the target crossings. For a normal response with a level
at the median, a uniform 1.5 σ spacing puts the interpolated 16 % crossing
of the population CDF at −1.18 σ relative to the median, against a true
−0.99 σ, and `p84 − p16` reads 2.35 σ against a true percentile spread of
1.99 σ (about 18 % high). At 1.0 σ spacing the overstatement ranges from
about 0.2 % with a level at the median to 12 % with a half-step offset.
At 0.25 σ spacing it stays under 1 % across placements. For a symmetric
response with a unique median, the population `p50` has no interpolation
error when levels are placed symmetrically about that median. Asymmetric
placement can shift it too.
More trials at the same levels narrow `ci`, and any population interpolation
bias persists. When the spread matters, sample finely enough around 16 % and
84 % that the level spacing is a small fraction of the transition width,
or quote the probit `sigma` when the link holds.

For the latch-offset corner that motivated this (6/40, 3/40, 29/40, 30/40 and
40/40 deciding high at 0.30 V to 0.50 V in 50 mV steps), the fit converges
(`fit.status: ok`) yet `link_consistent` is `false`; the crossings are
`p16 = 0.357 V`, `p50 = 0.383 V` and `p84 = 0.468 V`.

### `target` (with `--target-error-rate RATE`)

The wrong-decision rate at stimulus `s` is `Phi(-|s - mu| / sigma)`, so it
reaches `RATE` at `mu ± sigma · Phi⁻¹(1 − RATE)`.

| Field | Meaning |
| --- | --- |
| `error_rate` | `RATE`. |
| `stimulus_low`, `stimulus_high` | The two stimuli at that error rate (`null` if no fit). |
| `stimulus_high_conservative`, `stimulus_low_conservative` | Same, using the profile-interval bound of `mu` and the **upper** `sigma` bound — a conservative bound, not an exact interval. `null` when a needed bound is open. |
| `resolvable_error_rate` | The smallest rate `n_samples` can resolve at `confidence`: the Clopper-Pearson upper bound after **zero** errors, `1 − ((1 − confidence)/2)^(1/N)`. |
| `rule_of_three_error_rate` | `3 / N`, for comparison. |
| `extrapolated` | `true` when `RATE < resolvable_error_rate` (no direct evidence at that rate) **or** the stimulus lies outside the swept range. |
| `outside_stimulus_sweep` | `true` when either stimulus lies outside the swept range, else `false` (`null` if no fit). |

An `extrapolated: true` stimulus is a model extrapolation from the normal-CDF
assumption, not something the sample count resolves; treat it accordingly.

## Grading a fitted spread or margin

Either records-document form accepts an optional top-level `limits` object.
For example, a campaign can require a fitted spread of at most 1.6 mV and a
measured separation of at least six fitted standard deviations.

```json
{
  "sigma_max": 1.6,
  "margin": {"separation": 10.0, "multiple": 6, "source": "offset-study/worst-separation"}
}
```

Place this object under `"limits"` and include either check or both. Express
`sigma_max` and `separation` in stimulus units. Both must be finite and
nonnegative. The multiple must be finite and positive. The source names the
measurement supplying the separation. Confidence applies to the fit,
conditional on that supplied separation.

Each corner compares the unrounded upper profile-likelihood bound at the
requested confidence. The maximum passes when `sigma_ci.upper <= sigma_max`.
The margin passes when `separation >= multiple * sigma_ci.upper`. With a
point estimate of 1.188 and a 95% upper bound of 1.547, a maximum of 1.3
fails and a maximum of 1.6 passes. For a six-sigma margin, a separation of
8 fails and 10 passes.

Each graded corner reports `checks` keyed by declaration name and a
`verdict`. Each check includes its operands, `sigma_ci_upper` and its
verdict. A degenerate fit or open upper bound yields `insufficient_evidence`
with a reason. The top-level `status` combines all corners. Failure takes
precedence over insufficient evidence, which takes precedence over a pass.
An empty campaign with declared limits yields insufficient evidence.

## Numerics

- `log Phi` uses `erfc` in the body and an asymptotic series below −20 σ, and
  the score uses the inverse Mills ratio in log space, so the fit stays finite
  and accurate far past the ≈ −38 σ point where a naive CDF underflows.
- Maximum likelihood is Newton's method with step halving on the (concave)
  `alpha + beta · s` linear predictor.
- Clopper-Pearson is implemented in `probit_empirical.py` rather than reusing
  `native/yield`: that crate exposes only whole-request entry points to
  Python, and this verb must not require the native build. Both are checked
  against the same reference values in `tests/test_probit.py`.

## Exit codes

| Exit code | Meaning |
| --- | --- |
| `0` | All declared limits pass, or no limits were declared. |
| `1` | The records document is missing, unreadable or malformed, or an option is invalid (`--confidence` outside (0, 1), `--target-error-rate` outside (0, 0.5), `value` records without `--threshold`). JSON error envelope on stderr under `--format json`; stdout empty. |
| `2` | Usage error (argparse). |
| `3` | At least one declared check failed. |
| `4` | The available evidence cannot establish every declared limit, and no check failed. |
