"""Issue #11284: ``engine: "klayout-runset"`` accepts ``reference.form:
"gate-level-verilog"``.

The Verilog is converted exactly as the ``klayout`` engine converts it (each
library cell a signal-only pin stub) and staged for the runset, so a process
with no curated extraction deck can compare a routed digital block through its
own runset and still get an instance-level ``power_connectivity`` verdict --
provided the runset keeps the named cells as subcircuits with supply pins.
Reuses the ``test_lvs_klayout_runset`` fake-klayout rig: the fake runset's
extracted netlist is given that hierarchical shape, and the reference it
reads is the staged conversion. The real binary and a real runset are
exercised in ``test_lvs_runset_gate_level_runset``.
"""

from __future__ import annotations

import hashlib
import json

import pytest

import lvs_tmp_repo
import test_lvs_klayout_runset as base
from helpers import lvs_runset_fixtures as fx
from klayout_tools import lvs, runset_launch
from klayout_tools.lvs import LvsError, rerun_lvs_report, run_lvs

tmp_path = lvs_tmp_repo.tmp_path  # pytest collects the fixture by module-level name
fake_klayout = base.fake_klayout  # pytest collects the fixture by module-level name

_EXPECTED = {"power_connectivity": {"expected_nets": {"vpwr": "VPWR", "vgnd": "VGND"}}}


def _request(tmp_path, fake_klayout, *, verilog=fx.GATE_LEVEL_VERILOG, **extra):
    """The fixture GDS holds a transistor the Verilog cannot describe: the
    fake runset extracts none, as an abstract-cell stream has none."""
    fake_klayout["extract"] = False
    fake_klayout["netlist_options"]["configure_netlists"] = fx.shape_abstract_cell
    return json.loads(fx.gate_level_request(tmp_path, verilog=verilog, **extra))


def _flat_request(tmp_path, fake_klayout, **extra):
    """The runset extracts flat: no named cell, so no supply pin to walk."""
    fake_klayout["extract"] = False
    return fx.gate_level_request(tmp_path, **extra)


def _staged(fake_klayout, request):
    """Run ``request``, returning the report and the schematic text the
    runset was handed."""
    seen = {}
    real = runset_launch.run_runset

    def spy(**kw):
        seen.setdefault("texts", []).append(open(kw["reference"]).read())
        return real(**kw)

    runset_launch.run_runset = spy
    try:
        return run_lvs(json.dumps(request)), seen
    finally:
        runset_launch.run_runset = real


def _power(report):
    return report["power_connectivity"]


def test_matching_runset_reports_match_and_grades_power(tmp_path, fake_klayout):
    report, seen = _staged(fake_klayout, _request(tmp_path, fake_klayout))
    assert report["status"] == "match", report["mismatches"]
    assert not [m for m in report["mismatches"] if m["severity"] == "error"]
    assert _power(report)["status"] == "match"
    assert _power(report)["power_pins"] == ["VGND", "VPWR"]
    assert _power(report)["instance_count"] == 1
    # The compare paired the cell instance; no device exists on either side.
    assert report["coverage"]["checked"] == ["INV"]
    assert report["coverage"]["compared_cell_types"] == ["INV"]
    assert report["coverage"]["nothing_checked"] is False
    assert report["device_census"]["layout"] == {}
    # The runset read the conversion: a signal-only stub and a positional call.
    (text,) = seen["texts"]
    assert ".SUBCKT INV A Y\n.ENDS INV" in text
    assert "Xu_inv a y INV" in text
    assert "VPWR" not in text
    # The caller's Verilog is untouched and still the echoed reference.
    assert (tmp_path / "top.v").read_text() == fx.GATE_LEVEL_VERILOG
    assert report["reference"] == str(tmp_path / "top.v")
    assert report["reference_conversion"] == {
        "form": "gate-level-verilog",
        "library": None,
        "pdk": None,
        "pdk_root": None,
        "pin_order_files": [{"path": "cells.sp", "scope": "repo"}],
    }
    (source,) = report["provenance"]["pin_order_sources"]
    assert source["library"] is None and source["cells"] == 1
    assert (
        source["sha256"]
        == hashlib.sha256((tmp_path / "cells.sp").read_bytes()).hexdigest()
    )
    assert report["provenance"]["pdk"] is None
    assert "reference_netlist_closure" not in report["environment"]


def test_keep_extracted_retains_hierarchical_netlist(tmp_path, fake_klayout):
    request = _request(tmp_path, fake_klayout, options={"keep_extracted": True})
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))

    report = run_lvs(str(path))
    destination = tmp_path / ".klt" / "lvs" / "TOP.spice"
    assert report["status"] == "match"
    assert report["environment"]["extracted_netlist"] == str(destination)
    assert "INV" in destination.read_text()
    assert report["options"] == {}
    (source,) = report["provenance"]["pin_order_sources"]
    assert (
        source["sha256"]
        == hashlib.sha256((tmp_path / "cells.sp").read_bytes()).hexdigest()
    )


@pytest.mark.parametrize("route", ["direct", "library-link", "include"])
def test_keep_extracted_protects_gate_level_pin_order_inputs(
    tmp_path, fake_klayout, route
):
    request = _request(tmp_path, fake_klayout, options={"keep_extracted": True})
    destination = tmp_path / ".klt" / "lvs" / "TOP.spice"
    destination.parent.mkdir(parents=True)
    content = fx.GATE_LEVEL_PIN_ORDERS
    if route == "direct":
        request["reference"]["pin_order_files"] = [str(destination)]
    elif route == "library-link":
        root = tmp_path / "pdk_install"
        library = root / "sky130A/libs.ref/sky130_fd_sc_hd/spice/sky130_fd_sc_hd.spice"
        library.parent.mkdir(parents=True)
        (root / "sky130A/libs.tech").mkdir()
        library.symlink_to(destination)
        del request["reference"]["pin_order_files"]
        request["reference"].update(
            {"library": "sky130_fd_sc_hd", "pdk": "sky130A", "pdk_root": str(root)}
        )
    else:
        # The pin-order source's provenance also records its includes.
        with (tmp_path / "cells.sp").open("a") as handle:
            handle.write(".include .klt/lvs/TOP.spice\n.include missing.sp\n")
        content = "* included library text\n"
    destination.write_text(content)
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))

    with pytest.raises(LvsError, match="gate-level pin-order source"):
        run_lvs(str(path))

    assert destination.read_text() == content
    assert not list(destination.parent.glob(".retain-*"))


def test_changed_signal_connection_is_a_comparison_mismatch(tmp_path, fake_klayout):
    report, _ = _staged(
        fake_klayout,
        _request(tmp_path, fake_klayout, verilog=fx.GATE_LEVEL_VERILOG_CHANGED),
    )
    assert report["status"] == "mismatch"
    unmatched = [
        m["net"] for m in report["mismatches"] if m["category"] == "net.unmatched"
    ]
    assert {"layout": "y", "reference": None} in unmatched
    assert _power(report)["status"] == "match"  # the rails are still right


def _wrong_rail(layout, reference):
    fx.shape_abstract_cell(layout, reference, wrong_rail=True)


def test_wrong_rail_with_expected_nets_is_a_power_mismatch_only(tmp_path, fake_klayout):
    request = _request(tmp_path, fake_klayout, options=_EXPECTED)
    fake_klayout["netlist_options"]["configure_netlists"] = _wrong_rail
    report = run_lvs(json.dumps(request))
    assert report["status"] == "match", "the signal verdict is independent"
    power = _power(report)
    assert power["status"] == "mismatch"
    (finding,) = power["findings"]
    assert finding["rule"] == "power.unexpected_pin_net"
    assert (finding["pin"], finding["expected_net"]) == ("VPWR", "VPWR")
    assert finding["nets"] == [
        {
            "net": "VGND",
            "instance_count": 1,
            "instances": [{"circuit": "TOP", "instance": "U_INV", "cell": "INV"}],
            "instances_truncated": False,
        }
    ]
    assert power["expected_nets"] == {"VGND": "VGND", "VPWR": "VPWR"}
    assert power["unchecked_expected_pins"] == []
    assert report["options"] == _EXPECTED
    assert "power.unexpected_pin_net" not in report["category_counts"]


def test_one_wrong_instance_needs_expected_nets_to_be_named(tmp_path, fake_klayout):
    # The consistency rule compares instances of one pin name; a lone instance
    # on the wrong rail agrees with itself. Only expected_nets (above) catches
    # a design in which every instance is miswired the same way.
    request = _request(tmp_path, fake_klayout)
    fake_klayout["netlist_options"]["configure_netlists"] = _wrong_rail
    power = _power(run_lvs(json.dumps(request)))
    assert power["status"] == "match"
    assert power["findings"] == []


def test_flat_extraction_leaves_power_unchecked_with_a_reason(tmp_path, fake_klayout):
    report = run_lvs(_flat_request(tmp_path, fake_klayout))
    power = _power(report)
    assert power["status"] == "unchecked"
    assert power["reason"] == (
        "no subcircuit instance in the runset's extracted netlist declares a "
        "power/ground-named pin -- the extraction carries no instance-level "
        "power connectivity to check"
    )
    assert power["findings"] == []
    # Nothing was paired either: an empty compare is not a verdict.
    assert report["status"] == "mismatch"
    assert report["coverage"]["nothing_checked"] is True
    assert "coverage.no_devices_recognized" in report["category_counts"]


def test_invalid_verilog_is_refused_before_the_runset_launches(tmp_path, fake_klayout):
    request = _request(
        tmp_path,
        fake_klayout,
        verilog="module top (a, y);\n  assign y = ~a;\nendmodule\n",
    )
    with pytest.raises(LvsError, match="could not convert") as refused:
        run_lvs(json.dumps(request))
    assert "gate-level-verilog" in str(refused.value)
    assert str(tmp_path / "top.v") in str(refused.value)
    assert "cmd" not in fake_klayout


def test_pin_order_inputs_validate_like_the_klayout_engine(tmp_path, fake_klayout):
    request = _request(tmp_path, fake_klayout)
    request["reference"].pop("pin_order_files")
    with pytest.raises(LvsError, match="reference.library is required with form"):
        run_lvs(json.dumps(request))
    request["reference"]["pin_order_files"] = [str(tmp_path / "none.sp")]
    with pytest.raises(LvsError, match="pin_order_files entry not found"):
        run_lvs(json.dumps(request))
    request["reference"]["pin_order_files"] = [str(tmp_path / "top.v")]
    with pytest.raises(LvsError, match="has no resolvable pin order"):
        run_lvs(json.dumps(request))
    assert "cmd" not in fake_klayout


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ({"source_cards": {"I": "open"}}, "gate-level-verilog"),
        ({"ideal_passives": {"a": "b"}}, "not supported by engine"),
        ({"deck": "sky130"}, "not supported by engine"),
        ({"device_map": {"a": "b"}}, "not supported by engine"),
    ],
)
def test_spice_only_reference_keys_are_refused(tmp_path, fake_klayout, extra, message):
    request = _request(tmp_path, fake_klayout)
    request["reference"].update(extra)
    with pytest.raises(LvsError, match=message):
        run_lvs(json.dumps(request))
    assert "cmd" not in fake_klayout


def test_library_pin_orders_resolve_through_a_pdk_install(tmp_path, fake_klayout):
    """``reference.library`` with ``pdk``/``pdk_root`` resolves each cell's pin
    order from a PDK install exactly as on the ``klayout`` engine: the PDK is
    pinned in ``provenance.pdk``, the library file under the ``$PDK_ROOT``
    token, and ``--check --rerun`` resolves that token again."""
    root = tmp_path / "pdk_install"
    library = root / "sky130A/libs.ref/sky130_fd_sc_hd/spice/sky130_fd_sc_hd.spice"
    library.parent.mkdir(parents=True)
    (root / "sky130A/libs.tech").mkdir()
    library.write_text(".subckt sky130_fd_sc_hd__inv_1 A VPWR VGND Y\n.ends\n")
    request = _request(
        tmp_path,
        fake_klayout,
        verilog=fx.GATE_LEVEL_VERILOG.replace(
            "INV u_inv", "sky130_fd_sc_hd__inv_1 u_inv"
        ),
    )
    fake_klayout["netlist_options"]["configure_netlists"] = lambda layout, ref: (
        fx.shape_abstract_cell(layout, ref, cell="SKY130_FD_SC_HD__INV_1")
    )
    del request["reference"]["pin_order_files"]
    request["reference"].update(
        {"library": "sky130_fd_sc_hd", "pdk": "sky130A", "pdk_root": str(root)}
    )
    report, seen = _staged(fake_klayout, request)
    assert report["status"] == "match", report["mismatches"]
    assert _power(report)["status"] == "match"
    # Only the Verilog's own connections are carried, whatever the pin order.
    (text,) = seen["texts"]
    assert ".SUBCKT sky130_fd_sc_hd__inv_1 A Y" in text
    assert "Xu_inv a y sky130_fd_sc_hd__inv_1" in text
    assert report["provenance"]["pdk"]["name"] == "sky130A"
    (source,) = report["provenance"]["pin_order_sources"]
    assert source["library"] == "sky130_fd_sc_hd" and source["cells"] == 1
    token = "$PDK_ROOT/sky130A/libs.ref/sky130_fd_sc_hd/spice/sky130_fd_sc_hd.spice"
    assert source["path"] == token
    assert report["reference_conversion"] == {
        "form": "gate-level-verilog",
        "library": "sky130_fd_sc_hd",
        "pdk": "sky130A",
        "pdk_root": str(root),
        "pin_order_files": None,  # the library supplied every pin order
    }
    committed = tmp_path / "report.json"
    committed.write_text(json.dumps(report))
    result = rerun_lvs_report(str(committed))
    assert result["status"] == "match", result
    assert not result.get("drift"), result


def test_net_tie_hints_are_refused(tmp_path, fake_klayout):
    request = _request(
        tmp_path, fake_klayout, hints={"short_nets": {"nets": [["a", "y"]]}}
    )
    with pytest.raises(LvsError, match="request.hints.short_nets is not supported"):
        run_lvs(json.dumps(request))
    assert "cmd" not in fake_klayout


def test_differing_tops_rename_the_converted_copy_only(tmp_path, fake_klayout):
    request = _request(tmp_path, fake_klayout)
    request["layout"]["top"] = "LAYTOP"
    request["reference"]["top"] = "top"
    report, seen = _staged(fake_klayout, request)
    (text,) = seen["texts"]
    assert ".SUBCKT LAYTOP a y" in text
    assert ".ENDS LAYTOP" in text
    assert ".SUBCKT INV A Y" in text
    assert report["reference_top"] == "top"
    assert (tmp_path / "top.v").read_text() == fx.GATE_LEVEL_VERILOG


def test_escaped_module_name_is_echoed(tmp_path, fake_klayout):
    request = _request(
        tmp_path,
        fake_klayout,
        verilog=fx.GATE_LEVEL_VERILOG.replace("module top (", "module \\my$top ("),
    )
    report, seen = _staged(fake_klayout, request)
    assert report["reference_module_names"] == {"my$top": "my_top"}
    (text,) = seen["texts"]
    assert ".SUBCKT my_top a y" in text


@pytest.mark.parametrize("value", [False, True, _EXPECTED["power_connectivity"]])
def test_check_rerun_replays_the_verilog_and_power_options(
    tmp_path, fake_klayout, value
):
    request = _request(tmp_path, fake_klayout, options={"power_connectivity": value})
    report, _ = _staged(fake_klayout, request)
    replay = lvs._reconstruct_runset_request(report)
    assert replay["reference"] == {
        "netlist": str(tmp_path / "top.v"),
        "top": "TOP",  # the xref's spelling, as for a SPICE reference
        "form": "gate-level-verilog",
        "pin_order_files": [{"path": "cells.sp", "scope": "repo"}],
    }
    assert replay["options"] == {"power_connectivity": value}
    committed = tmp_path / "report.json"
    committed.write_text(json.dumps(report))
    result = rerun_lvs_report(str(committed))
    assert result["status"] == "match", result
    assert not result.get("drift"), result
    # The rerun re-converts the original Verilog file, never a staged copy:
    # editing it is drift in the compare, with the power option still applied.
    (tmp_path / "top.v").write_text(fx.GATE_LEVEL_VERILOG_CHANGED)
    result = rerun_lvs_report(str(committed))
    assert result["status"] == "drifted"
    assert "status" in {entry["field"] for entry in result["drift"]}
