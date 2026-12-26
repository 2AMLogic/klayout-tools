"""How ``klt netlist --render`` frames a sheet (issue #11345).

The Python half of :mod:`klayout_tools.netlist_render_sheet`: the box around
the sheet's standalone texts, which xschem's own bounding box leaves out
without an X server. The live half is in
``test_netlist_render_real_xschem.py``.
"""

from __future__ import annotations

import pytest

from klayout_tools.netlist import NetlistError
from klayout_tools.netlist_render_sheet import _text_bounds

#: Two characters on one line at scale 1: 70 wide, 65 high.
_PLAIN = "T {ab} 100 200 0 0 1 1 {}\n"


def _bounds(tmp_path, source: str) -> list[float]:
    sheet = tmp_path / "sheet.sch"
    sheet.write_text(source, encoding="utf-8")
    return [float(value) for value in _text_bounds(str(sheet)).split()]


@pytest.mark.parametrize(
    ("record", "box"),
    [
        (_PLAIN, [100, 200, 170, 265]),
        ("T {ab} 100 200 1 0 1 1 {}\n", [35, 200, 100, 270]),
        ("T {ab} 100 200 2 0 1 1 {}\n", [30, 135, 100, 200]),
        ("T {ab} 100 200 3 0 1 1 {}\n", [100, 130, 165, 200]),
        ("T {ab} 100 200 0 1 1 1 {}\n", [30, 200, 100, 265]),
        ("T {ab} 100 200 0 0 1 1 {hcenter=true vcenter=true}", [65, 167.5, 135, 232.5]),
        ("T {a\nabcd} 0 0 0 0 0.5 0.5 {}\n", [0, 0, 70, 65]),
        ("T {a\\{b\\}} 0 0 0 0 1 1 {}\n", [0, 0, 140, 65]),
    ],
    ids=["plain", "rot1", "rot2", "rot3", "flipped", "centred", "lines", "escaped"],
)
def test_the_box_follows_the_text_placement(tmp_path, record, box):
    assert _bounds(tmp_path, record) == box


def test_only_the_texts_of_the_sheet_itself_are_framed(tmp_path):
    """A record inside a property string or an embedded symbol is not a text
    of the sheet, and an unplaceable one is skipped."""
    source = (
        "v {xschem version=3.4.7 file_version=1.2}\n"
        "G {}\n"
        'K {format="\nT {quoted} 900 900 0 0 1 1 {}"}\n'
        "C {block.sym} 0 0 0 0 {name=x1}\n"
        "[\nT {embedded} 900 900 0 0 1 1 {}\n]\n"
        "T {short} 900 900\n"
        "T {huge} inf 0 0 0 1 1 {}\n"
        "T 900\n" + _PLAIN
    )

    assert _bounds(tmp_path, source) == [100, 200, 170, 265]


def test_a_sheet_without_texts_has_no_box(tmp_path):
    assert _bounds(tmp_path, "N 0 0 10 0 {lab=X}\n") == []


def test_an_unreadable_sheet_is_an_error(tmp_path):
    with pytest.raises(NetlistError, match="could not read schematic"):
        _text_bounds(str(tmp_path))
