"""The wire-load request fields, and their evidence from one linked,
constraint-configured Verilog session."""

from __future__ import annotations

import re
from typing import Any

from .post_route_sta_errors import PostRouteStaError

#: Issue #1825: the ``constraints.wire_load_mode`` values OpenSTA/Liberty's
#: wire-load-model mechanism accepts (``set_wire_load_mode``) -- only
#: meaningful alongside ``constraints.wire_load_model`` in a ``verilog``-mode
#: request (see ``post_route_sta``'s docstring "From-scratch netlist input"
#: section).
_WIRE_LOAD_MODES = ("top", "enclosed", "segmented")

# The marker comes after the user's setters. A rejected model or mode stops the
# Tcl script before this point. Query the process doing the timing itself.
SESSION_MARKER_TCL = (
    "if {![catch {ord::openroad_version} klt_wire_build]} "
    '{puts "KLT_WIRE_LOAD_SESSION $klt_wire_build"}'
)

# OpenROAD 6cb3f2b704 embeds OpenSTA 509913b. Sdc starts with null model
# slots and an unknown mode. The delay calculator consults those slots, not
# LibertyLibrary::defaultWireload(). A different build needs its own evidence.
_VERIFIED_UNSET_BUILD = "26Q3-1510-g6cb3f2b704"


def corner_fields(
    stdout: str, model: str | None, mode: str | None, *, has_def: bool
) -> dict[str, dict[str, str | None]]:
    """Record the effective wire-load settings of a Verilog timing session."""
    if has_def:
        return {}
    marker = re.search(r"^KLT_WIRE_LOAD_SESSION ([^\s]+)[ \t]*$", stdout, re.MULTILINE)
    if marker is None:
        model = mode = None
    unset_source = (
        "none" if marker and marker[1] == _VERIFIED_UNSET_BUILD else "unknown"
    )
    return {
        "wire_load": {
            "model": model,
            "model_source": "request" if model is not None else unset_source,
            "mode": mode,
            "mode_source": "request" if mode is not None else unset_source,
        }
    }


def validate_estimate(
    constraints: dict[str, Any], has_verilog: bool
) -> tuple[str | None, str | None]:
    """Validate ``constraints.wire_load_model``/``.wire_load_mode`` (issue
    #1825), returning ``(wire_load_model, wire_load_mode)`` -- both ``None``
    unless ``has_verilog`` (a ``def``-mode request's parasitics never come
    from a liberty wire-load model, so both fields are rejected outright
    rather than silently ignored there).

    ``constraints`` is already known to be a JSON object by the time this is
    called -- ``post_route_sta``'s ``_validate_constraints`` (always called
    first) raises otherwise.
    """
    wire_load_model = constraints.get("wire_load_model")
    wire_load_mode = constraints.get("wire_load_mode")
    if not has_verilog:
        if wire_load_model is not None or wire_load_mode is not None:
            raise PostRouteStaError(
                "constraints.wire_load_model/wire_load_mode are only valid "
                "when request.verilog is given -- a def-mode run's "
                "parasitics come from real (or caller-supplied spef) "
                "geometry, never a liberty wire-load model"
            )
        return None, None

    if wire_load_model is not None and (
        not isinstance(wire_load_model, str) or not wire_load_model
    ):
        raise PostRouteStaError(
            "constraints.wire_load_model must be a non-empty string when given"
        )
    if wire_load_mode is not None and wire_load_mode not in _WIRE_LOAD_MODES:
        raise PostRouteStaError(
            "constraints.wire_load_mode must be one of: " + ", ".join(_WIRE_LOAD_MODES)
        )
    if wire_load_mode is not None and wire_load_model is None:
        raise PostRouteStaError(
            "constraints.wire_load_mode requires constraints.wire_load_model"
        )
    return wire_load_model, wire_load_mode
