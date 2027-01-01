"""When interior pruning must stand down, and what it leaves behind (issue #12398).

Companion to ``test_abstract_interior_prune``, whose synthetic macro it reuses.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from klayout_tools import extract
from klayout_tools.decks import get_extraction_deck
from klayout_tools.extract_abstract_trace import traceable_deck
from test_abstract_interior_prune import (
    _MCON,
    _MET2,
    _MET2_LABEL,
    _PORTS,
    _ROUTING,
    _VIA,
    _compare_paths,
    _draw,
    _extract,
    _full_routing,
    _isolated_array,
    _place,
    _write_design,
    _write_lef,
    traced,  # noqa: F401 -- fixture
)

#: A point of the macro where nothing else is drawn, and a pin declared on it.
_SPOT = (14.0, 27.0, 14.4, 27.4)
_CUT = (14.1, 27.1, 14.3, 27.3)


def _edit(gds: str, change) -> str:
    """Apply ``change(layout)`` to a written design."""
    layout = kdb.Layout()
    layout.read(gds)
    change(layout)
    layout.write(gds)
    return gds


def _total(counts: dict[str, int]) -> int:
    return sum(counts[name] for name in _ROUTING)


def test_probe_between_two_cuts_keeps_every_shape(tmp_path, monkeypatch, traced):  # noqa: F811
    """``mcon`` and ``via`` with no ``met1`` between them under a pin: which net
    a probe there finds follows KLayout's cluster order."""
    gds = _write_design(tmp_path / "top.gds")

    def cuts(layout):
        macro = layout.cell("MAC")
        _draw(layout, macro, _MCON, _CUT)
        _draw(layout, macro, _VIA, _CUT)

    _edit(gds, cuts)
    lef = _write_lef(tmp_path / "mac.lef", {**_PORTS, "Z": _SPOT})
    _compare_paths(tmp_path, monkeypatch, gds, lef)
    assert traced[0] == traced[1]


def test_label_off_its_conductor_keeps_the_label_pass_whole(
    tmp_path,
    monkeypatch,
    traced,  # noqa: F811
):
    """A ``met2`` label over a ``via`` with no ``met2`` can name either side."""
    seen: list[int] = []

    class Counting(kdb.LayoutToNetlist):
        def extract_netlist(self):
            seen.append(
                sum(self.layer_by_index(i).count() for i in self.layer_indexes())
            )
            super().extract_netlist()

    def stray(layout):
        macro = layout.cell("MAC")
        _draw(layout, macro, _VIA, _CUT)
        text = kdb.Text("stray", kdb.Trans(14_200, 27_200))
        macro.shapes(layout.layer(*_MET2_LABEL)).insert(text)

    monkeypatch.setattr(kdb, "LayoutToNetlist", Counting)
    lef = _write_lef(tmp_path / "mac.lef")
    for size in (16, 26):
        gds = _write_design(tmp_path / f"n{size}.gds", array=size, labelled=True)
        _extract(_edit(gds, stray), lef, tmp_path / "out.spice")
    assert seen[2] - seen[0] >= 6 * (26**2 - 16**2)


def _shape_of(layout: kdb.Layout) -> dict:
    """Every cell's shape counts and placements, by name."""
    return {
        cell.name: (
            sorted(
                (str(layout.get_info(i)), cell.shapes(i).size())
                for i in layout.layer_indexes()
                if cell.shapes(i).size()
            ),
            sorted(
                (layout.cell(inst.cell_index).name, str(inst.trans), inst.na, inst.nb)
                for inst in cell.each_inst()
            ),
        )
        for cell in layout.each_cell()
    }


def test_layout_is_left_as_the_full_path_leaves_it(
    tmp_path,
    monkeypatch,
    traced,  # noqa: F811
):
    """A sub-cell shared with a matched cell that keeps its routing is copied
    for the trace, then put back: later readers see the drawn hierarchy."""
    seen: list[dict] = []
    original = extract._device_instance_paths

    def spy(top_cell, circuit):
        seen.append(_shape_of(top_cell.layout()))
        return original(top_cell, circuit)

    def share(layout):
        # The array, used by the macro and by a matched cell with no LEF MACRO.
        other = layout.create_cell("OTHER")
        shared = _isolated_array(layout, 4)
        _place(layout, layout.cell("MAC"), shared, 8.0, 2.8)
        _place(layout, other, shared)
        _draw(layout, other, _MET2, (-1.0, 0.0, -0.5, 0.4))
        text = kdb.Text("Q", kdb.Trans(-750, 200))
        other.shapes(layout.layer(*_MET2_LABEL)).insert(text)
        _place(layout, layout.cell("top"), other, 200.0, 0.0)

    monkeypatch.setattr(extract, "_device_instance_paths", spy)
    gds = _edit(_write_design(tmp_path / "top.gds"), share)
    lef = _write_lef(tmp_path / "mac.lef")
    reports = []
    for name in ("pruned", "full"):
        with monkeypatch.context() as patched:
            if name == "full":
                _full_routing(patched)
            reports.append(
                extract.run_extract(
                    gds,
                    "sky130",
                    output=str(tmp_path / f"{name}.spice"),
                    top="top",
                    abstract_cell_patterns=("MAC", "OTHER"),
                    abstract_cell_lef_paths=(lef,),
                )
            )
    assert _total(traced[0]) < _total(traced[1])
    assert seen[0] == seen[1]
    assert len(reports[0]["dead_metal"]) == len(reports[1]["dead_metal"])


def test_reserved_annotation_geometry_keeps_every_shape(
    tmp_path,
    monkeypatch,
    traced,  # noqa: F811
):
    """Reserved-region reporting counts the shapes it excludes."""
    gds = _write_design(tmp_path / "top.gds")

    def annotate(layout):
        top = layout.cell("top")
        _draw(layout, top, (994, 0), (200.0, 200.0, 201.0, 201.0))

    _edit(gds, annotate)
    lef = _write_lef(tmp_path / "mac.lef")
    _compare_paths(tmp_path, monkeypatch, gds, lef)
    assert traced[0] == traced[1]


@pytest.mark.parametrize("name", ["sky130", "gf180mcu", "sg13g2", "sg13cmos5l"])
def test_planar_decks_are_traceable(name):
    assert traceable_deck(get_extraction_deck(name))


def test_finfet_deck_is_not_traceable():
    assert not traceable_deck(get_extraction_deck("asap7"))


def test_macro_placed_once_is_traced_whole(tmp_path, monkeypatch, traced):  # noqa: F811
    """Choosing what to keep would cost about what tracing it once does."""
    gds = _write_design(tmp_path / "top.gds")

    def keep_one(layout):
        top = layout.cell("top")
        placed = [
            inst
            for inst in top.each_inst()
            if layout.cell(inst.cell_index).name == "MAC"
        ]
        for instance in placed[1:]:
            top.erase(instance)

    _edit(gds, keep_one)
    _compare_paths(tmp_path, monkeypatch, gds, _write_lef(tmp_path / "mac.lef"))
    assert traced[0] == traced[1]
