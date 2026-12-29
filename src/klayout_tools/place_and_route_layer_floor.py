"""The ``klt place-and-route`` warning for a signal routing range that goes below
the platform's minimum signal layer (issue #10008)."""

from __future__ import annotations

from typing import Any

from . import _warn
from .place_and_route_asap7 import RVT_LIBRARIES, RVT_LIBRARY_DEFAULTS
from .place_and_route_base import format_warning_line
from .place_and_route_layers import (
    _ROUTING_LAYER_RANGE,
    _ROUTING_LAYER_STACK,
    _signal_routing_layers,
)


def layer_floor_warnings(
    cell_library: str, library: dict[str, Any] | None
) -> list[str]:
    """The zero-or-one-element ``warnings[]`` slice for a signal range that
    includes a layer below the platform's minimum signal layer (issue #10008).

    The minimum is the low end of the platform's default range
    (:data:`_ROUTING_LAYER_RANGE`, or the ASAP7 request default).

    A warning, never a refusal, and it does not say the layer is ignored:
    OpenROAD ``26Q3-1278`` and ``26Q3-2056`` both honor ``li1-met5`` on
    sky130hd (``Min routing layer: li1``, nonzero ``li1`` resources and wire).
    An unknown library, or a range :func:`_signal_routing_layers` cannot
    expand, yields ``[]``.
    """
    layers = _signal_routing_layers(cell_library, library)
    if cell_library in RVT_LIBRARIES:
        asap7: Any = RVT_LIBRARY_DEFAULTS["route_layers"]
        minimum, top = asap7["low"], asap7["high"]
    else:
        minimum, _, top = _ROUTING_LAYER_RANGE.get(cell_library, "").partition("-")
    if layers is None or not minimum:
        return []
    stack = _ROUTING_LAYER_STACK[cell_library]
    floor = stack.index(minimum)
    below = [layer for layer in layers if stack.index(layer) < floor]
    if not below:
        return []
    high = layers[-1] if layers[-1] not in below else top
    return [
        "signal routing below the platform minimum (issue #10008): effective "
        f"range {layers[0]}-{layers[-1]} for cell_library '{cell_library}' "
        f"includes {', '.join(below)}, below the platform minimum {minimum}. "
        f"The router may draw signal wires on {', '.join(below)}, which the "
        "platform's default range leaves to cell pins and pin access. To keep "
        f"signals on {minimum} and above, set request.library.route_layers "
        f'{{"low": "{minimum}", "high": "{high}"}}'
    ]


def preflight_layer_floor(
    cell_library: str, library: dict[str, Any] | None, corner: str | None = None
) -> list[str]:
    """:func:`layer_floor_warnings`, also written to stderr so the diagnosis
    precedes the first stage. Not limited to ``target_stage: "route"``: the
    range already decides which ``io`` layers are legal at floorplan."""
    warnings = layer_floor_warnings(cell_library, library)
    for warning in warnings:
        _warn.warn(format_warning_line(warning, corner))
    return warnings
