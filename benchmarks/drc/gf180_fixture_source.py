#!/usr/bin/env python3
"""The ``--source`` fixture family of ``generate_gf180_dense_routed.py``.

The generator's drawn tile passes the enclosure reduction's gate and so
cannot cost what a routed layout costs. With ``--source`` the unit of the
array is instead the cell tree of a committed layout: the tree is copied once
into the stream and instantiated ``--array-rows`` x ``--array-cols`` times
under the fixture's top cell, which keeps the cluster shape of a real routed
layout and commits no new GDS. This module holds that mode, its options, and
the timestamp-free stream writer both fixture families share. See
``README.md`` beside this file.
"""

from __future__ import annotations

import argparse
import hashlib
import platform
from pathlib import Path
from typing import Any

#: A layout ``--source`` arrays; it is committed, never regenerated.
SOURCE_LAYOUT = "blocks/gf180-efuse-otp/output/die_top.gds"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def write_fixture(layout: Any, output: Path) -> dict[str, Any]:
    """Write ``layout`` as a timestamp-free GDS2 stream and describe the file."""
    import klayout.db as kdb

    output.parent.mkdir(parents=True, exist_ok=True)
    options = kdb.SaveLayoutOptions()
    options.format = "GDS2"
    options.gds2_write_timestamps = False
    layout.write(str(output), options)
    return {
        "path": str(output),
        "sha256": sha256(output),
        "bytes": output.stat().st_size,
    }


def source_options(target: argparse.ArgumentParser) -> None:
    """The ``--source`` family's options, for ``generate`` and ``run``."""
    target.add_argument(
        "--source",
        default="",
        help="array the cell tree of this layout instead of the drawn tile; "
        f"a relative path also resolves inside the checkout ({SOURCE_LAYOUT})",
    )
    target.add_argument(
        "--source-top",
        default="",
        help="cell to array (default: the source's only top cell)",
    )
    target.add_argument(
        "--copy-gap", type=int, default=50000, help="positive gap between copies, DBU"
    )


def source_path(name: str) -> Path:
    """The ``--source`` layout: ``name`` itself, or that path inside the
    checkout, so a batch job and a local run read the same file."""
    for path in (Path(name), Path(__file__).resolve().parents[2] / name):
        if path.is_file():
            return path
    raise SystemExit(f"--source layout not found: {name}")


def recursive_shapes(layout: Any, cell: Any) -> dict[str, int]:
    """Shapes below ``cell`` by ``layer/datatype``, one count per placement."""
    counts = {}
    for layer in layout.layer_indexes():
        info = layout.get_info(layer)
        iterator, count = cell.begin_shapes_rec(layer), 0
        while not iterator.at_end():
            iterator.next()
            count += 1
        if count:
            counts[f"{info.layer}/{info.datatype}"] = count
    return counts


def generate_from_source(args: argparse.Namespace, top_cell: str) -> dict[str, Any]:
    """Write a fixture that arrays the cell tree of ``args.source`` and return
    its record. The copies share one tree in the stream and sit
    ``args.copy_gap`` apart, so no copy touches or overlaps another."""
    import klayout.db as kdb

    for option in ("array_rows", "array_cols", "copy_gap"):
        if getattr(args, option) < 1:
            raise SystemExit(f"--{option.replace('_', '-')} must be at least 1")

    path = source_path(args.source)
    data = path.read_bytes()
    source = kdb.Layout()
    source.read(str(path))
    tops = source.top_cells()
    if args.source_top:
        cell = source.cell(args.source_top)
        if cell is None:
            raise SystemExit(f"no cell '{args.source_top}' in {args.source}")
    elif len(tops) == 1:
        cell = tops[0]
    else:
        raise SystemExit(
            f"{args.source} has {len(tops)} top cells; name one with --source-top"
        )
    layout = kdb.Layout()
    layout.dbu = source.dbu
    imported = layout.create_cell(cell.name)
    imported.copy_tree(cell)
    if layout.cell(top_cell) is not None:
        raise SystemExit(f"source cell tree contains reserved fixture top '{top_cell}'")
    copy_shapes = recursive_shapes(source, cell)
    extent = imported.bbox()
    copies = args.array_rows * args.array_cols
    layout.create_cell(top_cell).insert(
        kdb.CellInstArray(
            imported.cell_index(),
            kdb.Trans(),
            kdb.Vector(extent.width() + args.copy_gap, 0),
            kdb.Vector(0, extent.height() + args.copy_gap),
            args.array_cols,
            args.array_rows,
        )
    )
    try:
        shown = str(path.resolve().relative_to(Path(__file__).resolve().parents[2]))
    except ValueError:
        shown = str(path)
    return {
        "schema": "gf180-dense-routed-fixture/1",
        "generator": {
            "os": platform.system(),
            "architecture": platform.machine(),
            "klayout": kdb.__version__,
        },
        "source": {
            "path": shown,
            "sha256": hashlib.sha256(data).hexdigest(),
            "git_blob": hashlib.sha1(
                b"blob %d\0" % len(data) + data, usedforsecurity=False
            ).hexdigest(),
            "bytes": len(data),
            "top": cell.name,
            "cells": source.cells(),
            "dbu_um": source.dbu,
            "extent_dbu": [extent.width(), extent.height()],
        },
        "parameters": {
            "array_rows": args.array_rows,
            "array_cols": args.array_cols,
            "copy_gap": args.copy_gap,
        },
        "output": write_fixture(layout, Path(args.output)),
        "top_cell": top_cell,
        "dbu_um": source.dbu,
        "copies": copies,
        "copy_shapes": copy_shapes,
        "recursive_shapes": {k: n * copies for k, n in copy_shapes.items()},
    }
