"""The Liberty decks a ``klt place-and-route`` run reads beyond ``pdk.corner``'s
standard-cell one: each macro's, the post-route sweep corners' and the timing
repair corners'.

``request.pdk.repair_corners`` (issue #12204) names corners that the ``place``
and ``cts`` sessions load together with ``pdk.corner``, so ``repair_design``
and ``repair_timing`` see every one of them: setup at a slow corner and hold
at a fast one in the same run. Every other stage stays single-corner at
``pdk.corner``, and the report-only post-route sweep (``pdk.sweep_corners``)
is unrelated.

Request validation, corner resolution, the Liberty-loading Tcl and the
response field live here, outside the script and orchestrator modules. This
module loads neither, so both may load it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from . import macros as macro_spec
from ._tcl import tcl_literal
from .pdk_sweep_corners import list_sweep_corners
from .place_and_route_base import STAGE_ORDER, PlaceAndRouteError
from .place_and_route_macro_lib import check_output_transition_tables

if TYPE_CHECKING:
    from .place_and_route_request_checks import _RequestLevelChecks

_FIELD = "request.pdk.repair_corners"

#: The stages that call ``repair_design``/``repair_timing``.
REPAIR_STAGES = ("place", "cts")


def _sweep_macro_libs(macros: list[dict[str, Any]] | None, corner: str) -> list[str]:
    """The ``request.macros[].lib`` paths to read at corner ``corner``, in
    request order (issue #9340) -- ``macro_lib_for_corner``'s own resolution, so a
    ``lib`` with no entry for it (and no ``default``) is that helper's hard error."""
    paths: list[str] = []
    for macro in macros or []:
        lib = macro_spec.macro_lib_for_corner(
            {**macro, "cell": macro["cell_name"]}, corner, error_cls=PlaceAndRouteError
        )
        if lib is not None:
            paths.append(lib)
    return paths


def validate_repair_corners(
    pdk_spec: Any, *, clock_period_ns: float | None, resizer_repair: bool
) -> tuple[str, ...] | None:
    """``request.pdk.repair_corners``: ``None`` when omitted or ``null``, else
    a non-empty array of distinct corner names. A request that could never
    repair at them is refused: one with no clock, with ``resizer_repair:
    false``, or with ``pdk.rebuild_corners`` (one layout per corner, each
    optimised at its own). Membership is checked once the cell library's
    corners are resolved (:func:`resolve_repair_corners`)."""
    value = pdk_spec.get("repair_corners") if isinstance(pdk_spec, dict) else None
    if value is None:
        return None
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(item, str) and item for item in value)
    ):
        raise PlaceAndRouteError(f"{_FIELD} must be a non-empty list of corner names")
    if duplicates := sorted({name for name in value if value.count(name) > 1}):
        raise PlaceAndRouteError(
            f"{_FIELD} names corner(s) more than once: {', '.join(duplicates)}"
        )
    if "rebuild_corners" in pdk_spec:
        raise PlaceAndRouteError(
            f"{_FIELD} and request.pdk.rebuild_corners are mutually exclusive -- "
            "rebuild_corners builds one layout per corner, repair_corners "
            "repairs one layout at several"
        )
    if clock_period_ns is None:
        raise PlaceAndRouteError(
            f"{_FIELD} requires request.constraints.clocks or clock_period_ns "
            "-- repair_timing needs a clock"
        )
    if not resizer_repair:
        raise PlaceAndRouteError(
            f"{_FIELD} requires repair_timing, which request.resizer_repair: false "
            "turns off -- drop the corners or the switch"
        )
    return tuple(value)


@dataclass(frozen=True)
class RepairCorners:
    """The Liberty decks ``place`` and ``cts`` load. Empty (the default) keeps
    every stage's single-corner load."""

    #: ``(corner name, liberty paths)``, the standard-cell deck first and then
    #: each macro's. ``pdk.corner`` leads: the first corner defined is
    #: OpenSTA's default one.
    decks: tuple[tuple[str, tuple[str, ...]], ...] = ()

    @property
    def names(self) -> list[str]:
        return [name for name, _ in self.decks]

    @property
    def macro_paths(self) -> list[str]:
        return [path for _, paths in self.decks for path in paths[1:]]

    def load_lines(self, stage: str, default_lines: list[str]) -> list[str]:
        """``stage``'s ``read_liberty`` lines: ``default_lines`` unless the
        stage repairs under several corners, which needs ``define_corners``
        before any ``read_liberty`` (OpenSTA ``STA-482``)."""
        if not self.decks or stage not in REPAIR_STAGES:
            return default_lines
        return [
            "define_corners " + " ".join(map(tcl_literal, self.names)),
            *(
                f"read_liberty -corner {tcl_literal(name)} {tcl_literal(path)}"
                for name, paths in self.decks
                for path in paths
            ),
        ]

    def adapt_lines(self, stage: str, lines: list[str]) -> list[str]:
        """``stage``'s finished script with what OpenROAD needs once several
        corners are loaded:

        - ``report_power_metric`` must name one (``pdk.corner``): it has no
          default and fails the stage (``STA-0103``).
        - ``clock_tree_synthesis`` must insert no dummy loads: it picks them
          from every corner's library but can place only the first's, and
          fails the stage on any other (``CTS-0118``)."""
        if len(self.decks) < 2 or stage not in REPAIR_STAGES:
            return lines
        suffixes = {
            "report_power_metric": f" -corner {tcl_literal(self.decks[0][0])}",
            "clock_tree_synthesis": " -dont_use_dummy_load",
        }
        return [line + suffixes.get(line.split(" ", 1)[0], "") for line in lines]

    def input_paths(self, stage: str) -> list[str]:
        """The files ``--resume`` must hash for ``stage`` beyond the run's own."""
        if stage not in REPAIR_STAGES:
            return []
        return [path for _, paths in self.decks for path in paths]

    def response_fields(self, target_stage: str) -> dict[str, list[str] | None]:
        """``timing_repair.corners``: absent when the request named none,
        ``null`` when the run stopped before the first repair."""
        if not self.decks:
            return {}
        reached = STAGE_ORDER.index(target_stage) >= STAGE_ORDER.index("place")
        return {"corners": self.names if reached else None}


NO_REPAIR_CORNERS = RepairCorners()


def resolve_repair_corners(
    names: tuple[str, ...] | None,
    *,
    cell_library: str,
    pdk_info: dict[str, Any],
    corner: str,
    liberty_path: str,
    macros: list[dict[str, Any]],
) -> RepairCorners:
    """The decks for ``names`` plus the run's own ``corner``. A name the cell
    library does not ship, or a macro ``lib`` with no entry (and no
    ``default``) for a corner, is a request error."""
    if names is None:
        return NO_REPAIR_CORNERS
    others = [name for name in names if name != corner]
    decks = {
        entry["name"]: entry["path"]
        for entry in list_sweep_corners(
            cell_library,
            pdk_info,
            PlaceAndRouteError,
            others,
            field=_FIELD,
            merge_hint="; drop request.pdk.repair_corners",
        )
    }
    ordered = [(corner, liberty_path), *((name, decks[name]) for name in others)]
    return RepairCorners(
        tuple(
            (name, (path, *_sweep_macro_libs(macros, name))) for name, path in ordered
        )
    )


def resolve_run_decks(
    checks: _RequestLevelChecks,
    pdk_info: dict[str, Any],
    corner: str,
    liberty_path: str,
) -> tuple[list[str], list[dict[str, str]], RepairCorners]:
    """``(macro_liberty_paths, sweep_corners, repair_corners)`` for a run at
    ``corner``, resolved before any stage: an unknown corner name, a macro
    ``lib`` with no entry for a corner, or a macro deck the engine cannot use
    is a request error here rather than after the route."""
    macro_libs = _sweep_macro_libs(checks.macros, corner)
    swept = list_sweep_corners(
        checks.cell_library, pdk_info, PlaceAndRouteError, checks.sweep_corners
    )
    swept_libs = [
        path
        for entry in swept
        for path in _sweep_macro_libs(checks.macros, entry["name"])
    ]
    repair = resolve_repair_corners(
        checks.timing_margins.repair_corners,
        cell_library=checks.cell_library,
        pdk_info=pdk_info,
        corner=corner,
        liberty_path=liberty_path,
        macros=checks.macros,
    )
    check_output_transition_tables(macro_libs + swept_libs + repair.macro_paths)
    return macro_libs, swept, repair
