"""The text line of a ``klt sim`` unit selection (``--corner``, issue #12548).

Split out of :mod:`klayout_tools.cli.sim_cmd` (at its size and complexity
ceilings) and :mod:`klayout_tools.cli.sim_dry_run_text`: a sweep report
carries the selection under ``environment.unit_selection``, a dry-run report
at the top level, and an unrestricted sweep carries none -- so each printer
calls its helper unconditionally and nothing is printed without a selection.
Ids come from the command line, so they are escaped like every other
request-sourced string (issue #10741).
"""

from __future__ import annotations

from typing import Any

from ..sim_unit_select import UNIT_SELECTION_KEY
from ._stdout_encoding import escaped


def print_unit_selection(report: dict) -> None:
    """The sweep report's ``selected:`` line, when a selection narrowed it."""
    selection = (report.get("environment") or {}).get(UNIT_SELECTION_KEY)
    if selection is not None:
        print(_selection_line(selection))


def print_dry_run_unit_selection(report: dict[str, Any]) -> None:
    """The dry-run report's indented ``selected:`` line, when it has one."""
    selection = report.get(UNIT_SELECTION_KEY)
    if selection is not None:
        print(f"  {_selection_line(selection)}")


def _selection_line(selection: dict[str, Any]) -> str:
    ids = selection["selected_corner_ids"]
    return (
        f"selected: {len(ids)} of {selection['expanded_unit_count']} unit(s) "
        f"by --corner: {', '.join(escaped(cid) for cid in ids)}"
    )
