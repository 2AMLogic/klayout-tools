"""The ``klt fill --rules`` file: a layer map and fill rules for any process.

``klt fill --rules <file>`` replaces ``--pdk`` and the single-valued
``--spacing`` / ``--fill-size`` / ``--fill-gap`` / ``--target-density`` flags
with a JSON file that maps each drawing layer to its fill layer and carries
that layer's own values, so a process without a built-in table
(``fill.FILL_LAYERS``) can be filled without adding its data to this repo::

    {
      "layers": [
        {
          "layer": [10, 0], "fill_layer": [10, 4],
          "spacing_um": 0.05,
          "fill_size_um": [0.05, 0.30], "fill_gap_um": 0.05,
          "grid_um": [0.46, 0.35],
          "exclude_layers": [[90, 5]],
          "min_density": 0.05, "max_density": 0.70
        }
      ]
    }

Per entry (``docs/cli/fill.md`` is the reference):

- ``layer`` / ``fill_layer`` -- ``[layer, datatype]`` pairs. ``spacing_um``
  and ``fill_size_um`` are required; a size or a gap may be a number or an
  ``[x, y]`` pair, so the fill is a rectangle of width ``x`` and length
  ``y``. ``fill_gap_um`` defaults to ``spacing_um``.
- ``fill_size_um`` may instead list several rectangles, as
  ``[[0.20, 2.0], [0.10, 0.5]]``: they are tried in the order written, so
  list the largest first. Where a rectangle does not fit, the next one is
  used, keeping ``fill_gap_um`` from the fill already chosen. A flat
  ``[x, y]`` stays one rectangle.
- ``grid_um`` -- optional ``[x, y]`` alignment pitch: the rectangles then sit
  on lattice points ``i*x, j*y`` counted from the layout origin, so they line
  up with a regular gate or fin pattern. Without it the lattice starts at the
  free area's lower-left corner. A pitch must fit every listed rectangle
  plus its gap on that axis, as written and again after each is rounded to
  the layout's database unit (``fill_rules.py``).
- ``exclude_layers`` -- keep-out marker layers: this drawing layer's fill
  never enters their shapes (as gf180mcu's ``NDMY`` / ``PMNDMY`` do).
- ``min_density`` / ``max_density`` -- optional density targets per window,
  in ``(0, 1]``, with the minimum not above the maximum.
- ``enclosed_by`` -- optional groups the entry's fill must lie inside by a
  margin, so one layer's fill can follow where another's landed (below).

``fill_layer`` may instead name two layers, as a list of two pairs
(``[[10, 4], [10, 5]]``): the level's fill is then split over the two
destinations, which ``fill_rules.py`` assigns lattice column by lattice
column (``docs/cli/fill.md``).

Across entries, a drawing layer is named once, and each of an entry's fill
layers is that entry's alone: no other entry may name it as its ``fill_layer``,
``layer`` or keep-out layer, and one entry may not name the same fill layer
twice. ``enclosed_by`` is the one place an entry names another entry's fill
layer.

Each ``enclosed_by`` group names one fill layer of another entry (its
producer), drawn layers to add to that fill, and a ``margin_um``; of a
producer with two fill layers the group takes only the one it names. A
candidate of the entry is placed only where it lies inside every group's
merged union by the margin. A producer is filled before the entries that
name it, whatever the file order, and ``--layers`` must select it too::

    {
      "layers": [
        {"layer": [3, 0], "fill_layer": [3, 4], "spacing_um": 0.5,
         "fill_size_um": [0.3, 0.3], "fill_gap_um": 0.4,
         "enclosed_by": [{"fill_layer": [1, 4], "margin_um": 0.07}]},
        {"layer": [1, 0], "fill_layer": [1, 4], "spacing_um": 0.5,
         "fill_size_um": [1.1, 1.1], "fill_gap_um": 0.6}
      ]
    }

The via entry is filled after the metal one it names, although the file
lists it first. Every other key, a missing required one, or a value of the
wrong shape is refused. ``fill_rules.py`` applies the rules; this module
only reads them.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any

from ._jsonnum import is_int, is_number
from .fill import FillError, _finite_positive

#: Largest layer number and datatype a GDSII or OASIS stream carries.
MAX_LAYER = 65535

_REQUIRED = ("layer", "fill_layer", "spacing_um", "fill_size_um")
_OPTIONAL = (
    "fill_gap_um",
    "grid_um",
    "exclude_layers",
    "min_density",
    "max_density",
    "enclosed_by",
)
_GROUP_KEYS = ("fill_layer", "drawn_layers", "margin_um")


@dataclass(frozen=True)
class EnclosureGroup:
    """One ``enclosed_by`` group of an entry: the fill of its producer (what
    the input already holds on that layer and what the producer places in the
    same run) together with the group's drawn layers, which must enclose the
    entry's fill by ``margin_um``."""

    fill_layer: tuple[int, int]
    drawn_layers: tuple[tuple[int, int], ...]
    margin_um: float


@dataclass(frozen=True)
class FillRule:
    """One validated ``layers`` entry of a rules file."""

    layer: tuple[int, int]
    fill_layers: tuple[tuple[int, int], ...]
    spacing_um: float
    fill_sizes_um: tuple[tuple[float, float], ...]
    fill_gap_um: tuple[float, float]
    grid_um: tuple[float, float] | None
    exclude_layers: tuple[tuple[int, int], ...]
    min_density: float | None
    max_density: float | None
    enclosed_by: tuple[EnclosureGroup, ...] = ()

    @property
    def name(self) -> str:
        """``layer/datatype`` of the drawing layer, for report rows and errors."""
        return f"{self.layer[0]}/{self.layer[1]}"

    @property
    def fill_names(self) -> list[str]:
        """Each fill layer as ``layer/datatype``, in file order."""
        return [f"{layer}/{datatype}" for layer, datatype in self.fill_layers]

    @property
    def fill_size_um(self) -> tuple[float, float]:
        """The first listed rectangle, the one fill is tried with first."""
        return self.fill_sizes_um[0]

    def size_name(self, index: int) -> str:
        """How an error names the ``index``-th listed rectangle."""
        return _size_name(len(self.fill_sizes_um), index)


def load_fill_rules(path: str) -> list[FillRule]:
    """Read and validate the ``--rules`` file at ``path``.

    Raises :class:`~klayout_tools.fill.FillError` when the file is missing,
    unreadable, not valid JSON, or malformed or incomplete as a rules file.
    """
    if not os.path.exists(path):
        raise FillError(f"--rules file not found: {path}")
    if os.path.isdir(path):
        raise FillError(f"--rules is not a file: {path}")
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, UnicodeDecodeError) as exc:
        raise FillError(f"could not read --rules file '{path}': {exc}") from exc
    except (ValueError, RecursionError) as exc:
        raise FillError(f"--rules file '{path}' is not valid JSON: {exc}") from exc
    return parse_fill_rules(data)


def parse_fill_rules(data: Any) -> list[FillRule]:
    """Validate a decoded rules file into one :class:`FillRule` per entry,
    in file order."""
    if not isinstance(data, dict):
        raise FillError(f"--rules must decode to a JSON object, got {_kind(data)}")
    _refuse_unknown(data, "--rules", {"layers"})
    entries = data.get("layers")
    if not isinstance(entries, list) or not entries:
        raise FillError("--rules needs a non-empty 'layers' array")
    rules = [
        _parse_rule(entry, f"layers[{index}]") for index, entry in enumerate(entries)
    ]
    seen: set[tuple[int, int]] = set()
    for rule in rules:
        if rule.layer in seen:
            raise FillError(f"--rules names drawing layer {rule.name} twice")
        seen.add(rule.layer)
    _check_fill_layers(rules)
    _check_dependencies(rules)
    return rules


def _check_fill_layers(rules: list[FillRule]) -> None:
    """Apart from a group's ``fill_layer``, no entry names another entry's
    fill layer. Each entry is filled from the input layout alone, so it would
    not see the fill the other one adds: it could pass a maximum, or enter
    that fill. An ``enclosed_by`` group is the exception, since its producer
    runs first and the dependent sees the fill it placed."""
    writers: dict[tuple[int, int], int] = {}
    for index, rule in enumerate(rules):
        for fill_layer in rule.fill_layers:
            first = writers.setdefault(fill_layer, index)
            if first != index:
                layer, datatype = fill_layer
                raise FillError(
                    f"--rules names fill layer {layer}/{datatype} twice "
                    f"(layers[{first}] and layers[{index}])"
                )
    for index, rule in enumerate(rules):
        read = [("layer", rule.layer)]
        read += [(f"exclude_layers[{i}]", m) for i, m in enumerate(rule.exclude_layers)]
        for gi, group in enumerate(rule.enclosed_by):
            read += [
                (f"enclosed_by[{gi}].drawn_layers[{i}]", m)
                for i, m in enumerate(group.drawn_layers)
            ]
        for key, (layer, datatype) in read:
            writer = writers.get((layer, datatype), index)
            if writer != index:
                raise FillError(
                    f"--rules layers[{index}]: {key} {layer}/{datatype} is the "
                    f"fill_layer of layers[{writer}]"
                )


def _check_dependencies(rules: list[FillRule]) -> None:
    """Each ``enclosed_by`` group names the fill layer of another entry, and
    the entries' dependencies form no cycle, so every entry can be filled
    after the entries whose fill it must lie inside."""
    writers = {
        layer: index for index, rule in enumerate(rules) for layer in rule.fill_layers
    }
    for index, rule in enumerate(rules):
        for gi, group in enumerate(rule.enclosed_by):
            layer, datatype = group.fill_layer
            if writers.get(group.fill_layer) == index:
                raise FillError(
                    f"--rules layers[{index}]: enclosed_by[{gi}] fill_layer "
                    f"{layer}/{datatype} is this entry's own fill_layer"
                )
            if group.fill_layer not in writers:
                raise FillError(
                    f"--rules layers[{index}]: enclosed_by[{gi}] fill_layer "
                    f"{layer}/{datatype} is no entry's fill_layer"
                )
    fill_order(rules)


def fill_order(rules: list[FillRule]) -> list[FillRule]:
    """``rules`` in the order to fill them: at each step the first entry, in
    file order, whose ``enclosed_by`` producers are all placed. Raises
    :class:`~klayout_tools.fill.FillError` when a cycle leaves none."""
    order: list[FillRule] = []
    placed: set[tuple[int, int]] = set()
    pending = list(rules)
    while pending:
        ready = next(
            (
                i
                for i, rule in enumerate(pending)
                if all(g.fill_layer in placed for g in rule.enclosed_by)
            ),
            None,
        )
        if ready is None:
            names = ", ".join(rule.name for rule in pending)
            raise FillError(f"--rules: enclosed_by forms a cycle among {names}")
        rule = pending.pop(ready)
        order.append(rule)
        placed.update(rule.fill_layers)
    return order


def _kind(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "a boolean"
    if isinstance(value, (int, float)):
        return "a number"
    if isinstance(value, str):
        return "a string"
    return "an array" if isinstance(value, list) else "an object"


def _refuse_unknown(entry: dict[str, Any], label: str, allowed: set[str]) -> None:
    unknown = sorted(set(entry) - allowed)
    if unknown:
        raise FillError(f"{label}: unknown key(s) {', '.join(unknown)}")


def _parse_rule(entry: Any, where: str) -> FillRule:
    if not isinstance(entry, dict):
        raise FillError(f"--rules {where} must be a JSON object, got {entry!r}")
    _refuse_unknown(entry, f"--rules {where}", set(_REQUIRED) | set(_OPTIONAL))
    missing = [key for key in _REQUIRED if key not in entry]
    if missing:
        raise FillError(f"--rules {where}: missing {', '.join(missing)}")
    sizes = _sizes(entry["fill_size_um"], where)
    gap = _pair(
        entry.get("fill_gap_um", entry["spacing_um"]), where, "fill_gap_um", True
    )
    grid = entry.get("grid_um")
    if grid is not None:
        grid = _pair(grid, where, "grid_um", False)
        _check_grid(grid, sizes, gap, where)
    low = _limit(entry.get("min_density"), where, "min_density")
    high = _limit(entry.get("max_density"), where, "max_density")
    if low is not None and high is not None and low > high:
        raise FillError(
            f"--rules {where}: min_density {low} is above max_density {high}"
        )
    return FillRule(
        layer=_layer(entry["layer"], where, "layer"),
        fill_layers=_fill_layers(entry["fill_layer"], where),
        spacing_um=_number(entry["spacing_um"], where, "spacing_um", True),
        fill_sizes_um=sizes,
        fill_gap_um=gap,
        grid_um=grid,
        exclude_layers=_layers(entry.get("exclude_layers", []), where),
        min_density=low,
        max_density=high,
        enclosed_by=_enclosures(entry.get("enclosed_by", []), where),
    )


def _number(value: Any, where: str, name: str, allow_zero: bool) -> float:
    return _finite_positive(value, f"--rules {where}: {name}", allow_zero=allow_zero)


def _pair(value: Any, where: str, name: str, allow_zero: bool) -> tuple[float, float]:
    """A number, which both axes take, or an ``[x, y]`` pair."""
    if isinstance(value, list) and len(value) == 2:
        return (
            _number(value[0], where, f"{name}[0]", allow_zero),
            _number(value[1], where, f"{name}[1]", allow_zero),
        )
    return (_number(value, where, name, allow_zero),) * 2


def _size_name(count: int, index: int) -> str:
    """``fill_size_um`` when one rectangle is listed, else ``fill_size_um[i]``."""
    return "fill_size_um" if count == 1 else f"fill_size_um[{index}]"


def _sizes(value: Any, where: str) -> tuple[tuple[float, float], ...]:
    """``fill_size_um``: one rectangle (a number or an ``[x, y]`` pair) or an
    ordered array of ``[x, y]`` pairs, largest first. An array of arrays is
    the list form; a flat ``[x, y]`` is one rectangle, as before."""
    if isinstance(value, list) and value and all(isinstance(v, list) for v in value):
        return tuple(
            _pair(v, where, _size_name(len(value), index), False)
            for index, v in enumerate(value)
        )
    return (_pair(value, where, _size_name(1, 0), False),)


def _layer(value: Any, where: str, name: str) -> tuple[int, int]:
    ok = isinstance(value, list) and len(value) == 2
    if ok and all(is_int(v) and 0 <= v <= MAX_LAYER for v in value):
        return value[0], value[1]
    raise FillError(
        f"--rules {where}: {name} must be a [layer, datatype] pair of "
        f"integers in 0..{MAX_LAYER}, got {value!r}"
    )


def _fill_layers(value: Any, where: str) -> tuple[tuple[int, int], ...]:
    """``fill_layer``: one ``[layer, datatype]`` pair, or a list of exactly
    two, the level's two fill destinations."""
    if isinstance(value, list) and value and all(isinstance(v, list) for v in value):
        if len(value) != 2:
            raise FillError(
                f"--rules {where}: fill_layer must be a [layer, datatype] pair or "
                f"a list of two pairs, got {value!r}"
            )
        fill_layers = tuple(
            _layer(pair, where, f"fill_layer[{i}]") for i, pair in enumerate(value)
        )
        if fill_layers[0] == fill_layers[1]:
            layer, datatype = fill_layers[0]
            raise FillError(
                f"--rules {where}: fill_layer names {layer}/{datatype} twice"
            )
        return fill_layers
    return (_layer(value, where, "fill_layer"),)


def _layers(
    value: Any, where: str, name: str = "exclude_layers"
) -> tuple[tuple[int, int], ...]:
    """``exclude_layers`` and a group's ``drawn_layers``: an array of
    ``[layer, datatype]`` pairs."""
    if not isinstance(value, list):
        raise FillError(
            f"--rules {where}: {name} must be an array of "
            f"[layer, datatype] pairs, got {value!r}"
        )
    return tuple(
        _layer(marker, where, f"{name}[{index}]") for index, marker in enumerate(value)
    )


def _enclosures(value: Any, where: str) -> tuple[EnclosureGroup, ...]:
    """``enclosed_by``: an array of groups, each a JSON object naming another
    entry's fill layer and the margin to keep inside it."""
    if not isinstance(value, list):
        raise FillError(
            f"--rules {where}: enclosed_by must be an array of groups, got {value!r}"
        )
    return tuple(_group(group, where, index) for index, group in enumerate(value))


def _group(value: Any, where: str, index: int) -> EnclosureGroup:
    label = f"--rules {where}: enclosed_by[{index}]"
    if not isinstance(value, dict):
        raise FillError(f"{label} must be a JSON object, got {value!r}")
    _refuse_unknown(value, label, set(_GROUP_KEYS))
    missing = [key for key in ("fill_layer", "margin_um") if key not in value]
    if missing:
        raise FillError(f"{label}: missing {', '.join(missing)}")
    return EnclosureGroup(
        fill_layer=_layer(
            value["fill_layer"], where, f"enclosed_by[{index}].fill_layer"
        ),
        drawn_layers=_layers(
            value.get("drawn_layers", []), where, f"enclosed_by[{index}].drawn_layers"
        ),
        margin_um=_number(
            value["margin_um"],
            where,
            f"enclosed_by[{index}].margin_um",
            allow_zero=True,
        ),
    )


def _limit(value: Any, where: str, name: str) -> float | None:
    if value is None:
        return None
    if not is_number(value) or not 0 < value <= 1:
        raise FillError(f"--rules {where}: {name} must be in (0, 1], got {value!r}")
    return float(value)


def _check_grid(
    grid: tuple[float, float],
    sizes: tuple[tuple[float, float], ...],
    gap: tuple[float, float],
    where: str,
) -> None:
    """Each axis of the alignment pitch fits every listed rectangle plus its
    gap."""
    for index, size in enumerate(sizes):
        name = _size_name(len(sizes), index)
        for axis in (0, 1):
            needed = size[axis] + gap[axis]
            if grid[axis] < needed - 1e-9:
                raise FillError(
                    f"--rules {where}: grid_um[{axis}] {grid[axis]} is below "
                    f"{name}[{axis}] + fill_gap_um[{axis}] ({needed})"
                )
