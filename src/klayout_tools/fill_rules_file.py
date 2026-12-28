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
import re
from dataclasses import dataclass
from typing import Any

from ._jsonnum import is_int, is_number
from .fill import FillError, _finite_positive

#: Largest layer number and datatype a GDSII or OASIS stream carries.
MAX_LAYER = 65535

_LAYER_KEY = re.compile(r"([0-9]+)/([0-9]+)")
_KEEP_OUT = ("layer", "spacing_um")
_REQUIRED = ("layer", "fill_layer", "spacing_um", "fill_size_um")
_OPTIONAL = (
    "fill_gap_um",
    "grid_um",
    "exclude_layers",
    "spacing_to",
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
    _check_dependencies(rules)
    return rules


def _check_fill_layers(rules: list[FillRule]) -> None:
    """Keep fill destinations exclusive. Enclosure names a producer's fill
    destination, and neighbour spacing names the producer by its drawing
    layer even when it also fills there.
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
        for lay in rule.spacing_to:
            writer = writers.get(lay, index)
            if writer != index and rules[writer].layer != lay:
                layer, datatype = lay
                raise FillError(
                    f"--rules layers[{index}]: spacing_to['{layer}/{datatype}'] "
                    f"{layer}/{datatype} is the fill_layer of layers[{writer}]"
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
    layer = _layer(entry["layer"], where, "layer")
    spacing_to = _spacing_to(entry.get("spacing_to", {}), where)
    if layer in spacing_to:
        raise FillError(
            f"--rules {where}: spacing_to names the entry's own layer "
            f"{layer[0]}/{layer[1]}"
        )
    keep_outs = _keep_outs(entry.get("exclude_layers", []), where)
    return FillRule(
        layer=layer,
        fill_layers=_fill_layers(entry["fill_layer"], where),
        spacing_um=_number(entry["spacing_um"], where, "spacing_um", True),
        fill_size_um=size,
        fill_gap_um=gap,
        grid_um=grid,
        exclude_layers=tuple(marker for marker, _spacing in keep_outs),
        exclude_spacing_um=tuple(spacing for _marker, spacing in keep_outs),
        spacing_to=spacing_to,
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


def _keep_outs(value: Any, where: str) -> tuple[tuple[tuple[int, int], float], ...]:
    """``exclude_layers``: an array of ``(marker, distance)`` keep-outs, each
    a ``[layer, datatype]`` pair or a ``{"layer", "spacing_um"}`` object."""
    if not isinstance(value, list):
        raise FillError(
            f"--rules {where}: exclude_layers must be an array of "
            f"[layer, datatype] pairs or {{layer, spacing_um}} objects, got {value!r}"
        )
    return tuple(
        _keep_out(item, where, f"exclude_layers[{index}]")
        for index, item in enumerate(value)
    )


def _keep_out(item: Any, where: str, name: str) -> tuple[tuple[int, int], float]:
    """One ``exclude_layers`` item and the distance its marker keeps fill
    at: zero for a plain ``[layer, datatype]`` pair, so fill may touch it."""
    if not isinstance(item, dict):
        return _layer(item, where, name), 0.0
    _refuse_unknown(item, f"--rules {where}: {name}", set(_KEEP_OUT))
    missing = [key for key in _KEEP_OUT if key not in item]
    if missing:
        raise FillError(f"--rules {where}: {name}: missing {', '.join(missing)}")
    return (
        _layer(item["layer"], where, f"{name}.layer"),
        _number(item["spacing_um"], where, f"{name}.spacing_um", True),
    )


def _spacing_to(value: Any, where: str) -> dict[tuple[int, int], float]:
    """``spacing_to``: per neighbouring drawing layer (``"l/d"`` key, in file
    order), the distance this entry's fill keeps from it."""
    if not isinstance(value, dict):
        raise FillError(
            f"--rules {where}: spacing_to must be an object of "
            '"layer/datatype": spacing, got '
            f"{value!r}"
        )
    distances: dict[tuple[int, int], float] = {}
    for key, spacing in value.items():
        lay = _layer_key(key, where)
        if lay in distances:
            raise FillError(
                f"--rules {where}: spacing_to names {lay[0]}/{lay[1]} twice"
            )
        distances[lay] = _number(spacing, where, f"spacing_to[{key!r}]", True)
    return distances


def _layer_key(value: Any, where: str) -> tuple[int, int]:
    """A ``"layer/datatype"`` string, the key form of ``spacing_to``."""
    match = _LAYER_KEY.fullmatch(value) if isinstance(value, str) else None
    if match and all(int(part) <= MAX_LAYER for part in match.groups()):
        return int(match[1]), int(match[2])
    raise FillError(
        f'--rules {where}: spacing_to key {value!r} must be "layer/datatype" '
        f"with integers in 0..{MAX_LAYER}"
    )


def _layers(value: Any, where: str, name: str) -> tuple[tuple[int, int], ...]:
    """A group's ``drawn_layers`` as an array of layer pairs."""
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
