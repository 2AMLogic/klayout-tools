"""Post-flatten FinFET finger re-merge for ``klt lvs`` (issue #4954)."""

from __future__ import annotations

from glob import escape
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import klayout.db as kdb

from .lvs_combine import _flatten_netlist_safely
from .lvs_crash_diagnostics import crash_stage
from .lvs_fold_members import combine_netlist_devices


@crash_stage("layout flatten and FinFET combine")
def flatten_layout_netlist(
    netlist: kdb.Netlist,
    finfet: bool,
    warnings: list[dict[str, Any]],
    top: str | None = None,
) -> None:
    """Flatten the layout netlist (appending any flatten warning to
    ``warnings``); for a FinFET layout re-merge the exactly-parallel fingers the
    flatten brought together (the extractor only merges within one circuit).
    ``top`` names the circuit the compare will select (issue #10816)."""
    # The extractor marks the requested pin-only boundaries as precious.
    keep = (
        [escape(c.name) for c in netlist.each_circuit() if c.dont_purge]
        if finfet
        else None
    )
    warning = _flatten_netlist_safely(netlist, "layout", keep=keep, top=top)
    if warning is not None:
        warnings.append(warning)
    if finfet:
        combine_netlist_devices(netlist)
