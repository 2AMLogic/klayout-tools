"""A run's resolved request bound to ``_stage_script_lines`` (issue #11979).

``place_and_route.py`` sits at its line ceiling, so the per-stage script
call with its thirty keyword arguments lives here. The binding reads the
validated request shape (``_RequestLevelChecks``, in
:mod:`klayout_tools.place_and_route_request_checks`) directly; the stage
loop then names only what changes per stage -- the
stage, its clocks, the checkpoint it reads and, for a route stage resumed
from a pass checkpoint, the pass it resumes from -- and gets the stage's
whole script back with the ``dont_touch`` protection and the ``macro_views``
lines appended, exactly as the loop used to assemble it inline.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING, Any

from .place_and_route_corner_decks import extra_corner_liberties

if TYPE_CHECKING:
    from .place_and_route_clock import ClockConstraints
    from .place_and_route_corner_decks import RepairCorners
    from .place_and_route_macro_views import MacroViews
    from .place_and_route_request_checks import _RequestLevelChecks

    #: ``(stage, clocks, checkpoint_in, route_from_pass) -> the stage's script``.
    Compose = Callable[[str, ClockConstraints, str | None, int | None], list[str]]


def sweep_inputs(
    stage: str,
    corners: list[dict[str, Any]],
    macros: list[dict[str, Any]],
    nominal: list[str],
) -> list[str]:
    """The pad and macro models the post-route sweep reads, whose results the
    route checkpoint includes. A macro model that is one of ``nominal`` is
    already an input of every stage."""
    if stage != "route":
        return []
    return [
        path
        for corner in corners
        for path in extra_corner_liberties(corner, macros)
        if path in corner.get("io_liberties", ()) or path not in nominal
    ]


def script_composer(
    build: Callable[..., list[str]],
    checks: _RequestLevelChecks,
    tech_lef: str,
    cell_lef: str,
    liberty_path: str,
    macro_liberty_paths: list[str],
    views: MacroViews,
    repair_corners: RepairCorners,
    io_lefs: tuple[str, ...] = (),
) -> Compose:
    """Bind one run's resolved inputs to ``build`` (``_stage_script_lines``,
    passed in so the caller's namespace -- and a test's patch of it -- is the
    one used): ``checks``, which carries the ``dont_touch`` protection, the
    resolved LEF and liberty paths, the macro liberties, the
    ``macro_views`` writer, whose output directory and top name place the
    stage checkpoints, and the resolved ``pdk.repair_corners`` (issue
    #12204). The per-stage call supplies
    ``stage``, its ``clocks``, the checkpoint it reads (``None`` at
    ``floorplan``) and ``route_from_pass`` (issue #11979), and writes the
    stage's own ``<top>_<stage>.odb`` checkpoint path under ``output_dir``."""
    stage_lines = partial(
        build,
        instance_groups=checks.instance_groups,
        tech_lef=tech_lef,
        io_lefs=io_lefs,
        cell_lef=cell_lef,
        liberty_path=liberty_path,
        netlist_path=checks.netlist_path,
        hdl_toplevel=checks.hdl_toplevel,
        floorplan=checks.floorplan,
        io_spec=checks.io_spec,
        macros=checks.macros,
        power=checks.power,
        max_transition_ns=checks.max_transition_ns,
        max_capacitance_pf=checks.max_capacitance_pf,
        max_fanout=checks.max_fanout,
        input_delay_ns=checks.input_delay_ns,
        output_delay_ns=checks.output_delay_ns,
        multicycle=checks.multicycle,
        timing_margins=checks.timing_margins,
        power_activity=checks.power_activity,
        cell_library=checks.cell_library,
        seed=checks.seed,
        output_dir=views.output_dir,
        route_critical_nets_percentage=checks.route_critical_nets_percentage,
        placement_density=checks.placement_density,
        route_congestion_iterations=checks.route_congestion_iterations,
        route_allow_congestion=checks.route_allow_congestion,
        route_layers=checks.route_layers,
        max_antenna_repair_iterations=checks.max_antenna_repair_iterations,
        antenna_repair_ratio_margin=checks.antenna_repair_ratio_margin,
        route_pin_access=checks.route_pin_access,
        route_detailed=checks.route_detailed,
        macro_liberty_paths=macro_liberty_paths,
        library=checks.library,
        repair_corners=repair_corners,
    )

    def compose(
        stage: str,
        clocks: ClockConstraints,
        checkpoint_in: str | None,
        route_from_pass: int | None,
    ) -> list[str]:
        lines = stage_lines(
            stage=stage,
            clocks=clocks,
            checkpoint_in=checkpoint_in,
            checkpoint_out=os.path.join(
                views.output_dir, f"{checks.hdl_toplevel}_{stage}.odb"
            ),
            route_from_pass=route_from_pass,
        )
        return checks.dont_touch.stage_lines(stage, lines) + views.stage_lines(stage)

    return compose
