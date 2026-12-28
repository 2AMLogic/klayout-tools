#!/usr/bin/env python3
"""Time ``klt diff --flattened`` across two database units (issue #9963).

Builds the issue's fixture -- two GDS files that each hold a 100 x 100 array
of one 10 nm square on a 20 nm pitch, 10,000 flattened shapes a side, at 1 nm
and at 0.5 nm per database unit -- and times three passes over it on the same
host: the geometry pipeline before PR #9957 (KLayout scans, merges and scales
each side itself), ``flattened_report`` as shipped, and ``flattened_report``
with every layer sent to the per-shape exact placement. PR #9957 made the
shipped pass four times slower than the first; the native scan of the integer
transform restored it. Recorded results:
``benchmarks/flattened-diff/README.md``.

Usage::

    uv run python scripts/flattened_diff_bench.py [--side 100] [--repeats 5] [--json]

Each timing is one full pass with the two files read afresh. Median over
``--repeats`` runs after one warm-up run; the passes alternate, so drift on a
shared host lands on all of them.
"""

from __future__ import annotations

import argparse
import json
import platform
import statistics
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from unittest.mock import patch

import klayout.db as kdb

import klayout_tools.layout_diff_flat as flat
from klayout_tools._layout import load_layout
from klayout_tools.layout_diff import LayoutDiffError
from klayout_tools.layout_diff_flat import _comparison_grid, flattened_report

_PITCH_NM = 20
_SIZE_NM = 10
_LAYER = (1, 0)
_UNITS_UM = (0.001, 0.0005)


def array(dbu: float, side: int) -> kdb.Layout:
    """A ``side`` x ``side`` array of one square, drawn at ``dbu`` micrometres."""
    layout = kdb.Layout()
    layout.dbu = dbu
    size = round(_SIZE_NM * 0.001 / dbu)
    pitch = round(_PITCH_NM * 0.001 / dbu)
    unit = layout.create_cell("UNIT")
    unit.shapes(layout.layer(*_LAYER)).insert(kdb.Box(0, 0, size, size))
    layout.create_cell("TOP").insert(
        kdb.CellInstArray(
            unit.cell_index(),
            kdb.Trans(),
            kdb.Vector(pitch, 0),
            kdb.Vector(0, pitch),
            side,
            side,
        )
    )
    return layout


def merge_base(files: tuple[str, str]) -> int:
    """Reproduce the per-layer geometry pipeline before PR #9957 for timing.

    KLayout scans, merges and scales the regions onto the common grid before
    counting XOR polygons. This pass omits the label and bounds scans.
    """
    layouts = [load_layout(file, LayoutDiffError) for file in files]
    grid = _comparison_grid(layouts[0].dbu, layouts[1].dbu)
    factors = (grid.factor_a, grid.factor_b) if grid else (1, 1)
    regions = []
    for layout, factor in zip(layouts, factors, strict=True):
        region = kdb.Region()
        index = layout.layer(*_LAYER)
        for root in layout.top_cells():
            region += kdb.Region(root.begin_shapes_rec(index))
        scaled = region.merged().transformed_icplx(
            kdb.ICplxTrans(factor, 0, False, 0, 0)
        )
        regions.append(scaled)
    xor = regions[0] ^ regions[1]
    xor.merge()
    return xor.count()


def exact_placement(files: tuple[str, str]) -> dict:
    """``flattened_report`` with every layer placed shape by shape."""
    with patch.object(flat, "exact_placement_layers", lambda layout, roots: None):
        return flattened_report(*files, top=None, max_items=50)


def shipped(files: tuple[str, str]) -> dict:
    return flattened_report(*files, top=None, max_items=50)


def measure(side: int, repeats: int) -> dict:
    """Median seconds per pass, the warm-up excluded; the passes alternate."""
    with tempfile.TemporaryDirectory() as folder:
        files = (
            str(Path(folder) / "a.gds"),
            str(Path(folder) / "b.gds"),
        )
        for file, dbu in zip(files, _UNITS_UM, strict=True):
            array(dbu, side).write(file)
        passes: dict[str, Callable[[tuple[str, str]], object]] = {
            "merge_base": merge_base,
            "native_scan": shipped,
            "exact_placement": exact_placement,
        }
        durations: dict[str, list[float]] = {name: [] for name in passes}
        outcomes: dict[str, object] = {}
        for _ in range(repeats + 1):
            for name, run in passes.items():
                start = time.monotonic()
                outcomes[name] = run(files)
                durations[name].append(time.monotonic() - start)
    return {
        "seconds": {
            name: statistics.median(times[1:]) for name, times in durations.items()
        },
        "xor_polygons": {
            name: (
                value
                if isinstance(value, int)
                else value["layers"][0]["xor_polygon_count"]
            )
            for name, value in outcomes.items()
        },
        "shapes_per_side": outcomes["native_scan"]["a"]["flattened_shapes"],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--side", type=int, default=100)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    measured = measure(args.side, args.repeats)
    shapes = args.side**2
    if (
        sorted(measured["xor_polygons"].values()) != [0, 0, 0]
        or measured["shapes_per_side"] != shapes
    ):
        print(f"fixture failed: {measured}", file=sys.stderr)
        return 1
    seconds = measured["seconds"]
    result = {
        "python": platform.python_version(),
        "klayout": kdb.__version__,
        "platform": platform.platform(),
        "side": args.side,
        "shapes_per_side": shapes,
        "pitch_nm": _PITCH_NM,
        "size_nm": _SIZE_NM,
        "dbu_um": list(_UNITS_UM),
        "repeats": args.repeats,
        "seconds": seconds,
        "vs_merge_base": {
            name: round(value / seconds["merge_base"], 2)
            for name, value in seconds.items()
        },
    }
    if args.json:
        print(json.dumps(result))
        return 0
    print(
        f"python {result['python']}  klayout {result['klayout']}  {result['platform']}"
    )
    print(
        f"{args.side} x {args.side} array of {_SIZE_NM} nm squares on a "
        f"{_PITCH_NM} nm pitch, 1 nm against 0.5 nm per unit: "
        f"{shapes} shapes a side"
    )
    print(f"repeats={args.repeats} (median, 1 warm-up excluded)")
    print(f"{'pass':<20}{'seconds':>10}{'vs merge base':>15}")
    for name, value in seconds.items():
        print(f"{name:<20}{value:>10.3f}{result['vs_merge_base'][name]:>14.2f}x")
    return 0


if __name__ == "__main__":
    sys.exit(main())
