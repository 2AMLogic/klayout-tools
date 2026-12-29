"""Timing-repair margins for ``klt place-and-route`` (issue #8464).

``repair_timing`` runs in the ``place`` stage (setup and hold) and again
in the ``cts`` stage once the clock trees exist (issue #10098, followed
there by ``repair_timing -hold``), each right after ``estimate_parasitics
-placement``. That placement-stage estimate is more
optimistic than the route-stage global-route estimate, and far more
optimistic than the extracted SPEF ``klt sta`` times, so a route whose
in-flow slack is positive at every corner can still fail signoff-style STA
at a slow low-voltage corner. ``constraints.setup_margin_ns`` /
``constraints.hold_margin_ns`` let a caller ask OpenROAD's own
``repair_timing -setup_margin`` / ``-hold_margin`` to leave that much slack
at the repair corner, without distorting ``clock_period_ns`` (which shifts
every reported slack, ``fmax_mhz``, ``corners[]`` and ``spef_sta``) or
hand-calibrating ``library.wire_rc`` per design.

Validation, Tcl line formatting and the ``timing_repair`` response block
live here, outside ``place_and_route.py``/``place_and_route_script.py``,
to keep those files under their size and complexity ratchets (the
``place_and_route_multicycle.py`` precedent).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ._dont_use import HoldRepairExclusions
from ._jsonnum import is_finite_number
from .place_and_route_base import STAGE_ORDER, PlaceAndRouteError

#: The two ``request.constraints`` keys, in the order ``repair_timing``'s
#: flags are emitted.
MARGIN_FIELDS = ("setup_margin_ns", "hold_margin_ns")

#: The parasitic basis ``repair_timing`` decided against: always the
#: placement-stage estimate, since no repair runs at ``route`` or on SPEF.
PARASITIC_BASIS = "placement"


@dataclass(frozen=True)
class TimingRepairMargins:
    """A run's ``repair_timing`` margins (issue #8464).

    ``setup_ns``/``hold_ns`` are the validated
    ``constraints.setup_margin_ns``/``hold_margin_ns``, ``None`` when the
    request omitted them. ``constrained`` is whether the run has a clock
    at all -- an unconstrained run skips ``repair_timing``, so there is no
    repair decision to report a parasitic basis for.
    """

    setup_ns: float | None = None
    hold_ns: float | None = None
    constrained: bool = True

    @property
    def flags(self) -> str:
        """``repair_timing``'s margin flags, each with a leading space;
        ``""`` when neither margin was requested, so the emitted line is
        byte-identical to the pre-#8464 one."""
        out = ""
        if self.setup_ns is not None:
            out += f" -setup_margin {self.setup_ns}"
        if self.hold_ns is not None:
            out += f" -hold_margin {self.hold_ns}"
        return out

    def repair_timing_line(self, *prefix_flags: str) -> str:
        """The ``repair_timing`` call: ``repair_timing`` (``place``, and
        ``cts`` once the trees exist) or ``repair_timing -hold`` (``cts``),
        with the requested margins appended."""
        return (
            "repair_timing" + "".join(f" {flag}" for flag in prefix_flags) + self.flags
        )

    def setup_and_hold_lines(self, hold: HoldRepairExclusions) -> list[str]:
        """Setup, then hold: the bare ``repair_timing``, or, when ``hold``
        lifts a default, the same two phases as separate calls with the same
        margin flags, so that only the hold one runs with it lifted."""
        if not hold.lifted:
            return [self.repair_timing_line()]
        return [self.repair_timing_line("-setup"), *self.hold_lines(hold)]

    def hold_lines(self, hold: HoldRepairExclusions) -> list[str]:
        """``repair_timing -hold``, inside ``hold``'s lift."""
        return hold.around(self.repair_timing_line("-hold"))

    def response_block(self, target_stage: str) -> dict[str, Any]:
        """The additive top-level ``timing_repair`` block: the validated
        margins echoed (``null`` when omitted) and the parasitic basis the
        repair decision was made against. ``parasitic_basis`` is
        ``"placement"`` only when ``repair_timing`` actually ran -- a
        constrained run whose ``target_stage`` is ``place`` or later --
        and ``null`` for a ``floorplan``-stage or unconstrained run."""
        repaired = self.constrained and _reaches_repair(target_stage)
        return {
            "setup_margin_ns": self.setup_ns,
            "hold_margin_ns": self.hold_ns,
            "parasitic_basis": PARASITIC_BASIS if repaired else None,
        }


def _reaches_repair(target_stage: str) -> bool:
    """True when ``target_stage`` is ``place`` or later, i.e. the run
    reaches the first ``repair_timing`` call."""
    return STAGE_ORDER.index(target_stage) >= STAGE_ORDER.index("place")


def validate_margins(
    constraints: dict[str, Any], clock_period_ns: float | None
) -> TimingRepairMargins:
    """Validate the two optional margin fields (issue #8464).

    Each is independently optional; when given it must be a finite number
    ``>= 0`` (``0`` is valid and explicit). Booleans, negative numbers,
    NaN/infinity and non-numbers raise :class:`PlaceAndRouteError` naming
    the field. Either margin on an unconstrained run (no ``clocks`` and no
    ``clock_period_ns``) is an error: ``repair_timing`` would be skipped,
    so there is no slack to leave margin on.
    """
    margins: dict[str, float] = {}
    for field in MARGIN_FIELDS:
        value = constraints.get(field)
        if value is None:
            continue
        if not is_finite_number(value) or value < 0:
            raise PlaceAndRouteError(
                f"request.constraints.{field} must be a finite number >= 0, "
                f"got {value!r}"
            )
        margins[field] = float(value)
    if margins and clock_period_ns is None:
        # `margins` keeps `MARGIN_FIELDS`' order, so both read setup/hold.
        verb = "require" if len(margins) == 2 else "requires"
        raise PlaceAndRouteError(
            f"request.constraints.{'/'.join(margins)} {verb}"
            " request.constraints.clocks or clock_period_ns -- repair_timing"
            " leaves margin on a clock's slack"
        )
    return TimingRepairMargins(
        setup_ns=margins.get("setup_margin_ns"),
        hold_ns=margins.get("hold_margin_ns"),
        constrained=clock_period_ns is not None,
    )
