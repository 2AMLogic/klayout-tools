"""Unit tests for the ``size_topology`` module split (issue #8659):
``klayout_tools.size_topology_solve``, ``klayout_tools.size_topology_report``,
the extracted ``_characterize_topology_roles`` Phase A helper and re-exports
on ``klayout_tools.size_topology``, and the acyclic import graph inside
``groups.size``. Pure Python (stubbed ``_invoke_ngspice`` / ``_run_sweep``);
never launches ``ngspice``.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest

from klayout_tools import (
    size_sweep,
    size_topology,
    size_topology_report,
    size_topology_solve,
)


def _relative_imports(module: Any) -> set[str]:
    source = Path(module.__file__).read_text(encoding="utf-8")
    return {
        node.module or ""
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.ImportFrom) and node.level
    }


def test_size_group_topology_modules_form_acyclic_dag():
    """``size_sweep`` stays an acyclic leaf across the expanded ``size`` group,
    and neither extracted topology sibling imports back from ``size_topology``."""
    assert not _relative_imports(size_sweep) & {
        "size",
        "size_topology",
        "size_topology_solve",
        "size_topology_report",
    }
    assert "size_topology" not in _relative_imports(size_topology_solve)
    assert "size_topology" not in _relative_imports(size_topology_report)
    assert "size_topology_report" not in _relative_imports(size_topology_solve)


@pytest.mark.parametrize(
    "attr",
    [
        "TOPOLOGY_INSTANCES",
        "_INSTANCE_MARKER_RE",
        "_ROLE_CONTROL_INSTANCE",
        "_INSTANCE_TO_ROLE",
        "_invert_curve",
        "_write_topology_deck",
        "_parse_topology_log",
    ],
)
def test_size_topology_reexports_moved_solver_symbols(attr: str):
    assert getattr(size_topology, attr) is getattr(size_topology_solve, attr)


def test_parse_topology_log_handles_markers_nodes_and_malformed_lines():
    log_text = (
        "noise before any marker\n"
        "@m.xtail.msky[gm] = 9.99e-04\n"
        "\n"
        "KLT_SIZE_INSTANCE tail\n"
        "@m.xtail.msky[gm] = 2.0e-04\n"
        "@m.xtail.msky[id] = 1.0e-05\n"
        "@m.xtail.msky[vgs] = not_a_float\n"
        "unrecognised line inside section\n"
        "KLT_SIZE_INSTANCE __nodes__\n"
        "v(out) = 0.9125\n"
        "v(tail) = nan_bad\n"
        "v(n1) = 1.1\n"
    )
    points, nodes = size_topology_solve._parse_topology_log(log_text)

    assert points["tail"] == {
        "gm_s": pytest.approx(2.0e-4),
        "id_a": pytest.approx(1.0e-5),
        "vgs_v": None,
        "vth_v": None,
        "vdsat_v": None,
    }
    assert points["tail_ref"] is None
    assert points["input_a"] is None
    assert "__nodes__" not in points
    assert nodes == {"out": pytest.approx(0.9125), "n1": pytest.approx(1.1)}


def test_run_joint_solve_flags_unusable_instance_points(tmp_path, monkeypatch):
    """``_run_joint_solve`` delegates usability to ``size_sweep._point_unusable``:
    zero drain current, missing ``gm``, and absent markers all report unusable."""
    devices = {
        role: {
            "kind": "pmos" if role == "mirror" else "nmos",
            "model": f"m_{role}",
            "l_um": 0.5,
            "nf": 1,
            "mult": 1,
            "w_min_um": 1.0,
            "w_max_um": 20.0,
            "op_point_element": "m0",
        }
        for role in ("tail", "input_pair", "mirror")
    }
    curves = {
        role: [{"w_um": 1.0, "gm_id": 8.0}, {"w_um": 10.0, "gm_id": 20.0}]
        for role in devices
    }

    # tail_ref has valid gm/id; tail has id=0.0; input_a has no gm; others missing.
    bad_log = (
        "KLT_SIZE_INSTANCE tail_ref\n"
        "@m.xtailref.m0[gm] = 1.0e-04\n"
        "@m.xtailref.m0[id] = 1.0e-05\n"
        "KLT_SIZE_INSTANCE tail\n"
        "@m.xtail.m0[gm] = 1.0e-04\n"
        "@m.xtail.m0[id] = 0.0\n"
        "KLT_SIZE_INSTANCE input_a\n"
        "@m.xinputa.m0[id] = 5.0e-06\n"
    )
    monkeypatch.setattr(
        size_topology_solve,
        "_invoke_ngspice",
        lambda _deck, _log, _timeout: (bad_log, "43", "singular matrix"),
    )

    result = size_topology_solve._run_joint_solve(
        devices=devices,
        curves=curves,
        widths_um={"tail": 4.0, "input_pair": 4.0, "mirror": 4.0},
        targets={r: {"gm_id": 12.0} for r in devices},
        corner={"process": "tt", "vdd_v": 1.8, "temperature_c": 27.0},
        budget={
            "tail_current_a": 2e-5,
            "tail_mirror_ratio": 1.0,
            "reference_current_a": 2e-5,
            "branch_current_a": 1e-5,
        },
        vcm_v=0.9,
        models_lib="models.spice",
        work_dir=str(tmp_path),
        timeout_s=5.0,
        gm_id_rel_tol=0.05,
        max_iterations=3,
    )

    assert result["final"] is None
    assert result["engine_version"] == "43"
    assert "tail, input_a, input_b, mirror_a, mirror_b" in result["diagnostic"]
    assert "singular matrix" in result["diagnostic"]
    assert result["report"]["iterations"][0]["status"] == "error"


def test_topology_method_and_error_payload_share_method_constants():
    assert isinstance(size_topology_report._TOPOLOGY_METHOD_NAME, str)
    assert isinstance(size_topology_report._TOPOLOGY_METHOD_BIAS, str)

    method = size_topology_report._topology_method(
        topology="diff_pair_mirror_tail",
        solve_report={"iterations_run": 2, "converged": True, "gm_id_rel_tol": 0.05},
        widths_um={"tail": 4.0, "input_pair": 6.0, "mirror": 8.0},
        feasible={"tail": True, "input_pair": True, "mirror": True},
        feasibility_notes={"tail": "", "input_pair": "", "mirror": ""},
        sweep_points=11,
    )
    err = size_topology_report._topology_error_payload(
        topology="diff_pair_mirror_tail",
        corner={
            "corner_id": "tt_27C",
            "process": "tt",
            "vdd_v": 1.8,
            "temperature_c": 27.0,
        },
        budget={
            "tail_current_a": 2e-5,
            "tail_mirror_ratio": 1.0,
            "reference_current_a": 2e-5,
            "branch_current_a": 1e-5,
        },
        bias={"vcm_v": 0.9, "vout_v": None, "vtail_v": None},
        targets={
            "tail": {"gm_id": 12.0},
            "input_pair": {"gm_id": 15.0},
            "mirror": {"gm_id": 10.0},
        },
        devices={
            "tail": {"l_um": 1.0},
            "input_pair": {"l_um": 0.5},
            "mirror": {"l_um": 1.0},
        },
        gm_id_rel_tol=0.05,
        environment={"engine": "ngspice", "engine_version": None, "models_lib": None},
        provenance={},
        reason="boom",
    )

    assert method["name"] == size_topology_report._TOPOLOGY_METHOD_NAME
    assert method["bias"] == size_topology_report._TOPOLOGY_METHOD_BIAS
    assert err["method"]["name"] == size_topology_report._TOPOLOGY_METHOD_NAME
    assert err["method"]["bias"] == size_topology_report._TOPOLOGY_METHOD_BIAS
    assert err["method"]["rationale"] == "Evaluator error: boom"


def test_characterize_topology_roles_filters_and_reports_insufficient_points(
    monkeypatch,
):
    devices = {
        role: {"w_min_um": 1.0, "w_max_um": 10.0}
        for role in ("input_pair", "mirror", "tail")
    }
    budget = {
        "tail_current_a": 2e-5,
        "branch_current_a": 1e-5,
    }
    targets = {role: {"gm_id": 12.0} for role in devices}
    env: dict[str, Any] = {"engine_version": None}

    def _good_sweep(**kwargs):
        return (
            [
                {"w_um": 10.0, "gm_s": 2e-4, "id_a": 1e-5},
                {"w_um": 3.0, "gm_s": None, "id_a": 1e-5},
                {"w_um": 1.0, "gm_s": 8e-5, "id_a": 1e-5},
            ],
            "43",
            f"/tmp/{kwargs['log_name']}",
            None,
        )

    monkeypatch.setattr(size_topology, "_run_sweep", _good_sweep)
    curves, err = size_topology._characterize_topology_roles(
        devices=devices,
        corner={"process": "tt"},
        budget=budget,
        targets=targets,
        models_lib="models.spice",
        sweep_points=3,
        work_dir="/tmp",
        timeout_s=5.0,
        keep_artifacts=False,
        environment=env,
    )
    assert err is None
    assert curves is not None
    assert env["engine_version"] == "43"
    assert [p["w_um"] for p in curves["input_pair"]] == [1.0, 10.0]
    assert curves["input_pair"][0]["gm_id"] == pytest.approx(8.0)

    def _bad_sweep(**kwargs):
        return (
            [{"w_um": 1.0, "gm_s": 1e-4, "id_a": 0.0}],
            None,
            f"/tmp/{kwargs['log_name']}",
            "no convergence",
        )

    monkeypatch.setattr(size_topology, "_run_sweep", _bad_sweep)
    curves_fail, err_fail = size_topology._characterize_topology_roles(
        devices=devices,
        corner={"process": "tt"},
        budget=budget,
        targets=targets,
        models_lib="models.spice",
        sweep_points=3,
        work_dir="/tmp",
        timeout_s=5.0,
        keep_artifacts=True,
        environment=env,
    )
    assert curves_fail is None
    assert err_fail is not None
    assert "no convergence" in err_fail
    assert "(see sweep log: /tmp/" in err_fail
