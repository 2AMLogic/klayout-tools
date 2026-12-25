"""Exact binomial intervals and distribution-free threshold crossings for
``klt yield-threshold`` (issues #2976, #10231).

Everything here reads the per-level counts or summaries without assuming the
probit link, so a caller whose data fail the goodness-of-fit test still has a
threshold summary. Pure Python (stdlib only), importing nothing from
:mod:`probit` -- which imports this module.

* **Clopper-Pearson** intervals are implemented here rather than reusing
  ``native/yield``'s: that crate exposes only whole-request JSON entry points
  (``analyze_yield_json``) to Python, not the interval, and this verb must not
  require the native extension. The two are cross-checked against the same
  reference values in ``tests/test_probit.py``.
* **Empirical crossings** (:func:`empirical_crossings`) are order statistics
  over the levels: the stimuli where the proportion deciding high first
  reaches 16 %, 50 % and 84 %, linearly interpolated between the two
  bracketing levels. Their bounds apply the same crossing rule to the
  per-level Clopper-Pearson upper and lower curves.
"""

from __future__ import annotations

import math
from typing import Any

#: One stimulus level: ``(stimulus, n, high_count)``.
Level = tuple[float, int, int]

#: The reported crossings: ``(key, proportion deciding high)``. For a normal
#: threshold distribution the 16 % and 84 % points are approximately one sigma
#: either side of the median, so on a grid fine relative to the transition
#: ``p84 - p16`` approximates ``2 * sigma`` without assuming a link. A coarse
#: grid can give a substantially different spread. Each crossing is taken on
#: the piecewise-linear interpolation through the sampled levels, so it
#: carries an interpolation error that depends on both the spacing of the
#: levels and their placement relative to the target crossings; see
#: :func:`empirical_crossings` for the estimand and its bounds.
CROSSINGS = (("p16", 0.16), ("p50", 0.5), ("p84", 0.84))


def _betainc(a: float, b: float, x: float) -> float:
    """Regularised incomplete beta ``I_x(a, b)`` (continued fraction)."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    ln_front = (
        math.lgamma(a + b)
        - math.lgamma(a)
        - math.lgamma(b)
        + a * math.log(x)
        + b * math.log1p(-x)
    )
    if x < (a + 1.0) / (a + b + 2.0):
        return math.exp(ln_front) * _betacf(a, b, x) / a
    return 1.0 - math.exp(ln_front) * _betacf(b, a, 1.0 - x) / b


def _betacf(a: float, b: float, x: float) -> float:
    tiny = 1e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < tiny:
        d = tiny
    d = 1.0 / d
    h = d
    for m in range(1, 2000):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = tiny if abs(d) < tiny else d
        c = 1.0 + aa / c
        c = tiny if abs(c) < tiny else c
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = tiny if abs(d) < tiny else d
        c = 1.0 + aa / c
        c = tiny if abs(c) < tiny else c
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-16:
            break
    return h


def _beta_ppf(p: float, a: float, b: float) -> float:
    """Quantile of Beta(a, b) by bisection (monotone, robust in the tails)."""
    lo, hi = 0.0, 1.0
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        if mid <= lo or mid >= hi:
            break
        if _betainc(a, b, mid) < p:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def clopper_pearson(k: int, n: int, confidence: float) -> tuple[float, float]:
    """Exact two-sided Clopper-Pearson interval for ``k`` successes in ``n``."""
    alpha = 1.0 - confidence
    low = 0.0 if k == 0 else _beta_ppf(alpha / 2.0, k, n - k + 1)
    high = 1.0 if k == n else _beta_ppf(1.0 - alpha / 2.0, k + 1, n - k)
    return low, high


def resolvable_error_rate(n: int, confidence: float) -> float:
    """The error rate ``n`` samples can resolve at ``confidence``.

    The Clopper-Pearson upper bound on a rate after observing **zero** errors
    in ``n`` samples, ``1 - ((1 - confidence) / 2) ** (1 / n)`` (about ``3/n``
    at 95%: the "rule of three"). A target error rate below this cannot be
    confirmed by ``n`` samples; a stimulus quoted for it is an extrapolation.
    """
    return 1.0 - ((1.0 - confidence) / 2.0) ** (1.0 / n)


def _crossing(stimuli: list[float], curve: list[float], p: float) -> float | None:
    """The stimulus where ``curve`` (one value per ascending stimulus) first
    reaches ``p``, linearly interpolated between the two bracketing levels.

    ``None`` when the first level is already at or above ``p`` (nothing
    brackets it from below) or when no level reaches ``p``.
    """
    for j, y in enumerate(curve):
        if y >= p:
            if j == 0:
                return None
            left, right = stimuli[j - 1], stimuli[j]
            if y == p:
                return right
            rise = y - curve[j - 1]
            fraction = (p - curve[j - 1]) / rise
            remaining = (y - p) / rise
            if left <= 0 <= right:
                # The difference between opposite-sign stimuli can overflow.
                return remaining * left + fraction * right
            # Interpolate from the nearer endpoint to avoid cancellation.
            if fraction <= 0.5:
                return left + fraction * (right - left)
            return right - remaining * (right - left)
    return None


def empirical_crossings(levels: list[dict[str, Any]]) -> dict[str, Any]:
    """Where the piecewise-linear interpolation of the proportion deciding
    high first reaches 16 %, 50 % and 84 %.

    Each crossing is taken on that interpolation, one point per level -- not
    on the true response between two levels -- so it carries an interpolation
    error that depends on both the spacing of the levels and their placement
    relative to the target crossings, and that more trials at the same levels
    do not remove.

    Returns ``{"p16": ..., "p50": ..., "p84": ...}`` (keys from
    :data:`CROSSINGS`); each value is ``{"stimulus": s, "ci": [lower,
    upper]}``, or ``None`` when the empirical curve never straddles that
    proportion. ``lower`` and ``upper`` bound that interpolated crossing:
    they apply the same crossing rule to the per-level Clopper-Pearson
    **upper** curve (it reaches ``p`` first, so it bounds the crossing from
    below) and **lower** curve (it reaches ``p`` last, so it bounds it from
    above) using the ``ci`` already computed in each level; a bound is
    ``None`` when its curve does not straddle ``p``. The bounds reflect the
    **sampling** uncertainty in the crossing only: they come from pointwise,
    per-level intervals (not simultaneous ones) and omit the interpolation
    error between levels. Do not read the ``confidence`` behind the level
    ``ci`` entries as the coverage of either the interpolated crossing or
    the true response quantile.
    A non-monotone response is resolved by the *first* crossing. No fit is
    involved, so every corner carries this block.
    """
    stimuli = [level["stimulus"] for level in levels]
    proportions = [level["proportion"] for level in levels]
    upper_curve = [level["ci"][1] for level in levels]
    lower_curve = [level["ci"][0] for level in levels]
    out: dict[str, Any] = {}
    for key, p in CROSSINGS:
        stimulus = _crossing(stimuli, proportions, p)
        out[key] = (
            None
            if stimulus is None
            else {
                "stimulus": stimulus,
                "ci": [
                    _crossing(stimuli, upper_curve, p),
                    _crossing(stimuli, lower_curve, p),
                ],
            }
        )
    return out
