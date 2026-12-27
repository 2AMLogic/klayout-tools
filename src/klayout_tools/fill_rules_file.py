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
- ``grid_um`` -- optional ``[x, y]`` alignment pitch: the rectangles then sit
  on lattice points ``i*x, j*y`` counted from the layout origin, so they line
  up with a regular gate or fin pattern. Without it the lattice starts at the
  free area's lower-left corner, as the built-in fill does. A pitch must be at
  least the rectangle plus its gap on that axis, as written and again after
  each is rounded to the layout's database unit (``fill_rules.py``).
- ``exclude_layers`` -- keep-out marker layers: this drawing layer's fill
  never enters their shapes (as gf180mcu's ``NDMY`` / ``PMNDMY`` do).
- ``min_density`` / ``max_density`` -- optional density targets per window,
  in ``(0, 1]``, with the minimum not above the maximum.
- ``min_window_um`` / ``min_step_um`` / ``max_window_um`` / ``max_step_um`` --
  the window of each limit and how far it moves between checks, in um.
  Unset, a limit uses ``--window``, unstepped; a step is not above its window
  and each needs the limit it qualifies.
- ``exempt_layers`` -- marker layers whose shapes excuse the windows that
  touch them from every limit of the entry (fill may still go there).
- ``sum_min_density`` -- ``{"layers": [[l, d], ...], "min": f}``: a minimum
  on the summed density of those layers and this one, over the minimum's
  windows. The layers are not this entry's own ``layer`` or ``fill_layer``.

``fill_layer`` may instead name two layers, as a list of two pairs
(``[[10, 4], [10, 5]]``): the level's fill is then split over the two
destinations, which ``fill_rules.py`` assigns lattice column by lattice
column (``docs/cli/fill.md``).

Across entries, a drawing layer is named once, and each of an entry's fill
layers is that entry's alone: no other entry may name it as its ``fill_layer``,
``layer``, keep-out layer, exempt layer or in a ``sum_min_density``. One entry
may not name the same fill destination twice.

Every other key, a missing required one, or a value of the wrong shape is
refused. ``fill_rules.py`` applies the rules; this module only reads them.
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
    "min_window_um",
    "min_step_um",
    "max_window_um",
    "max_step_um",
    "exempt_layers",
    "sum_min_density",
)


@dataclass(frozen=True)
class SummedMinimum:
    """An entry's ``sum_min_density``: the layers whose density adds to the
    entry's own, and the minimum the sum must reach in each minimum window."""

    layers: tuple[tuple[int, int], ...]
    min_density: float


@dataclass(frozen=True)
class FillRule:
    """One validated ``layers`` entry of a rules file."""

    layer: tuple[int, int]
    fill_layers: tuple[tuple[int, int], ...]
    spacing_um: float
    fill_size_um: tuple[float, float]
    fill_gap_um: tuple[float, float]
    grid_um: tuple[float, float] | None
    exclude_layers: tuple[tuple[int, int], ...]
    min_density: float | None
    max_density: float | None
    min_window_um: float | None
    min_step_um: float | None
    max_window_um: float | None
    max_step_um: float | None
    exempt_layers: tuple[tuple[int, int], ...]
    sum_min: SummedMinimum | None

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
    return rules


def _check_fill_layers(rules: list[FillRule]) -> None:
    """No entry names another entry's fill layer, in any role. Each entry is
    filled from the input layout alone, so it would not see the fill the other
    one adds: it could pass a maximum, or enter that fill."""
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
        read += [(f"exempt_layers[{i}]", m) for i, m in enumerate(rule.exempt_layers)]
        if rule.sum_min is not None:
            read += [
                (f"sum_min_density.layers[{i}]", m)
                for i, m in enumerate(rule.sum_min.layers)
            ]
        for key, (layer, datatype) in read:
            writer = writers.get((layer, datatype), index)
            if writer != index:
                raise FillError(
                    f"--rules layers[{index}]: {key} {layer}/{datatype} is the "
                    f"fill_layer of layers[{writer}]"
                )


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
    return FillRule(
        layer=layer,
        fill_layers=fill_layers,
        spacing_um=_number(entry["spacing_um"], where, "spacing_um", True),
        fill_size_um=size,
        fill_gap_um=gap,
        grid_um=grid,
        exclude_layers=_layers(
            entry.get("exclude_layers", []), where, "exclude_layers"
        ),
        min_density=low,
        max_density=high,
        min_window_um=windows["min"][0],
        min_step_um=windows["min"][1],
        max_window_um=windows["max"][0],
        max_step_um=windows["max"][1],
        exempt_layers=exempt,
        sum_min=sum_min,
    )


def _optional_number(value: Any, where: str, name: str) -> float | None:
    """A positive finite number, or ``None`` (unset, also as ``null``)."""
    return None if value is None else _number(value, where, name, False)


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


def _layers(value: Any, where: str, name: str) -> tuple[tuple[int, int], ...]:
    """``exclude_layers`` / ``exempt_layers`` / a sum's ``layers``: an array
    of ``[layer, datatype]`` pairs."""
    if not isinstance(value, list):
        raise FillError(
            f"--rules {where}: {name} must be an array of "
            f"[layer, datatype] pairs, got {value!r}"
        )
    return tuple(
        _layer(marker, where, f"{name}[{index}]") for index, marker in enumerate(value)
    )


def _limit(value: Any, where: str, name: str) -> float | None:
    if value is None:
        return None
    if not is_number(value) or not 0 < value <= 1:
        raise FillError(f"--rules {where}: {name} must be in (0, 1], got {value!r}")
    return float(value)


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
