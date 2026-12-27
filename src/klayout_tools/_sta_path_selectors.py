"""The timing-path selectors ``klt sta`` requests share: the entry grammar, its
validation, the in-session resolution Tcl and the request error a rejected
selector becomes.

Two request fields select paths this way. ``constraints.multicycle_paths``
(issues #6921, #10036; :mod:`klayout_tools._sta_multicycle`) applies a timing
exception to the selection; ``constraints.report_paths`` (issue #10679;
:mod:`klayout_tools.post_route_sta_selected_paths`) only reports it. Each is
one :class:`SelectionField`, which names the field in errors and keeps the two
blocks' Tcl variables and stdout markers apart, so one session can carry both.
Moved out of ``_sta_multicycle`` when #10679 added the second field; the Tcl
and the messages ``multicycle_paths`` produces are unchanged.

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

Ports and edges (issue #10036) are opt-in. Per side an entry names exactly
one of ``from`` / ``from_port`` (resp. ``to`` / ``to_port``): a ``*_port``
selector resolves through ``get_ports -quiet`` only, a legacy ``from``/``to``
through ``get_cells``/``get_pins`` only, never a fallback from one to the
other. An optional ``from_edge`` / ``to_edge`` (``rise`` | ``fall``) turns
the ``-from`` / ``-to`` option of every command over the selection into
``-rise_from`` / ``-fall_from`` / ``-rise_to`` / ``-fall_to``. Any such
qualifier selects the qualified form of the resolution block (the per-entry
loop tuple carries each endpoint's kind, request key and option); an
unqualified request keeps the #6921 block byte for byte.

``from_registers`` / ``to_registers`` (issue #11198) are a third endpoint
kind, ``constraints.report_paths`` only: no pattern, but every clocked
register that is not a hard macro. They select a third form of the
resolution block (:func:`resolution_lines`), which resolves that side from
the engine's own register list; :mod:`klayout_tools.post_route_sta_selected_paths`
queries it over the registers' data pins.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from ._sta_request_diag import extract_block as _extract_block
from ._tcl import tcl_literal as _tcl_literal
from .post_route_sta_errors import PostRouteStaError

#: The keys that select one entry's paths. Per side exactly one of ``from`` /
#: ``from_port`` (resp. ``to`` / ``to_port``) is required; the rest optional.
SELECTION_KEYS = (
    "from",
    "from_port",
    "from_edge",
    "through",
    "to",
    "to_port",
    "to_edge",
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

#: The in-session request-error exit code -- the same code
#: ``post_route_sta``'s port check uses, so both name-check failures are
#: "rejected request", not "engine crash".
_RESOLUTION_EXIT_CODE = 3


@dataclass(frozen=True)
class SelectionField:
    """One request field whose entries select timing paths."""

    #: The request spelling every error names (``constraints.<name>``).
    name: str
    #: Prefix of the block's Tcl names (``<tcl>_from``, ``<tcl>_errors``, ...).
    tcl: str
    #: First column of a rejected entry's row:
    #: ``<row>\\t<index>\\t<key> <problem> [<detail>]``.
    row: str
    #: Markers bracketing those rows; a non-empty block ends the session.
    begin: str
    end: str
    #: What needs a clocked register, completing "<key> selects unclocked
    #: register '<name>' -- <purpose> needs a clocked launch and capture".
    purpose: str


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


def _validate_edge(value: Any, field: str) -> str:
    if value not in EDGES:
        raise PostRouteStaError(f"{field} must be 'rise' or 'fall' (got {value!r})")
    return value


#: The register-endpoint keys (issue #11198): per side, a third alternative to
#: ``from`` / ``from_port`` (resp. ``to`` / ``to_port``) naming every clocked
#: register that is not a hard macro. Only ``constraints.report_paths`` takes
#: them (:func:`validate_selections`'s ``register_endpoints``).
REGISTER_KEYS = ("from_registers", "to_registers")


def _validate_endpoint(
    entry: dict[str, Any], field: str, side: str, *, register_endpoints: bool = False
) -> dict[str, Any]:
    """One endpoint's validated selector keys (``side`` is ``from``/``to``):
    ``{from: sel}`` or ``{from_port: sel}`` -- exactly one of the two, both
    over the same bounded selector grammar -- plus ``{from_edge: ...}`` when
    the edge is qualified. A side naming neither key keeps the #6921
    ``.from must be a non-empty selector string`` error. With
    ``register_endpoints`` (issue #11198) ``{from_registers: True}`` is a
    third, mutually exclusive alternative; its value must be ``true``."""
    register_key = f"{side}_registers"
    port_key = f"{side}_port"
    named = [key for key in (side, port_key, register_key) if key in entry]
    if len(named) > 1:
        raise PostRouteStaError(f"{field} must not give both {named[0]} and {named[1]}")
    if register_key in entry:
        if entry[register_key] is not True:
            raise PostRouteStaError(f"{field}.{register_key} must be true")
        validated = {register_key: True}
    else:
        key = port_key if port_key in entry else side
        validated = {key: _validate_selector(entry.get(key), f"{field}.{key}")}
    edge_key = f"{side}_edge"
    if edge_key in entry:
        validated[edge_key] = _validate_edge(entry[edge_key], f"{field}.{edge_key}")
    return validated


def validate_selections(
    constraints: dict[str, Any],
    selection_field: SelectionField,
    *,
    extra_keys: tuple[str, ...] = (),
    validate_extra: Callable[[dict[str, Any], str], dict[str, Any]] | None = None,
    register_endpoints: bool = False,
) -> list[dict[str, Any]] | None:
    """The normalized entries of one selection field, each carrying its
    request ``index``, or ``None`` when the field is omitted *or* empty -- no
    Tcl, no response field, byte-identical script. Every malformed shape is a
    request error naming the entry index. ``extra_keys`` are the keys an entry
    takes beyond :data:`SELECTION_KEYS`, checked by ``validate_extra(entry,
    field)``, whose result joins the entry. ``register_endpoints`` (issue
    #11198) also admits :data:`REGISTER_KEYS` as endpoint alternatives.
    Whether a selector matches anything is the engine session's question
    (:func:`resolution_lines`)."""
    value = constraints.get(selection_field.name.removeprefix("constraints."))
    if value is None:
        return None
    if not isinstance(value, list):
        raise PostRouteStaError(f"{selection_field.name} must be a list of objects")
    allowed = (
        *SELECTION_KEYS,
        *(REGISTER_KEYS if register_endpoints else ()),
        *extra_keys,
    )
    entries = []
    for index, entry in enumerate(value):
        field = f"{selection_field.name}[{index}]"
        if not isinstance(entry, dict):
            raise PostRouteStaError(f"{field} must be an object")
        unknown = sorted(set(entry) - set(allowed))
        if unknown:
            raise PostRouteStaError(
                f"{field} has unknown key(s): "
                + ", ".join(unknown)
                + f" (allowed: {', '.join(allowed)})"
            )
        through = entry.get("through")
        if through is not None:
            through = _validate_selector(through, f"{field}.through")
        entries.append(
            {
                "index": index,
                **_validate_endpoint(
                    entry, field, "from", register_endpoints=register_endpoints
                ),
                "through": through,
                **_validate_endpoint(
                    entry, field, "to", register_endpoints=register_endpoints
                ),
                **(validate_extra(entry, field) if validate_extra else {}),
            }
        )
    return entries or None


# --------------------------------------------------------------------------- #
# The session Tcl: resolution, and the words that select one entry's paths
# --------------------------------------------------------------------------- #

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
    for key in (f"{side}_registers", f"{side}_port"):
        if key in entry:
            return key
    return side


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
    requested: ``{from: sel}`` or ``{from_port: sel}`` or ``{from_registers:
    True}``, plus ``from_edge`` when qualified -- nothing else, so a legacy
    endpoint's records stay byte-identical."""
    return {
        key: entry[key]
        for key in (side, f"{side}_port", f"{side}_registers", f"{side}_edge")
        if key in entry
    }


def has_register_endpoint(entry: dict[str, Any]) -> bool:
    """Whether one validated entry names ``*_registers`` at either end
    (issue #11198): the loop carries that side as kind ``regs``, resolved
    from the engine's register list instead of a pattern."""
    return any(key in entry for key in REGISTER_KEYS)


def _resolution_words(entry: dict[str, Any], qualified: bool) -> list[str]:
    """One entry's words in the resolution loop's list: ``index from through
    to``, with each endpoint's kind, request key and option after its
    selector in the qualified form. A ``*_registers`` end (issue #11198)
    carries no selector (``{}``) and kind ``regs``."""
    words = [str(entry["index"])]
    for side in ("from", "to"):
        key = _endpoint_key(entry, side)
        words.append(_tcl_literal(entry[key]) if isinstance(entry[key], str) else "{}")
        if qualified:
            kind = (
                "regs"
                if key == f"{side}_registers"
                else "port"
                if key != side
                else "cells"
            )
            words += [kind, key, endpoint_flag(entry, side)]
        if side == "from":
            through = entry["through"]
            words.append(_tcl_literal(through) if through is not None else "{}")
    return words


def _endpoint_resolution(side: str, qualified: bool, tcl: str) -> list[str]:
    """The in-loop resolution of one endpoint: the resolver call, the
    unclocked-register and matched-nothing rejections (naming ``from`` /
    ``to``, or ``from_port`` / ``to_port`` for a port selector), and the
    ``<tcl>_<side>`` assignment."""
    kind, key = "", side
    if qualified:
        kind, key = f" $klt_{side[0]}kind", f"$klt_{side[0]}key"
    return [
        f"        lassign [{tcl}_end_objs $klt_{side}{kind}] "
        "klt_regs klt_unclk klt_pins",
        "        if {[llength $klt_unclk] > 0} {",
        f'            error "{key} unclocked_register '
        '[get_full_name [lindex $klt_unclk 0]]"',
        "        }",
        "        if {[llength $klt_regs] == 0 && [llength $klt_pins] == 0} {",
        f'            error "{key} matched_nothing"',
        "        }",
        f"        set {tcl}_{side}($klt_i) [concat $klt_regs $klt_pins]",
    ]


def _register_side_resolution(side: str, tcl: str) -> list[str]:
    """The in-loop resolution of a ``*_registers`` end (issue #11198): the
    register list itself, with no rejection -- an unclocked register is
    skipped rather than named, and a design with no such register resolves
    to an empty list, which the queries treat as ``no_paths``."""
    return [
        f'        if {{$klt_{side[0]}kind eq "regs"}} {{',
        f"            set {tcl}_{side}($klt_i) [{tcl}_regs]",
        "        } else {",
        *["    " + line for line in _endpoint_resolution(side, True, tcl)],
        "        }",
    ]


#: The proc a ``*_registers`` end resolves through (issue #11198): every
#: instance in the engine's own ``all_registers`` that is clocked (its clock
#: pin carries an applied clock) and not a hard macro (its ``ref_name`` is a
#: ``request.macros`` cell). ``direction`` is asked before ``is_clock`` /
#: ``clocks``: on a power pin those two crash the engine (OpenROAD
#: 26Q3-1510, a Liberty that declares ``VDD``/``VSS``).
def _register_proc_lines(tcl: str) -> list[str]:
    """The proc a ``*_registers`` end resolves through (issue #11198): every
    instance in the engine's own ``all_registers`` that is clocked (its clock
    pin carries an applied clock) and not a hard macro (its ``ref_name`` is
    in ``::<tcl>_macros``, the ``request.macros`` cell names -- global, as a
    proc must address it). ``direction`` is
    asked before ``is_clock`` / ``clocks``: on a power pin those two crash
    the engine (OpenROAD 26Q3-1510, a Liberty that declares ``VDD``/``VSS``)."""
    return [
        f"proc {tcl}_regs {{}} {{",
        "    set klt_regs {}",
        "    foreach klt_c [all_registers -cells] {",
        f"        if {{[lsearch -exact $::{tcl}_macros "
        "[get_property $klt_c ref_name]] >= 0} { continue }",
        "        foreach klt_p [get_pins -of_objects $klt_c] {",
        '            if {[get_property $klt_p direction] ne "input"} { continue }',
        "            if {![get_property $klt_p is_clock]} { continue }",
        "            if {[llength [get_property $klt_p clocks]] > 0} {",
        "                lappend klt_regs $klt_c",
        "                break",
        "            }",
        "        }",
        "    }",
        "    return $klt_regs",
        "}",
    ]


def selection_words(entry: dict[str, Any], tcl: str) -> str:
    """The Tcl words selecting one entry's paths in every session command:
    ``<from option> $<tcl>_from(<i>) [-through $<tcl>_thr(<i>)] <to option>
    $<tcl>_to(<i>)``, over the objects :func:`resolution_lines` stored."""
    index = entry["index"]
    through = f" -through ${tcl}_thr({index})" if entry["through"] is not None else ""
    return (
        f"{endpoint_flag(entry, 'from')} ${tcl}_from({index}){through} "
        f"{endpoint_flag(entry, 'to')} ${tcl}_to({index})"
    )


def is_qualified(entries: list[dict[str, Any]]) -> bool:
    """Whether any entry names a port selector or an edge qualifier, which
    selects the qualified resolution form for the whole block (one loop
    shape per session; the entries without qualifiers ride along as
    ``cells`` endpoints with plain ``-from``/``-to``)."""
    return any(key in entry for entry in entries for key in _QUALIFIER_KEYS)


def resolution_lines(
    entries: list[dict[str, Any]],
    selection_field: SelectionField,
    *,
    connected_check: Sequence[str] = (),
    register_cells: list[str] | None = None,
) -> list[str]:
    """Resolve every entry's selectors against the linked design
    (``<tcl>_end_objs``): ``get_cells -quiet <sel>`` filtered to registers (an
    instance with a liberty clock pin -- the engine's own ``is_clock`` pin
    property) plus ``get_pins -quiet <sel>`` for ``from``/``to``; pins only for
    ``through``; ``get_ports -quiet <sel>`` for ``from_port``/``to_port``
    (#10036). An unclocked register, a selector matching nothing, and a
    ``through`` matching no pin are rows that end the session with exit 3 --
    request errors naming the entry index, surfaced by
    :func:`selection_request_error`. ``connected_check`` is Tcl run per entry
    after its selectors resolved, whose own ``error`` rejects the entry too.

    Issue #11198: an entry with a ``*_registers`` end selects a third form
    of the loop -- the qualified tuple, with that side resolved through
    ``<tcl>_regs`` over ``register_cells`` (the ``request.macros`` cell
    names, the hard macros) and no rejection. A request without one keeps
    its block byte for byte."""
    tcl, row = selection_field.tcl, selection_field.row
    registers = any(has_register_endpoint(entry) for entry in entries)
    qualified = is_qualified(entries) or registers
    loop_vars = _QUALIFIED_LOOP_VARS if qualified else _LEGACY_LOOP_VARS
    resolved = " ".join(
        " ".join(_resolution_words(entry, qualified)) for entry in entries
    )
    return [
        f"set {tcl}_errors {{}}",
        *(
            # The qualified form: a `port` kind resolves through get_ports
            # only -- no register test applies to a top-level port.
            [
                f"proc {tcl}_end_objs {{klt_sel {{klt_kind cells}}}} {{",
                '    if {$klt_kind eq "port"} { '
                "return [list {} {} [get_ports -quiet $klt_sel]] }",
            ]
            if qualified
            else [f"proc {tcl}_end_objs {{klt_sel}} {{"]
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
        *(
            [
                f"set {tcl}_macros [list "
                + " ".join(_tcl_literal(cell) for cell in register_cells or [])
                + "]",
                *_register_proc_lines(tcl),
            ]
            if registers
            else []
        ),
        f"foreach {loop_vars} [list " + resolved + "] {",
        "    if {[catch {",
        *(
            _register_side_resolution("from", tcl)
            if registers
            else _endpoint_resolution("from", qualified, tcl)
        ),
        '        if {$klt_thr ne ""} {',
        f"            set {tcl}_thr($klt_i) [get_pins -quiet $klt_thr]",
        f"            if {{[llength ${tcl}_thr($klt_i)] == 0}} {{ "
        'error "through matched_nothing" }',
        "        }",
        *(
            _register_side_resolution("to", tcl)
            if registers
            else _endpoint_resolution("to", qualified, tcl)
        ),
        *connected_check,
        f"    }} {tcl}_msg]}} {{",
        f"        lappend {tcl}_errors [list $klt_i ${tcl}_msg]",
        "    }",
        "}",
        f'puts "{selection_field.begin}"',
        f"foreach klt_e ${tcl}_errors {{",
        f'    puts "{row}\\t[lindex $klt_e 0]\\t[lindex $klt_e 1]"',
        "}",
        f'puts "{selection_field.end}"',
        f"if {{[llength ${tcl}_errors] > 0}} {{",
        f"    exit {_RESOLUTION_EXIT_CODE}",
        "}",
    ]


# --------------------------------------------------------------------------- #
# Stdout parsing: the request error a rejected selector becomes
# --------------------------------------------------------------------------- #


def _format_resolution_error(
    index: str, message: str, selection_field: SelectionField
) -> str:
    field = f"{selection_field.name}[{index}]"
    parts = message.split(None, 2)
    if parts[0] in ("from", "to", "through", "from_port", "to_port") and len(parts) > 1:
        key, problem = parts[0], parts[1]
        detail = parts[2] if len(parts) > 2 else ""
        if problem == "matched_nothing":
            noun = {"through": "pin", "from_port": "port", "to_port": "port"}.get(
                key, "register or pin"
            )
            return f"{field}.{key} matches no {noun} in the linked design"
        if problem == "unclocked_register":
            return (
                f"{field}.{key} selects unclocked register '{detail}' -- "
                f"{selection_field.purpose} needs a clocked launch and capture"
            )
    return f"{field}: {message}"


def selection_request_error(stdout: str, selection_field: SelectionField) -> str | None:
    """The request-error message for a session whose selector resolution
    rejected entries (rows between the field's own markers), or ``None``.
    Names the entry index, like ``post_route_sta``'s own port-check messages
    do."""
    block = _extract_block(stdout, selection_field.begin, selection_field.end)
    if block is None:
        return None
    details = []
    for line in block.splitlines():
        parts = line.split("\t")
        if parts[0] != selection_field.row or len(parts) < 3:
            continue
        details.append(
            _format_resolution_error(parts[1], parts[2].strip(), selection_field)
        )
    if not details:
        return None
    return f"{selection_field.name} rejected: " + "; ".join(details)
