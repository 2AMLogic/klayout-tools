"""The ``-fields`` columns of ``klt sta``'s stage tables (issue #11198):
``fanout``, ``cap_pf`` and ``slew_ns`` on every stage row, and the session's
unit scales they are derived from.

:mod:`klayout_tools.post_route_sta_stages` owns the stage tables and their
gates; this module owns reading ``report_checks -fields {fanout capacitance
slew}``'s three extra leading columns, which are *positional*: the engine
right-aligns every numeric column to the end of its header word and prints
nothing for a blank one, so a row's token count varies (6 / 3 / 0 / 0 / 3 on
the rows below) and the columns are sliced by header position, never counted.

Engine facts, measured on OpenROAD 26Q3-1510 (sky130A ``tt_025C_1v80`` and
ihp ``sg13g2``)::

    Fanout         Cap        Slew       Delay        Time   Description
    ---------------------------------------------------------------------
                          0.000000    0.000000    0.000000   clock clk (rise edge)
         6    0.013320    0.086369    0.389014    0.389014 v ff0/Q (dfxtp_1)
                          0.086369    0.000000    0.389014 v ff1/D (dfxtp_1)

- Fanout and Cap are filled on driver output rows and blank on an endpoint
  input row and on a clock pin row; Slew is on every pin row.
- ``::sta::unit_scale <kind>`` returns the Liberty unit in Farads / seconds
  (float, e.g. ``9.999999960041972e-13`` for pF); the printed columns are in
  that unit.
"""

from __future__ import annotations

import re
from typing import Any

#: Issue #11198: the row every stage block opens with, the engine's own
#: unit scales (``::sta::unit_scale``, Farads and seconds) as the two
#: strings that command printed, empty when it is unavailable:
#: ``UNITS\t<capacitance_scale_F>\t<time_scale_s>``.
STAGE_UNITS_ROW = "UNITS"

#: The ``-fields`` every stage query asks ``report_checks`` for (issue
#: #11198): the three extra leading columns ``fanout``, ``capacitance`` and
#: ``slew``. Blank on rows they do not apply to; a blank column is ``null``.
STAGE_FIELDS = "fanout capacitance slew"


def units_lines() -> list[str]:
    """The ``UNITS`` row with the session's unit scales (issue #11198):
    ``::sta::unit_scale`` in Farads and seconds, or empty strings when the
    engine does not expose it -- never a guessed scale."""
    return [
        "if {[catch {::sta::unit_scale capacitance} klt_cap_scale]} { "
        'set klt_cap_scale "" }',
        "if {[catch {::sta::unit_scale time} klt_time_scale]} { "
        'set klt_time_scale "" }',
        'puts "UNITS\\t$klt_cap_scale\\t$klt_time_scale"',
    ]


def parse_stage_units(text: str) -> tuple[float | None, float | None]:
    """``(capacitance_scale_F, time_scale_s)`` from the first
    :data:`STAGE_UNITS_ROW` row in ``text``, either ``None`` when absent or
    blank."""
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) == 3 and parts[0] == STAGE_UNITS_ROW:
            return _scale_or_none(parts[1]), _scale_or_none(parts[2])
    return None, None


def _scale_or_none(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if value > 0 and abs(value) != float("inf") else None


#: The table's header row: ``[Fanout  Cap  Slew]  Delay  Time  Description``.
_HEADER_RE = re.compile(
    r"^\s*(?:(?P<fields>Fanout\s+Cap\s+Slew)\s+)?Delay\s+Time\s+Description\s*$"
)
#: Header word -> its width; a numeric column is right-aligned to the end of
#: its header word (verified live, OpenROAD 26Q3-1510, sky130A and sg13g2).
_HEADER_WORDS = (("Fanout", 6), ("Cap", 3), ("Slew", 4), ("Delay", 5), ("Time", 4))


def _column_ends(region: list[str]) -> dict[str, int] | None:
    """``{header word: column end}`` from the table's header row, or
    ``None`` when the region has none. ``Fanout``/``Cap``/``Slew`` are
    present only for a ``-fields`` table (issue #11198)."""
    for line in region:
        if _HEADER_RE.match(line):
            return {
                word: line.index(word) + width
                for word, width in _HEADER_WORDS
                if word in line
            }
    return None


def _row_fields(line: str, ends: dict[str, int] | None) -> dict[str, Any]:
    """The three ``-fields`` columns of one raw stage row by their header
    positions (issue #11198): ``{fanout, cap, slew}`` as the engine printed
    them, each ``None`` where the column is blank or the table has no
    ``-fields`` header. A slice that is not a clean number is ``None`` too --
    a column is never guessed."""
    blank: dict[str, Any] = {"fanout": None, "cap": None, "slew": None}
    if ends is None or not {"Fanout", "Cap", "Slew"} <= ends.keys():
        return blank
    fields: dict[str, Any] = {}
    for name, start, stop in (
        ("fanout", 0, ends["Fanout"]),
        ("cap", ends["Fanout"], ends["Cap"]),
        ("slew", ends["Cap"], ends["Slew"]),
    ):
        text = line[start:stop].strip()
        try:
            fields[name] = float(text) if text else None
        except ValueError:
            fields[name] = None
    if fields["fanout"] is not None:
        fields["fanout"] = int(fields["fanout"])
    return fields


def _stage_fields(
    fields: dict[str, Any], units: tuple[float | None, float | None]
) -> dict[str, Any]:
    """The three stage fields as reported (issue #11198): ``fanout`` is the
    engine's own count; ``cap_pf`` scales the engine's column, which is in
    its Liberty's capacitance unit, to pF through the session's unit scale
    and is ``null`` when that scale is unknown; ``slew_ns`` scales the time
    column the same way, and without a scale is read as ns exactly as
    ``incr_ns`` / ``path_ns`` are. A blank column stays ``null``, never 0."""
    cap_scale, time_scale = units
    return {
        "fanout": fields["fanout"],
        "cap_pf": (
            round(fields["cap"] * cap_scale / 1e-12, 6)
            if fields["cap"] is not None and cap_scale is not None
            else None
        ),
        "slew_ns": (
            round(fields["slew"] * (time_scale or 1e-9) / 1e-9, 6)
            if fields["slew"] is not None
            else None
        ),
    }
