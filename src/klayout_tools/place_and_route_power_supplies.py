"""Supply-pin connection rules for hard macros, and the count of instance
supply pins left without a net (issue #10923).

The per-library ``add_global_connection`` table names the platform's own
pin names (``^VDD$``, ``VPWR``, ...), and ``library.power_pins`` can only
replace it whole. A hard macro whose supply pins carry other names kept
them: ``global_connect`` binds nothing, ``pdngen`` logs ``[WARNING PDN-0189]
Supply pin <instance>/<pin> is not connected to any net.`` and moves on, and
the response still reported the preset as applied.

- ``request.power.global_connections[]`` adds rules on top of whatever pin
  table is in effect. :func:`validate_global_connections` validates them
  and :func:`global_connection_lines` emits every rule -- the table's, then
  the caller's, additive only (no ``-power``/``-ground``) -- before
  ``global_connect``.
- :func:`supply_probe_lines` appends a probe behind ``pdngen`` that counts
  the instance terminals of signal type POWER or GROUND belonging to no net
  -- the population ``PDN-0189`` names.
- :func:`finish_stage` reads the probe into the floorplan stage entry's
  ``unconnected_supplies`` block, which a resumed run replays from its
  record, announces it to stderr and, under
  ``request.power.require_connected_supplies``, fails the stage.
  :func:`response_block` restates the block in the response's ``power``
  member and :func:`supply_warnings` in its ``warnings``.

Nothing here straps a macro. A rule only ties a pin to a net; the pin still
needs metal to reach the grid (``macros[].halo`` and a strap above the pin's
own layer).

Measured on OpenROAD 26Q3-1510-g6cb3f2b704 (2026-12-24): ``getSigType``
answers ``POWER``/``GROUND`` as strings, a net-less ``getNet`` answers
``NULL``, a rule without a primary flag and with ``-inst_pattern`` binds
only its matching instances, and ``pdngen`` warns ``PDN-0189`` for exactly
the pins the probe counts.
"""

from __future__ import annotations

from typing import Any

from . import _warn
from .place_and_route_base import PlaceAndRouteError, format_warning_line
from .place_and_route_power_pins import applied_power_pins

_BEGIN = "===KLT_UNCONNECTED_SUPPLIES_BEGIN==="
_END = "===KLT_UNCONNECTED_SUPPLIES_END==="
_COUNT = "KLT_UNCONNECTED_SUPPLY_COUNT"
_PIN = "KLT_UNCONNECTED_SUPPLY"
_FAILED = "KLT_UNCONNECTED_SUPPLIES_FAILED"

_SAMPLE_LIMIT = 20
_WARNING = "unconnected supply pins (issue #10923): "
_FIELD = "request.power.global_connections"
_GATE = "request.power.require_connected_supplies"
_RULE_KEYS = frozenset({"net_role", "pin_pattern", "inst_pattern"})
_NET_ROLES = ("power", "ground")
_ADVICE = (
    "no request.power.global_connections rule or library pin table matches "
    "them; add a rule naming the macro's supply pins. A rule ties a pin to a "
    "net -- it does not strap the macro: macros[].halo and a strap above the "
    "pin's own layer are still needed"
)

_PROC = (
    "proc klt_unconnected_supplies {klt_limit} {",
    "  set klt_open {}",
    "  foreach klt_inst [[ord::get_db_block] getInsts] {",
    "    foreach klt_iterm [$klt_inst getITerms] {",
    "      set klt_sig [$klt_iterm getSigType]",
    '      if {$klt_sig ne "POWER" && $klt_sig ne "GROUND"} continue',
    '      if {[$klt_iterm getNet] ne "NULL"} continue',
    '      lappend klt_open "[$klt_inst getName]/[[$klt_iterm getMTerm] getName]"',
    "    }",
    "  }",
    f'  puts "{_COUNT} [llength $klt_open]"',
    "  foreach klt_term [lrange $klt_open 0 [expr {$klt_limit - 1}]] {",
    f'    puts "{_PIN} $klt_term"',
    "  }",
    "}",
)


def _brace_unsafe_reason(text: str) -> str | None:
    """Why ``{text}`` would not hand Tcl the string verbatim, else ``None``.

    Inside braces Tcl substitutes nothing but a backslash-newline and counts
    only the braces a backslash does not quote, so a pattern passes
    unchanged when it has no control character, no trailing backslash (which
    would quote the closing brace) and balanced braces.
    """
    if any(char < " " or char == "\x7f" for char in text):
        return "it contains a control character"
    depth = 0
    index = 0
    while index < len(text):
        char = text[index]
        if char == "\\":
            if index + 1 == len(text):
                return "it ends with a backslash"
            index += 2
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth < 0:
                return "it has an unmatched '}'"
        index += 1
    return "it has an unmatched '{'" if depth else None


def _connection_pattern(value: Any, where: str, *, required: bool) -> str:
    """A pin or instance pattern: a non-empty string that braces pass to
    OpenROAD unchanged."""
    if not isinstance(value, str) or not value:
        lead = "is required and must be" if required else "must be"
        raise PlaceAndRouteError(f"{where} {lead} a non-empty string")
    reason = _brace_unsafe_reason(value)
    if reason is not None:
        raise PlaceAndRouteError(f"{where} cannot be passed to Tcl verbatim: {reason}")
    return value


def _validate_global_connection(entry: Any, i: int) -> dict[str, str]:
    where = f"{_FIELD}[{i}]"
    if not isinstance(entry, dict):
        raise PlaceAndRouteError(f"{where} must be a JSON object")
    unknown = sorted(set(entry) - _RULE_KEYS)
    if unknown:
        raise PlaceAndRouteError(f"{where} has unknown key(s): {', '.join(unknown)}")
    net_role = entry.get("net_role")
    if net_role not in _NET_ROLES:
        raise PlaceAndRouteError(f"{where}.net_role must be 'power' or 'ground'")
    return {
        "net_role": net_role,
        "pin_pattern": _connection_pattern(
            entry.get("pin_pattern"), f"{where}.pin_pattern", required=True
        ),
        "inst_pattern": _connection_pattern(
            entry.get("inst_pattern", ".*"), f"{where}.inst_pattern", required=False
        ),
    }


def validate_global_connections(raw: Any) -> list[dict[str, str]]:
    """The validated ``request.power.global_connections`` rules, each
    ``{net_role, pin_pattern, inst_pattern}`` with the instance pattern
    defaulting to ``.*``; ``[]`` when the field is omitted."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise PlaceAndRouteError(f"{_FIELD} must be a list when given")
    return [_validate_global_connection(entry, i) for i, entry in enumerate(raw)]


def validate_require_connected_supplies(raw: Any) -> bool:
    """``request.power.require_connected_supplies``, a boolean."""
    if not isinstance(raw, bool):
        raise PlaceAndRouteError(f"{_GATE} must be a boolean when given")
    return raw


def _supply_net(power: dict[str, Any], net_role: str) -> str:
    """The request's net a rule's ``net_role`` names."""
    return power["power_net"] if net_role == "power" else power["ground_net"]


def global_connection_lines(
    power: dict[str, Any], cell_library: str, library: dict[str, Any] | None
) -> list[str]:
    """Every ``add_global_connection`` rule, in the order ``global_connect``
    applies them: the effective pin table's (``library.power_pins`` when
    given, else the built-in entry), each with its own primary flag, then
    the caller's ``power.global_connections[]``.

    A caller rule is additive only -- none carries the table's
    ``-power``/``-ground`` primary flag, so a rule never redefines which pin
    ``pdngen`` treats as the net's port.
    """
    lines = []
    for net_role, pin_pattern, is_primary in applied_power_pins(cell_library, library):
        flag = ""
        if is_primary:
            flag = " -power" if net_role == "power" else " -ground"
        lines.append(
            f"add_global_connection -net {{{_supply_net(power, net_role)}}} "
            f"-inst_pattern {{.*}} -pin_pattern {{{pin_pattern}}}{flag}"
        )
    lines += [
        f"add_global_connection -net {{{_supply_net(power, rule['net_role'])}}} "
        f"-inst_pattern {{{rule['inst_pattern']}}} "
        f"-pin_pattern {{{rule['pin_pattern']}}}"
        for rule in power.get("global_connections", ())
    ]
    return lines


def supply_probe_lines(sample_limit: int = _SAMPLE_LIMIT) -> list[str]:
    """The probe: Tcl appended after ``pdngen`` that prints the count of
    instance supply pins with no net, then up to ``sample_limit`` of their
    ``<instance>/<pin>`` names. It runs inside ``catch`` -- a failure costs
    the count (reported unmeasured, with the engine's reason), never the
    stage."""
    guarded = (
        "if {[catch {klt_unconnected_supplies "
        + str(sample_limit)
        + "} klt_supply_error]} {"
    )
    return [
        f'puts "{_BEGIN}"',
        *_PROC,
        guarded,
        f'  puts "{_FAILED} $klt_supply_error"',
        "}",
        f'puts "{_END}"',
    ]


def parse_supply_report(stdout: str) -> dict[str, Any] | None:
    """The ``unconnected_supplies`` block from a floorplan stage's stdout:
    ``count``, a bounded ``sample`` of ``<instance>/<pin>`` names, and the
    ``reason`` the count could not be measured. ``None`` when the script
    carried no probe (``request.power`` omitted).

    A count is never assumed: a probe that failed, or printed none, reports
    ``count: None`` with the reason -- not ``0``. Only the first block is
    read, like every other marker scrape in this flow, so engine chatter
    around it changes nothing.
    """
    begin = stdout.find(_BEGIN)
    if begin < 0:
        return None
    end = stdout.find(_END, begin)
    body = stdout[begin + len(_BEGIN) : end if end >= 0 else len(stdout)]
    count: int | None = None
    sample: list[str] = []
    reason: str | None = None
    for line in body.splitlines():
        marker, _, rest = line.partition(" ")
        if marker == _COUNT:
            try:
                count = int(rest)
            except ValueError:
                pass
        elif marker == _PIN:
            sample.append(rest)
        elif marker == _FAILED:
            reason = rest.strip() or "the engine reported no cause"
    if count is None and reason is None:
        reason = "the engine printed no count"
    return {"count": count, "sample": sample[:_SAMPLE_LIMIT], "reason": reason}


def response_block(stages: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The response's ``power.unconnected_supplies``: the floorplan stage's
    measurement, or ``None`` when there is none to restate."""
    return stages[0].get("unconnected_supplies") if stages else None


def _findings(block: dict[str, Any]) -> str:
    """What was measured, in the words the warning and the refusal share."""
    names = ", ".join(block["sample"])
    unlisted = block["count"] - len(block["sample"])
    if unlisted > 0:
        names += f", and {unlisted} more"
    pin = "pin" if block["count"] == 1 else "pins"
    verb = "has" if block["count"] == 1 else "have"
    return (
        f"{block['count']} instance supply {pin} {verb} no net after "
        f"global_connect and pdngen: {names}"
    )


def _block_warnings(block: dict[str, Any] | None) -> list[str]:
    """The ``warnings`` entries for one ``unconnected_supplies`` block:
    nothing when every supply pin has a net or nothing was probed, otherwise
    the count with its sample, or that it went unmeasured."""
    if block is None:
        return []
    if block["count"] is None:
        return [
            f"{_WARNING}not measured: {block['reason']} (power.unconnected_supplies)"
        ]
    if block["count"] == 0:
        return []
    return [f"{_WARNING}{_findings(block)}. {_ADVICE} (power.unconnected_supplies)"]


def supply_warnings(stages: list[dict[str, Any]]) -> list[str]:
    """The response ``warnings`` slice, read off the floorplan stage entry --
    which a resumed run replays from its record."""
    return _block_warnings(response_block(stages))


def _refusal(block: dict[str, Any] | None) -> str | None:
    """The error ``require_connected_supplies`` raises, or ``None`` when
    every supply pin has a net. An unmeasured count fails too: the gate
    cannot vouch for what it could not measure."""
    if block is None or block["count"] is None:
        reason = (
            "the stage script carried no probe" if block is None else block["reason"]
        )
        return (
            f"{_GATE}: the unconnected supply pin count was not measured "
            f"({reason}), so the supplies cannot be confirmed connected"
        )
    if block["count"] == 0:
        return None
    return f"{_GATE}: {_findings(block)}. {_ADVICE}"


def finish_stage(
    stage: str, completed: Any, power: dict[str, Any] | None
) -> dict[str, Any]:
    """Called as each stage ends, for that stage entry's own fields.

    The floorplan stage returns ``{"unconnected_supplies": block}`` read from
    its stdout (``None`` when the script carried no probe). For a
    ``request.power`` run it also announces a nonzero or unmeasured count to
    stderr -- a route that fails later never assembles a response to carry
    it -- and, under ``require_connected_supplies``, raises
    :class:`PlaceAndRouteError` naming the pins while the count is nonzero or
    unmeasured. Every other stage returns ``{}``. ``completed`` is
    duck-typed on ``stdout``.
    """
    if stage != "floorplan":
        return {}
    block = parse_supply_report(completed.stdout or "")
    for warning in _block_warnings(block):
        _warn.warn(format_warning_line(warning))
    if power is not None and power.get("require_connected_supplies", False):
        message = _refusal(block)
        if message is not None:
            raise PlaceAndRouteError(message)
    return {"unconnected_supplies": block}
