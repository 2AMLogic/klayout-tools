"""Text renderers for the per-offender lines under an unmet item.

Moved unchanged out of :mod:`.cli.signoff_tier_text` to keep that module under
the file-size limit.
"""

from __future__ import annotations

import json

from ..signoff_text_line import print_report_line
from ..signoff_unmet_reasons import _REASON_LAYOUT_STREAM_MISMATCH
from ._stdout_encoding import encodable_on_stdout, escaped


def print_layout_stream_mismatch(item: dict) -> None:
    """Issue #9884: under an item 2 refused with ``layout_stream_mismatch``,
    the streams it attests and each cited physical report that hashed
    another -- both digests, so the pairing reads without the JSON. Prints
    nothing for every other item."""
    block = (item.get("detail") or {}).get(_REASON_LAYOUT_STREAM_MISMATCH)
    if not block:
        return
    print_report_line(
        f"        layout stream: item 2 attests {', '.join(block['attested'])}"
    )
    for conflict in block["conflicts"]:
        citation = conflict["citation"]
        if "pointer" in conflict:
            citation += f"#{conflict['pointer']}"
        if "cwd" in conflict:
            citation += f" [cwd={conflict['cwd']}]"
        print_report_line(
            f"        layout stream: item {conflict['item']} {conflict['kind']} "
            f"({citation}) hashed {conflict['content_hash']}, "
            "which item 2 did not attest"
        )


def _sta_corner_label(entry: dict) -> str:
    """The corner an ``sta_timing_failed`` entry names, fitted to one line.

    The name is copied from the cited `klt sta` report, so a string goes
    through :func:`escaped`: an ESC or a line break in it prints as ``\\x1b``
    or ``\\n`` instead of driving the terminal or starting a row. A name that
    is not a string prints as its JSON, like the values beside it. Only a
    missing or empty name reads as unnamed."""
    corner = entry["corner"]
    if corner is None or corner == "":
        return "(single corner)" if entry.get("single_corner") else "(unnamed corner)"
    return escaped(corner) if isinstance(corner, str) else json.dumps(corner)


def _print_sta_timing_failed(item: dict) -> None:
    """Issue #10448: one line per `klt sta` corner that failed the slack or
    ``timing_status`` rule, with the values compared, so a ``check_failed``
    row says which corner and which side. Prints nothing for every other
    item.

    The corner name and the citation label are the report's and the
    manifest's own text, so both are escaped; the values are JSON, which
    escapes a control character itself."""
    for entry in (item.get("detail") or {}).get("sta_timing_failed") or []:
        values = ", ".join(
            f"{key}={json.dumps(entry[key])}"
            for key in ("worst_slack_ns", "worst_hold_slack_ns", "timing_status")
        )
        source = f" [{escaped(entry['citation'])}]" if "citation" in entry else ""
        line = (
            f"        timing failed: {_sta_corner_label(entry)} "
            f"({', '.join(entry['failed'])}): {values}{source}"
        )
        print_report_line(encodable_on_stdout(line))


def print_unmet_listings(item: dict) -> None:
    """The per-offender lines under an unmet item's ``reason:`` line."""
    _print_sta_timing_failed(item)
    print_layout_stream_mismatch(item)
