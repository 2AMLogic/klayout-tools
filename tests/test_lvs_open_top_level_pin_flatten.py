"""A top-level pin whose subcircuit pins ``options.flatten_layout`` inlined
away is not ``pin.open`` (issue #9246).

``pin.open`` (issue #9194) reads the two compared top circuits after the
compare. A layout flatten removes every subcircuit pin from the layout top,
so a pin wired only through an abstracted (pin-only) cell read as open while
the reference -- keeping that cell through ``flatten_reference``'s keep list
-- was wired, and the entry blamed a cut wire that was not there. The check
now also receives the top-level pin names whose layout net touched a
subcircuit pin before the flatten, and leaves those alone where the
reference pin is wired that same way. Lives apart from
``test_lvs_open_top_level_pin.py`` to respect the file-size ratchet.
"""

from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace

import klayout.db as kdb
import pytest

import test_abstract_poly_abutment as apa
import test_lvs as base
import test_lvs_open_top_level_pin as open_pin
from klayout_tools.lvs import run_lvs
from klayout_tools.lvs_layout_stage import _resolve_layout_stage, _stack_normalise
from klayout_tools.lvs_pin_interface import (
    _open_pin_findings,
    _open_top_level_pin_findings,
    _subcircuit_wired_pin_names,
)
from klayout_tools.lvs_reference_stage import _read_reference_stage
from klayout_tools.lvs_run_options import _parse_lvs_run_options

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_OPEN = "pin.open"


# --------------------------------------------------------------------------- #
# The rule and the names it is given, on circuits built in memory
# --------------------------------------------------------------------------- #


def _rule(layout, reference, wired_before_flatten=None) -> list[dict]:
    """The rule on the two netlists' ``TOP`` circuits, as ``run_lvs`` hands
    them over once a layout flatten has left the layout's pin nets bare."""
    return _open_top_level_pin_findings(
        layout.circuit_by_name("TOP"),
        reference.circuit_by_name("TOP"),
        "match",
        subcircuit_wired_before_flatten=wired_before_flatten,
    )


def test_a_pin_wired_through_a_subcircuit_before_the_flatten_is_not_open():
    """The layout's ``IN`` stub and the reference's wired ``IN``: #9194's
    finding, unless ``IN`` was among the names whose net touched a
    subcircuit pin before the flatten."""
    layout = open_pin._top([("in", "STUB")], [])
    reference = open_pin._top([("IN", "IN")], [["IN", "X"]])

    assert _rule(layout, reference, {"IN"}) == []
    (entry,) = _rule(layout, reference)
    assert (entry["category"], entry["details"]) == (_OPEN, {"pin": "IN"})


@pytest.mark.parametrize(
    "wired_before_flatten", [None, set()], ids=["never-read", "nothing-to-spare"]
)
def test_without_a_name_to_spare_the_rule_is_unchanged(wired_before_flatten):
    """No names when the layout is not flattened; none when no top-level pin
    reached a subcircuit. Either way #9194's rule stands."""
    layout = open_pin._top([("in", "STUB")], [])
    reference = open_pin._top([("IN", "IN")], [["IN", "X"]])

    (entry,) = _rule(layout, reference, wired_before_flatten)

    assert entry["details"] == {"pin": "IN"}


def test_only_the_names_given_are_spared():
    """One run can hold both: ``IN`` lost its subcircuit pins to the flatten
    and ``CLK`` is a cut wire's labelled stub."""
    layout = open_pin._top([("IN", "I"), ("CLK", "C")], [])
    reference = open_pin._top([("IN", "I"), ("CLK", "C")], [["I", "X"], ["C", "Y"]])

    findings = _rule(layout, reference, {"IN"})

    assert [entry["details"] for entry in findings] == [{"pin": "CLK"}]


def test_the_names_are_the_top_pins_whose_net_touches_a_subcircuit_pin():
    """Read by the rule top-level pin anchoring uses: upper-cased, never a
    name declared twice, an unnamed pin or a repeated-label family, however
    well wired."""
    netlist = open_pin._top(
        [
            ("bus", "B"),
            ("OUT", "O"),
            ("DANGLE", "D"),
            ("PAD", "P"),
            ("PAD$1", "P"),
            ("TWIN", "T"),
            ("TWIN", "T2"),
            ("", "U"),
        ],
        [["B", "W"], ["W", "O"], ["P", "X"], ["T", "X"], ["T2", "X"], ["U", "X"]],
    )

    assert _subcircuit_wired_pin_names(netlist.circuit_by_name("TOP")) == {
        "BUS",
        "OUT",
    }


def test_a_device_terminal_does_not_put_a_pin_among_the_names(tmp_path):
    """Only what the flatten takes away counts: a terminal survives it, so a
    net wired through a device alone needs no sparing."""
    netlist = open_pin._read(
        tmp_path / "top.spice", ".subckt TOP IN OUT\nR1 IN OUT 1k\n.ends TOP\n"
    )

    assert _subcircuit_wired_pin_names(netlist.circuit_by_name("TOP")) == set()


@pytest.mark.parametrize(
    "reference_text",
    [
        ".subckt TOP IN OUT\nR1 IN OUT 1k\n.ends TOP\n",
        ".subckt BUF A Y\n.ends BUF\n.subckt TOP IN OUT\nR1 IN OUT 1k\n"
        "X1 IN FLOAT BUF\n.ends TOP\n",
    ],
    ids=["terminal", "terminal-and-stub-pin"],
)
def test_a_reference_pin_with_a_device_terminal_holds_the_layout_pin_to_it(
    tmp_path, reference_text
):
    """The excuse is like-for-like: a reference pin that reaches a device is
    wired the strong way, and a subcircuit pin the layout pin once touched
    does not spare it -- a layout flattened against a flat reference must
    reach a device as well."""
    layout = open_pin._read(
        tmp_path / "layout.spice", ".subckt TOP IN OUT\nR1 FLOAT OUT 1k\n.ends TOP\n"
    )
    reference = open_pin._read(tmp_path / "reference.spice", reference_text)

    findings = _rule(layout, reference, {"IN"})

    assert [entry["details"] for entry in findings] == [{"pin": "IN"}]


@pytest.mark.parametrize("engine", ["netgen", "klayout-runset"])
def test_no_engine_but_klayout_reads_the_circuits(engine):
    """``run_lvs``'s adapter takes the engine and the compare; the netgen and
    ``klayout-runset`` engines emit no ``pin.open``, so nothing is read."""
    assert _open_pin_findings(engine, None, None, None, {"IN"}) == []


def test_the_adapter_applies_the_rule_to_the_compare_for_the_klayout_engine():
    layout = open_pin._top([("in", "STUB")], [])
    reference = open_pin._top([("IN", "IN")], [["IN", "X"]])
    circuits = (layout.circuit_by_name("TOP"), reference.circuit_by_name("TOP"))
    compare = SimpleNamespace(status="match", mismatches=[])

    findings = _open_pin_findings("klayout", compare, *circuits, None)

    assert findings == _open_top_level_pin_findings(*circuits, "match")
    assert [entry["details"] for entry in findings] == [{"pin": "IN"}]
    assert _open_pin_findings("klayout", compare, *circuits, {"IN"}) == []


# --------------------------------------------------------------------------- #
# Through ``klt lvs``, from GDS
# --------------------------------------------------------------------------- #

#: #9149's array against a stub declaring a pin the layout cell lacks, every
#: instance binding both stub pins to ``BUS``: the top's only pin reaches the
#: four leaves and nothing else.
_EXTRA_STUB = (
    ".subckt LEAF WL EXTRA\n.ends LEAF\n.subckt PROBE BUS\n"
    + "".join(f"X{index} BUS BUS LEAF\n" for index in range(4))
    + ".ends PROBE\n"
)
_MATCHING_STUB = (
    ".subckt LEAF WL\n.ends LEAF\n.subckt PROBE BUS\n"
    + "".join(f"X{index} BUS LEAF\n" for index in range(4))
    + ".ends PROBE\n"
)
_FLATTENED_LAYOUT = {"flatten_layout": True, "flatten_reference": ["LEAF"]}


def _array_request(
    tmp_path, options: dict, *, reference_text: str = _EXTRA_STUB
) -> dict:
    gds = str(tmp_path / "array.gds")
    apa._write_array(gds, "abut")
    reference = tmp_path / "reference.spice"
    reference.write_text(reference_text)
    request = apa._array_request(gds, str(reference))
    request["options"] = options
    return request


def _cut_bus_gds(path) -> str:
    """The array with its ``BUS`` label moved onto an isolated poly pad: the
    pin keeps a labelled stub that touches nothing, and the four leaves hang
    on the unlabelled wordline they share."""
    apa._write_array(path, "abut")
    layout = kdb.Layout()
    layout.read(str(path))
    top = layout.top_cell()
    labels = top.shapes(layout.layer(30, 10))
    (label,) = [shape for shape in labels.each() if shape.text.string == "BUS"]
    labels.erase(label)
    labels.insert(kdb.Text("BUS", -1500, 250))
    top.shapes(layout.layer(30, 0)).insert(kdb.Box(-1700, 0, -1300, 500))
    layout.write(str(path))
    return str(path)


def _open_errors(report: dict) -> list[dict]:
    return [m for m in report["mismatches"] if m["category"] == _OPEN]


@pytest.mark.parametrize(
    ("flatten_reference", "reference_text", "status", "errors"),
    [
        (["LEAF"], _EXTRA_STUB, "mismatch", {"pin.unmatched": 1}),
        (True, _MATCHING_STUB, "match", {}),
    ],
    ids=["keep-list", "flat"],
)
def test_an_abstracted_cell_flattened_out_of_the_layout_leaves_no_open_pin(
    tmp_path, flatten_reference, reference_text, status, errors
):
    """`LEAF` is abstracted, so its layout circuit is pin-only: flattening it
    into `PROBE` would leave `BUS` with no subcircuit pin, which was read as a
    cut wire. With the reference flattened too the black box is kept (issue
    #12238): the run reports the stub pin the layout cell lacks, or a match
    where the pins agree, and carries no ``pin.open``."""
    request = _array_request(
        tmp_path,
        {"flatten_layout": True, "flatten_reference": flatten_reference},
        reference_text=reference_text,
    )

    report = run_lvs(json.dumps(request))

    assert report["status"] == status
    assert report["category_error_counts"] == errors
    assert _OPEN not in report["category_counts"]
    base._assert_lvs_report_conforms(report)


@pytest.mark.parametrize(
    "options",
    [{"flatten_reference": ["LEAF"]}, _FLATTENED_LAYOUT],
    ids=["hierarchical", "flattened"],
)
def test_a_cut_top_level_wire_is_still_open_beside_a_flattened_abstracted_cell(
    tmp_path, options
):
    """The stub a cut leaves touches nothing before the flatten either, so
    it is never among the names spared: `BUS` is reported with the layout
    flattened exactly as without."""
    gds = _cut_bus_gds(tmp_path / "array.gds")
    reference = tmp_path / "reference.spice"
    reference.write_text(_EXTRA_STUB)
    request = apa._array_request(gds, str(reference))
    request["options"] = options

    report = run_lvs(json.dumps(request))

    assert report["status"] == "mismatch"
    (entry,) = _open_errors(report)
    assert entry["severity"] == "error"
    assert entry["side"] == "layout"
    assert entry["net"] == {"layout": "BUS", "reference": "BUS"}
    assert entry["details"] == {"pin": "BUS"}
    base._assert_lvs_report_conforms(report)


def test_a_cut_pin_is_reported_next_to_a_pin_the_flatten_bared(tmp_path):
    """#9194's own cut-`IN` array with the layout flattened: `OUT` loses the
    `SC_BUF` pin it was wired through, `IN` was cut. Only `IN` is open."""
    gds = open_pin._open_pin_gds(tmp_path / "open.gds")

    report = open_pin._lvs(tmp_path, gds, flatten_layout=True)

    assert report["status"] == "mismatch"
    (entry,) = _open_errors(report)
    assert entry["details"] == {"pin": "IN"}
    assert entry["net"] == {"layout": "IN", "reference": "IN"}
    base._assert_lvs_report_conforms(report)


#: A hierarchical pre-extracted layout whose ``CHILD`` pin ``A`` drives
#: nothing inside the child -- a break inside the cell, past the top-level
#: wire -- against a reference that connects it.
_BROKEN_CHILD = (
    ".subckt CHILD A Y\n{resistor}\n.ends CHILD\n"
    ".subckt TOP BUS OUT\nX1 BUS OUT CHILD\n.ends TOP\n"
)


@pytest.mark.parametrize(
    ("flatten_reference", "errors"),
    [(True, {_OPEN: 1}), (["CHILD"], {"topology": 2})],
    ids=["flat", "keep-list"],
)
def test_a_break_inside_a_child_is_open_against_a_flat_reference(
    tmp_path, flatten_reference, errors
):
    """`BUS` reaches `CHILD`'s pin, so it is among the names read before the
    flatten. Flattened against a flat reference -- whose `BUS` reaches a
    device, where the comparer alone calls the run a match -- the layout pin
    is held to that and reported. Against a reference keeping `CHILD` it is
    wired the same weak way, and the hierarchy mismatch is the report."""
    (tmp_path / "layout.spice").write_text(
        _BROKEN_CHILD.format(resistor="R1 FLOAT Y 1k")
    )
    (tmp_path / "reference.spice").write_text(
        _BROKEN_CHILD.format(resistor="R1 A Y 1k")
    )
    request = {
        "layout": {"netlist": str(tmp_path / "layout.spice"), "top": "TOP"},
        "reference": {"netlist": str(tmp_path / "reference.spice"), "top": "TOP"},
        "options": {"flatten_layout": True, "flatten_reference": flatten_reference},
    }

    report = run_lvs(json.dumps(request))

    assert report["status"] == "mismatch"
    assert report["category_error_counts"] == errors
    base._assert_lvs_report_conforms(report)


# --------------------------------------------------------------------------- #
# Where the names come from
# --------------------------------------------------------------------------- #


def _opts(tmp_path, request: dict, **overrides):
    parsed = _parse_lvs_run_options(
        request, str(tmp_path), "klayout", request["layout"], request["reference"]
    )
    return replace(parsed, **overrides) if overrides else parsed


def test_no_names_are_read_unless_the_layout_will_be_flattened(tmp_path):
    request = _array_request(tmp_path, {"flatten_reference": ["LEAF"]})

    layout_stage = _resolve_layout_stage(
        request["layout"],
        request["reference"],
        str(tmp_path),
        _opts(tmp_path, request),
        False,
    )

    assert layout_stage.subcircuit_wired_pins is None


def _drive_the_deferred_flatten(tmp_path, options: dict):
    """The stages and then ``_stack_normalise``, as ``run_lvs`` drives them
    under ``options.normalize_stacks``. That option needs a FinFET deck, so it
    is switched on over the parsed options of the planar array."""
    request = _array_request(tmp_path, options)
    opts = _opts(tmp_path, request, normalize_stacks=True)
    flatten_warnings: list = []
    layout_stage = _resolve_layout_stage(
        request["layout"], request["reference"], str(tmp_path), opts, False
    )
    ref_stage = _read_reference_stage(
        request["reference"],
        request["layout"],
        str(tmp_path),
        opts,
        layout_stage.layout_netlist,
        layout_stage.layout_circuit_names,
        flatten_warnings,
        [],
        [],
        [],
        layout_abstracted_cells=layout_stage.layout_abstracted_cells,
    )
    netlists = (layout_stage.layout_netlist, ref_stage.reference_netlist)

    assert all(netlist.circuit_by_name("LEAF") is not None for netlist in netlists)
    _stack_normalise(netlists, request, opts, flatten_warnings)
    return layout_stage, netlists


@pytest.mark.parametrize(
    "options",
    [
        _FLATTENED_LAYOUT,
        {"flatten_layout": True, "flatten_reference": True},
        {"flatten_layout": True},
    ],
    ids=["keep-list", "true", "layout-only"],
)
def test_the_deferred_flatten_keeps_the_black_boxes(tmp_path, options):
    """Issues #12238 and #12245 on the ``normalize_stacks`` path: the deferred
    flattens keep `LEAF` on both sides, so `BUS` stays wired through its
    instances and needs no #9246 snapshot."""
    layout_stage, netlists = _drive_the_deferred_flatten(tmp_path, options)

    assert layout_stage.subcircuit_wired_pins is None
    for netlist in netlists:
        assert netlist.circuit_by_name("LEAF") is not None
        top = netlist.circuit_by_name("PROBE")
        assert sum(1 for _ in top.each_subcircuit()) == 4
    assert (
        _open_top_level_pin_findings(
            netlists[0].circuit_by_name("PROBE"),
            netlists[1].circuit_by_name("PROBE"),
            "mismatch",
        )
        == []
    )


def test_the_names_are_read_before_the_flatten_the_stage_defers(
    tmp_path, monkeypatch
):
    """With ``options.normalize_stacks`` the layout flatten waits for
    ``_stack_normalise``, which runs once the stage has returned. The names
    are read before the stage returns -- as its other pre-flatten snapshots
    are -- and the deferred flatten leaves `BUS` bare just the same. A SPICE
    request's flatten keeps `LEAF` (issues #12238, #12245), so the keep is
    switched off here to have the layout flatten remove it."""
    monkeypatch.setattr(
        "klayout_tools.lvs_layout_stage.layout_keep", lambda *args: None
    )
    layout_stage, netlists = _drive_the_deferred_flatten(
        tmp_path, {"flatten_layout": True}
    )

    assert layout_stage.subcircuit_wired_pins == {"BUS"}
    assert layout_stage.layout_netlist.circuit_by_name("LEAF") is None

    layout_top, reference_top = (
        netlist.circuit_by_name("PROBE") for netlist in netlists
    )
    spared = _open_top_level_pin_findings(
        layout_top,
        reference_top,
        "mismatch",
        subcircuit_wired_before_flatten=layout_stage.subcircuit_wired_pins,
    )

    assert spared == []
    (entry,) = _open_top_level_pin_findings(layout_top, reference_top, "mismatch")
    assert entry["details"] == {"pin": "BUS"}
