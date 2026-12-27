#!/usr/bin/env python3
"""Measure flat sky130 extraction and a PMOS-only hierarchical prototype.

Run with 'uv run python scripts/sky130_hierarchical_extract_bench.py SIDE'.
One JSON record covers one square array, read afresh for each extraction.
"""

from __future__ import annotations

import argparse
import json
import platform
import tempfile
import time
from pathlib import Path

import klayout
import klayout.db as kdb

from klayout_tools.extract import extract_netlist_from_layout
from klayout_tools.extract_progress import StageTimer, active_timer

ACTIVE, POLY, NWELL = (65, 20), (66, 20), (64, 20)
PITCH = 1300  # nm


def write_array(path: Path, side: int) -> None:
    layout = kdb.Layout()
    layout.dbu = 0.001
    leaf = layout.create_cell("pmos")
    # One diffusion island per device, a continuous gate per column and
    # a continuous well per row. Both kinds of net cross leaf boundaries.
    for layer, box in (
        (ACTIVE, kdb.Box(200, 450, 1100, 850)),
        (POLY, kdb.Box(575, 0, 725, PITCH)),
        (NWELL, kdb.Box(0, 150, PITCH, 1150)),
    ):
        leaf.shapes(layout.layer(*layer)).insert(box)
    top = layout.create_cell("array")
    top.insert(
        kdb.CellInstArray(
            leaf.cell_index(),
            kdb.Trans(),
            kdb.Vector(PITCH, 0),
            kdb.Vector(0, PITCH),
            side,
            side,
        )
    )
    layout.write(str(path))


def counts(netlist: kdb.Netlist) -> dict[str, int]:
    circuit = netlist.circuit_by_name("array")
    return {
        "devices": sum(1 for _ in circuit.each_device()),
        "nets": sum(1 for _ in circuit.each_net()),
    }


def curated(path: Path) -> dict:
    timer = StageTimer()
    owners: list[kdb.LayoutToNetlist] = []
    with active_timer(timer):
        result = extract_netlist_from_layout(
            str(path), "sky130", detect_dead_metal=False, extractor_out=owners
        )
    return {**timer.report()["stages"], **counts(result[0])}


def prototype(path: Path, *, flat: bool) -> dict:
    layout = kdb.Layout()
    layout.read(str(path))
    top = layout.top_cell()
    if flat:
        top.flatten(-1, True)
    extractor = kdb.LayoutToNetlist(kdb.RecursiveShapeIterator(layout, top, []))
    active, poly, well = (
        extractor.make_polygon_layer(layout.layer(*layer), name)
        for layer, name in ((ACTIVE, "active"), (POLY, "poly"), (NWELL, "well"))
    )
    p_active = active & well
    gate = p_active & poly
    sd = p_active - poly
    extractor.register(gate, "gate")
    extractor.register(sd, "sd")
    extractor.extract_devices(
        kdb.DeviceExtractorMOS4Transistor("pfet"), {"SD": sd, "G": gate, "W": well}
    )
    for conductor in (sd, gate, poly, well):
        extractor.connect(conductor)
    extractor.connect(gate, poly)
    start = time.perf_counter()
    extractor.extract_netlist()
    native_seconds = time.perf_counter() - start
    netlist = extractor.netlist()
    circuits = sum(1 for _ in netlist.each_circuit())
    # Probe the left diffusion of two neighbours as the production naming
    # passes would. A hierarchical leaf net can represent both occurrences.
    probes = []
    for x in (350, PITCH + 350):
        path_out: list[kdb.SubCircuit] = []
        net = extractor.probe_net(sd, kdb.Point(x, 600), path_out)
        probes.append(
            {
                "circuit": net.circuit().name,
                "cluster_id": net.cluster_id,
                "instance_path": [instance.id() for instance in path_out],
            }
        )
    top_devices = sum(1 for _ in netlist.circuit_by_name("array").each_device())
    start = time.perf_counter()
    netlist.flatten()
    flatten_seconds = time.perf_counter() - start
    return {
        "l2n_extract_netlist": round(native_seconds, 6),
        "circuits_before_flatten": circuits,
        "top_devices_before_flatten": top_devices,
        "diffusion_probes": probes,
        "netlist_flatten": round(flatten_seconds, 6),
        **counts(netlist),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("side", type=int, help="PMOS cells per row and per column")
    side = parser.parse_args().side
    if not 2 <= side <= 32767:
        parser.error("side must be between 2 and 32767 for a GDS array")
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "array.gds"
        write_array(path, side)
        results = {
            "curated": curated(path),
            "flat_prototype": prototype(path, flat=True),
            "hierarchical_prototype": prototype(path, flat=False),
        }
    print(
        json.dumps(
            {
                "side": side,
                "klayout": klayout.__version__,
                "python": platform.python_version(),
                **results,
            },
            indent=2,
        )
    )
    for name, result in results.items():
        # Each device has two private diffusion nets.
        if (result["devices"], result["nets"]) != (side**2, 2 * side**2 + 2 * side):
            raise SystemExit(f"{name} did not extract the expected PMOS array")
    if results["hierarchical_prototype"]["circuits_before_flatten"] <= 1:
        raise SystemExit("prototype lost the layout hierarchy")


if __name__ == "__main__":
    main()
