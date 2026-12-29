"""Issue #11858: which ``TIMINGCHECK`` entries have a window a negative limit
shifts off the clock edge.

A setup/hold (or recovery/removal) pair forbids a data event strictly inside
``(edge - setup, edge + hold)``. With one limit negative that window lies
wholly before or after the clock edge, so it exists only as a pair: the two
limits of one ``SETUPHOLD`` / ``RECREM`` entry, or two single-limit entries on
the same instance, ports and edges. A negative limit with no such window is
left unevaluated, saying why. A leaf: ``functional_verification_sdf_timing_monitors``
declares the entries and calls :func:`apply_negative_limits` on them.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .functional_verification_sdf_timing_monitors import _Declared

#: The single-limit kinds that share a window: the side before the clock edge,
#: then the side after it.
_PAIRED_KINDS = (("SETUP", "HOLD"), ("RECOVERY", "REMOVAL"))
#: The two-limit kinds, each with its names for the two sides.
_COMBINED_KINDS = {
    "SETUPHOLD": ("setup", "hold"),
    "RECREM": ("recovery", "removal"),
}


def _combined(check: _Declared, corner: str, reason: str) -> _Declared:
    """A ``SETUPHOLD`` or ``RECREM`` entry with a negative limit: given its
    window, or unevaluated (for ``reason``) when the limits define none."""
    before, after = check.limits_fs
    if before + after > 0:
        return replace(check, window=(before, after))
    first, second = _COMBINED_KINDS[check.kind]
    return replace(
        check,
        reason=reason,
        detail=f"its negative limit defines no window: {first} + {second} <= 0 "
        f"at corner {corner}",
    )


def _paired(
    before: list[_Declared],
    after: list[_Declared],
    names: tuple[str, str],
    corner: str,
    reason: str,
) -> list[_Declared]:
    """The single-limit entries watching one pair of signals, of which at
    least one is negative. The last entry of each side is the one in force, as
    a later SDF annotation overrides an earlier one. When those two define a
    shifted window, the one with the positive limit carries its monitor, which
    covers the others; otherwise each negative entry is unevaluated (for
    ``reason``) and each non-negative one keeps its own monitor."""
    entries = [*before, *after]
    first, second = (name.lower() for name in names)
    if before and after:
        window = (before[-1].limits_fs[0], after[-1].limits_fs[0])
        if sum(window) <= 0:
            why = f"defines no window: {first} + {second} <= 0"
        elif min(window) < 0:
            carrier = before[-1] if window[1] < 0 else after[-1]
            return [
                replace(check, window=window)
                if check is carrier
                else replace(check, carried_by=carrier.ident)
                for check in entries
            ]
        else:
            why = "is overridden by a later entry for the same ports and edges"
    else:
        missing = names[1] if before else names[0]
        why = f"has no paired {missing} limit on the same ports and edges"
    return [
        replace(
            check, reason=reason, detail=f"its negative limit at corner {corner} {why}"
        )
        if check.limits_fs[0] < 0
        else check
        for check in entries
    ]


def apply_negative_limits(
    declared: Sequence[_Declared], corner: str, reason: str
) -> list[_Declared]:
    """``declared`` with every negative limit accounted for: a ``window`` on
    the entry whose monitor evaluates it, ``carried_by`` on an entry that
    monitor also covers, or unevaluated for ``reason``. Entries of signals
    with only non-negative limits are returned as they are."""
    changed: dict[int, _Declared] = {}
    groups: dict[tuple, tuple[list[_Declared], list[_Declared]]] = {}
    for check in declared:
        if check.reason:
            continue
        if check.kind in _COMBINED_KINDS:
            if min(check.limits_fs) < 0:
                changed[check.ident] = _combined(check, corner, reason)
            continue
        for names in _PAIRED_KINDS:
            if check.kind in names:
                key = (names, check.instance, check.pins)
                sides = groups.setdefault(key, ([], []))
                sides[names.index(check.kind)].append(check)
    for (names, _, _), (before, after) in groups.items():
        if any(check.limits_fs[0] < 0 for check in (*before, *after)):
            for check in _paired(before, after, names, corner, reason):
                changed[check.ident] = check
    return [changed.get(check.ident, check) for check in declared]
