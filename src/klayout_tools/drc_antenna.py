"""``check="antenna"`` for ``klt drc`` (issue #812): a flat, connectivity-free
approximation of an antenna / process-antenna-area-ratio check.

Split out of :mod:`klayout_tools.drc` as a pure move to satisfy its per-file
size ratchet (issue #11358); the module docstring there and ``docs/cli/drc.md``
describe the check. ``drc`` imports it back under the same name.
"""

from __future__ import annotations

from typing import Any


def run_antenna_check(region: Any, other_region: Any | None, rule: Any) -> Any:
    """``check="antenna"`` (issue #812): a flat, connectivity-free
    approximation of an antenna/process-antenna-area-ratio (PAAR) check.

    **This is not a net-aware antenna check.** A real antenna/PAAR rule
    accumulates conductor area *per net*, reset at each via level -- a
    question this purely-geometric engine cannot answer without net
    extraction (``extract.py``'s ``LayoutToNetlist`` machinery, a different
    code path entirely, not wired into this module). Instead, this sums
    ``region``'s and ``other_region``'s total merged area across the whole
    checked cell (no per-net split) and reports at most one flat violation
    per ``(rule, cell)`` when ``area(region) / area(other_region)`` exceeds
    ``rule.antenna_ratio_max`` -- or when ``region`` has nonzero area but
    ``other_region`` has none at all (an undefined/infinite ratio, treated
    as a violation whenever ``region`` is present). Mirrors how
    ``"enclosing"``/``"enclosed"`` already document their own approximation
    of the official rule they check (see ``DrcRule``'s docstring); a future
    golden-pair author must not assume more precision than this primitive
    actually has.

    Returns ``region``'s own bounding box (``kdb.Box``) as the violation's
    reported location when the ratio is exceeded, or ``None`` when it is
    not -- there is no single real polygon that "is" this flat, whole-cell
    violation the way there is for ``"area"``, so the caller reports
    ``polygon: null`` for it (see ``run_drc``'s ``_ANTENNA_CHECKS`` branch).

    Raises :class:`~klayout_tools.drc.DrcError` (imported lazily: ``drc``
    imports this module) if ``rule.antenna_ratio_max`` is unset or
    ``other_region`` is ``None`` (a two-layer check kind missing its second
    layer, the same requirement ``_run_check`` enforces for
    ``_TWO_LAYER_CHECKS``).
    """
    from .drc import DrcError  # local: `drc` imports this module

    if other_region is None:
        raise DrcError(f"rule '{rule.id}': check 'antenna' requires other_layer")
    if rule.antenna_ratio_max is None:
        raise DrcError(f"rule '{rule.id}': check 'antenna' requires antenna_ratio_max")

    layer_area = sum(p.area() for p in region.each_merged())
    if layer_area == 0:
        return None

    other_area = sum(p.area() for p in other_region.each_merged())
    if other_area == 0:
        # Nonzero antenna-layer area with zero protection-layer area
        # anywhere in this cell -- an undefined ratio, always worse than any
        # finite `antenna_ratio_max`.
        return region.bbox()

    ratio = layer_area / other_area
    if ratio > rule.antenna_ratio_max:
        return region.bbox()
    return None
