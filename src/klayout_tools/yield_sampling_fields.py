"""Per-measurement ``analytic_cross_check``, ``sampling`` and
``sample_corners`` readers for ``klt yield`` (issues #817, #907, #9408).

Split out of :mod:`klayout_tools.yield_analysis` to keep that module under
its per-file size ceiling; behaviour is unchanged.
"""

from __future__ import annotations

from typing import Any

from ._jsonnum import is_int, is_number
from .yield_base import YieldError

#: Which fields each `analytic_cross_check.kind` accepts, mirroring
#: `native/yield/src/contract.rs`'s `AnalyticCrossCheckRequest` variants.
_ANALYTIC_CROSS_CHECK_FIELDS = {
    "ktc_noise": {"capacitance_f", "temperature_k", "analytic_mean"},
    "mismatch_offset": {"sigma", "mean"},
}


def _analytic_cross_check_from(
    raw: Any, name: str, where: str
) -> dict[str, Any] | None:
    """Normalise one measurement's ``analytic_cross_check`` object (issue
    #817's closed-form cross-check), or ``None`` when absent.
    """
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise YieldError(
            f"{where}: measurement '{name}' has a non-object analytic_cross_check"
        )
    kind = raw.get("kind")
    if kind not in _ANALYTIC_CROSS_CHECK_FIELDS:
        raise YieldError(
            f"{where}: measurement '{name}' analytic_cross_check.kind must be one of "
            f"{sorted(_ANALYTIC_CROSS_CHECK_FIELDS)} (got {kind!r})"
        )
    allowed = _ANALYTIC_CROSS_CHECK_FIELDS[kind]
    out: dict[str, Any] = {"kind": kind}
    for key, value in raw.items():
        if key == "kind":
            continue
        if key not in allowed:
            raise YieldError(
                f"{where}: measurement '{name}' analytic_cross_check.{key} is not "
                f"valid for kind '{kind}' (allowed: {sorted(allowed)})"
            )
        if value is None:
            continue
        if not is_number(value):
            raise YieldError(
                f"{where}: measurement '{name}' analytic_cross_check.{key} must be "
                "a number"
            )
        out[key] = float(value)
    return out


#: Which fields each `sampling.strategy` accepts, mirroring
#: `native/yield/src/contract.rs`'s `SamplingRequest` variants (issue #907,
#: Phase 2b of the statistical/yield epic #710).
_SAMPLING_STRATEGY_FIELDS = {
    "plain_random": set(),
    "latin_hypercube": {"replicates"},
    "importance": {"weights"},
}


def _importance_weights(raw_weights: Any, name: str, where: str) -> list[float]:
    """Validate an ``importance`` strategy's ``weights``: a non-empty array
    of numbers, returned as ``float``\\ s."""
    if not isinstance(raw_weights, list) or not raw_weights:
        raise YieldError(
            f"{where}: measurement '{name}' sampling.weights must be a non-empty array"
        )
    weights: list[float] = []
    for value in raw_weights:
        if not is_number(value):
            raise YieldError(
                f"{where}: measurement '{name}' sampling.weights entries must "
                "be numbers"
            )
        weights.append(float(value))
    return weights


def _latin_hypercube_replicates(raw: Any, name: str, where: str) -> int:
    if not is_int(raw) or raw < 2:
        raise YieldError(
            f"{where}: measurement '{name}' sampling.replicates must be an "
            f"integer >= 2 (got {raw!r})"
        )
    return raw


def _sampling_from(raw: Any, name: str, where: str) -> dict[str, Any] | None:
    """Normalise one measurement's ``sampling`` object (issue #907's
    variance-reduction sampling strategies), or ``None`` when absent -- in
    which case the native core treats it as Phase 1's plain random Monte
    Carlo, unaffected by any of this.
    """
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise YieldError(f"{where}: measurement '{name}' has a non-object sampling")
    strategy = raw.get("strategy")
    if strategy not in _SAMPLING_STRATEGY_FIELDS:
        raise YieldError(
            f"{where}: measurement '{name}' sampling.strategy must be one of "
            f"{sorted(_SAMPLING_STRATEGY_FIELDS)} (got {strategy!r})"
        )
    allowed = _SAMPLING_STRATEGY_FIELDS[strategy]
    for key in raw:
        if key not in {"strategy", *allowed}:
            raise YieldError(
                f"{where}: measurement '{name}' sampling.{key} is not valid for "
                f"strategy '{strategy}' (allowed: {sorted(allowed)})"
            )

    if strategy == "latin_hypercube":
        replicates = _latin_hypercube_replicates(raw.get("replicates"), name, where)
        return {"strategy": strategy, "replicates": replicates}

    if strategy == "importance":
        return {
            "strategy": strategy,
            "weights": _importance_weights(raw.get("weights"), name, where),
        }

    return {"strategy": strategy}


def _sample_corners_from(
    raw_samples: Any, raw_corners: Any, name: str, where: str
) -> list[str | None] | None:
    """Screen an optional per-sample ``sample_corners`` array (issue #9408):
    the originating corner of each entry of the ``samples`` array *as
    written* (``raw_samples``, the array ``_parse_samples`` has already
    screened), ``null`` for a sample the document cannot attribute.

    Returns a list parallel to the *usable* samples (a ``null`` sample's
    corner entry is dropped along with the sample), or ``None`` when the
    document carries no attribution.
    """
    if raw_corners is None:
        return None
    if not isinstance(raw_corners, list):
        raise YieldError(
            f"{where}: measurement '{name}' has a non-array 'sample_corners'"
        )
    if len(raw_corners) != len(raw_samples):
        raise YieldError(
            f"{where}: measurement '{name}' has {len(raw_corners)} sample_corners "
            f"entries for {len(raw_samples)} samples -- the per-sample corner list "
            "must have the same length and order as 'samples'"
        )
    for corner in raw_corners:
        if corner is not None and not isinstance(corner, str):
            raise YieldError(
                f"{where}: measurement '{name}' sample_corners entries must be "
                "strings or null"
            )
    return [c for v, c in zip(raw_samples, raw_corners, strict=True) if v is not None]
