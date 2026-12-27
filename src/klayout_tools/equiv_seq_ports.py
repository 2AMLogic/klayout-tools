"""The flattened-netlist port parser of the ``"yosys-sequential"`` engine:
what each top-level port of the netlist stage 1 wrote is called, which way
it points, how wide it is declared (issue #10930), and which input ports
clock its registers (issue #10948).

Split out of ``equiv_seq_trace.py`` when the declared width was added
beside the direction and that file reached its file-size ceiling -- the
same split ``equiv_seq_stage1.py`` and ``equiv_seq_trace.py`` themselves
date from (#8734). ``equiv_seq_trace`` re-imports the names that predate
the split, so ``equiv_sequential``'s own import surface is unchanged.
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Iterator

from .equiv_errors import EquivError

#: Parses one `write_verilog -noattr`-emitted port declaration line, e.g.
#: `  input clk;`, `  output [3:0] sum;` or -- for a Verilog *escaped*
#: identifier -- `  output \q.x ;` (issue #1999). An escaped identifier is
#: terminated by whitespace, not by the next non-identifier character, so
#: Yosys emits a space between the name and the `;`; the `\s*` before the
#: `;` is what lets such a port be recognised at all. Without it the
#: port is silently invisible to `_parse_module_ports`, and `_run_sequential`'s
#: cut-point refinement then mistakes a top-level port for an internal wire
#: and blacklists away the very obligation that defines equivalence.
#: A signed port is written `output signed [7:0] o;`, and missing the word
#: hides the port in the same way (issue #10963).
#: The `[msb:lsb]` range is captured, never required to match a stricter
#: spelling: `_port_decl_width` reads it, and any range at all must still
#: leave the port visible.
_PORT_DECL_RE = re.compile(
    r"^\s*(input|output|inout)\s+(?:signed\s+)?(?:(\[[^\]]+\])\s+)?(\S+?)\s*;\s*$"
)
_MODULE_START_RE = re.compile(r"^\s*module\s+([^\s(]+)\s*\(")
_MODULE_END_RE = re.compile(r"^\s*endmodule\s*$")

#: One token of a module header's port list: an escaped identifier (which
#: ends only at whitespace, so it may itself contain `,` or `)`), a simple
#: identifier, or the `)` that closes the list.
_HEADER_TOKEN_RE = re.compile(r"\\\S+|[A-Za-z_][A-Za-z0-9_$]*|\)")

#: The first and last line of a `function` or `task` written inside a module.
#: Its arguments are declared with the same `input`/`output` lines as the
#: module's ports, and `write_verilog` renders every `$pmux` cell as such a
#: function with arguments `a`, `b` and `s` (issue #10173). Both words are
#: Verilog keywords, so no other line of a module body starts with one.
_SUBROUTINE_START_RE = re.compile(r"^\s*(?:function|task)\b")
_SUBROUTINE_END_RE = re.compile(r"^\s*end(?:function|task)\b")

#: The two bounds of a port declaration's `[msb:lsb]` range, matched against
#: exactly the text `_PORT_DECL_RE` captured.
_PORT_RANGE_RE = re.compile(r"\[\s*(-?\d+)\s*:\s*(-?\d+)\s*\]")


def _port_decl_width(range_text: str | None) -> int:
    """The bit width of the port declaration `_PORT_DECL_RE` matched with
    ``range_text`` captured (``None`` for a scalar port): one bit without a
    range, else the span of ``[msb:lsb]`` -- an ascending ``[0:3]`` is four
    bits wide too, so ``abs(msb - lsb) + 1``.

    A range that is not two integer literals counts as one bit. It cannot
    come from ``write_verilog`` of an elaborated design; hiding such a port
    instead would let stage 1 blacklist it (issue #1999), and a testbench
    net declared too narrow can only cost a counterexample its
    confirmation, never report ``"equivalent"``.
    """
    if range_text is None:
        return 1
    bounds = _PORT_RANGE_RE.fullmatch(range_text)
    if bounds is None:
        return 1
    msb, lsb = (int(bound) for bound in bounds.groups())
    return abs(msb - lsb) + 1


def _header_port_names(first: str, lines: Iterator[str]) -> list[str]:
    """The port names of a module header whose list starts with ``first``,
    reading on from ``lines`` as far as its closing ``)``: ``write_verilog``
    wraps a long list."""
    names: list[str] = []
    for line in itertools.chain((first,), lines):
        for token in _HEADER_TOKEN_RE.findall(line):
            if token == ")":
                return names
            names.append(token.lstrip("\\"))
    return names


def _parse_module_port_decls(
    netlist_path: str, module_name: str
) -> dict[str, tuple[str, int]]:
    """Parse ``module_name``'s ``input``/``output``/``inout`` port
    declarations out of the flattened Verilog ``write_verilog -noattr``
    already wrote to ``netlist_path`` (see
    :func:`_write_sequential_stage1_script`) --
    ``{port_name: (direction, width)}``.

    Gold and gate share identical port names by construction (``equiv_make``
    can only match wires with identical names -- a request whose gold/gate
    ports differ needs ``port_map``, exactly as the combinational engine
    already requires), so parsing the ``gold`` module block alone gives the
    complete, correct port list for both sides. ``inout`` ports are recorded
    but treated the same as ``output`` everywhere else in this engine (rare
    at the gate-level netlists it targets; not specially modelled).

    Every name in the module header must end up with a declaration (issue
    #10963): a port this parser cannot read raises :class:`EquivError`
    rather than being left out, since a left-out port is taken for an
    internal wire and its comparison dropped.

    Only the module's own declarations count. The argument declarations of
    a ``function`` or ``task`` inside it are skipped (issue #10173): read as
    ports they are passed to stage 2's ``sat -show``, which fails on a name
    the miter does not have, and they hide a same-named internal wire from
    stage 1's cut-point refinement.

    Port names are returned with Yosys's leading ``\\`` escape stripped --
    the same spelling :func:`_parse_unproven_equiv_signals` produces, which
    is what makes `_run_sequential`'s "is this unproven signal a top-level
    port?" test comparable at all (issue #1999), and the same spelling
    ``sat -show``'s own signal table is parsed back into by
    :func:`_parse_multicycle_signal_table`. Use :func:`_verilog_ident` when
    emitting one of these names back into generated Verilog.
    """
    try:
        with open(netlist_path, encoding="utf-8") as handle:
            text = handle.read()
    except OSError as exc:
        raise EquivError(
            f"could not read generated netlist '{netlist_path}': {exc}"
        ) from exc

    decls: dict[str, tuple[str, int]] = {}
    header: list[str] | None = None
    in_subroutine = False
    lines = iter(text.splitlines())
    for line in lines:
        if header is None:
            match = _MODULE_START_RE.match(line)
            if match and match.group(1) == module_name:
                header = _header_port_names(line[match.end() :], lines)
            continue
        if _MODULE_END_RE.match(line):
            break
        if in_subroutine:
            in_subroutine = not _SUBROUTINE_END_RE.match(line)
            continue
        if _SUBROUTINE_START_RE.match(line):
            in_subroutine = True
            continue
        match = _PORT_DECL_RE.match(line)
        if match:
            direction, range_text, name = match.groups()
            decls.setdefault(
                name.lstrip("\\"), (direction, _port_decl_width(range_text))
            )
    unread = [name for name in header or () if name not in decls]
    if unread:
        raise EquivError(
            f"could not read the declaration of port(s) {', '.join(unread)} of "
            f"module '{module_name}' in generated netlist '{netlist_path}'"
        )
    return decls


def _parse_module_ports(netlist_path: str, module_name: str) -> dict[str, str]:
    """``{port_name: direction}``: the direction alone, for the consumers
    that compare port *names* -- stage 1's cut-point refinement, which must
    never blacklist one, and stage 2's ``-show`` list -- in the shape every
    such consumer was written against."""
    return {
        name: direction
        for name, (direction, _width) in _parse_module_port_decls(
            netlist_path, module_name
        ).items()
    }


#: The header line of an ``always`` block. ``write_verilog`` renders every
#: flip-flop cell as one, with its whole sensitivity list on that line:
#: `always @(posedge clk, posedge rst)`. Whatever follows the list on the
#: same line is the start of the block's body.
_ALWAYS_HEADER_RE = re.compile(r"^(\s*)always\s*@\s*\(([^)]*)\)(.*)$")

#: One edge event of a sensitivity list, `posedge clk` or `negedge \rst_n `.
#: The net is a simple or an escaped identifier; a bit-select's `[..]` is
#: left unread, so `posedge clk[0]` still names the port `clk`.
_EDGE_EVENT_RE = re.compile(r"\b(?:posedge|negedge)\s+(\\\S+|[A-Za-z_][A-Za-z0-9_$]*)")

#: The condition of an `if` in the body of an ``always`` block, where a
#: flip-flop's block tests its own asynchronous set, reset or load.
_IF_CONDITION_RE = re.compile(r"\bif\s*\(([^)]*)\)")


def _module_body_lines(netlist_path: str, module_name: str) -> list[str]:
    """The lines between ``module <module_name>(...)`` and its
    ``endmodule`` in the flattened netlist; ``[]`` when there is no such
    module. Raises :class:`EquivError` when the netlist cannot be read."""
    try:
        with open(netlist_path, encoding="utf-8") as handle:
            text = handle.read()
    except OSError as exc:
        raise EquivError(
            f"could not read generated netlist '{netlist_path}': {exc}"
        ) from exc
    body: list[str] = []
    in_module = False
    for line in text.splitlines():
        if not in_module:
            match = _MODULE_START_RE.match(line)
            in_module = match is not None and match.group(1) == module_name
        elif _MODULE_END_RE.match(line):
            return body
        else:
            body.append(line)
    return body


def _deeper_than(line: str, indent: str) -> bool:
    """Whether ``line`` is indented past ``indent``: a statement that belongs
    to the ``always`` block whose header is indented by ``indent``, since
    ``write_verilog`` indents a block's body deeper than its header."""
    stripped = line.lstrip()
    return bool(stripped) and len(line) - len(stripped) > len(indent)


def _names_signal(condition: str, name: str) -> bool:
    """Whether the expression ``condition`` reads ``name`` as a whole
    identifier: ``rst`` in ``!rst`` but not in ``rst_n``."""
    return (
        re.search(rf"(?<![A-Za-z0-9_$]){re.escape(name)}(?![A-Za-z0-9_$])", condition)
        is not None
    )


def _parse_module_clock_ports(netlist_path: str, module_name: str) -> set[str]:
    """The ``input`` ports of ``module_name`` that clock its flip-flops
    (issue #10948): the ports an ``always`` block of the flattened netlist
    is sensitive to an edge of, minus the asynchronous set, reset or load.

    ``write_verilog`` renders a flip-flop as ``always @(posedge clk)`` for a
    plain register, ``always @(posedge clk, posedge rst)`` followed by
    ``if (rst) q <= 1'h0; else q <= d;`` for one with an asynchronous reset,
    and a single ``posedge clk`` event with the reset or enable tested in
    the body for a synchronous one. So of the edge events of a block, a net
    the same block tests in an ``if`` is the asynchronous control and every
    other net is the clock. A synchronous reset or enable never appears in
    a sensitivity list at all. The replay testbench drives the clocks of
    one step before the step's other inputs and the asynchronous controls
    after them -- see :func:`klayout_tools.equiv_seq_trace._build_sequential_testbench`.

    Only an edge of a top-level input port counts. A register clocked by an
    internal net (a gated clock) names no port, so none is reported and the
    testbench drives every input of a step together. Raises
    :class:`EquivError` when the netlist cannot be read.
    """
    lines = _module_body_lines(netlist_path, module_name)
    inputs = {
        match.group(3).lstrip("\\")
        for line in lines
        if (match := _PORT_DECL_RE.match(line)) and match.group(1) == "input"
    }
    clocks: set[str] = set()
    index = 0
    while index < len(lines):
        header = _ALWAYS_HEADER_RE.match(lines[index])
        index += 1
        if header is None or not _EDGE_EVENT_RE.search(header.group(2)):
            continue
        body = [header.group(3)]
        while index < len(lines) and _deeper_than(lines[index], header.group(1)):
            body.append(lines[index])
            index += 1
        tested = " ".join(_IF_CONDITION_RE.findall("\n".join(body)))
        for net in _EDGE_EVENT_RE.findall(header.group(2)):
            name = net.lstrip("\\")
            if name in inputs and not _names_signal(tested, name):
                clocks.add(name)
    return clocks


def _clock_inputs(netlist_path: str) -> set[str]:
    """The input ports that clock a register of ``gold`` or of ``gate``
    (issue #10948): the union over both sides, since a port that clocks
    either side's registers directly needs the clock phase of the replay
    whatever the other side does with it.

    ``set()`` when the netlist cannot be read. The counterexample replay
    compiles that same netlist next and reports the failure itself; without
    the clocks its testbench drives every input of a step together, as
    every testbench used to (see
    :func:`klayout_tools.equiv_seq_trace._build_sequential_testbench`).
    """
    try:
        return _parse_module_clock_ports(
            netlist_path, "gold"
        ) | _parse_module_clock_ports(netlist_path, "gate")
    except EquivError:
        return set()
