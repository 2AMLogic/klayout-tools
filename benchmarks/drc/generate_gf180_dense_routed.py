#!/usr/bin/env python3
"""Generate a dense-routed GF180 fixture for the Metal1 enclosure rules (#9785).

``metal1.enclosing.contact.1`` (CO.6, 5 nm) and ``metal1.enclosing.via1.1``
(V1.3a, 0 nm) grew with the whole Contact/Via1 population until #9797 ran
``Region.enclosing_check`` on the operands that can pair. The reported ~51 MB
routed layout is not available, so the operator accepted a generated fixture
(ruling of 2026-12-21 on #9785): this script draws one on the GF180 layer map
-- Metal1 ``34/0``, Contact ``33/0``, Via1 ``35/0`` under a Metal2 ``36/0``
landing -- and ``generate`` is deterministic (seeded, no timestamps in the
stream), so two runs give the same bytes and the same sha256.

Three verbs share this file:

``generate``
    Writes a GDS whose top cell is an array of one tile of horizontal Metal1
    wires. Each wire alternates a contact segment (``contacts_per_segment``
    Contact squares at ``contact_pitch``, ``contact_enclosure`` on every side)
    with a via segment (``vias_per_segment`` Via1 squares at ``via_pitch``,
    ``via_enclosure``), the segment counts drawn from ``seed``. The stream
    stays small while the flattened layout grows with ``array``. The record on
    stdout carries the parameters, the output hash, the top cell, the DBU and
    the recursive shape counts.

    With ``--source`` the unit of the array is not the drawn tile but the cell
    tree of an existing layout, such as the routed block #9797 measured,
    ``blocks/gf180-efuse-otp/output/die_top.gds``: it is copied once into the
    stream and arrayed ``--array-rows`` x ``--array-cols`` times under the same
    top cell with ``--copy-gap`` between copies. A drawn tile passes the
    reduction's gate and so cannot cost what a routed layout costs; this keeps
    the cluster shape of a real one and commits no new GDS. The record names
    the source by sha256 and git blob, and gives the shape counts of one copy
    and of the whole array.
``profile``
    Loads a written fixture the way ``klt drc`` does and times the stages of
    the two rules separately: the merges, the plain facing-edge check, the
    containment subtraction, and the reduction probe plus reduced check.
``run``
    Runs the full curated deck in-process on a fixture and writes a ``klt drc``
    report. ``--variant baseline`` bypasses the enclosure reduction for the
    two Metal1 rules only -- they get the plain facing-edge primitive on the
    full operands -- and every other rule, and the whole ``optimized`` variant,
    runs the code under test unchanged. Both variants trace the two rules as
    they start and finish, so a run killed at the job cap still shows which
    rule it was in. See ``README.md`` beside this file.
"""

from __future__ import annotations

import argparse
import contextvars
import hashlib
import json
import operator
import os
import random
import shutil
import sys
import time
from pathlib import Path
from typing import Any

METAL1, CONTACT, VIA1, METAL2 = (34, 0), (33, 0), (35, 0), (36, 0)
LAYERS = {"metal1": METAL1, "contact": CONTACT, "via1": VIA1, "metal2": METAL2}
DBU_UM = 0.001
#: ``(rule id, cut layer, threshold in DBU)`` at the deck's nominal DBU.
ENCLOSURE_RULES = (
    ("metal1.enclosing.contact.1", CONTACT, 5),
    ("metal1.enclosing.via1.1", VIA1, 0),
)
#: Segment counts draw from this range around their nominal value.
COUNT_JITTER = (0.6, 1.4)
#: ``(flag, default, help)`` of the integer generator parameters, in record order.
PARAMETERS = (
    ("rows", 40, "wires per tile"),
    ("columns", 50, "segment pairs per wire"),
    ("array-rows", 1, "tiles down the column"),
    ("array-cols", 1, "tiles along the row"),
    ("wire-pitch", 600, "pitch of the wires in a tile"),
    ("contact-pitch", 480, "pitch of the contacts in a segment"),
    ("via-pitch", 520, "pitch of the vias in a segment"),
    ("contact-enclosure", 15, "Metal1 around every contact, DBU"),
    ("via-enclosure", 5, "Metal1 around every via, DBU"),
    ("metal2-enclosure", 10, "Metal2 around every via, DBU"),
    ("contacts-per-segment", 10, "nominal contacts per contact segment"),
    ("vias-per-segment", 6, "nominal vias per via segment"),
)
#: The cell tree ``--source`` arrays; it is committed, never regenerated.
SOURCE_LAYOUT = "blocks/gf180-efuse-otp/output/die_top.gds"
TOP_CELL, TILE_CELL = "dense_routed_top", "dense_routed_tile"


def _ensure_klayout() -> None:
    """Re-exec into the interpreter behind ``klt`` when this one cannot import
    ``klayout`` (a batch image's system ``python3``), with the checkout's ``src``
    ahead on ``PYTHONPATH`` so the code under test is the one that runs."""
    try:
        import klayout.db  # noqa: F401
    except ImportError:
        pass
    else:
        return
    klt = shutil.which("klt")
    if not klt:
        raise SystemExit("klayout is not importable and no klt is on PATH")
    with open(klt, encoding="utf-8") as handle:
        words = handle.readline().rstrip("\n").split("#!", 1)[-1].split()
    python = words[-1] if words else ""
    if not python or not os.path.exists(python):
        raise SystemExit(f"cannot find the interpreter behind {klt}")
    source_root = str(Path(__file__).resolve().parents[2] / "src")
    os.environ["PYTHONPATH"] = os.pathsep.join(
        [source_root, os.environ.get("PYTHONPATH", "")]
    ).rstrip(os.pathsep)
    os.execv(python, [python, os.path.abspath(__file__), *sys.argv[1:]])


def _generator_values(args: argparse.Namespace) -> dict[str, int]:
    """The generator parameters an argument namespace carries, by record key."""
    values = {
        flag.replace("-", "_"): getattr(args, flag.replace("-", "_"))
        for flag, _, _ in PARAMETERS
    }
    return {**values, "jog": args.jog, "seed": args.seed}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _write_fixture(layout: Any, output: Path) -> dict[str, Any]:
    """Write ``layout`` as a timestamp-free GDS2 stream and describe the file."""
    import klayout.db as kdb

    output.parent.mkdir(parents=True, exist_ok=True)
    options = kdb.SaveLayoutOptions()
    options.format = "GDS2"
    options.gds2_write_timestamps = False
    layout.write(str(output), options)
    return {
        "path": str(output),
        "sha256": _sha256(output),
        "bytes": output.stat().st_size,
    }


def _wire_shapes(p: dict[str, int], rng: random.Random) -> tuple[dict[str, Any], int]:
    """The boxes of one wire in tile coordinates by layer name, and its length."""
    import klayout.db as kdb

    ce, ve, pad = p["contact_enclosure"], p["via_enclosure"], p["metal2_enclosure"]
    boxes: dict[str, Any] = {"metal1": [], "contact": [], "via1": [], "metal2": []}
    x = 0
    for _ in range(p["columns"]):
        y = p["jog"] if p["jog"] and x else 0
        count = max(1, round(p["contacts_per_segment"] * rng.uniform(*COUNT_JITTER)))
        length = count * p["contact_pitch"] + 2 * ce
        boxes["metal1"].append(kdb.Box(x, y, x + length, y + 220 + 2 * ce))
        for index in range(count):
            left = x + ce + index * p["contact_pitch"]
            boxes["contact"].append(kdb.Box(left, y + ce, left + 220, y + ce + 220))
        x += length
        count = max(1, round(p["vias_per_segment"] * rng.uniform(*COUNT_JITTER)))
        length = count * p["via_pitch"] + 2 * ve
        boxes["metal1"].append(kdb.Box(x, 0, x + length, 260 + 2 * ve))
        boxes["metal2"].append(
            kdb.Box(x + ve - pad, ve - pad, x + length - ve + pad, 260 + ve + pad)
        )
        for index in range(count):
            left = x + ve + index * p["via_pitch"]
            boxes["via1"].append(kdb.Box(left, ve, left + 260, ve + 260))
        x += length
    return boxes, x


def generate(args: argparse.Namespace) -> dict[str, Any]:
    """Write the fixture and return its record (module docstring)."""
    import klayout.db as kdb

    if args.source:
        return generate_from_source(args)
    parameters = _generator_values(args)
    layout = kdb.Layout()
    layout.dbu = DBU_UM
    layers = {
        name: layout.layer(kdb.LayerInfo(*layer)) for name, layer in LAYERS.items()
    }
    tile = layout.create_cell(TILE_CELL)
    rng = random.Random(parameters["seed"])
    counts = {name: 0 for name in LAYERS}
    tile_width = 0
    for row in range(parameters["rows"]):
        boxes, length = _wire_shapes(parameters, rng)
        tile_width = max(tile_width, length)
        bottom = row * parameters["wire_pitch"]
        for name, shapes in boxes.items():
            target = tile.shapes(layers[name])
            for box in shapes:
                box.move(0, bottom)
                target.insert(box)
                counts[name] += 1
    tile_height = max(parameters["rows"], 1) * parameters["wire_pitch"]
    top = layout.create_cell(TOP_CELL)
    top.insert(
        kdb.CellInstArray(
            tile.cell_index(),
            kdb.Trans(),
            kdb.Vector(tile_width, 0),
            kdb.Vector(0, tile_height),
            parameters["array_cols"],
            parameters["array_rows"],
        )
    )
    output = Path(args.output)
    tiles = parameters["array_rows"] * parameters["array_cols"]
    return {
        "schema": "gf180-dense-routed-fixture/1",
        "parameters": parameters,
        "output": _write_fixture(layout, output),
        "top_cell": TOP_CELL,
        "dbu_um": DBU_UM,
        "tile_extent_dbu": [tile_width, tile_height],
        "tiles": tiles,
        "tile_shapes": {f"{LAYERS[k][0]}/{LAYERS[k][1]}": v for k, v in counts.items()},
        "recursive_shapes": {
            f"{LAYERS[k][0]}/{LAYERS[k][1]}": n * tiles for k, n in counts.items()
        },
    }


def _source_path(name: str) -> Path:
    """The ``--source`` layout: ``name`` itself, or that path inside the
    checkout, so a batch job and a local run read the same file."""
    for path in (Path(name), Path(__file__).resolve().parents[2] / name):
        if path.is_file():
            return path
    raise SystemExit(f"--source layout not found: {name}")


def _recursive_shapes(layout: Any, cell: Any) -> dict[str, int]:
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


def generate_from_source(args: argparse.Namespace) -> dict[str, Any]:
    """Write a fixture that arrays the cell tree of ``args.source`` and return
    its record (module docstring). The copies share one tree in the stream and
    are placed ``args.copy_gap`` apart, so no copy touches or overlaps another."""
    import klayout.db as kdb

    path = _source_path(args.source)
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
    copy_shapes = _recursive_shapes(source, cell)
    layout = kdb.Layout()
    layout.dbu = source.dbu
    imported = layout.create_cell(cell.name)
    imported.copy_tree(cell)
    extent = imported.bbox()
    copies = args.array_rows * args.array_cols
    top = layout.create_cell(TOP_CELL)
    top.insert(
        kdb.CellInstArray(
            imported.cell_index(),
            kdb.Trans(),
            kdb.Vector(extent.width() + args.copy_gap, 0),
            kdb.Vector(0, extent.height() + args.copy_gap),
            args.array_cols,
            args.array_rows,
        )
    )
    output = Path(args.output)
    try:
        shown = str(path.resolve().relative_to(Path(__file__).resolve().parents[2]))
    except ValueError:
        shown = str(path)
    return {
        "schema": "gf180-dense-routed-fixture/1",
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
        "output": _write_fixture(layout, output),
        "top_cell": TOP_CELL,
        "dbu_um": source.dbu,
        "copies": copies,
        "copy_shapes": copy_shapes,
        "recursive_shapes": {k: n * copies for k, n in copy_shapes.items()},
    }


def _regions(path: str, top: str) -> tuple[Any, dict[str, Any]]:
    """The layout and each layer's unmerged ``Region``, built as ``klt drc``
    builds them. The regions read lazily; the caller keeps the layout alive."""
    import klayout.db as kdb

    layout = kdb.Layout()
    layout.read(path)
    cell = layout.cell(top)
    if cell is None:
        raise SystemExit(f"no cell '{top}' in {path}")
    regions = {
        name: kdb.Region(
            cell.begin_shapes_rec(layout.find_layer(kdb.LayerInfo(*layer)))
        )
        for name, layer in LAYERS.items()
    }
    return layout, regions


def _timed(stages: dict[str, float], name: str, function: Any, *args: Any) -> Any:
    started = time.monotonic()
    result = function(*args)
    stages[name] = round(time.monotonic() - started, 3)
    return result


def profile(args: argparse.Namespace) -> dict[str, Any]:
    """Time each stage of the two rules on a written fixture (module docstring)."""
    from klayout_tools.drc_enclosing_reduction import (
        enclosing_operands,
        reduction_pays,
    )

    stages: dict[str, float] = {}
    _layout, regions = _regions(args.gds, args.top)
    merged = {
        name: _timed(stages, f"merge {name}", regions[name].merged) for name in regions
    }
    record: dict[str, Any] = {
        "schema": "gf180-dense-routed-profile/1",
        "gds": args.gds,
        "top": args.top,
        "counts": {name: region.count() for name, region in merged.items()},
        "metal1_edges": sum(
            polygon.num_points() for polygon in merged["metal1"].each()
        ),
        "stages_s": stages,
        "rules": {},
    }
    for rule_id, cut_layer, threshold in ENCLOSURE_RULES:
        name = next(key for key, layer in LAYERS.items() if layer == cut_layer)
        conductor, cuts = merged["metal1"], merged[name]
        pairs = _timed(
            stages,
            f"{rule_id} plain facing-edge check",
            conductor.enclosing_check,
            cuts,
            threshold,
        )
        _timed(
            stages,
            f"{rule_id} containment subtraction",
            operator.sub,
            cuts,
            conductor,
        )
        pays = _timed(
            stages,
            f"{rule_id} reduction probe",
            reduction_pays,
            conductor,
            cuts,
            threshold,
        )
        reduced_pairs = 0
        if pays:
            near_conductor, near_cuts = _timed(
                stages,
                f"{rule_id} reduction operands",
                enclosing_operands,
                conductor,
                cuts,
                threshold,
            )
            reduced_pairs = _timed(
                stages,
                f"{rule_id} reduced facing-edge check",
                near_conductor.enclosing_check,
                near_cuts,
                threshold,
            ).count()
        record["rules"][rule_id] = {
            "threshold_dbu": threshold,
            "plain_edge_pairs": pairs.count(),
            "reduction_pays": pays,
            "reduced_edge_pairs": reduced_pairs,
            "plain_us_per_cut": round(
                stages[f"{rule_id} plain facing-edge check"]
                / max(cuts.count(), 1)
                * 1e6,
                2,
            ),
        }
    return record


_current_rule: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "dense_routed_current_rule", default=None
)


def install_variant(variant: str, log: Any) -> None:
    """Trace the two Metal1 rules to ``log``; for ``baseline`` they also get the
    plain primitive on the full operands. Nothing else changes."""
    import klayout_tools.drc as drc

    original_check = drc._run_check
    original_pairs = drc.two_layer_edge_pairs
    traced = {rule_id for rule_id, _, _ in ENCLOSURE_RULES}

    def run_check(region: Any, other_region: Any, rule: Any, dbu_scale: float) -> Any:
        token = _current_rule.set(rule.id)
        started = time.monotonic() if rule.id in traced else None
        if started is not None:
            log(f"dense-routed: start {rule.id}")
        try:
            return original_check(region, other_region, rule, dbu_scale)
        finally:
            if started is not None:
                elapsed = time.monotonic() - started
                log(f"dense-routed: end {rule.id} took {elapsed:.1f}s")
            _current_rule.reset(token)

    def edge_pairs(check: str, region: Any, other_region: Any, d: int) -> Any:
        plain = (
            variant == "baseline"
            and check == "enclosing"
            and _current_rule.get() in traced
        )
        if plain:
            rule_id = _current_rule.get()
            log(f"dense-routed: {rule_id} plain facing-edge primitive, full operands")
        return (
            region.enclosing_check(other_region, d)
            if plain
            else original_pairs(check, region, other_region, d)
        )

    drc._run_check = run_check
    drc.two_layer_edge_pairs = edge_pairs


class _Tee:
    """stderr that also appends to the trace log, line by line."""

    def __init__(self, log: Any) -> None:
        self._log = log
        self._stderr: Any = sys.__stderr__

    def write(self, text: str) -> int:
        self._stderr.write(text)
        self._log.write(text)
        self.flush()
        return len(text)

    def flush(self) -> None:
        self._stderr.flush()
        self._log.flush()


def run(args: argparse.Namespace) -> int:
    """Run ``klt drc`` in-process on a fixture under the chosen variant. Without
    ``--gds`` the fixture is generated first, into ``--output-dir``, and its
    record written beside the report."""
    from klayout_tools.cli import main as klt_main

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    gds, top = args.gds, args.top
    if not gds:
        gds = str(output_dir / "dense_routed.gds")
        generated = generate(argparse.Namespace(**{**vars(args), "output": gds}))
        generated["output"]["path"] = "dense_routed.gds"
        (output_dir / "fixture_record.json").write_text(
            json.dumps(generated, indent=2, sort_keys=True) + "\n"
        )
    report = str(output_dir / "drc_report.json")
    trace = output_dir / "drc_trace.log"
    with open(trace, "w", encoding="utf-8") as log:

        def traced(line: str) -> None:
            log.write(line + "\n")
            log.flush()

        import klayout_tools

        traced(f"dense-routed: variant {args.variant} gds {gds} top {top}")
        traced(f"dense-routed: klayout_tools {klayout_tools.__file__}")
        for name in ("RS_COMMIT", "RS_SRC_SHA256"):
            traced(f"dense-routed: {name} {os.environ.get(name, '')}")
        install_variant(args.variant, traced)
        real_stderr: Any = sys.__stderr__
        sys.stderr = _Tee(log)
        started = time.monotonic()
        try:
            code = klt_main(
                [
                    "drc",
                    gds,
                    "--deck",
                    args.deck,
                    "--top",
                    top,
                    "--format",
                    "json",
                    "-o",
                    report,
                    *(["--rules", args.rules] if args.rules else []),
                ]
            )
        finally:
            sys.stderr = real_stderr
            elapsed = time.monotonic() - started
            traced(f"dense-routed: klt drc exit {code} after {elapsed:.1f}s")
    return code


def _fixture_options(target: argparse.ArgumentParser) -> None:
    """The generator parameters ``generate`` and ``run`` both accept."""
    for flag, default, help_text in PARAMETERS:
        target.add_argument(f"--{flag}", type=int, default=default, help=help_text)
    target.add_argument(
        "--jog",
        type=int,
        default=0,
        help="y offset of the via segments (0: straight wire)",
    )
    target.add_argument("--seed", type=int, default=9785)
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
        "--copy-gap", type=int, default=50000, help="gap between copies, DBU"
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="verb", required=True)

    generate_command = commands.add_parser("generate", help="write the fixture")
    generate_command.add_argument("-o", "--output", default="dense_routed.gds")
    _fixture_options(generate_command)

    profile_command = commands.add_parser("profile", help="time the rule stages")
    profile_command.add_argument("--gds", required=True, help="the fixture stream")
    profile_command.add_argument("--top", default=TOP_CELL, help="top cell name")

    run_command = commands.add_parser("run", help="run the curated deck on a fixture")
    run_command.add_argument(
        "--gds", default="", help="an existing fixture; default: generate one"
    )
    run_command.add_argument("--top", default=TOP_CELL, help="top cell name")
    run_command.add_argument(
        "--variant", choices=("baseline", "optimized"), required=True
    )
    run_command.add_argument("--deck", default="gf180mcu")
    run_command.add_argument(
        "--output-dir", default="out", help="report, trace, record"
    )
    run_command.add_argument(
        "--rules", default="", help="tuning only: comma-separated rule selectors"
    )
    _fixture_options(run_command)
    return parser


def main(argv: list[str] | None = None) -> int:
    _ensure_klayout()
    args = _parser().parse_args(argv)
    if args.verb == "generate":
        record = generate(args)
    elif args.verb == "profile":
        record = profile(args)
    else:
        return run(args)
    print(json.dumps(record, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
