"""Count-entry readers for ``klt yield`` (issue #9989): an operating point's
binary counts, graded per named criterion.

A sample-set entry that carries ``criteria`` instead of ``samples`` is a
**count entry**: the caller has already run a seeded simulation at one
operating point and reports how many of its trials hit each outcome
(``numerator`` out of ``denominator``, e.g. 1 error in 40 trials). Expanding
those counts into a binary ``samples`` array would grade only what the
sample-array path can express -- ``limits.target_yield``'s inclusive
comparison of the lower confidence bound -- so a criterion instead names the
statistic it compares (the observed fraction, or an endpoint of the two-sided
exact binomial interval), its comparator (strict or inclusive) and its
literal threshold. Criteria at one operating point may count different
events over different denominators.

Split out of :mod:`klayout_tools.yield_readers` to keep that module under its
file-size ceiling; :mod:`klayout_tools.yield_readers` imports this module,
never the reverse, so no cycle can form. That is also why the
``not_applicable`` negative-control disposition (issue #4523) lives here: both
entry kinds' control readers share it. :mod:`klayout_tools.yield_analysis`
re-exports every name.
"""

from __future__ import annotations

from typing import Any

from ._jsonnum import is_finite_number, is_int
from .yield_base import YieldError

#: Which number a count criterion compares against its threshold (issue
#: #9989): the observed fraction, or an endpoint of the two-sided exact
#: binomial (Clopper-Pearson) interval.
_COUNT_STATISTICS = ("observed", "lower_bound", "upper_bound")

#: The literal comparators a count criterion may declare (issue #9989) --
#: the same operator vocabulary the text report prints for ``exclusive_min``.
_COMPARATORS = ("<", "<=", ">", ">=")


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


def _count_pair_from(raw: dict[str, Any], subject: str) -> tuple[int, int]:
    """Validate one ``(numerator, denominator)`` count pair as two
    non-negative integers.

    Only the types are checked here. A positive denominator and a numerator
    no larger than it are checked by the native core, which -- like
    ``target_yield``'s own ``(0, 1]`` range -- is the single source of truth
    for that error.
    """
    pair = []
    for field in ("numerator", "denominator"):
        value = raw.get(field)
        if not is_int(value) or value < 0:
            raise YieldError(f"{subject} {field} must be a non-negative integer")
        pair.append(value)
    return pair[0], pair[1]


def _unit_from(raw: dict[str, Any], subject: str) -> str:
    """Validate a count population's sample unit -- what one trial *is*."""
    unit = raw.get("unit")
    if not isinstance(unit, str) or not unit.strip():
        raise YieldError(f"{subject} unit must be a non-empty string")
    return unit


def _criterion_from(raw: Any, name: str, where: str) -> dict[str, Any]:
    """Normalise one count criterion of measurement ``name``'s ``criteria``
    array: a named count pair with the statistic to compare, its comparator
    and the literal threshold (issue #9989)."""
    if not isinstance(raw, dict) or not isinstance(raw.get("name"), str):
        raise YieldError(
            f"{where}: measurement '{name}' has a malformed 'criteria' entry "
            "(each must be an object with a string 'name')"
        )
    subject = f"{where}: measurement '{name}' criterion '{raw['name']}'"
    numerator, denominator = _count_pair_from(raw, subject)
    statistic = raw.get("statistic")
    if not isinstance(statistic, str) or statistic not in _COUNT_STATISTICS:
        raise YieldError(
            f"{subject} statistic must be one of 'observed', 'lower_bound', "
            f"'upper_bound' (got {statistic!r})"
        )
    comparator = raw.get("comparator")
    if not isinstance(comparator, str) or comparator not in _COMPARATORS:
        raise YieldError(
            f"{subject} comparator must be one of '<', '<=', '>', '>=' "
            f"(got {comparator!r})"
        )
    threshold = raw.get("threshold")
    if not is_finite_number(threshold):
        raise YieldError(f"{subject} threshold must be a finite number")
    return {
        "name": raw["name"],
        "unit": _unit_from(raw, subject),
        "numerator": numerator,
        "denominator": denominator,
        "statistic": statistic,
        "comparator": comparator,
        "threshold": float(threshold),
    }


def _seed_from(raw: Any, name: str, where: str) -> int | str | None:
    """Normalise an operating point's optional ``seed``: an integer or a
    non-empty string, echoed back verbatim (issue #9989)."""
    if raw is None:
        return None
    if is_int(raw) or (isinstance(raw, str) and raw.strip()):
        return raw
    raise YieldError(
        f"{where}: measurement '{name}' seed must be an integer or a non-empty string"
    )


def _stop_from(raw: Any, name: str, where: str) -> dict[str, Any] | None:
    """Normalise an operating point's optional ``stop`` outcome: a required
    ``outcome`` string and an optional ``cap`` on the number of trials, both
    carried through to the report (issue #9989)."""
    if raw is None:
        return None
    subject = f"{where}: measurement '{name}' stop"
    if not isinstance(raw, dict):
        raise YieldError(f"{subject} must be an object with a string 'outcome'")
    outcome = raw.get("outcome")
    if not isinstance(outcome, str) or not outcome.strip():
        raise YieldError(f"{subject}.outcome must be a non-empty string")
    cap = raw.get("cap")
    if cap is not None and (not is_int(cap) or cap < 0):
        raise YieldError(f"{subject}.cap must be a non-negative integer")
    return {"outcome": outcome, "cap": cap}


def _count_control_from(raw: Any, name: str, where: str) -> dict[str, Any] | None:
    """Normalise a count entry's ``negative_control``: a second count
    population with its own sample unit and denominator (issue #9989), or
    ``None`` when absent.

    The sample-array control's ``samples`` draw is not accepted here -- a
    count entry's control is counted, not expanded -- while its
    ``not_applicable`` disposition (issue #4523) is, since the key means the
    same thing on either entry kind.
    """
    if raw is None:
        return None
    subject = f"{where}: measurement '{name}' negative_control"
    if not isinstance(raw, dict):
        raise YieldError(f"{subject} must be an object")
    if raw.get("not_applicable") is not None:
        return _not_applicable_control_from(raw, name, where)
    if "samples" in raw:
        raise YieldError(
            f"{subject} on a count entry carries 'numerator'/'denominator' "
            "counts, not 'samples'"
        )
    numerator, denominator = _count_pair_from(raw, subject)
    description = raw.get("description")
    if description is not None and not isinstance(description, str):
        raise YieldError(f"{subject}.description must be a string")
    return {
        "unit": _unit_from(raw, subject),
        "numerator": numerator,
        "denominator": denominator,
        "description": description,
    }


def _operating_point_from(entry: dict[str, Any], where: str) -> dict[str, Any]:
    """Read one count entry of a sample-set document -- an operating point
    holding named criteria over binary counts -- into the request shape
    (issue #9989)."""
    name = entry["name"]
    subject = f"{where}: measurement '{name}'"
    if "samples" in entry:
        raise YieldError(
            f"{subject} declares both 'samples' and 'criteria': a sample entry "
            "expands a draw, a count entry grades counts"
        )
    raw_criteria = entry["criteria"]
    if not isinstance(raw_criteria, list) or not raw_criteria:
        raise YieldError(f"{subject} criteria must be a non-empty array")
    return {
        "name": name,
        "seed": _seed_from(entry.get("seed"), name, where),
        "stop": _stop_from(entry.get("stop"), name, where),
        "criteria": [_criterion_from(c, name, where) for c in raw_criteria],
        "negative_control": _count_control_from(
            entry.get("negative_control"), name, where
        ),
    }
