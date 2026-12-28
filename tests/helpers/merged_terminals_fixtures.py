"""Hand-built reports of a driver and a receiver sharing one net, for the
per-terminal join tests of the merged runset leg (issue #11528): the join
itself and the writer that acts on it."""

from __future__ import annotations

MATCHED = [
    {"runset": "N", "runset_cluster_id": 1, "curated": "N", "cluster_id": 1},
    {"runset": "VGND", "runset_cluster_id": 2, "curated": "VGND", "cluster_id": 2},
    {"runset": "P", "runset_cluster_id": 3, "curated": "P", "cluster_id": 3},
    {"runset": "M", "runset_cluster_id": 4, "curated": "M", "cluster_id": 4},
]
CURATED_NETS = [
    {"name": name, "net_id": net_id}
    for name, net_id in (("N", 1), ("VGND", 2), ("P", 3), ("M", 4), ("VWELL", 5))
]
RUNSET_NETS = [
    {"name": name, "net_id": net_id}
    for name, net_id in (("N", 1), ("VGND", 2), ("P", 3), ("M", 4))
]


def _device(name, nets, cls="nfet"):
    return {"name": name, "class": cls, "nets": nets, "params": {}}


def _leg(device, resistance, terminal="D"):
    return {
        "device": device,
        "terminal": terminal,
        "leg_net": "",
        "resistance_ohm": resistance,
    }


def _parasitic(name, net_id, terminals, capacitance=1.0):
    return {
        "net": name,
        "net_id": net_id,
        "resistance_ohm": sum(t["resistance_ohm"] for t in terminals),
        "capacitance_ff": capacitance,
        "coupled": [],
        "terminals": terminals,
    }


#: A driver whose drain and a receiver whose gate share net ``N``; the
#: runset numbers them the other way round, and types both as the runset's
#: own class.
DRIVER = _device("DRV", {"s": "VGND", "g": "M", "d": "N", "b": "VGND"})
RECEIVER = _device("RCV", {"s": "VGND", "g": "N", "d": "P", "b": "VGND"})
PARASITICS = [
    _parasitic("N", 1, [_leg("DRV", 0.5), _leg("RCV", 0.5, "G")]),
    _parasitic("VGND", 2, [_leg("DRV", 0.1, "S"), _leg("RCV", 0.1, "S")]),
    _parasitic("P", 3, [_leg("RCV", 0.2)]),
    _parasitic("M", 4, [_leg("DRV", 0.2, "G")]),
]


def _runset_devices(*devices):
    return [_device(name, nets, "NMOS") for name, nets in devices]
