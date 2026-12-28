"""How ``klt netlist --render`` frames a sheet (issue #11345).

The Python half of :mod:`klayout_tools.netlist_render_sheet`: the box around
the sheet's standalone texts, which xschem's own bounding box leaves out
without an X server. The live half is in
``test_netlist_render_real_xschem.py``.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET

import pytest

from klayout_tools.netlist import NetlistError
from klayout_tools.netlist_render_sheet import _read_sheet, _text_bounds, frame_svg_text

#: Two characters on one line at scale 1: 70 wide, 65 high.
_PLAIN = "T {ab} 100 200 0 0 1 1 {}\n"


def _bounds(source: str) -> list[float]:
    return [float(value) for value in _text_bounds(source.encode()).split()]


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
def test_the_box_follows_the_text_placement(record, box):
    assert _bounds(record) == box


def test_only_the_texts_of_the_sheet_itself_are_framed():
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

    assert _bounds(source) == [100, 200, 170, 265]


@pytest.mark.parametrize("ending", ["\r", "\r\n", "\n"], ids=["cr", "crlf", "lf"])
def test_record_line_endings_are_read_as_xschem_reads_them(ending):
    """A CR alone ends a record, and xschem drops one inside a string."""
    source = f"v {{}}{ending}T {{ab\rcd}} 100 200 0 0 1 1 {{}}{ending}"

    assert _bounds(source) == [100, 200, 240, 265]


@pytest.mark.parametrize(
    "tail",
    ["T 900\n", "T {never closed 900 900 0 0 1 1"],
    ids=["no-string", "open-string"],
)
def test_a_text_record_without_a_closed_string_is_not_framed(tail):
    assert _bounds(_PLAIN + tail) == [100, 200, 170, 265]


def test_a_sheet_without_texts_has_no_box():
    assert _bounds("N 0 0 10 0 {lab=X}\n") == []


def test_an_unreadable_sheet_is_an_error(tmp_path):
    with pytest.raises(NetlistError, match="could not read schematic"):
        _read_sheet(str(tmp_path))


_XSCHEM_SVG = (
    b'<svg xmlns="http://www.w3.org/2000/svg" '
    b'xmlns:xlink="http://www.w3.org/1999/xlink" width="1000" height="700" '
    b'version="1.1">\n<style type="text/css">\n.l0{\n  fill: #000000;\n}\n</style>\n'
    b'<rect class="l0" x="0" y="0" width="1000" height="700"/>\n'
    b"<!-- kept -->\n"
    b'<path class="l1" d="M0 0L1 1"/>\n'
    b'<text xml:space="preserve" font-size="20" '
    b'transform="translate(900, 350)" >WWWWWWWWWW</text>\n</svg>\n'
)


def test_framing_changes_only_the_view_box_and_the_background():
    """The published file stays xschem's: no ``ns0:`` prefixes, and no
    declaration or comment lost, whether or not the view box was enlarged."""
    framed = frame_svg_text(ET.fromstring(_XSCHEM_SVG), _XSCHEM_SVG)

    root = ET.fromstring(framed)
    x, y, width, height = root.attrib["viewBox"].split()
    expected = _XSCHEM_SVG.replace(
        b"<svg ", f'<svg viewBox="{x} {y} {width} {height}" '.encode(), 1
    ).replace(
        b'x="0" y="0" width="1000" height="700"',
        f'x="{x}" y="{y}" width="{width}" height="{height}"'.encode(),
    )
    assert framed == expected


def test_a_root_tag_that_cannot_be_framed_is_refused_not_published_cropped():
    data = _XSCHEM_SVG.decode().encode("utf-16")
    with pytest.raises(NetlistError, match="enlarge its view box"):
        frame_svg_text(ET.fromstring(data), data)


def test_viewbox_includes_a_wide_label_at_the_right_edge():
    """The stub-level counterpart to the optional painted-extent test."""
    data = (
        b'<svg xmlns="http://www.w3.org/2000/svg" width="1000" height="700">'
        b'<text transform="translate(900, 350)" font-size="20">WWWWWWWWWW</text></svg>'
    )
    framed = ET.fromstring(frame_svg_text(ET.fromstring(data), data))
    x, y, width, height = map(float, framed.attrib["viewBox"].split())
    assert x <= 0 and x + width >= 1100
    assert y <= 0 and y + height >= 700
    assert width / height == pytest.approx(10 / 7)
