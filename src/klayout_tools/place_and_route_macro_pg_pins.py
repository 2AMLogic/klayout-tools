"""Hard-macro supply pins for ``klt place-and-route`` (issue #11122).

pdngen reaches a macro's ``USE POWER``/``USE GROUND`` pin only with a via
stack from above (the macro PDN grid), so a boundary pin whose layer is
obstructed above and below cannot be connected that way. This module holds:

- the request side: the macro's supply pins and ``macros[].pg_pin_stubs``;
- :func:`stub_lines`, the Tcl that draws a same-layer stub after ``pdngen``
  (``place_and_route_macro_pg_pins.tcl``), and the parser of its report;
- the ``power.macro_pg_pins`` response block and its warnings. The contact
  check behind it is :mod:`.place_and_route_macro_pg_contact`.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

from ._tcl import tcl_literal
from .lef_blocks import lef_statements
from .place_and_route_base import PlaceAndRouteError
from .place_and_route_macro_pg_contact import contact_report

_STUB_MARKER = "KLT_PG_STUB"
_WARNING = "macro P/G pin (issue #11122): "
#: Pins named by one warning before it points at the response field instead.
_WARNING_PINS = 10


def _block_name(keyword: str, tokens: Iterator[str]) -> str | None:
    """What ``END`` repeats to close this block; ``None`` for a bare ``END``."""
    if keyword == "PIN":
        return next(tokens, "")
    return keyword if keyword == "TIMING" else None


def _lef_pin_statements(
    tokens: Iterator[str], cell: str
) -> Iterator[tuple[str, str, list[str]]]:
    """``(pin, keyword, arguments)`` for each statement inside a ``PIN`` of
    ``MACRO cell``, its ``PORT`` blocks included."""
    for word in tokens:
        if word.upper() == "MACRO" and next(tokens, None) == cell:
            break
    #: The open blocks, by the name that closes each.
    blocks: list[str | None] = [cell]
    for word in tokens:
        keyword = word.upper()
        if keyword == "END":
            if blocks.pop() is not None:
                next(tokens, None)
            if not blocks:
                return
        elif keyword in ("PIN", "PORT", "OBS", "DENSITY", "TIMING"):
            blocks.append(_block_name(keyword, tokens))
        elif keyword != ";":
            # A statement: its arguments run to the next ``;``.
            args = list(iter(lambda: next(tokens, ";"), ";"))
            pin = blocks[1] if len(blocks) > 1 else None
            if pin is not None and args:
                yield pin, keyword, args


def _lef_supply_pins(lef_path: str, cell: str) -> dict[str, list[str]]:
    """``{pin: [PORT layer, ...]}`` for the ``USE POWER``/``USE GROUND`` pins
    of ``MACRO cell``, in LEF declaration order.

    Read token by token, without comments or ``PROPERTY`` statements
    (:func:`~.lef_blocks.lef_statements`). The header reader needs ``PIN`` and
    ``END`` on their own lines, and a pin it skips would be missing from both
    the stubs and the contact report.
    """
    with open(lef_path, encoding="utf-8", errors="replace") as handle:
        statements = lef_statements(handle.read())
    tokens = iter(statements.replace(";", " ; ").split())
    uses: dict[str, str] = {}
    #: ``{pin: {layer: None}}``, an ordered set.
    layers: dict[str, dict[str, None]] = {}
    for pin, keyword, args in _lef_pin_statements(tokens, cell):
        if keyword == "USE":
            uses[pin] = args[0].upper()
        elif keyword == "LAYER":
            layers.setdefault(pin, {})[args[0]] = None
    return {
        pin: list(layers.get(pin, {}))
        for pin, use in uses.items()
        if use in ("POWER", "GROUND")
    }


def macro_pg_record(
    lef_path: str,
    macro_cell_name: str,
    stubs: Any,
    label: str,
) -> dict[str, Any]:
    """The supply-pin fields of one validated ``request.macros[]`` record.

    ``power_ground_layers`` is every routing layer those pins have ``PORT``
    geometry on, in LEF declaration order (issue #2635): the lower layer of the
    ``add_pdn_connect`` a macro PDN grid needs (:func:`_macro_pdn_grid_lines`).
    It is ``[]`` for a macro with no supply ``PORT`` at all, a legitimate state
    the caller handles.

    ``stubs`` is the raw ``pg_pin_stubs`` value. Asking for stubs on a macro
    whose LEF gives no supply pin a ``PORT`` is an error: nothing could be
    connected.
    """
    if stubs is not None and not isinstance(stubs, bool):
        raise PlaceAndRouteError(f"{label}.pg_pin_stubs must be a boolean")
    pins = _lef_supply_pins(lef_path, macro_cell_name)
    layers = list(dict.fromkeys(layer for ports in pins.values() for layer in ports))
    if stubs and not layers:
        raise PlaceAndRouteError(
            f"{label}.pg_pin_stubs needs a USE POWER/GROUND pin with PORT "
            f"geometry, and MACRO '{macro_cell_name}' in {lef_path} declares none"
        )
    return {
        "power_ground_layers": layers,
        "power_ground_pins": sorted(pins),
        "pg_pin_stubs": bool(stubs),
    }


def check_stubs_have_power(
    macros: list[dict[str, Any]], power: dict[str, Any] | None
) -> None:
    """A stub starts at the PDN ``request.power`` builds, so it needs one."""
    for index, macro in enumerate(macros):
        if power is None and macro["pg_pin_stubs"]:
            raise PlaceAndRouteError(
                f"request.macros[{index}].pg_pin_stubs needs request.power: "
                "a stub starts at a strap of that power grid"
            )


def _requested(macros: list[dict[str, Any]]) -> list[tuple[str, str]]:
    return [
        (macro["instance"], pin)
        for macro in macros
        if macro.get("pg_pin_stubs")
        for pin in macro["power_ground_pins"]
    ]


def stub_lines(macros: list[dict[str, Any]]) -> list[str]:
    """Tcl run right after ``pdngen``: ``[]`` unless a macro asked for stubs,
    so every other request's script is unchanged."""
    requested = _requested(macros)
    if not requested:
        return []
    helpers = Path(__file__).with_suffix(".tcl").read_text(encoding="utf-8")
    arguments = " ".join(tcl_literal(value) for pair in requested for value in pair)
    return [*helpers.splitlines(), f"klt_pg_stubs [list {arguments}]"]


def parse_stub_report(stdout: str) -> list[dict[str, Any]]:
    """One entry per ``KLT_PG_STUB`` line of a floorplan stage's stdout."""
    entries = []
    for line in stdout.splitlines():
        marker, *fields = line.split("\t")
        if marker != _STUB_MARKER or len(fields) != 10:
            continue
        instance, pin, outcome, net, layer, *coords, reason = fields
        entries.append(
            {
                "instance": instance,
                "pin": pin,
                "outcome": outcome,
                "net": net or None,
                "layer": layer or None,
                "bbox_um": [float(c) for c in coords] if coords[0] else None,
                "reason": reason or None,
            }
        )
    return entries


def stub_fields(stage: str, completed: Any) -> dict[str, Any]:
    """The floorplan stage entry's ``macro_pg_stubs``, from its stdout; ``{}``
    for every other stage and every run that asked for no stubs.
    ``completed`` is duck-typed on ``stdout``."""
    entries = (
        parse_stub_report(completed.stdout or "") if stage == "floorplan" else None
    )
    return {"macro_pg_stubs": entries} if entries else {}


def _stub_entries(
    macros: list[dict[str, Any]], stages: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """One entry per requested pin. A pin the stage did not report is a
    failure, never an omission."""
    reported = {
        (entry["instance"], entry["pin"]): entry
        for entry in (stages[0].get("macro_pg_stubs", []) if stages else [])
    }
    return [
        reported.get((instance, pin))
        or {
            "instance": instance,
            "pin": pin,
            "outcome": "failed",
            "net": None,
            "layer": None,
            "bbox_um": None,
            "reason": "the floorplan stage reported no result for this pin",
        }
        for instance, pin in _requested(macros)
    ]


def attach(
    power_info: dict[str, Any],
    power: dict[str, Any] | None,
    macros: list[dict[str, Any]],
    stages: list[dict[str, Any]],
    def_path: str | None,
    tech_lef: str,
) -> None:
    """Set ``power_info["macro_pg_pins"]``: ``None`` without ``request.power``
    or without macros, else the contact check on ``def_path`` plus one
    ``stubs`` entry per pin ``pg_pin_stubs`` asked for."""
    power_info["macro_pg_pins"] = (
        None
        if power is None or not macros
        else {
            **contact_report(def_path, tech_lef, macros),
            "stubs": _stub_entries(macros, stages),
        }
    )


def _named(entries: list[dict[str, Any]], detail: str) -> str:
    """``instance.pin (<detail>)`` for the first few entries."""
    names = [
        f"{entry['instance']}.{entry['pin']}"
        + (f" ({entry[detail]})" if entry[detail] else "")
        for entry in entries[:_WARNING_PINS]
    ]
    if len(entries) > _WARNING_PINS:
        names.append(f"and {len(entries) - _WARNING_PINS} more")
    return "; ".join(names)


def response_warnings(power_info: dict[str, Any]) -> list[str]:
    """The ``warnings`` entries for ``power_info["macro_pg_pins"]``."""
    block = power_info.get("macro_pg_pins")
    if not block:
        return []
    warnings = []
    failed = [entry for entry in block["stubs"] if entry["outcome"] == "failed"]
    if failed:
        warnings.append(
            f"{_WARNING}pg_pin_stubs could not connect {_named(failed, 'reason')} "
            "(power.macro_pg_pins.stubs)"
        )
    if block["status"] == "unmeasured":
        warnings.append(
            f"{_WARNING}whether wiring touches the macro supply pins was not "
            f"measured: {block['reason']}"
        )
    elif block["untouched"]:
        warnings.append(
            f"{_WARNING}no wiring of its net touches "
            f"{_named(block['untouched'], 'net')} after the PDN run, so each is "
            "unpowered (power.macro_pg_pins.untouched)"
        )
    return warnings
