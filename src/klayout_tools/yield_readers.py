"""Input readers for ``klt yield`` (issues #816, #817, #818): turn a `klt sim`
Monte Carlo report or a plain sample-set document into the request shape the
``klt_yield_native`` extension expects, one measurement entry at a time.

Split out of :mod:`klayout_tools.yield_analysis` (issue #8724) alongside the
``klt yield-samples`` core (:mod:`klayout_tools.yield_samples`), which reads
both of its inputs through :func:`_measurements_from_sim_report` -- the same
reader ``klt yield`` applies to a sim report directly, so which corners count
as draws, how a ``null`` maps to ``errored`` and how ``inconclusive`` is
screened is decided in exactly one place. Behaviour is unchanged, and every
name is still importable from ``klayout_tools.yield_analysis``.
"""

from __future__ import annotations

from typing import Any

from ._jsonnum import is_finite_number, is_int, is_number
from .yield_base import _SIM_INCONCLUSIVE_STATUS, YieldError
from .yield_provenance import _spec_row_from
from .yield_sampling_fields import (
    _analytic_cross_check_from,
    _sample_corners_from,
    _sampling_from,
)

#: Which population ``limits.target_sigma`` is judged on (issue #9408): the
#: pooled draw, or each originating corner's own draw.
_SIGMA_SCOPES = ("pooled", "per_corner")


def _limits_from(raw: Any, name: str, where: str) -> dict[str, Any]:
    """Normalise one measurement's limits object, rejecting junk early."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise YieldError(f"{where}: measurement '{name}' has non-object limits")
    limits: dict[str, Any] = {}
    for key in ("min", "max", "target_yield"):
        if (value := raw.get(key)) is None:
            continue
        if not is_number(value):
            raise YieldError(
                f"{where}: measurement '{name}' limits.{key} must be a number"
            )
        limits[key] = float(value)
    _read_qualification_keys(raw, limits, f"{where}: measurement '{name}' limits.")
    # issue #1083: optional strict-inequality flags -- `exclusive_min` /
    # `exclusive_max` make the corresponding `min`/`max` a strict bound
    # (`>`/`<` instead of `>=`/`<=`). Booleans only; the native extension is
    # the single source of truth for the "flag with no matching value" error.
    for key in ("exclusive_min", "exclusive_max"):
        value = raw.get(key)
        if value is None:
            continue
        if not isinstance(value, bool):
            raise YieldError(
                f"{where}: measurement '{name}' limits.{key} must be a boolean"
            )
        limits[key] = value
    return limits


def _read_qualification_keys(
    raw: dict[str, Any], out: dict[str, Any], prefix: str
) -> None:
    """Validate the issue-#2873 keys ``target_sigma`` (a number ``> 0``) and
    ``min_converged_samples`` (a non-negative integer) plus the issue-#9408
    key ``target_sigma_scope`` (one of :data:`_SIGMA_SCOPES`) found in ``raw``
    and copy them into ``out``. Absent/``null`` keys are skipped, so a spec
    that declares none is unchanged."""
    k = raw.get("target_sigma")
    if k is not None:
        if not is_number(k):
            raise YieldError(f"{prefix}target_sigma must be a number")
        if not is_finite_number(k) or k <= 0:
            raise YieldError(f"{prefix}target_sigma must be > 0 (got {k})")
        out["target_sigma"] = float(k)
    n = raw.get("min_converged_samples")
    if n is not None:
        if not is_int(n):
            raise YieldError(
                f"{prefix}min_converged_samples must be a non-negative integer"
            )
        if n < 0:
            raise YieldError(
                f"{prefix}min_converged_samples must be a non-negative integer "
                f"(got {n})"
            )
        out["min_converged_samples"] = n
    scope = raw.get("target_sigma_scope")
    if scope is not None:
        if not isinstance(scope, str) or scope not in _SIGMA_SCOPES:
            raise YieldError(
                f"{prefix}target_sigma_scope must be one of 'pooled', 'per_corner' "
                f"(got {scope!r})"
            )
        out["target_sigma_scope"] = scope


def _apply_qualification_defaults(
    limits: dict[str, Any], spec_defaults: dict[str, Any]
) -> None:
    """Fill run-level defaults for the issue-#2873 qualification keys into one
    measurement's ``limits``; a per-measurement value wins, exactly like
    ``target_yield``."""
    for key in ("target_sigma", "min_converged_samples"):
        if key in spec_defaults and key not in limits:
            limits[key] = spec_defaults[key]
    # Issue #9408: the scope modifies ``target_sigma``, so a run-level scope
    # only lands on a measurement that ends up with a target to scope.
    scope = spec_defaults.get("target_sigma_scope")
    if (
        scope is not None
        and "target_sigma_scope" not in limits
        and limits.get("target_sigma") is not None
    ):
        limits["target_sigma_scope"] = scope


def _count_from(raw: Any, field: str, name: str, where: str) -> int:
    """Normalise a no-usable-value draw count (``errored``-style category),
    ``None`` -> 0, else a non-negative ``int``.

    Per-category semantics (denominator treatment is implemented in
    ``native/yield/src/estimate.rs``, not here):

    - ``failed_unmeasurable`` (issue #1095): draws that left the regime a
      measurement is defined in and produced no value. Unlike ``errored``,
      enters the empirical yield's numerator/denominator as a failure; still
      excluded from the distribution fit and Cp/Cpk.
    - ``censored`` (issue #2468): draws whose measurement precondition was
      never satisfied inside the analysis window. Gets ``errored``'s
      denominator treatment (excluded from numerator and denominator).
    - ``inconclusive`` (issue #2507): draws whose value exists but is not
      trustworthy. Caller-supplied on the sample-set path (no per-sample
      status channel; the sim-report path derives it from ``klt sim``
      status grading). Gets ``errored``'s denominator treatment.
    """
    if raw is None:
        return 0
    if not is_int(raw) or raw < 0:
        raise YieldError(
            f"{where}: measurement '{name}' {field} must be a non-negative integer"
        )
    return raw


def _parse_samples(
    raw_samples: Any, errored: Any, subject: str
) -> tuple[list[float], int]:
    """Screen one ``samples`` array into ``(samples, errored)``: the list
    must be an array, every ``null`` entry folds into the caller's
    ``errored`` count, and every other entry must be a number. ``subject``
    names the array's owner in error messages, e.g.
    ``"sample set: measurement 'vout'"``.

    The one place a measurement's own ``samples`` and a negative control's
    are screened (issue #8724) -- both readers below used to carry their own
    copy of this loop.
    """
    if not isinstance(raw_samples, list):
        raise YieldError(f"{subject} has no 'samples' array")
    samples: list[float] = []
    count = int(errored or 0)
    for value in raw_samples:
        if value is None:
            count += 1
            continue
        if not is_number(value):
            raise YieldError(f"{subject} has a non-numeric sample value")
        samples.append(float(value))
    return samples, count


def _not_applicable_control_from(
    raw: dict[str, Any], name: str, where: str
) -> dict[str, Any]:
    """Validate a ``negative_control`` that declares ``not_applicable``.

    Issue #4523: a declared "control not applicable" disposition -- the
    seeded defect cannot degrade this measurement by construction. It
    carries a required reason and no samples; it never reaches the native
    core (see ``run_yield``).
    """
    if raw["not_applicable"] is not True:
        raise YieldError(
            f"{where}: measurement '{name}' negative_control.not_applicable "
            "must be true"
        )
    reason = raw.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        raise YieldError(
            f"{where}: measurement '{name}' negative_control declares "
            "not_applicable but no non-empty string 'reason'"
        )
    if "samples" in raw:
        raise YieldError(
            f"{where}: measurement '{name}' negative_control cannot declare "
            "both not_applicable and samples"
        )
    return {"not_applicable": True, "reason": reason.strip()}


def _negative_control_from(raw: Any, name: str, where: str) -> dict[str, Any] | None:
    """Normalise one measurement's ``negative_control`` object (issue #817's
    seeded, known-bad-variant self-check), or ``None`` when absent.
    """
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise YieldError(
            f"{where}: measurement '{name}' has a non-object negative_control"
        )
    if raw.get("not_applicable") is not None:
        return _not_applicable_control_from(raw, name, where)
    samples, errored = _parse_samples(
        raw.get("samples"),
        raw.get("errored"),
        f"{where}: measurement '{name}' negative_control",
    )
    # Issue #1095: a draw that left the measurable regime entirely -- unlike
    # `errored`, this counts as a failure in the negative control's own
    # empirical yield rather than being excluded, so a deliberate defect
    # that drives every draw out of the regime still shows up as a detected
    # degradation.
    failed_unmeasurable = _count_from(
        raw.get("failed_unmeasurable"), "failed_unmeasurable", name, where
    )
    # Issue #2468: the negative control's own `censored` count -- excluded
    # from both the numerator and denominator of its own empirical yield,
    # exactly like `errored` (the opposite polarity from
    # `failed_unmeasurable` above).
    censored = _count_from(raw.get("censored"), "censored", name, where)
    description = raw.get("description")
    if description is not None and not isinstance(description, str):
        raise YieldError(
            f"{where}: measurement '{name}' negative_control.description must be a "
            "string"
        )
    return {
        "samples": samples,
        "errored": errored,
        "failed_unmeasurable": failed_unmeasurable,
        "censored": censored,
        "description": description,
    }


def _draw_from_mc_corners(
    mc_corners: list[dict[str, Any]], name: str
) -> tuple[list[float], int, int, list[str], list[str | None]]:
    """Pool one measurement's Monte Carlo draw out of a sim report's sampled
    corners, as ``(samples, errored, inconclusive, source_corners,
    sample_corners)``.

    ``sample_corners`` (issue #9408) is the originating corner of each entry
    of ``samples``, positionally (``None`` for a corner with no string
    ``corner_id``) -- what a ``target_sigma_scope: "per_corner"`` gate runs
    on. ``source_corners`` alone cannot carry that: it is only the set of
    corners the draw was pooled from.

    Split out of :func:`_measurements_from_sim_report` so the per-sample
    screening below is a single readable unit rather than a third nesting
    level inside the rollup loop.
    """
    samples: list[float] = []
    errored = 0
    inconclusive = 0
    source_corners: list[str] = []
    sample_corners: list[str | None] = []
    for corner in mc_corners:
        # Strip the `/mc<sample_index>` suffix `klt sim` appends to a sampled
        # corner's id, so `source_corners` names the originating
        # (pre-sampling) corners the draw was pooled from.
        corner_id = corner.get("corner_id")
        origin = corner_id.rsplit("/mc", 1)[0] if isinstance(corner_id, str) else None
        if origin is not None and origin not in source_corners:
            source_corners.append(origin)
        for m in corner.get("measurements") or []:
            if not isinstance(m, dict) or m.get("name") != name:
                continue
            if _is_distrusted(corner, m):
                inconclusive += 1
                continue
            value = m.get("value")
            if value is None:
                errored += 1
            elif not is_number(value):
                raise YieldError(
                    f"sim report: measurement '{name}' has a non-numeric value "
                    f"in corner {corner.get('corner_id')!r}"
                )
            else:
                samples.append(float(value))
                sample_corners.append(origin)
    return samples, errored, inconclusive, source_corners, sample_corners


def _is_distrusted(corner: dict[str, Any], measurement: dict[str, Any]) -> bool:
    """Whether `klt sim` declined to vouch for this sample's value (issue
    #2507) -- in which case it is set aside *before* it reaches this module's
    population. The local ``_stats`` helper in
    ``sim_monte_carlo_rollup._monte_carlo_rollup`` excludes the same draw.
    An untrusted number must not be allowed to move the mean/sigma, the Cpk,
    or the yield fraction a spec verdict rests on.

    Two levels need screening, because `klt sim` grades the two reasons at
    different levels: ``options.fail_on_diagnostic`` (issue #2492)
    disqualifies the sample's whole *corner* -- its measurement can still read
    ``pass``/``fail``, having been graded against ``limits`` before the corner
    was disqualified -- while a plausibility-bound violation (issue #2493) is
    graded onto the *measurement* itself. Neither is caught by a
    ``value is None`` filter, because a distrusted sample has a real,
    non-null value; that is exactly what makes it dangerous to the statistics.
    A draw disqualified at both levels is one excluded sample, not two.
    """
    return (
        corner.get("status") == _SIM_INCONCLUSIVE_STATUS
        or measurement.get("status") == _SIM_INCONCLUSIVE_STATUS
    )


def _measurements_from_sim_report(report: dict[str, Any]) -> list[dict[str, Any]]:
    """Read a `klt sim` Monte Carlo report into the request shape.

    Only corners with a non-null ``monte_carlo`` block contribute draws.
    """
    corners = report.get("corners")
    if not isinstance(corners, list):
        raise YieldError(
            "sim report has no 'corners' array -- is this a "
            "`klt sim --format json` report?"
        )
    mc_corners = [
        c for c in corners if isinstance(c, dict) and c.get("monte_carlo") is not None
    ]
    if not mc_corners:
        raise YieldError(
            "sim report declares no Monte Carlo samples (no corner carries a "
            "'monte_carlo' block) -- re-run `klt sim` with a `monte_carlo` "
            "request block, or pass a sample-set document instead"
        )

    rollup = report.get("measurements")
    if not isinstance(rollup, list) or not rollup:
        raise YieldError("sim report has no 'measurements' rollup to take limits from")

    out: list[dict[str, Any]] = []
    for entry in rollup:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            raise YieldError("sim report has a malformed 'measurements' entry")
        if "statistic" in entry:  # Grid statistics have no per-draw observations.
            continue
        name = entry["name"]
        (
            samples,
            errored,
            inconclusive,
            source_corners,
            sample_corners,
        ) = _draw_from_mc_corners(mc_corners, name)
        out.append(
            {
                "name": name,
                "unit": entry.get("unit"),
                "samples": samples,
                "errored": errored,
                # Issue #2507: unlike `failed_unmeasurable`/`censored` below,
                # this one *is* derivable from the report -- `klt sim` states
                # the distrust verdict itself, on the corner and on the
                # measurement -- so it is counted here rather than taken from
                # the rollup entry, exactly like `errored` above.
                "inconclusive": inconclusive,
                # Issue #1095: like `negative_control`/`analytic_cross_check`/
                # `sampling` below, `failed_unmeasurable` is metadata about
                # the measurement rather than something derivable from a
                # corner's `value` -- a sim report's per-corner value shape
                # has no way to distinguish a tooling failure from a design
                # failure, so the caller supplies the count directly on the
                # rollup entry.
                "failed_unmeasurable": _count_from(
                    entry.get("failed_unmeasurable"),
                    "failed_unmeasurable",
                    name,
                    "sim report",
                ),
                # Issue #2468: same provenance story as `failed_unmeasurable`
                # above -- a sim report's per-corner value has no way to
                # distinguish an unmet measurement precondition from either
                # a tooling failure or a design failure, so the caller
                # supplies the count directly on the rollup entry.
                "censored": _count_from(
                    entry.get("censored"), "censored", name, "sim report"
                ),
                "limits": _limits_from(entry.get("limits"), name, "sim report"),
                "source_corners": source_corners,
                # Issue #9408: per-sample corner attribution -- what a
                # `target_sigma_scope: "per_corner"` gate runs on.
                "sample_corners": sample_corners,
                # A sim report's own corners are the nominal draw; a
                # negative-control variant (issue #817) is supplied
                # alongside it in the rollup entry, not derived from a
                # corner -- there is no "known-bad corner" convention here.
                "negative_control": _negative_control_from(
                    entry.get("negative_control"), name, "sim report"
                ),
                "analytic_cross_check": _analytic_cross_check_from(
                    entry.get("analytic_cross_check"), name, "sim report"
                ),
                # A variance-reduction sampling strategy (issue #907) is
                # metadata about the measurement's draw, supplied the same
                # way regardless of input shape -- same as the two blocks
                # above.
                "sampling": _sampling_from(entry.get("sampling"), name, "sim report"),
                "spec_row": _spec_row_from(entry.get("spec_row"), name, "sim report"),
            }
        )
    return out


def _measurements_from_sample_set(doc: dict[str, Any]) -> list[dict[str, Any]]:
    """Read a plain sample-set document into the request shape."""
    entries = doc.get("measurements")
    if not isinstance(entries, list) or not entries:
        raise YieldError(
            "sample set has no non-empty 'measurements' array -- see "
            "docs/cli/yield.md's 'Sample-set document' section"
        )
    out: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            raise YieldError("sample set has a malformed 'measurements' entry")
        name = entry["name"]
        samples, errored = _parse_samples(
            entry.get("samples"),
            entry.get("errored"),
            f"sample set: measurement '{name}'",
        )
        source_corners = entry.get("source_corners") or []
        if not isinstance(source_corners, list):
            raise YieldError(
                f"sample set: measurement '{name}' has a non-array 'source_corners'"
            )
        out.append(
            {
                "name": name,
                "unit": entry.get("unit"),
                "samples": samples,
                "errored": errored,
                # Issue #2507: a draw whose value exists but is not
                # trustworthy. A plain sample-set document has no per-sample
                # status channel (the sim-report path derives this from `klt
                # sim`'s own corner/measurement `status` grading), so the
                # count is supplied directly -- the same shape the three
                # other no-usable-value categories already use.
                "inconclusive": _count_from(
                    entry.get("inconclusive"), "inconclusive", name, "sample set"
                ),
                # Issue #1095: a draw that failed the limit without producing
                # a value -- a design failure, not a measurement failure.
                "failed_unmeasurable": _count_from(
                    entry.get("failed_unmeasurable"),
                    "failed_unmeasurable",
                    name,
                    "sample set",
                ),
                # Issue #2468: a draw whose measurement precondition was
                # never satisfied -- nothing failed and no value-defining
                # event was violated, the row is simply undefined.
                "censored": _count_from(
                    entry.get("censored"), "censored", name, "sample set"
                ),
                "limits": _limits_from(entry.get("limits"), name, "sample set"),
                "source_corners": [str(c) for c in source_corners],
                "sample_corners": _sample_corners_from(
                    entry.get("samples"),
                    entry.get("sample_corners"),
                    name,
                    "sample set",
                ),
                "negative_control": _negative_control_from(
                    entry.get("negative_control"), name, "sample set"
                ),
                "analytic_cross_check": _analytic_cross_check_from(
                    entry.get("analytic_cross_check"), name, "sample set"
                ),
                "sampling": _sampling_from(entry.get("sampling"), name, "sample set"),
                "spec_row": _spec_row_from(entry.get("spec_row"), name, "sample set"),
            }
        )
    return out
