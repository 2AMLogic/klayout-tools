"""Generated Verilog for the counterexample replay of :mod:`klayout_tools.equiv`.

Both engines' confirmation testbenches share the Verilog identifier helper
(:func:`_verilog_ident`) and connection list formatter (:func:`instance_lines`).
This module builds the combinational single-vector testbench
(:func:`build_testbench`). :mod:`klayout_tools.equiv_seq_trace` builds the
sequential multi-cycle testbench. The shared helpers live here so both
:mod:`klayout_tools.equiv_replay` and ``equiv_seq_trace`` can import them.
"""

from __future__ import annotations

import re
from typing import Any

#: Wrap connection lists well below Verilator's limit of 40,000 tokens on
#: one line (#11624). An individual connection can exceed the target width.
MAX_LINE_CHARS = 100

_INDENT = "  "
_CONTINUATION = _INDENT * 2

#: A Verilog-2005 *simple* identifier: no escape needed when emitting it
#: into generated source -- unless it spells a reserved word, see
#: :data:`_VERILOG_RESERVED_WORDS`. Anything else (a flattened hierarchical
#: name `q.x`, a bit-blasted `q[0]`, a path-shaped `top/u1/z`) must be
#: written as a whitespace-terminated escaped identifier -- see
#: `_verilog_ident`.
_SIMPLE_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")

#: The keywords of IEEE 1800-2017 (SystemVerilog, Annex B), a superset of
#: IEEE 1364-2005's own, which either replay backend's front end (``iverilog
#: -g2012``, Verilator) may claim. Spelling such a name as a *simple*
#: identifier is a syntax error (``wire reg = 1'b1;``), exactly as an
#: unescaped ``a.b`` is. Icarus's non-IEEE extension keywords are switched
#: off at compile time instead (``-gno-xtypes``, see
#: :mod:`klayout_tools.equiv_replay_backends`).
_VERILOG_RESERVED_WORDS = frozenset(
    """
    accept_on alias always always_comb always_ff always_latch and assert assign
    assume automatic before begin bind bins binsof bit break buf bufif0 bufif1
    byte case casex casez cell chandle checker class clocking cmos config const
    constraint context continue cover covergroup coverpoint cross deassign
    default defparam design disable dist do edge else end endcase endchecker
    endclass endclocking endconfig endfunction endgenerate endgroup
    endinterface endmodule endpackage endprimitive endprogram endproperty
    endsequence endspecify endtable endtask enum event eventually expect export
    extends extern final first_match for force foreach forever fork forkjoin
    function generate genvar global highz0 highz1 if iff ifnone ignore_bins
    illegal_bins implements implies import incdir include initial inout input
    inside instance int integer interconnect interface intersect join join_any
    join_none large let liblist library local localparam logic longint
    macromodule matches medium modport module nand negedge nettype new nexttime
    nmos nor noshowcancelled not notif0 notif1 null or output package packed
    parameter pmos posedge primitive priority program property protected pull0
    pull1 pulldown pullup pulsestyle_ondetect pulsestyle_onevent pure rand
    randc randcase randsequence rcmos real realtime ref reg reject_on release
    repeat restrict return rnmos rpmos rtran rtranif0 rtranif1 s_always
    s_eventually s_nexttime s_until s_until_with scalared sequence shortint
    shortreal showcancelled signed small soft solve specify specparam static
    string strong strong0 strong1 struct super supply0 supply1 sync_accept_on
    sync_reject_on table tagged task this throughout time timeprecision
    timeunit tran tranif0 tranif1 tri tri0 tri1 triand trior trireg type
    typedef union unique unique0 unsigned until until_with untyped use uwire
    var vectored virtual void wait wait_order wand weak weak0 weak1 while
    wildcard wire with within wor xnor xor
    """.split()
)


def _verilog_ident(name: str) -> str:
    """Render ``name`` -- a port name as the solver's signal table returns
    it, i.e. already stripped of Yosys's leading ``\\`` -- as a legal Verilog
    identifier for emission into generated source.

    Simple identifiers that are not reserved words pass through verbatim, so
    every testbench this module already generated for such ports is
    byte-for-byte unchanged. Any other name -- one that is not a simple
    identifier (a flattened hierarchical output ``q.x``, a bit-blasted
    ``q[0]``) or that spells a reserved word (``reg``, issue #11562) --
    becomes a Verilog *escaped* identifier: a leading ``\\`` and a
    **trailing space**, which is the escape's terminator and therefore part
    of the token, not decoration (issue #1999). An escaped identifier
    denotes the same name as its unescaped spelling, which is why the
    flattened netlist's own ``input \\a.b ;`` and ``input \\reg ;`` ports
    are connected this way. Shared by the combinational
    :func:`build_testbench` and the sequential engine's own
    ``_build_sequential_testbench`` (``equiv_seq_trace``).
    """
    if _SIMPLE_IDENT_RE.match(name) and name not in _VERILOG_RESERVED_WORDS:
        return name
    return f"\\{name} "


def instance_lines(head: str, connections: list[str]) -> list[str]:
    """Wrap an instance statement between complete ``.port(net)`` connections.

    Keep lists that fit on the first line. Longer lists continue on indented
    lines with commas at line ends. This preserves the whitespace inside
    connections, including the terminators of escaped identifiers.
    """
    prefix = f"{_INDENT}{head} ("
    if not connections:
        return [f"{prefix});"]

    lines: list[str] = []
    current = prefix
    for index, connection in enumerate(connections):
        piece = connection + ("," if index < len(connections) - 1 else ");")
        candidate = f"{current} {piece}" if current != prefix else f"{prefix}{piece}"
        if len(candidate) > MAX_LINE_CHARS and current != prefix:
            lines.append(current)
            current = f"{_CONTINUATION}{piece}"
        else:
            current = candidate
    lines.append(current)
    return lines


def build_testbench(counterexample: dict[str, Any]) -> str:
    """Generate a minimal Verilog testbench that drives ``gold``/``gate``
    (as written by ``write_verilog`` to the netlist) with the exact
    concrete counterexample input vector and ``$display``s both modules'
    output vectors, so :func:`klayout_tools.equiv_replay.confirm_counterexample`
    can compare them independently of the SAT solver's own report.

    Port names that are not simple, non-reserved Verilog identifiers (a
    flattened hierarchical ``a.b``, a bit-blasted ``q[0]``, a reserved word
    such as ``reg``) are emitted through :func:`_verilog_ident` so the
    generated testbench still compiles; the ``$display`` *text* keeps the
    plain, unescaped spelling, since that is what the replay parses back
    out and what keys ``diverging_outputs`` and
    ``simulation.gold_outputs``/``gate_outputs`` (issue #11562).
    """
    inputs = counterexample["inputs"]
    outputs = sorted(
        set(counterexample["gold_outputs"]) | set(counterexample["gate_outputs"])
    )

    def _tb_net(prefix: str, name: str) -> str:
        """The testbench-local net carrying ``prefix``'s copy of ``name``."""
        return _verilog_ident(f"{prefix}_{name}")

    lines = ["module equiv_tb;"]
    for name, entry in inputs.items():
        ident = _verilog_ident(name)
        width = entry["width"]
        if width == 1:
            lines.append(f"  wire {ident} = 1'b{entry['bin']};")
        else:
            lines.append(f"  wire [{width - 1}:0] {ident} = {width}'b{entry['bin']};")

    for name in outputs:
        width = counterexample["gold_outputs"].get(
            name, counterexample["gate_outputs"].get(name)
        )["width"]
        if width == 1:
            lines.append(f"  wire {_tb_net('gold', name)}, {_tb_net('gate', name)};")
        else:
            lines.append(
                f"  wire [{width - 1}:0] {_tb_net('gold', name)}, "
                f"{_tb_net('gate', name)};"
            )

    def _ports(prefix: str) -> list[str]:
        conns = []
        for name in inputs:
            ident = _verilog_ident(name)
            conns.append(f".{ident}({ident})")
        conns += [
            f".{_verilog_ident(name)}({_tb_net(prefix, name)})" for name in outputs
        ]
        return conns

    lines.extend(instance_lines("gold u_gold", _ports("gold")))
    lines.extend(instance_lines("gate u_gate", _ports("gate")))
    lines.append("  initial begin")
    lines.append("    #1;")
    for name in outputs:
        for side in ("gold", "gate"):
            lines.append(
                f'    $display("EQUIV_SIM {side} {name} %b", {_tb_net(side, name)});'
            )
    lines.append("    $finish;")
    lines.append("  end")
    lines.append("endmodule")
    return "\n".join(lines) + "\n"
