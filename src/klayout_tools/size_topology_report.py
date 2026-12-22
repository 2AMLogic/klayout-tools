"""Per-instance, method, and error reporting for coupled
``diff_pair_mirror_tail`` topology sizing (issue #768; split out of
:mod:`klayout_tools.size_topology` in issue #8659).

Owns the measured coupled-bias summary (:func:`_measured_bias`), per-instance
operating-point and rationale assembly (:func:`_build_topology_device_results`,
:func:`_instance_rationale`), and the shared method/error envelope builders
(:func:`_topology_method`, :func:`_topology_error_payload`).
"""

from __future__ import annotations

from typing import Any

from .size import SCHEMA_VERSION, TOPOLOGY_ROLES, _corner_public
from .size_sweep import _op_point_from_confirmed
from .size_topology_solve import (
    _INSTANCE_DESCRIPTION,
    _ROLE_CONTROL_INSTANCE,
    TOPOLOGY_INSTANCES,
)

_TOPOLOGY_METHOD_NAME = "coupled multi-device joint solve (diff-pair + mirror + tail)"
_TOPOLOGY_METHOD_BIAS = (
    "assembled topology at DC: diode-connected tail-bias replica, "
    "input pair at the declared common-mode voltage, output held at "
    "the common-mode point by a DC-only feedback network"
)


def _instance_nominal_current(key: str, budget: dict[str, Any]) -> float:
    if key == "tail_ref":
        return budget["reference_current_a"]
    if key == "tail":
        return budget["tail_current_a"]
    return budget["branch_current_a"]


def _measured_bias(points: dict[str, Any], budget: dict[str, Any]) -> dict[str, Any]:
    """The coupled quantities the assembled circuit actually settled at --
    the real tail current, how it split across the two input-pair legs, and
    the mirror's realized current ratio. These are *outputs* of the joint
    solve, not request inputs: a 50/50 split and a 1:1 mirror are what the
    topology is supposed to deliver, and reporting the measured values is
    how a caller checks that it did (issue #768's "returns a sized operating
    point for all devices jointly")."""
    tail_id = abs(points["tail"]["id_a"])
    input_a_id = abs(points["input_a"]["id_a"])
    input_b_id = abs(points["input_b"]["id_a"])
    mirror_a_id = abs(points["mirror_a"]["id_a"])
    mirror_b_id = abs(points["mirror_b"]["id_a"])
    branch_total = input_a_id + input_b_id
    return {
        "tail_current_a": tail_id,
        "reference_current_a": abs(points["tail_ref"]["id_a"]),
        "branch_current_a": {"input_a": input_a_id, "input_b": input_b_id},
        "tail_split": (
            [input_a_id / branch_total, input_b_id / branch_total]
            if branch_total
            else None
        ),
        "tail_mirror_ratio": (
            tail_id / abs(points["tail_ref"]["id_a"])
            if points["tail_ref"]["id_a"]
            else None
        ),
        "mirror_ratio": (mirror_b_id / mirror_a_id if mirror_a_id else None),
        "tail_current_rel_error": (
            (tail_id - budget["tail_current_a"]) / budget["tail_current_a"]
        ),
    }


def _build_topology_device_results(
    *,
    devices: dict[str, dict[str, Any]],
    widths_um: dict[str, float],
    targets: dict[str, dict[str, Any]],
    budget: dict[str, Any],
    points: dict[str, Any],
    feasible: dict[str, bool],
    feasibility_notes: dict[str, str],
    gm_id_rel_tol: float,
    corner: dict[str, Any],
    sweep_points: int,
    iterations_run: int,
) -> dict[str, Any]:
    """One fully-explained result per *instance* in the assembled topology
    (six of them, three solved widths) -- each carrying its own in-circuit
    operating point, gm/Id, inversion level, and the rationale sentence
    issue #768's third acceptance criterion requires ("every device's result
    states its gm/Id and inversion-level rationale")."""
    results: dict[str, Any] = {}
    for key, instance, role, is_control in TOPOLOGY_INSTANCES:
        device = devices[role]
        point = dict(points[key])
        point["w_um"] = widths_um[role]
        operating_point, gm_id, vov, vov_is_approx = _op_point_from_confirmed(
            point, device
        )
        target_gm_id = targets[role]["gm_id"]
        nominal_id = _instance_nominal_current(key, budget)
        gm_id_rel_error = (gm_id - target_gm_id) / target_gm_id
        id_rel_error = (abs(point["id_a"]) - nominal_id) / nominal_id
        status = "pass" if abs(gm_id_rel_error) <= gm_id_rel_tol else "fail"
        results[key] = {
            "role": role,
            "instance": instance,
            "is_control": is_control,
            "placement": _INSTANCE_DESCRIPTION[key],
            "device": device,
            "status": status,
            "target": {"gm_id": target_gm_id, "id_a": nominal_id},
            # Issue #770: hoisted rationale fields -- see the single-device
            # payload's own copy of this comment.
            "gm_id_target": target_gm_id,
            "gm_id_achieved": gm_id,
            "inversion_level": operating_point["inversion_level"],
            "operating_point": operating_point,
            "margins": {
                "gm_id_rel_error": gm_id_rel_error,
                "id_rel_error": id_rel_error,
            },
            "rationale": _instance_rationale(
                key=key,
                role=role,
                is_control=is_control,
                device=device,
                w_um=widths_um[role],
                target_gm_id=target_gm_id,
                gm_id=gm_id,
                operating_point=operating_point,
                vov=vov,
                vov_is_approx=vov_is_approx,
                nominal_id=nominal_id,
                feasible=feasible[role],
                feasibility_note=feasibility_notes[role],
                corner=corner,
                sweep_points=sweep_points,
                iterations_run=iterations_run,
            ),
        }
    return results


def _instance_rationale(
    *,
    key: str,
    role: str,
    is_control: bool,
    device: dict[str, Any],
    w_um: float,
    target_gm_id: float,
    gm_id: float,
    operating_point: dict[str, Any],
    vov: float | None,
    vov_is_approx: bool,
    nominal_id: float,
    feasible: bool,
    feasibility_note: str,
    corner: dict[str, Any],
    sweep_points: int,
    iterations_run: int,
) -> str:
    """The per-device "why this size, why this inversion level" sentence.

    Deliberately states the *measured in-circuit* gm/Id (not the
    diode-connected surrogate the characterization sweep used) and the
    inversion level's own numeric basis, so a caller can audit the sizing
    decision without re-running the tool.
    """
    parts = [
        f"[{key}] {role} role, {_INSTANCE_DESCRIPTION[key]}: {device['kind']} "
        f"'{device['model']}' sized to W={w_um:.4g}um at L={device['l_um']}um "
        f"(nf={device['nf']}, mult={device['mult']})."
    ]
    if is_control:
        parts.append(
            f"This instance is the '{role}' role's control device: its "
            "in-circuit gm/Id is what the joint solve drove to the target by "
            f"correcting W ({iterations_run} coupled ngspice operating-point "
            f"iteration(s), seeded from a {sweep_points}-point diode-connected "
            f"gm/Id(W) sweep at the '{corner['corner_id']}' corner)."
        )
    else:
        parts.append(
            f"This instance shares the '{role}' role's solved width with its "
            "matched partner rather than adding a separate degree of freedom, "
            "so its operating point is reported as measured, not targeted "
            "independently."
        )
    parts.append(
        f"Measured in-circuit gm/Id={gm_id:.4g} S/A against the target "
        f"{target_gm_id:.4g} S/A "
        f"({(gm_id - target_gm_id) / target_gm_id:+.2%}), at "
        f"Id={abs(operating_point['id_a']):.4g}A "
        f"(nominal {nominal_id:.4g}A from the shared tail-current budget)."
    )
    if not feasible:
        parts.append(
            f"The '{role}' role's target gm/Id={target_gm_id:.4g} is not "
            f"reachable within [{device['w_min_um']}, {device['w_max_um']}]um "
            f"at this current -- {feasibility_note}; the closest achievable "
            "width was used instead of extrapolating."
        )
    inversion_level = operating_point["inversion_level"]
    if vov is not None and not vov_is_approx:
        parts.append(
            f"Inversion level '{inversion_level}' from Vov=Vgs-Vth={vov:.4g}V "
            "(Vov<=0: weak; 0<Vov<0.1V: moderate; Vov>=0.1V: strong -- a "
            "standard rule-of-thumb threshold, not a precise "
            "inversion-coefficient computation)."
        )
    elif vov is not None and vov_is_approx:
        parts.append(
            f"Inversion level '{inversion_level}' from Vov~=Vdsat={vov:.4g}V "
            "(Vth not exposed by this device model; Vdsat approximates Vov "
            "for a square-law device, same thresholds as above)."
        )
    else:
        parts.append(
            "Inversion level could not be classified: the device model did "
            "not expose Vth or Vdsat at this operating point."
        )
    return " ".join(parts)


def _topology_method(
    *,
    topology: str,
    solve_report: dict[str, Any],
    widths_um: dict[str, float],
    feasible: dict[str, bool],
    feasibility_notes: dict[str, str],
    sweep_points: int,
) -> dict[str, Any]:
    sized = ", ".join(f"{role}={widths_um[role]:.4g}um" for role in TOPOLOGY_ROLES)
    rationale = (
        f"Coupled '{topology}' sizing: the three widths ({sized}) were solved "
        "jointly against the assembled circuit, not device by device. Each "
        f"role's gm/Id(W) curve was first characterized by a {sweep_points}-"
        "point diode-connected width sweep at its nominal current (one "
        "ngspice invocation per role) to seed the search and supply the local "
        "slope; the solve itself then ran "
        f"{solve_report['iterations_run']} ngspice DC operating-point "
        "evaluation(s) of the *whole* topology, each one reading back every "
        "device's real in-circuit gm/Id at its actual coupled Vds and "
        "correcting all three widths simultaneously from that single coupled "
        "measurement."
    )
    if solve_report["converged"]:
        rationale += (
            " Every role's control device landed within the requested gm/Id "
            f"tolerance ({solve_report['gm_id_rel_tol']:.3g} relative)."
        )
    else:
        rationale += (
            " The joint iteration stopped before every role's control device "
            "was inside the requested gm/Id tolerance -- see "
            "joint_solve.iterations for the per-iteration trajectory."
        )
    for role in TOPOLOGY_ROLES:
        if not feasible[role]:
            rationale += (
                f" The '{role}' role's target is out of reach within its "
                f"declared width bounds: {feasibility_notes[role]}."
            )
    return {
        "name": _TOPOLOGY_METHOD_NAME,
        "bias": _TOPOLOGY_METHOD_BIAS,
        "rationale": rationale,
        "sweep_points": sweep_points,
        "joint_iterations": solve_report["iterations_run"],
        "converged": solve_report["converged"],
        "feasible": all(feasible.values()),
    }


def _topology_error_payload(
    *,
    topology: str,
    corner: dict[str, Any],
    budget: dict[str, Any],
    bias: dict[str, Any],
    targets: dict[str, dict[str, Any]],
    devices: dict[str, dict[str, Any]],
    gm_id_rel_tol: float,
    environment: dict[str, Any],
    provenance: dict[str, Any],
    reason: str,
    joint_solve: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """``status: "error"`` for topology mode -- the evaluator itself could
    not produce a trustworthy result, so there are no device results to
    report. ``method`` is still populated (this module's "no stated method
    is rejected" precedent applies to every status), as are the request
    echoes, so a caller can tell *what* was attempted."""
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "error",
        "topology": topology,
        "corner": _corner_public(corner),
        "budget": {**budget, "measured": None},
        "bias": bias,
        "roles": {
            role: {
                "w_um": None,
                "l_um": devices[role]["l_um"],
                "target_gm_id": targets[role]["gm_id"],
                "control_instance": _ROLE_CONTROL_INSTANCE[role],
                "feasible": None,
            }
            for role in TOPOLOGY_ROLES
        },
        "devices": None,
        "tolerance": {"gm_id_rel": gm_id_rel_tol},
        "joint_solve": joint_solve,
        "method": {
            "name": _TOPOLOGY_METHOD_NAME,
            "bias": _TOPOLOGY_METHOD_BIAS,
            "rationale": f"Evaluator error: {reason}",
            "sweep_points": None,
            "joint_iterations": (
                joint_solve["iterations_run"] if joint_solve is not None else 0
            ),
            "converged": False,
            "feasible": None,
        },
        "environment": environment,
        "provenance": provenance,
    }
