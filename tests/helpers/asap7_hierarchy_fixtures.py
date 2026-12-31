"""Hierarchical ASAP7 DRC layouts and a flat/hierarchical marker comparison
(issue #12088).

The layouts are generated, so the fixtures are reproducible from this file.
:func:`compare_modes` runs the packaged deck in both execution modes and
dumps every rule's markers **flattened to top-cell coordinates**, so a marker
reported once in a child cell is compared at every placement.
"""

from __future__ import annotations

import random
import re
import subprocess
from pathlib import Path

import klayout.db as kdb

from klayout_tools.decks.asap7_rules import DECK_PATH
from klayout_tools.drc_klayout_progress import strip_progress

from . import asap7_drc_fixtures as fx

_M1 = fx.LAYERS["M1"]

#: All eight orthogonal orientations, as ``(rotation / 90, mirrored)``.
ORIENTATIONS = [(r, m) for m in (False, True) for r in range(4)]


def _new_layout() -> tuple[kdb.Layout, kdb.Cell]:
    layout = kdb.Layout()
    layout.dbu = fx.DBU_UM
    return layout, layout.create_cell("TOP")


def _m1_cell(layout: kdb.Layout, name: str, *boxes: tuple[int, ...]) -> kdb.Cell:
    cell = layout.create_cell(name)
    for box in boxes:
        cell.shapes(layout.layer(_M1, 0)).insert(kdb.Box(*box))
    return cell


def write_repeated(path: Path) -> None:
    """Repeated, rotated, mirrored and arrayed instances, in database units.

    ``BAD`` holds a narrow M1 wire (a violation inside a repeated cell);
    ``PAIR`` is legal alone and violates M1 spacing only between instances.
    """
    layout, top = _new_layout()
    bad = _m1_cell(layout, "BAD", (0, 0, 40, 400))
    pair = _m1_cell(layout, "PAIR", (0, 0, 400, 72))
    for i, (rot, mirror) in enumerate([*ORIENTATIONS, (0, False), (2, False)]):
        top.insert(
            kdb.CellInstArray(bad.cell_index(), kdb.Trans(rot, mirror, i * 2000, -4000))
        )
    for rot, mirror, x, y in (
        (0, False, 0, 0),
        (0, False, 440, 0),
        (2, False, 0, 2000),
        (2, True, 440, 2000),
        (1, False, 4000, 0),
        (1, False, 4000, 440),
    ):
        top.insert(kdb.CellInstArray(pair.cell_index(), kdb.Trans(rot, mirror, x, y)))
    top.insert(
        kdb.CellInstArray(
            pair.cell_index(),
            kdb.Trans(0, False, 8000, 0),
            kdb.Vector(440, 0),
            kdb.Vector(0, 800),
            4,
            3,
        )
    )
    layout.write(str(path))


def write_magnified(path: Path) -> None:
    """Two M1 tips 11 dbu apart, placed at 11x: a 30.25 nm gap under
    M1.S.4's 31 nm, which deep mode measures in the child and misses."""
    layout, top = _new_layout()
    pair = _m1_cell(layout, "PAIR", (0, 0, 7, 40), (0, 51, 7, 91))
    top.insert(
        kdb.CellInstArray(pair.cell_index(), kdb.ICplxTrans(11.0, 0, False, 0, 0))
    )
    top.insert(kdb.CellInstArray(pair.cell_index(), kdb.Trans(0, False, 4000, 0)))
    layout.write(str(path))


def write_angled(path: Path) -> None:
    """Two M1 tips exactly 27 nm apart (legal), placed at 45 degrees: rounding
    onto the grid brings them under M1.S.3, which deep mode misses."""
    layout, top = _new_layout()
    pair = _m1_cell(layout, "PAIR", (0, 0, 101, 400), (0, 508, 101, 908))
    top.insert(
        kdb.CellInstArray(pair.cell_index(), kdb.ICplxTrans(1.0, 45, False, 0, 0))
    )
    top.insert(kdb.CellInstArray(pair.cell_index(), kdb.Trans(0, False, 4000, 0)))
    layout.write(str(path))


def write_case_hierarchy(path: Path, cases: list[fx.Case], seed: int = 1) -> None:
    """Put deck fixture cases into a hierarchy, three ways per case:

    - the whole case as a cell, placed in four orientations;
    - the whole case flat in ``TOP`` geometry, but with every shape in its own
      rotated or mirrored cell (rules then span cells);
    - two copies of the case cell side by side with a small gap or overlap
      (rules then span instances).
    """
    rng = random.Random(seed)
    layout, top = _new_layout()
    step = int(fx.SLOT_NM / fx.D)
    for row, case in enumerate(cases):
        y = row * step
        cell = layout.create_cell(f"C{row}")
        for shape in case.shapes:
            fx._insert(layout, cell, shape, 0.0, 1.0)
        for column, (rot, mirror) in enumerate(rng.sample(ORIENTATIONS, 4)):
            top.insert(
                kdb.CellInstArray(
                    cell.cell_index(), kdb.Trans(rot, mirror, column * step, y)
                )
            )
        for index, shape in enumerate(case.shapes):
            leaf = layout.create_cell(f"S{row}_{index}")
            fx._insert(layout, leaf, shape, 0.0, 1.0)
            rot, mirror = rng.choice(ORIENTATIONS)
            turn = kdb.Trans(rot, mirror, 0, 0)
            leaf.transform(turn.inverted())
            place = kdb.Trans(kdb.Vector(5 * step, y))
            top.insert(kdb.CellInstArray(leaf.cell_index(), place * turn))
        bbox = cell.bbox()
        x = 7 * step
        for _ in range(2):
            rot, mirror = rng.choice(ORIENTATIONS)
            turned = kdb.Trans(rot, mirror, 0, 0) * bbox
            trans = kdb.Trans(rot, mirror, x - turned.left, y - turned.bottom)
            top.insert(kdb.CellInstArray(cell.cell_index(), trans))
            x += turned.width() + rng.choice([-80, -36, 0, 40, 72, 100])
    layout.write(str(path))


# --------------------------------------------------------------------------
# Running the deck in both modes
# --------------------------------------------------------------------------

#: Inserted after the deck's ``report(...)`` line: record every ``output()``
#: layer's geometry, flattened.
_DUMP = """
input(1, 0).class.class_eval do
  alias_method :klt_output, :output
  def output(*args)
    File.open($dump, "a") do |f|
      self.data.each { |x| f.puts "#{args[0]}\\t#{x}" }
    end
    klt_output(*args)
  end
end
"""

_POINT_RE = re.compile(r"(-?\d+),(-?\d+)")


def _region(marker: str) -> kdb.Region:
    """A dumped marker as geometry: a polygon as itself, an edge or edge pair
    as its bounding box grown by one database unit."""
    body = marker.split(" props=")[0]
    if body.count("(") == 2 or body.count(";") == 1:  # edge pair, edge
        points = [kdb.Point(int(x), int(y)) for x, y in _POINT_RE.findall(body)]
        box = kdb.Box()
        for point in points:
            box += point
        return kdb.Region(box.enlarged(1, 1))
    contours = [
        [kdb.Point(int(x), int(y)) for x, y in _POINT_RE.findall(part)]
        for part in body.split("/")
    ]
    polygon = kdb.Polygon(contours[0])
    for hole in contours[1:]:
        polygon.insert_hole(hole)
    return kdb.Region(polygon)


def run_markers(
    gds: Path, work: Path, mode: str, deck: Path = DECK_PATH
) -> tuple[dict[str, list[kdb.Region]], str]:
    """``({rule: [marker geometry, ...]}, deck stdout)`` for one run, the
    stdout without the deck's progress lines."""
    lines = deck.read_text(encoding="utf-8").split("\n")
    at = next(i for i, line in enumerate(lines) if line.startswith("report("))
    lines.insert(at + 1, _DUMP)
    script = work / f"{mode}.drc"
    script.write_text("\n".join(lines), encoding="utf-8")
    dump = work / f"{mode}.dump"
    dump.write_text("")
    args = [f"input={gds}", f"report={work / mode}.lyrdb", f"dump={dump}"]
    args.append(f"execution_mode={mode}")
    command = ["klayout", "-b", "-r", str(script)]
    for arg in args:
        command += ["-rd", arg]
    done = subprocess.run(command, capture_output=True, text=True, timeout=600)
    assert done.returncode == 0 and "ERROR" not in done.stdout + done.stderr, (
        done.stdout + done.stderr
    )[-4000:]
    markers: dict[str, set[str]] = {}
    for line in dump.read_text().splitlines():
        rule, body = line.split("\t")
        markers.setdefault(rule, set()).add(body)
    return {
        rule: [_region(body) for body in sorted(bodies)]
        for rule, bodies in markers.items()
    }, strip_progress(done.stdout)


def _union(regions: list[kdb.Region]) -> kdb.Region:
    out = kdb.Region()
    for region in regions:
        out += region
    return out


def compare_modes(
    gds: Path, work: Path
) -> tuple[dict[str, list[kdb.Region]], list[str], list[str], str]:
    """Run both modes. Returns the flat markers, the rules where a flat marker
    (or part of one, beyond 2 dbu) is **absent** from the hierarchical run,
    the rules where a hierarchical marker touches no flat one, and the
    hierarchical run's stdout."""
    flat, _ = run_markers(gds, work, "flat")
    hier, stdout = run_markers(gds, work, "hierarchical")
    missing: list[str] = []
    spurious: list[str] = []
    for rule in sorted(set(flat) | set(hier)):
        flat_all = _union(flat.get(rule, []))
        hier_all = _union(hier.get(rule, []))
        if not (flat_all - hier_all.sized(2)).is_empty() or any(
            marker.interacting(hier_all).is_empty() for marker in flat.get(rule, [])
        ):
            missing.append(rule)
        if any(
            marker.interacting(flat_all).is_empty() for marker in hier.get(rule, [])
        ):
            spurious.append(rule)
    return flat, missing, spurious, stdout
