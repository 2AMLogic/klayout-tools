"""``reference_pin`` on ``klt sta`` I/O delay entries (issue #11037).

With ``constraints.propagated_clock: true`` (issue #2739) a register is
timed with the clock tree's insertion delay, but a port's
``set_input_delay`` / ``set_output_delay`` still counts from the clock's
ideal edge: the delay lands on a zero clock arrival, so a port path's hold
check is pessimistic by the capture register's latency and its setup check
is skewed by it. OpenSTA's ``-reference_pin`` adds the propagated clock
arrival at one pin of the clock network to the delay, per corner session.
An ``input_delays``/``output_delays`` entry names that pin with
``reference_pin`` -- a literal top-level port or ``instance/PIN``, spelled
under the entry rules of :mod:`klayout_tools._sta_io_delay_clock`; this
module owns the rest.

The engine takes any pin there and, when it carries no arrival of the
entry's clock, reports no path from the port and no warning (verified live
on ``26Q3-1510-g6cb3f2b704``: a data pin, a non-clock input port, another
clock's register pin and a generated clock's target pin each leave the
port untimed). So every session checks each reference pin and stops before
any timing is reported. The engine facts that check rests on, all verified
on the pinned build:

- ``sta::find_pin <name>`` is an exact hierarchical lookup, never a
  pattern, and returns the null handle ``NULL`` for a miss.
- ``sta::find_clk_nets [get_clocks C]`` lists the nets of clock ``C``'s own
  tree; with ``sta::Pin_net`` and ``sta::db_net_to_sta`` both sides are
  comparable ``Net`` handles.
- A pin carries an arrival of ``C`` exactly when it is ``C``'s own source
  port (which adds no latency) or its net is one of ``C``'s tree nets and
  it is not a clock source pin (``sta::is_clock_src``: a generated clock's
  target, which the engine never times an arrival at).
- The check must run **after** the ``set_*_delay -reference_pin`` lines:
  the engine registers a delay's reference pin when it first enumerates
  the clock network, and a query that triggers that enumeration earlier
  (the ``find_clk_nets`` / ``is_clock`` family) makes the delay silently
  untimed. Only ``sta::find_pin``, which the object lookup needs before
  the lines are emitted, is safe to call beforehand.

Split out of ``post_route_sta.py`` (per-file size ratchet); validation
raises the shared ``PostRouteStaError``.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from operator import attrgetter
from typing import Any, Protocol

from ._sta_io_delay_clock import (
    IoDelayEntry,
    IoDelayMap,
    entry_clock,
    entry_reference_pin,
)
from ._sta_request_diag import extract_block as _extract_block
from ._tcl import tcl_literal as _tcl_literal
from .post_route_sta_errors import PostRouteStaError

#: Brackets the rows of :func:`resolve_lines` (a session's first, pre-delay
#: reference-pin block): one ``REF\t<side>\t<port>\t<reference_pin>`` row
#: per entry whose pin names no object of the design; an empty block means
#: every reference pin resolved.
_RESOLVE_BEGIN = "===KLT_STA_REFERENCE_RESOLVE_BEGIN==="
_RESOLVE_END = "===KLT_STA_REFERENCE_RESOLVE_END==="
#: Brackets the rows of :func:`check_lines` (after every delay line): one
#: ``REF\t<side>\t<port>\t<clock>\t<reference_pin>\t<problem>\t<detail>``
#: row per entry whose pin the engine would not time; an empty block means
#: every reference pin is on its clock's network.
_CHECK_BEGIN = "===KLT_STA_REFERENCE_CHECK_BEGIN==="
_CHECK_END = "===KLT_STA_REFERENCE_CHECK_END==="
#: The exit status a session with a rejected reference pin uses (the port
#: check's own code), so no timing is ever reported for it.
_CHECK_EXIT_CODE = 3
#: The response key :func:`response_echo` fills, present only when an entry
#: used a reference pin.
ECHO_KEY = "io_delay_reference_pins"
_ROW_TAG = "REF"

#: Sentinel a clock's net list carries when the engine could not enumerate
#: it: every entry on that clock is then rejected, never waved through.
_UNCHECKED = "KLT_REF_UNCHECKED"
_FLATTEN = "[string map [list \\n { } \\t { }]"


@dataclass(frozen=True)
class ReferenceEntry:
    """One I/O delay entry that names a ``reference_pin``."""

    side: str  # ``input`` | ``output``: which ``*_delays`` map holds it
    port: str
    clock: str  # the entry's effective clock (``entry_clock``)
    reference_pin: str

    @property
    def field(self) -> str:
        """The request field an error names."""
        return f"request.constraints.{self.side}_delays[{self.port!r}]"


class _Constraints(Protocol):
    """What :func:`response_echo` reads off the ``klt sta`` constraints
    record (:class:`klayout_tools.post_route_sta._StaConstraints`)."""

    @property
    def input_delays(self) -> IoDelayMap | None: ...

    @property
    def output_delays(self) -> IoDelayMap | None: ...


def reference_entries(
    input_delays: IoDelayMap | None, output_delays: IoDelayMap | None, clock_port: str
) -> list[ReferenceEntry]:
    """Every entry with a ``reference_pin``: the input map first, then the
    output map, each in request order."""
    return [
        ReferenceEntry(side, port, entry_clock(entry, clock_port), pin)
        for side, mapping in (("input", input_delays), ("output", output_delays))
        for port, entry in (mapping or {}).items()
        if (pin := entry_reference_pin(entry)) is not None
    ]


def check_request(
    input_delays: IoDelayMap | None,
    output_delays: IoDelayMap | None,
    clock_port: str,
    propagated_clock: bool,
    clock_extras: dict[str, Any] | None,
) -> None:
    """The request-level rules over every entry with a ``reference_pin``,
    each an error naming the entry (``clock_extras`` is the request's
    validated ``constraints`` clock extension block, read for its virtual
    clock names):

    - ``reference_pin`` needs ``constraints.propagated_clock: true``. With
      an ideal clock the arrival at the reference pin is zero and the option
      does nothing (verified live), so an entry that cannot matter is
      refused; a ``verilog``-mode request never propagates a clock.
    - the entry's clock must have a network: a virtual clock has no tree
      for a pin to sit on.
    """
    virtual = {c["name"] for c in (clock_extras or {}).get("virtual_clocks", [])}
    for entry in reference_entries(input_delays, output_delays, clock_port):
        if not propagated_clock:
            raise PostRouteStaError(
                f"{entry.field}.reference_pin requires constraints."
                "propagated_clock: true -- with an ideal clock the arrival "
                "at the reference pin is zero and the option does nothing "
                "(a verilog-mode request has no clock tree to propagate)"
            )
        if entry.clock in virtual:
            raise PostRouteStaError(
                f"{entry.field}.reference_pin needs a clock network, but "
                f"the entry's clock '{entry.clock}' is virtual -- name a "
                "port or generated clock"
            )


def tcl_arg(entry: IoDelayEntry) -> str:
    """The ``-reference_pin`` option of one entry's emitted delay lines, on
    the object :func:`resolve_lines` resolved; ``""`` for an entry without
    one, so its lines are byte-identical to before issue #11037."""
    pin = entry_reference_pin(entry)
    if pin is None:
        return ""
    return f" -reference_pin [dict get $klt_ref_pins {_tcl_literal(pin)}]"


def _tcl_rows(entries: Collection[ReferenceEntry]) -> str:
    """The entries as one flat Tcl list of ``side port clock pin`` quads."""
    return " ".join(
        f"{e.side} {_tcl_literal(e.port)} {_tcl_literal(e.clock)} "
        f"{_tcl_literal(e.reference_pin)}"
        for e in entries
    )


def _puts(tag: str, count: int) -> str:
    """The ``puts`` of one error row: ``tag`` then ``count`` tab-separated
    list elements."""
    cells = "".join(f"\\t[lindex $klt_ref_err {i}]" for i in range(count))
    return f'    puts "{tag}{cells}"'


def resolve_lines(
    input_delays: IoDelayMap | None, output_delays: IoDelayMap | None, clock_port: str
) -> list[str]:
    """Resolve every reference pin to the object the delay lines pass as
    ``-reference_pin`` (``klt_ref_pins``, keyed by name): a top-level port
    from the port dict :func:`post_route_sta_io_constraints._port_check_lines`
    built, else an instance pin by exact name. An entry whose pin is neither
    is a row of this block's own and the session exits with
    :data:`_CHECK_EXIT_CODE`, before any delay is applied. ``sta::find_pin``
    is the one engine query safe to run before the delay lines (see the
    module docstring). No lines without entries."""
    entries = reference_entries(input_delays, output_delays, clock_port)
    if not entries:
        return []
    names = " ".join(
        _tcl_literal(pin)
        for pin in dict.fromkeys(map(attrgetter("reference_pin"), entries))
    )
    return [
        "set klt_ref_pins [dict create]",
        f"foreach klt_ref_name [list {names}] {{",
        "    if {[dict exists $klt_ports_by_name $klt_ref_name]} {",
        "        dict set klt_ref_pins $klt_ref_name "
        "[dict get $klt_ports_by_name $klt_ref_name]",
        "    } elseif {[catch {sta::find_pin $klt_ref_name} klt_ref_pin] "
        '|| $klt_ref_pin eq "NULL" || $klt_ref_pin eq ""} {',
        '        dict set klt_ref_pins $klt_ref_name ""',
        "    } else {",
        "        dict set klt_ref_pins $klt_ref_name $klt_ref_pin",
        "    }",
        "}",
        "set klt_ref_errors {}",
        "foreach {klt_ref_side klt_ref_port klt_ref_clock klt_ref_name} "
        f"[list {_tcl_rows(entries)}] {{",
        '    if {[dict get $klt_ref_pins $klt_ref_name] eq ""} {',
        "        lappend klt_ref_errors "
        "[list $klt_ref_side $klt_ref_port $klt_ref_name]",
        "    }",
        "}",
        f'puts "{_RESOLVE_BEGIN}"',
        "foreach klt_ref_err $klt_ref_errors {",
        _puts(_ROW_TAG, 3),
        "}",
        f'puts "{_RESOLVE_END}"',
        "if {[llength $klt_ref_errors] > 0} {",
        f"    exit {_CHECK_EXIT_CODE}",
        "}",
    ]


#: The one Tcl procedure of :func:`check_lines`: the
#: ``{problem, detail}`` of one reference pin against one clock, ``{{} {}}``
#: when the engine times that clock's arrival there.
_PROBLEM_PROC = [
    "proc klt_ref_problem {klt_ref_name klt_ref_clock} {",
    "    global klt_ports_by_name klt_ref_pins klt_ref_nets",
    "    if {[dict exists $klt_ports_by_name $klt_ref_name]} {",
    "        if {$klt_ref_name ne $klt_ref_clock} {",
    "            return [list port_not_source {}]",
    "        }",
    "        return {{} {}}",
    "    }",
    "    set klt_ref_clknets [dict get $klt_ref_nets $klt_ref_clock]",
    f'    if {{[lindex $klt_ref_clknets 0] eq "{_UNCHECKED}"}} {{',
    "        return [list check_failed [lindex $klt_ref_clknets 1]]",
    "    }",
    "    if {[catch {",
    "        set klt_ref_net [sta::Pin_net [dict get $klt_ref_pins $klt_ref_name]]",
    "        if {[lsearch -exact $klt_ref_clknets $klt_ref_net] < 0} {",
    "            set klt_ref_code off_network",
    "        } elseif {[sta::is_clock_src [dict get $klt_ref_pins $klt_ref_name]]} {",
    "            set klt_ref_code clock_source",
    "        }",
    "    } klt_ref_msg]} {",
    "        return [list check_failed $klt_ref_msg]",
    "    }",
    "    if {[info exists klt_ref_code]} {",
    "        return [list $klt_ref_code {}]",
    "    }",
    "    return {{} {}}",
    "}",
]


def check_lines(
    input_delays: IoDelayMap | None, output_delays: IoDelayMap | None, clock_port: str
) -> list[str]:
    """The in-session check of every reference pin, emitted **after all
    delay lines** (see the module docstring) and before any report: one
    ``lsearch`` per entry against the tree nets of the entry's own clock,
    plus the source-port and clock-source rules. A rejected entry is a row
    of this block and the session exits with :data:`_CHECK_EXIT_CODE`, so a
    port the engine would leave untimed is never reported as timed. An
    engine that cannot answer is never waved through: its entries are
    rejected too. No lines without entries."""
    entries = reference_entries(input_delays, output_delays, clock_port)
    if not entries:
        return []
    clocks = " ".join(
        _tcl_literal(clock) for clock in dict.fromkeys(e.clock for e in entries)
    )
    return [
        "set klt_ref_nets [dict create]",
        f"foreach klt_ref_clock [list {clocks}] {{",
        "    set klt_ref_clknets {}",
        "    if {[catch {",
        "        foreach klt_ref_netobj "
        "[sta::find_clk_nets [get_clocks $klt_ref_clock]] {",
        "            lappend klt_ref_clknets [sta::db_net_to_sta $klt_ref_netobj]",
        "        }",
        "    } klt_ref_msg]} {",
        f"        set klt_ref_clknets [list {_UNCHECKED} $klt_ref_msg]",
        "    }",
        "    dict set klt_ref_nets $klt_ref_clock $klt_ref_clknets",
        "}",
        *_PROBLEM_PROC,
        "set klt_ref_errors {}",
        "foreach {klt_ref_side klt_ref_port klt_ref_clock klt_ref_name} "
        f"[list {_tcl_rows(entries)}] {{",
        "    lassign [klt_ref_problem $klt_ref_name $klt_ref_clock] "
        "klt_ref_code klt_ref_detail",
        '    if {$klt_ref_code ne ""} {',
        "        lappend klt_ref_errors [list $klt_ref_side $klt_ref_port "
        "$klt_ref_clock $klt_ref_name $klt_ref_code "
        f"{_FLATTEN} $klt_ref_detail]]",
        "    }",
        "}",
        f'puts "{_CHECK_BEGIN}"',
        "foreach klt_ref_err $klt_ref_errors {",
        _puts(_ROW_TAG, 6),
        "}",
        f'puts "{_CHECK_END}"',
        "if {[llength $klt_ref_errors] > 0} {",
        f"    exit {_CHECK_EXIT_CODE}",
        "}",
    ]


def _rows(stdout: str, begin: str, end: str, width: int) -> list[tuple[str, ...]]:
    """The ``width``-element rows of one session's ``begin``/``end`` block,
    or ``[]`` when the block is absent (the convention of the port check)."""
    block = _extract_block(stdout, begin, end)
    if block is None:
        return []
    rows = [line.split("\t") for line in block.splitlines()]
    return [
        tuple(parts[1:])
        for parts in rows
        if len(parts) == width + 1 and parts[0] == _ROW_TAG
    ]


def _field(side: str, port: str) -> str:
    return f"request.constraints.{side}_delays[{port!r}].reference_pin"


_PROBLEMS = {
    "port_not_source": (
        "is a top-level port, but not the source port of clock '{clock}' -- "
        "only the clock's own source port may be named (it adds no latency)"
    ),
    "off_network": (
        "is not on the network of clock '{clock}' -- OpenSTA would leave "
        "the port untimed without a warning; name a register clock pin, a "
        "clock-tree pin or the clock's own source port"
    ),
    "clock_source": (
        "is the target pin of a generated clock -- OpenSTA times no "
        "arrival of clock '{clock}' there; name a pin further down the tree"
    ),
    "check_failed": "could not be verified in the engine session: {detail}",
}


def error_message(stdout: str) -> str | None:
    """The request error for a session whose reference-pin blocks rejected
    an entry, else ``None``. Each entry is named by its request field; an
    unresolved pin (the first block) is reported before the network check's
    rows, which only a session that passed the first block can carry."""
    details = [
        f"{_field(side, port)} '{pin}': no pin or top-level port with exactly "
        "this name in the design"
        for side, port, pin in _rows(stdout, _RESOLVE_BEGIN, _RESOLVE_END, 3)
    ]
    for side, port, clock, pin, problem, detail in _rows(
        stdout, _CHECK_BEGIN, _CHECK_END, 6
    ):
        why = _PROBLEMS.get(problem, "was rejected: {detail}").format(
            clock=clock, detail=detail
        )
        details.append(f"{_field(side, port)} '{pin}' {why}")
    return "; ".join(details) or None


def check_errors(stdout: str) -> None:
    """Raise the :func:`error_message` of a session, if it has one."""
    message = error_message(stdout)
    if message is not None:
        raise PostRouteStaError(
            "I/O delay reference_pin constraint(s) rejected: " + message
        )


def response_echo(constraints: _Constraints, clock_port: str) -> dict[str, Any]:
    """The corner-invariant echo of which entries used which reference
    pin, spliced into the top level of both response shapes only when an
    entry named one."""
    rows = [
        {
            "side": entry.side,
            "port": entry.port,
            "clock": entry.clock,
            "reference_pin": entry.reference_pin,
        }
        for entry in reference_entries(
            constraints.input_delays, constraints.output_delays, clock_port
        )
    ]
    return {ECHO_KEY: rows} if rows else {}
