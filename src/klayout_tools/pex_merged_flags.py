"""The merged ``klt pex`` leg's own option, ``--unmapped-net-resistance``
(issue #12071): where it is refused, and the warning its default form raises.

A leaf beside :mod:`klayout_tools.pex_runset` (whose ``refuse_unsupported``
and the dry run call the refusal), :mod:`klayout_tools.pex_merged_leg`
(which raises the warning after the merge) and
:mod:`klayout_tools.pex_asap7` (which carries it into ``klt pex``'s own
``warnings``). A **private implementation module, not part of the public
API**.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .extract_runset_flags import RUNSET_ENGINE
from .pex_errors import PexError

#: The key a merged leg's report carries its warning about the nets whose
#: series R screens their capacitance under (issue #12071): the one string
#: ``klt pex`` copies into its own ``warnings``, like ``CRITICAL_NET_WARNINGS``.
SHIELDING_RESISTANCE_WARNINGS = "shielding_resistance_warnings"


def shielding_resistance_warnings(extract_report: Mapping[str, Any]) -> list[str]:
    """The ``shielding``-form warning of a merged leg's report (issue
    #12071), ``[]`` for every other report and for a merged leg that kept
    no net in that form."""
    return list(extract_report.get(SHIELDING_RESISTANCE_WARNINGS) or ())


def carry_shielding_resistance_warning(report: dict[str, Any]) -> None:
    """Warn, on the merged report, about every net the netlist keeps in the
    ``shielding`` form of series R (issue #12071), or put nothing on the
    report when there is none.

    ``extraction.net_correspondence.shielding_resistance_nets`` names the
    nets; the warning repeats them in prose and says what the form does to
    an AC or transient result. The R sits between the net's node and the hub
    holding its ground and coupling capacitors: no signal crosses it at DC,
    but the capacitors' current does, so above 1 / (2 pi R C) the net loads
    its driver as R rather than as C -- optimistic for stability and delay.
    Like the selector warnings it is appended to the report's own
    ``warnings`` and stashed under :data:`SHIELDING_RESISTANCE_WARNINGS` for
    ``klt pex``, whose ``warnings`` carry no other extraction warning."""
    nodes = list(
        (report.get("net_correspondence") or {}).get("shielding_resistance_nets") or ()
    )
    if not nodes:
        return
    warning = (
        f"merged leg: series R written in the shielding form on {', '.join(nodes)} "
        "-- one lumped R between each net's node and the hub holding its ground "
        "and coupling capacitors. No signal crosses it at DC, but in AC and "
        "transient analysis the capacitors' current does, so above 1/(2 pi R C) "
        "the R screens the net's own capacitance and the net loads its driver "
        "as R rather than C: optimistic for stability and delay. "
        "--unmapped-net-resistance unwritten leaves the capacitors on the "
        "net's node and reports the R as not written (issue #12071)"
    )
    report["warnings"].append(warning)
    report[SHIELDING_RESISTANCE_WARNINGS] = [warning]


def refuse_unmapped_net_resistance(value: str | None, *, merged: bool) -> None:
    """Refuse ``--unmapped-net-resistance`` (issue #12071) unless ``merged``
    says this is the merged runset route, the only one that honours it -- the
    route selector and a ``--dry-run`` call it, as ``run_extract`` refuses
    ``--critical-net`` on a plain runset leg. ``None`` is the flag not given."""
    if value is None or merged:
        return
    raise PexError(
        "--unmapped-net-resistance is only used by the merged runset route "
        f"({RUNSET_ENGINE} with --deck or --parasitics-file), the only route "
        "that writes a matched net's series R between its node and its "
        "capacitor hub; see docs/cli/pex.md, 'Runset engine'"
    )
