"""``klt sta``'s SDF export request fields, split out of ``post_route_sta``
(under the per-file size ratchet): ``sdf`` (issue #2886) and its optional
``sdf_time_unit`` (issue #8332, :mod:`.sdf_time_unit`)."""

from __future__ import annotations

from typing import Any

from .post_route_sta_errors import PostRouteStaError
from .sdf_time_unit import validate_unit


def validate_sdf_request(
    request: dict[str, Any], *, has_verilog: bool, has_spef: bool, has_spef_map: bool
) -> tuple[bool, str | None]:
    """``(write_sdf, sdf_time_unit)`` from ``request.sdf`` and
    ``request.sdf_time_unit``. The unit is one of ``1ps``/``1ns``/``1us``
    and needs ``sdf: true``; omitted, the SDF stays in the Liberty unit."""
    write_sdf = _validate_sdf(
        request.get("sdf"),
        has_verilog=has_verilog,
        has_spef=has_spef,
        has_spef_map=has_spef_map,
    )
    unit = validate_unit(
        request.get("sdf_time_unit"), "request.sdf", write_sdf, PostRouteStaError
    )
    return write_sdf, unit


def _validate_sdf(
    value: Any, *, has_verilog: bool, has_spef: bool, has_spef_map: bool = False
) -> bool:
    """Validate the optional top-level ``request.sdf`` boolean (issue
    #2886), returning ``False`` when omitted or ``null``.

    ``true`` writes one post-route SDF per analyzed corner. Rejected (exit
    1) rather than silently ignored when:

    - the value is not a JSON boolean;
    - the request is ``verilog`` mode -- a linked netlist has no routed
      geometry for the SDF's interconnect delays to reflect;
    - the request has no ``spef`` -- mirroring ``klt place-and-route``'s
      ``post_route_sdf`` requiring ``post_route_spef``: an SDF written
      without real parasitics would carry no routed interconnect delay
      while looking exactly like a post-route measurement to every
      simulation that annotates it;
    - the ``spef`` is the map form (issue #3228) -- one SDF per liberty
      corner would be ambiguous across the interconnect axis.
    """
    if value is None:
        return False
    if not isinstance(value, bool):
        raise PostRouteStaError(
            "request.sdf must be a boolean (true writes one post-route SDF "
            "per corner; omit or false writes none)"
        )
    if not value:
        return False
    if has_verilog:
        raise PostRouteStaError(
            "request.sdf is only valid in def mode -- a verilog-mode request "
            "links a netlist with no routed geometry for an SDF to reflect"
        )
    if has_spef_map:
        raise PostRouteStaError(
            "request.sdf is not supported together with the map form of "
            "request.spef -- an SDF is written per liberty corner, which "
            "is ambiguous across the min/nom/max interconnect axis; give "
            "a single spef path"
        )
    if not has_spef:
        raise PostRouteStaError(
            "request.sdf requires request.spef -- an SDF written without the "
            "routed parasitics would not be a post-route delay file"
        )
    return True
