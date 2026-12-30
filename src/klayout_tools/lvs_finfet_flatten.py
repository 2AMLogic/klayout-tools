"""Post-flatten FinFET finger re-merge for ``klt lvs`` (issue #4954)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping

    import klayout.db as kdb

    from .lvs_run_options import _LvsRunOptions

from .lvs_combine import _flatten_netlist_safely
from .lvs_crash_diagnostics import crash_stage
from .lvs_flatten import layout_keep
from .lvs_fold_members import combine_netlist_devices


@crash_stage("layout flatten and FinFET combine")
def flatten_layout_netlist(
    netlist: kdb.Netlist,
    opts: _LvsRunOptions,
    reference_spec: Mapping[str, Any],
    warnings: list[dict[str, Any]],
    top: str | None = None,
) -> None:
    """Flatten the layout netlist (appending any flatten warning to
    ``warnings``); for a FinFET layout re-merge the exactly-parallel fingers the
    flatten brought together (the extractor only merges within one circuit).
    ``top`` names the circuit the compare will select (issue #10816). The
    black boxes ``layout_keep`` picks for this request stay in place (issue
    #12209)."""
    keep = layout_keep(netlist, reference_spec, opts.flatten_reference)
    warning = _flatten_netlist_safely(netlist, "layout", keep=keep, top=top)
    if warning is not None:
        warnings.append(warning)
    if opts.finfet_layout:
        combine_netlist_devices(netlist)
