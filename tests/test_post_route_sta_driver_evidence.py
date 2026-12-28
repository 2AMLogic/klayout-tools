"""Per-driver SPEF evidence when OpenSTA prints port and pin names alike."""

import pytest

from helpers.sta_exempt_fixture import run_driver_evidence, write_fixture
from klayout_tools.post_route_sta import run_sta
from test_post_route_sta import _LIVE_ONLY, _annotation_from


def test_driver_net_status_requires_a_measurement_for_that_pin(tmp_path):
    """A failed pin query leaves later drivers' measurements available."""
    stdout = run_driver_evidence(
        tmp_path,
        """
        proc report_parasitic_annotation {args} {
            puts "Found 2 unannotated drivers."
            puts " broken/Q"
            puts " ff/Q"
        }
        proc get_pins {args} {
            if {[lindex $args 0] eq "-hierarchical"} {return {broken/Q ff/Q load/D}}
            if {[lindex $args end] eq "broken_net"} {error "pin lookup failed"}
            return {ff/Q load/D}
        }
        proc get_nets {args} {
            if {[lindex $args end] eq "*"} {return {broken_net connected}}
            if {[lindex $args end] eq "broken/Q"} {return broken_net}
            return connected
        }
        proc get_ports {args} {
            if {[lindex $args end] eq "*"} {return top_output}
            return {}
        }
        proc get_property {pin prop} {
            return [expr {$pin eq "load/D" ? "input" : "output"}]
        }
        proc get_full_name {obj} {
            if {$obj eq "top_output"} {return ff/Q}
            return $obj
        }
        """,
    )
    block = _annotation_from(stdout)

    assert block["unannotated_driver_count"] == 2
    assert block["annotation_complete"] is False
    assert block["unannotated_driver_detail"] == [
        {"pin": "broken/Q", "net_status": None, "net": None},
        {"pin": "ff/Q", "net_status": "net_with_other_pins", "net": None},
    ]
    assert "(first: broken/Q)" in block["annotation_warning"]


@pytest.mark.parametrize(("port_loads", "output_loads"), [(0, 1), (1, 0), (1, 1)])
def test_port_and_instance_pin_with_same_reported_name(
    tmp_path, port_loads, output_loads
):
    """The report lists ff/Q once. Its spelling cannot establish which object
    is unannotated, even when one of them would qualify for an exemption."""
    stdout = run_driver_evidence(
        tmp_path,
        f"set port_loads {port_loads}\nset output_loads {output_loads}\n"
        """
        proc report_parasitic_annotation {args} {
            puts "Found 1 unannotated drivers."
            puts " ff/Q"
        }
        namespace eval sta {}
        proc sta::is_object {obj} {return 1}
        proc sta::sta_to_db_net {net} {return dbnet}
        proc dbnet {method} {return $::port_loads}
        proc get_full_name {obj} {
            if {$obj in {input_port output_pin}} {return ff/Q}
            return $obj
        }
        proc get_property {obj prop} {
            return [expr {$obj eq "output_pin" ? "output" : "input"}]
        }
        proc get_nets {args} {
            if {[lindex $args end] eq "*"} {return {port_net output_net}}
            return output_net
        }
        proc get_ports {args} {
            if {[lindex $args end] in {* port_net}} {return input_port}
            return {}
        }
        proc get_pins {args} {
            if {[lindex $args 0] eq "-hierarchical"} {return {output_pin sink}}
            if {[lindex $args end] eq "port_net"} {
                return [expr {$::port_loads ? "sink" : ""}]
            }
            return [expr {$::output_loads ? "output_pin sink" : "output_pin"}]
        }
        """,
    )
    block = _annotation_from(stdout)

    assert block["annotation_complete"] is False
    assert block["unannotated_driver_count"] == 1
    assert block["loadless_input_driver_count"] == block["floating_driver_count"] == 0
    assert block["unannotated_driver_detail"] == [
        {"pin": "ff/Q", "net_status": None, "net": None}
    ]
    assert "(first: ff/Q)" in block["annotation_warning"]


@_LIVE_ONLY
def test_live_engine_driver_detail_for_a_port_named_like_an_instance_pin(tmp_path):
    request = write_fixture(tmp_path, "driver_name_collision")
    block = run_sta(request, pdk_variant="sky130A")["spef_annotation"]

    assert block["design_nets_missing_sample"] == ["conn"]
    assert block["unannotated_driver_count"] == 1
    assert block["annotation_complete"] is False
    assert block["unannotated_driver_detail"] == [
        {"pin": "ff/Q", "net_status": None, "net": None}
    ]
    assert "(first: ff/Q)" in block["annotation_warning"]
