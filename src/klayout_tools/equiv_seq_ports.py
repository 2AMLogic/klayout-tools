"""The flattened-netlist port parser of the ``"yosys-sequential"`` engine:
what each top-level port of the netlist stage 1 wrote is called, which way
it points, and how wide it is declared (issue #10930).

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
