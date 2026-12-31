"""Supply-pin connection rules for hard macros, and the count of instance
supply pins left without a net or tied to the opposite rail (issue #10923).

The per-library ``add_global_connection`` table names the platform's own
pin names (``^VDD$``, ``VPWR``, ...), and ``library.power_pins`` can only
replace it whole. A hard macro whose supply pins carry other names kept
them: ``global_connect`` binds nothing, ``pdngen`` logs ``[WARNING PDN-0189]
Supply pin <instance>/<pin> is not connected to any net.`` and moves on, and
the response still reported the preset as applied.

- ``request.power.global_connections[]`` adds rules on top of whatever pin
  table is in effect. :func:`validate_global_connections` validates them
  and :func:`global_connection_lines` emits every rule before
  ``global_connect``: those naming their own ``net`` (a secondary supply
  domain, issue #12386), then the table's, then the role-only ones.
- :func:`supply_probe_lines` appends a probe behind ``pdngen`` over the
  instance terminals of signal type POWER or GROUND. It counts those
  belonging to no net -- the population ``PDN-0189`` names -- and,
  separately, those on the opposite rail: a POWER terminal on a ground
  net or a GROUND terminal on a power net, primary or declared by a rule.
  A rule pattern broader than meant does the latter, and only the engine
  knows what a pattern bound.
- :func:`finish_stage` reads the probe into the floorplan stage entry's
  ``unconnected_supplies`` and ``crossed_supplies`` blocks, which a resumed
  run replays from its record, announces them to stderr and, under
  ``request.power.require_connected_supplies``, fails the stage.
  :func:`response_block` restates a block in the response's ``power``
  member and :func:`supply_warnings` both in its ``warnings``.

Nothing here straps a macro. A rule only ties a pin to a net; the pin still
needs metal to reach the grid (``macros[].halo`` and a strap above the pin's
own layer). ``pdngen`` builds the primary pair's grid only, so nothing this
flow draws reaches a secondary net.

Measured on OpenROAD 26Q3-1510-g6cb3f2b704 (2026-12-24): ``getSigType``
answers ``POWER``/``GROUND`` as strings, a net-less ``getNet`` answers
``NULL``, a rule without a primary flag and with ``-inst_pattern`` binds
only its matching instances, and ``pdngen`` warns ``PDN-0189`` for exactly
the pins the probe counts as open. Rules that swap a macro's two roles bind
its pins to the opposite nets, silently but for the probe's second count.

Measured on the same build (2026-12-31): when two rules match a pin the one
added first binds it, whatever the names are, and a rule without
``-power``/``-ground`` creates a SIGNAL net, which the router would route.
"""

from __future__ import annotations

import re
from typing import Any

from . import _warn
from .place_and_route_base import PlaceAndRouteError, format_warning_line
from .place_and_route_macro_pg_pins import stub_fields
from .place_and_route_power_pins import applied_power_pins

_BEGIN = "===KLT_UNCONNECTED_SUPPLIES_BEGIN==="
_END = "===KLT_UNCONNECTED_SUPPLIES_END==="
_FAILED = "KLT_UNCONNECTED_SUPPLIES_FAILED"

_UNCONNECTED = "unconnected_supplies"
_CROSSED = "crossed_supplies"
#: Per stage-entry and response field: the probe's (count, pin) line markers.
_MARKERS = {
    _UNCONNECTED: ("KLT_UNCONNECTED_SUPPLY_COUNT", "KLT_UNCONNECTED_SUPPLY"),
    _CROSSED: ("KLT_CROSSED_SUPPLY_COUNT", "KLT_CROSSED_SUPPLY"),
}

_SAMPLE_LIMIT = 20
_WARNING = {
    _UNCONNECTED: "unconnected supply pins (issue #10923): ",
    _CROSSED: "crossed supply pins (issue #10923): ",
}
_FIELD = "request.power.global_connections"
_GATE = "request.power.require_connected_supplies"
_RULE_KEYS = frozenset({"net_role", "net", "pin_pattern", "inst_pattern"})
_NET_ROLES = ("power", "ground")
#: A rule's own ``net``: a spelling Tcl, DEF and Verilog all read back unchanged.
_NET_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_ADVICE = {
    _UNCONNECTED: (
        "no request.power.global_connections rule or library pin table matches "
        "them; add a rule naming the macro's supply pins (and its net, for a "
        "separate supply domain). A rule ties a pin to a net -- it does not "
        "strap the macro: macros[].halo and a strap above the pin's own layer "
        "are still needed"
    ),
    _CROSSED: (
        "check the net_role and pin_pattern (and any net) of every "
        "request.power.global_connections rule and library pin table entry that "
        "matches them, and any netlist connection to them"
    ),
}


def _report_lines(found: str, field: str) -> tuple[str, ...]:
    """The probe's Tcl printing one field's count and bounded sample from the
    list variable ``found``."""
    count, pin = _MARKERS[field]
    return (
        f'  puts "{count} [llength ${found}]"',
        f"  foreach klt_term [lrange ${found} 0 [expr {{$klt_limit - 1}}]] {{",
        f'    puts "{pin} $klt_term"',
        "  }",
    )


_PROC = (
    "proc klt_unconnected_supplies {klt_limit klt_powers klt_grounds} {",
    "  set klt_open {}",
    "  set klt_crossed {}",
    "  foreach klt_inst [[ord::get_db_block] getInsts] {",
    "    foreach klt_iterm [$klt_inst getITerms] {",
    "      set klt_sig [$klt_iterm getSigType]",
    '      if {$klt_sig ne "POWER" && $klt_sig ne "GROUND"} continue',
    "      set klt_net [$klt_iterm getNet]",
    '      if {$klt_net eq "NULL"} {',
    "        set klt_list klt_open",
    "      } else {",
    '        if {$klt_sig eq "POWER"} {',
    "          set klt_rails $klt_grounds",
    "        } else {",
    "          set klt_rails $klt_powers",
    "        }",
    "        if {[$klt_net getName] ni $klt_rails} continue",
    "        set klt_list klt_crossed",
    "      }",
    '      lappend $klt_list "[$klt_inst getName]/[[$klt_iterm getMTerm] getName]"',
    "    }",
    "  }",
    *_report_lines("klt_open", _UNCONNECTED),
    *_report_lines("klt_crossed", _CROSSED),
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


def _rule_net(value: Any, where: str) -> str:
    """A rule's own ``net`` name."""
    if not isinstance(value, str) or not value:
        raise PlaceAndRouteError(f"{where} must be a non-empty string when given")
    if _NET_NAME.fullmatch(value) is None:
        raise PlaceAndRouteError(
            f"{where} cannot be passed to Tcl safely: a net name is a letter or "
            "underscore followed by letters, digits and underscores"
        )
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
    named = {"net": _rule_net(entry["net"], f"{where}.net")} if "net" in entry else {}
    return {
        "net_role": net_role,
        **named,
        "pin_pattern": _connection_pattern(
            entry.get("pin_pattern"), f"{where}.pin_pattern", required=True
        ),
        "inst_pattern": _connection_pattern(
            entry.get("inst_pattern", ".*"), f"{where}.inst_pattern", required=False
        ),
    }


def validate_global_connections(
    raw: Any, power_net: str, ground_net: str
) -> list[dict[str, str]]:
    """The validated ``request.power.global_connections`` rules, each
    ``{net_role, pin_pattern, inst_pattern}`` with the instance pattern
    defaulting to ``.*``, plus ``net`` for a rule that names one; ``[]`` when
    the field is omitted. ``power_net``/``ground_net`` are the primary pair:
    no net may be declared in both roles."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise PlaceAndRouteError(f"{_FIELD} must be a list when given")
    rules = [_validate_global_connection(entry, i) for i, entry in enumerate(raw)]
    roles = {power_net: "power", ground_net: "ground"}
    for i, rule in enumerate(rules):
        if "net" not in rule:
            continue
        declared = roles.setdefault(rule["net"], rule["net_role"])
        if declared != rule["net_role"]:
            raise PlaceAndRouteError(
                f"{_FIELD}[{i}].net '{rule['net']}' is already the {declared} "
                "net (request.power.power_net/ground_net or an earlier rule); "
                "one net cannot take both supply roles"
            )
    return rules


def validate_require_connected_supplies(raw: Any) -> bool:
    """``request.power.require_connected_supplies``, a boolean."""
    if not isinstance(raw, bool):
        raise PlaceAndRouteError(f"{_GATE} must be a boolean when given")
    return raw


def _supply_net(power: dict[str, Any], net_role: str) -> str:
    """The request's net a rule's ``net_role`` names."""
    return power["power_net"] if net_role == "power" else power["ground_net"]


def _rule_line(net: str, inst_pattern: str, pin_pattern: str, flag: str = "") -> str:
    return (
        f"add_global_connection -net {{{net}}} -inst_pattern {{{inst_pattern}}} "
        f"-pin_pattern {{{pin_pattern}}}{flag}"
    )


def global_connection_lines(
    power: dict[str, Any], cell_library: str, library: dict[str, Any] | None
) -> list[str]:
    """Every ``add_global_connection`` rule, in the order ``global_connect``
    applies them; the first rule that matches a pin binds it.

    1. The caller's rules that name a ``net``, in request order, so the
       library table cannot claim a pin the request sends elsewhere. Each
       carries ``-power``/``-ground``, which types the net it creates as a
       special POWER/GROUND net the router leaves alone.
    2. The effective pin table's (``library.power_pins`` when given, else the
       built-in entry), each primary with its own flag.
    3. The caller's role-only rules, without a flag: additive, on the
       primary pair.
    """
    rules = power.get("global_connections", ())
    lines = [
        _rule_line(
            rule["net"],
            rule["inst_pattern"],
            rule["pin_pattern"],
            f" -{rule['net_role']}",
        )
        for rule in rules
        if "net" in rule
    ]
    lines += [
        _rule_line(
            _supply_net(power, net_role),
            ".*",
            pin_pattern,
            f" -{net_role}" if is_primary else "",
        )
        for net_role, pin_pattern, is_primary in applied_power_pins(
            cell_library, library
        )
    ]
    lines += [
        _rule_line(
            _supply_net(power, rule["net_role"]),
            rule["inst_pattern"],
            rule["pin_pattern"],
        )
        for rule in rules
        if "net" not in rule
    ]
    return lines


def _tcl_role_nets(power: dict[str, Any], net_role: str) -> str:
    """The Tcl list of every net of ``net_role``: the primary one, then each a
    caller rule names."""
    nets = [_supply_net(power, net_role)]
    nets += [
        rule["net"]
        for rule in power.get("global_connections", ())
        if "net" in rule and rule["net_role"] == net_role
    ]
    return f"[list {' '.join(f'{{{net}}}' for net in dict.fromkeys(nets))}]"


def supply_probe_lines(
    power: dict[str, Any], sample_limit: int = _SAMPLE_LIMIT
) -> list[str]:
    """The probe: Tcl appended after ``pdngen`` that prints the count of
    instance supply pins with no net, then up to ``sample_limit`` of their
    ``<instance>/<pin>`` names, then the same for the pins on a net of the
    opposite role. It runs inside ``catch`` -- a failure costs the counts
    (reported unmeasured, with the engine's reason), never the stage."""
    call = (
        f"klt_unconnected_supplies {sample_limit} "
        f"{_tcl_role_nets(power, 'power')} {_tcl_role_nets(power, 'ground')}"
    )
    guarded = "if {[catch {" + call + "} klt_supply_error]} {"
    return [
        f'puts "{_BEGIN}"',
        *_PROC,
        guarded,
        f'  puts "{_FAILED} $klt_supply_error"',
        "}",
        f'puts "{_END}"',
    ]


def parse_supply_report(
    stdout: str, field: str = _UNCONNECTED
) -> dict[str, Any] | None:
    """One ``field`` block (``unconnected_supplies`` or ``crossed_supplies``)
    from a floorplan stage's stdout: ``count``, a bounded ``sample`` of
    ``<instance>/<pin>`` names, and the ``reason`` the count could not be
    measured. ``None`` when the script carried no probe (``request.power``
    omitted).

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
    count_marker, pin_marker = _MARKERS[field]
    count: int | None = None
    sample: list[str] = []
    reason: str | None = None
    for line in body.splitlines():
        marker, _, rest = line.partition(" ")
        if marker == count_marker:
            try:
                count = int(rest)
            except ValueError:
                pass
        elif marker == pin_marker:
            sample.append(rest)
        elif marker == _FAILED:
            reason = rest.strip() or "the engine reported no cause"
    if count is None and reason is None:
        reason = "the engine printed no count"
    return {"count": count, "sample": sample[:_SAMPLE_LIMIT], "reason": reason}


def response_block(
    stages: list[dict[str, Any]], field: str = _UNCONNECTED
) -> dict[str, Any] | None:
    """The response's ``power.<field>``: the floorplan stage's measurement,
    or ``None`` when there is none to restate."""
    return stages[0].get(field) if stages else None


def _findings(field: str, block: dict[str, Any]) -> str:
    """What was measured, in the words the warning and the refusal share."""
    names = ", ".join(block["sample"])
    unlisted = block["count"] - len(block["sample"])
    if unlisted > 0:
        names += f", and {unlisted} more"
    one = block["count"] == 1
    pins = f"{block['count']} instance supply {'pin' if one else 'pins'}"
    after = "after global_connect and pdngen"
    if field == _UNCONNECTED:
        return f"{pins} {'has' if one else 'have'} no net {after}: {names}"
    return (
        f"{pins} {'sits' if one else 'sit'} on the opposite rail {after} (a POWER "
        f"pin on a ground net, or a GROUND pin on a power net): {names}"
    )


def _block_warnings(field: str, block: dict[str, Any] | None) -> list[str]:
    """The ``warnings`` entries for one ``field`` block: nothing when no pin
    was found or nothing was probed, otherwise the count with its sample, or
    that it went unmeasured."""
    if block is None:
        return []
    if block["count"] is None:
        return [f"{_WARNING[field]}not measured: {block['reason']} (power.{field})"]
    if block["count"] == 0:
        return []
    return [
        f"{_WARNING[field]}{_findings(field, block)}. {_ADVICE[field]} (power.{field})"
    ]


def supply_warnings(stages: list[dict[str, Any]]) -> list[str]:
    """The response ``warnings`` slice, read off the floorplan stage entry --
    which a resumed run replays from its record."""
    return [
        warning
        for field in _MARKERS
        for warning in _block_warnings(field, response_block(stages, field))
    ]


def _refusal(field: str, block: dict[str, Any] | None) -> str | None:
    """Why ``require_connected_supplies`` fails on one ``field`` block, or
    ``None`` when it found no pin. An unmeasured count fails too: the gate
    cannot vouch for what it could not measure."""
    if block is None or block["count"] is None:
        reason = (
            "the stage script carried no probe" if block is None else block["reason"]
        )
        return (
            f"the supply pin counts were not measured ({reason}), so the supplies "
            "cannot be confirmed connected"
        )
    if block["count"] == 0:
        return None
    return f"{_findings(field, block)}. {_ADVICE[field]}"


def finish_stage(
    stage: str, completed: Any, power: dict[str, Any] | None
) -> dict[str, Any]:
    """Called as each stage ends, for that stage entry's own fields.

    The floorplan stage returns ``{"unconnected_supplies": block,
    "crossed_supplies": block}`` read from its stdout (``None`` when the
    script carried no probe), plus ``macro_pg_stubs`` when supply pin stubs
    were asked for (issue #11122). For a ``request.power`` run it also announces a
    nonzero or unmeasured count to stderr -- a route that fails later never
    assembles a response to carry it -- and, under
    ``require_connected_supplies``, raises :class:`PlaceAndRouteError` naming
    the pins while either count is nonzero or unmeasured. Every other stage
    returns ``{}``. ``completed`` is duck-typed on ``stdout``.
    """
    if stage != "floorplan":
        return {}
    blocks = {
        field: parse_supply_report(completed.stdout or "", field) for field in _MARKERS
    }
    for field, block in blocks.items():
        for warning in _block_warnings(field, block):
            _warn.warn(format_warning_line(warning))
    if power is not None and power.get("require_connected_supplies", False):
        # An unmeasured probe reads the same for both fields: say it once.
        refusals = dict.fromkeys(
            _refusal(field, block) for field, block in blocks.items()
        )
        message = "; ".join(refusal for refusal in refusals if refusal is not None)
        if message:
            raise PlaceAndRouteError(f"{_GATE}: {message}")
    return {**blocks, **stub_fields(stage, completed)}
