"""What ``klt extract --parasitics`` does with a recognised MoM capacitor's own
drawn metal (issue #11794).

A ``cap_cmomi``/``cap_cmomf`` device is one device card, but its finger stack
is also ordinary metal on the two terminal nets, so the lumped-RC pass measures
it like routing: ground capacitance on every level (no level shields another),
series R, and coupling between the two terminals. Whether that double-counts
depends on the bound model, so it stays in the interconnect RC by default and
the report says so; ``--parasitics-exclude-mom-cap-metal`` removes it.

Only *recognised* devices are affected: a marker that yields no device (wrong
port count, say) leaves its metal in ordinary interconnect extraction.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .extract_base import spice_safe_net_name

if TYPE_CHECKING:
    import klayout.db as kdb

#: The CLI spelling of the exclusion option.
EXCLUDE_FLAG = "--parasitics-exclude-mom-cap-metal"

#: ``parasitics.mom_capacitor_metal.treatment``.
INCLUDED = "included"
EXCLUDED = "excluded"


@dataclass(frozen=True)
class MomCapMetal:
    """One run's MoM-capacitor input to the parasitics pass: each recognised
    class's marker region (:func:`~klayout_tools.extract_mom_capacitor.
    register_mom_capacitors`) and whether the devices' own metal is excluded."""

    markers: Mapping[str, kdb.Region]
    exclude: bool = False


def _device_footprint(
    l2n: kdb.LayoutToNetlist, device: kdb.Device, markers: kdb.Region
) -> kdb.Region:
    """The component(s) of the merged ``markers`` under ``device``'s two port
    shapes."""
    import klayout.db as kdb

    ports = kdb.Region()
    for terminal in (0, 1):
        for shapes in l2n.shapes_of_terminal(device.terminal_ref(terminal)).values():
            ports += shapes
    return markers.interacting(ports)


def mom_cap_metal_treatment(
    l2n: kdb.LayoutToNetlist,
    circuit: kdb.Circuit,
    mom_caps: MomCapMetal | None,
    net_names: Mapping[int, str],
    reference_ids: Collection[int] = (),
) -> tuple[dict[tuple[int, int], kdb.Region], dict[str, Any] | None]:
    """``(excluded, report)`` for one parasitics run.

    ``net_names`` maps each *measured* net's ``cluster_id`` to its identity
    name. ``reference_ids`` are the substrate-reference nets, which are only
    coupling targets: their device metal is excluded too, but they are never
    reported. ``excluded`` maps ``(net_id, 0-based metal level)`` to the
    geometry to remove from that net before R, ground C and coupling are
    measured: the marker footprint of each recognised device on that net, on
    the levels its card claims (``MMIN``..``MMAX``). Empty unless
    ``mom_caps.exclude``.

    ``report`` is ``parasitics.mom_capacitor_metal``, or ``None`` when no
    recognised MoM capacitor has a terminal on a measured net.
    """
    import klayout.db as kdb

    excluded: dict[tuple[int, int], kdb.Region] = {}
    device_counts: dict[str, int] = {}
    net_ids: set[int] = set()
    if mom_caps is None or not mom_caps.markers:
        return excluded, None
    # Merged once per class: a unit-capacitor array has many devices per class.
    merged = {name: region.merged() for name, region in mom_caps.markers.items()}
    for device in circuit.each_device():
        name = device.device_class().name
        markers = merged.get(name)
        if markers is None:
            continue
        attached = {
            net.cluster_id
            for net in (device.net_for_terminal(t) for t in (0, 1))
            if net is not None
        }
        measured = {net_id for net_id in attached if net_id in net_names}
        if measured:
            device_counts[name] = device_counts.get(name, 0) + 1
            net_ids |= measured
        masked = measured | {n for n in attached if n in reference_ids}
        if not mom_caps.exclude or not masked:
            continue
        footprint = _device_footprint(l2n, device, markers)
        levels = range(int(device.parameter("MMIN")), int(device.parameter("MMAX")) + 1)
        for net_id in masked:
            for level in levels:
                excluded.setdefault((net_id, level - 1), kdb.Region()).insert(footprint)
    if not device_counts:
        return excluded, None
    return excluded, {
        "treatment": EXCLUDED if mom_caps.exclude else INCLUDED,
        "device_counts": dict(sorted(device_counts.items())),
        "nets": sorted(
            (
                {"net": spice_safe_net_name(net_names[net_id]), "net_id": net_id}
                for net_id in net_ids
            ),
            key=lambda entry: (entry["net"], entry["net_id"]),
        ),
    }


def attach_mom_cap_metal(
    report: dict[str, Any] | None, warnings: list[str], *, exclude: bool
) -> None:
    """Finish ``parasitics.mom_capacitor_metal`` on a built ``parasitics``
    block and, when the devices' metal is *included* in the interconnect RC,
    disclose it in ``warnings``. A no-op for ``report is None`` (no
    ``--parasitics``).

    The block is ``None`` when no recognised device touches a measured net,
    except under ``exclude``: it then records the request with empty counts,
    so ``--check --rerun`` replays it. The warning counts the nets instead of
    naming them: anonymous net numbers differ between builds, and the rerun
    comparison cannot rewrite them inside prose."""
    if report is None:
        return
    entry = report.setdefault("mom_capacitor_metal", None)
    if entry is None:
        if exclude:
            report["mom_capacitor_metal"] = {
                "treatment": EXCLUDED,
                "device_counts": {},
                "nets": [],
            }
        return
    if entry["treatment"] != INCLUDED:
        return
    devices = ", ".join(f"{n} {name}" for name, n in entry["device_counts"].items())
    warnings.append(
        "--parasitics includes the drawn metal of recognised MoM capacitors "
        f"({devices}) in the interconnect RC of {len(entry['nets'])} net(s), "
        "listed in parasitics.mom_capacitor_metal.nets[]: upper-metal area "
        "over the capacitor's own lower metal is charged to substrate with no "
        "inter-layer shielding, and the finger metal's series R (levels summed "
        "in series) and any coupling between the two terminals inside the "
        "marker are retained. These terms can overlap with the device model, "
        "so those nets' shunt capacitance and series R are approximations. "
        f"`klt extract {EXCLUDE_FLAG}` leaves the capacitor's own metal out. See "
        "docs/cli/extract.md's 'MoM capacitor metal under --parasitics' section."
    )
