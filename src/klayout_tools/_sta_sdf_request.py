"""``klt sta``'s SDF export, split out of ``post_route_sta`` (under the
per-file size ratchet): the request fields ``sdf`` (issue #2886),
``sdf_time_unit`` (issue #8332, :mod:`.sdf_time_unit`) and
``sdf_preset_clear_arcs`` (issue #12089, :mod:`.sdf_export`), and the response
record of one written file."""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

from . import sdf_date, sdf_time_unit
from ._provenance import sha256_file
from .post_route_sta_errors import PostRouteStaError
from .sdf_export import SdfExportOptions, validate_options


def validate_sdf_request(
    request: dict[str, Any], *, has_verilog: bool, has_spef: bool, has_spef_map: bool
) -> tuple[bool, SdfExportOptions]:
    """``(write_sdf, options)`` from ``request.sdf``, ``request.sdf_time_unit``
    and ``request.sdf_preset_clear_arcs``. Both options need ``sdf: true``.
    The unit is one of ``1ps``/``1ns``/``1us``; omitted, the SDF stays in the
    Liberty unit."""
    write_sdf = _validate_sdf(
        request.get("sdf"),
        has_verilog=has_verilog,
        has_spef=has_spef,
        has_spef_map=has_spef_map,
    )
    options = validate_options(request, "request.sdf", write_sdf, PostRouteStaError)
    return write_sdf, options


def sdf_record(
    sdf_path: str,
    unit: str | None,
    *,
    envelope_of: Callable[[str], dict[str, Any]],
    diagnostic: Callable[[], str],
) -> dict[str, Any]:
    """The ``sdf`` response record (issue #2886) for one corner session's
    ``write_sdf`` output: ``{path, scope, content_hash}``, the ``content_hash``
    being the ``sha256:``-prefixed digest of the delivered bytes. The file is
    delivered with the fixed header ``DATE`` of :mod:`.sdf_date` (issue
    #12499), so the digest does not carry the time of the run. With
    ``request.sdf_time_unit`` (issue #8332) the file is also rewritten into
    that unit and ``time_unit``/``converted_from`` are added.

    A missing or empty file is a :class:`PostRouteStaError`, carrying the
    engine's ``diagnostic()`` -- a reported path a downstream simulator cannot
    open degrades there to a *silent* zero-delay run (see
    docs/cli/place-and-route.md "SDF export")."""
    try:
        size = os.path.getsize(sdf_path)
    except OSError:
        size = None
    if not size:
        raise PostRouteStaError(
            f"write_sdf produced {'no' if size is None else 'an empty'} file "
            f"'{os.path.basename(sdf_path)}': {diagnostic()}"
        )
    sdf_date.deliver(sdf_path, "request.sdf", PostRouteStaError)
    units = (
        {}
        if unit is None
        else sdf_time_unit.deliver(sdf_path, unit, "request.sdf", PostRouteStaError)
    )
    envelope = envelope_of(sdf_path)
    return {**envelope, "content_hash": f"sha256:{sha256_file(sdf_path)}", **units}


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
