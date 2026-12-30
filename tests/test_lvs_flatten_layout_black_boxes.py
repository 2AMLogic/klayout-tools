"""Issue #12209: ``options.flatten_layout`` keeps the layout's black boxes when
a gate-level reference is flattened too.

A pin-only circuit holds nothing to inline, so flattening it only deletes the
instance. With ``flatten_layout`` and ``flatten_reference`` both on, the layout
flatten deleted the abstracted cells, the reference flatten then had no layout
black box to keep a stub for, and two empty tops matched whatever the cells
were wired to -- or with a placement missing altogether.

The fixtures are #9935's (``test_lvs_flatten_reference_abstracted_stubs``).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import klayout.db as kdb
import pytest

import test_lvs_flatten_reference_abstracted_stubs as stubs
from klayout_tools.lvs import run_lvs
from klayout_tools.lvs_flatten import flatten_keeping, layout_keep
from klayout_tools.lvs_layout_stage import _stack_normalise
from lvs_composite_support import VERILOG, write_inputs

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_BOTH = {"flatten_layout": True, "flatten_reference": True}
_BUF_CALL = "X2 mid out VGND VPWR mylib__buf_1"
_KEPT_NOTE = "kept un-flattened: MYLIB__BUF_1, MYLIB__INV_1"

_TWO_BUFFERS = stubs._BLOCK.replace(
    "endmodule", "  mylib__buf_1 u3 (.A(in), .Y(out));\nendmodule"
)
_TWO_BUFFER_LAYOUT = stubs._LAYOUT.replace(
    _BUF_CALL, f"{_BUF_CALL}\nX3 in out VGND VPWR mylib__buf_1"
)
_MISWIRED_LAYOUT = stubs._LAYOUT.replace(_BUF_CALL, "X2 in out VGND VPWR mylib__buf_1")


def _wrapped(layout: str) -> str:
    """``layout`` with its top renamed ``block`` behind a one-instance wrapper."""
    return layout.replace(".subckt top ", ".subckt block ", 1) + (
        ".subckt top in mid out VPWR VGND\nXCORE in mid out VPWR VGND block\n.ends\n"
    )


def _lvs(
    tmp_path: Path,
    verilog: str = stubs._BLOCK,
    layout: str = stubs._LAYOUT,
    cells: str = stubs._LIBRARY,
    **options: Any,
) -> dict[str, Any]:
    options = {**_BOTH, **options}
    return stubs._lvs(tmp_path, verilog, "top", layout=layout, cells=cells, **options)


def _categories(report: dict[str, Any]) -> set[str]:
    return {m["category"] for m in report["mismatches"]}


#: Every spelling that flattens the reference; the glob matching nothing
#: "flattens everything (as ``true``)".
_REFERENCE_FLATTENS = [True, ["mylib__*"], ["nothing*"]]


@pytest.mark.parametrize("flatten_reference", _REFERENCE_FLATTENS)
@pytest.mark.parametrize(
    ("verilog", "layout"),
    [
        (_TWO_BUFFERS, stubs._LAYOUT),
        (stubs._BLOCK, _MISWIRED_LAYOUT),
        (_TWO_BUFFERS, _wrapped(stubs._LAYOUT)),
        (stubs._BLOCK, _wrapped(_MISWIRED_LAYOUT)),
    ],
    ids=["missing", "miswired", "wrapped-missing", "wrapped-miswired"],
)
def test_a_wrong_black_box_instance_is_a_mismatch(
    tmp_path, verilog, layout, flatten_reference
):
    report = _lvs(tmp_path, verilog, layout, flatten_reference=flatten_reference)

    assert report["status"] == "mismatch"
    assert report["error_count"] > 0


@pytest.mark.parametrize("flatten_reference", [True, ["mylib__*"]])
def test_a_complete_layout_matches_and_has_nothing_to_flatten(
    tmp_path, flatten_reference
):
    """A top over black boxes is as flat as the compare can take it, so no
    ``topology.flattened`` entry is raised for either side."""
    report = _lvs(
        tmp_path,
        _TWO_BUFFERS,
        _TWO_BUFFER_LAYOUT,
        flatten_reference=flatten_reference,
    )

    assert report["status"] == "match", report["mismatches"]
    assert report["error_count"] == 0
    assert stubs._flattened(report) == []
    assert report["power_connectivity"]["status"] == "match"


def test_a_layout_wrapper_is_still_collapsed_and_disclosed(tmp_path):
    report = _lvs(tmp_path, layout=_wrapped(stubs._LAYOUT))

    assert report["status"] == "match", report["mismatches"]
    assert report["error_count"] == 0
    (entry,) = stubs._flattened(report)
    assert entry["side"] == "layout"
    assert (
        "2 circuit(s) were collapsed into 1 top-level circuit(s)"
        in entry["description"]
    )
    assert _KEPT_NOTE in entry["description"]


_TAP_CELL = ".subckt mylib__tap_1 VGND VPWR\n.ends\n"


@pytest.mark.parametrize(
    ("nodes", "power"), [("VGND VPWR", "match"), ("VPWR VPWR", "mismatch")]
)
def test_a_supply_only_black_box_is_graded_then_pruned(tmp_path, nodes, power):
    """A tap black box gets what it gets without the flatten: its supply pins
    are checked, then the power-only prune removes it before the compare."""
    layout = stubs._LAYOUT.replace(_BUF_CALL, f"{_BUF_CALL}\nX9 {nodes} mylib__tap_1")

    report = _lvs(tmp_path, layout=layout + _TAP_CELL, cells=stubs._LIBRARY + _TAP_CELL)

    assert report["status"] == "match", report["mismatches"]
    assert report["power_connectivity"]["status"] == power
    assert "topology.power_only_pruned" in _categories(report)


def test_a_cut_wire_inside_a_layout_wrapper_is_an_open_pin(tmp_path):
    """``in`` reaches the wrapped block's pin and nothing inside it. Its net
    touches a subcircuit pin before the flatten, which used to excuse it
    (issue #9246); with the black boxes kept, a pin bare afterwards is cut."""
    cut = stubs._LAYOUT.replace("X1 in mid", "X1 n1 mid")

    report = _lvs(tmp_path, layout=_wrapped(cut))

    assert report["status"] == "mismatch"
    (entry,) = [m for m in report["mismatches"] if m["category"] == "pin.open"]
    assert entry["details"] == {"pin": "IN"}


@pytest.mark.parametrize("flatten_layout", [False, True])
def test_the_flatten_layout_advice_is_not_repeated(tmp_path, flatten_layout):
    """Black boxes named unlike the reference cells leave a hierarchical
    layout against a single reference circuit. Advising ``flatten_layout`` is
    for the run that has not set it. The drawn device keeps the layout from
    reading as wholly abstracted, so the unpaired reference stubs flatten."""
    layout = stubs._LAYOUT.replace("mylib__", "other__").replace(
        "X1 in mid", "M1 out in VGND VGND nfet W=1U L=0.15U\nX1 in mid"
    )

    report = _lvs(tmp_path, layout=layout, flatten_layout=flatten_layout)

    assert report["status"] == "mismatch"
    advised = "topology.hierarchy_mismatch" in _categories(report)
    assert advised is not flatten_layout


def test_the_deferred_flatten_keeps_the_black_boxes_too(tmp_path):
    """With ``options.normalize_stacks`` the flatten is ``_stack_normalise``'s."""
    layout = stubs._read(tmp_path, "layout.spice", _wrapped(stubs._LAYOUT))
    reference = stubs._converted_reference(tmp_path)
    request = {
        "layout": {"top": "top"},
        "reference": stubs._GATE_LEVEL_REQUEST["reference"],
    }

    _stack_normalise((layout, reference), request, stubs._opts(flatten_layout=True), [])

    for netlist, top in ((layout, "TOP"), (reference, "WRAPPER")):
        assert {c.name for c in netlist.each_circuit()} == {top, *stubs._STUBS}
        calls = netlist.circuit_by_name(top).each_subcircuit()
        assert {sc.circuit_ref().name for sc in calls} == stubs._STUBS


@pytest.mark.parametrize(
    ("verilog", "status"),
    [
        (VERILOG, "match"),
        (
            VERILOG.replace(
                "endmodule", "  mylib__inv_1 u2 (.A(a), .Y(y));\nendmodule"
            ),
            "mismatch",
        ),
    ],
    ids=["complete", "missing"],
)
def test_a_composite_reference_keeps_the_black_boxes(tmp_path, verilog, status):
    request = write_inputs(tmp_path, verilog=verilog)
    request["options"] = _BOTH

    report = run_lvs(json.dumps(request))

    assert report["status"] == status, report["mismatches"]


def _circuit(netlist: kdb.Netlist, name: str, *nets: str) -> kdb.Circuit:
    """A pin-only circuit with one pin per entry of ``nets``."""
    circuit = kdb.Circuit()
    circuit.name = name
    netlist.add(circuit)
    by_name: dict[str, kdb.Net] = {}
    for index, net in enumerate(nets):
        pin = circuit.create_pin(f"p{index}")
        by_name.setdefault(net, circuit.create_net(f"{net}{index}"))
        circuit.connect_pin(pin, by_name[net])
    return circuit


def test_only_instantiated_black_boxes_are_kept():
    netlist = kdb.Netlist()
    top = _circuit(netlist, "TOP", "a")
    # A cell name with glob metacharacters is kept literally.
    called = [
        _circuit(netlist, "RAM[1]", "a", "y"),
        _circuit(netlist, "FEED", "a", "a"),
        _circuit(netlist, "PINLESS"),
    ]
    for circuit in called:
        top.create_subcircuit(circuit)
    _circuit(netlist, "UNCALLED", "a")
    reference_spec = {"form": "gate-level-verilog"}

    keep = layout_keep(netlist, reference_spec, True)
    flatten_keeping(netlist, keep)

    assert {c.name for c in netlist.each_circuit()} == {"TOP", "RAM[1]", "UNCALLED"}


@pytest.mark.parametrize(
    ("reference_spec", "flatten_reference", "kept"),
    [
        ({"form": "gate-level-verilog"}, True, True),
        ({"gate_level_verilog": ["a.v"]}, ["a*"], True),
        ({"form": "gate-level-verilog"}, False, False),
        ({"form": "subckt-call"}, True, True),
        ({}, True, True),
        # Issue #12245: a SPICE reference's layout keeps them on its own.
        ({}, [], True),
    ],
    ids=[
        "gate-level",
        "composite",
        "reference-kept",
        "subckt-call",
        "default",
        "empty-list",
    ],
)
def test_which_requests_keep_the_black_boxes(reference_spec, flatten_reference, kept):
    netlist = kdb.Netlist()
    top = _circuit(netlist, "TOP", "a")
    top.create_subcircuit(_circuit(netlist, "LEAF", "a"))

    keep = layout_keep(netlist, reference_spec, flatten_reference)

    assert keep == ({"LEAF"} if kept else None)
