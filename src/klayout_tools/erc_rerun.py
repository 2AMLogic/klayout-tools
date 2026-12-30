"""Re-run a committed ``klt erc`` report from the inputs it recorded.

The ``--rerun`` half of ``klt erc --check`` (issue #3060): what
:func:`klayout_tools.erc.rerun_erc_report` runs once it has read the report
and resolved its layout path.
"""

from __future__ import annotations

from typing import Any

from ._report_verify import get_path
from .erc import run_erc
from .erc_spec import ErcError


class ErcRerunError(ErcError):
    """An :class:`ErcError` raised by a rerun, whose message names strings
    the committed report recorded (issue #10771).

    ``carried`` is those strings -- the layout, the spec, the top cell and
    the deck, then whatever the run's own error carried, such as stackup
    names from the spec (issue #10784) or a top cell name read from the
    layout (issue #10801) -- for the CLI's ``--format text`` error line to
    show each of their control characters as an escape: a report is a
    committed file a contributor's PR can shape, and printed raw an ESC in a
    recorded path drove the terminal and a line break in it split the line.
    ``str(exc)``, which a library caller and the JSON envelope's
    ``error.message`` read, is the message as composed.
    """

    def __init__(self, message: str, *carried: str) -> None:
        super().__init__(message)
        self.carried = carried


def rerun_recorded_inputs(committed: dict[str, Any], file_path: str) -> dict[str, Any]:
    """``run_erc`` over what ``committed`` recorded, ``file_path`` being its
    resolved layout; the spec, the top cell, the PDK, the deck and the report
    options are the report's own. An error the run raises is raised again as
    :class:`ErcRerunError`, carrying the recorded strings it may name."""
    deck = get_path(committed, ("provenance", "deck"))
    deck_name = deck.get("name") if isinstance(deck, dict) else None
    try:
        return run_erc(
            file_path,
            committed["spec"],
            top=committed.get("top"),
            pdk=committed.get("pdk"),
            deck=deck_name,
            findings_only=bool(committed.get("findings_only")),
            omit_antenna_tables=bool(committed.get("antenna_tables_omitted")),
            compact="compact" in committed,
            antenna_only=bool(committed.get("antenna_only")),
        )
    except ErcError as exc:
        recorded = (file_path, committed["spec"], committed.get("top"), deck_name)
        raise ErcRerunError(
            str(exc),
            *(value for value in recorded if isinstance(value, str) and value),
            *exc.carried,
        ) from exc
