"""``device.parallel_fold_offset_absorbed`` where a labelled cell is placed twice
(issue #12413).

Inline extraction flattens such a layout to one net per placement, all with the
label's name. The fold lineage once read them as one net, could not reproduce
KLayout's fold, and dropped every fold of the circuit without a trace. The
netlist-level cases are in ``tests/test_lvs_combine_lineage_identity.py``.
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
    _subckt,
    _write_strapped_units,
    tmp_path,
)

__all__ = ["tmp_path"]


def _place_labelled_cell_twice(tmp_path, count: int, *, top_group: bool) -> str:
    """``TOP`` holding two placements of a cell of ``count`` strapped rhigh
    units whose end nets are labelled ``A``/``B``: two nets of each name once
    flattened. ``top_group`` adds one more 2-unit group on ``P``/``Q``."""
    gds = _write_strapped_units(tmp_path / "units.gds", "rhigh", count)
    layout = kdb.Layout()
    layout.read(gds)
    unit = layout.cell("TOP")
    unit.name = "UNIT"
    top = layout.create_cell("TOP")
    for x in (0, 40000):
        top.insert(kdb.CellInstArray(unit.cell_index(), kdb.Trans(x, 0)))
    if top_group:
        source = kdb.Layout()
        source.read(_write_strapped_units(tmp_path / "group.gds", "rhigh", 2))
        group = layout.create_cell("GROUP")
        group.copy_tree(source.cell("TOP"))
        labels = group.shapes(layout.layer(8, 25))
        for shape in list(labels.each()):
            shape.text_string = {"A": "P", "B": "Q"}[shape.text_string]
        top.insert(kdb.CellInstArray(group.cell_index(), kdb.Trans(80000, 0)))
    layout.write(gds)
    return gds


def _run_inline(tmp_path, gds: str, reference: str) -> dict:
    request = {
        "layout": {"file": gds, "deck": "sg13g2"},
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
