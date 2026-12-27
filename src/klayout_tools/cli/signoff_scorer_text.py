"""Text renderers for the ``scoring command:`` disclosure (issue #10814).

A ``klt functional-verification`` report scored by the caller's own command
carries a ``scoring_command`` block; these say so in both of ``klt signoff``'s
text outputs. Kept beside :mod:`.signoff_tier_text` rather than in it, for that
module's file-size ratchet.
"""

from __future__ import annotations

import shlex

from ..signoff_text_line import print_report_line
from ._stdout_encoding import escaped


def command_scorer_statement(block: dict, where: str = "") -> str:
    """The ``scoring command:`` text for one ``scoring_command`` block (issue
    #10814): the command as ``shlex.join`` shows it, then the block's own
    statement.

    Each ``argv`` element goes through :func:`escaped` before the join, so a
    newline, CR, ESC or U+2028 in a recorded argument prints as its escape
    and neither ends the line nor starts a row: ``argv`` is the cited
    report's text, never the renderer's. A report that records no ``argv``
    says so instead of naming a command.
    """
    argv = block.get("argv")
    shown = (
        shlex.join(escaped(part) for part in argv)
        if isinstance(argv, list)
        else "(argv not recorded)"
    )
    return f"scoring command{where}: {shown} -- {block.get('statement')}"


def command_scorer_suffix(detail: dict | None) -> str:
    """What the envelope-aggregation text appends to a check's own line for a
    report scored by the caller's command (issue #10814); ``""`` for every
    other check."""
    block = (detail or {}).get("scoring_command")
    return f" ({command_scorer_statement(block)})" if block else ""


def print_command_scorers(item: dict) -> None:
    """One ``scoring command:`` line per caller-scored report a tier item
    cites (issue #10814), or nothing when it cites none.

    A ``met`` item is read through ``citation`` and every ``citations[]``
    member, an unmet one through ``citations_graded[]`` and, failing that,
    ``detail.cited_evidence``. So a functional report listed after the
    group's first member -- the only one the ``cite:`` line names -- still
    says who scored it, whether it or another member is what failed. A list
    qualifies each line with the member's position and evidence label, as
    the ``deck_drift:`` lines do.
    """
    citations = item.get("citations") or []
    if not citations and item.get("citation"):
        citations = [item["citation"]]
    graded = item.get("citations_graded") or []
    cited = (item.get("detail") or {}).get("cited_evidence") or {}
    if citations:
        members = [(c, c.get("file") or c.get("command")) for c in citations]
    elif graded:
        members = [(g, g.get("citation")) for g in graded]
    else:
        members = [(cited, cited.get("file") or cited.get("command"))]
    for position, (member, label) in enumerate(members, start=1):
        block = member.get("scoring_command")
        if not block:
            continue
        where = (
            f" (member {position} of {len(members)}: {escaped(label)})"
            if len(members) > 1
            else ""
        )
        print_report_line(f"        {command_scorer_statement(block, where)}")
