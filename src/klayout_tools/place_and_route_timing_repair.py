"""Timing-driven placement and repair settings for ``klt place-and-route``
(issues #8464 and #11833).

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

A clock also turns on those passes, and ``global_placement
-timing_driven``. ``request.timing_driven_placement`` and
``request.resizer_repair`` (issue #11833) switch either off while the
constraints, clock-tree synthesis and timing reports stay. The two are
independent; ``-timing_driven`` runs a ``repair_design`` of its own, so a
run with no resizing from either source sets both ``false``.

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
from .place_and_route_corner_decks import (
    NO_REPAIR_CORNERS,
    RepairCorners,
    validate_repair_corners,
)

#: The two ``request.constraints`` keys, in the order ``repair_timing``'s
#: flags are emitted.
MARGIN_FIELDS = ("setup_margin_ns", "hold_margin_ns")

#: The two top-level boolean request keys (issue #11833), both ``True`` when
#: omitted. Each is also a :class:`TimingRepairMargins` field name.
SWITCH_FIELDS = ("timing_driven_placement", "resizer_repair")

#: The parasitic basis ``repair_timing`` decided against: always the
#: placement-stage estimate, since no repair runs at ``route`` or on SPEF.
PARASITIC_BASIS = "placement"


@dataclass(frozen=True)
class TimingRepairMargins:
    """A run's ``repair_timing`` margins (issue #8464) and which
    timing-optimisation passes it asked for (issue #11833).

    ``setup_ns``/``hold_ns`` are the validated
    ``constraints.setup_margin_ns``/``hold_margin_ns``, ``None`` when the
    request omitted them. ``constrained`` is whether the run has a clock
    at all -- an unconstrained run skips every pass below whatever the two
    switches say. ``timing_driven_placement`` is ``global_placement
    -timing_driven``; ``resizer_repair`` is the ``repair_design`` and
    ``repair_timing`` calls of ``place`` and ``cts``.
    """

    setup_ns: float | None = None
    hold_ns: float | None = None
    constrained: bool = True
    timing_driven_placement: bool = True
    resizer_repair: bool = True
    #: Validated ``pdk.repair_corners`` (issue #12204), ``None`` when omitted;
    #: resolved to Liberty files once the run's own corner is known.
    repair_corners: tuple[str, ...] | None = None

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

    def applied_fields(self) -> dict[str, bool]:
        """The two switches as the response's ``applied`` block states them:
        the request's choice, and ``False`` for both on an unconstrained run,
        which has no clock for either pass to work from."""
        return {
            field: self.constrained and getattr(self, field) for field in SWITCH_FIELDS
        }

    def reaches_repair(self, target_stage: str) -> bool:
        """Can the run reach the first setup and hold repair in place?"""
        return (
            self.constrained
            and self.resizer_repair
            and STAGE_ORDER.index(target_stage) >= STAGE_ORDER.index("place")
        )

    def response_block(
        self, target_stage: str, corners: RepairCorners = NO_REPAIR_CORNERS
    ) -> dict[str, Any]:
        """The additive top-level ``timing_repair`` block: the validated
        margins echoed (``null`` when omitted) and the parasitic basis the
        repair decision was made against. ``parasitic_basis`` is
        ``"placement"`` only when ``repair_timing`` actually ran -- a
        constrained run with ``resizer_repair`` on whose ``target_stage`` is
        ``place`` or later -- and ``null`` otherwise. ``corners`` (issue
        #12204) adds the list repair loaded, when the request named one."""
        return {
            "setup_margin_ns": self.setup_ns,
            "hold_margin_ns": self.hold_ns,
            "parasitic_basis": PARASITIC_BASIS
            if self.reaches_repair(target_stage)
            else None,
            **corners.response_fields(target_stage),
        }


def _validate_switch(request: dict[str, Any], field: str) -> bool:
    """One optional boolean in :data:`SWITCH_FIELDS`; omitted/``null`` is
    ``True``, the behaviour before the field existed."""
    value = request.get(field)
    if value is None:
        return True
    if not isinstance(value, bool):
        raise PlaceAndRouteError(f"request.{field} must be a boolean, got {value!r}")
    return value


def validate_margins(
    constraints: dict[str, Any],
    clock_period_ns: float | None,
    request: dict[str, Any] | None = None,
) -> TimingRepairMargins:
    """Validate the two optional margin fields (issue #8464) and, read off
    the top-level ``request``, the two pass switches (issue #11833).

    Each is independently optional; when given it must be a finite number
    ``>= 0`` (``0`` is valid and explicit). Booleans, negative numbers,
    NaN/infinity and non-numbers raise :class:`PlaceAndRouteError` naming
    the field. Either margin on an unconstrained run (no ``clocks`` and no
    ``clock_period_ns``) is an error: ``repair_timing`` would be skipped,
    so there is no slack to leave margin on. The same holds, for the same
    reason, when the request turns ``resizer_repair`` off.

    ``request.pdk.repair_corners`` (issue #12204) is read off ``request`` too
    and refused under the same two conditions.
    """
    switches = {
        field: _validate_switch(request or {}, field) for field in SWITCH_FIELDS
    }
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
    # `margins` keeps `MARGIN_FIELDS`' order, so both read setup/hold.
    named = f"request.constraints.{'/'.join(margins)}"
    verb = "require" if len(margins) == 2 else "requires"
    if margins and clock_period_ns is None:
        raise PlaceAndRouteError(
            f"{named} {verb}"
            " request.constraints.clocks or clock_period_ns -- repair_timing"
            " leaves margin on a clock's slack"
        )
    if margins and not switches["resizer_repair"]:
        raise PlaceAndRouteError(
            f"{named} {verb} repair_timing, which request.resizer_repair: false"
            " turns off -- drop the margin or the switch"
        )
    return TimingRepairMargins(
        setup_ns=margins.get("setup_margin_ns"),
        hold_ns=margins.get("hold_margin_ns"),
        constrained=clock_period_ns is not None,
        repair_corners=validate_repair_corners(
            (request or {}).get("pdk"),
            clock_period_ns=clock_period_ns,
            resizer_repair=switches["resizer_repair"],
        ),
        **switches,
    )
