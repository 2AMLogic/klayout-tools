"""Coupled multi-device topology sizing for ``klt size`` (issue #768).

Owns request parsing, Phase A per-role curve characterization, and Phase B
orchestration. Sibling modules inside ``groups.size`` (issue #8659) own the
joint solver + SPICE deck/log helpers (:mod:`klayout_tools.size_topology_solve`)
and per-instance/error reporting (:mod:`klayout_tools.size_topology_report`);
the ngspice sweep leaf lives in :mod:`klayout_tools.size_sweep` (#8283) and the
request/response envelope in :mod:`klayout_tools.size`. Method overview and
request/response shape: ``docs/cli/size.md``.
"""

from __future__ import annotations

import os
from typing import Any

from . import env_provenance
from ._jsonnum import is_int, is_number
from ._provenance import build_provenance
from .size import (
    _TOPOLOGY_ROLE_KIND,
    DEFAULT_MAX_JOINT_ITERATIONS,
    DEFAULT_TIMEOUT_S,
    MIN_JOINT_ITERATIONS,
    SCHEMA_VERSION,
    SUPPORTED_TOPOLOGIES,
    TOPOLOGY_ROLES,
    SizeError,
    _corner_label,
    _corner_public,
    _parse_corner,
    _parse_device,
    _parse_sweep_settings,
    _require_positive_number,
    _resolve_size_models,
    _size_work_dir,
)
from .size_sweep import _log_space, _run_sweep, _valid_curve_points
from .size_topology_report import (
    _build_topology_device_results,
    _measured_bias,
    _topology_error_payload,
    _topology_method,
)
from .size_topology_solve import (
    _INSTANCE_MARKER_RE,
    _INSTANCE_TO_ROLE,
    _ROLE_CONTROL_INSTANCE,
    TOPOLOGY_INSTANCES,
    _invert_curve,
    _parse_topology_log,
    _run_joint_solve,
    _write_topology_deck,
)

__all__ = [
    "TOPOLOGY_INSTANCES",
    "_INSTANCE_MARKER_RE",
    "_INSTANCE_TO_ROLE",
    "_ROLE_CONTROL_INSTANCE",
    "_invert_curve",
    "_parse_topology_log",
    "_run_topology_size",
    "_write_topology_deck",
]


def _parse_topology_name(request: dict[str, Any]) -> str:
    topology = request.get("topology")
    if topology not in SUPPORTED_TOPOLOGIES:
        raise SizeError(
            f"unsupported topology '{topology}' (supported: "
            f"{', '.join(SUPPORTED_TOPOLOGIES)})"
        )
    if "corners" in request:
        raise SizeError(
            "topology mode ('request.topology') does not yet support a "
            "declared corner set ('request.corners') -- size at a single "
            "corner and re-verify with klt sim across corners; see "
            "docs/cli/size.md's 'Known limitations'"
        )
    return str(topology)


def _parse_topology_devices(devices: Any, topology: str) -> dict[str, dict[str, Any]]:
    """Parse ``request.devices`` for a coupled topology: one
    :func:`_parse_device`-shaped entry per role in :data:`TOPOLOGY_ROLES`,
    each required to declare the ``device.kind`` :data:`_TOPOLOGY_ROLE_KIND`
    fixes for the shipped topology orientation.
    """
    if not isinstance(devices, dict):
        raise SizeError("request.devices must be a JSON object")

    parsed: dict[str, dict[str, Any]] = {}
    for role in TOPOLOGY_ROLES:
        role_device = devices.get(role)
        if role_device is None:
            raise SizeError(
                f"request.devices.{role} is required for topology '{topology}'"
            )
        parsed_device = _parse_device(role_device)
        expected_kind = _TOPOLOGY_ROLE_KIND[role]
        if parsed_device["kind"] != expected_kind:
            raise SizeError(
                f"request.devices.{role}.kind must be '{expected_kind}' for "
                f"topology '{topology}' (got {parsed_device['kind']!r}) -- this "
                "MVP only supports the NMOS-input-pair/PMOS-mirror-load/"
                "NMOS-tail orientation (see docs/cli/size.md's 'Known "
                "limitations')"
            )
        parsed[role] = parsed_device
    return parsed


def _parse_topology_budget(budget: Any) -> dict[str, Any]:
    """Parse ``request.budget``: the shared tail-current budget and the
    tail mirror ratio, the two coupled degrees of freedom a
    ``diff_pair_mirror_tail`` request declares instead of a per-device
    current (see ``docs/cli/size.md``'s "Coupled multi-device topology
    sizing" section).

    ``tail_mirror_ratio`` is the tail device's multiplier relative to the
    diode-connected bias replica: the deck injects ``tail_current_a /
    tail_mirror_ratio`` into the replica and lets the mirror multiply it
    back up, so a ratio of ``4`` costs a quarter of the reference current
    for the same tail current. Defaults to ``1`` (the 1:1 replica this
    repo's own 5T OTA canary uses).
    """
    if not isinstance(budget, dict):
        raise SizeError("request.budget must be a JSON object")
    tail_current_a = _require_positive_number(
        budget.get("tail_current_a"), "request.budget.tail_current_a"
    )
    tail_mirror_ratio = budget.get("tail_mirror_ratio", 1)
    tail_mirror_ratio = _require_positive_number(
        tail_mirror_ratio, "request.budget.tail_mirror_ratio"
    )
    return {
        "tail_current_a": tail_current_a,
        "tail_mirror_ratio": tail_mirror_ratio,
        "reference_current_a": tail_current_a / tail_mirror_ratio,
        "branch_current_a": tail_current_a / 2.0,
    }


def _parse_topology_targets(target: Any, topology: str) -> dict[str, dict[str, Any]]:
    """Parse ``request.target`` for a coupled topology: one
    ``{"gm_id": number}`` entry per role -- unlike single-device mode's
    ``target.id_a``, current is never declared per role here; it is derived
    from ``request.budget`` (see :func:`_parse_topology_budget`), since the
    whole point of coupled sizing is that a role's current is not an
    independent choice.
    """
    if not isinstance(target, dict):
        raise SizeError("request.target must be a JSON object")
    parsed: dict[str, dict[str, Any]] = {}
    for role in TOPOLOGY_ROLES:
        role_target = target.get(role)
        if not isinstance(role_target, dict):
            raise SizeError(
                f"request.target.{role} is required for topology '{topology}'"
            )
        gm_id = _require_positive_number(
            role_target.get("gm_id"), f"request.target.{role}.gm_id"
        )
        parsed[role] = {"gm_id": gm_id}
    return parsed


def _parse_topology_bias(bias: Any) -> dict[str, Any]:
    """Parse the optional ``request.bias`` block controlling the assembled
    topology's input common-mode voltage (defaults to ``Vdd/2`` -- a typical
    mid-supply operating point for a differential pair's gates)."""
    if bias is None:
        return {"vcm_v": None}
    if not isinstance(bias, dict):
        raise SizeError("request.bias must be a JSON object")
    vcm_v = bias.get("vcm_v")
    if vcm_v is not None and not is_number(vcm_v):
        raise SizeError("request.bias.vcm_v must be a number")
    return {"vcm_v": None if vcm_v is None else float(vcm_v)}


def _parse_max_joint_iterations(options: dict[str, Any]) -> int:
    value = options.get("max_joint_iterations", DEFAULT_MAX_JOINT_ITERATIONS)
    if not is_int(value) or value < MIN_JOINT_ITERATIONS:
        raise SizeError(
            "request.options.max_joint_iterations must be an integer >= "
            f"{MIN_JOINT_ITERATIONS}"
        )
    return value


def _topology_nominal_currents(budget: dict[str, Any]) -> dict[str, float]:
    """Each role's nominal current from the shared budget -- the starting
    point for the characterization sweep, not a constraint on the solve
    (the joint solve reads back whatever current the assembled circuit
    actually settles at, see :func:`_run_joint_solve`)."""
    return {
        "tail": budget["tail_current_a"],
        "input_pair": budget["branch_current_a"],
        "mirror": budget["branch_current_a"],
    }


def _characterize_topology_roles(
    *,
    devices: dict[str, dict[str, Any]],
    corner: dict[str, Any],
    budget: dict[str, Any],
    targets: dict[str, dict[str, Any]],
    models_lib: str,
    sweep_points: int,
    work_dir: str,
    timeout_s: float,
    keep_artifacts: bool,
    environment: dict[str, Any],
) -> tuple[dict[str, list[dict[str, Any]]] | None, str | None]:
    """Phase A: characterize each role's own ``gm/Id(W)`` curve via one
    diode-connected width sweep at its nominal current.

    These curves are what the joint solve inverts to turn a measured
    in-circuit ``gm/Id`` error into a width correction without paying an
    extra ngspice invocation per correction step. Returns
    ``(curves, None)`` when every role yields at least two usable points,
    or ``(None, reason)`` on the first role whose sweep fails.
    """
    nominal_currents = _topology_nominal_currents(budget)
    curves: dict[str, list[dict[str, Any]]] = {}
    for role in TOPOLOGY_ROLES:
        device = devices[role]
        w_grid = _log_space(device["w_min_um"], device["w_max_um"], sweep_points)
        points, version, log, diagnostic = _run_sweep(
            device=device,
            corner=corner,
            target={
                "id_a": nominal_currents[role],
                "gm_id": targets[role]["gm_id"],
            },
            models_lib=models_lib,
            w_values=w_grid,
            work_dir=work_dir,
            deck_name=f"{role}_sweep.cir",
            log_name=f"{role}_sweep.log",
            timeout_s=timeout_s,
        )
        if version is not None:
            environment["engine_version"] = version
        valid = _valid_curve_points(points)
        if len(valid) < 2:
            reason = (
                f"the '{role}' role's characterization sweep did not "
                "return usable operating-point data for at least 2 of "
                "the swept widths"
                + (f": {diagnostic}" if diagnostic else "")
                + (f" (see sweep log: {log})" if keep_artifacts else "")
            )
            return None, reason
        curves[role] = sorted(valid, key=lambda p: p["w_um"])
    return curves, None


def _run_topology_size(
    request: dict[str, Any],
    request_dir: str,
    *,
    repo_root: str | None,
    artifacts_dir: str | None,
    timeout_s: float | None,
) -> dict[str, Any]:
    """Solve a coupled ``diff_pair_mirror_tail`` topology's three widths
    jointly, against the *assembled* circuit in ngspice -- see
    ``docs/cli/size.md`` for the method overview and full request/response
    schema.
    """
    topology = _parse_topology_name(request)
    devices = _parse_topology_devices(request.get("devices"), topology)
    corner = _parse_corner(request.get("corner") or {})
    corner["corner_id"] = _corner_label(corner["process"], corner["temperature_c"])
    budget = _parse_topology_budget(request.get("budget"))
    targets = _parse_topology_targets(request.get("target"), topology)
    bias = _parse_topology_bias(request.get("bias"))

    models_lib, provenance_pdk = _resolve_size_models(request, request_dir)
    gm_id_rel_tol, sweep_points = _parse_sweep_settings(request)

    options = request.get("options") or {}
    max_joint_iterations = _parse_max_joint_iterations(options)
    raw_timeout = timeout_s if timeout_s is not None else options.get("timeout_s")
    resolved_timeout_s = _require_positive_number(
        DEFAULT_TIMEOUT_S if raw_timeout is None else raw_timeout,
        "request.options.timeout_s",
    )

    keep_artifacts = bool(options.get("keep_artifacts", False))
    if artifacts_dir is None:
        artifacts_dir = os.path.join(request_dir, ".klt", "size")

    with _size_work_dir(keep_artifacts, artifacts_dir) as work_dir:
        vcm_v = bias["vcm_v"]
        resolved_vcm_v = vcm_v if vcm_v is not None else corner["vdd_v"] / 2
        bias_echo = {"vcm_v": resolved_vcm_v, "vout_v": None, "vtail_v": None}

        provenance = build_provenance(
            deck_name=os.path.basename(models_lib),
            deck_path=models_lib,
            pdk=provenance_pdk,
        )
        environment: dict[str, Any] = {
            "engine": "ngspice",
            "engine_version": None,
            # Issue #1274 -- see `run_size`'s own `environment` block.
            "models_lib": env_provenance.repo_relative_path(
                models_lib, repo_root=repo_root
            ),
        }

        def _finish(payload: dict[str, Any]) -> dict[str, Any]:
            if keep_artifacts:
                payload["environment"]["artifacts_dir"] = work_dir
            return payload

        curves, sweep_error = _characterize_topology_roles(
            devices=devices,
            corner=corner,
            budget=budget,
            targets=targets,
            models_lib=models_lib,
            sweep_points=sweep_points,
            work_dir=work_dir,
            timeout_s=resolved_timeout_s,
            keep_artifacts=keep_artifacts,
            environment=environment,
        )
        if curves is None:
            return _finish(
                _topology_error_payload(
                    topology=topology,
                    corner=corner,
                    budget=budget,
                    bias=bias_echo,
                    targets=targets,
                    devices=devices,
                    gm_id_rel_tol=gm_id_rel_tol,
                    environment=environment,
                    provenance=provenance,
                    reason=sweep_error or "characterization sweep failed",
                )
            )

        widths_um: dict[str, float] = {}
        feasible: dict[str, bool] = {}
        feasibility_notes: dict[str, str] = {}
        for role in TOPOLOGY_ROLES:
            w_um, role_feasible, note = _invert_curve(
                curves[role], targets[role]["gm_id"]
            )
            widths_um[role] = w_um
            feasible[role] = role_feasible
            feasibility_notes[role] = note

        solve = _run_joint_solve(
            devices=devices,
            curves=curves,
            widths_um=widths_um,
            targets=targets,
            corner=corner,
            budget=budget,
            vcm_v=resolved_vcm_v,
            models_lib=models_lib,
            work_dir=work_dir,
            timeout_s=resolved_timeout_s,
            gm_id_rel_tol=gm_id_rel_tol,
            max_iterations=max_joint_iterations,
        )
        if solve["engine_version"] is not None:
            environment["engine_version"] = solve["engine_version"]

        if solve["final"] is None:
            return _finish(
                _topology_error_payload(
                    topology=topology,
                    corner=corner,
                    budget=budget,
                    bias=bias_echo,
                    targets=targets,
                    devices=devices,
                    gm_id_rel_tol=gm_id_rel_tol,
                    environment=environment,
                    provenance=provenance,
                    reason=solve["diagnostic"] or "the joint topology solve failed",
                    joint_solve=solve["report"],
                )
            )

        final = solve["final"]
        widths_um = final["widths_um"]
        bias_echo = {
            "vcm_v": resolved_vcm_v,
            "vout_v": final["nodes"].get("out"),
            "vtail_v": final["nodes"].get("tail"),
        }

        device_results = _build_topology_device_results(
            devices=devices,
            widths_um=widths_um,
            targets=targets,
            budget=budget,
            points=final["points"],
            feasible=feasible,
            feasibility_notes=feasibility_notes,
            gm_id_rel_tol=gm_id_rel_tol,
            corner=corner,
            sweep_points=sweep_points,
            iterations_run=solve["report"]["iterations_run"],
        )

        measured = _measured_bias(final["points"], budget)
        control_status = [
            entry["status"]
            for entry in device_results.values()
            if entry["is_control"] and entry["status"] != "error"
        ]
        all_feasible = all(feasible.values())
        all_pass = (
            all_feasible and control_status and all(s == "pass" for s in control_status)
        )
        status = "pass" if all_pass else "fail"

        return _finish(
            {
                "schema_version": SCHEMA_VERSION,
                "status": status,
                "topology": topology,
                "corner": _corner_public(corner),
                "budget": {**budget, "measured": measured},
                "bias": bias_echo,
                "roles": {
                    role: {
                        "w_um": widths_um[role],
                        "l_um": devices[role]["l_um"],
                        "target_gm_id": targets[role]["gm_id"],
                        "control_instance": _ROLE_CONTROL_INSTANCE[role],
                        "feasible": feasible[role],
                    }
                    for role in TOPOLOGY_ROLES
                },
                "devices": device_results,
                "tolerance": {"gm_id_rel": gm_id_rel_tol},
                "joint_solve": solve["report"],
                "method": _topology_method(
                    topology=topology,
                    solve_report=solve["report"],
                    widths_um=widths_um,
                    feasible=feasible,
                    feasibility_notes=feasibility_notes,
                    sweep_points=sweep_points,
                ),
                "environment": environment,
                "provenance": provenance,
            }
        )
