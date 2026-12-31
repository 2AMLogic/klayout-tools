"""Per-corner Liberty timing models of the routed block (issue #11290).

With ``request.macro_views: true``, a run that reaches ``"route"`` writes
``<hdl_toplevel>.timing_models/<hdl_toplevel>__<corner>.lib`` for every
corner its sweep covers, so a parent can stamp the one routed layout into a
multi-corner sign-off. Each
model comes from its own single-corner OpenROAD session over the routed
checkpoint, reading that corner's standard-cell and macro Liberty; with
``post_route_spef`` every session reads the one SPEF the run extracted,
otherwise each estimates parasitics from global routing as the ``pdk.corner``
model does. So the files differ by the Liberty (PVT) each was built with,
never by an interconnect RC corner.

The sessions run after the stages and after the ``read_spef`` session, which
is where the SPEF comes from; they are not stage artifacts, and ``--resume``
regenerates them. Tcl generation and subprocess invocation only -- the file
names, the finishing of each written file and its check live in
:mod:`klayout_tools.place_and_route_macro_views`.
"""

from __future__ import annotations

import os
from contextlib import nullcontext
from typing import Any
from urllib.parse import quote

from ._artifact_envelope import ANCHOR_CWD, RepoRoot
from ._openroad_engine import run_openroad
from ._openroad_io import script_stem, write_script
from ._provenance import content_hash
from ._tcl import tcl_literal
from .place_and_route_base import PlaceAndRouteError
from .place_and_route_clock import ClockConstraints
from .place_and_route_corner_decks import extra_corner_liberties
from .place_and_route_macro_views import (
    PARASITICS_ESTIMATE,
    PARASITICS_SPEF,
    MacroViews,
    check_timing_model,
    corner_lib_path,
    finalize_timing_model,
    require_view,
    view_paths,
)
from .place_and_route_post_route import post_route_step
from .place_and_route_script import _wire_rc_lines
from .place_and_route_stage_output import _check_request_errors, _engine_error_message


def _script_lines(
    views: MacroViews,
    corner: dict[str, str],
    *,
    checkpoint_in: str,
    macro_libs: list[str],
    clocks: ClockConstraints,
    spef_path: str | None,
    io_spec: dict[str, Any],
    library: dict[str, Any] | None,
    model_line: str,
) -> list[str]:
    """One single-corner session: the routed checkpoint, this corner's
    Liberty (standard cells, then each ``request.macros[].lib``), the clock
    every later-stage session re-creates after its ``read_db``, the
    parasitics, and the model as its last and only write. No I/O delays or
    multicycle exceptions: those constrain paths, and the model
    characterises arcs (verified live: the file is byte-identical). No
    boundary data constraints either (issue #11785): those describe one
    parent, and ``write_timing_model`` would bake them into the arcs. Nor
    clock uncertainty (issue #12204): the parent applies its own."""
    lines = [f"read_db {tcl_literal(checkpoint_in)}"]
    lines += [
        f"read_liberty {tcl_literal(path)}" for path in (corner["path"], *macro_libs)
    ]
    lines += clocks.for_timing_model().declaration_lines()
    if spef_path is not None:
        lines.append(f"read_spef {tcl_literal(spef_path)}")
    else:
        lines += [
            *_wire_rc_lines(io_spec, library),
            "estimate_parasitics -global_routing",
        ]
    lines.append(model_line)
    return lines


def _run_session(
    views: MacroViews,
    stem: str,
    lines: list[str],
    *,
    label: str,
    threads: int,
    engine_logs: list[dict[str, Any]] | None,
    repo_root: RepoRoot,
) -> None:
    """Run one model session and raise on a failed one."""
    script_path = os.path.join(views.output_dir, f"pnr_{stem}.tcl")
    write_script(
        script_path, lines, label="place-and-route", error_cls=PlaceAndRouteError
    )
    completed = run_openroad(
        script_path,
        os.path.join(views.output_dir, f"{stem}_metrics.json"),
        error_cls=PlaceAndRouteError,
        threads=threads,
        engine_logs=engine_logs,
        repo_root=repo_root,
    )
    _check_request_errors(completed)
    with completed.diagnostics(PlaceAndRouteError):
        if completed.returncode != 0:
            raise PlaceAndRouteError(_engine_error_message(label, completed))


def write_timing_models(
    views: MacroViews,
    *,
    checkpoint_in: str,
    spef_path: str | None,
    macros: list[dict[str, Any]],
    clocks: ClockConstraints,
    io_spec: dict[str, Any],
    library: dict[str, Any] | None,
    run_corner: dict[str, str],
    threads: int,
    engine_logs: list[dict[str, Any]] | None,
    repo_root: RepoRoot = ANCHOR_CWD,
) -> list[dict[str, Any]]:
    """Write and check one timing model per corner of ``views.corners``, in
    order; ``[]`` when the views were not requested or nothing is swept. With
    boundary data constraints (issue #11785) also write ``run_corner``'s
    model, which no stage session could write without them; the caller
    finishes and checks it (:meth:`~klayout_tools.place_and_route_macro_views.
    MacroViews.run_corner_model`).
    Each entry is one ``macro_views.timing_models[]`` record::

        {"corner": ..., "lib": {"path", "content_hash"},
         "parasitics_source": ..., "liberty_check": {...}}

    Raises :class:`~klayout_tools.place_and_route.PlaceAndRouteError` on a
    failed session, or one that reported success without writing its model.
    A model that is written but fails its check is reported, not raised.
    """
    if not views.requested:
        return []
    lef_path = view_paths(views.output_dir, views.hdl_toplevel)["lef"]
    require_view(lef_path)

    def session(stem: str, corner: dict[str, str], model_line: str, label: str) -> None:
        lines = _script_lines(
            views,
            corner,
            checkpoint_in=checkpoint_in,
            macro_libs=extra_corner_liberties(corner, macros),
            clocks=clocks,
            spef_path=spef_path,
            io_spec=io_spec,
            library=library,
            model_line=model_line,
        )
        _run_session(
            views,
            stem,
            lines,
            label=label,
            threads=threads,
            engine_logs=engine_logs,
            repo_root=repo_root,
        )

    # An empty sweep can still need the clean run-corner session.
    step = (
        post_route_step("timing_models")
        if views.clean_run_corner or views.corners
        else nullcontext()
    )
    with step:
        if views.clean_run_corner:
            # `@` is percent-encoded in a corner's stem, so no corner takes this.
            session(
                f"{script_stem(views.hdl_toplevel)}_timing_@lib",
                run_corner,
                views.run_corner_model_line(),
                "route (timing model: pdk.corner)",
            )
        views.claim_corner_models()
        models: list[dict[str, Any]] = []
        for corner in views.corners:
            name = corner["name"]
            path = corner_lib_path(views.output_dir, views.hdl_toplevel, name)
            session(
                f"{script_stem(views.hdl_toplevel)}_timing_{quote(name, safe='')}",
                corner,
                views.corner_timing_model_line(name),
                f"route (timing model: {name})",
            )
            require_view(path)
            finalize_timing_model(path, lef_path, views.hdl_toplevel)
            models.append(
                {
                    "corner": name,
                    "lib": {"path": path, "content_hash": content_hash(path)},
                    "parasitics_source": (
                        PARASITICS_SPEF
                        if spef_path is not None
                        else PARASITICS_ESTIMATE
                    ),
                    "liberty_check": check_timing_model(path, lef_path),
                }
            )
    return models
