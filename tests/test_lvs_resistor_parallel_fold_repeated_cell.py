"""Parallel fold warnings with repeated or ignored cells (issue #12413).

Inline extraction gives repeated labels to distinct nets. Ignoring a cell
leaves gaps in the device ids that KLayout compacts when copying the netlist.
Both cases require the warning to follow the actual fold.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from klayout_tools.lvs import run_lvs
from test_lvs import _write, _write_request
from test_lvs_resistor_parallel_fold import (
    _ON,
    _TABLE,
    _entries,
    _strapped_cell,
    _subckt,
    tmp_path,
)

__all__ = ["tmp_path"]


def _place_labelled_cell_twice(tmp_path, count: int, *, top_group: bool) -> str:
    """``TOP`` holding two placements of a cell of ``count`` strapped rhigh
    units whose end nets are labelled ``A``/``B``: two nets of each name once
    flattened. ``top_group`` adds one more 2-unit group on ``P``/``Q``."""
    gds = str(tmp_path / "units.gds")
    layout = kdb.Layout()
    unit = _strapped_cell(layout, "UNIT", "rhigh", count)
    top = layout.create_cell("TOP")
    for x in (0, 40000):
        top.insert(kdb.CellInstArray(unit.cell_index(), kdb.Trans(x, 0)))
    if top_group:
        group = _strapped_cell(layout, "GROUP", "rhigh", 2, labels=("P", "Q"))
        top.insert(kdb.CellInstArray(group.cell_index(), kdb.Trans(80000, 0)))
    layout.write(gds)
    return gds


def _run_inline(tmp_path, gds: str, reference: str, **layout_options) -> dict:
    request = {
        "layout": {"file": gds, "deck": "sg13g2", **layout_options},
        "reference": {"netlist": _write(tmp_path / "ref.spice", reference)},
        "options": _ON,
    }
    return run_lvs(_write_request(tmp_path / "request.json", request))


@pytest.mark.parametrize(
    ("count", "top_group", "expected"),
    [
        pytest.param(2, False, [2, 2], id="two_units"),
        pytest.param(2, True, [2, 2, 2], id="two_units_beside_a_group"),
        # Nothing folds in the repeated cell, which must not hide P/Q's fold.
        pytest.param(1, True, [2], id="one_unit_beside_a_group"),
    ],
)
def test_same_named_nets_do_not_hide_a_fold(tmp_path, count, top_group, expected):
    """A labelled cell placed twice gives two nets of each name. They are
    different nets, and every fold in the circuit is still reported."""
    unit_r, _, folded, _ = _TABLE["rhigh", 2]
    repeated_r = folded if count == 2 else unit_r * 2.0 / 1.96 + 160.0 / 2.0
    cards = [("A", "B", repeated_r, count), ("C", "D", repeated_r, count)]
    if top_group:
        cards.append(("P", "Q", folded, 2))
    reference = _subckt(
        "".join(
            f"R{i} {a} {b} vsubs {r:.10g} rhigh L=10U W={2 * n}U\n"
            for i, (a, b, r, n) in enumerate(cards)
        ),
        " ".join([net for card in cards for net in card[:2]] + ["vsubs"]),
    )
    gds = _place_labelled_cell_twice(tmp_path, count, top_group=top_group)
    report = _run_inline(tmp_path, gds, reference)
    assert report["status"] == "match", report["mismatches"]
    entries = _entries(report)
    assert [e["details"]["folded_primitives"] for e in entries] == expected
    assert len({e["details"]["device"] for e in entries}) == len(expected)
    for entry in entries:
        assert entry["details"]["layout_r_ohm"] == pytest.approx(folded, rel=1e-9)


def test_findings_in_a_repeated_labelled_cell_name_their_primitives(tmp_path):
    """The same lineage fills ``details.constituents``: each placement's
    survivor names its own two units, none claimed twice."""
    unit_model = _TABLE["rhigh", 2][3]
    reference = _subckt(
        f"R1 A B vsubs {unit_model:.10g} rhigh L=10U W=4U\n"
        f"R2 C D vsubs {unit_model:.10g} rhigh L=10U W=4U\n",
        "A B C D vsubs",
    )
    gds = _place_labelled_cell_twice(tmp_path, 2, top_group=False)
    report = _run_inline(tmp_path, gds, reference)
    assert report["status"] == "mismatch"
    members = [
        [member["device"] for member in entry["details"]["constituents"]["layout"]]
        for entry in report["mismatches"]
        if entry["category"] in ("device.unmatched", "device.property")
        and entry["device"]["layout"]
    ]
    assert [len(group) for group in members] == [2, 2]
    assert len({name for group in members for name in group}) == 4


@pytest.mark.parametrize(
    "second_group",
    [
        pytest.param(None, id="one_group"),
        pytest.param((3, 2.0), id="different_counts"),
        pytest.param((2, 3.0), id="different_widths"),
    ],
)
def test_folds_beside_an_ignored_cell_report_their_own_units(tmp_path, second_group):
    """Dropping DUMMY's two devices leaves the first pair's ids pointing at
    the next group in a compacted copy, or at nothing for a lone pair."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    dummy = _strapped_cell(layout, "DUMMY", "rhigh", 2, labels=None)
    pair = _strapped_cell(layout, "PAIR", "rhigh", 2)
    top.insert(kdb.CellInstArray(dummy.cell_index(), kdb.Trans(0, 0)))
    top.insert(kdb.CellInstArray(pair.cell_index(), kdb.Trans(0, 200000)))
    cards = "R1 A B vsubs 3474.34343434 rhigh L=10U W=4U\n"
    ports = "A B vsubs"
    expected = {4.0: (2, 2.0)}
    if second_group:
        count, width = second_group
        other = _strapped_cell(
            layout, "OTHER", "rhigh", count, w_um=width, labels=("C", "D")
        )
        top.insert(kdb.CellInstArray(other.cell_index(), kdb.Trans(0, 400000)))
        cards += "R2 C D vsubs 2308.5458613 rhigh L=10U W=6U\n"
        ports = "A B C D vsubs"
        expected[6.0] = second_group
    gds = str(tmp_path / "ignored.gds")
    layout.write(gds)
    report = _run_inline(
        tmp_path, gds, _subckt(cards, ports), ignore_devices_in_cells=["DUMMY"]
    )
    assert report["status"] == "match", report["mismatches"]
    assert report["ignored_device_cells"] == [
        {"cell": "DUMMY", "instance_count": 1, "devices_dropped": 2}
    ]
    groups = [entry["details"] for entry in _entries(report)]
    assert sorted(group["combined_w_um"] for group in groups) == sorted(expected)
    assert len({group["device"] for group in groups}) == len(expected)
    for group in groups:
        combined = group["combined_w_um"]
        count, width = expected[combined]
        assert group["folded_primitives"] == count
        assert group["unit_w_um"] == width
        assert group["unit_r_ohm"] == pytest.approx(13600 / width)
        assert group["unit_model_r_ohm"] == pytest.approx(
            (13600 / (width - 0.04) + 160 / width) / count
        )
        assert group["layout_r_ohm"] == pytest.approx(
            13600 / (combined - 0.04) + 160 / combined
        )
