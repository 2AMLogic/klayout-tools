"""Tear tolerance of the connectivity-derived net anchors (issue #9179).

``options.derive_net_anchors`` refines both prepared top circuits together
before comparing (issue #9146). That refinement is global, so on a circuit
whose supply nets touch every cell one cut wire used to withdraw every
anchor. A class holding different numbers of vertices on the two sides now
contributes no edge to its neighbours' signatures, and a defect costs its
own neighbourhood its anchors. The verdict on what a tear leaves unasserted
is KLayout's: every cut here severs a wire between two cells, so both
fragments touch a terminal and ``NetlistComparer`` reports the open, while a
cut that leaves a top-level pin on a stub touching nothing compares
``match`` until issue #9194. Lives apart from
``test_lvs_derived_anchors.py`` to respect the file-size ratchet.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import klayout.db as kdb
import pytest

import test_lvs_derived_anchors as anchors
import test_lvs_regular_array as ra
import test_lvs_same_nets_replay as replay
from klayout_tools import lvs_derived_anchors
from klayout_tools.cli import lvs_cmd

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_DERIVED = anchors._DERIVED
_DERIVE = anchors._DERIVE
_run = anchors._run
_derived_block = anchors._derived_block
_anonymous_pairs = anchors._anonymous_pairs
_rejected = anchors._rejected
_parallel_buffer_gds = anchors._parallel_buffer_gds
_PARALLEL_BUFFER_REFERENCE = anchors._PARALLEL_BUFFER_REFERENCE
extractions = anchors.extractions


_HUB_BUFFER_REFERENCE = (
    ".SUBCKT SC_BUF A Y VDD VSS\n.ENDS SC_BUF\n"
    ".SUBCKT TOP IN OUT VDD VSS\n"
    "X1 IN W1 VDD VSS SC_BUF\nX2 W1 W2 VDD VSS SC_BUF\n"
    "X3 W2 W3 VDD VSS SC_BUF\nX4 W3 OUT VDD VSS SC_BUF\n.ENDS TOP\n"
)

_HUB_LEAF_PINS = {
    "Y": (200, 500),
    "A": (1800, 500),
    "VDD": (1000, 1500),
    "VSS": (1000, -500),
}


def _hub_buffer_gds(path: Path, *, cut: bool = False) -> str:
    """Four abstract ``SC_BUF`` instances in series on one ``TOP``, each also
    tied to a ``VDD`` and a ``VSS`` rail (issue #9179): the hub nets every
    cell of a macro shares. The leaf has four labelled li1 pads -- ``Y``
    west, ``A`` east, ``VDD`` above and ``VSS`` below the signal row -- and
    every instance is mirrored, so each wire runs from one instance's ``Y``
    to the next one's ``A`` between the rails without crossing a pad.
    ``cut`` breaks the middle wire (``W2``) with a gap, leaving two
    dangling fragments."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import test_extract as te

    layout = kdb.Layout()
    leaf = layout.create_cell("SC_BUF")
    li1 = layout.layer(67, 20)
    mcon = layout.layer(67, 44)
    for pin, (x, y) in _HUB_LEAF_PINS.items():
        leaf.shapes(mcon).insert(kdb.Box(x - 100, y - 200, x + 100, y + 200))
        leaf.shapes(li1).insert(kdb.Box(x - 200, y - 300, x + 200, y + 300))
        leaf.shapes(layout.layer(67, 5)).insert(kdb.Text(pin, kdb.Trans(x, y)))
    top = layout.create_cell("TOP")
    pads = top.shapes(mcon)
    met1 = top.shapes(layout.layer(68, 20))
    labels = top.shapes(layout.layer(68, 5))
    pitch, cells = 4000, 4
    for index in range(cells):
        trans = kdb.Trans(kdb.Trans.M90, kdb.Vector(pitch * index + 2000, 0))
        top.insert(kdb.CellInstArray(leaf.cell_index(), trans))
        for x, y in _HUB_LEAF_PINS.values():
            pads.insert(kdb.Box(x - 100, y - 200, x + 100, y + 200).transformed(trans))
            met1.insert(kdb.Box(x - 300, y - 300, x + 300, y + 300).transformed(trans))
        met1.insert(kdb.Box(pitch * index + 900, 1500, pitch * index + 1100, 4400))
        met1.insert(kdb.Box(pitch * index + 900, -4400, pitch * index + 1100, -500))
        if index == cells - 1:
            continue
        if cut and index == 1:
            met1.insert(kdb.Box(pitch * index + 1500, 200, pitch * index + 2400, 800))
            met1.insert(kdb.Box(pitch * index + 3400, 200, pitch * index + 4500, 800))
        else:
            met1.insert(kdb.Box(pitch * index + 1500, 200, pitch * index + 4500, 800))
    met1.insert(kdb.Box(0, 4000, pitch * (cells - 1) + 2000, 4400))
    met1.insert(kdb.Box(0, -4400, pitch * (cells - 1) + 2000, -4000))
    labels.insert(kdb.Text("IN", kdb.Trans(kdb.Vector(200, 500))))
    labels.insert(
        kdb.Text("OUT", kdb.Trans(kdb.Vector(pitch * (cells - 1) + 1800, 500)))
    )
    labels.insert(kdb.Text("VDD", kdb.Trans(kdb.Vector(2000, 4200))))
    labels.insert(kdb.Text("VSS", kdb.Trans(kdb.Vector(2000, -4200))))
    return te._write_gds(layout, path)


def _hub_buffer_lvs(tmp_path, capsys, gds: str) -> tuple[int, dict]:
    return ra._two_buffer_lvs(
        tmp_path,
        capsys,
        gds,
        reference_text=_HUB_BUFFER_REFERENCE,
        extra_options=_DERIVE,
    )


def test_tear_tolerance_leaves_an_intact_hub_fixture_byte_identical(
    tmp_path, capsys, monkeypatch
):
    """The tolerance costs an intact layout nothing. Four cells on shared
    supply rails refine alike on both sides, so no class is ever unequal and
    the rule never fires: the ``derived_net_anchors`` block is byte-identical
    to the one the refinement derives with the tolerance switched off -- the
    behaviour before issue #9179 -- pairs and ``rounds`` included."""
    gds = _hub_buffer_gds(tmp_path / "hub.gds")

    _, tolerant = _hub_buffer_lvs(tmp_path, capsys, gds)
    monkeypatch.setattr(
        lvs_derived_anchors, "_torn_classes", lambda colors: frozenset()
    )
    _, strict = _hub_buffer_lvs(tmp_path, capsys, gds)

    assert tolerant["status"] == strict["status"] == "match"
    assert json.dumps(tolerant["derived_net_anchors"]) == json.dumps(
        strict["derived_net_anchors"]
    )
    block = _derived_block(tolerant)
    assert [reference for _, reference in block["pairs"]] == [
        "IN",
        "OUT",
        "VDD",
        "VSS",
        "W1",
        "W2",
        "W3",
    ]
    assert block["pair_count"] == len(block["pairs"]) == 7
    assert block["rounds"] == 4
    assert block["unmatched_class_count"] == 0
    assert len(_anonymous_pairs(tolerant)) == 3
    assert not _rejected(tolerant)


def test_derived_anchors_keep_a_cut_wire_s_tear_local_on_a_hub_fixture(
    tmp_path, capsys, extractions
):
    """CI-sized form of issue #9179. Supply nets touch every cell, so under
    a global refinement one cut withdraws every anchor: with the tolerance
    off this fixture derives no pair at all. With it the cut costs its own
    wire its pair and nothing else -- the request is its intact twin's with
    only ``layout.file`` changed -- and the compare reaches ``mismatch``
    (exit 3) in one extraction, with every pair away from the cut asserted
    and none refused."""
    intact_gds = _hub_buffer_gds(tmp_path / "intact.gds")
    cut_gds = _hub_buffer_gds(tmp_path / "cut.gds", cut=True)

    exit_code, intact = _hub_buffer_lvs(tmp_path, capsys, intact_gds)
    assert exit_code == lvs_cmd.EXIT_MATCH == 0
    assert _derived_block(intact)["pair_count"] == 7
    assert extractions.value == 1

    exit_code, cut = _hub_buffer_lvs(tmp_path, capsys, cut_gds)

    assert extractions.value == 2
    assert exit_code == lvs_cmd.EXIT_MISMATCH == 3
    assert cut["status"] == "mismatch"
    assert cut["error_count"] >= 1
    block = _derived_block(cut)
    assert [reference for _, reference in block["pairs"]] == [
        "IN",
        "OUT",
        "VDD",
        "VSS",
        "W1",
        "W3",
    ]
    assert block["pair_count"] == 6
    assert block["unmatched_class_count"] > 0
    assert not _rejected(cut)
    assert _DERIVED in cut["category_counts"]
    fragments = {
        m["net"]["layout"].removeprefix("\\")
        for m in cut["mismatches"]
        if m["category"] == "net.split" and m["net"]["reference"] is None
    }
    assert fragments
    assert fragments.isdisjoint(layout for layout, _ in block["pairs"])


def test_derived_anchors_leave_a_symmetric_pair_unequal_after_a_cut_unasserted(
    tmp_path, capsys, extractions
):
    """One of two interchangeable branch wires is cut. The class holding
    the layout's intact wire and both reference wires counts unequal, so it
    is torn and contributes no edges; it ends a symmetry with two reference
    members. Nothing in it is asserted or mispaired, both cut fragments stay
    unmatched, ``IN`` and ``OUT`` keep their pairs, and KLayout's native
    ``mismatch`` stands."""
    gds = _parallel_buffer_gds(tmp_path / "cut.gds", cut=True)

    exit_code, report = ra._two_buffer_lvs(
        tmp_path,
        capsys,
        gds,
        reference_text=_PARALLEL_BUFFER_REFERENCE,
        extra_options=_DERIVE,
    )

    assert extractions.value == 1
    assert exit_code == lvs_cmd.EXIT_MISMATCH == 3
    assert report["status"] == "mismatch"
    assert report["error_count"] >= 1
    block = _derived_block(report)
    assert block["pairs"] == [["IN", "IN"], ["OUT", "OUT"]]
    assert block["pair_count"] == 2
    assert block["ambiguous_class_count"] == 1
    assert block["unmatched_class_count"] == 2
    assert not _anonymous_pairs(report)
    assert not _rejected(report)


def test_a_defect_every_class_survives_is_left_to_klayout_unchanged(
    tmp_path, monkeypatch
):
    """A defect the counts cannot see: the rounded ladder has the same
    vertices and edges as its reference, only a resistance value differs. No
    class is ever torn, so the tolerance never fires -- the derivation is
    the one before issue #9179 -- and KLayout refuses the four pairs it
    asserts, which is the ``mismatch`` and its stated reason."""

    def run() -> dict:
        return _run(
            tmp_path,
            replay._LADDER,
            replay._LADDER_ROUNDED,
            top="ladder",
            options=_DERIVE,
        )

    tolerant = run()
    monkeypatch.setattr(
        lvs_derived_anchors, "_torn_classes", lambda colors: frozenset()
    )
    strict = run()

    assert json.dumps(tolerant["derived_net_anchors"]) == json.dumps(
        strict["derived_net_anchors"]
    )
    assert tolerant["status"] == strict["status"] == "mismatch"
    block = _derived_block(tolerant)
    assert block["pairs"] == [["A", "A"], ["B", "B"], ["T0", "T0"], ["T1", "T1"]]
    assert block["unmatched_class_count"] == 0
    rejected = _rejected(tolerant)
    assert sorted(entry["net"]["reference"] for entry in rejected) == [
        "A",
        "B",
        "T0",
        "T1",
    ]
    assert all(
        entry["details"] == {"derived_net_anchor": "connectivity_refinement"}
        for entry in rejected
    )
