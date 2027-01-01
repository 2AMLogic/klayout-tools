"""``device.series_fold_offset_absorbed`` takes N from the fold lineage
(issue #12456).

The entry used to count a chain by walking the pre-combine netlist and
matching nets by name. Two nets can share a name (a labelled cell placed
twice in an inline layout), and a second path between the same two ends made
N look unattributable even where KLayout never merged it. The lineage
(``klayout_tools.lvs_combine_lineage``) tells nets apart by position and is
checked against KLayout's own fold, so N is the fold that actually happened.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

import lvs_resistor_offset_support as fx
from klayout_tools.lvs import run_lvs
from test_lvs import _COMBINE_DEVICES_PARTIAL_MATCH_ERROR, _write, _write_request
from test_lvs_resistor_parallel_fold import _FLAVOUR_LAYERS, _subckt, tmp_path

__all__ = ["tmp_path"]

_ON = {"combine_devices": True}
#: The sg13g2 ``rhigh`` head term at ``W = 2 um``: ``end_term_ohm_um / W``.
_RHIGH_HEAD_OHM = 160.0 / 2.0
#: Two 10 um ``rhigh`` segments of ``W = 2 um`` folded in series, as compared.
_RHIGH_PAIR_OHM = 2 * 13600 / 1.96 + _RHIGH_HEAD_OHM


def _series_cell(layout: kdb.Layout, name: str, labels: tuple[str, str]) -> kdb.Cell:
    """Two sg13g2 ``rhigh`` segments joined in Metal1 at the right, their
    left ends labelled ``labels``: one two-primitive series chain."""
    cell = layout.create_cell(name)

    def draw(layer, datatype, shape):
        cell.shapes(layout.layer(layer, datatype)).insert(shape)

    for i, label in enumerate(labels):
        y = i * 4000
        draw(5, 0, kdb.Box(0, y, 16000, y + 2000))  # GatPoly
        body = kdb.Box(3000, y, 13000, y + 2000)
        draw(128, 0, body)  # polyres
        for layer, datatype in ((111, 0), *_FLAVOUR_LAYERS["rhigh"]):
            draw(layer, datatype, body.enlarged(200, 200))
        for x in (1500, 14500):  # Cont
            draw(6, 0, kdb.Box(x - 100, y + 900, x + 100, y + 1100))
        draw(8, 0, kdb.Box(1100, y, 1900, y + 2000))  # Metal1
        draw(8, 25, kdb.Text(label, kdb.Trans(1500, y + 1000)))
    draw(8, 0, kdb.Box(14100, 0, 14900, 6000))
    return cell


@pytest.mark.parametrize(
    ("placements", "other", "folds"),
    [
        pytest.param(1, False, 1, id="placed_once"),
        pytest.param(1, True, 2, id="two_cells_with_different_labels"),
        pytest.param(2, False, 2, id="placed_twice"),
        pytest.param(2, True, 3, id="placed_twice_beside_another_cell"),
    ],
)
def test_each_series_fold_in_an_inline_layout_is_reported(
    tmp_path, placements, other, folds
):
    """AC: a labelled series cell placed twice gives two nets named ``A`` and
    two named ``B``. They are different nets, and every chain is reported
    with its own N."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    unit = _series_cell(layout, "UNIT", ("A", "B"))
    for index in range(placements):
        top.insert(kdb.CellInstArray(unit.cell_index(), kdb.Trans(index * 40000, 0)))
    if other:
        beside = _series_cell(layout, "OTHER", ("P", "Q"))
        top.insert(kdb.CellInstArray(beside.cell_index(), kdb.Trans(80000, 0)))
    gds = str(tmp_path / "series.gds")
    layout.write(gds)
    ends = [f"N{i}" for i in range(2 * folds)]
    reference = _subckt(
        "".join(
            f"R{i} {ends[2 * i]} {ends[2 * i + 1]} vsubs {_RHIGH_PAIR_OHM:.10g} "
            "rhigh L=20U W=2U\n"
            for i in range(folds)
        ),
        " ".join([*ends, "vsubs"]),
    )
    request = {
        "layout": {"file": gds, "deck": "sg13g2"},
        "reference": {"netlist": _write(tmp_path / "ref.spice", reference)},
        "options": _ON,
    }
    report = run_lvs(_write_request(tmp_path / "request.json", request))
    assert report["status"] == "match", report["mismatches"]
    entries = fx.fold_entries(report)
    assert [e["details"]["folded_primitives"] for e in entries] == [2] * folds
    for entry in entries:
        assert entry["severity"] == "warning"
        assert entry["details"]["absorbed_offset_ohm"] == pytest.approx(_RHIGH_HEAD_OHM)


def _card(index: int, first: str, second: str, bulk: str) -> str:
    """One ``res_high_po`` ``X`` card in ``klt extract``'s own shape."""
    return (
        f"X${index} {first} {second} {bulk} res_high_po "
        f"r={fx.BODY_OHM:.6f} L={fx.SEGMENT_L_UM:g}U W=1U\n"
    )


def _chain(first: int, bulk: str, segments: int = 2) -> str:
    """``segments`` series cards from ``A`` to ``B`` on ``bulk``, numbered
    from ``first``, with interior nets of their own."""
    nets = ["A", *(f"m{first}_{i}" for i in range(1, segments)), "B"]
    return "".join(
        _card(first + i, nets[i], nets[i + 1], bulk) for i in range(segments)
    )


def _reference_cards(*cards: tuple[str, int]) -> str:
    """One reference resistor from ``A`` to ``B`` per ``(bulk, segments)``."""
    return "".join(
        f"R{i} A B {bulk} {segments * fx.BODY_OHM + fx.HEAD_OHM:.6f} res_high_po "
        f"L={segments * fx.SEGMENT_L_UM:g}U W=1U\n"
        for i, (bulk, segments) in enumerate(cards, start=1)
    )


@pytest.mark.parametrize(
    ("second", "expected"),
    [
        pytest.param(3, [2, 3], id="second_chain"),
        pytest.param(1, [2], id="single_resistor"),
    ],
)
def test_a_path_on_another_bulk_net_does_not_hide_a_chain(tmp_path, second, expected):
    """AC: KLayout never merges resistors whose bulk nets differ, so a
    second path between the same two ends leaves each chain's N known."""
    layout = _subckt(_chain(1, "B1") + _chain(10, "B2", second), "A B B1 B2")
    reference = _subckt(_reference_cards(("B1", 2), ("B2", second)), "A B B1 B2")
    report = fx.run_fixture(tmp_path, "bulk", layout, reference, _ON)
    assert report["status"] == "match", report["mismatches"]
    assert report["counts"]["devices"]["layout"] == 2
    folded = [e["details"]["folded_primitives"] for e in fx.fold_entries(report)]
    assert sorted(folded) == expected


@pytest.mark.parametrize("second", [1, 2], ids=["single_resistor", "second_chain"])
def test_a_chain_folded_with_a_parallel_path_is_not_reported(tmp_path, second):
    """AC: on one bulk net KLayout folds the second path into the chain, and
    the survivor no longer stands for a series chain alone."""
    layout = _subckt(_chain(1, "B1") + _chain(10, "B1", second), "A B B1")
    reference = _subckt(_reference_cards(("B1", 1)), "A B B1")
    report = fx.run_fixture(tmp_path, "mixed", layout, reference, _ON)
    assert report["counts"]["devices"]["layout"] == 1
    assert fx.fold_entries(report) == []


@pytest.mark.parametrize(
    ("bulk", "expected"),
    [
        pytest.param("B2", [2], id="on_another_bulk_net"),
        pytest.param("B1", [], id="folded_into_the_chain"),
    ],
)
def test_a_series_parallel_survivor_does_not_take_a_chains_count(
    tmp_path, bulk, expected
):
    """A second path from ``A`` to ``B`` runs through a parallel pair, so by
    name exactly one pure chain joins the two ends. Its N describes its own
    survivor only: not the second path's survivor on another bulk net, and
    not the one survivor both paths fold into on the same bulk net."""
    second = (
        _card(10, "A", "mp", bulk)
        + _card(11, "A", "mp", bulk)
        + _card(12, "mp", "B", bulk)
    )
    bulks = sorted({"B1", bulk})
    ports = " ".join(["A", "B", *bulks])
    layout = _subckt(_chain(1, "B1") + second, ports)
    reference = _subckt(_reference_cards(*((net, 2) for net in bulks)), ports)
    report = fx.run_fixture(tmp_path, "borrowed", layout, reference, _ON)
    assert report["counts"]["devices"]["layout"] == len(bulks)
    folded = [e["details"]["folded_primitives"] for e in fx.fold_entries(report)]
    assert folded == expected


def test_an_unverified_circuit_reports_no_series_fold(tmp_path):
    """Two devices of one class and one name: the lineage cannot name the
    survivor, so N is not reported (as for the parallel entry)."""
    layout = _subckt(_chain(1, "B1").replace("X$2", "X$1"), "A B B1")
    reference = _subckt(_reference_cards(("B1", 2)), "A B B1")
    report = fx.run_fixture(tmp_path, "duplicate", layout, reference, _ON)
    assert report["status"] == "match", report["mismatches"]
    assert report["counts"]["devices"]["layout"] == 1
    assert fx.fold_entries(report) == []


def _run_chain(tmp_path) -> dict:
    layout = _subckt(_chain(1, "B1", fx.SEGMENTS), "A B B1")
    reference = _subckt(_reference_cards(("B1", fx.SEGMENTS)), "A B B1")
    return fx.run_fixture(tmp_path, "chain", layout, reference, _ON)


def test_a_rolled_back_combine_reports_no_series_fold(tmp_path, monkeypatch):
    """The reference side exhausts its retries, both sides are restored, and
    the discarded lineage leaves nothing to report."""
    real_combine_devices = kdb.Netlist.combine_devices
    state = {"layout_done": False}

    def _layout_ok_reference_always_fails(self):
        if not state["layout_done"]:
            state["layout_done"] = True
            return real_combine_devices(self)
        raise RuntimeError(_COMBINE_DEVICES_PARTIAL_MATCH_ERROR)

    monkeypatch.setattr(
        kdb.Netlist, "combine_devices", _layout_ok_reference_always_fails
    )
    report = _run_chain(tmp_path)
    assert report["counts"]["devices"]["layout"] == fx.SEGMENTS
    assert report["category_counts"]["device.combine_incomplete"] == 1
    assert fx.fold_entries(report) == []


def test_a_series_fold_adopted_from_a_retry_copy_is_reported(tmp_path, monkeypatch):
    """The layout side's first attempt raises, so the adopted fold was made
    on a copy of the netlist; its lineage still names the survivor."""
    real_combine_devices = kdb.Netlist.combine_devices
    calls = []

    def _first_attempt_fails(self):
        calls.append(self)
        if len(calls) == 1:
            raise RuntimeError(_COMBINE_DEVICES_PARTIAL_MATCH_ERROR)
        return real_combine_devices(self)

    monkeypatch.setattr(kdb.Netlist, "combine_devices", _first_attempt_fails)
    report = _run_chain(tmp_path)
    assert len(calls) == 3  # layout: failed, retried on a copy; then reference
    assert report["status"] == "match", report["mismatches"]
    (entry,) = fx.fold_entries(report)
    assert entry["details"]["folded_primitives"] == fx.SEGMENTS
    assert entry["details"]["absorbed_offset_ohm"] == pytest.approx(
        (fx.SEGMENTS - 1) * fx.HEAD_OHM
    )
