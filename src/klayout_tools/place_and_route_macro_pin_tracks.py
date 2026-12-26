"""Macro pin figures against the routing tracks that cross them (issue #10922).

The detailed router gives a terminal an access point only where a routing
track crosses one of its pin figures. A terminal with none ends in

    [WARNING DRT-0418] Term <instance>/<pin> has no pins on routing grid

and its net stays open however long routing runs. OpenROAD prints that when
the route stage starts, after floorplan, placement, CTS and global routing
have been paid for, and only in its own log. The condition depends on the
pin figures, the track patterns and the macro origin alone, so this module
evaluates it in the floorplan stage, as soon as ``make_tracks`` has run:

- :func:`pin_track_probe_lines` appends a read-only probe to the floorplan
  script. It asks OpenDB for every track pattern, and for which terminals of
  the requested macros the router checks, including their integer pin figures.
- :func:`parse_pin_track_report` places those figures, applies the rule of
  :mod:`klayout_tools.place_and_route_pin_tracks`, and searches for the
  nearest origin at which every checked pin is on a track.
- :func:`pin_track_fields` puts the block into the floorplan stage entry's
  ``macro_pin_tracks`` field, warns about each macro affected, and, where
  ``macros[].require_pins_on_track`` is set, fails the stage.

Limit: which terminals are checked is read at the floorplan stage, not again
at the route stage.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from . import _warn
from ._tcl import tcl_literal
from .place_and_route_base import PlaceAndRouteError, format_warning_line
from .place_and_route_pin_tracks import (
    Figure,
    TrackLayer,
    Tracks,
    nearest_on_track_offset,
    off_track_pins,
    placed_figure,
)

_PREFIX = "KLT_PIN_TRACKS"

#: Pins a warning or an error names before counting the rest.
_NAMED = 8

_WARNING = "macro pins off routing tracks (issue #10922): "

#: The error code of a floorplan stage failed by ``require_pins_on_track``.
OFF_TRACK_CODE = "macro_pins_off_track"


def pin_track_probe_lines(macros: list[dict[str, Any]]) -> list[str]:
    """Tcl appended to the floorplan script after ``write_db``: the track
    patterns, and the terminals the router checks, for ``macros``.

    Read-only, so it must precede the macro pin gap probe, which empties the
    design. It runs inside ``catch``: a failure costs the report, never the
    stage. ``[]`` without macros.
    """
    if not macros:
        return []
    helpers = Path(__file__).with_suffix(".tcl").read_text(encoding="utf-8")
    names = " ".join(tcl_literal(macro["instance"]) for macro in macros)
    return [
        *helpers.splitlines(),
        "if {[catch {",
        "  klt_pin_track_grid",
        f"  klt_pin_track_terms [list {names}]",
        "} klt_pin_track_error]} {",
        f'  puts "{_PREFIX} FAILED $klt_pin_track_error"',
        "}",
    ]


def _lines(stdout: str) -> Iterator[tuple[str, str, list[str]]]:
    """``(kind, remainder, fields)`` of every probe line in a floorplan
    stage's stdout; the engine's own lines are left out."""
    for raw in stdout.splitlines():
        marker, _, rest = raw.partition(" ")
        if marker == _PREFIX:
            kind, _, remainder = rest.partition(" ")
            yield kind, remainder, remainder.split()


def _grid(stdout: str) -> tuple[Tracks, tuple[int, int] | None, str | None]:
    """The track patterns, ``(dbu, manufacturing grid)`` and the failure
    reason the probe printed."""
    tracks: Tracks = {}
    units: tuple[int, int] | None = None
    failed: str | None = None
    for kind, remainder, fields in _lines(stdout):
        if kind == "FAILED":
            failed = remainder.strip() or failed
        elif kind == "UNITS" and len(fields) == 2 and (numbers := _ints(fields)):
            units = (numbers[0], numbers[1])
        elif kind == "LAYER" and len(fields) == 3:
            tracks[fields[0]] = TrackLayer(fields[1], unidirectional=fields[2] == "1")
        elif kind == "PATTERN":
            numbers = _ints(fields[2:])
            # A pattern left out would read as a missing track.
            if (
                len(fields) != 5
                or fields[0] not in tracks
                or fields[1] not in ("X", "Y")
                or numbers is None
                or numbers[2] <= 0
            ):
                failed = "the engine reported a track pattern that cannot be read"
                continue
            layer = tracks[fields[0]]
            pattern = (numbers[0], numbers[1], numbers[2])
            if fields[1] == "X":
                tracks[fields[0]] = replace(layer, x=(*layer.x, pattern))
            else:
                tracks[fields[0]] = replace(layer, y=(*layer.y, pattern))
    return tracks, units, failed


def _placed_figures(fields: list[str], info: dict[str, Any]) -> list[Figure] | None:
    """Decode one complete pin. An incomplete group is missing evidence."""
    if len(fields) % 5:
        return None
    figures = []
    for index in range(0, len(fields), 5):
        coords = _ints(fields[index + 1 : index + 5])
        if coords is None:
            return None
        figures.append(
            placed_figure(fields[index], coords, info["orientation"], info["origin"])
        )
    return figures


def _terms(stdout: str) -> dict[str, dict[str, Any]]:
    """Per instance: whether it was found, its master and type, and the
    terminals the router checks."""
    instances: dict[str, dict[str, Any]] = {}
    for kind, _, fields in _lines(stdout):
        if kind == "MISSING" and len(fields) == 1:
            instances[fields[0]] = {"found": False}
        elif kind == "INSTANCE" and len(fields) == 9:
            coords = _ints(fields[4:6] + fields[7:])
            if coords is None:
                continue
            instances[fields[0]] = {
                "found": True,
                "master": fields[1],
                "type": fields[2],
                "is_block": fields[3] == "1",
                "location": (coords[0], coords[1]),
                "orientation": fields[6],
                "origin": (coords[2], coords[3]),
                "pins": {},
                "unread": set(),
            }
        elif kind in ("PIN", "UNREAD") and len(fields) >= 2:
            info = instances.get(fields[0])
            if info and info["found"]:
                figures = _placed_figures(fields[2:], info) if kind == "PIN" else None
                if figures is None:
                    info["unread"].add(fields[1])
                else:
                    info["pins"][fields[1]] = figures
    return instances


def _facts(
    stdout: str,
) -> tuple[Tracks, tuple[int, int] | None, dict[str, dict[str, Any]], str | None]:
    """The track patterns, ``(dbu, manufacturing grid)``, per-instance facts
    and the probe's failure reason, from a floorplan stage's stdout."""
    tracks, units, failed = _grid(stdout)
    return tracks, units, _terms(stdout), failed


def _ints(fields: Sequence[str]) -> list[int] | None:
    try:
        return [int(field) for field in fields]
    except ValueError:
        return None


def _um(value: int, dbu: int) -> float:
    return round(value / dbu, 6)


def _macro_record(
    macro: dict[str, Any],
    tracks: Tracks,
    units: tuple[int, int] | None,
    info: dict[str, Any] | None,
    failed: str | None,
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "instance": macro["instance"],
        "cell": None,
        "status": "unmeasured",
        "reason": failed,
        "checked_pin_count": None,
        "off_track_pin_count": None,
        "off_track_pins": None,
        "on_track_offset_um": None,
        "on_track_origin_um": None,
    }
    if failed is not None:
        return record
    if units is None or units[0] <= 0 or units[1] < 0:
        record["reason"] = "the engine reported no track patterns"
        return record
    dbu, grid = units
    if info is None:
        record["reason"] = "the engine reported nothing for the instance"
        return record
    if not info["found"]:
        record["reason"] = "the instance is not in the design"
        return record
    record["cell"] = info["master"]
    if not info["is_block"]:
        record["status"] = "not_checked"
        record["reason"] = (
            f"master type {info['type']} is not BLOCK; the detailed router "
            "does not check its pins"
        )
        return record
    pins = info["pins"]
    off = off_track_pins(pins, tracks)
    unread = sorted(info["unread"])
    record.update(checked_pin_count=len(pins) + len(unread), off_track_pins=off)
    if unread:
        record["unmeasured_pins"] = unread
        record["reason"] = f"OpenDB geometry unavailable for pin(s) {_names(unread)}"
        return record
    offset = nearest_on_track_offset(
        pins, tracks, origin=info["location"], grid=grid or 1
    )
    shift = [_um(value, dbu) for value in offset] if offset is not None else None
    record.update(
        status="measured",
        reason=None,
        off_track_pin_count=len(off),
        on_track_offset_um=shift,
        on_track_origin_um=(
            [
                _um(info["location"][0] + offset[0], dbu),
                _um(info["location"][1] + offset[1], dbu),
            ]
            if offset is not None
            else None
        ),
    )
    return record


def parse_pin_track_report(stdout: str, macros: list[dict[str, Any]]) -> dict[str, Any]:
    """The ``macro_pin_tracks`` block from a floorplan stage's stdout.

    ``status`` is ``"measured"`` unless a macro could not be evaluated, then
    ``"unmeasured"`` with a ``reason`` and ``null`` totals. A macro whose
    master the router does not check is ``"not_checked"`` with the reason,
    never counted as having zero off-track pins.
    """
    tracks, units, instances, failed = _facts(stdout)
    records = [
        _macro_record(macro, tracks, units, instances.get(macro["instance"]), failed)
        for macro in macros
    ]
    unmeasured = [record for record in records if record["status"] == "unmeasured"]
    measured = [record for record in records if record["status"] == "measured"]
    return {
        "status": "unmeasured" if unmeasured else "measured",
        "reason": "; ".join(
            f"{record['instance']}: {record['reason']}" for record in unmeasured
        )
        or None,
        "off_track_pin_count": (
            sum(record["off_track_pin_count"] for record in measured)
            if not unmeasured
            else None
        ),
        "off_track_macro_count": (
            sum(1 for record in measured if record["off_track_pin_count"])
            if not unmeasured
            else None
        ),
        "macros": records,
    }


def _names(pins: Sequence[str]) -> str:
    named = ", ".join(pins[:_NAMED])
    return named if len(pins) <= _NAMED else f"{named} and {len(pins) - _NAMED} more"


def _signed(value: float) -> str:
    return f"{value:+g}" if value else "0"


def _offset_text(record: dict[str, Any]) -> str:
    offset = record["on_track_offset_um"]
    if record["status"] == "unmeasured":
        return "the nearest on-track origin is unknown"
    if offset is None:
        return "no manufacturing-grid origin puts every pin on a track"
    return (
        "the nearest origin with every pin on a track is offset by "
        f"({_signed(offset[0])}, {_signed(offset[1])}) um"
    )


def _failure_count(record: dict[str, Any]) -> str:
    count = len(record["off_track_pins"])
    return f"at least {count}" if record["status"] == "unmeasured" else str(count)


def _macro_warning(record: dict[str, Any]) -> str:
    pins = record["off_track_pins"]
    return (
        f"{_WARNING}{record['instance']} has {_failure_count(record)} of "
        f"{record['checked_pin_count']} checked pins that no routing track "
        f"crosses ({_names(pins)}); {_offset_text(record)}. The detailed "
        "router gives such a pin no access point and leaves its net open "
        "(DRT-0418); move the macro, or set macros[].require_pins_on_track "
        "to fail here (stages[0].macro_pin_tracks)"
    )


def _block_warnings(block: dict[str, Any] | None) -> list[str]:
    if block is None:
        return []
    warnings = [
        _macro_warning(record) for record in block["macros"] if record["off_track_pins"]
    ]
    if block["status"] == "unmeasured":
        warnings.append(
            f"{_WARNING}the check could not run: {block['reason']}. "
            "stages[0].macro_pin_tracks still lists each macro"
        )
    return warnings


def with_require_pins_on_track(
    macros: list[dict[str, Any]], raw: Any, error_cls: type[Exception]
) -> list[dict[str, Any]]:
    """Record on each validated macro its ``require_pins_on_track``, read
    from ``raw``, the request's own ``macros``, and validated there (issue
    #10922). The request layer builds the records without it.
    """
    if raw is None:
        return macros
    for index, (record, entry) in enumerate(zip(macros, raw, strict=True)):
        value = entry.get("require_pins_on_track", False)
        if not isinstance(value, bool):
            raise error_cls(
                f"request.macros[{index}].require_pins_on_track must be a boolean"
            )
        record["require_pins_on_track"] = value
    return macros


def refuse_off_track(
    block: dict[str, Any] | None, macros: list[dict[str, Any]]
) -> None:
    """Fail the floorplan stage when a macro with ``require_pins_on_track``
    has a checked pin no track crosses, naming the macro and the pins
    (issue #10922). Only pins with proven failures trigger the opt-in.
    """
    strict = [
        macro["instance"] for macro in macros if macro.get("require_pins_on_track")
    ]
    flagged = [
        record
        for record in (block or {}).get("macros", [])
        if record["instance"] in strict and record["off_track_pins"]
    ]
    if not flagged:
        return
    clauses = [
        f"macro {record['instance']} has {_failure_count(record)} checked "
        f"pin(s) that no routing track crosses (DRT-0418): "
        f"{_names(record['off_track_pins'])}. {_offset_text(record).capitalize()}"
        for record in flagged
    ]
    raise PlaceAndRouteError(
        "openroad 'floorplan' stage failed: "
        + "; ".join(clauses)
        + " (macros[].require_pins_on_track)",
        code=OFF_TRACK_CODE,
        details={"macro_pin_tracks": block},
    )


def pin_track_fields(
    stage: str, completed: Any, macros: list[dict[str, Any]]
) -> dict[str, Any]:
    """The floorplan stage entry's ``macro_pin_tracks`` field, from that
    stage's stdout; ``{}`` for every other stage and ``null`` without macros.

    Each warning is written to stderr here, before placement starts, so a
    run that fails later still shows it. With
    ``macros[].require_pins_on_track``, a macro with off-track pins fails the
    stage with the block in the error's ``details``. ``completed`` is
    duck-typed on ``stdout``.
    """
    if stage != "floorplan":
        return {}
    block = parse_pin_track_report(completed.stdout or "", macros) if macros else None
    for warning in _block_warnings(block):
        _warn.warn(format_warning_line(warning))
    refuse_off_track(block, macros)
    return {"macro_pin_tracks": block}


def pin_track_warnings(stages: list[dict[str, Any]]) -> list[str]:
    """The response ``warnings`` slice, from the floorplan stage entry a
    resumed run replays from its record."""
    return _block_warnings(stages[0].get("macro_pin_tracks") if stages else None)
