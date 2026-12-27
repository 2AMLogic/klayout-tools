"""The ``klt netlist`` warning for an include xschem could not open (issue #10785).

This is a warning and not a gate: when xschem cannot open the file a symbol's
``spice_sym_def`` includes, it keeps the symbol's own pin order and says so on
stdout. :func:`_unopened_include_warnings` reads the whole stdout for it,
whatever the path, because some decks name an include that exists only where
the simulation runs.

Kept out of :mod:`klayout_tools.netlist_diagnostics` to hold that file under
its size ceiling.
"""

from __future__ import annotations

from typing import Any

#: ``warnings`` code for an include xschem could not open (issue #10785).
INCLUDE_NOT_OPENED_CODE = "include_not_opened"

#: xschem prints this when it cannot open the file a symbol's ``spice_sym_def``
#: includes, and then keeps the symbol's own pin order. Measured on 3.4.7: the
#: name follows, then ``": "`` and the Tcl error, which repeats the name.
_INCLUDED_FILE_REPORT = "has_included_subcircuit: error opening file "


def _unopened_includes(stdout: str) -> list[str]:
    """Files xschem reported it could not open, as it printed them, each once.

    A name runs from the report to the first ``": "`` after it, which starts
    the Tcl error, so it can span lines: xschem 3.4.7 takes the whole rest
    of the attribute as the file name when a second line follows the path.
    A name never reaches past the next report, and a report with no
    ``": "`` ends at its line break. The report is read wherever it starts
    on a line.
    """
    names = []
    for rest in stdout.split(_INCLUDED_FILE_REPORT)[1:]:
        end = rest.find(": ")
        if end == -1:
            end = rest.find("\n")
        names.append(rest if end == -1 else rest[:end])
    return list(dict.fromkeys(names))


def _unopened_include_warnings(stdout: str) -> list[dict[str, Any]]:
    """A ``warnings`` entry per include xschem reported it could not open.

    An entry names the file as xschem printed it. The report describes the
    xschem run and not one deck, so the whole stdout is read, and the export
    goes on: the status and the netlist bytes are unchanged.
    """
    return [
        {
            "code": INCLUDE_NOT_OPENED_CODE,
            "file": name,
            "message": (
                f"xschem could not open {name!r}, which a symbol's "
                "spice_sym_def includes, so it kept the symbol's own pin "
                "order: an instance line may be connected to the wrong ports. "
                "The netlist was exported as xschem wrote it. Fix the "
                "include's path if the file should exist here."
            ),
        }
        for name in _unopened_includes(stdout)
    ]
