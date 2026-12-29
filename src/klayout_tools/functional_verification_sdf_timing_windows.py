"""Issue #11858: which ``TIMINGCHECK`` entries have a window a negative limit
shifts off the clock edge.

A setup/hold (or recovery/removal) pair forbids a data event strictly inside
``(edge - setup, edge + hold)``. With one limit negative that window lies
wholly before or after the clock edge, so it exists only as a pair: the two
limits of one ``SETUPHOLD`` / ``RECREM`` entry, or two single-limit entries on
the same resolved signals and edges. A negative limit with no such window is
left unevaluated, saying why. Signs and sums are those of the limits as
written (``exact_fs``), not as rounded. A leaf:
``functional_verification_sdf_timing_monitors`` declares and resolves the
entries and calls :func:`apply_negative_limits` on them.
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


def _unevaluated(check: _Declared, reason: str, detail: str) -> _Declared:
    """``check`` left unevaluated: without ``refs``, no monitor watches it."""
    return replace(check, reason=reason, detail=detail, refs=())


def _combined(check: _Declared, corner: str, reason: str) -> _Declared:
    """A ``SETUPHOLD`` or ``RECREM`` entry with a negative limit: given its
    window, or unevaluated (for ``reason``) when the limits define none."""
    before, after = check.exact_fs
    if before + after > 0:
        return replace(check, window=(check.limits_fs[0], check.limits_fs[1]))
    first, second = _COMBINED_KINDS[check.kind]
    return _unevaluated(
        check,
        reason,
        f"its negative limit defines no window: {first} + {second} <= 0 "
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
    a later SDF annotation overrides an earlier one, so the earlier ones are
    unevaluated (for ``reason``) whatever follows. When the two in force
    define a shifted window, the one with the positive limit carries its
    monitor, which covers the other; otherwise a negative one is unevaluated
    and a non-negative one keeps its own monitor."""
    in_force = [side[-1] for side in (before, after) if side]
    overridden = [
        _unevaluated(
            check,
            reason,
            f"overridden by a later {check.kind} entry for the same ports and edges",
        )
        for check in (*before[:-1], *after[:-1])
    ]
    first, second = (name.lower() for name in names)
    why = ""
    if len(in_force) == 2:
        limits = [check.exact_fs[0] for check in in_force]
        if sum(limits) <= 0:
            why = f"defines no window: {first} + {second} <= 0"
        elif min(limits) < 0:
            other, carrier = sorted(in_force, key=lambda check: check.exact_fs[0])
            window = (in_force[0].limits_fs[0], in_force[1].limits_fs[0])
            return [
                *overridden,
                replace(carrier, window=window),
                replace(other, carried_by=carrier.ident),
            ]
    else:
        missing = names[1] if before else names[0]
        why = f"has no paired {missing} limit on the same ports and edges"
    detail = f"its negative limit at corner {corner} {why}"
    return overridden + [
        _unevaluated(check, reason, detail) if check.exact_fs[0] < 0 else check
        for check in in_force
    ]


def apply_negative_limits(
    declared: Sequence[_Declared], corner: str, reason: str
) -> list[_Declared]:
    """``declared`` with every negative limit accounted for: a ``window`` on
    the entry whose monitor evaluates it, ``carried_by`` on an entry that
    monitor also covers, or unevaluated for ``reason``. Entries of signals
    with only non-negative limits are returned as they are. Entries must be
    resolved: they pair by the signals in ``refs``, however the SDF spells
    them."""
    changed: dict[int, _Declared] = {}
    groups: dict[tuple, tuple[list[_Declared], list[_Declared]]] = {}
    for check in declared:
        if check.reason:
            continue
        if check.kind in _COMBINED_KINDS:
            if min(check.exact_fs) < 0:
                changed[check.ident] = _combined(check, corner, reason)
            continue
        for names in _PAIRED_KINDS:
            if check.kind in names:
                key = (names, check.refs, tuple(pin.edge for pin in check.pins))
                sides = groups.setdefault(key, ([], []))
                sides[names.index(check.kind)].append(check)
    for (names, _, _), (before, after) in groups.items():
        if any(check.exact_fs[0] < 0 for check in (*before, *after)):
            for check in _paired(before, after, names, corner, reason):
                changed[check.ident] = check
    return [changed.get(check.ident, check) for check in declared]
