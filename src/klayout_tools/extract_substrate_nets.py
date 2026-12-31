"""``klt extract``: which extracted nets own drawn substrate-tap geometry.

Two consumers ask the same question of the live ``LayoutToNetlist``:

- ``--parasitics`` marks every net a drawn tap joins to a substrate global,
  in ``parasitics.nets[].substrate_globals`` and one ``warnings[]`` entry
  (issue #11145). Such a net keeps its own label, while its ground capacitor
  returns to the synthesized substrate node the netlist writes separately, so
  nothing else in the report tells it apart from an untied net.
- ``--substrate-spreading`` reads one net's tap contacts (issue #2561).

``tap_layers`` throughout is ``{substrate global name: registered layer}``:
the deck's ``substrate_net``, plus one ``<substrate_net>_iso<n>`` entry per
isolation island. The join is read from that connectivity, never from a net's
name, so a tap labelled ``VSS`` is found like any other.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from .extract_base import spice_safe_net_name
from .extract_progress_phases import phase
from .substrate_resistance import tap_contacts_from_region

if TYPE_CHECKING:
    import klayout.db as kdb

#: How many nets the ``warnings[]`` entry names before it only counts them.
_WARNING_NAMES = 5


def _tap_globals(
    l2n: kdb.LayoutToNetlist, net: kdb.Net, tap_layers: Mapping[str, int]
) -> set[str]:
    """The substrate globals whose tap layer has geometry on ``net``."""
    return {
        name
        for name, layer in tap_layers.items()
        if not l2n.polygons_of_net(net, layer).is_empty()
    }


def annotate_substrate_globals(
    l2n: kdb.LayoutToNetlist,
    circuit: kdb.Circuit | None,
    tap_layers: Mapping[str, int],
    ground_nets: list[dict[str, Any]],
) -> None:
    """Set ``substrate_globals`` on each ``_compute_parasitics`` ground entry.

    Runs while ``l2n`` is alive, after every net join and purge: a joined net
    reads both sides' geometry, and a purge-recreated net keeps its
    ``cluster_id``.
    """
    if circuit is None:
        return
    phase("substrate_globals")
    nets = {net.cluster_id: net for net in circuit.each_net()}
    for entry in ground_nets:
        net = nets[entry["net_id"]]
        entry["substrate_globals"] = sorted(_tap_globals(l2n, net, tap_layers))


def attach_substrate_globals(
    report: dict[str, Any] | None,
    parasitic_nets: tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]
    | None,
    warnings: list[str],
    substrate_net: str,
) -> None:
    """Add ``substrate_globals`` to each row of a finished ``parasitics`` block,
    in place, plus **one** summary to ``warnings`` when any row is joined.

    A no-op for ``report is None`` (no ``--parasitics``). The ground capacitor
    is flagged, not omitted: no R or C value and no netlist card changes. A
    FinFET deck draws no substrate tap, so its entries carry no tag and every
    row reports ``[]``.
    """
    if report is None:
        return
    assert parasitic_nets is not None
    by_id = {
        entry["net_id"]: entry.get("substrate_globals", [])
        for entry in parasitic_nets[0]
    }
    joined = []
    for row in report["nets"]:
        # Coupled substrate references have no ground-R/C measurement.
        row["substrate_globals"] = by_id.get(row["net_id"], [])
        if row["substrate_globals"]:
            joined.append(f"'{row['net']}' ({', '.join(row['substrate_globals'])})")
    if not joined:
        return
    more = len(joined) - _WARNING_NAMES
    warnings.append(
        f"--parasitics: {len(joined)} net(s) are joined to a substrate global "
        f"through a drawn substrate tap: {', '.join(joined[:_WARNING_NAMES])}"
        + (f", +{more} more" if more > 0 else "")
        + " -- each one's parasitics.nets[].capacitance_ff is still counted, as "
        f"a capacitor to the synthesized '{substrate_net}' node that the netlist "
        "keeps separate from the net (--parasitic-variant drop-c-ground:<net> "
        "omits it), so do not read it as that net's capacitance against the "
        "substrate. See parasitics.nets[].substrate_globals and "
        "docs/cli/extract.md's 'Nets joined to the substrate' section."
    )


def _read_substrate_taps(
    l2n: kdb.LayoutToNetlist,
    circuit: kdb.Circuit | None,
    layer_index: dict[str, int],
    dbu: float,
    substrate_spreading_net: str | None,
) -> dict[str, Any] | None:
    """One net's substrate-tie contacts, for ``--substrate-spreading``
    (issue #2561) -- ``None`` when the flag was not given or its name
    matches no net.

    Read off the ``tap_substrate`` layer: the exact region issue #490's
    ``tap - nwell_body_cover`` split already built for the NMOS body
    terminal, reused rather than re-derived, reduced to the plain position/
    area/effective-radius dicts
    :func:`~klayout_tools.substrate_resistance.tap_contacts_from_region`
    produces. Must run while ``l2n`` is still alive (``polygons_of_net`` is
    a live ``LayoutToNetlist`` API); the closed-form estimate built on top
    of it is assembled later, in :func:`extract_netlist_from_layout`, which
    has the deck *name* needed to resolve the curated substrate resistivity.

    A ``--substrate-spreading`` *name* can match several genuinely distinct,
    electrically unconnected net objects sharing one layout label. Same
    lowest-``cluster_id`` tie-break ``--mom-net`` documents (issue #811),
    for the same reason; the match count rides along so the caller can
    report the ambiguity.
    """
    if substrate_spreading_net is None or circuit is None:
        return None
    matched = [
        candidate
        for candidate in circuit.each_net()
        if candidate.cluster_id != 0
        and spice_safe_net_name(candidate.expanded_name()) == substrate_spreading_net
    ]
    if not matched:
        return None
    tap_net = min(matched, key=lambda net: net.cluster_id)
    return {
        "net": substrate_spreading_net,
        "net_id": tap_net.cluster_id,
        "matched_net_count": len(matched),
        "taps": tap_contacts_from_region(
            l2n.polygons_of_net(tap_net, layer_index["tap_substrate"]), dbu
        ),
    }
