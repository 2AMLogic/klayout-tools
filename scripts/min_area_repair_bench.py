#!/usr/bin/env python3
"""Time the post-route minimum-area repair on a synthetic layer (issue #10927).

On a large block the DEF->GDS merge's `min_area_repair` pass could run for
well over an hour. The pass inserted each accepted patch into the top cell
and queried the same cell for the next candidate; on a cell whose shapes came
from a stream reader -- what the merge hands the pass, a `copy_tree` of the
DEF read -- the first layer query after an insert rebuilds the cell's whole
shape index. Judging `v` violations among `n` shapes therefore cost `v x n`.
The pass now judges every candidate first and inserts the patches together.

This script is the reproducible stand-in for that block: one met1 layer with
`--shapes` compliant squares and some isolated sub-minimum-area rectangles,
built in Python, written as GDS and read back so the cell is reader-built,
then copied into a fresh layout the way the merge copies its top cell. Every
violation is repaired. Two algorithms run over copies of the same layout and
must draw the same patches:

`pass`
    `repair_min_area` as shipped.
`reference`
    The insert-as-you-go loop the pass used before issue #10927, rebuilt here
    from the pass's own candidate and safety primitives.

A pass over one layer has a fixed part -- two merges of the whole layer, to
find the violations and to re-measure -- so the total at one violation count
does not isolate what each violation costs. Each `--shapes` size is therefore
timed at every count in `--violations` (default: 200 and 2000), and the
marginal cost per violation is the slope between the two largest counts.

Nothing here needs a PDK install: the pass reads the curated sky130 deck.

Usage::

    uv run python scripts/min_area_repair_bench.py            # a table on stdout
    uv run python scripts/min_area_repair_bench.py --json \\
        > benchmarks/min-area-repair/results.json

Exit codes: 0 = both algorithms repaired every violation identically and left
nothing violating, 1 = they disagreed or a violation was left over (the
timing is then still printed, for the record), 2 = unusable arguments.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import klayout.db as kdb

from klayout_tools.place_and_route_min_area import (
    _GROWTH_DIRECTIONS,
    _candidate_patch,
    _patch_is_safe,
    repair_min_area,
)
from klayout_tools.place_and_route_min_area_limits import (
    plain_layer_limits,
)

#: sky130A met1, and the deck that floors it.
_MET1 = (68, 20)
_VARIANT = "sky130A"

DEFAULT_SHAPES = (20_000, 80_000, 320_000)
DEFAULT_VIOLATIONS = (200, 2_000)
ALGORITHMS = ("reference", "pass")


def _limits(dbu_um: float) -> tuple[int, int, int]:
    """The deck's met1 area, width and spacing floors, in database units."""
    limits, nominal_dbu_um = plain_layer_limits(_VARIANT)
    entry = limits[_MET1]
    scale = nominal_dbu_um / dbu_um
    return (
        round(entry["area"][0] * scale * scale),
        round(entry["width"] * scale),
        round(entry["space"] * scale),
    )


def _reference(
    kdb_module: Any,
    top_cell: Any,
    layer_index: int,
    *,
    min_area_dbu2: int,
    min_width_dbu: int,
    min_space_dbu: int,
    die_box: Any,
) -> int:
    """`_repair_one_layer` as it was before issue #10927: an accepted patch
    goes into the cell at once, so the next candidate is judged against it
    through the cell's own layer query. Returns the patches drawn."""
    violations = (
        kdb_module.Region(top_cell.begin_shapes_rec(layer_index))
        .merged()
        .with_area(min_area_dbu2, None, True)
    )
    drawn = 0
    for polygon in violations.each_merged():
        for direction in _GROWTH_DIRECTIONS:
            candidate = _candidate_patch(
                kdb_module,
                polygon=polygon,
                direction=direction,
                shortfall_dbu2=min_area_dbu2 - int(polygon.area()),
                min_width_dbu=min_width_dbu,
            )
            if candidate is None:
                continue
            if _patch_is_safe(
                kdb_module,
                patch=candidate,
                polygon=polygon,
                top_cell=top_cell,
                layer_index=layer_index,
                min_area_dbu2=min_area_dbu2,
                min_space_dbu=min_space_dbu,
                die_box=die_box,
            ):
                top_cell.shapes(layer_index).insert(candidate)
                drawn += 1
                break
    return drawn


def _stream(shapes: int, violations: int, directory: str) -> str:
    """Write the synthetic layer as a GDS and return its path: `shapes`
    compliant 500 x 500 dbu squares on a 1000 dbu grid, and `violations`
    isolated 290 x 230 dbu rectangles (sky130's `L1M1_PR_MR` met1 landing,
    0.0667 um^2 against the 0.083 um^2 floor) in a free row above them, each
    with room to grow to its right."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("top")
    index = layout.layer(kdb.LayerInfo(*_MET1))
    side = math.isqrt(shapes)
    background = kdb.Region()
    for number in range(shapes):
        x, y = (number % side) * 1_000, (number // side) * 1_000
        background.insert(kdb.Box(x, y, x + 500, y + 500))
    top.shapes(index).insert(background)
    row_y = (shapes // side + 2) * 1_000
    row = kdb.Region()
    for number in range(violations):
        x = number * 1_000
        row.insert(kdb.Box(x, row_y, x + 290, row_y + 230))
    top.shapes(index).insert(row)
    options = kdb.SaveLayoutOptions()
    options.gds2_write_timestamps = False
    path = os.path.join(directory, "layer.gds")
    layout.write(path, options)
    return path


def _copy(path: str) -> tuple[Any, Any, int]:
    """The stream's top cell, read back and copied into a fresh layout -- the
    cell shape the merge hands the pass."""
    read = kdb.Layout()
    read.read(path)
    layout = kdb.Layout()
    layout.dbu = read.dbu
    top = layout.create_cell("top")
    top.copy_tree(read.top_cell())
    return layout, top, layout.find_layer(*_MET1)


def _added(before: Any, after: Any) -> list[str]:
    """The polygons `after` holds that `before` does not, sorted."""
    return sorted(str(polygon) for polygon in (after.merged() - before).each_merged())


def _time(algorithm: str, path: str, repeat: int) -> tuple[float, list[str], bool]:
    """Best-of-`repeat` seconds for `algorithm`, the patches it drew, and
    whether every run drew what it said and left nothing violating."""
    best: float | None = None
    drawn: list[str] = []
    clean = True
    for _ in range(repeat):
        layout, top, index = _copy(path)
        area, width, space = _limits(layout.dbu)
        before = kdb.Region(top.begin_shapes_rec(index)).merged()
        started = time.perf_counter()
        if algorithm == "pass":
            report = repair_min_area(
                kdb,
                layout=layout,
                top_cell=top,
                variant=_VARIANT,
                routing_layers={_MET1},
            )
            count = report["patches"]
        else:
            count = _reference(
                kdb,
                top,
                index,
                min_area_dbu2=area,
                min_width_dbu=width,
                min_space_dbu=space,
                die_box=None,
            )
        seconds = time.perf_counter() - started
        after = kdb.Region(top.begin_shapes_rec(index)).merged()
        drawn = _added(before, after)
        clean = (
            clean
            and count == len(drawn)
            and after.with_area(area, None, True).is_empty()
        )
        best = seconds if best is None else min(best, seconds)
    return best if best is not None else 0.0, drawn, clean


def _measure(shapes: int, violations: int, directory: str, repeat: int) -> dict:
    """One `(--shapes, --violations)` point: both algorithms on one stream."""
    path = _stream(shapes, violations, directory)
    timings = {name: _time(name, path, repeat) for name in ALGORITHMS}
    reference, shipped = timings["reference"], timings["pass"]
    return {
        "shapes": shapes,
        "violations": violations,
        "reference_seconds": round(reference[0], 4),
        "pass_seconds": round(shipped[0], 4),
        "patches": len(shipped[1]),
        "patches_agree": reference[1] == shipped[1] and len(shipped[1]) == violations,
        "clean": reference[2] and shipped[2],
    }


def _slopes(points: list[dict]) -> list[dict]:
    """Per shape count, the marginal cost per violation of each algorithm:
    the slope between its two largest violation counts."""
    slopes = []
    by_shapes: dict[int, list[dict]] = {}
    for point in points:
        by_shapes.setdefault(point["shapes"], []).append(point)
    for shapes, group in sorted(by_shapes.items()):
        if len(group) < 2:
            continue
        low, high = sorted(group, key=lambda point: point["violations"])[-2:]
        span = high["violations"] - low["violations"]
        slopes.append(
            {
                "shapes": shapes,
                "from_violations": low["violations"],
                "to_violations": high["violations"],
                "reference_ms_per_violation": round(
                    (high["reference_seconds"] - low["reference_seconds"])
                    / span
                    * 1_000,
                    4,
                ),
                "pass_ms_per_violation": round(
                    (high["pass_seconds"] - low["pass_seconds"]) / span * 1_000, 4
                ),
            }
        )
    return slopes


def _table(points: list[dict], slopes: list[dict]) -> None:
    print(f"{'shapes':>8} {'violations':>10} {'reference':>11} {'pass':>10}")
    for point in points:
        flag = "" if point["patches_agree"] and point["clean"] else "  NOT CLEAN"
        print(
            f"{point['shapes']:>8} {point['violations']:>10} "
            f"{point['reference_seconds']:>10.3f}s {point['pass_seconds']:>9.3f}s{flag}"
        )
    print()
    print(
        f"{'shapes':>8}  marginal ms per violation "
        f"({'reference':>9} -> {'pass':>9}), from the slope between violation counts"
    )
    for slope in slopes:
        print(
            f"{slope['shapes']:>8}  "
            f"{slope['reference_ms_per_violation']:>9.3f} -> "
            f"{slope['pass_ms_per_violation']:>9.3f}"
            f"  ({slope['from_violations']} to {slope['to_violations']} violations)"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--shapes",
        type=int,
        nargs="+",
        default=list(DEFAULT_SHAPES),
        help=f"compliant shapes on the layer (default: {DEFAULT_SHAPES})",
    )
    parser.add_argument(
        "--violations",
        type=int,
        nargs="+",
        default=list(DEFAULT_VIOLATIONS),
        help=(
            "sub-minimum-area rectangles per point, all repaired; one point per "
            f"count (default: {DEFAULT_VIOLATIONS})"
        ),
    )
    parser.add_argument(
        "--repeat", type=int, default=3, help="runs per measurement; the best is kept"
    )
    parser.add_argument("--json", action="store_true", help="a JSON record on stdout")
    arguments = parser.parse_args(argv)
    if min(*arguments.shapes, *arguments.violations, arguments.repeat) < 1:
        parser.error("every count must be at least 1")
        return 2

    with tempfile.TemporaryDirectory(prefix="klt-min-area-bench-") as directory:
        points = [
            _measure(shapes, violations, directory, arguments.repeat)
            for shapes in arguments.shapes
            for violations in sorted(set(arguments.violations))
        ]
    slopes = _slopes(points)

    if arguments.json:
        print(
            json.dumps(
                {
                    "klayout": getattr(kdb, "__version__", None),
                    "python": platform.python_version(),
                    "machine": platform.machine(),
                    "cpu_count": os.cpu_count(),
                    "repeat": arguments.repeat,
                    "points": points,
                    "marginal_ms_per_violation": slopes,
                },
                indent=2,
            )
        )
    else:
        _table(points, slopes)
    unclean = [
        point for point in points if not (point["patches_agree"] and point["clean"])
    ]
    if unclean:
        print(
            "the pass and the reference loop did not both repair every point "
            f"identically and cleanly: {unclean}",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
