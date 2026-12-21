"""``constraints.multicycle_paths`` (issue #6921): the standalone-STA half
of the four-phase-sequencer timing exception #6908 asked for -- declare a
setup/hold multiplier pair on a selected set of register-to-register paths,
apply it as paired ``set_multicycle_path`` commands, and measure what it
bought on exactly those paths, with and without the entry.

Born split out of :mod:`klayout_tools.post_route_sta` (the per-file size
ratchet, issue #2766) in the shape of
:mod:`klayout_tools._sta_clock_uncertainty`: pure functions, a lazy
``PostRouteStaError`` import, and no verb-module import at load time -- so
``place_and_route`` (issue #6923) can reuse the validator and the paired
emitter without loading the ``klt sta`` verb. Its sibling ``klt sta``
timing exceptions -- ``constraints.false_path_from`` (issue #2968) and the
edge-qualified ``constraints.false_path_edges`` (issue #10036) -- live in
:mod:`klayout_tools._sta_false_paths`; both families are emitted between the
I/O delays and the report block.

Selector grammar (bounded, data-only): ``from``/``to``/``through`` are each
one non-empty string over ``[A-Za-z0-9_./*?\\[\\]]`` -- ``*`` and ``?`` are
the only wildcards, ``[`` and ``]`` are literal (bus names such as
``q[0]``), never character classes, and anything else (whitespace, ``{ } ;
$ \\ "`` or a leading ``-``) is rejected as malformed before the engine
runs. ``from``/``to`` name register instances or pins; ``through`` names
pins. Roles are resolved with the engine inside the session
(``get_cells``/``get_pins -quiet``; a register is an instance with a
liberty clock pin, decided by the engine's own ``is_clock`` pin property --
never by a regex on the netlist), and every selector is emitted through
:func:`klayout_tools._tcl.tcl_literal` so it is quoted as data.

Ports and edges (issue #10036) are opt-in, so a request without them
generates a byte-identical script. Per side an entry names exactly one of
``from`` / ``from_port`` (resp. ``to`` / ``to_port``): a ``*_port`` selector
resolves through ``get_ports -quiet`` only, a legacy ``from``/``to`` through
``get_cells``/``get_pins`` only, never a fallback from one to the other. An
optional ``from_edge`` / ``to_edge`` (``rise`` | ``fall``) turns the
``-from`` / ``-to`` option of every emitted and measured selection into
``-rise_from`` / ``-fall_from`` / ``-rise_to`` / ``-fall_to``. Any such
qualifier selects the qualified form of the resolution block (the per-entry
loop tuple carries each endpoint's kind, request key and option); an
unqualified request keeps the #6921 block byte for byte.

The measurement itself -- the per-entry ``find_timing_paths`` over the
identical ``-from/-through/-to`` selection in the with-run and in one extra
"without" session per entry that keeps every other entry in place, the
``matched_endpoints`` count, and the "no timed path" / null-with-reason
rules -- is parsed and assembled by
:mod:`klayout_tools.post_route_sta_multicycle`.
"""

from __future__ import annotations

from typing import Any, Literal

from ._jsonnum import is_int
from ._tcl import tcl_literal as _tcl_literal
from .post_route_sta_errors import PostRouteStaError

#: Entry keys: per side exactly one of ``from`` / ``from_port`` (resp.
#: ``to`` / ``to_port``) and ``setup`` / ``hold`` required; ``through``,
#: ``from_edge`` and ``to_edge`` optional. Anything else is a request error.
MULTICYCLE_KEYS = (
    "from",
    "from_port",
    "from_edge",
    "through",
    "to",
    "to_port",
    "to_edge",
    "setup",
    "hold",
)

#: The edge a qualified endpoint may name, spelled as the SDC option infix
#: (``-rise_from``, ``-fall_to``, ...). Anything else is a request error.
EDGES = ("rise", "fall")

#: The request keys that switch an entry to the qualified resolution form.
_QUALIFIER_KEYS = ("from_port", "to_port", "from_edge", "to_edge")

#: The bounded selector alphabet: letters, digits, ``_ . / [ ]`` plus the
#: two wildcards ``*`` and ``?``. ``[``/``]`` are literal (bus names), so a
#: selector can never be a Tcl character class.
SELECTOR_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_./[]*?"
)

#: Brackets the in-session selector-resolution error rows (one
#: ``MCPERR\\t<index>\\t<field> <problem> [<detail>]`` per rejected entry);
#: a non-empty block ends the session with :data:`_MCP_EXIT_CODE`.
MCPERR_BEGIN = "===KLT_STA_MCPERR_BEGIN==="
MCPERR_END = "===KLT_STA_MCPERR_END==="

#: Brackets the per-entry path measurements: one
#: ``MCP\\t<index>\\t<max|min>\\t<slack_ns>\\t<endpoint>`` row per timed
#: path end of the selection, or ``MCPERR\\t<index>\\tmeasure\\t<error>``
#: when that side's query itself failed.
MCP_BEGIN = "===KLT_STA_MCP_BEGIN==="
MCP_END = "===KLT_STA_MCP_END==="

#: The in-session request-error exit code -- the same code
#: ``post_route_sta``'s port check uses, so both name-check failures are
#: "rejected request", not "engine crash".
_MCP_EXIT_CODE = 3

#: One row per endpoint per path group per side: enough to enumerate every
#: distinct endpoint of the selection without an unbounded report, the same
#: ``-group_path_count``/``-endpoint_path_count`` bounding
#: ``post_route_sta_instance_paths`` established (issue #5754).
_MCP_GROUP_PATH_COUNT = 100000


#: The trailing comment tag on every applied ``set_multicycle_path`` line
#: (``... ;# klt mcp <index>``): the marker the per-entry "without" session
#: filters its own two lines out by. Comments are legal Tcl, and a request
#: without entries never sees this block, so legacy byte-identity holds.
def _mcp_tag(index: int) -> str:
    return f" ;# klt mcp {index}"


# --------------------------------------------------------------------------- #
# Request validation (pure Python, before any engine runs)
# --------------------------------------------------------------------------- #


def _validate_selector(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value:
        raise PostRouteStaError(f"{field} must be a non-empty selector string")
    bad = sorted(set(value) - SELECTOR_CHARS)
    if bad:
        raise PostRouteStaError(
            f"{field} is a malformed selector ({value!r}: disallowed "
            "character(s) "
            + " ".join(repr(ch) for ch in bad)
            + " -- allowed are letters, digits, '_', '.', '/', '[', ']', "
            "'*' and '?')"
        )
    return value


def _validate_multiplier(value: Any, field: str) -> int:
    if not is_int(value) or value < 1:
        raise PostRouteStaError(f"{field} must be a positive integer (got {value!r})")
    return value


def _validate_edge(value: Any, field: str) -> str:
    if value not in EDGES:
        raise PostRouteStaError(f"{field} must be 'rise' or 'fall' (got {value!r})")
    return value


def _validate_endpoint(entry: dict[str, Any], field: str, side: str) -> dict[str, Any]:
    """One endpoint's validated selector keys (``side`` is ``from``/``to``):
    ``{from: sel}`` or ``{from_port: sel}`` -- exactly one of the two, both
    over the same bounded selector grammar -- plus ``{from_edge: ...}`` when
    the edge is qualified. A side naming neither key keeps the #6921
    ``.from must be a non-empty selector string`` error."""
    port_key = f"{side}_port"
    if side in entry and port_key in entry:
        raise PostRouteStaError(f"{field} must not give both {side} and {port_key}")
    key = port_key if port_key in entry else side
    validated = {key: _validate_selector(entry.get(key), f"{field}.{key}")}
    edge_key = f"{side}_edge"
    if edge_key in entry:
        validated[edge_key] = _validate_edge(entry[edge_key], f"{field}.{edge_key}")
    return validated


def _validate_multicycle_entry(entry: Any, index: int) -> dict[str, Any]:
    field = f"constraints.multicycle_paths[{index}]"
    if not isinstance(entry, dict):
        raise PostRouteStaError(f"{field} must be an object")
    unknown = sorted(set(entry) - set(MULTICYCLE_KEYS))
    if unknown:
        raise PostRouteStaError(
            f"{field} has unknown key(s): "
            + ", ".join(unknown)
            + f" (allowed: {', '.join(MULTICYCLE_KEYS)})"
        )
    through = entry.get("through")
    if through is not None:
        through = _validate_selector(through, f"{field}.through")
    return {
        "index": index,
        **_validate_endpoint(entry, field, "from"),
        "through": through,
        **_validate_endpoint(entry, field, "to"),
        "setup": _validate_multiplier(entry.get("setup"), f"{field}.setup"),
        "hold": _validate_multiplier(entry.get("hold"), f"{field}.hold"),
    }


def validate_multicycle_paths(
    constraints: dict[str, Any],
) -> list[dict[str, Any]] | None:
    """``constraints.multicycle_paths`` (issue #6921): optional list of
    ``{from, to, setup, hold, through?}`` entries. Returns the normalized
    entries (each carrying its request ``index``), or ``None`` when the
    field is omitted *or* empty -- no Tcl, no response field, byte-identical
    script. Every malformed shape is a request error naming the entry
    index; selector resolution against the linked design happens in the
    engine session (:func:`multicycle_lines`)."""
    value = constraints.get("multicycle_paths")
    if value is None:
        return None
    if not isinstance(value, list):
        raise PostRouteStaError(
            "constraints.multicycle_paths must be a list of objects"
        )
    return [
        _validate_multicycle_entry(entry, i) for i, entry in enumerate(value)
    ] or None


# --------------------------------------------------------------------------- #
# The session Tcl: resolution + paired emission + measurement
# --------------------------------------------------------------------------- #


# Inside the selector-resolution catch, before any physical floorplan work.
# One path on either side suffices; P&R never enumerates endpoint slacks.
_CHECK_CONNECTED = (
    "        set klt_args [list -from $klt_mcp_from($klt_i) -to $klt_mcp_to($klt_i)]",
    '        if {$klt_thr ne ""} { lappend klt_args -through $klt_mcp_thr($klt_i) }',
    "        foreach klt_side {max min} {",
    "            set klt_paths [find_timing_paths {*}$klt_args -path_delay $klt_side "
    "-group_path_count 1 -endpoint_path_count 1]",
    "            if {[llength $klt_paths]} { break }",
    "        }",
    "        if {![llength $klt_paths]} {",
    '            error "no timed path connects the selection"',
    "        }",
)

#: The resolution loop's per-entry variables: the #6921 four, or -- in the
#: qualified form -- each endpoint's kind, request key and option too, after
#: its selector (``klt_fkind`` is ``port`` or ``cells``).
_LEGACY_LOOP_VARS = "{klt_i klt_from klt_thr klt_to}"
_QUALIFIED_LOOP_VARS = (
    "{klt_i klt_from klt_fkind klt_fkey klt_fopt klt_thr klt_to klt_tkind "
    "klt_tkey klt_topt}"
)


def _endpoint_key(entry: dict[str, Any], side: str) -> str:
    """The request key one validated endpoint's selector came from."""
    return f"{side}_port" if f"{side}_port" in entry else side


def endpoint_flag(entry: dict[str, Any], side: str) -> str:
    """``-from`` / ``-to``, or ``-rise_from`` / ``-fall_from`` / ``-rise_to``
    / ``-fall_to`` when the endpoint's edge is qualified: the option every
    ``set_multicycle_path``, ``find_timing_paths`` and P&R connectivity
    query over the selection takes, so the applied exception, the
    measurement and the validation always cover the same paths (#10036)."""
    edge = entry.get(f"{side}_edge")
    return f"-{side}" if edge is None else f"-{edge}_{side}"


def selector_fields(entry: dict[str, Any], side: str) -> dict[str, Any]:
    """A validated endpoint's request-spelled selector keys, echoed as
    requested: ``{from: sel}`` or ``{from_port: sel}``, plus ``from_edge``
    when qualified -- nothing else, so a legacy endpoint's records stay
    byte-identical."""
    return {
        key: entry[key]
        for key in (side, f"{side}_port", f"{side}_edge")
        if key in entry
    }


def _resolution_words(entry: dict[str, Any], qualified: bool) -> list[str]:
    """One entry's words in the resolution loop's list: ``index from through
    to``, with each endpoint's kind, request key and option after its
    selector in the qualified form."""
    words = [str(entry["index"])]
    for side in ("from", "to"):
        key = _endpoint_key(entry, side)
        words.append(_tcl_literal(entry[key]))
        if qualified:
            words += [
                "port" if key != side else "cells",
                key,
                endpoint_flag(entry, side),
            ]
        if side == "from":
            through = entry["through"]
            words.append(_tcl_literal(through) if through is not None else "{}")
    return words


def _endpoint_resolution(side: str, qualified: bool) -> list[str]:
    """The in-loop resolution of one endpoint: the resolver call, the
    unclocked-register and matched-nothing rejections (naming ``from`` /
    ``to``, or ``from_port`` / ``to_port`` for a port selector), and the
    ``klt_mcp_<side>`` assignment."""
    kind, key = "", side
    if qualified:
        kind, key = f" $klt_{side[0]}kind", f"$klt_{side[0]}key"
    return [
        f"        lassign [klt_mcp_end_objs $klt_{side}{kind}] "
        "klt_regs klt_unclk klt_pins",
        "        if {[llength $klt_unclk] > 0} {",
        f'            error "{key} unclocked_register '
        '[get_full_name [lindex $klt_unclk 0]]"',
        "        }",
        "        if {[llength $klt_regs] == 0 && [llength $klt_pins] == 0} {",
        f'            error "{key} matched_nothing"',
        "        }",
        f"        set klt_mcp_{side}($klt_i) [concat $klt_regs $klt_pins]",
    ]


def _connected_check(qualified: bool) -> tuple[str, ...]:
    """``_CHECK_CONNECTED`` for one form: the qualified loop names each
    entry's own edge-qualified options, so P&R's connectivity probe covers
    the same paths the applied exception does."""
    if not qualified:
        return _CHECK_CONNECTED
    return (
        _CHECK_CONNECTED[0]
        .replace("-from ", "$klt_fopt ")
        .replace("-to ", "$klt_topt "),
        *_CHECK_CONNECTED[1:],
    )


def _selection(entry: dict[str, Any]) -> str:
    """The Tcl words selecting one entry's paths in every session command:
    ``<from option> $klt_mcp_from(<i>) [-through $klt_mcp_thr(<i>)] <to
    option> $klt_mcp_to(<i>)``."""
    index = entry["index"]
    through = f" -through $klt_mcp_thr({index})" if entry["through"] is not None else ""
    return (
        f"{endpoint_flag(entry, 'from')} $klt_mcp_from({index}){through} "
        f"{endpoint_flag(entry, 'to')} $klt_mcp_to({index})"
    )


def _qualified(entries: list[dict[str, Any]]) -> bool:
    """Whether any entry names a port selector or an edge qualifier, which
    selects the qualified resolution form for the whole block (one loop
    shape per session; the entries without qualifiers ride along as
    ``cells`` endpoints with plain ``-from``/``-to``)."""
    return any(key in entry for entry in entries for key in _QUALIFIER_KEYS)


def multicycle_lines(
    entries: list[dict[str, Any]] | None,
    *,
    mode: Literal["measure", "validate", "apply"] = "measure",
) -> list[str]:
    """The complete multicycle block for one OpenSTA session, emitted after
    the I/O-delay/false-path lines and before the report block:

    1. **Resolve** every entry's selectors against the linked design
       (``klt_mcp_end_objs``): ``get_cells -quiet <sel>`` filtered to
       registers (an instance with a liberty clock pin -- the engine's own
       ``is_clock`` pin property) plus ``get_pins -quiet <sel>`` for
       ``from``/``to``; pins only for ``through``; ``get_ports -quiet
       <sel>`` for ``from_port``/``to_port`` (#10036). An unclocked
       register, a selector matching nothing, and a ``through`` matching no
       pin are ``MCPERR`` rows that end the session with exit 3 -- request
       errors naming the entry index, surfaced by
       :func:`multicycle_request_error`.
    2. **Apply** each entry as a paired ``set_multicycle_path <setup>
       -setup ...`` / ``<hold> -hold ...`` over the identical selection,
       each line tagged with its entry index (the tag the "without"
       session's script is derived from, :func:`without_script_lines`).
    3. **Measure**: per entry, ``find_timing_paths`` over the identical
       selection, ``max`` and ``min`` separately, one row per endpoint.

    P&R uses ``validate`` to check for a connecting timed path at floorplan,
    then ``apply`` to restore the paired constraints in later sessions.
    ``None``/``[]`` emit nothing at all, so a request without entries
    generates a byte-identical script; so does a request whose entries use
    no port or edge qualifier (the #6921 block, unchanged)."""
    if not entries:
        return []
    qualified = _qualified(entries)
    loop_vars = _QUALIFIED_LOOP_VARS if qualified else _LEGACY_LOOP_VARS
    resolved = " ".join(
        " ".join(_resolution_words(entry, qualified)) for entry in entries
    )
    lines = [
        "set klt_mcp_errors {}",
        *(
            # The qualified form: a `port` kind resolves through get_ports
            # only -- no register test applies to a top-level port.
            [
                "proc klt_mcp_end_objs {klt_sel {klt_kind cells}} {",
                '    if {$klt_kind eq "port"} { '
                "return [list {} {} [get_ports -quiet $klt_sel]] }",
            ]
            if qualified
            else ["proc klt_mcp_end_objs {klt_sel} {"]
        ),
        # A register is an instance with a liberty clock pin (is_clock);
        # "clocked" adds the applied-clock test (clocks), so an unclocked
        # register is named as such instead of silently excepting nothing.
        "    set klt_regs {}",
        "    set klt_unclk {}",
        "    foreach klt_c [get_cells -quiet $klt_sel] {",
        "        set klt_seq 0",
        "        set klt_clk 0",
        "        foreach klt_p [get_pins -of_objects $klt_c] {",
        "            if {[get_property $klt_p is_clock]} { set klt_seq 1 }",
        "            if {[llength [get_property $klt_p clocks]] > 0} { set klt_clk 1 }",
        "        }",
        "        if {$klt_seq} {",
        "            if {$klt_clk} { lappend klt_regs $klt_c } "
        "else { lappend klt_unclk $klt_c }",
        "        }",
        "    }",
        "    return [list $klt_regs $klt_unclk [get_pins -quiet $klt_sel]]",
        "}",
        f"foreach {loop_vars} [list " + resolved + "] {",
        "    if {[catch {",
        *_endpoint_resolution("from", qualified),
        '        if {$klt_thr ne ""} {',
        "            set klt_mcp_thr($klt_i) [get_pins -quiet $klt_thr]",
        "            if {[llength $klt_mcp_thr($klt_i)] == 0} { "
        'error "through matched_nothing" }',
        "        }",
        *_endpoint_resolution("to", qualified),
        *(_connected_check(qualified) if mode == "validate" else ()),
        "    } klt_mcp_msg]} {",
        "        lappend klt_mcp_errors [list $klt_i $klt_mcp_msg]",
        "    }",
        "}",
        f'puts "{MCPERR_BEGIN}"',
        "foreach klt_e $klt_mcp_errors {",
        '    puts "MCPERR\\t[lindex $klt_e 0]\\t[lindex $klt_e 1]"',
        "}",
        f'puts "{MCPERR_END}"',
        "if {[llength $klt_mcp_errors] > 0} {",
        f"    exit {_MCP_EXIT_CODE}",
        "}",
    ]
    for entry in entries:
        selection = _selection(entry)
        for multiplier, kind in ((entry["setup"], "-setup"), (entry["hold"], "-hold")):
            lines.append(
                f"set_multicycle_path {multiplier} {kind} "
                f"{selection}{_mcp_tag(entry['index'])}"
            )
    if mode != "measure":
        return lines
    lines.append(f'puts "{MCP_BEGIN}"')
    for entry in entries:
        index = entry["index"]
        selection = _selection(entry)
        for side in ("max", "min"):
            lines += [
                "if {[catch {",
                "    foreach klt_pe [find_timing_paths "
                f"{selection} -path_delay {side} "
                f"-group_path_count {_MCP_GROUP_PATH_COUNT} "
                "-endpoint_path_count 1] {",
                '                puts "MCP\\t' + str(index) + f"\\t{side}\\t"
                "[expr {[$klt_pe slack] * 1e9}]\\t"
                '[get_full_name [get_property $klt_pe endpoint]]"',
                "    }",
                "} klt_mcp_measure_msg]} {",
                '    puts "MCPERR\\t' + str(index) + f"\\t{side}\\t"
                '[string map [list \\n { } \\t { }] $klt_mcp_measure_msg]"',
                "}",
            ]
    lines.append(f'puts "{MCP_END}"')
    return lines


def without_script_lines(lines: list[str], index: int) -> list[str]:
    """The per-entry "without" session's script: the with-run's own lines
    minus that entry's tagged ``set_multicycle_path`` pair (every other
    entry stays applied -- the unambiguous baseline) and minus any
    ``write_sdf`` (the SDF of record is the with-run's own)."""
    tag = _mcp_tag(index)
    return [
        line
        for line in lines
        if not line.endswith(tag) and not line.startswith("write_sdf ")
    ]


def multicycle_session_lines(
    block: list[str] | None, parasitics: list[str]
) -> list[str]:
    """``multicycle_lines``' ``measure`` ``block`` around a session's
    ``parasitics`` (issue #10097). When they read a SPEF, the resolution and
    tagged pairs stay ahead of ``read_spef`` -- the delay fingerprints need
    the applied exceptions -- and the measurement (:data:`MCP_BEGIN` on)
    follows it, so the recorded slack sees the parasitics every other report
    does. Without a SPEF the whole block keeps its place ahead of them."""
    block = block or []
    if not any(line.startswith("read_spef ") for line in parasitics):
        return [*block, *parasitics]
    marker = f'puts "{MCP_BEGIN}"'
    begin = block.index(marker) if marker in block else len(block)
    return [*block[:begin], *parasitics, *block[begin:]]
