"""A reference-stub pin an abstracted cell lacks is a ``klt lvs`` mismatch
(issue #9149), also when both netlists are flattened (issue #9160).

The four-leaf array is ``test_abstract_poly_abutment``'s fixture.
"""

from __future__ import annotations

import json
from dataclasses import replace

import klayout.db as kdb
import pytest

from klayout_tools.lvs import run_lvs
from klayout_tools.lvs_base import CATEGORY_PIN_UNMATCHED
from klayout_tools.lvs_layout_stage import _resolve_layout_stage, _stack_normalise
from klayout_tools.lvs_pin_interface import (
    _abstract_cell_pin_findings,
    _CellPins,
    _declared_cell_pins,
)
from klayout_tools.lvs_reference_stage import _read_reference_stage
from klayout_tools.lvs_run_options import _parse_lvs_run_options
from test_abstract_poly_abutment import _write_array


def _pin_only_netlist(pins_by_circuit):
    """Pin-only circuits, the shape `--abstract-cells` writes for a cell."""
    netlist = kdb.Netlist()
    for name, pins in pins_by_circuit.items():
        circuit = kdb.Circuit()
        circuit.name = name
        for pin in pins:
            circuit.create_pin(pin)
        netlist.add(circuit)
    return netlist


def _findings(layout_pins, reference_pins, cells=("LEAF",)):
    return _abstract_cell_pin_findings(
        _pin_only_netlist(layout_pins),
        _pin_only_netlist(reference_pins),
        [{"cell": cell} for cell in cells],
    )


def _leaf(names):
    return next(name for name in names if name.upper() == "LEAF")


@pytest.mark.parametrize(
    ("layout_pins", "reference_pins", "absent"),
    [
        ({"LEAF": ("WL",)}, {"LEAF": ("WL", "EXTRA")}, ["EXTRA"]),
        ({"LEAF": ("WL", "EXTRA2")}, {"LEAF": ("WL",)}, []),
        ({"LEAF": ("WL", "X2")}, {"LEAF": ("WL", "EXTRA")}, []),
        ({"leaf": ("Wl", "Extra")}, {"LEAF": ("WL", "EXTRA")}, []),
        ({"LEAF": ("WL",)}, {"LEAF": ("WL", "WL")}, ["WL"]),
        ({"LEAF": ("WL", "X2")}, {"LEAF": ("WL", "A", "B")}, ["A", "B"]),
        ({"LEAF": ()}, {"LEAF": ("A",)}, ["A"]),
        (
            {"LEAF": ("WL",), "OTHER": ("A",)},
            {"LEAF": ("WL", "EXTRA"), "OTHER": ("A", "B")},
            ["EXTRA"],
        ),
    ],
    ids=[
        "extra-pin",
        "layout-only-extra-pin",
        "equal-count-renamed",
        "case-insensitive",
        "repeated-pin-name",
        "rename-plus-extra",
        "layout-cell-pinless",
        "only-abstracted-cells",
    ],
)
def test_findings_name_the_pins_the_layout_cell_lacks(
    layout_pins, reference_pins, absent
):
    """One ``pin.unmatched`` error per reference stub pin the abstracted
    cell's layout circuit lacks, by name and without regard to case. A
    layout cell declaring more pins, an equal count under other names, and a
    circuit the request did not abstract are all left alone."""
    findings = _findings(layout_pins, reference_pins)

    assert [
        (finding["category"], finding["severity"], finding["side"])
        for finding in findings
    ] == [(CATEGORY_PIN_UNMATCHED, "error", "reference")] * len(absent)
    assert [finding["net"] for finding in findings] == [
        {"layout": None, "reference": pin} for pin in absent
    ]
    assert [finding["circuit"] for finding in findings] == [
        {"layout": _leaf(layout_pins), "reference": _leaf(reference_pins)}
        for _ in absent
    ]
    assert [finding["details"] for finding in findings] == [
        {
            "layout_pins": list(layout_pins[_leaf(layout_pins)]),
            "reference_pins": list(reference_pins[_leaf(reference_pins)]),
        }
        for _ in absent
    ]


def test_findings_need_the_cell_on_both_sides():
    """Nothing is read off the compared netlists for a cell either one
    lacks, or for a request that abstracted nothing."""
    layout = _pin_only_netlist({"LEAF": ("WL",)})
    reference = _pin_only_netlist({"LEAF": ("WL", "EXTRA")})
    empty = _pin_only_netlist({})
    cells = [{"cell": "LEAF"}]

    assert _abstract_cell_pin_findings(layout, empty, cells) == []
    assert _abstract_cell_pin_findings(empty, reference, cells) == []
    assert _abstract_cell_pin_findings(layout, reference, []) == []


_CELLS = [{"cell": "LEAF"}]
#: What the two stages saw of `LEAF` before their flatten: issue #9160.
_SNAPSHOTS = (
    {"LEAF": _CellPins("LEAF", ["WL"])},
    {"LEAF": _CellPins("leaf", ["WL", "EXTRA"])},
)
#: A netlist once the flatten has inlined every leaf: the top alone.
_FLATTENED = {"PROBE": ()}


def test_declared_cell_pins_snapshots_only_the_abstracted_cells():
    """The snapshot keeps each abstracted cell's name as its netlist spells
    it and its pins in declaration order, keyed without regard to case; it
    reads only the circuits it is given and is empty for a request that
    abstracted nothing."""
    netlist = _pin_only_netlist(
        {"LEAF": ("WL", "EXTRA"), "leaf2": ("B", "A"), "OTHER": ("X",)}
    )

    circuits = list(netlist.each_circuit())

    assert _declared_cell_pins(circuits, [{"cell": "leaf"}]) == {
        "LEAF": _CellPins("LEAF", ["WL", "EXTRA"])
    }
    assert _declared_cell_pins(circuits, [{"cell": "LEAF"}, {"cell": "Leaf2"}]) == {
        "LEAF": _CellPins("LEAF", ["WL", "EXTRA"]),
        "LEAF2": _CellPins("leaf2", ["B", "A"]),
    }
    assert _declared_cell_pins(circuits, []) == {}
    # Only the circuits it is given are read, whichever they are.
    assert _declared_cell_pins(circuits[1:], [{"cell": "LEAF"}]) == {}


def test_a_cell_both_flattens_removed_is_read_from_the_snapshots():
    """Issue #9160: once both flattens have removed the cell from the two
    netlists the compare saw, its declared pins come from the snapshots
    instead, and the entry is the one the retained stub yields: spelled as
    each side spelled it before the flatten."""
    flattened = _pin_only_netlist(_FLATTENED)

    findings = _abstract_cell_pin_findings(
        flattened, flattened, _CELLS, pre_flatten=_SNAPSHOTS
    )

    assert [(f["net"], f["circuit"], f["details"]) for f in findings] == [
        (
            {"layout": None, "reference": "EXTRA"},
            {"layout": "LEAF", "reference": "leaf"},
            {"layout_pins": ["WL"], "reference_pins": ["WL", "EXTRA"]},
        )
    ]
    assert findings[0]["category"] == CATEGORY_PIN_UNMATCHED
    assert findings == _findings({"LEAF": ("WL",)}, {"leaf": ("WL", "EXTRA")})
    # Without the snapshots the flattened-away cell is not checked, as before.
    assert _abstract_cell_pin_findings(flattened, flattened, _CELLS) == []


@pytest.mark.parametrize(
    ("layout", "reference", "cells", "pre_flatten"),
    [
        ({"PROBE": (), "LEAF": ("WL",)}, _FLATTENED, _CELLS, _SNAPSHOTS),
        (_FLATTENED, {"PROBE": (), "LEAF": ("WL",)}, _CELLS, _SNAPSHOTS),
        (_FLATTENED, _FLATTENED, _CELLS, (_SNAPSHOTS[0], {})),
        (_FLATTENED, _FLATTENED, _CELLS, ({}, _SNAPSHOTS[1])),
        (_FLATTENED, _FLATTENED, [], _SNAPSHOTS),
    ],
    ids=[
        "layout-still-holds-it",
        "reference-still-holds-it",
        "layout-never-declared-it",
        "reference-never-declared-it",
        "nothing-abstracted",
    ],
)
def test_the_snapshots_stand_in_for_the_flatten_only(
    layout, reference, cells, pre_flatten
):
    """A cell the compare still holds on a side is left to the comparer,
    which reports the hierarchy difference itself. So is one either snapshot
    lacks -- that side never declared it -- and a request that abstracted
    nothing, whatever the snapshots hold."""
    findings = _abstract_cell_pin_findings(
        _pin_only_netlist(layout),
        _pin_only_netlist(reference),
        cells,
        pre_flatten=pre_flatten,
    )

    assert findings == []


_BOTH_FLAT = {"flatten_layout": True, "flatten_reference": True}
_EXTRA = ("WL EXTRA", "BUS BUS LEAF")


def _array_request(tmp_path, leaf_pins, nodes, options, abstract_cells=("LEAF",)):
    """The request document for #9149's four-leaf array: `LEAF` abstracted
    unless `abstract_cells` is empty, against a reference whose stub
    declares ``leaf_pins`` and whose four instances each bind ``nodes`` to
    it -- none at all when ``nodes`` is ``None``."""
    gds = tmp_path / "array.gds"
    _write_array(gds, "abut")
    reference = tmp_path / "reference.spice"
    reference.write_text(
        f".subckt LEAF {leaf_pins}\n.ends LEAF\n.subckt PROBE BUS\n"
        + "".join(f"X{index} {nodes}\n" for index in range(4) if nodes)
        + ".ends PROBE\n"
    )
    layout = {
        "file": str(gds),
        "deck": "gf180mcu",
        "top": "PROBE",
        "top_cell_pins": True,
    }
    if abstract_cells:
        layout["abstract_cells"] = list(abstract_cells)
    return {
        "layout": layout,
        "reference": {"netlist": str(reference), "top": "PROBE", "form": "subckt-call"},
        "options": options,
    }


def _array_lvs(tmp_path, leaf_pins, nodes, options, **abstract_cells):
    request = _array_request(tmp_path, leaf_pins, nodes, options, **abstract_cells)
    return run_lvs(json.dumps(request))


def _pin_errors(report):
    """The `pin.*` errors alone: the deck's unused-device-class warnings and
    any other non-pin finding may coexist with them."""
    return [
        m
        for m in report["mismatches"]
        if m["category"].startswith("pin.") and m["severity"] == "error"
    ]


def test_both_flat_still_reports_the_stub_pin_the_layout_cell_lacks(tmp_path):
    """Issue #9160: `flatten_layout` and `flatten_reference` both on yield the
    entry the retained-stub request yields, and `status` is `mismatch` however
    the compare went. Since issue #12238 neither flatten removes the black
    box, so nothing is left to flatten in this array."""
    retained = _array_lvs(tmp_path, *_EXTRA, {"flatten_reference": ["LEAF"]})
    (entry,) = _pin_errors(retained)

    report = _array_lvs(tmp_path, *_EXTRA, _BOTH_FLAT)

    assert report["status"] == "mismatch"
    assert _pin_errors(report) == [entry]
    assert entry["category"] == "pin.unmatched"
    assert entry["net"] == {"layout": None, "reference": "EXTRA"}
    assert entry["circuit"] == {"layout": "LEAF", "reference": "LEAF"}
    assert report["category_error_counts"] == {"pin.unmatched": 1}
    assert report["error_count"] == 1
    assert "topology.flattened" not in report["category_counts"]


@pytest.mark.parametrize(
    ("leaf_pins", "nodes"),
    [("WL", "BUS LEAF"), ("", "LEAF")],
    ids=["pins-agree", "layout-cell-declares-more"],
)
def test_both_flat_with_no_missing_stub_pin_still_matches(tmp_path, leaf_pins, nodes):
    """No false positive: a stub whose pins the layout cell also declares
    stays a clean `match` under the both-flat request, and so does a stub
    declaring fewer pins than the layout cell -- only a pin the layout lacks
    is reported, from the snapshots as from the compared circuits."""
    report = _array_lvs(tmp_path, leaf_pins, nodes, _BOTH_FLAT)

    assert report["status"] == "match", report["mismatches"]
    assert _pin_errors(report) == []
    assert report["error_count"] == 0


@pytest.mark.parametrize(
    ("options", "errors"),
    [
        ({"flatten_reference": ["LEAF"]}, {"pin.unmatched": 1}),
        # Issue #12238: with the reference flattened too, the layout flatten
        # keeps its `LEAF` black box, so the kept stub still pairs with it.
        ({"flatten_layout": True, "flatten_reference": ["LEAF"]}, {"pin.unmatched": 1}),
        ({"flatten_reference": True}, {"topology": 5}),
    ],
    ids=["keep-list", "layout-flat-keep-list", "reference-flat"],
)
def test_a_stub_the_compare_still_sees_is_left_to_the_comparer(
    tmp_path, options, errors
):
    """A cell the compare still holds is left to the comparer: only a cell
    both flattens removed is read from the snapshots, so a stub a keep list
    spares, or a cell one side flattened alone, is reported once and not
    twice."""
    report = _array_lvs(tmp_path, *_EXTRA, options)

    assert report["status"] == "mismatch"
    assert report["category_error_counts"] == errors


def test_a_request_that_abstracts_nothing_is_untouched(tmp_path):
    """No abstracted cell, no snapshot: the both-flat compare reports the
    engine's own verdict with no entry of the check's own."""
    report = _array_lvs(tmp_path, *_EXTRA, _BOTH_FLAT, abstract_cells=())

    assert report["status"] == "match", report["mismatches"]
    assert report["error_count"] == 0
    assert "abstracted_cells" not in report


@pytest.mark.parametrize(
    "options", [{"flatten_reference": True}, _BOTH_FLAT], ids=["one", "both"]
)
@pytest.mark.parametrize(
    "pattern", ["NO_MATCH", "leaf"], ids=["unrelated", "wrong-case"]
)
def test_an_unmatched_abstraction_leaves_placed_cells_unverified(
    tmp_path, options, pattern
):
    report = _array_lvs(tmp_path, "WL", "BUS LEAF", options, abstract_cells=[pattern])

    assert report["abstracted_cells"] == []
    assert report["status"] == "match", report["mismatches"]
    (warning,) = [
        m for m in report["mismatches"] if m["category"] == "topology.flattened"
    ]
    assert warning["details"] == {"uncompared_cells": ["LEAF"]}


def test_abstracting_one_type_leaves_other_cell_types_unverified(tmp_path):
    request = _array_request(
        tmp_path, "WL", "BUS LEAF", _BOTH_FLAT, abstract_cells=["LE*"]
    )
    reference = tmp_path / "reference.spice"
    reference.write_text(
        ".subckt ROUTE W\n.ends\n"
        + reference.read_text().replace(".ends PROBE", "XR BUS ROUTE\n.ends PROBE")
    )

    report = run_lvs(json.dumps(request))

    assert [entry["cell"] for entry in report["abstracted_cells"]] == ["LEAF"]
    assert report["status"] == "match", report["mismatches"]
    (warning,) = [
        m for m in report["mismatches"] if m["category"] == "topology.flattened"
    ]
    assert warning["details"] == {"uncompared_cells": ["ROUTE"]}


@pytest.mark.parametrize("options", [{}, _BOTH_FLAT], ids=["unflattened", "both-flat"])
def test_a_stub_the_compared_reference_never_instantiates_stays_unreported(
    tmp_path, options
):
    """The check reads only what the compare saw: a circuit outside the
    selected top's subtree is dropped before the compare, flattened or not.
    The snapshots are scoped the same way. Here the reference's `PROBE`
    holds no `LEAF` instance and the `LEAF` stub is an unrelated top-level
    circuit, as a library file carries. Both requests mismatch on the four
    layout instances (issue #12238) and report no pin error, rather than
    reading the stub's `EXTRA` pin from a snapshot the compare never saw."""
    report = _array_lvs(tmp_path, "WL EXTRA", None, options)

    assert report["status"] == "mismatch"
    assert _pin_errors(report) == []


@pytest.mark.parametrize("normalize_stacks", [True, False], ids=["on", "off"])
def test_the_snapshots_precede_the_flatten_in_every_mode(
    tmp_path, normalize_stacks, monkeypatch
):
    """With `options.normalize_stacks` both stages leave their flatten to
    `_stack_normalise`, which runs once both have returned; without it each
    stage flattens itself. The snapshot precedes either call, so the finding
    is the same. That option is refused on a planar deck and `abstract_cells`
    on a FinFET one, so the combination cannot reach `run_lvs`: the stages
    are driven in the order `run_lvs` drives them. A SPICE request's flatten
    keeps the abstracted cell (issue #12238), so the keep is switched off
    here to have both flattens remove it."""
    monkeypatch.setattr(
        "klayout_tools.lvs_layout_stage.layout_keep", lambda *args: None
    )
    request = _array_request(tmp_path, *_EXTRA, _BOTH_FLAT)
    request_dir = str(tmp_path)
    opts = replace(
        _parse_lvs_run_options(
            request, request_dir, "klayout", request["layout"], request["reference"]
        ),
        normalize_stacks=normalize_stacks,
    )
    flatten_warnings: list = []
    layout_stage = _resolve_layout_stage(
        request["layout"], request["reference"], request_dir, opts, False
    )
    ref_stage = _read_reference_stage(
        request["reference"],
        request["layout"],
        request_dir,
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
    snapshots = (
        layout_stage.layout_declared_cell_pins,
        ref_stage.declared_cell_pins,
    )

    assert snapshots == (
        {"LEAF": _CellPins("LEAF", ["WL"])},
        {"LEAF": _CellPins("LEAF", ["WL", "EXTRA"])},
    )
    assert [netlist.circuit_by_name("LEAF") is None for netlist in netlists] == [
        not normalize_stacks
    ] * 2

    _stack_normalise(netlists, request, opts, flatten_warnings)

    assert [netlist.circuit_by_name("LEAF") is None for netlist in netlists] == [
        True,
        True,
    ]
    assert [
        finding["net"]["reference"]
        for finding in _abstract_cell_pin_findings(
            *netlists, layout_stage.layout_abstracted_cells, pre_flatten=snapshots
        )
    ] == ["EXTRA"]
