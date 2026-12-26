"""``combine_devices()`` calls that leave each fold's membership on the devices.

The whole-netlist ``options.combine_devices`` records it through
:class:`~klayout_tools.lvs_combine_lineage.FoldLineage`. The other folds ``klt
lvs`` makes -- one circuit at a time, or the FinFET finger merges -- run
through these two, so ``device_correspondence[]`` (issue #10568) can say which
input devices a survivor stands for, or that it does not know.

They run before an ``options.flatten_*`` can rename a device, so unlike the
lineage they read a device's origin without fixing it (:func:`~klayout_tools.\
lvs_combine_origin.stamp_origin`): copies of one leaf device would share it.
"""

from __future__ import annotations

from typing import Any

from .lvs_combine_lineage import capture_fold_input, fold_lineage
from .lvs_combine_origin import origin_of
from .lvs_device_identity import forget_members, record_fold_members


def combine_circuit_devices(netlist: Any, circuit_name: str) -> None:
    """``Circuit.combine_devices()`` on one circuit of ``netlist``.

    KLayout's internal-consistency ``RuntimeError`` propagates; it leaves the
    circuit half merged, so every device's membership is then unknown."""
    circuit = netlist.circuit_by_name(circuit_name)
    fold_input = capture_fold_input(netlist, None, circuit_name, origin_of)
    try:
        circuit.combine_devices()
    except RuntimeError:
        forget_members(circuit)
        raise
    verified = fold_lineage(fold_input, netlist).verified
    record_fold_members(fold_input, netlist, verified)


def combine_netlist_devices(netlist: Any) -> None:
    """``Netlist.combine_devices()`` on a FinFET netlist."""
    fold_input = capture_fold_input(netlist, None, name_device=origin_of)
    netlist.combine_devices()
    verified = fold_lineage(fold_input, netlist).verified
    record_fold_members(fold_input, netlist, verified)
