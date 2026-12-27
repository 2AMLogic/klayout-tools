"""Verdict for a ``klayout-runset`` run whose runset recognized no devices
(split out of :mod:`klayout_tools.lvs_runset` to keep it under the file-size
ratchet ceiling)."""

from __future__ import annotations

from typing import Any

from ._c_stdout import read_netlist
from .lvs_mismatch import _mismatch
from .lvs_runset_census import _build_coverage, _class_census
from .lvs_runset_findings import _device_label
from .lvs_runset_power import (
    POWER_CONNECTIVITY_DEFAULT,
    PowerConnectivityOptions,
    runset_power_connectivity,
)


def _empty_extraction_verdict(
    l2n: Any,
    reference_path: str | None,
    power: PowerConnectivityOptions = POWER_CONNECTIVITY_DEFAULT,
) -> dict[str, Any]:
    """Verdict for a db with no cross-reference whose extracted netlist holds no
    devices: the runset recognized nothing, so its compare step never ran. The
    layout side is empty and every reference device is an unmatched
    ``device.unmatched`` finding (issue #4081). The reference netlist is the
    one stored in the db when present, else ``reference_path`` parsed as SPICE,
    its reader diagnostics forwarded to stderr (issue #9083), or ``{}`` when
    none can be obtained. ``power`` is ``options.power_connectivity`` resolved
    (issues #9021, #9022) and shapes the ``power_connectivity`` block."""
    import klayout.db as kdb

    from .lvs_runset import CATEGORY_NO_DEVICES, STATUS_INCONCLUSIVE, STATUS_MISMATCH

    reference = getattr(l2n, "reference", None)
    if reference is None and reference_path:
        try:
            reference = kdb.Netlist()
            read_netlist(reference, reference_path, kdb.NetlistSpiceReader())
        except Exception:
            return {}
    if reference is None:
        return {}

    layout_declared, layout_counts, layout_unnamed = _class_census(l2n.netlist())
    ref_declared, ref_counts, ref_unnamed = _class_census(reference)
    mismatches: list[dict[str, Any]] = []
    for circuit in reference.each_circuit():
        cname = {"layout": None, "reference": circuit.name}
        for device in circuit.each_device():
            cls = device.device_class().name
            mismatches.append(
                _mismatch(
                    "device.unmatched",
                    "error",
                    f"reference device '{_device_label(device)}' (class "
                    f"'{cls}') has no counterpart: the runset extracted no "
                    "devices from the layout",
                    "reference",
                    device={
                        "layout": None,
                        "reference": _device_label(device),
                        "class": cls,
                    },
                    circuit=cname,
                )
            )
    nothing = not ref_counts
    if nothing:
        mismatches.append(
            _mismatch(
                CATEGORY_NO_DEVICES,
                "error",
                "the runset recognized no devices on either side -- an "
                "empty compare is not a verdict",
                "both",
            )
        )
    top_circuits = list(reference.top_circuits())
    layout_netlist = l2n.netlist()
    layout_tops = list(layout_netlist.top_circuits()) if layout_netlist else []
    return {
        "status": STATUS_INCONCLUSIVE if nothing else STATUS_MISMATCH,
        "mismatches": mismatches,
        "power_connectivity": runset_power_connectivity(
            layout_netlist, power.enabled, power.expected_nets, power.domains
        ),
        "coverage": _build_coverage(
            layout_declared,
            ref_declared,
            layout_counts,
            ref_counts,
            layout_unnamed + ref_unnamed,
        ),
        "device_census": {"layout": layout_counts, "reference": ref_counts},
        "counts": {
            "nets": {"layout": 0, "reference": 0, "matched": 0},
            "devices": {
                "layout": 0,
                "reference": sum(ref_counts.values()),
                "matched": 0,
            },
            "pins": {"layout": 0, "reference": 0, "matched": 0},
        },
        "net_correspondence": [],
        "top": layout_tops[0].name if layout_tops else None,
        "reference_top": top_circuits[0].name if top_circuits else None,
    }
