"""Which ``request.reference`` shapes ``klt lvs --backend batch`` carries, and
what a SPICE ``reference.netlist`` may read (issues #10076, #11156, #12180).

Three shapes: a standalone SPICE netlist (``"plain-element"``, the default, or
``"subckt-call"``), gate-level Verilog, and a composite of a SPICE top with
``reference.gate_level_verilog``. The last two resolve library cells' pin
orders; a standalone netlist reads no pin-order source.

A SPICE netlist must be the only file of its side. The collected report pins
the files the request names, not an include closure, so a netlist that reads
another file is refused before upload (:func:`file_directives`).
"""

from __future__ import annotations

import os
import re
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
# `.lib <section>` opens a section of this file; every other `.lib` names one.
_SECTION = re.compile(r"[\s\x00]*\.lib[ \t]+\w+[ \t]*(?:[;*].*)?", re.IGNORECASE)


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


def refuse_included_netlist(
    root: str, netlist: str, reference: dict[str, Any], err_cls: type[Exception]
) -> None:
    """Refuse a SPICE ``reference.netlist`` (``netlist``, under ``root``) that
    reads another file, naming its directives. Nothing for a Verilog one."""
    if reference.get("form", "plain-element") not in SPICE_FORMS:
        return
    try:
        directives = file_directives(os.path.join(root, netlist))
    except OSError as exc:
        raise err_cls(f"could not read reference netlist {netlist}: {exc}") from exc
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
    "file_directives",
    "reads_pin_orders",
    "refuse_included_netlist",
]
