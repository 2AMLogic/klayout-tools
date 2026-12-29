"""`klt lvs` on series GF180MCU `ppolyf_u_1k_6p0` chains with a common bulk.

Issue #11871 reported folded chains left `device.unmatched` where the native
PDK deck matches; the reporter's inputs were not shared. These synthetic
stand-ins all pair, so they pin that behaviour, each beside a miswired
reference that must not. Every gate heads a series chain of 6 V high-sheet
bodies (serpentine, unlabelled junctions) whose far end is the net `OUT`; the
reference is a `subckt-call` netlist.

To replay one case through the CLI, keep its files with
`pytest --basetemp=DIR` and run `klt lvs DIR/<test>/request.json
--format json`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.extract import run_extract
from klayout_tools.lvs import run_lvs

_DBU_UM = 0.001
_RES = "ppolyf_u_1k_6p0"
_COLUMN_UM = 20.0  # one chain per column
_FIRST_Y_UM = 10.0  # first resistor, clear of the MOS row
_PITCH_UM = 8.0


@dataclass(frozen=True)
class _Case:
    lengths: tuple[int, ...]  # series bodies per chain
    mos: str = "separate"  # "separate" | "interchangeable" | "one_gate"
    child: bool = False  # second body of each chain sits one level down

    def mos_nets(self) -> list[tuple[str, str]]:
        """`(drain, source)` of the MOS heading each chain that has its own."""
        if self.mos == "one_gate":
            return [("D", "S")]
        if self.mos == "interchangeable":
            return [("D", "S")] * len(self.lengths)
        return [(f"D{k}", f"S{k}") for k in range(len(self.lengths))]

    def pins(self) -> list[str]:
        nets = [net for pair in self.mos_nets() for net in pair]
        return [*dict.fromkeys(nets), "OUT", "vsubs"]


_CASES = {
    "unequal_shared_far_end": _Case((2, 3)),
    "equal_interchangeable": _Case((3, 3), mos="interchangeable"),
    "equal_parallel": _Case((2, 2), mos="one_gate"),
    "junction_across_hierarchy": _Case((2, 3), child=True),
}


# --------------------------------------------------------------------------- #
# Layout
# --------------------------------------------------------------------------- #


def _rect(cell: kdb.Cell, layer: tuple[int, int], *um: float) -> None:
    box = kdb.Box(*(round(v / _DBU_UM) for v in um))
    cell.shapes(cell.layout().layer(*layer)).insert(box)


def _metal(cell: kdb.Cell, x0: float, y0: float, x1: float, y1: float) -> None:
    """A Metal1 strap between two points, 0.4 um wide."""
    _rect(cell, (34, 0), x0 - 0.2, y0 - 0.2, x1 + 0.2, y1 + 0.2)


def _label(cell: kdb.Cell, text: str, x: float, y: float) -> None:
    trans = kdb.Trans(round(x / _DBU_UM), round(y / _DBU_UM))
    cell.shapes(cell.layout().layer(34, 10)).insert(kdb.Text(text, trans))


def _nmos(cell: kdb.Cell, x: float, left: str, right: str) -> None:
    _rect(cell, (32, 0), x - 0.5, -0.5, x + 2.5, 1.5)  # Nplus
    _rect(cell, (22, 0), x, 0.0, x + 2.0, 1.0)  # COMP, W = 1 um
    _rect(cell, (30, 0), x + 0.8, -0.2, x + 1.2, 1.2)  # Poly2, L = 0.4 um
    for offset, name in ((0.0, left), (1.6, right)):
        _rect(cell, (33, 0), x + offset + 0.1, 0.3, x + offset + 0.3, 0.7)
        _rect(cell, (34, 0), x + offset, 0.2, x + offset + 0.4, 0.8)
        _label(cell, name, x + offset + 0.2, 0.5)
    _rect(cell, (33, 0), x + 0.9, 1.0, x + 1.1, 1.2)  # gate contact
    _rect(cell, (34, 0), x + 0.85, 0.95, x + 1.15, 1.25)


def _resistor(cell: kdb.Cell) -> None:
    """One 4 x 4 um body at the cell origin, contacts at x = 1 and x = 11."""
    _rect(cell, (30, 0), 0.0, 0.0, 12.0, 4.0)
    _rect(cell, (110, 5), 4.0, 0.0, 8.0, 4.0)  # RES_MK
    for layer in ((49, 0), (62, 0), (55, 0)):  # SAB, Resistor, Dualgate
        _rect(cell, layer, 3.8, -0.2, 8.2, 4.2)
    for x in (1.0, 11.0):
        _rect(cell, (33, 0), x - 0.11, 1.89, x + 0.11, 2.11)
        _rect(cell, (34, 0), x - 0.4, 1.6, x + 0.4, 2.4)


def _write_gds(path: Path, case: _Case) -> str:
    layout = kdb.Layout()
    layout.dbu = _DBU_UM
    top = layout.create_cell("TOP")
    body = layout.create_cell("RES")
    _resistor(body)
    wrapper = body
    if case.child:  # an unused cell would be a second top cell
        wrapper = layout.create_cell("CHILD")
        wrapper.insert(kdb.CellInstArray(body.cell_index(), kdb.Trans()))

    def row(i: int) -> float:
        return _FIRST_Y_UM + _PITCH_UM * i + 2.0

    bus_y = row(max(case.lengths))
    far_ends = []
    for k, length in enumerate(case.lengths):
        x = _COLUMN_UM * k
        for i in range(length):
            cell = wrapper if i == 1 else body
            at = kdb.Trans(round(x / _DBU_UM), round((row(i) - 2.0) / _DBU_UM))
            top.insert(kdb.CellInstArray(cell.cell_index(), at))
        ends = [x + 1.0, x + 11.0]
        for i in range(length - 1):
            side = ends[(i + 1) % 2]
            _metal(top, side, row(i), side, row(i + 1))
        far_ends.append(ends[length % 2])
        _metal(top, far_ends[-1], row(length - 1), far_ends[-1], bus_y)
        own_mos = case.mos != "one_gate" or k == 0
        _metal(top, x + 1.0, 1.1 if own_mos else 6.0, x + 1.0, row(0))
    _metal(top, min(far_ends), bus_y, max(far_ends), bus_y)
    _label(top, "OUT", min(far_ends), bus_y)

    if case.mos == "one_gate":
        _nmos(top, 0.0, "S", "D")
        _metal(top, 1.0, 6.0, _COLUMN_UM * (len(case.lengths) - 1) + 1.0, 6.0)
    elif case.mos == "interchangeable":
        # Two MOS sharing D and S; the second is mirrored so D routes straight.
        assert len(case.lengths) == 2
        _nmos(top, 0.0, "S", "D")
        _nmos(top, _COLUMN_UM, "D", "S")
        _metal(top, 2.0, 0.5, _COLUMN_UM + 0.2, 0.5)
        _metal(top, 0.2, -1.8, 0.2, 0.5)
        _metal(top, _COLUMN_UM + 1.8, -1.8, _COLUMN_UM + 1.8, 0.5)
        _metal(top, 0.2, -1.8, _COLUMN_UM + 1.8, -1.8)
    else:
        for k, (drain, source) in enumerate(case.mos_nets()):
            _nmos(top, _COLUMN_UM * k, source, drain)
    layout.write(str(path))
    return str(path)


# --------------------------------------------------------------------------- #
# Reference and request
# --------------------------------------------------------------------------- #


def _reference(case: _Case, miswire: str | None = None) -> str:
    """The schematic of `case`. `miswire` breaks chain 0: `endpoint` moves its
    head from the gate to the drain, `bulk` moves its bulk to the source."""
    cards = []
    for k, (drain, source) in enumerate(case.mos_nets()):
        cards.append(f"XM{k} {drain} g{k} {source} vsubs nfet_03v3 W=1u L=0.4u")
    for k, length in enumerate(case.lengths):
        gate = "g0" if case.mos == "one_gate" else f"g{k}"
        nodes = [gate, *(f"j{k}_{i}" for i in range(1, length)), "OUT"]
        drain, source = case.mos_nets()[0]
        bulk = "vsubs"
        if k == 0 and miswire == "endpoint":
            nodes[0] = drain
        if k == 0 and miswire == "bulk":
            bulk = source
        for i in range(length):
            nets = f"{nodes[i]} {nodes[i + 1]} {bulk}"
            if case.child and i == 1:
                cards.append(f"XC{k} {nets} CHILD")
            else:
                cards.append(f"XR{k}_{i} {nets} {_RES} r_width=4u r_length=4u")
    child = ""
    if case.child:
        card = f"XR0 a b w {_RES} r_width=4u r_length=4u"
        child = f".subckt CHILD a b w\n{card}\n.ends\n"
    top = "\n".join(cards)
    return f"{child}.subckt TOP {' '.join(case.pins())}\n{top}\n.ends\n"


def _lvs(
    tmp_path: Path,
    layout: dict,
    reference: str,
    *,
    combine: bool = True,
    compare: list[str] | None = None,
) -> dict:
    (tmp_path / "ref.spice").write_text(reference)
    request: dict = {
        "layout": {**layout, "deck": "gf180mcu"},
        "reference": {
            "netlist": str(tmp_path / "ref.spice"),
            "top": "TOP",
            "form": "subckt-call",
            "deck": "gf180mcu",
        },
        "options": {
            "flatten_layout": True,
            "flatten_reference": True,
            "combine_devices": combine,
        },
    }
    if compare is not None:
        request["options"]["compare_parameters"] = {_RES: compare}
    (tmp_path / "request.json").write_text(json.dumps(request, indent=1))
    return run_lvs(json.dumps(request))


def _resistor_folds(report: dict) -> list[tuple[int, int]]:
    """`(layout members, reference members)` of each paired resistor."""
    return sorted(
        (len(row["layout"]["members"]), len(row["reference"]["members"]))
        for row in report["device_correspondence"]
        if row["layout"]["class"] == _RES
    )


def _expected_folds(case: _Case, combine: bool) -> list[tuple[int, int]]:
    if not combine:
        return [(1, 1)] * sum(case.lengths)
    if case.mos == "one_gate":  # series folds, then one parallel fold
        return [(sum(case.lengths),) * 2]
    return sorted((n, n) for n in case.lengths)


# --------------------------------------------------------------------------- #
# Verdicts
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("compare", [None, ["L", "W"]], ids=["default", "l_w"])
@pytest.mark.parametrize("combine", [True, False], ids=["folded", "unfolded"])
@pytest.mark.parametrize("name", list(_CASES))
def test_equivalent_chains_match(
    tmp_path: Path, name: str, combine: bool, compare: list[str] | None
) -> None:
    case = _CASES[name]
    gds = _write_gds(tmp_path / "chains.gds", case)
    report = _lvs(
        tmp_path, {"file": gds}, _reference(case), combine=combine, compare=compare
    )
    assert report["status"] == "match", report["mismatches"]
    assert report["error_count"] == 0
    assert _resistor_folds(report) == _expected_folds(case, combine)


@pytest.mark.parametrize("miswire", ["endpoint", "bulk"])
@pytest.mark.parametrize("name", list(_CASES))
def test_miswired_chain_is_a_mismatch(tmp_path: Path, name: str, miswire: str) -> None:
    case = _CASES[name]
    gds = _write_gds(tmp_path / "chains.gds", case)
    report = _lvs(tmp_path, {"file": gds}, _reference(case, miswire))
    assert report["status"] == "mismatch"


@pytest.mark.parametrize("combine", [True, False], ids=["folded", "unfolded"])
def test_hierarchical_layout_netlist_matches(tmp_path: Path, combine: bool) -> None:
    """Extraction flattens GDS hierarchy, so also hand the compare a layout
    *netlist* whose second body of each chain is one subcircuit down."""
    case = _CASES["junction_across_hierarchy"]
    gds = _write_gds(tmp_path / "chains.gds", case)
    flat = tmp_path / "flat.spice"
    report = run_extract(gds, "gf180mcu", output=str(flat))
    # The junction between bodies 1 and 2 of a chain is not on the gate or OUT.
    gates = {d["nets"]["g"] for d in report["devices"] if d["class"] == "nfet"}
    bodies = [d["nets"] for d in report["devices"] if d["class"] == _RES]
    first = [n for n in bodies if gates & {n["a"], n["b"]}]
    junctions = {net for n in first for net in (n["a"], n["b"])} - gates

    children: list[str] = []
    lines = []
    for line in flat.read_text().splitlines():
        tokens = line.split()
        if tokens and tokens[0].startswith("X$"):
            nets = set(tokens[1:3])
            if junctions & nets and not gates & nets:  # the second body
                k = len(children)
                children.append(
                    f".SUBCKT CHILD{k} a b w\nX$1 a b w {' '.join(tokens[4:])}\n"
                    f".ENDS CHILD{k}"
                )
                line = f"XC{k} {' '.join(tokens[1:4])} CHILD{k}"
        lines.append(line)
    assert len(children) == len(case.lengths)
    hierarchical = tmp_path / "layout.spice"
    hierarchical.write_text("\n".join([*children, *lines]) + "\n")

    result = _lvs(
        tmp_path,
        {"netlist": str(hierarchical), "top": "TOP"},
        _reference(case),
        combine=combine,
    )
    assert result["status"] == "match", result["mismatches"]
    flattened = {
        m["side"] for m in result["mismatches"] if m["category"] == "topology.flattened"
    }
    assert flattened == {"layout", "reference"}
    assert _resistor_folds(result) == _expected_folds(case, combine)
