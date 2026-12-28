"""The ``klt fill --rules`` file: a layer map and fill rules for any process.

``--rules <file>`` reads JSON layer maps and per-layer fill settings in place
of ``--pdk`` and the command-line fill settings::

    {
      "layers": [
        {
          "layer": [10, 0], "fill_layer": [10, 4],
          "spacing_um": 0.05,
          "fill_size_um": [0.05, 0.30], "fill_gap_um": 0.05,
          "grid_um": [0.46, 0.35],
          "exclude_layers": [[90, 5], {"layer": [95, 5], "spacing_um": 0.5}],
          "spacing_to": {"20/0": 0.30},
          "min_density": 0.05, "max_density": 0.70
        }
      ]
    }

Per entry (``docs/cli/fill.md`` is the reference):

- ``layer`` / ``fill_layer`` are layer pairs. ``fill_layer`` may give two
  pairs to split fill by lattice column.
- ``spacing_um`` and ``fill_size_um`` are required. Size and gap accept
  scalars or ``[x, y]`` pairs. ``fill_gap_um`` defaults to ``spacing_um``.
- ``grid_um`` sets an origin-aligned ``[x, y]`` pitch at least as large as
  the rectangle plus its gap on each axis, including after DBU rounding.
- ``exclude_layers`` gives marker pairs, or objects with ``layer`` and
  ``spacing_um`` to keep fill farther away.
- ``spacing_to`` gives distances to neighbouring drawing layers by ``"l/d"``.
- ``min_density`` / ``max_density`` set per-window limits in ``(0, 1]``.
- ``min_window_um`` / ``min_step_um`` and ``max_window_um`` / ``max_step_um``
  give a limit its own window and step.
- ``exempt_layers`` names markers whose windows are held to no limit.
- ``sum_min_density`` is a minimum on the summed density of named layers and
  the entry's own.
- ``enclosed_by`` gives groups the entry's fill must lie inside by a margin.

Across entries, a drawing layer is named once, and each of an entry's fill
layers has one owner. Other entries can reference it through an ``enclosed_by``
group's ``fill_layer`` or as a ``spacing_to`` neighbour when the owner draws
on that same layer.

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

The via entry is filled after the metal one it names. ``fill_rules.py``
applies the rules.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any

from .fill import FillError
from .fill_rules_order import check_dependencies
from .fill_rules_order import fill_order as fill_order
from .fill_rules_values import (
    _fill_layers,
    _keep_outs,
    _kind,
    _layer,
    _layers,
    _limit,
    _number,
    _optional_number,
    _pair,
    _refuse_unknown,
    _spacing_to,
)

_REQUIRED = ("layer", "fill_layer", "spacing_um", "fill_size_um")
_OPTIONAL = (
    "fill_gap_um",
    "grid_um",
    "exclude_layers",
    "spacing_to",
    "min_density",
    "max_density",
    "enclosed_by",
    "min_window_um",
    "min_step_um",
    "max_window_um",
    "max_step_um",
    "exempt_layers",
    "sum_min_density",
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
class SummedMinimum:
    """An entry's ``sum_min_density``: the layers whose density adds to the
    entry's own, and the minimum the sum must reach in each minimum window."""

    layers: tuple[tuple[int, int], ...]
    min_density: float


@dataclass(frozen=True)
class FillRule:
    """One validated ``layers`` entry of a rules file. ``exclude_spacing_um``
    is per ``exclude_layers`` marker, in order; ``spacing_to`` is per
    neighbouring drawing layer, in file order."""

    layer: tuple[int, int]
    fill_layers: tuple[tuple[int, int], ...]
    spacing_um: float
    fill_size_um: tuple[float, float]
    fill_gap_um: tuple[float, float]
    grid_um: tuple[float, float] | None
    exclude_layers: tuple[tuple[int, int], ...]
    exclude_spacing_um: tuple[float, ...]
    spacing_to: dict[tuple[int, int], float]
    min_density: float | None
    max_density: float | None
    min_window_um: float | None
    min_step_um: float | None
    max_window_um: float | None
    max_step_um: float | None
    exempt_layers: tuple[tuple[int, int], ...]
    sum_min: SummedMinimum | None
    enclosed_by: tuple[EnclosureGroup, ...] = ()

    @property
    def name(self) -> str:
        """``layer/datatype`` of the drawing layer, for report rows and errors."""
        return f"{self.layer[0]}/{self.layer[1]}"

    @property
    def fill_names(self) -> list[str]:
        """Each fill layer as ``layer/datatype``, in file order."""
        return [f"{layer}/{datatype}" for layer, datatype in self.fill_layers]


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
    check_dependencies(rules)
    return rules


def _layers_read(rule: FillRule) -> list[tuple[str, tuple[int, int]]]:
    """Each layer ``rule`` reads geometry from that may not be another entry's
    fill layer, with the key naming it. ``spacing_to`` has its own rule."""
    read = [("layer", rule.layer)]
    read += [(f"exclude_layers[{i}]", m) for i, m in enumerate(rule.exclude_layers)]
    read += [(f"exempt_layers[{i}]", m) for i, m in enumerate(rule.exempt_layers)]
    if rule.sum_min is not None:
        read += [
            (f"sum_min_density.layers[{i}]", m)
            for i, m in enumerate(rule.sum_min.layers)
        ]
    for gi, group in enumerate(rule.enclosed_by):
        read += [
            (f"enclosed_by[{gi}].drawn_layers[{i}]", m)
            for i, m in enumerate(group.drawn_layers)
        ]
    return read


def _check_fill_layers(rules: list[FillRule]) -> None:
    """Keep fill destinations exclusive. Enclosure names a producer's fill
    destination, and neighbour spacing names the producer by its drawing
    layer even when it also fills there. A summed minimum names drawing
    layers, whose rules identify their fill destinations.
    """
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
        for key, (layer, datatype) in _layers_read(rule):
            writer = writers.get((layer, datatype), index)
            if writer != index:
                raise FillError(
                    f"--rules layers[{index}]: {key} {layer}/{datatype} is the "
                    f"fill_layer of layers[{writer}]"
                )
        for lay in rule.spacing_to:
            writer = writers.get(lay, index)
            if writer != index and rules[writer].layer != lay:
                layer, datatype = lay
                raise FillError(
                    f"--rules layers[{index}]: spacing_to['{layer}/{datatype}'] "
                    f"{layer}/{datatype} is the fill_layer of layers[{writer}]"
                )


def _parse_rule(entry: Any, where: str) -> FillRule:
    if not isinstance(entry, dict):
        raise FillError(f"--rules {where} must be a JSON object, got {entry!r}")
    _refuse_unknown(entry, f"--rules {where}", set(_REQUIRED) | set(_OPTIONAL))
    missing = [key for key in _REQUIRED if key not in entry]
    if missing:
        raise FillError(f"--rules {where}: missing {', '.join(missing)}")
    size = _pair(entry["fill_size_um"], where, "fill_size_um", False)
    gap = _pair(
        entry.get("fill_gap_um", entry["spacing_um"]), where, "fill_gap_um", True
    )
    grid = entry.get("grid_um")
    if grid is not None:
        grid = _pair(grid, where, "grid_um", False)
        _check_grid(grid, size, gap, where)
    low = _limit(entry.get("min_density"), where, "min_density")
    high = _limit(entry.get("max_density"), where, "max_density")
    if low is not None and high is not None and low > high:
        raise FillError(
            f"--rules {where}: min_density {low} is above max_density {high}"
        )
    windows = {
        kind: (
            _optional_number(
                entry.get(f"{kind}_window_um"), where, f"{kind}_window_um"
            ),
            _optional_number(entry.get(f"{kind}_step_um"), where, f"{kind}_step_um"),
        )
        for kind in ("min", "max")
    }
    exempt = _layers(entry.get("exempt_layers", []), where, "exempt_layers")
    sum_min = _sum(entry.get("sum_min_density"), where)
    layer = _layer(entry["layer"], where, "layer")
    fill_layers = _fill_layers(entry["fill_layer"], where)
    _check_windows(where, windows, exempt, low is not None, high is not None, sum_min)
    if sum_min is not None:
        _check_sum(sum_min, where, layer, fill_layers)
    spacing_to = _spacing_to(entry.get("spacing_to", {}), where)
    if layer in spacing_to:
        raise FillError(
            f"--rules {where}: spacing_to names the entry's own layer "
            f"{layer[0]}/{layer[1]}"
        )
    keep_outs = _keep_outs(entry.get("exclude_layers", []), where)
    return FillRule(
        layer=layer,
        fill_layers=fill_layers,
        spacing_um=_number(entry["spacing_um"], where, "spacing_um", True),
        fill_size_um=size,
        fill_gap_um=gap,
        grid_um=grid,
        exclude_layers=tuple(marker for marker, _spacing in keep_outs),
        exclude_spacing_um=tuple(spacing for _marker, spacing in keep_outs),
        spacing_to=spacing_to,
        min_density=low,
        max_density=high,
        min_window_um=windows["min"][0],
        min_step_um=windows["min"][1],
        max_window_um=windows["max"][0],
        max_step_um=windows["max"][1],
        exempt_layers=exempt,
        sum_min=sum_min,
        enclosed_by=_enclosures(entry.get("enclosed_by", []), where),
    )


def _check_windows(
    where: str,
    windows: dict[str, tuple[float | None, float | None]],
    exempt: tuple[tuple[int, int], ...],
    has_min: bool,
    has_max: bool,
    sum_min: SummedMinimum | None,
) -> None:
    """Each window key needs the limit it qualifies, and a step is not above
    its window."""
    for kind, has_limit in (("min", has_min or sum_min is not None), ("max", has_max)):
        window, step = windows[kind]
        if not has_limit and (window is not None or step is not None):
            named = [
                f"{kind}_{part}_um"
                for part, value in (("window", window), ("step", step))
                if value is not None
            ]
            needs = f"{kind}_density" + (" or sum_min_density" if kind == "min" else "")
            raise FillError(f"--rules {where}: {', '.join(named)} needs {needs}")
        if window is not None and step is not None and step > window:
            raise FillError(
                f"--rules {where}: {kind}_step_um {step} is above "
                f"{kind}_window_um {window}"
            )
    if exempt and not (has_min or has_max or sum_min is not None):
        raise FillError(f"--rules {where}: exempt_layers needs a density limit")


def _sum(value: Any, where: str) -> SummedMinimum | None:
    """``sum_min_density``: ``{"layers": [[l, d], ...], "min": f}``."""
    if value is None:
        return None
    label = f"--rules {where}: sum_min_density"
    if not isinstance(value, dict):
        raise FillError(
            f"{label} must be an object with 'layers' and 'min', got {_kind(value)}"
        )
    _refuse_unknown(value, label, {"layers", "min"})
    missing = [key for key in ("layers", "min") if key not in value]
    if missing:
        raise FillError(f"{label}: missing {', '.join(missing)}")
    layers = _layers(value["layers"], where, "sum_min_density.layers")
    if not layers:
        raise FillError(f"{label}: layers needs at least one [layer, datatype] pair")
    minimum = _limit(value["min"], where, "sum_min_density.min")
    if minimum is None:
        raise FillError(
            f"--rules {where}: sum_min_density.min must be in (0, 1], got None"
        )
    return SummedMinimum(layers=layers, min_density=minimum)


def _check_sum(
    sum_min: SummedMinimum,
    where: str,
    layer: tuple[int, int],
    fill_layers: tuple[tuple[int, int], ...],
) -> None:
    """A summed layer is named once and is not the entry's own: this entry's
    drawing and fill are already in the sum."""
    seen: set[tuple[int, int]] = set()
    for index, named in enumerate(sum_min.layers):
        if named == layer or named in fill_layers:
            own = "layer" if named == layer else "fill_layer"
            raise FillError(
                f"--rules {where}: sum_min_density.layers[{index}] "
                f"{named[0]}/{named[1]} is this entry's own {own}"
            )
        if named in seen:
            raise FillError(
                f"--rules {where}: sum_min_density.layers names "
                f"{named[0]}/{named[1]} twice"
            )
        seen.add(named)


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


def _check_grid(
    grid: tuple[float, float],
    size: tuple[float, float],
    gap: tuple[float, float],
    where: str,
) -> None:
    """Each axis of the alignment pitch fits the rectangle plus its gap."""
    for axis in (0, 1):
        needed = size[axis] + gap[axis]
        if grid[axis] < needed - 1e-9:
            raise FillError(
                f"--rules {where}: grid_um[{axis}] {grid[axis]} is below "
                f"fill_size_um[{axis}] + fill_gap_um[{axis}] ({needed})"
            )
