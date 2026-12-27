"""What ``klt netlist --render`` asks xschem to draw, and what it reads back.

Split from :mod:`klayout_tools.netlist_render` (issue #11345). xschem's own
``--svg`` export is not enough without an X server: it frames the sheet by its
wires and symbols only, so a standalone text outside them is cut off, and
whether it could load a symbol shows in the picture only when the instance
draws its text. So klt drives the export: :data:`RENDER_TCL` frames the whole
sheet, prints it, and then writes down the instances xschem could not resolve.
:func:`frame_svg_text` fits the finished plot to the text that xschem emitted,
including its tab expansion and rotated baselines.

It also recognises an rc file xschem could not execute, which xschem reports
and then carries on from, with whatever libraries it has left.
"""

from __future__ import annotations

import math
import os
import re
import stat
import xml.etree.ElementTree as ET
from collections.abc import Iterator

from .netlist_diagnostics import (
    _RECORD_TAG_RE,
    _record_end,
    _string_end,
    require_named_symbol_references,
)
from .netlist_export import NetlistError

_PLOTFILE_ENV = "KLT_RENDER_PLOTFILE"
_REPORT_ENV = "KLT_RENDER_REPORT"
_BOUNDS_ENV = "KLT_RENDER_TEXT_BOUNDS"

#: Run by xschem after it has loaded the sheet (``--command``). xschem's
#: bounding box covers wires, shapes and symbols with their text; the sheet's
#: own texts are added from :func:`_text_bounds`. The area gets a margin and
#: the image's 10:7 shape, so the drawing is centred. The report, one
#: NUL-terminated symbol reference per unresolved instance, is written last,
#: so its presence shows the whole script ran. Paths arrive in the
#: environment and so need no Tcl quoting.
RENDER_TCL = "; ".join(
    (
        "lassign [xschem get bbox] x1 y1 x2 y2",
        f"foreach {{a b c d}} $env({_BOUNDS_ENV}) "
        "{set x1 [expr {min($x1, $a)}]; set y1 [expr {min($y1, $b)}]; "
        "set x2 [expr {max($x2, $c)}]; set y2 [expr {max($y2, $d)}]}",
        "set cx [expr {($x1 + $x2) / 2.0}]",
        "set cy [expr {($y1 + $y2) / 2.0}]",
        "set w [expr {max(($x2 - $x1) * 0.525 + 10, "
        "(($y2 - $y1) * 0.525 + 10) / 0.7)}]",
        "set h [expr {$w * 0.7}]",
        f"xschem print svg $env({_PLOTFILE_ENV}) 1000 700 "
        "[expr {$cx - $w}] [expr {$cy - $h}] [expr {$cx + $w}] [expr {$cy + $h}]",
        f"set tmp_report $env({_REPORT_ENV}).tmp",
        "set out [open $tmp_report w]",
        "fconfigure $out -encoding utf-8 -translation lf",
        "for {set i 0} {$i < [xschem get instances]} {incr i} "
        '{if {[xschem getprop instance $i cell::type] eq "missing"} '
        r'{puts -nonewline $out "[xschem getprop instance $i cell::name]\0"}}',
        "close $out",
        f"file rename $tmp_report $env({_REPORT_ENV})",
    )
)

#: World units per character and per line of xschem text at scale 1, rounded
#: up: on 3.4.7 the SVG font size is 52 units per unit of scale.
_CHAR_WIDTH = 35.0
_LINE_HEIGHT = 65.0

_ESCAPE_RE = re.compile(r"\\(.)", re.DOTALL)

#: xschem's report of an rc file it could not execute, with the Tcl error.
_RCFILE_FAILURE_RE = re.compile(
    r"^Tcl_AppInit\(\) error: can not execute .*(?:\n.+){0,3}", re.MULTILINE
)


def _text_records(source: str) -> Iterator[tuple[str, list[str], str]]:
    """``(string, placement fields, attributes)`` of each ``T`` record of the
    sheet itself, not of a symbol embedded in it."""
    pos = embedded = 0
    while match := _RECORD_TAG_RE.search(source, pos):
        tag, start = match.group(), match.start()
        pos = _record_end(source, start, tag)
        if tag in "[]":
            embedded = max(0, embedded + (1 if tag == "[" else -1))
        elif tag == "T" and not embedded:
            brace = source.find("{", start, pos)
            if brace < 0:
                continue
            end = _string_end(source, brace)
            fields, _, attributes = source[end:pos].partition("{")
            string = _ESCAPE_RE.sub(r"\1", source[brace + 1 : end - 1])
            yield string, fields.split(), attributes


def _read_sheet(schematic: str) -> str:
    """Read the regular file that supplies the top-sheet render checks."""
    try:
        # A FIFO can block in open() itself. Check the opened file so a
        # symlink change between validation and this read cannot bypass it.
        with open(
            schematic,
            encoding="utf-8",
            errors="replace",
            newline="",
            opener=lambda path, flags: os.open(
                path, flags | getattr(os, "O_NONBLOCK", 0)
            ),
        ) as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise NetlistError(f"schematic is not a regular file: {schematic}")
            return handle.read()
    except OSError as exc:
        raise NetlistError(f"could not read schematic {schematic}: {exc}") from exc


def _text_bounds(source: str) -> str:
    """Initial plot area for xschem, which culls objects outside it."""
    xs: list[float] = []
    ys: list[float] = []
    for string, fields, attributes in _text_records(source):
        try:
            x, y, rot, flip, xscale, yscale = (float(value) for value in fields[:6])
        except ValueError:
            continue
        if not all(map(math.isfinite, (x, y, rot, flip, xscale, yscale))):
            continue
        lines = string.expandtabs().split("\n")
        width = max(map(len, lines)) * _CHAR_WIDTH * xscale
        height = len(lines) * _LINE_HEIGHT * yscale
        left = -width / 2 if "hcenter=true" in attributes else 0.0
        top = -height / 2 if "vcenter=true" in attributes else 0.0
        for dx in (left, left + width):
            for dy in (top, top + height):
                # xschem mirrors about the anchor, then turns in quarters.
                across = -dx if flip else dx
                turned = ((across, dy), (-dy, across), (-across, -dy), (dy, -across))
                rx, ry = turned[int(rot) % 4]
                xs.append(x + rx)
                ys.append(y + ry)
    return f"{min(xs)} {min(ys)} {max(xs)} {max(ys)}" if xs else ""


def sheet_env(
    env: dict[str, str] | None, schematic: str, plotfile: str, report: str
) -> dict[str, str]:
    """The child environment :data:`RENDER_TCL` reads its inputs from."""
    source = _read_sheet(schematic)
    if not source.startswith("#!"):
        require_named_symbol_references([(schematic, source)])
    return {
        **(os.environ if env is None else env),
        _PLOTFILE_ENV: plotfile,
        _REPORT_ENV: report,
        _BOUNDS_ENV: _text_bounds(source.replace("\r\n", "\n").replace("\r", "\n")),
    }


# xschem emits one text element per displayed line. Its transform places the
# baseline at (x, y) and, for vertical text, turns it 270 degrees.
_TEXT_TRANSFORM = re.compile(
    r"translate\(([-+.\deE]+),\s*([-+.\deE]+)\)( rotate\(270\))?"
)
_SVG_NS = "{http://www.w3.org/2000/svg}"

#: The two places framing edits in the bytes xschem wrote: the opening of the
#: root's start tag, and the whole background rectangle over the canvas.
_ROOT_START_RE = re.compile(rb"<svg(?=\s)")
_BACKGROUND_RE = re.compile(
    rb'<rect(?=[^<>]*\sclass="l0")(?=[^<>]*\swidth="1000")'
    rb'(?=[^<>]*\sheight="700")[^<>]*/>'
)


def _ink_bounds(element: ET.Element) -> tuple[float, float, float, float] | None:
    """Conservative ink box in the coordinate system of xschem's plot."""
    placement = _TEXT_TRANSFORM.fullmatch(element.get("transform", ""))
    if placement is None or not element.text:
        return None
    try:
        x, y = map(float, placement.group(1, 2))
        em = float(element.get("font-size", ""))
    except ValueError:
        return None  # Only xschem's numeric SVG text placements use this framing.
    # SVG uses the viewer's font. Allow wide/bold glyphs and overhang.
    # Measure the emitted spaces, including the project's own tab expansion.
    spaces = element.text.count(" ")
    advance = em * (0.7 * spaces + 1.25 * (len(element.text) - spaces))
    left, right = -0.25 * em, advance + 0.25 * em
    top, bottom = -1.25 * em, 0.4 * em
    if placement[3]:
        return x + top, y - right, x + bottom, y - left
    return x + left, y + top, x + right, y + bottom


def frame_svg_text(root: ET.Element, data: bytes) -> bytes:
    """Extend xschem's viewBox if the text it actually drew exceeds the plot.

    ``root`` is ``data`` parsed, and is only read. The edits are made in
    ``data`` itself: serializing the tree again would rename every element
    with a namespace prefix and drop declarations and comments.
    """
    canvas = root.get("width"), root.get("height")
    if canvas != ("1000", "700") or "viewBox" in root.attrib:
        return data
    x1, y1, x2, y2 = 0.0, 0.0, 1000.0, 700.0
    for element in root.iter(_SVG_NS + "text"):
        box = _ink_bounds(element)
        if box is not None:
            left, top, right, bottom = box
            x1, y1 = min(x1, left), min(y1, top)
            x2, y2 = max(x2, right), max(y2, bottom)
    if (x1, y1, x2, y2) == (0, 0, 1000, 700):
        return data
    # Preserve the canvas aspect ratio and centre the enlarged plot.
    width = max(x2 - x1, (y2 - y1) / 0.7)
    height = width * 0.7
    x, y = (x1 + x2 - width) / 2, (y1 + y2 - height) / 2
    if not all(map(math.isfinite, (x, y, width, height))):
        raise NetlistError(
            "xschem wrote a text placement outside the SVG coordinate range"
        )
    view_box = f'<svg viewBox="{x} {y} {width} {height}"'
    data, found = _ROOT_START_RE.subn(view_box.encode("ascii"), data, count=1)
    if not found:
        raise NetlistError(
            "xschem wrote an SVG with text beyond the plot, and klt found no "
            "plain `<svg` start tag to enlarge its view box in, so the image "
            "was not published"
        )
    background = f'<rect class="l0" x="{x}" y="{y}" width="{width}" height="{height}"/>'
    return _BACKGROUND_RE.sub(background.encode("ascii"), data, count=1)


def read_unresolved(report: str) -> list[str]:
    """The symbol reference of every instance xschem could not resolve."""
    with open(report, "rb") as handle:
        data = handle.read()
    if data and not data.endswith(b"\0"):
        raise NetlistError("xschem wrote an incomplete unresolved-symbol report")
    return data.decode("utf-8").split("\0")[:-1]


def require_rcfiles_loaded(output: str, stdout: str, stderr: str) -> None:
    """Refuse the image when xschem could not execute an rc file: it carries
    on, and can draw stock symbols where the project's own were meant."""
    found = _RCFILE_FAILURE_RE.search(f"{stderr}\n{stdout}")
    if found:
        raise NetlistError(
            "xschem could not execute an rc file, so the libraries it sets up "
            "may be missing or replaced by stock ones, and the image was not "
            f"published. Nothing was written to {output}: a file already there "
            f"is untouched. xschem reported:\n{found.group().strip()}"
        )
