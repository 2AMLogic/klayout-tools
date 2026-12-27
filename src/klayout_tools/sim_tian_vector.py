"""The return-ratio vector ``T`` of ``measurements[].tian`` (issue #3160).

Picks each pass's saved complex vector, checks the two frequency grids and
forms ``T`` per sample from them; the bench conventions, the two injection
forms and the formulas are in :mod:`klayout_tools.sim_tian`, which validates
the request and reduces ``T`` to the graded metrics. Split out of that module
(issue #11163) with its behaviour unchanged.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from . import sim_transfer
from .sim_passes import PassResult

#: ``|Tv + Ti + 2|`` at or below this fraction of ``|Tv| + |Ti| + 2`` is a
#: singular sample (the quotient would be numerical noise). The series form
#: applies the same fraction to ``|x + y|`` against ``|x| + |y|``.
SINGULAR_RELATIVE_TOLERANCE = 1e-9

#: ``(voltage_pass, current_pass, voltage selector, current selector, form)``
#: with form ``"ratio"`` (``tv``/``ti``) or ``"series"`` (``series_injection``).
_Key = tuple[str, str, str, str, str]


@dataclass
class _Failure:
    code: str
    message: str


def _pass_vector(
    results: dict[str, PassResult], pass_name: str, selector: str
) -> tuple[list[float], list[complex]] | _Failure:
    result = results.get(pass_name.lower())
    if result is None or result.data is None:
        why = "was not acquired" if result is None else str(result.error)
        return _Failure("tian_pass_missing", f"pass {pass_name!r} {why}")
    data = result.data
    if selector not in data.names or not data.names or not data.points:
        return _Failure(
            "tian_vector_missing",
            f"{selector} is not in pass {pass_name!r}'s saved vectors -- check "
            "the node/source name and that options.save_mode does not omit it",
        )
    freqs = [z.real for z in data.column(0)]
    return freqs, data.column(data.names.index(selector))


def _check_grid(pass_name: str, freqs: list[float]) -> _Failure | None:
    try:
        sim_transfer._check_arrays(freqs, [1] * len(freqs), [1] * len(freqs))
    except sim_transfer.TransferInputError as exc:
        return _Failure(
            "tian_grid_invalid", f"pass {pass_name!r} has a bad frequency grid: {exc}"
        )
    return None


def _compute_ratio(
    first: list[complex], second: list[complex], *, series: bool
) -> list[complex] | _Failure:
    """Compute T from series-injection phasors or the supplied Tv/Ti ratios."""
    if series:
        xs = [-v for v in first]
        ys = [i + 1 for i in second]
        input_label, denominator_label = "v(load)/i(source)", "x + y"
    else:
        xs, ys = first, second
        input_label, denominator_label = "Tv/Ti", "Tv + Ti + 2"
    bad = [
        i
        for i, (a, b) in enumerate(zip(xs, ys, strict=True))
        if not (math.isfinite(abs(a)) and math.isfinite(abs(b)))
    ]
    if bad:
        return _Failure(
            "tian_invalid_samples",
            f"{input_label} has {len(bad)} non-finite sample(s), first at "
            f"index {bad[0]}",
        )
    ratio: list[complex] = []
    singular: list[int] = []
    for i, (a, b) in enumerate(zip(xs, ys, strict=True)):
        denominator = a + b if series else a + b + 2
        scale = abs(a) + abs(b) + (0 if series else 2)
        if abs(denominator) <= SINGULAR_RELATIVE_TOLERANCE * scale:
            singular.append(i)
            continue
        value = 1 / denominator - 1 if series else (a * b - 1) / denominator
        if not math.isfinite(abs(value)):
            return _Failure(
                "tian_invalid_samples", f"T is non-finite at sample index {i}"
            )
        ratio.append(value)
    if singular:
        return _Failure(
            "tian_singular_denominator",
            f"{denominator_label} is singular at {len(singular)} sample(s), first at "
            f"index {singular[0]}",
        )
    return ratio


def tian_vector(
    results: dict[str, PassResult], key: _Key
) -> tuple[list[float], list[complex]] | _Failure:
    """The frequency axis and ``T`` for one ``(voltage_pass, current_pass,
    tv, ti, form)`` tuple, or why it cannot be formed."""
    voltage_pass, current_pass, tv_sel, ti_sel, form = key
    v = _pass_vector(results, voltage_pass, tv_sel)
    if isinstance(v, _Failure):
        return v
    i = _pass_vector(results, current_pass, ti_sel)
    if isinstance(i, _Failure):
        return i
    for name, freqs in ((voltage_pass, v[0]), (current_pass, i[0])):
        grid_error = _check_grid(name, freqs)
        if grid_error is not None:
            return grid_error
    if v[0] != i[0]:
        return _Failure(
            "tian_grid_mismatch",
            f"passes {voltage_pass!r} ({len(v[0])} points) and "
            f"{current_pass!r} ({len(i[0])} points) do not share an identical "
            "frequency grid (never resampled)",
        )
    ratio = _compute_ratio(v[1], i[1], series=form == "series")
    if isinstance(ratio, _Failure):
        return ratio
    return v[0], ratio
