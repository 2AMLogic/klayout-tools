"""The companion pad cell of a split bond pad (issue #12385).

Some libraries (IHP ``sg13g2_io``, ``sg13cmos5l_io``) keep the bondable pad out
of the I/O cell: the cell ends in a narrow terminal on its outer edge and a
separate pad cell abuts it. A ``bond_landing`` with a ``companion`` block
describes that pair. The LEF rule then selects the cell's **edge access**, and
:func:`check_companion` reads the companion's stream, places it against that
access -- its opening centred on the access in x and ``outset_um`` out from the
cell's outer edge (LEF y = 0) -- and verifies the opening and the conductor
under it.

Everything added to the cell report is in the I/O cell's LEF frame, so
``bond_landing_um``/``bond_center_um`` mean the same for an integrated and a
split pad. ``docs/cli/chip.md`` ("Split bond pads") is the user-facing rule.

A leaf of the ``klt chip`` verb group: it imports the shared layout helpers and
the description vocabulary, and ``klayout.db`` lazily.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

from ._layout import load_layout, region
from .io_library_description import IoLibraryError, finding

#: The least fraction of each side of the opening's bounding box that the
#: largest centred rectangle inside it covers: a rectangle covers all of it, a
#: regular octagon or a circle 1/sqrt(2); an L, a cross of thin arms or a ring
#: falls short and is no pad opening.
_MIN_COVERED = 0.70


@dataclass
class Companions:
    """The companion streams one load reads, resolved against ``base_dir``."""

    base_dir: str
    library_gds: str
    #: companion cell name -> the file it comes from.
    paths: dict[str, str] = field(default_factory=dict)
    _layouts: dict[str, Any] = field(default_factory=dict)

    def cell(self, companion: dict[str, Any], library: Any) -> tuple[Any, Any]:
        """``(layout, cell or None)`` of a ``companion`` block; ``library`` is
        the loaded library stream."""
        declared, name = companion["gds_path"], companion["cell"]
        path = os.path.join(self.base_dir, declared)
        if not os.path.isfile(path):
            raise IoLibraryError(
                f"I/O library bond_landing.companion gds_path: file not found: "
                f"{declared}"
            )
        own = os.path.samefile(path, self.library_gds)
        if not own and library.cell(name) is not None:
            raise IoLibraryError(
                f"companion cell '{name}' of {os.path.basename(path)} has the name "
                "of a different cell of the library stream"
            )
        previous = self.paths.setdefault(name, path)
        if not os.path.samefile(previous, path):
            raise IoLibraryError(
                f"companion cell '{name}' is named in both "
                f"{os.path.basename(previous)} and {os.path.basename(path)}"
            )
        if own:
            return library, library.cell(name)
        if path not in self._layouts:
            self._layouts[path] = load_layout(path, IoLibraryError)
        return self._layouts[path], self._layouts[path].cell(name)

    def files(self) -> list[str]:
        """The companion files that are not the library stream itself."""
        return sorted(
            {
                path
                for path in self.paths.values()
                if not os.path.samefile(path, self.library_gds)
            }
        )


def contact_width(pad_metal: Any, terminal: Any) -> int:
    """The widest stretch along x, in database units, over which ``pad_metal``
    overlaps or abuts ``terminal`` (both ``klayout.db.Region``)."""
    contact = (pad_metal.sized(1) & terminal).merged()
    return max((part.bbox().width() for part in contact.each()), default=0)


def _inscribed(opening: Any) -> Any:
    """The largest box centred on and proportioned like ``opening``'s bounding
    box that lies inside it, or ``None``."""
    import klayout.db as kdb

    box = opening.bbox()
    x, y = (box.left + box.right) // 2, (box.bottom + box.top) // 2

    def fit(scale: float) -> Any:
        w, h = int(box.width() // 2 * scale), int(box.height() // 2 * scale)
        candidate = kdb.Box(x - w, y - h, x + w, y + h)
        if w and h and (kdb.Region(candidate) - opening).is_empty():
            return candidate
        return None

    best = fit(1.0)
    if best is not None:
        return best
    low, high = 0.0, 1.0
    for _ in range(32):
        middle = (low + high) / 2
        found = fit(middle)
        if found is None:
            high = middle
        else:
            low, best = middle, found
    return best


def _opening(
    layout: Any, cell: Any, companion: dict[str, Any]
) -> tuple[tuple[Any, Any] | None, tuple[str, str] | None]:
    """``((opening region, inscribed box), None)`` of a companion whose opening
    is large enough, else ``(None, (code, why))``."""
    layer = tuple(companion["opening_layer"])
    where = f"{layer[0]}/{layer[1]}"
    opening = region(layout, cell, layer).merged()
    if opening.count() != 1:
        return None, (
            "chip.bond_opening_missing",
            f"has {opening.count()} openings on {where}, expected exactly 1",
        )
    box = opening.bbox()
    width, height = (round(v * layout.dbu, 6) for v in (box.width(), box.height()))
    needed = companion["min_opening_um"]
    inner = _inscribed(opening)
    if (
        min(width, height) < needed
        or inner is None
        or inner.width() < _MIN_COVERED * box.width()
        or inner.height() < _MIN_COVERED * box.height()
    ):
        return None, (
            "chip.bond_opening_undersized",
            f"opening on {where} ({width:g} x {height:g} um bounding box) is not "
            f"a pad opening of at least {needed:g} um a side",
        )
    return (opening, inner), None


def _conductor_extent(layout: Any, cell: Any, model: Any) -> Any:
    """The bounding box of every conductor and via shape of ``cell``."""
    import klayout.db as kdb

    extent = kdb.Box()
    for entry in (*model.conductors, *model.vias):
        extent += region(layout, cell, entry.drawing).bbox()
    return extent


def _to_grid(values: list[float], dbu: float) -> list[float] | None:
    """``values`` rounded, or ``None`` when one is off the database grid."""
    if any(abs(v / dbu - round(v / dbu)) > 1e-6 for v in values):
        return None
    return [round(v, 6) for v in values]


class _Placed:
    """One companion standing against one cell's edge access: its opening at
    ``position`` (the companion's origin, um in the I/O cell frame)."""

    def __init__(self, layout: Any, access_um: list[float], position: list[float]):
        self.dbu = layout.dbu
        self.access = access_um
        self.position = position

    def cell_um(self, box: Any) -> list[float]:
        """A companion-frame box (database units) in the I/O cell's frame."""
        px, py = self.position
        return [
            round(box.left * self.dbu + px, 6),
            round(box.bottom * self.dbu + py, 6),
            round(box.right * self.dbu + px, 6),
            round(box.top * self.dbu + py, 6),
        ]

    def local_access(self) -> Any:
        """The edge access as a region in the companion's frame."""
        import klayout.db as kdb

        px, py = self.position
        x0, y0, x1, y1 = self.access
        box = kdb.DBox(x0 - px, y0 - py, x1 - px, y1 - py)
        return kdb.Region(box.to_itype(self.dbu))


def _placement_problems(
    placed: _Placed, rule: dict[str, Any], opening: Any, extent: Any
) -> list[tuple[str, str]]:
    """The companion's geometry relative to the I/O cell's footprint."""
    problems = []
    top = placed.cell_um(opening.bbox())[3]
    if top > 0:
        problems.append(f"its opening reaches y = {top:g} um, inside the cell")
    reach, limit = placed.cell_um(extent)[3], placed.access[3]
    if reach > limit:
        problems.append(
            f"its metal reaches y = {reach:g} um into the cell, past the edge "
            f"access (y = {limit:g} um) of rule {rule['layer']}"
        )
    return [("chip.bond_pad_misplaced", why) for why in problems]


def _seam_problems(
    placed: _Placed,
    rule: dict[str, Any],
    layout: Any,
    cell: Any,
    model: Any,
    opening: Any,
) -> list[tuple[str, str]]:
    """The conductor on the landing layer: it covers the opening and reaches
    the edge access over at least ``min_side_um``."""
    layer = rule["layer"]
    conductor = model.by_name().get(layer)
    if conductor is None:
        why = f"cannot be verified, {layer} is not a PDK conductor"
        return [("chip.bond_seam_open", why)]
    metal = region(layout, cell, conductor.drawing).merged()
    if not (opening - metal).is_empty():
        why = f"its {layer} conductor does not cover the opening"
        return [("chip.bond_seam_open", why)]
    needed = rule["min_side_um"]
    width = contact_width(metal.interacting(opening), placed.local_access())
    if width < round(needed / placed.dbu):
        why = (
            f"the {layer} conductor under its opening does not overlap or abut "
            f"the cell's edge access over {needed:g} um"
        )
        return [("chip.bond_seam_open", why)]
    return []


def _fit(
    ctx: Any, rule: dict[str, Any], access: list[float]
) -> tuple[dict[str, Any] | None, list[tuple[str, str]]]:
    """``(report fields, problems)`` of ``rule``'s companion against one cell's
    edge ``access``."""
    companion = rule["companion"]
    layout, cell = ctx.companions.cell(companion, ctx.layout)
    if cell is None:
        why = f"is not a cell of {os.path.basename(companion['gds_path'])}"
        return None, [("chip.cell_gds_missing", why)]
    found, problem = _opening(layout, cell, companion)
    if problem is not None:
        return None, [problem]
    assert found is not None
    opening, inner = found
    box = opening.bbox()
    centre = [(access[0] + access[2]) / 2, -companion["outset_um"]]
    position = _to_grid(
        [
            centre[0] - (box.left + box.right) / 2 * layout.dbu,
            centre[1] - (box.bottom + box.top) / 2 * layout.dbu,
        ],
        ctx.layout.dbu,
    )
    if position is None or _to_grid(centre, ctx.layout.dbu) is None:
        why = "its opening cannot be centred on the access on the database grid"
        return None, [("chip.bond_pad_misplaced", why)]
    placed = _Placed(layout, access, position)
    extent = _conductor_extent(layout, cell, ctx.model)
    problems = _seam_problems(placed, rule, layout, cell, ctx.model, opening)
    if not extent.empty():
        problems += _placement_problems(placed, rule, opening, extent)
    if problems:
        return None, problems
    return {
        "bond_landing_um": placed.cell_um(inner),
        "bond_center_um": [round(v, 6) for v in centre],
        "bond_companion": {
            "cell": companion["cell"],
            "position_um": position,
            "opening_um": placed.cell_um(box),
            "extent_um": placed.cell_um(extent),
            "min_contact_um": rule["min_side_um"],
        },
    }, []


def check_companion(ctx: Any, rule: dict[str, Any], report: dict[str, Any]) -> None:
    """For a split pad whose edge access was found, add the companion's landing
    to the cell ``report``, or a finding per thing wrong with it. ``ctx`` is the
    loader's :class:`~klayout_tools.io_library_cells.LoadContext`."""
    if "companion" not in rule or "edge_access_um" not in report:
        return
    assert ctx.model is not None  # built for every description with a companion
    fields, problems = _fit(ctx, rule, report["edge_access_um"])
    name, pad_cell = report["name"], rule["companion"]["cell"]
    for code, why in problems:
        ctx.findings.append(
            finding(
                code,
                f"cell '{name}': its companion pad cell '{pad_cell}' {why}",
                ("cell", name),
                ("cell", pad_cell),
            )
        )
    if fields is not None:
        report.update(fields)


__all__ = ["Companions", "check_companion", "contact_width"]
