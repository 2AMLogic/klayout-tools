"""Warnings a launched ``--attest`` command printed (issue #10799).

A command check keeps a command's output only when the command fails, so a
warning that leaves the exit code alone -- ``klt netlist --check`` passing
while xschem could not open an include, for instance, which can leave an
instance wired to the wrong ports (#10785) -- reached no signoff report at
all. :func:`printed_warnings` reads the whole merged stdout+stderr of a
launch for the line klt prints for such a warning and names each file, and
the CLI attaches them to the live result as the check's additive ``warnings``
list, on the same lifecycle as ``output_tail`` and ``duration_s``
(:mod:`.signoff_attest_command`, :mod:`.signoff_attest_live`). The warning
depends on the host, so it changes no status, no exit code and no ``-o``
byte: an include that exists only where the simulation runs is legitimate.

Only one warning is recognised, the one ``klt netlist`` prints for an
include xschem could not open. Its line carries no code, so the entry
supplies ``include_not_opened``. The line is printed in every output format,
also through a wrapper such as ``make``, and is matched wherever it starts.
"""

from __future__ import annotations

import ast
import re
from typing import Any

#: ``warnings`` code for an include xschem could not open: the code
#: ``klt netlist`` reports in its JSON (``netlist_unopened_include``).
INCLUDE_NOT_OPENED = "include_not_opened"

#: What each code means on a text row. The command's own stderr line is
#: captured, and shown only when the check fails.
MEANING = {
    INCLUDE_NOT_OPENED: (
        "xschem could not open this spice_sym_def include, so an instance "
        "may be wired to the wrong ports"
    ),
}

#: The line ``klt netlist`` prints (``cli.netlist_cmd._warn``):
#: ``klt netlist: warning: xschem could not open <name>, which a symbol's
#: spice_sym_def includes, so it kept the symbol's own pin order: ...``. The
#: name is printed with ``repr()``, so it is read as the string literal it
#: is, not up to the next quote: a quote, a backslash or a line break in a
#: name is escaped there, and the literal ends at the real closing quote.
#: The JSON report repeats the message without the ``klt netlist: warning:``
#: prefix, so it never matches and a file is not named twice.
_UNOPENED_INCLUDE_LINE = re.compile(
    r"klt netlist: warning: xschem could not open "
    r"(?P<literal>'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\")"
    r", which a symbol's spice_sym_def includes, so it kept the symbol's own "
    r"pin order:"
)


def unopened_includes(output: str) -> list[str]:
    """The files the ``klt netlist`` warning lines in ``output`` name, each
    once, in the order first named."""
    names = []
    for match in _UNOPENED_INCLUDE_LINE.finditer(output):
        literal = match["literal"]
        try:
            name = ast.literal_eval(literal)
        except (ValueError, SyntaxError):  # no repr wrote it: shown as printed
            name = literal
        if name not in names:
            names.append(name)
    return names


def printed_warnings(output: str) -> list[dict[str, str]]:
    """A ``{"code", "file"}`` entry per warning the merged stdout+stderr
    ``output`` of a launched command carries; empty when it carries none."""
    return [
        {"code": INCLUDE_NOT_OPENED, "file": name} for name in unopened_includes(output)
    ]


def recorded(value: Any) -> tuple[dict[str, str], ...] | None:
    """The ``warnings`` a ledger entry records, as :func:`printed_warnings`
    builds them: ``()`` when the entry names none (a launch that printed
    none, or an entry written before issue #10799), and ``None`` when
    ``value`` is not a list a launch could have written."""
    if value is None:
        return ()
    if not isinstance(value, list):
        return None
    for item in value:
        if not (
            isinstance(item, dict)
            and isinstance(item.get("code"), str)
            and isinstance(item.get("file"), str)
        ):
            return None
    return tuple({"code": item["code"], "file": item["file"]} for item in value)
