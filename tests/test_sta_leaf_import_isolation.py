"""STA leaf imports and validation errors must leave the STA runner unloaded."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
POLICY = json.loads((ROOT / "import-boundaries.json").read_text(encoding="utf-8"))
# The CLI modules are excluded: importing the `klayout_tools.cli` package loads
# every command, the runner included.
LEAVES = {
    name.removeprefix("klayout_tools.") for name in POLICY["groups"]["sta"]["modules"]
} - {
    "post_route_sta",
    "post_route_sta_verify",
    "cli.sta_cmd",
    "cli.sta_group_stages_text",
    "cli.sta_net_electrical_text",
    "cli.sta_power_text",
    "cli.sta_spef_annotation_text",
}

# None marks leaves with no validation call in this guard.
CASES = {
    "_sta_activity_common": None,
    "_sta_activity_file": (
        "load_power_activity",
        [{"file": {"path": "/dev/null/x.vcd", "scope": "tb"}}, ".", "clk"],
    ),
    "_sta_activity_saif": None,
    "_sta_activity_vcd": None,
    "_sta_artifact_inputs": ("resolve_geometry", ["def", False, "."]),
    "_sta_boundary": (
        "validate_input_transitions",
        [{"input_transition_ns": -1}, "clk"],
    ),
    "_sta_clock_domains": (
        "validate_virtual_clocks",
        [{"virtual_clocks": [{"name": "ext", "period_ns": 0}]}, ["clk"], []],
    ),
    "_sta_clock_transition": (
        "validate_clock_transition",
        [{"clock_transition_ns": -1}],
    ),
    "_sta_clock_uncertainty": (
        "validate_clock_uncertainty",
        [{"clock_uncertainty_ns": -1}],
    ),
    "_sta_driver_evidence": None,
    "_sta_exceptions": ("validate_path_delays", [{"path_delays": False}]),
    "_sta_false_paths": (
        "_validate_false_path_edges",
        [{"false_path_edges": [{"port": "clk", "edge": "invalid"}]}],
    ),
    "_sta_generated_clocks": ("validate", [{"generated_clocks": [{}]}, []]),
    "_sta_io_delay_clock": (
        "validate_port_delay_maps",
        [{"input_delays": {"data": {"min_ns": 0.1, "clock": "missing"}}}, "clk"],
    ),
    "_sta_macro_inputs": None,
    "_sta_multicycle": ("validate_multicycle_paths", [{"multicycle_paths": False}]),
    "_sta_net_electrical_tcl": None,
    "_sta_path_selectors": None,
    "_sta_register_ends": None,
    "_sta_period_maps": ("validate_period", [0, "clock"]),
    "_sta_power_report": None,
    "_sta_request_diag": (
        "validate_name_list",
        [{"report_ports": False}, "report_ports"],
    ),
    "_sta_reference_pin": (
        "check_request",
        [{"d0": {"min_ns": 0.5, "reference_pin": "ff1/CLK"}}, None, "clk", False, None],
    ),
    "_sta_sdc_multicycle": None,
    "_sta_spef_net_names": ("_spef_net_names", ["/dev/null/x.spef"]),
    "_sta_sdc_reader": None,
    "_sta_selection_errors": None,
    "_sta_sdf_request": None,
    "_sta_sdc_check": ("resolve_sdc_check", [False, "."]),
    "_sta_sdc_compare": None,
    "_sta_spef_inputs": ("resolve_spef", [False, "."]),
    "_sta_timing_derate": ("validate_timing_derate", [{"timing_derate": False}]),
    "_sta_wire_load": (
        "validate_estimate",
        [{"wire_load_model": "small"}, False],
    ),
    # A directory cannot be created beneath a device file.
    "_sta_work_dir": ("resolve_work_dir", [".", "/dev/null/klt-sta"]),
    "post_route_sta_clock_propagation": None,
    "post_route_sta_completeness": None,
    "post_route_sta_derived_input_delay": (
        "check",
        [
            "===KLT_STA_DERIVED_BEGIN===\n"
            "DERIVEDERR\td_in\tnope\tafter_port_not_found\n"
            "===KLT_STA_DERIVED_END===\n"
        ],
    ),
    "post_route_sta_electrical": None,
    "post_route_sta_engine_version": None,
    "post_route_sta_errors": None,
    "post_route_sta_group_stages": (
        "_validate_report_path_group_stages",
        [{"report_path_group_stages": "yes"}],
    ),
    "post_route_sta_input_arrivals": None,
    "post_route_sta_instance_paths": (
        "_validate_report_instances",
        [{"report_instances": False}],
    ),
    "post_route_sta_io_constraints": None,
    "post_route_sta_limit_census": None,
    "post_route_sta_multicycle": None,
    "post_route_sta_net_electrical": (
        "validate_report_nets",
        [{"report_nets": False}, False],
    ),
    "post_route_sta_netlist": None,
    "post_route_sta_path_class_rows": None,
    "post_route_sta_path_classes": (
        "_validate_path_classes",
        [{"report_path_classes": "yes"}],
    ),
    "post_route_sta_path_groups": None,
    "post_route_sta_port_check": None,
    "post_route_sta_port_paths": (
        "_validate_report_ports",
        [{"report_ports": False}, "clk"],
    ),
    "post_route_sta_reg_to_reg": (
        "_validate_report_reg_to_reg",
        [{"report_reg_to_reg": "yes"}],
    ),
    "post_route_sta_register_nets": None,
    "post_route_sta_selected_paths": (
        "validate_report_paths",
        [{"report_paths": False}],
    ),
    "post_route_sta_stage_fields": None,
    "post_route_sta_stages": None,
    "post_route_sta_worst_paths": None,
    "post_route_sta_violating_endpoints": (
        "_validate_max_violating_endpoints",
        [{"max_violating_endpoints": 0}],
    ),
}


def test_sta_leaf_inventory():
    source_leaves = {
        path.stem for path in (ROOT / "src/klayout_tools").glob("_sta_*.py")
    }
    assert not (source_leaves - LEAVES), (
        f"Missing from STA group: {sorted(source_leaves - LEAVES)}"
    )
    assert LEAVES == CASES.keys(), (
        f"Missing cases: {sorted(LEAVES - CASES.keys())}; "
        f"obsolete cases: {sorted(CASES.keys() - LEAVES)}"
    )


PROBE = """
import importlib
import json
import sys

leaf, case = sys.argv[1], json.loads(sys.argv[2])
module = importlib.import_module("klayout_tools." + leaf)
runner = "klayout_tools.post_route_sta"
assert runner not in sys.modules, f"{leaf} imported {runner}"
if case is not None:
    from klayout_tools.post_route_sta_errors import PostRouteStaError

    function, args = case
    try:
        getattr(module, function)(*args)
    except PostRouteStaError:
        pass
    else:
        raise AssertionError(f"{leaf}.{function} accepted invalid input")
    assert runner not in sys.modules, f"{leaf}.{function} imported {runner}"
"""


@pytest.mark.parametrize("leaf", sorted(LEAVES))
def test_sta_leaf_import_isolation(leaf):
    result = subprocess.run(
        [sys.executable, "-c", PROBE, leaf, json.dumps(CASES[leaf])],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f"{leaf}\n{result.stdout}{result.stderr}"
