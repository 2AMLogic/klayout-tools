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
clock's register pin, and a generated clock's target pin under its master
clock each leave the port untimed). So every session checks each reference
pin and stops before any timing is reported. The engine facts that check
rests on, all verified on the pinned build:

- A name may spell a top-level port, an instance pin (``instance/PIN``) or,
  since a port name may contain ``/``, both. ``sta::find_pin <name>`` is an
  exact hierarchical lookup, never a pattern, returning ``NULL`` for a miss;
  it cannot find a port named ``a/b``, whose pin is
  ``[sta::top_instance] find_pin``. So each name is resolved **once** to one
  pin handle, which both the delay lines and the check use, and a name that
  spells two different pins is refused.
- ``get_property <pin> clocks`` lists the clocks whose arrival reaches that
  pin, on an instance pin and on the pin of a top-level port alike (a data
  pin has none, before and after timing; ``clock_domains`` is the
  data-arrival property). A generated clock's target lists the generated
  clock and not its master, and the engine times that clock there.
- A pin carries an arrival of ``C`` exactly when ``C`` is in that list,
  whatever ``C`` is named.
- The check must run **after** the ``set_*_delay -reference_pin`` lines:
  the engine registers a delay's reference pin when it first enumerates
  the clock network, and a query that triggers that enumeration earlier
  (verified for the ``find_clk_nets`` / ``is_clock`` family, so the
  ``clocks`` property is read afterwards too) makes the delay silently
  untimed. Only the two ``find_pin`` lookups, which resolution needs before
  the lines are emitted, are called beforehand.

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
#: reference-pin block): one
#: ``REF\t<side>\t<port>\t<reference_pin>\t<problem>`` row per entry whose
#: pin does not name exactly one object of the design, and one
#: ``OBJECT\t<reference_pin>\t<port|pin>`` row per name that does.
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
_OBJECT_TAG = "OBJECT"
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
    """The two delay maps of the ``klt sta`` constraints record
    (:class:`klayout_tools.post_route_sta._StaConstraints`)."""

    @property
    def input_delays(self) -> IoDelayMap | None: ...

    @property
    def output_delays(self) -> IoDelayMap | None: ...


class _Run(Protocol):
    """What :func:`response_echo` reads off the ``klt sta`` run record
    (:class:`klayout_tools.post_route_sta._StaRunConfig`)."""

    @property
    def constraints(self) -> _Constraints: ...

    @property
    def clock_port(self) -> str: ...

    @property
    def reference_objects(self) -> dict[str, str]: ...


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
    """Resolve every reference pin to the one pin handle that both the delay
    lines and :func:`check_lines` use (``klt_ref_pins``, keyed by name): the
    pin of a top-level port from the port dict
    :func:`post_route_sta_io_constraints._port_check_lines` built, else an
    instance pin by exact name. A name that is neither, or that spells both a
    port and a different instance pin, is an error row and the session exits
    with :data:`_CHECK_EXIT_CODE`, before any delay is applied; each resolved
    name reports which kind of object it is. ``find_pin`` is the one engine
    query safe to run before the delay lines (see the module docstring). No
    lines without entries."""
    entries = reference_entries(input_delays, output_delays, clock_port)
    if not entries:
        return []
    names = " ".join(
        _tcl_literal(pin)
        for pin in dict.fromkeys(map(attrgetter("reference_pin"), entries))
    )
    return [
        "set klt_ref_pins [dict create]",
        "set klt_ref_problems [dict create]",
        f'puts "{_RESOLVE_BEGIN}"',
        f"foreach klt_ref_name [list {names}] {{",
        "    if {[catch {sta::find_pin $klt_ref_name} klt_ref_pin] "
        '|| $klt_ref_pin eq "NULL"} {',
        '        set klt_ref_pin ""',
        "    }",
        "    set klt_ref_object pin",
        "    if {[dict exists $klt_ports_by_name $klt_ref_name]} {",
        "        set klt_ref_top [[sta::top_instance] find_pin $klt_ref_name]",
        '        if {$klt_ref_pin ne "" && $klt_ref_pin ne $klt_ref_top} {',
        "            dict set klt_ref_problems $klt_ref_name ambiguous",
        "        }",
        "        set klt_ref_pin $klt_ref_top",
        "        set klt_ref_object port",
        "    }",
        '    if {$klt_ref_pin eq "" || $klt_ref_pin eq "NULL"} {',
        "        dict set klt_ref_problems $klt_ref_name not_found",
        "    }",
        "    dict set klt_ref_pins $klt_ref_name $klt_ref_pin",
        "    if {![dict exists $klt_ref_problems $klt_ref_name]} {",
        f'        puts "{_OBJECT_TAG}\\t$klt_ref_name\\t$klt_ref_object"',
        "    }",
        "}",
        "set klt_ref_errors {}",
        "foreach {klt_ref_side klt_ref_port klt_ref_clock klt_ref_name} "
        f"[list {_tcl_rows(entries)}] {{",
        "    if {[dict exists $klt_ref_problems $klt_ref_name]} {",
        "        lappend klt_ref_errors [list $klt_ref_side $klt_ref_port "
        "$klt_ref_name [dict get $klt_ref_problems $klt_ref_name]]",
        "    }",
        "}",
        "foreach klt_ref_err $klt_ref_errors {",
        _puts(_ROW_TAG, 4),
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
    "    global klt_ref_pins",
    "    if {[catch {",
    "        set klt_ref_pin [dict get $klt_ref_pins $klt_ref_name]",
    "        set klt_ref_clocks {}",
    "        foreach klt_ref_obj [get_property $klt_ref_pin clocks] {",
    "            lappend klt_ref_clocks [get_full_name $klt_ref_obj]",
    "        }",
    "    } klt_ref_msg]} {",
    "        return [list check_failed $klt_ref_msg]",
    "    }",
    "    if {[lsearch -exact $klt_ref_clocks $klt_ref_clock] < 0} {",
    "        return [list off_network {}]",
    "    }",
    "    return {{} {}}",
    "}",
]


def check_lines(
    input_delays: IoDelayMap | None, output_delays: IoDelayMap | None, clock_port: str
) -> list[str]:
    """The in-session check of every reference pin, emitted **after all
    delay lines** (see the module docstring) and before any report: the
    entry's clock must be among the clocks that reach the resolved pin. A
    rejected entry is a row of this block and the
    session exits with :data:`_CHECK_EXIT_CODE`, so a port the engine would
    leave untimed is never reported as timed. An engine that cannot answer is
    never waved through: its entries are rejected too. No lines without
    entries."""
    entries = reference_entries(input_delays, output_delays, clock_port)
    if not entries:
        return []
    return [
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


def _rows(
    stdout: str, begin: str, end: str, width: int, tag: str = _ROW_TAG
) -> list[tuple[str, ...]]:
    """The ``width``-element ``tag`` rows of one session's ``begin``/``end``
    block, or ``[]`` when the block is absent (the convention of the port
    check)."""
    block = _extract_block(stdout, begin, end)
    if block is None:
        return []
    rows = [line.split("\t") for line in block.splitlines()]
    return [
        tuple(parts[1:])
        for parts in rows
        if len(parts) == width + 1 and parts[0] == tag
    ]


def _field(side: str, port: str) -> str:
    return f"request.constraints.{side}_delays[{port!r}].reference_pin"


_PROBLEMS = {
    "off_network": (
        "is not on the network of clock '{clock}' -- OpenSTA would leave "
        "the port untimed without a warning; name a register clock pin, a "
        "clock-tree pin, a forwarded-clock output port or the clock's own "
        "source port"
    ),
    "check_failed": "could not be verified in the engine session: {detail}",
}


_UNRESOLVED = {
    "not_found": "no pin or top-level port with exactly this name in the design",
    "ambiguous": (
        "names both a top-level port and an instance pin -- ambiguous; name "
        "another pin on the clock's network"
    ),
}


def error_message(stdout: str) -> str | None:
    """The request error for a session whose reference-pin blocks rejected
    an entry, else ``None``. Each entry is named by its request field; an
    unresolved pin (the first block) is reported before the network check's
    rows, which only a session that passed the first block can carry."""
    details = [
        f"{_field(side, port)} '{pin}': "
        + _UNRESOLVED.get(problem, f"was rejected: {problem}")
        for side, port, pin, problem in _rows(stdout, _RESOLVE_BEGIN, _RESOLVE_END, 4)
    ]
    for side, port, clock, pin, problem, detail in _rows(
        stdout, _CHECK_BEGIN, _CHECK_END, 6
    ):
        why = _PROBLEMS.get(problem, "was rejected: {detail}").format(
            clock=clock, detail=detail
        )
        details.append(f"{_field(side, port)} '{pin}' {why}")
    return "; ".join(details) or None


def check_errors(stdout: str, objects: dict[str, str]) -> None:
    """Raise the :func:`error_message` of a session, if it has one; else add
    the kind of object (``port`` | ``pin``) each name resolved to into
    *objects* (the netlist, so the answer, is the same in every corner)."""
    message = error_message(stdout)
    if message is not None:
        raise PostRouteStaError(
            "I/O delay reference_pin constraint(s) rejected: " + message
        )
    rows = _rows(stdout, _RESOLVE_BEGIN, _RESOLVE_END, 2, _OBJECT_TAG)
    objects.update((name, kind) for name, kind in rows)


def response_echo(run: _Run) -> dict[str, Any]:
    """The corner-invariant echo of which entries used which reference
    pin, and the kind of object it resolved to (from :func:`check_errors`),
    spliced into the top level of both response shapes only when an entry
    named one."""
    objects = run.reference_objects
    rows = [
        {
            "side": entry.side,
            "port": entry.port,
            "clock": entry.clock,
            "reference_pin": entry.reference_pin,
            **(
                {"object": objects[entry.reference_pin]}
                if entry.reference_pin in objects
                else {}
            ),
        }
        for entry in reference_entries(
            run.constraints.input_delays,
            run.constraints.output_delays,
            run.clock_port,
        )
    ]
    return {ECHO_KEY: rows} if rows else {}
