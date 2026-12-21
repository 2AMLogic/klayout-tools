"""``measurements[].limits`` shape validation for ``klt sim`` (issue #10228).

A leaf, like ``sim_supply_relative``: it imports only ``_jsonnum``,
``sim_errors`` and ``sim_supply_relative``, so ``sim_validate`` reaches it
without an import cycle.

:func:`~klayout_tools.sim_measurement_grading._evaluate_limits` compares a
declared bound as written, and nothing type-checked ``limits`` before it. A
string bound (``"2"``, or a SPICE suffix such as ``"3u"``) therefore reached
the comparison unvalidated and raised ``TypeError`` *after* the grid had been
simulated -- a bare traceback, no error envelope -- and Python compares a
``bool`` as ``0``/``1``, so ``{"max": true}`` silently graded against ``1``.
Both passed ``--dry-run`` as ``status: "valid"``. :func:`validate` refuses
them at request validation, before any corner starts.

Split out of ``sim_validate`` rather than added to it: that file sits at its
per-file size ratchet ceiling (``scripts/README.md``).
"""

from __future__ import annotations

from typing import Any

from . import sim_supply_relative
from ._jsonnum import is_number
from .sim_errors import SimError

#: The ``limits`` bounds grading compares as numbers. Every other key of a
#: declared ``limits`` object is left to its own reader.
BOUND_KEYS = ("min", "max")


def validate(name: Any, spec: dict[str, Any]) -> None:
    """Refuse a malformed ``spec["limits"]``, naming ``name``, the field and
    the value. Returns when ``limits`` is well formed or not declared.

    - Absent or ``null`` means undeclared: the report itself emits
      ``"limits": null`` for a measurement without bounds. Any other
      non-object is refused.
    - ``min``/``max`` must be a number
      (:func:`~klayout_tools._jsonnum.is_number`) or a supply-relative
      ``{"frac_of", "fraction"}`` object (#3918), whose shape and rails
      ``sim_supply_relative.validate_limits`` check once the corners' supply
      maps are known. A SPICE suffix is not parsed.
    - An unrecognised key is left alone: it stays the report's
      ``coverage.unrecognized_limit_keys`` disclosure, not a refusal.
    - ``exclusive_min``/``exclusive_max`` keep their boolean rule in
      ``sim_supply_relative.validate_limits``.

    ``sim_validate._validate_measurement_form`` calls this first, so no form
    validator returns past it and both of its callers -- the whole
    ``measurements[]`` list and a step-scoped single spec -- reach it.
    """
    limits = spec.get("limits")
    if limits is None:
        return
    if not isinstance(limits, dict):
        raise SimError(
            f"measurement '{name}': 'limits' must be an object, e.g. "
            f'{{"min": 0.45, "max": 0.55}} (got {limits!r})'
        )
    for key in BOUND_KEYS:
        bound = limits.get(key)
        if (
            bound is None
            or is_number(bound)
            or sim_supply_relative.is_supply_relative(bound)
        ):
            continue
        raise SimError(
            f"measurement '{name}': limits.{key} must be a number "
            f'(got {bound!r}); a SPICE suffix such as "3u" is not parsed '
            "(write 3e-6), and a supply-relative bound is a "
            '{"frac_of", "fraction"} object'
        )
