"""Top-level pin correspondence checks for the Netgen LVS engine (issue #9875).

Netgen 1.5.323 reports ``Final result: Top level cell failed pin matching.``
when the top-level subcircuit pin lists cannot be matched (e.g. an extra or
missing top-level pin), while older packaged builds (1.5.133) log
``Cell pin lists for <c1> and <c2> altered to match.`` inside the final
``Subcircuit pins:`` section and still emit ``Result: Circuits match uniquely.``.
Both builds can also report equivalent pin lists after pairing swapped ports.
Use the full names from Netgen's Tcl result to identify those pairs.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from .lvs_base import CATEGORY_PIN_UNMATCHED, LvsError
from .lvs_mismatch import _mismatch

_PIN_TABLE_HEADER = "Subcircuit pins:"
_ALTERED_RE = re.compile(r"^Cell pin lists for .+ altered to match\.$", re.MULTILINE)
_NO_PIN_TOKENS = {"", "(no matching pin)", "(no pin)"}


def pin_comparison_script(circuits: str, setup: str, log: str, output: str) -> str:
    """Run LVS and record the top hierarchy entry from Netgen's Tcl result."""
    # Encode the full names, including any characters used as delimiters.
    return f"""\
set results [lvs {circuits} {setup} {log} -list]
set top [lindex $results end]
set pin_file [open {output} w]
if {{[dict exists $top pins]}} {{
    lassign [dict get $top pins] layout_pins reference_pins
    foreach layout_pin $layout_pins reference_pin $reference_pins {{
        binary scan [encoding convertto utf-8 $layout_pin] H* layout_hex
        binary scan [encoding convertto utf-8 $reference_pin] H* reference_hex
        puts $pin_file "$layout_hex\\t$reference_hex"
    }}
}}
close $pin_file"""


def read_netgen_pin_pairs(
    path: str, clean_name: Callable[[str], str]
) -> list[tuple[str, str]] | None:
    pairs = []
    try:
        with open(path, encoding="ascii") as handle:
            for line in handle:
                layout, reference = line.rstrip("\n").split("\t")
                pairs.append(
                    (
                        clean_name(bytes.fromhex(layout).decode("utf-8")),
                        clean_name(bytes.fromhex(reference).decode("utf-8")),
                    )
                )
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise LvsError(
            f"could not read netgen's top-level pin correspondence: {exc}"
        ) from exc
    return pairs


def top_level_pin_findings(
    log_text: str, pairs: list[tuple[str, str]] | None
) -> list[dict[str, Any]]:
    """Return ``pin.unmatched`` entries for top-level pin alterations or swaps."""
    _, table_header, last_table = log_text.rpartition(_PIN_TABLE_HEADER)
    if pairs is None:
        if table_header:
            raise LvsError("netgen did not produce top-level pin correspondence")
        return []

    unmatched_rows = [
        (left, right)
        for left, right in pairs
        if left in _NO_PIN_TOKENS or right in _NO_PIN_TOKENS
    ]
    if unmatched_rows or _ALTERED_RE.search(last_table if table_header else ""):
        return [
            _mismatch(
                CATEGORY_PIN_UNMATCHED,
                "error",
                "netgen: top-level cell failed pin matching",
                "both",
                details={
                    "unmatched_pins": [
                        {"layout": left, "reference": right}
                        for left, right in unmatched_rows
                    ]
                },
            )
        ]

    layout_names = {left.casefold() for left, _ in pairs}
    reference_names = {right.casefold() for _, right in pairs}
    swapped = [
        (left, right)
        for left, right in pairs
        if left.casefold() != right.casefold()
        and (left.casefold() in reference_names or right.casefold() in layout_names)
    ]
    if swapped:
        summary = ", ".join(f"{left} vs {right}" for left, right in swapped[:8])
        return [
            _mismatch(
                CATEGORY_PIN_UNMATCHED,
                "error",
                f"netgen: top-level cell pin names swapped ({summary})",
                "both",
                details={
                    "swapped_pins": [
                        {"layout": left, "reference": right} for left, right in swapped
                    ]
                },
            )
        ]
    return []
