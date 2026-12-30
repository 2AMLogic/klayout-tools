"""Which ``request.reference`` shapes ``klt lvs --backend batch`` carries, and
what a SPICE ``reference.netlist`` may read (issues #10076, #11156, #12180).

Three shapes: a standalone SPICE netlist (``"plain-element"``, the default, or
``"subckt-call"``), gate-level Verilog, and a composite of a SPICE top with
``reference.gate_level_verilog``. The last two resolve library cells' pin
orders; a standalone netlist reads no pin-order source.

A SPICE netlist must be the only file of its side. The collected report pins
the files the request names, not an include closure, so a netlist that reads
another file is refused before upload (:func:`file_directives`). So is one
whose cards the reader and the ``subckt-call`` converter would split
differently (:func:`ambiguous_break`), which would leave the scan looking at
other cards than the run acts on. Both checks read the member of the built
archive, the bytes the runner reads, not the checkout file, which may change
during a submit.
"""

from __future__ import annotations

import os
import re
import shutil
import tarfile
import tempfile
from typing import Any

from ._spice_text import numbered_spice_cards
from .lvs_composite_reference import SPICE_FORMS, is_composite
from .netlist_normalize_scan import read_spice_text

#: The one ``reference.form`` whose ``reference.netlist`` is Verilog.
VERILOG_FORM = "gate-level-verilog"
SUPPORTED_REFERENCE_FORMS = (*SPICE_FORMS, VERILOG_FORM)
#: ``request.reference`` keys a run reads only to resolve library pin orders.
PIN_ORDER_FIELDS = ("library", "pin_order_files")

# Deliberately wider than the include scanners: KLayout's reader also follows
# `.include'x'` (no space), `.includex`, and a directive behind a NUL.
_DIRECTIVE = re.compile(r"[\s\x00]*\.(inc|lib)", re.IGNORECASE)
# `.lib <section>` opens a section of this file -- the reader takes one
# argument, bare or quoted, that way -- and every other `.lib` names a file.
# A bare argument is a word of the reader's name alphabet (`tt.1v8`); a quote
# inside one starts a second argument.
_WORD = r"[A-Za-z0-9_.:,!+$/&\\#\[\]|<>]+"
_SECTION = re.compile(
    rf"""[\s\x00]*\.lib[ \t]+(?:{_WORD}|"[^"]*"|'[^']*')[ \t]*(?:[;*].*)?""",
    re.IGNORECASE,
)
# The reader ends a card at LF (or CRLF) only; the `subckt-call` converter and
# the include scanners also end one at each of these.
_AMBIGUOUS_BREAK = re.compile(r"\r(?!\n)|[\v\f\x1c\x1d\x1e\x85\u2028\u2029]")


def reads_pin_orders(reference: dict[str, Any]) -> bool:
    """Whether the run resolves library pin orders for ``reference``."""
    return is_composite(reference) or reference.get("form") == VERILOG_FORM


def file_directives(path: str) -> list[str]:
    """The cards of the SPICE netlist ``path`` (gzip too, as the reader takes
    it) that may make the reader open another file: every ``.include`` /
    ``.inc`` and every ``.lib`` that is not a section opening. Raises
    :class:`OSError` when ``path`` cannot be read."""
    found = []
    for _, card in numbered_spice_cards(read_spice_text(path).split("\n")):
        match = _DIRECTIVE.match(card)
        if match and not (match[1].lower() == "lib" and _SECTION.fullmatch(card)):
            found.append(card.strip("\x00 \t\r\n\f\v"))
    return found


def ambiguous_break(path: str) -> str | None:
    """The first line break of the SPICE netlist ``path`` (gzip too) that is
    not LF or CRLF, as ``"U+000C on line 3"``; ``None`` without one. Raises
    :class:`OSError` when ``path`` cannot be read."""
    text = read_spice_text(path, newline="")
    match = _AMBIGUOUS_BREAK.search(text)
    if match is None:
        return None
    line = text.count("\n", 0, match.start()) + 1
    return f"U+{ord(match[0]):04X} on line {line}"


def refuse_included_netlist(
    tarball_path: str,
    netlist: str,
    reference: dict[str, Any],
    err_cls: type[Exception],
) -> None:
    """Refuse a SPICE ``reference.netlist`` that reads another file, naming
    its directives, or whose card boundaries are ambiguous, naming the first
    such break -- as the member ``netlist`` of the built ``tarball_path``
    holds it. Nothing for a Verilog one."""
    if reference.get("form", "plain-element") not in SPICE_FORMS:
        return
    try:
        with tempfile.TemporaryDirectory(prefix="klt-lvs-netlist-") as scratch:
            path = os.path.join(scratch, "reference")
            with tarfile.open(tarball_path, "r:gz") as archive:
                stream = archive.extractfile(netlist)
                assert stream is not None
                with open(path, "wb") as handle:
                    shutil.copyfileobj(stream, handle)
            stray_break = ambiguous_break(path)
            directives = file_directives(path)
    except OSError as exc:
        raise err_cls(f"could not read reference netlist {netlist}: {exc}") from exc
    if stray_break:
        raise err_cls(
            f"--backend batch needs LF or CRLF line breaks in reference.netlist; "
            f"{netlist} has {stray_break}, where the SPICE reader and converter "
            "split cards differently -- remove it or use --backend local"
        )
    if directives:
        kind = "composite" if is_composite(reference) else "SPICE"
        raise err_cls(
            f"--backend batch carries a self-contained {kind} reference.netlist; "
            f"{netlist} reads other files ({'; '.join(directives)}) -- "
            "inline them or use --backend local"
        )


__all__ = [
    "PIN_ORDER_FIELDS",
    "SUPPORTED_REFERENCE_FORMS",
    "VERILOG_FORM",
    "ambiguous_break",
    "file_directives",
    "reads_pin_orders",
    "refuse_included_netlist",
]
