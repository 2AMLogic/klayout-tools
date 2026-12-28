"""Line wrapping for the generated counterexample-replay testbench (#11624).

Both engines' testbenches instantiate ``gold`` and ``gate`` with the whole
connection list inside one pair of parentheses. Verilator's preprocessor
refuses a line carrying more than 40 000 tokens, and a design with a few
thousand one-bit ports reached that on the single instance line, so a
``sim_backend: "verilator"`` replay of such a counterexample could not
compile at all. :func:`instance_lines` emits the same statement with the list
wrapped. A leaf with no dependencies, so :mod:`klayout_tools.equiv_replay`
(combinational) and :mod:`klayout_tools.equiv_seq_trace` (sequential) can
both import it.
"""

from __future__ import annotations

#: Verilator's own limit, from its ``Too many preprocessor tokens on a line
#: (>40000)`` error.
VERILATOR_MAX_TOKENS_PER_LINE = 40_000

#: Longest line, in characters, :func:`instance_lines` emits unless a single
#: connection is itself longer. Every preprocessor token is at least one
#: character, so a line within this width is far below
#: :data:`VERILATOR_MAX_TOKENS_PER_LINE` whatever the token count; and a
#: design of a few ports still fits its whole connection list on one line,
#: byte for byte as every testbench generated before #11624.
MAX_LINE_CHARS = 100

_INDENT = "  "
_CONTINUATION = _INDENT * 2


def instance_lines(head: str, connections: list[str]) -> list[str]:
    """The statement ``<head> (<connections>);`` as one or more lines, each
    at most :data:`MAX_LINE_CHARS` characters: ``head`` is e.g.
    ``"gold u_gold"`` and every connection is already ``.port(net)``. The
    list that fits stays on the first line, as before #11624; a longer one
    continues on indented lines, the separating commas left at line ends --
    a newline is whitespace between connections to every replay backend."""
    prefix = f"{_INDENT}{head} ("
    lines: list[str] = []
    current = prefix
    for index, connection in enumerate(connections):
        piece = connection + ("," if index < len(connections) - 1 else "")
        candidate = f"{current} {piece}" if current != prefix else f"{prefix}{piece}"
        if len(candidate) > MAX_LINE_CHARS and current != prefix:
            lines.append(current)
            current = f"{_CONTINUATION}{piece}"
        else:
            current = candidate
    lines.append(f"{current});")
    return lines
