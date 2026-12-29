"""Per-driver SPEF evidence when OpenSTA prints distinct drivers alike."""

import json
from pathlib import Path

import pytest

from helpers.sta_exempt_fixture import run_driver_evidence, write_fixture
from klayout_tools.post_route_sta import run_sta
from test_post_route_sta import _LIVE_ONLY, _annotation_from
from test_signoff import STA_SINGLE_CORNER_CLEAN_ENVELOPE, _grade_sta_item_5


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


@pytest.mark.parametrize("reported_count", [1, 2])
def test_two_input_ports_with_same_normalized_name_keep_gating(
    tmp_path, reported_count
):
    """Even a single reported row can refer to either port in the design."""
    stdout = run_driver_evidence(
        tmp_path,
        f"set reported_count {reported_count}\n"
        r"""
        proc report_parasitic_annotation {args} {
            puts "Found $::reported_count unannotated drivers."
            for {set i 0} {$i < $::reported_count} {incr i} {puts { bus[0]}}
        }
        namespace eval sta {}
        proc sta::is_object {obj} {return 1}
        proc sta::sta_to_db_net {net} {return db_$net}
        proc db_unused {method} {return 0}
        proc get_full_name {obj} {
            if {$obj eq "connected_port"} {return {bus[0]}}
            if {$obj eq "loadless_port"} {return {bus\[0\]}}
            return $obj
        }
        proc get_property {obj prop} {return input}
        proc get_nets {args} {return {conn unused}}
        proc get_ports {args} {
            switch -- [lindex $args end] {
                * {return {connected_port loadless_port}}
                conn {return connected_port}
                unused {return loadless_port}
            }
        }
        proc get_pins {args} {
            if {[lindex $args end] eq "conn" && $::reported_count == 1} {return sink}
            return {}
        }
        proc db_conn {method} {return [expr {$::reported_count == 1}]}
        """,
    )
    block = _annotation_from(stdout, full_lists=True)
    names = ["bus[0]"] * reported_count

    assert block["annotation_complete"] is False
    assert block["unannotated_driver_count"] == reported_count
    assert block["loadless_input_driver_count"] == 0
    assert block["unannotated_driver_sample"] == names
    assert block["unannotated_driver_detail"] == [
        {"pin": name, "net_status": None, "net": None} for name in names
    ]
    assert block["full_lists"]["unannotated_drivers"]["names"] == names
    assert block["full_lists"]["unannotated_drivers"]["complete"] is True
    assert f"{reported_count} driver(s)" in block["annotation_warning"]


def test_two_instance_drivers_with_same_normalized_name_keep_gating(tmp_path):
    stdout = run_driver_evidence(
        tmp_path,
        r"""
        proc report_parasitic_annotation {args} {
            puts "Found 1 unannotated drivers."
            puts { ff[0]/Q}
        }
        proc get_ports {args} {return {}}
        proc get_pins {args} {
            if {[lindex $args 0] eq "-hierarchical"} {return {floating loaded sink}}
            return {loaded sink}
        }
        proc get_property {obj prop} {
            return [expr {$obj eq "sink" ? "input" : "output"}]
        }
        proc get_nets {args} {
            if {[lindex $args end] eq "floating"} {return {}}
            return connected
        }
        proc get_full_name {obj} {
            if {$obj eq "floating"} {return {ff\[0\]/Q}}
            if {$obj eq "loaded"} {return {ff[0]/Q}}
            return $obj
        }
        """,
    )
    block = _annotation_from(stdout)

    assert block["annotation_complete"] is False
    assert block["floating_driver_count"] == 0
    assert block["unannotated_driver_detail"] == [
        {"pin": "ff[0]/Q", "net_status": None, "net": None}
    ]


@_LIVE_ONLY
def test_live_engine_distinct_ports_with_same_reported_name_fail_strict_item_5(
    tmp_path,
):
    request = Path(write_fixture(tmp_path, "input_name_collision"))
    inputs = json.loads(request.read_text())
    inputs["spef_annotation_full_lists"] = True
    request.write_text(json.dumps(inputs))
    # Both nets display as bus[0], so the loadless net satisfies the loaded
    # net's name check. Omit the loaded net from the SPEF entirely because
    # even an empty *D_NET for it counts as partial annotation in OpenSTA.
    spef = Path(inputs["spef"])
    with spef.open("a") as stream:
        stream.write(
            r"""*D_NET bus\[0\] 10
*CONN
*P bus\[0\] I
*CAP
1 bus\[0\] 5
2 bus\[0\]:1 5
*RES
1 bus\[0\] bus\[0\]:1 40
*END
"""
        )
    block = run_sta(str(request), pdk_variant="sky130A")["spef_annotation"]

    assert (block["design_nets_annotated"], block["design_nets_total"]) == (4, 4)
    assert block["design_nets_exempt"] == 1
    assert block["reader_warning_count"] == 0
    assert block["delay_changed"] is True
    assert block["annotation_complete"] is False
    assert block["unannotated_driver_count"] == 1
    assert block["partially_unannotated_driver_count"] == 0
    assert block["loadless_input_driver_count"] == 0
    assert block["unannotated_driver_sample"] == ["bus[0]"]
    assert block["full_lists"]["unannotated_drivers"]["names"] == ["bus[0]"]
    assert block["full_lists"]["unannotated_drivers"]["complete"] is True
    envelope = {**STA_SINGLE_CORNER_CLEAN_ENVELOPE, "spef_annotation": block}
    item = _grade_sta_item_5(tmp_path, envelope, require_annotation_complete=True)
    assert item["status"] == "unmet"
    assert item["reason"] == "check_failed"
