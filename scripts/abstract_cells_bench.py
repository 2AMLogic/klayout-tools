#!/usr/bin/env python3
"""Time the abstract-cell extraction of a flat block that is mostly fill (issue #10077).

Builds a synthetic stand-in for the reported design -- one flat top cell of
repeated standard-cell instances, three in four of them power-only fill and
tap cells, the rest inverters, with via-definition cells under them -- and
times ``klt extract --abstract-cells`` on it phase by phase. Two passes run
over the same stream: ``shipped`` is the extraction as it is, and
``direct_probes`` asks ``LayoutToNetlist.probe_net`` for every pin access
point, the way the pin-wiring pass worked before ``NetPolygons``. Each pass
writes a netlist; a differing digest between them is a wiring change, not a
timing one. The optional ``--rail-stubs`` variant adds non-box li1 supply
rails with a tap stub in every cell. Recorded results:
``benchmarks/abstract-cells/README.md``.

Usage::

    uv run python scripts/abstract_cells_bench.py [--rows 160] [--cols 160]
        [--rail-stubs] [--json]

Every timing is one full pass with the stream read afresh. The synthetic
stream is written to a temporary directory and discarded afterwards.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import tempfile
import time
from collections import Counter
from pathlib import Path
from unittest.mock import patch

import klayout
import klayout.db as kdb

import klayout_tools.extract as extract
import klayout_tools.extract_abstract_pin_join as pin_join
from klayout_tools.extract import run_extract

#: Sky130 drawing layers, in the roles the synthetic cells use them.
_LI, _MCON, _MET1, _VIA, _MET2 = (67, 20), (67, 44), (68, 20), (68, 44), (69, 20)
_LI_LABEL, _MET1_LABEL = (67, 5), (68, 5)
_ACTIVE, _TAP, _NWELL, _POLY = (65, 20), (65, 44), (64, 20), (66, 20)
_HEIGHT, _SITE = 2720, 460
_PATTERNS = ("mylib__fill*", "mylib__tap*", "mylib__inv*")
_STRAP_EVERY, _STRAP = 40, 260

#: Phases timed by wrapping the named function, in extraction order.
_PHASES = (
    (extract, "_collect_abstract_instances", "collect_abstract_instances"),
    (extract, "_local_pin_candidate_points", "local_pin_candidates"),
    (extract, "terminal_poly", "terminal_poly"),
    (extract, "_abstract_cell_body_identity_cover", "body_identity_cover"),
    (extract, "_abstract_cell_well_tie_cover", "well_tie_cover"),
    (extract, "_capacitor_top_via_exclusions", "capacitor_top_via_exclusions"),
    (extract, "_erase_abstracted_cell_geometry", "erase"),
    (extract, "_extract_connected_netlist", "l2n_extract_netlist"),
    (extract, "_wire_abstract_cells", "wire_abstract_cells"),
    (extract, "_reconcile_below_top_pins", "reconcile_top_pins"),
    (extract, "_detect_dead_metal", "detect_dead_metal"),
)


def _pad(layout, cell, via_cell, name, box, *, metal=True):
    """One pin: a li1 pad with its label, its vias and its met1 rail."""
    li, label = layout.layer(*_LI), layout.layer(*_LI_LABEL)
    cell.shapes(li).insert(box)
    cell.shapes(label).insert(
        kdb.Text(
            name, kdb.Trans((box.left + box.right) // 2, (box.bottom + box.top) // 2)
        )
    )
    if metal:
        cell.shapes(layout.layer(*_MET1)).insert(box)
        for x in range(box.left + 60, box.right - 150, 380):
            cell.insert(
                kdb.CellInstArray(via_cell.cell_index(), kdb.Trans(x, box.bottom))
            )


def _cell(layout, name, width, extra_pins, via_cell, *, rail_stubs=False):
    """A cell of ``width`` dbu: the ``VPWR``/``VGND`` rails every standard
    cell draws, one more pad per ``(pin name, box, metal)`` in
    ``extra_pins``, and the device layers the abstraction erases."""
    cell = layout.create_cell(name)
    for layer, box in (
        (_NWELL, kdb.Box(0, 0, width, _HEIGHT)),
        (_ACTIVE, kdb.Box(100, 600, width - 100, 2000)),
        (_TAP, kdb.Box(100, 600, width - 100, 2000)),
        (_POLY, kdb.Box(300, 700, 400, 1300)),
    ):
        cell.shapes(layout.layer(*layer)).insert(box)
    for pin, box, metal in (
        ("VPWR", kdb.Box(0, 0, width, 170), True),
        ("VGND", kdb.Box(0, _HEIGHT - 170, width, _HEIGHT), True),
        *extra_pins,
    ):
        _pad(layout, cell, via_cell, pin, box, metal=metal)
    if rail_stubs:
        # Abutting rails with a local diffusion/tap stub in every cell.
        li = layout.layer(*_LI)
        cell.shapes(li).insert(kdb.Box(150, 170, 310, 500))
        cell.shapes(li).insert(kdb.Box(150, _HEIGHT - 500, 310, _HEIGHT - 170))
    return cell


def block(rows: int, cols: int, path: str, *, rail_stubs=False) -> dict[str, int]:
    """Write the ``rows`` x ``cols`` block and return its instance counts.

    Every row holds ``cols`` cells of a fill, fill, tap, inverter cycle --
    three in four power-only -- and alternate rows are mirrored, as placed
    rows are, so like-named rails abut. Each row's rails are separate: the
    distribution network is met2 straps with vias on same-named rails only,
    so ``VPWR`` and ``VGND`` stay two nets. Each inverter drives the next
    one's ``A`` from its ``Y`` on met1.
    """
    layout = kdb.Layout()
    layout.dbu = 0.001
    via_cell = layout.create_cell("mylib__via_l1m1")
    via_cell.shapes(layout.layer(*_MCON)).insert(kdb.Box(0, 0, 170, 170))
    via2_cell = layout.create_cell("mylib__via_m1m2")
    via2_cell.shapes(layout.layer(*_VIA)).insert(kdb.Box(0, 0, 150, 150))
    fill = _cell(
        layout, "mylib__fill_1", 2 * _SITE, (), via_cell, rail_stubs=rail_stubs
    )
    tap = _cell(layout, "mylib__tap_1", 2 * _SITE, (), via_cell, rail_stubs=rail_stubs)
    width = 3 * _SITE
    inv = _cell(
        layout,
        "mylib__inv_1",
        width,
        (
            ("A", kdb.Box(100, 900, 500, 1300), True),
            ("Y", kdb.Box(width - 500, 1500, width - 100, 1900), True),
            ("VPB", kdb.Box(width - 500, 300, width - 100, 500), False),
            ("VNB", kdb.Box(100, _HEIGHT - 500, 500, _HEIGHT - 300), False),
        ),
        via_cell,
        rail_stubs=rail_stubs,
    )
    kinds = ((fill, 2 * _SITE), (fill, 2 * _SITE), (tap, 2 * _SITE), (inv, width))
    li, met1, met2 = (layout.layer(*pair) for pair in (_LI, _MET1, _MET2))
    label = layout.layer(*_MET1_LABEL)
    top = layout.create_cell("top")
    counts = Counter()
    for row in range(rows):
        # Alternate rows are mirrored, as a placed standard-cell row is.
        place = (
            kdb.Trans(0, True, 0, row * _HEIGHT + _HEIGHT)
            if row % 2
            else kdb.Trans(0, row * _HEIGHT)
        )
        x = previous = 0
        for col in range(cols):
            cell, cell_width = kinds[col % len(kinds)]
            top.insert(kdb.CellInstArray(cell.cell_index(), place * kdb.Trans(x, 0)))
            counts[cell.name] += 1
            if cell is inv:
                if previous:
                    for wire in (
                        kdb.Box(previous + width - 400, 950, x + 400, 1150),
                        kdb.Box(
                            previous + width - 400, 1050, previous + width - 300, 1750
                        ),
                    ):
                        top.shapes(met1).insert(wire.transformed(place))
                previous = x
            x += cell_width
    total_width = x
    for strap_x in range(700, total_width - 700, _STRAP_EVERY * 2 * _SITE):
        for name, rail_y, offset in (
            ("VPWR", 85, 0),
            ("VGND", _HEIGHT - 85, _STRAP + 200),
        ):
            left = strap_x + offset
            top.shapes(met2).insert(
                kdb.Box(left, -600, left + _STRAP, rows * _HEIGHT + 600)
            )
            for row in range(rows):
                mirrored = row % 2
                place = (
                    kdb.Trans(0, True, 0, row * _HEIGHT + _HEIGHT)
                    if mirrored
                    else kdb.Trans(0, row * _HEIGHT)
                )
                top.insert(
                    kdb.CellInstArray(
                        via2_cell.cell_index(),
                        place * kdb.Trans(left + 55, rail_y - 75),
                    )
                )
                counts[via2_cell.name] += 1
            top.shapes(label).insert(kdb.Text(name, kdb.Trans(left + 100, rail_y)))
    layout.write(path)
    return dict(counts)


class _Timed:
    """Wall seconds and calls per wrapped name, ``probe_net`` included."""

    def __init__(self) -> None:
        self.seconds: Counter = Counter()
        self.calls: Counter = Counter()

    def wrap(self, function, name):
        def timed(*args, **kwargs):
            started = time.perf_counter()
            try:
                return function(*args, **kwargs)
            finally:
                self.seconds[name] += time.perf_counter() - started
                self.calls[name] += 1

        return timed


class _DirectProbe:
    """``probe_net`` itself, where ``NetPolygons`` is built: the pre-#10077 pass."""

    def __init__(self, l2n, dbu):
        self._l2n = l2n

    def __call__(self, region, point):
        return self._l2n.probe_net(region, point)


def measure(gds: str, *, direct: bool) -> dict:
    """One extraction pass: stage timings, phase timings, probe count and the
    written netlist's digest."""
    timed = _Timed()
    phases = {
        name: timed.wrap(getattr(extract, name), label) for _, name, label in _PHASES
    }
    with (
        patch.object(
            pin_join, "NetPolygons", _DirectProbe if direct else pin_join.NetPolygons
        ),
        patch.object(kdb.Netlist, "dup", timed.wrap(kdb.Netlist.dup, "netlist_dup")),
        patch.object(
            kdb.LayoutToNetlist,
            "probe_net",
            timed.wrap(kdb.LayoutToNetlist.probe_net, "probe_net"),
        ),
        patch.multiple(extract, **phases),
    ):
        report = run_extract(gds, "sky130", top="top", abstract_cell_patterns=_PATTERNS)
    netlist = Path(report["netlist_path"]).read_bytes()
    return {
        "stages": report["timing"]["stages"],
        "phases": {
            name: round(sec, 3)
            for name, sec in timed.seconds.most_common()
            if name != "probe_net"
        },
        "probe_net_calls": timed.calls["probe_net"],
        "probe_net_seconds": round(timed.seconds["probe_net"], 3),
        "warnings": len(report["warnings"]),
        "netlist_sha256": hashlib.sha256(netlist).hexdigest(),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--rows", type=int, default=160)
    parser.add_argument("--cols", type=int, default=160)
    parser.add_argument(
        "--rail-stubs",
        action="store_true",
        help="add li1 tap stubs to each supply rail",
    )
    parser.add_argument("--json", action="store_true", help="print one JSON object")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="klt-abstract-bench-") as folder:
        gds = str(Path(folder) / "block.gds")
        started = time.perf_counter()
        counts = block(args.rows, args.cols, gds, rail_stubs=args.rail_stubs)
        build_seconds = time.perf_counter() - started
        result = {
            "python": platform.python_version(),
            "klayout": klayout.__version__,
            "rows": args.rows,
            "cols": args.cols,
            "rail_stubs": args.rail_stubs,
            "instances": counts,
            "stream_bytes": Path(gds).stat().st_size,
            "build_seconds": round(build_seconds, 3),
            "passes": {},
        }
        for name, direct in (("shipped", False), ("direct_probes", True)):
            started = time.perf_counter()
            measured = measure(gds, direct=direct)
            measured["wall_seconds"] = round(time.perf_counter() - started, 3)
            result["passes"][name] = measured
    result["same_netlist"] = (
        len({p["netlist_sha256"] for p in result["passes"].values()}) == 1
    )
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print(f"instances {sum(counts.values())} in {result['stream_bytes']} bytes")
        for name, measured in result["passes"].items():
            calls = measured["probe_net_calls"]
            print(f"{name}: {measured['wall_seconds']} s, {calls} probe_net calls")
            for phase, seconds in measured["phases"].items():
                print(f"  {seconds:9.3f} s  {phase}")
        print("same netlist:", result["same_netlist"])
    if not result["same_netlist"]:
        raise SystemExit("the two passes wrote different netlists")


if __name__ == "__main__":
    main()
