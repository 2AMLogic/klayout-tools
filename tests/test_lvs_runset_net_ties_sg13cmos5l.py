"""Issue #9731 on the pinned IHP ``sg13cmos5l.lvs``: the reproducer.

The schematic places each of two poly resistors' body terminal on ``body``, a
net that is a port of no subcircuit and is declared nowhere; the layout draws
those terminals on an nwell rail labelled ``RAIL`` (an ``rppd`` body terminal
is the well around the resistor, as the runset's own extraction shows). Left
alone the compare fails exactly as reported -- the reference's ``...BODY``
nets have no counterpart -- and the only route was a hand-derived copy of the
reference. With ``hints.short_nets.nets`` the pinned runset pairs every
device and net while the report keeps binding the schematic's own file.

The resistor is the geometry ``klt gen res_array`` draws for ``rppd``, ten
boxes restated here so the test does not depend on the generator. Skips
cleanly without the standalone ``klayout`` or the pinned install; the
hermetic coverage is ``tests/test_lvs_runset_net_ties_report.py``.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import klayout.db as kdb
import pytest

import lvs_tmp_repo
from klayout_tools.lvs import run_lvs
from test_lvs_runset_cmos5l_cards import _pinned_runset

pytestmark = pytest.mark.skipif(
    shutil.which("klayout") is None, reason="klayout binary absent"
)

tmp_path = lvs_tmp_repo.tmp_path  # pytest collects the fixture by module-level name

#: ``klt gen res_array``'s ``rppd`` in micrometres: two GatPoly heads with a
#: contact on an Activ head each, over the PolyRes body and its implant,
#: salicide block and metal.
_RPPD = {
    (5, 0): [(0, 0, 0.42, 0.42), (2.42, 0, 2.84, 0.42)],
    (6, 0): [(0.1, 0.1, 0.32, 0.32), (2.52, 0.1, 2.74, 0.32)],
    (8, 0): [(0, 0, 0.42, 0.42), (2.42, 0, 2.84, 0.42)],
    (14, 0): [(0.42, 0, 2.42, 0.42)],
    (28, 0): [(0.42, 0, 2.42, 0.42)],
    (111, 0): [(0.42, 0, 2.42, 0.42)],
    (128, 0): [(0.42, 0, 2.42, 0.42)],
}
_NWELL, _NWELL_LABEL = (31, 0), (31, 25)

#: A flat xschem export: the top sheet's wrapper commented out, two leaf
#: instances, and the leaf placing its body terminal on a local ``body``.
_CALL = "XR1 A B body rppd l=2.0u w=0.42u m=1 b=0 ps=0"
REFERENCE = (
    "** sch_path: /design/top.sch\n"
    "**.subckt TOP RAIL\n"
    "X1 RAIL a1 b1 LEAF\n"
    "X2 RAIL a2 b2 LEAF\n"
    "**.ends\n"
    "\n"
    ".subckt LEAF RAIL A B\n"
    f"{_CALL}\n"
    ".ends\n"
    ".end\n"
)

#: The PDK's own CDL form for a valued poly resistor: the substrate rides a
#: ``$SUB=`` parameter (``res_devices/rppd.cdl``).
_CDL_CALL = "Rp1 A B 260 $SUB=body $[rppd] m=1 l=2.0u w=0.42u b=0 ps=0"

HINT = {"short_nets": {"nets": [["RAIL", "body"]]}}
ROW = {"scope": "LEAF", "from": "body", "to": "RAIL"}


@pytest.fixture(scope="module")
def runset() -> Path:
    return _pinned_runset("ihp-sg13cmos5l")


def _layout(path: Path) -> None:
    """``TOP``: two cells of one ``rppd`` each inside an nwell island, the
    islands joined by an nwell rail of the parent, labelled ``RAIL``."""
    ly = kdb.Layout()
    ly.dbu = 0.001
    leaf = ly.create_cell("LEAF")
    for (layer, datatype), boxes in _RPPD.items():
        shapes = leaf.shapes(ly.layer(layer, datatype))
        for left, bottom, right, top in boxes:
            shapes.insert(
                kdb.Box(*(round(v * 1000) for v in (left, bottom, right, top)))
            )
    leaf.shapes(ly.layer(*_NWELL)).insert(kdb.Box(-1000, -1000, 3840, 1420))
    top = ly.create_cell("TOP")
    for x in (0, 20000):
        top.insert(kdb.CellInstArray(leaf.cell_index(), kdb.Trans(x, 0)))
    top.shapes(ly.layer(*_NWELL)).insert(kdb.Box(-1000, -1000, 23840, -500))
    top.shapes(ly.layer(*_NWELL_LABEL)).insert(kdb.Text("RAIL", 10000, -800))
    ly.write(str(path))


def _request(tmp_path: Path, runset: Path, hints: dict | None, **reference) -> dict:
    gds = tmp_path / "top.gds"
    _layout(gds)
    ref = tmp_path / "reference.sp"
    ref.write_text(REFERENCE)
    request: dict = {
        "engine": "klayout-runset",
        "layout": {"file": str(gds)},
        "reference": {"netlist": str(ref), **reference},
        "deck_file": str(runset),
    }
    if hints is not None:
        request["hints"] = hints
    return request


def _assert_everything_paired(report: dict) -> None:
    assert report["status"] == "match", [m["description"] for m in report["mismatches"]]
    assert report["mismatches"] == []
    for side in ("nets", "devices", "pins"):
        counts = report["counts"][side]
        assert counts["matched"] == counts["layout"] == counts["reference"], side
    assert report["counts"]["devices"] == {"layout": 2, "reference": 2, "matched": 2}


def test_the_pinned_runset_pairs_the_rail_only_with_the_hint(tmp_path, runset):
    def request(hints: dict | None) -> str:
        return json.dumps(_request(tmp_path, runset, hints, form="subckt-call"))

    untied = run_lvs(request(None))
    assert untied["status"] == "mismatch"
    assert untied["counts"]["devices"] == {"layout": 2, "reference": 2, "matched": 1}
    assert any(
        "BODY" in m["description"] and "has no counterpart" in m["description"]
        for m in untied["mismatches"]
    )

    tied = run_lvs(request(HINT))

    _assert_everything_paired(tied)
    # The report binds the schematic flow's own file, never a derived copy.
    assert tied["reference"] == str(tmp_path / "reference.sp")
    assert (
        tied["environment"]["reference_sha256"]
        == hashlib.sha256(REFERENCE.encode()).hexdigest()
    )
    assert tied["hints"] == HINT
    assert tied["reference_conversion"]["net_ties"] == [ROW]
    assert tied["reference_conversion"]["native_cards"] is True


def test_a_substrate_riding_a_sub_parameter_is_joined_too(tmp_path, runset):
    """The CDL's valued poly resistor: the join reaches the node the PDK's
    own reader takes from ``$SUB=``, and the value before the model stays."""

    def request(hints: dict | None) -> str:
        spec = _request(tmp_path, runset, hints)
        Path(spec["reference"]["netlist"]).write_text(
            REFERENCE.replace(_CALL, _CDL_CALL)
        )
        return json.dumps(spec)

    assert run_lvs(request(None))["status"] == "mismatch"
    report = run_lvs(request(HINT))

    _assert_everything_paired(report)
    assert report["reference_conversion"]["net_ties"] == [ROW]
