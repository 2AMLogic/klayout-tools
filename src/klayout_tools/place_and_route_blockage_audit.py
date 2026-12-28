"""Tap and end-cap instances inside a macro's placement blockage (issue
#10925).

``klt place-and-route`` writes one ``create_blockage`` per macro that
declares ``macros[].halo`` or ``keepout``, then runs its own ``tapcell``
step, which reads neither field. ``tapcell`` cuts only the rows that meet the
macro -- at OpenROAD's own distance, or by ``library.tapcell.row_cut_halo``
-- and fills every other row at its pitch, straight through the blockage; a
cut row's pieces end at the cut, so the tap nearest the macro in such a
piece sits between the cut and the blockage's edge. On the reporter's
reproducer (``sky130_fd_sc_hd``, one 27.6 x 21.76 um macro with
``keepout: 8``) 14 of 74 tap cells overlapped the blockage while the
response read ``status: "ok"`` with ``warnings: []`` and
``power.placed.status: "complete"``.

Placement is deliberately unchanged. The blockage keeps placer-movable logic
out; tap cells are well ties, and dropping the ones under it could leave
logic near the macro too far from a tie. What was missing is the
disclosure, so this module measures it off the DEF the run wrote and feeds
two additive ``power.placed`` counts and one ``warnings[]`` entry:

- ``tapcells_in_blockage`` / ``endcaps_in_blockage`` -- the instances of the
  library's tap / end-cap master whose footprint, the DEF placement point
  plus the master's LEF ``SIZE``, has a positive-area intersection with a
  blockage rectangle. A cell that only shares an edge with it is outside.
- a ``warnings[]`` entry naming both counts when either is nonzero.

Design notes:

- **Measured zero and "cannot tell" are different answers**, as throughout
  :mod:`klayout_tools.place_and_route_power_audit`. A count is ``0`` only
  when measured as zero: a request with no blockage at all (nothing to
  overlap, so no LEF is read), a library with no master of that kind (as
  ``tapcells``/``endcaps`` are ``0`` for it), or a DEF that holds none of
  the master's instances. It is ``null`` when the DEF carries no ``UNITS``
  or an untrustworthy ``COMPONENTS`` section, or when the cell LEF cannot be
  read, does not declare an instanced master, or declares it without a
  ``SIZE``: no footprint, no measurement, never a fabricated ``0``.
- **One rectangle, shared with the run.** The audit measures against
  ``_macro_blockage_regions`` (in
  :mod:`klayout_tools.place_and_route_macro_halo`), the same rectangles
  ``_macro_blockage_lines`` writes into the floorplan Tcl and
  ``_filler_blockage_lines`` drops around the filler pass.
- **Integer database units.** Every edge -- the blockage's, from microns,
  and each cell's -- is rounded onto the DEF's own ``UNITS DISTANCE
  MICRONS`` grid before the comparison, so a cell that merely abuts the
  blockage is never counted through binary floating point (``0.1 + 0.2`` is
  above ``0.3``).
- **Text parsing, not a DEF reader**, in the power audit's own posture: a
  ``COMPONENTS`` section counts only when its header agrees with the records
  found, the scan stops at the next section boundary, and an instance with
  no ``PLACED``/``FIXED``/``COVER`` point has no footprint to overlap
  anything.
- **Warn, never refuse.** ``status`` and ``power.placed.status`` do not move
  with these counts. A tap cell in the keep-out is documented behaviour
  (``docs/cli/place-and-route.md``, "Macro keep-outs"); a caller who wants
  the band empty states ``library.tapcell.row_cut_halo`` on both axes, which
  cuts every row in it.
"""

from __future__ import annotations

import os
import re
from collections.abc import Collection, Sequence
from typing import Any

from .lef_header import read_lef_header

#: A rectangle as ``(x1, y1, x2, y2)``, in microns or in DEF database units.
Region = tuple[float, float, float, float]

#: The additive ``power.placed`` fields, in the order the masters are passed.
IN_BLOCKAGE_KEYS = ("tapcells_in_blockage", "endcaps_in_blockage")

#: Both counts for a ``power.placed`` block with no evidence behind it -- no
#: DEF at this stage, an unreadable file, a malformed section. Every count in
#: such a block is ``null``, and these are no exception.
IN_BLOCKAGE_UNMEASURED: dict[str, None] = dict.fromkeys(IN_BLOCKAGE_KEYS)

_WARNING = "tap cells inside the macro keep-out blockage (issue #10925): "

_UNITS_RE = re.compile(r"UNITS\s+DISTANCE\s+MICRONS\s+(\d+)\s*;")
_COMPONENTS_BEGIN_RE = re.compile(r"^\s*COMPONENTS\s+(\d+)\s*;\s*$", re.MULTILINE)
#: The line that closes the ``COMPONENTS`` section, or opens the next one:
#: the stop for a file whose own ``END COMPONENTS`` never arrives.
_SECTION_STOP_RE = re.compile(
    r"^\s*(?:END\s+\S+|[A-Z][A-Z0-9]*\s+\d+\s*;)\s*$", re.MULTILINE
)
#: A record's opening words, ``- <instName> <masterName>``, and the whole
#: record up to its ``;``. Continuation lines always start with ``+``
#: (LEF/DEF 5.8 section 6.4), so a leading ``-`` unambiguously opens one.
_COMPONENT_START_RE = re.compile(r"^\s*-\s+(\S+)\s+(\S+)", re.MULTILINE)
_COMPONENT_STATEMENT_RE = re.compile(r"^\s*-\s+(\S+)\s+(\S+)([^;]*);", re.MULTILINE)
_PLACED_RE = re.compile(r"\+\s*(?:PLACED|FIXED|COVER)\s+\(\s*(-?\d+)\s+(-?\d+)\s*\)")


def in_blockage_counts(
    def_text: str,
    blockages: Sequence[Region],
    cell_lef: str | None,
    tapcell_master: str | None,
    endcap_master: str | None,
) -> dict[str, int | None]:
    """``{"tapcells_in_blockage": n, "endcaps_in_blockage": n}`` for the DEF
    ``def_text``: how many of each master's placed instances lie inside any
    rectangle of ``blockages`` (microns), with the master's footprint taken
    from the merged cell LEF at ``cell_lef``. The zero/``null`` rules are the
    module docstring's."""
    if not blockages:
        return dict.fromkeys(IN_BLOCKAGE_KEYS, 0)
    masters = tuple(master for master in (tapcell_master, endcap_master) if master)
    sized = _master_sizes(cell_lef, masters)
    placed = _placed_origins(def_text, masters)
    regions = (
        [] if placed is None else [_to_units(region, placed[0]) for region in blockages]
    )
    return {
        key: _in_any(master, sized, placed, regions)
        for key, master in zip(
            IN_BLOCKAGE_KEYS, (tapcell_master, endcap_master), strict=True
        )
    }


def blockage_overlap_warning(placed: dict[str, Any]) -> list[str]:
    """The ``warnings[]`` entry for tap or end-cap instances inside a
    blockage: one string naming both ``power.placed`` counts when either is
    nonzero, ``[]`` for zeros and for ``null`` counts (nothing was
    measured). The DEF is named by file only, never by its host path (issue
    #6146)."""
    tapcells = placed.get("tapcells_in_blockage")
    endcaps = placed.get("endcaps_in_blockage")
    if not tapcells and not endcaps:
        return []
    name = os.path.basename(placed.get("def_path") or "")
    source = f"DEF '{name}'" if name else "The DEF"
    return [
        f"{_WARNING}{source} places {_count(tapcells)} tapcell(s) and "
        f"{_count(endcaps)} endcap(s) inside a macros[].halo/keepout placement "
        "blockage (power.placed.tapcells_in_blockage, "
        "power.placed.endcaps_in_blockage). The blockage binds the placer "
        "only: tapcell reads neither field, so tap cells along the rows and "
        "the end caps at cut row ends can land inside it. To keep the band "
        "empty, state library.tapcell.row_cut_halo on both axes at or beyond "
        "the keep-out, which cuts every row in it -- a row cut, not a "
        "placement-only keep-out (see docs/cli/place-and-route.md, "
        "'Macro keep-outs')"
    ]


def _count(value: int | None) -> str:
    return "unknown" if value is None else str(value)


def _master_sizes(
    cell_lef: str | None, masters: tuple[str, ...]
) -> dict[str, tuple[float, float]]:
    """``master -> (width, height)`` in microns for the named masters the LEF
    at ``cell_lef`` declares with a ``SIZE``. ``{}`` when none is named, the
    file cannot be read, or it declares none of them -- a master missing from
    the result is what leaves its count ``null``."""
    if cell_lef is None or not masters:
        return {}
    try:
        header = read_lef_header(cell_lef)
    except OSError:
        return {}
    return {
        macro["name"]: (macro["width_um"], macro["height_um"])
        for macro in header["macros"]
        if macro["name"] in masters
        and None not in (macro["width_um"], macro["height_um"])
    }


def _placed_origins(
    def_text: str, masters: Collection[str]
) -> tuple[int, dict[str, list[tuple[int, int]]]] | None:
    """``(database units per micron, master -> placement points)`` for the
    named masters, or ``None`` when the DEF cannot place a cell: no
    ``UNITS``, or a ``COMPONENTS`` section whose header disagrees with the
    records found. An instance with no placement point is not listed."""
    units = _UNITS_RE.search(def_text)
    section = _components_section(def_text)
    if units is None or section is None:
        return None
    origins: dict[str, list[tuple[int, int]]] = {}
    for _name, master, body in _COMPONENT_STATEMENT_RE.findall(section):
        if master not in masters:
            continue
        placed = _PLACED_RE.search(body)
        if placed:
            origins.setdefault(master, []).append((int(placed[1]), int(placed[2])))
    return int(units[1]), origins


def _components_section(def_text: str) -> str | None:
    """The ``COMPONENTS`` section's own lines, or ``None`` unless its header
    is present and agrees with the number of records found."""
    header = _COMPONENTS_BEGIN_RE.search(def_text)
    if header is None:
        return None
    stop = _SECTION_STOP_RE.search(def_text, header.end())
    body = def_text[header.end() : stop.start() if stop else len(def_text)]
    if len(_COMPONENT_START_RE.findall(body)) != int(header[1]):
        return None
    return body


def _to_units(region: Region, units: int) -> tuple[int, int, int, int]:
    """A microns rectangle rounded onto the DEF's database grid."""
    x1, y1, x2, y2 = region
    return (round(x1 * units), round(y1 * units), round(x2 * units), round(y2 * units))


def _in_any(
    master: str | None,
    sized: dict[str, tuple[float, float]],
    placed: tuple[int, dict[str, list[tuple[int, int]]]] | None,
    regions: Sequence[tuple[int, int, int, int]],
) -> int | None:
    """How many of ``master``'s placed instances lie inside any region."""
    if master is None:
        return 0  # the library has no such master, so it placed none
    if placed is None:
        return None
    units, origins = placed
    sites = origins.get(master, ())
    size = sized.get(master)
    if not sites:
        return 0
    if size is None:
        return None
    width, height = (round(um * units) for um in size)
    return sum(
        1 for x, y in sites if _intersects((x, y, x + width, y + height), regions)
    )


def _intersects(
    rect: tuple[int, int, int, int], regions: Sequence[tuple[int, int, int, int]]
) -> bool:
    """Positive-area intersection of ``rect`` with any region: sharing only
    an edge is not inside."""
    x1, y1, x2, y2 = rect
    return any(
        x1 < bx2 and bx1 < x2 and y1 < by2 and by1 < y2
        for bx1, by1, bx2, by2 in regions
    )
