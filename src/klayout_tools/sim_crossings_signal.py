"""Render measurement signals for ngspice control-language expressions."""

from __future__ import annotations

import re

#: One voltage reference in a measurement signal, as
#: :func:`let_rhs` requotes it: ``v`` with one of ngspice's derivative
#: suffixes (``vdb(out)``, ``vm(a,b)``), its opening parenthesis, the node
#: arguments, and the closing parenthesis. The voltage branch of the token
#: shape :data:`klayout_tools.sim_form_signals.SAVE_TOKEN_RE` uses when it
#: scans the same text for the ``save`` card; a vector index after the
#: closing parenthesis (``v(out)[2]``) lies outside the match. Voltages
#: only: a bracketed branch name has no ``i(...)`` spelling that a ``let``
#: resolves.
_VOLTAGE_REF_RE = re.compile(r"(\bv[a-z]{0,2}\()([^()]*)(\))", re.IGNORECASE)

#: What may already wrap a node argument. Wrapped is wrapped: never a second
#: pair, whatever the quote character.
_QUOTE_CHARS = "\"'"


def _requote(match: re.Match[str]) -> str:
    """Keep the original voltage reference unless a node needs quotes."""
    quoted = []
    added_quotes = False
    for arg in match.group(2).split(","):
        arg = arg.strip()
        if ("[" in arg or "]" in arg) and not (
            len(arg) >= 2 and arg[0] == arg[-1] and arg[0] in _QUOTE_CHARS
        ):
            arg = f'"{arg}"'
            added_quotes = True
        quoted.append(arg)
    if not added_quotes:
        return match.group(0)
    return f"{match.group(1)}{','.join(quoted)}{match.group(3)}"


def let_rhs(signal: str) -> str:
    """Render a measurement signal as the right-hand side of a generated ``let``.

    A node name may carry brackets -- ``Q[0]`` from a bus-indexed schematic
    -- and ``.meas tran q0 FIND v(Q[0])`` accepts it. The control language
    does not: on a ``let`` RHS ngspice parses ``v(Q[0])`` as the vector ``Q``
    indexed by ``[0]``, so the assignment fails and no rawfile is written.
    Inside double quotes the name resolves: ``v("Q[0]")``. Every node argument
    of each ``v(...)`` reference that carries a bracket is quoted that way,
    wherever it sits in the expression. Everything else -- ordinary names,
    arithmetic around the reference, a differential pair's other node, a
    vector index after the closing parenthesis -- is left exactly as written,
    and a signal without a bracketed voltage node comes back unchanged (deck
    byte-identical).

    The quoting is for this ``let`` only. The ``save`` card and the
    diagnostics read the request's own spelling:
    ``sim_save_lines.required_save_vectors`` keeps ``v(q[0])``, which ``save``
    takes unquoted.
    """
    return _VOLTAGE_REF_RE.sub(_requote, signal)
