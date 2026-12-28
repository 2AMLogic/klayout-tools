"""Verilog identifier spelling for generated source, shared by every writer.

Two writers each kept a copy of "is this a simple identifier" and they
drifted: the ``klt equiv`` replay testbench escaped reserved words (``\\reg ``,
issue #11562) while the ``klt synthesize`` blackbox stub emitted them bare
(``input reg;``), so a macro whose LEF named a pin ``reg`` produced a stub no
front end parsed (issue #11634). :data:`VERILOG_RESERVED_WORDS` and
:func:`verilog_identifier` are the single place both consult now. A leaf with
no dependencies, so any group may import it.
"""

from __future__ import annotations

import re

#: A Verilog *simple* identifier: no escape needed when emitting it into
#: generated source -- unless it spells a reserved word, see
#: :data:`VERILOG_RESERVED_WORDS`. Anything else (a flattened hierarchical
#: name ``q.x``, a bit-blasted ``q[0]``, a LEF pin ``a-b``) must be written
#: as a whitespace-terminated escaped identifier -- see
#: :func:`verilog_identifier`.
SIMPLE_IDENTIFIER_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*\Z")

#: The keywords of IEEE 1800-2017 (SystemVerilog, Annex B), a superset of
#: IEEE 1364-2005's own, which a front end (``iverilog -g2012``, Verilator,
#: Yosys with ``-sv``) may claim. Spelling such a name as a *simple*
#: identifier is a syntax error (``wire reg = 1'b1;``), exactly as an
#: unescaped ``a.b`` is. Icarus's non-IEEE extension keywords are switched
#: off at compile time instead (``-gno-xtypes``, see
#: :mod:`klayout_tools.equiv_replay_backends`).
VERILOG_RESERVED_WORDS = frozenset(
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


def verilog_identifier(name: str) -> str:
    """``name`` as a Verilog identifier token -- bare when it already is a
    legal simple identifier that spells no reserved word, else Verilog's
    escaped form (``\\name`` followed by the space that terminates the
    escape). Never rewritten: a macro port named ``A[0]`` keeps that exact
    name, which is what makes generated text link against the vendor's own
    netlist; an escaped identifier denotes the same name as its unescaped
    spelling, which is how both Yosys and the replay engines read it."""
    if SIMPLE_IDENTIFIER_RE.match(name) and name not in VERILOG_RESERVED_WORDS:
        return name
    return f"\\{name} "
