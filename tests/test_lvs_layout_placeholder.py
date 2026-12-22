"""The layout-side placeholder exclusion for ``klt lvs`` (issue #9361): the
#1907 exclusion, applied to a ``0`` that a ``layout.form: "subckt-call"``
conversion wrote.

A Magic-style resistor call, converted with ``layout.device_map`` to the
schematic's class and reconciled with ``reference.device_bulk``, pairs with an
ideal ``R1 a b 300k`` card by topology -- and the conversion's literal ``0``
then met the schematic's real value as a ``device.property`` error no
``options.parameter_tolerance`` can absorb. The exclusion takes that ``0``
out when every layout instance of the class reads ``0``, and says so with a
``side: "layout"`` ``device.placeholder_value`` entry. A coincidental ``0``
beside a real value stays in the compare.

The fixtures and request helpers are shared with
``tests/test_lvs_device_class_pairs.py``
(``helpers/lvs_ideal_passive_fixtures.py``).
"""

from __future__ import annotations

import json
from pathlib import Path

import lvs_tmp_repo
from helpers.lvs_ideal_passive_fixtures import (
    IDEAL_RESISTOR_REFERENCE,
    RESISTOR_CALL_LAYOUT,
)
from helpers.lvs_ideal_passive_fixtures import entries as _entries
from helpers.lvs_ideal_passive_fixtures import property_names as _property_names
from helpers.lvs_ideal_passive_fixtures import request as _request
from helpers.lvs_ideal_passive_fixtures import run as _run
from klayout_tools.lvs import run_lvs
from test_lvs import (
    _NETGEN_MATCH_LOG,
    _NETGEN_STDOUT_BANNER,
    _stub_netgen_which,
    fake_completed,
)
from test_lvs_layout_form_netgen import validate_schema

tmp_path = lvs_tmp_repo.tmp_path  # pytest collects the fixture by module-level name


def _stub_netgen_lvs(monkeypatch, setups: list[str]) -> None:
    """Stub netgen's own ``-batch lvs`` call to report a clean match, handing
    the generated setup file's text to ``setups`` before its work directory
    is removed. Any other ``subprocess.run`` caller (the provenance code's
    ``git``) still reaches the real one."""
    from klayout_tools import lvs_netgen

    real_run = lvs_netgen.subprocess.run

    def fake_run(cmd, *args, **kwargs):
        if cmd[1:3] != ["-batch", "source"]:
            return real_run(cmd, *args, **kwargs)
        script = Path(cmd[-1])
        setups.append(script.with_name("klt_setup.tcl").read_text())
        script.with_name("comp.out").write_text(_NETGEN_MATCH_LOG)
        script.with_name("pins.tsv").touch()
        return fake_completed(_NETGEN_STDOUT_BANNER)

    _stub_netgen_which(monkeypatch)
    monkeypatch.setattr(lvs_netgen.subprocess, "run", fake_run)


def test_layout_placeholder_exclusion_is_what_takes_the_value_out(
    tmp_path, monkeypatch
):
    """Negative control: the baseline the issue reports, reached by switching
    the exclusion off -- with the class and terminal already reconciled by
    hand, the layout conversion's ``0`` is compared as a real value, and the
    drawn geometry against the ideal card's."""
    from klayout_tools import lvs_klayout_compare

    monkeypatch.setattr(
        lvs_klayout_compare,
        "_apply_layout_placeholder_values",
        lambda *args, **kwargs: [],
    )

    report = _run(tmp_path, RESISTOR_CALL_LAYOUT, IDEAL_RESISTOR_REFERENCE)

    assert report["status"] == "mismatch"
    assert _property_names(report) == {"r", "l_um", "w_um"}
    assert not _entries(report, "device.placeholder_value")


def test_case_b_layout_placeholder_matches_with_a_topology_only_scope(tmp_path):
    report = _run(
        tmp_path,
        RESISTOR_CALL_LAYOUT,
        IDEAL_RESISTOR_REFERENCE,
        compare_parameters={"RES": []},
    )

    assert report["status"] == "match", report["mismatches"]
    assert report["error_count"] == 0
    assert not _property_names(report)
    validate_schema(report)
    assert {e["category"] for e in report["mismatches"]} == {
        "device.bulk_reconciled",
        "device.placeholder_value",
        "device.parameter_excluded",
        "device.geometry_not_compared",
    }


def test_case_b_layout_placeholder_matches_on_its_own(tmp_path):
    """The exclusion alone closes case B: with the placeholder ``0`` out of
    the compare the pair differs on nothing the comparer reads (a resistor's
    ``L``/``W`` are secondary), so the topology-only scope is not required."""
    report = _run(tmp_path, RESISTOR_CALL_LAYOUT, IDEAL_RESISTOR_REFERENCE)

    assert report["status"] == "match", report["mismatches"]
    assert report["error_count"] == 0
    assert not _property_names(report)
    assert {e["category"] for e in report["mismatches"]} == {
        "device.bulk_reconciled",
        "device.placeholder_value",
        "device.geometry_not_compared",
    }


def test_layout_placeholder_discloses_the_side_and_the_uncompared_values(tmp_path):
    report = _run(
        tmp_path,
        RESISTOR_CALL_LAYOUT,
        IDEAL_RESISTOR_REFERENCE,
        compare_parameters={"RES": []},
    )
    [placeholder] = _entries(report, "device.placeholder_value")

    assert placeholder["severity"] == "warning"
    assert placeholder["side"] == "layout"
    assert placeholder["device"] == {"layout": None, "reference": None, "class": "RES"}
    assert placeholder["details"] == {
        "parameter": "R",
        "device_kind": "resistor",
        "reference_devices": 1,
        "layout_devices": 1,
        "layout_values": [0.0],
        "placeholder_side": "layout",
        "reference_values": [300000.0],
    }
    assert 'request.layout.form: "subckt-call"' in placeholder["description"]
    assert "on all 1 layout instance(s)" in placeholder["description"]
    assert "(layout: 1 instance(s), R 0)" in placeholder["description"]


def test_layout_placeholder_leaves_the_geometry_scope_to_the_caller(tmp_path):
    """Naming ``L``/``W`` compares them: the drawn geometry against the ideal
    card's ``0`` is still a defect. Naming ``R`` keeps it in the scope, and
    the placeholder exclusion takes it out instead -- and says so."""
    geometry = _run(
        tmp_path,
        RESISTOR_CALL_LAYOUT,
        IDEAL_RESISTOR_REFERENCE,
        compare_parameters={"RES": ["L", "W"]},
    )
    assert geometry["status"] == "mismatch"
    assert _property_names(geometry) == {"l_um", "w_um"}

    value_only = _run(
        tmp_path,
        RESISTOR_CALL_LAYOUT,
        IDEAL_RESISTOR_REFERENCE,
        compare_parameters={"RES": ["R"]},
    )
    assert value_only["status"] == "match", value_only["mismatches"]
    assert not _property_names(value_only)
    assert {e["category"] for e in value_only["mismatches"]} == {
        "device.bulk_reconciled",
        "device.placeholder_value",
        "device.geometry_not_compared",
    }
    [coverage] = value_only["device_parameter_coverage"]
    assert coverage["compared"] == []
    assert {p["parameter"]: p["reason"] for p in coverage["not_compared"]} == {
        "R": "placeholder_value",
        "L": "secondary",
        "W": "secondary",
        "A": "secondary",
        "P": "secondary",
    }


def test_layout_placeholder_is_scoped_to_an_all_zero_class(tmp_path):
    """The correctness guardrail: a converted ``0`` next to a hand-written
    card of the same class carrying a real value is not the conversion's
    placeholder, so the class's value compare is left exactly as it was."""
    layout = dict(RESISTOR_CALL_LAYOUT)
    layout["netlist"] = RESISTOR_CALL_LAYOUT["netlist"].replace(
        ".ends", "R2 B VSS VSS 5k RES L=1U W=1U\n.ends"
    )
    reference = dict(IDEAL_RESISTOR_REFERENCE)
    reference["netlist"] = reference["netlist"].replace(".ends", "R2 B VSS 5k\n.ends")

    report = _run(tmp_path, layout, reference)

    # The layout ``0`` is back in the compare, and nothing else is asserted:
    # the ordinary compare reports the resulting defect.
    assert report["status"] == "mismatch"
    assert report["error_count"] > 0
    assert not _entries(report, "device.placeholder_value")


def test_layout_placeholder_matches_a_reference_placeholder(tmp_path):
    """Both sides converted: each discloses its own placeholder class."""
    layout = dict(RESISTOR_CALL_LAYOUT)
    layout["netlist"] = (
        ".subckt res_net A B VSS\n"
        "X1 A B VSS sky130_fd_pr__res_high_po_0p35 l=1u w=1u\n"
        ".ends\n"
    )
    reference = {
        "netlist": (
            ".subckt res_net A B VSS\n"
            "XR1 A B sky130_fd_pr__res_xhigh_po l=1u w=1u\n"
            ".ends\n"
        ),
        "top": "res_net",
        "form": "subckt-call",
        "deck": "sky130",
        "device_map": {
            "sky130_fd_pr__res_xhigh_po": {"kind": "resistor", "class": "RES"}
        },
        "device_bulk": {"RES": "VSS"},
    }

    report = _run(tmp_path, layout, reference)

    assert report["status"] == "match", report["mismatches"]
    assert {e["side"] for e in _entries(report, "device.placeholder_value")} == {
        "layout",
        "reference",
    }


def test_a_plain_element_layout_zero_is_still_compared(tmp_path):
    """The exclusion is proven by a conversion, never by a coincidental zero:
    a plain-element layout's real ``0`` stays in the compare."""
    report = _run(
        tmp_path,
        {"netlist": ".subckt res_net A B\nR1 A B 0 res_x\n.ends\n", "top": "res_net"},
        {
            "netlist": ".subckt res_net A B\nR1 A B 120k res_x\n.ends\n",
            "top": "res_net",
        },
    )

    assert report["status"] == "mismatch"
    assert not _entries(report, "device.placeholder_value")


def test_layout_placeholder_is_excluded_on_netgen_too(tmp_path, monkeypatch):
    """The netgen branch carries the proven exclusion into its generated setup
    the same way it does a reference-side one."""
    setups: list[str] = []
    _stub_netgen_lvs(monkeypatch, setups)
    layout = {
        "netlist": (
            ".subckt res_net A B\nXR1 A B sky130_fd_pr__res_xhigh_po l=1u w=1u\n.ends\n"
        ),
        "top": "res_net",
        "form": "subckt-call",
        "deck": "sky130",
        "device_map": {
            "sky130_fd_pr__res_xhigh_po": {"kind": "resistor", "class": "RES"}
        },
    }
    reference = {
        "netlist": ".subckt res_net A B\nR1 A B 120k\n.ends\n",
        "top": "res_net",
    }
    request = json.loads(_request(layout, reference, tmp_path))
    request["engine"] = "netgen"

    report = run_lvs(json.dumps(request))

    # One `property ... delete` per side's class, both naming the same pair.
    [setup] = setups
    assert "property [list -circuit1 RES] delete value" in setup
    assert "property [list -circuit2 RES] delete value" in setup
    (placeholder,) = _entries(report, "device.placeholder_value")
    assert placeholder["side"] == "layout"


def test_netgen_direct_source_route_writes_no_layout_exclusion(tmp_path, monkeypatch):
    """The direct-source route (issue #8306) hands Netgen the original ``X``
    cards, whose classes are the PDK subcircuit names a converted class never
    reaches, so the layout placeholder is not turned into a ``property ...
    delete`` there: the run script keeps the caller's own setup."""
    from klayout_tools import lvs_netgen
    from test_lvs_layout_form_netgen import (
        BUF_LAYOUT,
        MINI_NETGEN_SETUP,
        _buf_gate_request,
    )

    scripts: list[str] = []
    real_run = lvs_netgen.subprocess.run

    def fake_run(cmd, *args, **kwargs):
        if cmd[1:3] != ["-batch", "source"]:
            return real_run(cmd, *args, **kwargs)
        script = Path(cmd[-1])
        scripts.append(script.read_text())
        script.with_name("comp.out").write_text(_NETGEN_MATCH_LOG)
        script.with_name("pins.tsv").touch()
        return fake_completed(_NETGEN_STDOUT_BANNER)

    _stub_netgen_which(monkeypatch)
    monkeypatch.setattr(lvs_netgen.subprocess, "run", fake_run)
    layout = BUF_LAYOUT.replace(
        "Xbuf VGND VPWR X A VPWR VGND sky130_fd_sc_hd__buf_1\n",
        "Xbuf VGND VPWR X A VPWR VGND sky130_fd_sc_hd__buf_1\n"
        "XR1 A VGND sky130_fd_pr__res_xhigh_po l=1u w=1u\n",
    )
    request, _library = _buf_gate_request(
        tmp_path, engine="netgen", layout_text=layout, setup=MINI_NETGEN_SETUP
    )

    report = run_lvs(json.dumps(request))

    (source_script,) = [s for s in scripts if "klt_find_cell" in s]
    lvs_line = next(
        line
        for line in source_script.splitlines()
        if line.startswith("set results [lvs ")
    )
    assert "setup.tcl" in lvs_line
    assert "klt_setup.tcl" not in lvs_line
    assert not _entries(report, "device.placeholder_value")
