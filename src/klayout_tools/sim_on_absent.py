"""The ``measurements[].optional`` grading policy and its ``on_absent`` opt-in
(issues #2925 and #11903).

An ``optional`` measurement that legitimately produced no value is reported
``status: "absent"`` (``value: null``, an ``info`` ``measurement_absent``
diagnostic) and by default never keeps its corner from grading ``pass`` --
even when it declares ``limits``, which are then never evaluated. That
default is deliberate (a figure that does not exist at a corner is data, not
a failure), but a caller grading that figure against a limit cannot tell an
unevaluated bound from a met one.

``on_absent: "inconclusive"`` opts in, per measurement. When that
measurement is absent, its corner grades ``inconclusive`` -- not counted in
``passed``, CLI exit 4 -- with a ``measurement_unevaluated`` marker naming
it, and the measurement's rollup ``status`` is ``inconclusive`` rather than
``pass``. Nothing else changes: the entry itself stays ``absent`` (still not
a simulator failure; a rejected ``.meas`` card grades ``error`` as before),
the other measurements on the corner keep their own statuses and rollups,
and a request that declares neither field reports byte-identically.

Split out of ``sim.py`` and ``sim_validate.py`` (both at their file-size
ratchets). Stdlib-only, like the grading leaf it imports; the marker it
decides on is built in :mod:`klayout_tools.sim_measurement_results`, beside
the grader's other diagnostics, and re-exported here for ``sim._grade_corner``.
"""

from __future__ import annotations

from typing import Any

from . import sim_cause
from .sim_errors import SimError
from .sim_fail_on_diagnostic import INCONCLUSIVE_DIAGNOSTIC_CODE
from .sim_measurement_grading import _ABSENT_STATUS, _INCONCLUSIVE_STATUS
from .sim_measurement_results import (
    UNEVALUATED_DIAGNOSTIC_CODE as UNEVALUATED_DIAGNOSTIC_CODE,
)
from .sim_measurement_results import (
    unevaluated_diagnostic as unevaluated_diagnostic,
)
from .sim_terminal_voltage import raised_by_check

#: ``measurements[].on_absent`` (issue #11903): what an ``optional``
#: measurement that legitimately produced no value does to its corner.
#: ``"absent"`` (the default) is issue #2925's behaviour byte-for-byte -- the
#: entry is ``status: "absent"`` and the corner grades from its other
#: measurements; ``"inconclusive"`` also grades the corner
#: :data:`~klayout_tools.sim_measurement_grading._INCONCLUSIVE_STATUS`.
ON_ABSENT_VALUES = ("absent", "inconclusive")


def is_legitimately_absent(cause: str | None) -> bool:
    """Whether a value-less ``optional`` measurement is absent data rather than
    an engine failure: no ngspice ``Error: measure`` reason at all, or the
    "out of interval" (never crossed) reason."""
    return cause is None or sim_cause._MEAS_ABSENT_CAUSE_RE.search(cause) is not None


def validate_flags(name: Any, spec: dict[str, Any]) -> None:
    """``optional``, when present, must be a real boolean (issue #2925), and
    ``on_absent`` (issue #11903) must be one of :data:`ON_ABSENT_VALUES` on a
    measurement that declares ``optional: true`` -- on anything else the
    opt-in could never fire and would be silently ignored. ``analysis_steps[]``
    gets the same check (every step spec passes through the form validator)
    and then refuses ``optional`` itself, so the opt-in is scalar-analysis
    only, like the flag it rides on."""
    if "optional" in spec and not isinstance(spec["optional"], bool):
        raise SimError(
            f"measurement '{name}' has a non-boolean 'optional' "
            f"({spec['optional']!r}): it must be true or false"
        )
    if "on_absent" not in spec:
        return
    value = spec["on_absent"]
    if value not in ON_ABSENT_VALUES:
        raise SimError(
            f"measurement '{name}' has on_absent={value!r}: must be one of "
            + ", ".join(repr(v) for v in ON_ABSENT_VALUES)
        )
    if spec.get("optional") is not True:
        raise SimError(
            f"measurement '{name}' declares 'on_absent' without 'optional: "
            "true': it only applies to an optional measurement that may "
            "legitimately be absent"
        )


def opted(spec: dict[str, Any]) -> bool:
    """Whether ``spec`` declared ``on_absent: "inconclusive"``."""
    return spec.get("on_absent") == "inconclusive"


def unevaluated(
    measurements_spec: list[dict[str, Any]],
    measurement_results: list[dict[str, Any]],
) -> list[str]:
    """The names, in declared order, of the opted-in measurements that are
    ``absent`` at this corner -- whose ``limits`` therefore never ran. Empty
    for every request that does not opt in, so nothing downstream changes.

    Matched by name rather than position: an ``analysis_steps[]`` corner's
    results are qualified ``<step>.<name>`` entries (and the opt-in is
    refused there anyway)."""
    absent = {
        m["name"] for m in measurement_results if m.get("status") == _ABSENT_STATUS
    }
    return [
        spec["name"]
        for spec in measurements_spec
        if opted(spec) and spec["name"] in absent
    ]


def solely_unevaluated(corner: dict[str, Any]) -> bool:
    """Whether an ``inconclusive`` corner owes that grade *only* to opted-in
    measurements that were absent: the marker is present, no measurement is
    itself ``inconclusive`` (a plausibility bound, an ambiguous margin) and
    ``options.fail_on_diagnostic`` named nothing. Such a corner's numbers are
    trustworthy -- a limit went unevaluated, nothing was distrusted -- so the
    other measurements keep their own grades and remain usable in reductions."""
    if corner.get("status") != _INCONCLUSIVE_STATUS:
        return False
    diagnostics = corner.get("diagnostics") or []
    if not any(d.get("code") == UNEVALUATED_DIAGNOSTIC_CODE for d in diagnostics):
        return False
    if any(d.get("code") == INCONCLUSIVE_DIAGNOSTIC_CODE for d in diagnostics):
        return False
    return not any(
        m.get("status") == _INCONCLUSIVE_STATUS
        for m in corner.get("measurements") or []
    )


def distrusts_measurements(corner: dict[str, Any]) -> bool:
    """Whether the corner's inconclusive grade disqualifies sibling values."""
    return (
        corner.get("status") == _INCONCLUSIVE_STATUS
        and not solely_unevaluated(corner)
        and not raised_by_check(corner)
    )


def rollup_pair_status(
    corner: dict[str, Any], m: dict[str, Any], *, opted: bool
) -> str:
    """One ``(corner, measurement)`` pair's contribution to the per-measurement
    aggregate (:func:`klayout_tools.sim_report_rollup._aggregate_measurement_status`).

    An ``absent`` entry of a measurement that opted in (``opted``) counts as
    ``inconclusive`` -- its limit was never evaluated at that corner. An
    ``inconclusive`` corner's grade is pulled down onto the measurement, as
    before, *unless* the corner is inconclusive solely because other
    measurements were absent under the opt-in: those numbers are trustworthy,
    so the sibling keeps its own ``pass``/``fail``/``absent``. With no opted-in
    measurement anywhere this is exactly the former rule."""
    status = m["status"]
    if status == _ABSENT_STATUS and opted:
        return _INCONCLUSIVE_STATUS
    if distrusts_measurements(corner):
        return _INCONCLUSIVE_STATUS
    return status
