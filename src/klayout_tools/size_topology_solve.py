"""Joint solver and SPICE deck/log helpers for coupled ``diff_pair_mirror_tail``
topology sizing (issue #768; split out of :mod:`klayout_tools.size_topology`
in issue #8659).

Owns the topology's instance/role metadata tables, single-role curve
inversion (:func:`_invert_curve`), the coupled fixed-point iteration on the
assembled circuit (:func:`_run_joint_solve`), the ``diff_pair_mirror_tail``
ngspice deck writer (:func:`_write_topology_deck`), and its log parser
(:func:`_parse_topology_log`). Request parsing and Phase A/B orchestration
live in :mod:`klayout_tools.size_topology`; per-instance and error reporting
live in :mod:`klayout_tools.size_topology_report`.
"""

from __future__ import annotations

import math
import os
import re
from typing import Any

from .size import _JOINT_WIDTH_STEP_EPS, TOPOLOGY_ROLES
from .size_sweep import (
    _OP_PARAM_KEYS,
    _OP_PARAMS,
    _OP_VALUE_RE,
    _find_bracket,
    _interp_gm_id_at_width,
    _invoke_ngspice,
    _log_interp,
    _point_unusable,
)

_INSTANCE_MARKER_RE = re.compile(r"^KLT_SIZE_INSTANCE\s+(\S+)\s*$")
_NODE_VALUE_RE = re.compile(r"^v\((\w+)\)\s*=\s*([-+0-9.eEgGnN]+)\s*$")

#: Every device instance the assembled ``diff_pair_mirror_tail`` deck
#: contains, in report order: ``(key, spice_instance, role, is_control)``.
#: Six instances, three sizing roles -- the input pair and the mirror load
#: are each a matched pair sharing one solved width, and the tail is a
#: matched pair too (the diode-connected bias replica ``tail_ref`` plus the
#: tail device proper). ``is_control`` marks the one instance per role whose
#: *in-circuit* gm/Id drives that role's width update in the joint solve
#: (:func:`_run_joint_solve`) and gates the aggregate status; the other
#: instances of the same role are still fully reported (their own gm/Id,
#: inversion level, and rationale) but do not add a redundant degree of
#: freedom -- they share a width with their partner by construction.
TOPOLOGY_INSTANCES = (
    ("tail_ref", "xtailref", "tail", False),
    ("tail", "xtail", "tail", True),
    ("input_a", "xinputa", "input_pair", True),
    ("input_b", "xinputb", "input_pair", False),
    ("mirror_a", "xmirrora", "mirror", True),
    ("mirror_b", "xmirrorb", "mirror", False),
)

#: Human-readable placement of each instance in the topology, folded into
#: that instance's own rationale string so a response explains *where* the
#: device sits, not just what it measured (issue #768's third acceptance
#: criterion).
_INSTANCE_DESCRIPTION = {
    "tail_ref": (
        "diode-connected tail-bias replica (gate/drain tied to the reference "
        "current), Vds=Vgs"
    ),
    "tail": (
        "tail current source, gate driven by the bias replica, drain at the "
        "input pair's common source node"
    ),
    "input_a": (
        "differential-pair leg driving the mirror's diode leg (drain at the "
        "mirror node)"
    ),
    "input_b": (
        "differential-pair leg driving the output node (drain at the "
        "single-ended output)"
    ),
    "mirror_a": "diode-connected leg of the PMOS current-mirror load, Vds=Vgs",
    "mirror_b": (
        "output leg of the PMOS current-mirror load, drain at the single-ended output"
    ),
}

#: The instance whose measured gm/Id drives each role's width update.
_ROLE_CONTROL_INSTANCE = {
    role: key for key, _instance, role, is_control in TOPOLOGY_INSTANCES if is_control
}

#: Instance key (`design_centering.py`'s own geometry key, e.g. `"input_a"`)
#: -> the role that instance's width is solved under (issue #1326) -- the
#: bridge the design-centering objective mode needs to turn a
#: `request.design_centering.parameter_map` instance name into the
#: `request.devices` key it actually grows.
_INSTANCE_TO_ROLE = {
    key: role for key, _instance, role, _is_control in TOPOLOGY_INSTANCES
}


def _invert_curve(
    points: list[dict[str, Any]], target_gm_id: float
) -> tuple[float, bool, str]:
    """Solve one role's already-swept ``gm_id(W)`` curve for the width at
    which it hits ``target_gm_id``, returning ``(w_um, feasible, note)``.

    ``gm/Id`` is monotonically increasing in width at fixed current (this
    module's own documented, empirically verified assumption -- see
    ``docs/cli/size.md``'s "Method" section), so the inversion is a bracket
    search (:func:`_find_bracket`) plus a log-linear interpolation
    (:func:`_log_interp`) -- exactly what single-device mode does. A target
    outside the swept range is *not* extrapolated: the closest boundary
    point actually achieved is returned with ``feasible=False``.
    """
    ordered = sorted(points, key=lambda p: p["w_um"])
    bracket, note = _find_bracket(ordered, target_gm_id)
    if bracket is None:
        boundary = min(ordered, key=lambda p: abs(p["gm_id"] - target_gm_id))
        return boundary["w_um"], False, note
    lo, hi = bracket
    return (
        _log_interp(lo["w_um"], lo["gm_id"], hi["w_um"], hi["gm_id"], target_gm_id),
        True,
        "",
    )


def _run_joint_solve(
    *,
    devices: dict[str, dict[str, Any]],
    curves: dict[str, list[dict[str, Any]]],
    widths_um: dict[str, float],
    targets: dict[str, dict[str, Any]],
    corner: dict[str, Any],
    budget: dict[str, Any],
    vcm_v: float,
    models_lib: str,
    work_dir: str,
    timeout_s: float,
    gm_id_rel_tol: float,
    max_iterations: int,
) -> dict[str, Any]:
    """The coupled solve proper: iterate the three widths against the
    **assembled** ``diff_pair_mirror_tail`` circuit, one ngspice DC
    operating-point invocation per candidate point.

    Each iteration writes the whole topology at the current candidate
    ``(W_tail, W_input, W_mirror)``, runs ngspice, and reads back every
    instance's *in-circuit* ``gm``/``Id``/``Vgs``/``Vth``/``Vdsat`` at its
    real coupled ``Vds`` -- not a per-device diode-connected surrogate. A
    role whose control instance misses its gm/Id target is corrected by
    inverting that role's own already-swept ``gm_id(W)`` curve *shifted by
    the measured in-circuit offset*:

        offset_r   = gm_id_measured_r(W_k) - curve_r(W_k)
        W_{k+1, r} = curve_r^-1(target_r - offset_r)

    The offset absorbs everything the diode-connected sweep cannot model --
    the real ``Vds``, the real current the circuit settles at (which is not
    exactly the declared budget), and the body effect on the input pair's
    raised source node -- while the curve supplies the local slope, so this
    converges like a Newton step without needing a per-step derivative
    evaluation. All three roles are corrected simultaneously from the *same*
    coupled evaluation, which is what makes this one joint solve rather than
    three independent single-device solves: a width change in any role moves
    every other role's operating point, and the next iteration measures that
    directly.

    Returns ``{"final", "report", "engine_version", "diagnostic"}``. Never
    raises -- an evaluator failure yields ``final: None`` and a populated
    ``diagnostic``, the same convention every other ngspice-invoking helper
    in this verb group follows.
    """
    engine_version: str | None = None
    iterations: list[dict[str, Any]] = []
    final: dict[str, Any] | None = None
    diagnostic: str | None = None
    converged = False
    candidate = dict(widths_um)

    for index in range(max_iterations):
        deck_path = os.path.join(work_dir, f"joint_{index}.cir")
        log_path = os.path.join(work_dir, f"joint_{index}.log")
        _write_topology_deck(
            deck_path=deck_path,
            devices=devices,
            widths_um=candidate,
            corner=corner,
            budget=budget,
            vcm_v=vcm_v,
            models_lib=models_lib,
        )
        log_text, version, run_diagnostic = _invoke_ngspice(
            deck_path, log_path, timeout_s
        )
        if version is not None:
            engine_version = version
        points, nodes = _parse_topology_log(log_text)

        missing = [
            key
            for key, _instance, _role, _control in TOPOLOGY_INSTANCES
            if _point_unusable(points.get(key))
        ]
        if missing:
            diagnostic = (
                "the joint topology operating-point run did not return usable "
                f"data for instance(s): {', '.join(missing)}"
                + (f": {run_diagnostic}" if run_diagnostic else "")
                + f" (see log: {log_path})"
            )
            iterations.append(
                {
                    "index": index,
                    "widths_um": dict(candidate),
                    "gm_id": None,
                    "gm_id_rel_error": None,
                    "worst_abs_rel_error": None,
                    "status": "error",
                }
            )
            break

        measured_gm_id = {}
        rel_error = {}
        for role in TOPOLOGY_ROLES:
            point = points[_ROLE_CONTROL_INSTANCE[role]]
            gm_id = abs(point["gm_s"]) / abs(point["id_a"])
            measured_gm_id[role] = gm_id
            rel_error[role] = (gm_id - targets[role]["gm_id"]) / targets[role]["gm_id"]
        worst = max(abs(value) for value in rel_error.values())

        iterations.append(
            {
                "index": index,
                "widths_um": dict(candidate),
                "gm_id": dict(measured_gm_id),
                "gm_id_rel_error": dict(rel_error),
                "worst_abs_rel_error": worst,
                "status": "ok",
            }
        )
        final = {"widths_um": dict(candidate), "points": points, "nodes": nodes}

        if worst <= gm_id_rel_tol:
            converged = True
            break
        if index == max_iterations - 1:
            break

        next_candidate: dict[str, float] = {}
        for role in TOPOLOGY_ROLES:
            device = devices[role]
            offset = measured_gm_id[role] - _interp_gm_id_at_width(
                curves[role], candidate[role]
            )
            shifted_target = targets[role]["gm_id"] - offset
            w_next, _feasible, _note = _invert_curve(curves[role], shifted_target)
            next_candidate[role] = min(
                max(w_next, device["w_min_um"]), device["w_max_um"]
            )
        if all(
            abs(math.log(next_candidate[role]) - math.log(candidate[role]))
            < _JOINT_WIDTH_STEP_EPS
            for role in TOPOLOGY_ROLES
        ):
            # The correction step has stopped moving (every role is pinned at
            # a width bound, or the curve simply cannot reach its shifted
            # target) -- iterating further only repeats the same ngspice run.
            break
        candidate = next_candidate

    report = {
        "method": (
            "coupled fixed-point on the assembled topology: one ngspice DC "
            "operating-point run per candidate (W_tail, W_input, W_mirror), "
            "each role corrected by inverting its own swept gm/Id(W) curve "
            "shifted by the measured in-circuit offset"
        ),
        "max_iterations": max_iterations,
        "iterations_run": len(iterations),
        "converged": converged,
        "gm_id_rel_tol": gm_id_rel_tol,
        "iterations": iterations,
    }
    return {
        "final": final,
        "report": report,
        "engine_version": engine_version,
        "diagnostic": diagnostic,
    }


def _write_topology_deck(
    *,
    deck_path: str,
    devices: dict[str, dict[str, Any]],
    widths_um: dict[str, float],
    corner: dict[str, Any],
    budget: dict[str, Any],
    vcm_v: float,
    models_lib: str,
) -> None:
    """Generate one candidate point's ``diff_pair_mirror_tail`` deck: the
    *actual* coupled circuit (never a per-device diode-connected surrogate)
    at the candidate widths, instrumented to read back all six instances'
    operating points plus the output/tail node voltages.

    Topology, mirroring this repo's own hand-sized 5T OTA canary
    (``examples/design-pipeline/ota_5t.spice``) generalized to the request's
    declared models and widths:

    - ``Iref`` injects ``tail_current_a / tail_mirror_ratio`` into the
      diode-connected replica ``Xtailref``, whose gate drives ``Xtail``; the
      ratio is realized as ``Xtail``'s ``mult`` multiplier, so the tail
      device sources ``tail_current_a``.
    - The input pair's sources tie to ``Xtail``'s drain (``tail``), gates to
      the common-mode bias.
    - The PMOS mirror load's diode leg (``Xmirrora``) sits on the ``n1``
      branch and its output leg (``Xmirrorb``) on ``out``.
    - ``Lfb``/``Cfb`` form the canary's own DC-only feedback network: at DC
      the inductor is a short, so the output is held at the common-mode
      operating point instead of floating to a fragile, corner-dependent
      balance point (the exact failure the canary's own
      ``05-sizing.json`` records from its first characterization pass).
      The capacitor opens the loop at AC, keeping the deck reusable for a
      later AC pass.
    """
    tail = devices["tail"]
    input_pair = devices["input_pair"]
    mirror = devices["mirror"]
    vdd = corner["vdd_v"]

    def _x_params(device: dict[str, Any], w_um: float, mult_scale: float = 1.0) -> str:
        return (
            f"l={device['l_um']!r} w={w_um!r} nf={device['nf']!r} "
            f"mult={device['mult'] * mult_scale!r}"
        )

    lines = [
        "* klt size -- generated coupled topology deck "
        "(diff_pair_mirror_tail), do not edit"
    ]
    process_sections = corner.get("process_sections")
    if process_sections:
        for section in process_sections:
            lines.append(f".lib {models_lib} {section}")
    else:
        lines.append(f".lib {models_lib} {corner['process']}")
    lines.append(f"Vdd vdd 0 DC {vdd!r}")
    lines.append(f"Vcm cm 0 DC {vcm_v!r}")
    lines.append("Vin inp cm DC 0")
    lines.append(f"Iref vdd nbias DC {budget['reference_current_a']!r}")
    # DC-only feedback: short at DC (holds out at the common-mode point),
    # open at AC. See this function's docstring.
    lines.append("Lfb out inn 1e9")
    lines.append("Cfb inn cm 1e3")

    lines.append(
        f"Xtailref nbias nbias 0 0 {tail['model']} {_x_params(tail, widths_um['tail'])}"
    )
    lines.append(
        f"Xtail tail nbias 0 0 {tail['model']} "
        f"{_x_params(tail, widths_um['tail'], budget['tail_mirror_ratio'])}"
    )

    input_params = _x_params(input_pair, widths_um["input_pair"])
    lines.append(f"Xinputa n1 inp tail 0 {input_pair['model']} {input_params}")
    lines.append(f"Xinputb out inn tail 0 {input_pair['model']} {input_params}")

    mirror_params = _x_params(mirror, widths_um["mirror"])
    lines.append(f"Xmirrora n1 n1 vdd vdd {mirror['model']} {mirror_params}")
    lines.append(f"Xmirrorb out n1 vdd vdd {mirror['model']} {mirror_params}")

    # A top-level dot-card, like `_write_sweep_deck`'s own `.temp` handling.
    lines.append(f".temp {corner['temperature_c']!r}")

    lines.append(".control")
    lines.append("op")
    for key, instance, role, _is_control in TOPOLOGY_INSTANCES:
        op_element = devices[role]["op_point_element"]
        lines.append(f"echo KLT_SIZE_INSTANCE {key}")
        for param in _OP_PARAMS:
            lines.append(f"print @m.{instance}.{op_element}[{param}]")
    lines.append("echo KLT_SIZE_INSTANCE __nodes__")
    for node in ("out", "tail", "n1", "nbias"):
        lines.append(f"print v({node})")
    lines.append("quit")
    lines.append(".endc")
    lines.append(".end")

    with open(deck_path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")


def _flush_topology_instance(
    current_key: str | None,
    current_values: dict[str, float],
    points: dict[str, Any],
) -> None:
    if current_key is None or current_key == "__nodes__":
        return
    points[current_key] = {
        _OP_PARAM_KEYS[param]: current_values.get(param) for param in _OP_PARAMS
    }


def _parse_topology_log_line(
    line: str,
    nodes: dict[str, float],
    current_values: dict[str, float],
) -> None:
    """Record one ``v(node) = ...`` or ``@m...[param] = ...`` print line inside
    an active ``KLT_SIZE_INSTANCE`` section, ignoring unparseable values."""
    node_match = _NODE_VALUE_RE.match(line)
    if node_match:
        try:
            nodes[node_match.group(1)] = float(node_match.group(2))
        except ValueError:
            pass
        return
    value_match = _OP_VALUE_RE.match(line)
    if value_match:
        key, raw_value = value_match.groups()
        try:
            current_values[key] = float(raw_value)
        except ValueError:
            pass


def _parse_topology_log(
    log_text: str,
) -> tuple[dict[str, Any], dict[str, float]]:
    """Parse one joint-topology deck's log into ``(points, nodes)``:
    per-instance op-point dicts keyed by :data:`TOPOLOGY_INSTANCES` key,
    plus the node voltages printed after the ``__nodes__`` marker. Mirrors
    :func:`_parse_sweep_log`'s marker-then-values grouping (there keyed by
    sweep-point index instead of instance key).
    """
    points: dict[str, Any] = {}
    nodes: dict[str, float] = {}
    current_key: str | None = None
    current_values: dict[str, float] = {}

    for raw_line in log_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        marker = _INSTANCE_MARKER_RE.match(line)
        if marker:
            _flush_topology_instance(current_key, current_values, points)
            current_key = marker.group(1)
            current_values = {}
            continue
        if current_key is None:
            continue
        _parse_topology_log_line(line, nodes, current_values)
    _flush_topology_instance(current_key, current_values, points)

    for key, _instance, _role, _control in TOPOLOGY_INSTANCES:
        points.setdefault(key, None)
    return points, nodes
