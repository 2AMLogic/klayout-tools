"""Text lines for what ``klt signoff`` re-hashed: a citation's ``input:``
lines, and the unverified-inputs summary of the item that cites it.

:func:`_print_input_verified` is moved unchanged from :mod:`.signoff_cmd`,
which imports it back by name, for that module's file-size ratchet.
:func:`print_unverified_inputs` (issue #12416) prints the item-level summary
:mod:`..signoff_unverified_inputs` builds.
"""

from __future__ import annotations

from ..signoff_evidence_pin import INPUT_VERIFIED_NOTE_GLOSSES
from ..signoff_text_line import print_report_line
from ..signoff_unverified_inputs import unverified_input_lines
from ._stdout_encoding import encodable_on_stdout
from .signoff_tier_text import input_verified_statement


def _print_input_verified(citation: dict) -> None:
    """Print the citation's hash source and any verification details."""
    statement = input_verified_statement(citation)
    if statement is None:
        return
    print_report_line(f"        input: {statement}")
    note = citation.get("input_verified_note")
    if note is not None:
        gloss = INPUT_VERIFIED_NOTE_GLOSSES.get(note)
        print_report_line(
            f"        input note: {note}" + (f" -- {gloss}" if gloss else "")
        )
    for pex_input in citation.get("pex_inputs") or []:
        # Issue #2875: per-role schematic-side verification of a `pex` run.
        print_report_line(
            f"        pex input {pex_input['role']}: {pex_input['status']}"
        )


def print_unverified_inputs(item: dict) -> None:
    """Every recorded ``pex``/``sim`` input of a ``met`` item that changed or
    could not be compared, under its verdict line (issue #12416): a count
    line, then one line per input, whichever list member it belongs to.
    Prints nothing for an item with no ``unverified_inputs``. Disclosure
    only: no grade reads this.

    Fit paths, reasons and labels to stdout. The report printer also
    escapes control characters in these values.
    """
    for line in unverified_input_lines(item):
        print_report_line(encodable_on_stdout(f"        {line}"))
