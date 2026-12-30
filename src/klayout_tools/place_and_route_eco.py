"""``klt place-and-route --eco``: apply a caller-listed edit set to a routed
design incrementally (issue #11364).

The entry point opens a routed ODB (or a DEF with its route-guide file),
measures the unedited design, applies the edits inside one
``global_route -start_incremental``/``-end_incremental`` session, legalizes,
reroutes in detail, refills the rows and writes ``<top>_eco.odb``,
``<top>_eco.def`` and the as-built ``<top>_eco.v`` -- never touching the
inputs. No floorplan, global placement, CTS or from-scratch global route
runs; the response reports what moved, what was rerouted, the
max-transition / max-capacitance violators before and after, each named
with the parasitics it was measured against, and the antenna-violating nets
before and after (no antenna repair runs). See
``docs/cli/place-and-route.md``, "Incremental post-route repair (``--eco``)".
"""

from __future__ import annotations

import contextlib
import os
from typing import Any

from . import output_lock
from . import place_and_route_warnings as _pnr_warnings
from ._digest import content_hash, content_hash_required
from ._openroad_engine import OpenRoadResult, container_runtime_hint, run_openroad
from ._openroad_io import format_engine_error, write_script
from ._openroad_mount_hint import mount_namespace_hint
from ._provenance import INPUT_ROLE_LAYOUT, build_provenance
from .env_provenance_repo import checkout_roots, repo_relative_path
from .macros import missing_lef_master_hint
from .place_and_route import _resolve_lef, _stage_root
from .place_and_route_antenna import antenna_report_path
from .place_and_route_base import PlaceAndRouteError
from .place_and_route_completeness import parse_routing_completeness
from .place_and_route_eco_edits import EcoRequest, load_eco_request
from .place_and_route_eco_report import (
    guide_changes,
    guide_coverage,
    parse_antenna_checks,
    parse_applied_edits,
    parse_grid,
    parse_measurement,
    parse_placement,
    parse_routing,
    session_complete,
)
from .place_and_route_eco_request import (
    EcoRequestFields,
    build_session,
    load_eco_flow_request,
    resolve_fields,
    resolve_liberty,
)
from .place_and_route_eco_script import (
    ESTIMATE_BASIS,
    SPEF_BASIS,
    EcoSession,
    after_script_lines,
    repair_script_lines,
)
from .place_and_route_portable import portable_response
from .place_and_route_reports import count_route_drc_violations
from .place_and_route_stage_output import (
    _PLACEMENT_NONCONVERGENCE_RE,
    _check_request_errors,
)
from .place_and_route_wire_rc import eco_wire_rc_fields

SCHEMA_VERSION = 1

_REPAIR = "eco repair"
_AFTER = "eco after-measure"


def run_eco(
    request_path: str,
    eco_path: str,
    *,
    pdk_variant: str | None = None,
    pdk_root: str | None = None,
) -> dict[str, Any]:
    """Repair the routed database the ECO document at ``eco_path`` names,
    with the request at ``request_path`` resolving the PDK views and the
    constraints. Returns the JSON response (``docs/cli/place-and-route.md``);
    raises :class:`PlaceAndRouteError` for a bad document, an edit that names
    nothing in the design, a legalizer or router failure, or an engine error."""
    request = load_eco_flow_request(request_path)
    eco = load_eco_request(eco_path)
    request_dir = os.path.dirname(os.path.abspath(request_path))
    repo_root, out_root = checkout_roots(request_dir)
    fields = resolve_fields(
        request, request_dir, pdk_variant=pdk_variant, pdk_root=pdk_root
    )
    liberty_path, corner, pdk_info = resolve_liberty(
        fields, pdk_variant=pdk_variant, pdk_root=pdk_root
    )
    tech_lef, cell_lef = _resolve_lef(
        fields.cell_library, pdk_info, fields.interconnect_corner
    )
    inputs = _input_hashes(eco)

    stage_root = _stage_root(request_dir, request)
    try:
        os.makedirs(stage_root, exist_ok=True)
    except OSError as exc:
        raise PlaceAndRouteError(
            f"could not create output directory '{stage_root}': {exc}"
        ) from exc
    with contextlib.ExitStack() as ownership:
        ownership.enter_context(output_lock.hold_output_dir(stage_root))
        session = build_session(
            eco,
            fields,
            liberty_path=liberty_path,
            corner=corner,
            pdk_info=pdk_info,
            tech_lef=tech_lef,
            cell_lef=cell_lef,
            output_dir=stage_root,
        )
        _refuse_output_collisions(session, eco)
        response = _run_sessions(session, eco, fields, pdk_info, out_root)
    _verify_inputs_unchanged(inputs)
    response["eco"]["input"] = _input_block(eco, inputs)
    response["provenance"] = build_provenance(
        deck_name=f"{fields.cell_library}__{corner}",
        deck_path=liberty_path,
        deck_path_envelope=repo_relative_path(liberty_path, repo_root=repo_root),
        pdk=pdk_info,
        input_path=eco.input_path,
        input_role=INPUT_ROLE_LAYOUT,
    )
    if fields.portable_paths:
        return portable_response(
            response,
            request_dir=request_dir,
            pdk_root=pdk_info["root"],
            output_dir=stage_root,
        )
    return response


def _input_hashes(eco: EcoRequest) -> dict[str, str]:
    hashes = {eco.input_path: content_hash_required(eco.input_path)}
    for path in (eco.guides_path, eco.spef_path):
        if path is not None:
            hashes[path] = content_hash_required(path)
    return hashes


def _input_block(eco: EcoRequest, hashes: dict[str, str]) -> dict[str, Any]:
    return {
        "kind": "odb" if eco.odb_path is not None else "def",
        "path": eco.input_path,
        "content_hash": hashes[eco.input_path],
        "guides_path": eco.guides_path,
        "guides_content_hash": hashes.get(eco.guides_path or ""),
        "spef_path": eco.spef_path,
        "spef_content_hash": hashes.get(eco.spef_path or ""),
    }


def _verify_inputs_unchanged(hashes: dict[str, str]) -> None:
    for path, before in hashes.items():
        if content_hash_required(path) != before:
            raise PlaceAndRouteError(
                f"eco input changed while it was being repaired: {path}"
            )


def _refuse_output_collisions(session: EcoSession, eco: EcoRequest) -> None:
    """The repaired artifacts take distinct ``_eco`` names; a second-round
    repair of a previous round's output would otherwise overwrite its own
    input."""
    inputs = {eco.input_path, eco.guides_path, eco.spef_path} - {None}
    outputs = {
        session.odb_path,
        session.def_path,
        session.verilog_path,
        session.guides_before_path,
        session.guides_after_path,
        *(
            antenna_report_path(session.output_dir, stem)
            for stem in session.antenna_stems
        ),
    }
    for output in sorted(outputs & inputs):
        raise PlaceAndRouteError(
            f"--eco would overwrite its own input '{output}': the repaired "
            "artifacts take the input's stem, so repair a copy or point "
            "outputs.dir elsewhere"
        )


def _run_sessions(
    session: EcoSession,
    eco: EcoRequest,
    fields: EcoRequestFields,
    pdk_info: dict[str, Any],
    out_root: Any,
) -> dict[str, Any]:
    engine_logs: list[dict[str, Any]] = []
    scripts = {
        _REPAIR: (session.path(".tcl"), repair_script_lines(session)),
        _AFTER: (session.path("_after.tcl"), after_script_lines(session)),
    }
    for label, (path, lines) in scripts.items():
        write_script(path, lines, label=label, error_cls=PlaceAndRouteError)
    invoke = dict(
        error_cls=PlaceAndRouteError,
        engine_logs=engine_logs,
        threads=fields.threads,
        timeout_s=fields.timeout_s,
        repo_root=out_root,
    )
    repaired = run_openroad(
        scripts[_REPAIR][0], session.path("_metrics.json"), **invoke
    )
    _check_session(repaired, _REPAIR, pdk_info, fields.macros)
    report = _parse_repair(repaired.stdout or "", session, eco)
    after = run_openroad(
        scripts[_AFTER][0], session.path("_after_metrics.json"), **invoke
    )
    _check_session(after, _AFTER, pdk_info, fields.macros)
    report["electrical_checks"]["after"] = parse_measurement(
        after.stdout or "", "AFTER_EST", ESTIMATE_BASIS
    )
    report["antenna_checks"] = parse_antenna_checks(
        session.output_dir,
        session.antenna_stems,
        repaired.stdout or "",
        after.stdout or "",
    )
    engine_version, warnings = _pnr_warnings.resolve_engine_version(
        engine_logs, session.output_dir
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "engine": "openroad",
        "engine_version": engine_version,
        "hdl_toplevel": session.hdl_toplevel,
        "corner": fields.corner,
        "status": _status(report),
        "odb_path": session.odb_path,
        "odb_content_hash": content_hash(session.odb_path),
        "def_path": session.def_path,
        "def_content_hash": content_hash(session.def_path),
        "verilog_path": session.verilog_path,
        "eco": report,
        **eco_wire_rc_fields(fields.library),
        "engine_logs": engine_logs,
        "warnings": [*warnings, *_report_warnings(report)],
    }


def _check_session(
    completed: OpenRoadResult,
    label: str,
    pdk_info: dict[str, Any],
    macros: list[dict[str, Any]],
) -> None:
    """Turn a failed session into the request error or engine diagnosis it
    is -- an edit naming nothing, a non-converging legalizer, a router
    refusal -- never a report."""
    _check_request_errors(completed)
    for stream in (completed.stdout, completed.stderr):
        if match := _PLACEMENT_NONCONVERGENCE_RE.search(stream or ""):
            raise PlaceAndRouteError(
                f"openroad {label} failed: {match[0]}",
                details={"placement": {"remaining_violation_count": int(match[1])}},
            )
    if completed.returncode == 0 and session_complete(completed.stdout or ""):
        return
    streams = f"{completed.stdout or ''}\n{completed.stderr or ''}"
    message = format_engine_error(
        completed,
        context=label,
        hints=(
            mount_namespace_hint(completed, pdk_info),
            container_runtime_hint(completed),
            missing_lef_master_hint(streams, macros=macros),
        ),
    )
    if completed.returncode == 0:
        message = f"openroad {label} exited before writing its last line"
    raise PlaceAndRouteError(message)


def _routing_block(stdout: str, session: EcoSession) -> dict[str, Any]:
    completeness = parse_routing_completeness(stdout) or {}
    return {
        **parse_routing(stdout),
        "route_drc_violation_count": count_route_drc_violations(
            session.drc_report_path
        ),
        "unrouted_net_count": completeness.get("unrouted_net_count"),
        "signal_net_count": completeness.get("signal_net_count"),
        "drc_report_path": session.drc_report_path,
        "guides_before_path": session.guides_before_path,
        "guides_path": session.guides_after_path,
    }


def _before_checks(stdout: str, eco: EcoRequest) -> dict[str, Any]:
    before = {ESTIMATE_BASIS: parse_measurement(stdout, "BEFORE_EST", ESTIMATE_BASIS)}
    if eco.spef_path is not None:
        before[SPEF_BASIS] = parse_measurement(stdout, "BEFORE_SPEF", SPEF_BASIS)
    return before


def _parse_repair(stdout: str, session: EcoSession, eco: EcoRequest) -> dict[str, Any]:
    grid_x, grid_y, dbu = parse_grid(stdout)
    applied = parse_applied_edits(stdout, eco.targeted_nets(), dbu)
    return {
        "edits": {
            "requested_count": len(eco.edits),
            "resize_count": sum(1 for edit in eco.edits if edit.op == "resize"),
            "buffer_count": sum(1 for edit in eco.edits if edit.op == "insert_buffer"),
            **applied,
        },
        "placement": parse_placement(stdout, dbu),
        "electrical_checks": {
            "before": _before_checks(stdout, eco),
            "after": None,
            "after_parasitic_basis": ESTIMATE_BASIS,
            "input_spef_times_the_edited_design": False,
        },
        "guide_changes": _guide_changes(session, grid_x, grid_y, applied),
        "routing": _routing_block(stdout, session),
    }


def _guide_changes(
    session: EcoSession, grid_x: list[int], grid_y: list[int], applied: dict[str, Any]
) -> dict[str, Any]:
    if not grid_x or not grid_y:
        return {
            "basis": "gcell_coverage",
            "reason": "the session reported no GCell grid",
        }
    try:
        layer_ids: dict[str, int] = {}
        before = guide_coverage(session.guides_before_path, grid_x, grid_y, layer_ids)
        after = guide_coverage(session.guides_after_path, grid_x, grid_y, layer_ids)
    except OSError as exc:
        return {"basis": "gcell_coverage", "reason": f"guide file unreadable: {exc}"}
    return guide_changes(before, after, frozenset(applied["targeted_nets"]))


def _status(report: dict[str, Any]) -> str:
    routing = report["routing"]
    clean = (
        routing["route_drc_violation_count"] == 0
        and routing["unrouted_net_count"] == 0
        and routing["design_is_routed"] is True
    )
    return "ok" if clean else "failed"


def _report_warnings(report: dict[str, Any]) -> list[str]:
    routing = report["routing"]
    placement = report["placement"]
    guides = report["guide_changes"]
    warnings = []
    if routing["route_drc_violation_count"] != 0:
        count = routing["route_drc_violation_count"]
        warnings.append(
            f"detailed route left {count} DRC violation(s) "
            f"({routing['drc_report_path']})"
        )
    if routing["unrouted_net_count"] != 0:
        warnings.append(
            f"detailed route left {routing['unrouted_net_count']} unrouted net(s)"
        )
    if routing["design_is_routed"] is not True:
        warnings.append("the engine does not report the repaired design as routed")
    if placement["moved_instance_count"]:
        count = placement["moved_instance_count"]
        warnings.append(
            f"legalization moved {count} unedited, non-filler instance(s): "
            + ", ".join(m["instance"] for m in placement["moved_instances"][:5])
        )
    if guides.get("untargeted_changed_net_count"):
        count = guides["untargeted_changed_net_count"]
        warnings.append(f"{count} net(s) outside the edit set changed route guides")
    return [*warnings, *_antenna_warnings(report["antenna_checks"])]


def _antenna_warnings(checks: dict[str, Any]) -> list[str]:
    """Antenna violations never change ``status``, as on the route stage, so
    a nonzero or unmeasured count of the repaired design is a warning. Net
    names stay out of the text: ``portable_paths`` rewrites messages."""
    after = checks["after"]
    count = after["antenna_violation_count"]
    if count is None:
        return [
            "the repaired design's antenna state was not measured (see engine_logs)"
        ]
    if count == 0:
        return []
    message = f"check_antennas reports {count} violating net(s) on the repaired design"
    if checks["new_violating_nets"] is not None:
        message += (
            f" ({len(checks['new_violating_nets'])} new, "
            f"{len(checks['persisting_violating_nets'])} already violating "
            "on the input)"
        )
    message += "; --eco does not repair antennas"
    if after["antenna_report_path"] is not None:
        message += f" (see {after['antenna_report_path']})"
    return [message]
