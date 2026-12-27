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
  boundary's lower-left corner, as the built-in fill does. A pitch must be at
  least the rectangle plus its gap on that axis.
- ``exclude_layers`` -- keep-out marker layers: this drawing layer's fill
  never enters their shapes (as gf180mcu's ``NDMY`` / ``PMNDMY`` do).
- ``min_density`` / ``max_density`` -- optional density targets per window,
  in ``(0, 1]``, with the minimum not above the maximum.

A ``patterns`` array adds units of rectangles on several fill layers, each
repeated on its own lattice and placed as a whole (``FillPattern``)::

    {
      "patterns": [
        {
          "pitch_um": [0.40, 4.20],
          "levels": [
            {"layer": [10, 0], "fill_layer": [10, 4], "spacing_um": 0.05},
            {"layer": [11, 0], "fill_layer": [11, 4], "spacing_um": 0.05}
          ],
          "members": [
            {"fill_layer": [10, 4], "offset_um": [0, 0], "size_um": [0.20, 4.00]},
            {"fill_layer": [11, 4], "offset_um": [0.20, 0], "size_um": [0.20, 4.00]}
          ]
        }
      ]
    }

A file needs a ``layers`` array, a ``patterns`` array or both. Across all of
them, a drawing layer is named once among the ``layers`` entries, and a fill
layer is written by one entry alone (a ``layers`` entry, or one level of one
pattern): no other may name it as its ``fill_layer``, its ``layer`` or a
keep-out layer.

Every other key, a missing required one, or a value of the wrong shape is
refused. ``fill_rules.py`` applies the rules; this module only reads them.
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass
from typing import Any, NamedTuple

from ._jsonnum import is_finite_number, is_int, is_number
from .fill import FillError, _finite_positive

#: Largest layer number and datatype a GDSII or OASIS stream carries.
MAX_LAYER = 65535

#: Two rectangles this close (um) touch rather than overlap.
TOUCH_EPS = 1e-9

_REQUIRED = ("layer", "fill_layer", "spacing_um", "fill_size_um")
_OPTIONAL = ("fill_gap_um", "grid_um", "exclude_layers", "min_density", "max_density")
_LEVEL_REQUIRED = ("layer", "fill_layer", "spacing_um")
_LEVEL_OPTIONAL = ("exclude_layers", "min_density", "max_density")


@dataclass(frozen=True)
class FillRule:
    """One validated ``layers`` entry of a rules file."""

    layer: tuple[int, int]
    fill_layer: tuple[int, int]
    spacing_um: float
    fill_size_um: tuple[float, float]
    fill_gap_um: tuple[float, float]
    grid_um: tuple[float, float] | None
    exclude_layers: tuple[tuple[int, int], ...]
    min_density: float | None
    max_density: float | None

    @property
    def name(self) -> str:
        """``layer/datatype`` of the drawing layer, for report rows and errors."""
        return f"{self.layer[0]}/{self.layer[1]}"


@dataclass(frozen=True)
class PatternLevel:
    """One validated ``levels`` entry of a pattern: a fill layer the pattern
    writes, with the per-layer values a ``layers`` entry has but no rectangle
    or lattice of its own (the pattern's members carry those)."""

    layer: tuple[int, int]
    fill_layer: tuple[int, int]
    spacing_um: float
    exclude_layers: tuple[tuple[int, int], ...]
    min_density: float | None
    max_density: float | None

    @property
    def name(self) -> str:
        """``layer/datatype`` of the drawing layer, for report rows and errors."""
        return f"{self.layer[0]}/{self.layer[1]}"


@dataclass(frozen=True)
class PatternMember:
    """One rectangle of a pattern: ``size_um`` at ``offset_um`` from the tile
    origin, on a ``fill_layer`` that is one of the pattern's levels."""

    fill_layer: tuple[int, int]
    offset_um: tuple[float, float]
    size_um: tuple[float, float]


@dataclass(frozen=True)
class FillPattern:
    """One validated ``patterns`` entry: rectangles on several fill layers,
    repeated on a lattice of ``pitch_um`` and placed as a whole at each site."""

    pitch_um: tuple[float, float]
    levels: tuple[PatternLevel, ...]
    members: tuple[PatternMember, ...]


class FillRules(NamedTuple):
    """A decoded rules file: its ``layers`` entries and its ``patterns``, each
    in file order."""

    layers: list[FillRule]
    patterns: list[FillPattern]


def load_fill_rules(path: str) -> FillRules:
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


def parse_fill_rules(data: Any) -> FillRules:
    """Validate a decoded rules file into one :class:`FillRule` per ``layers``
    entry and one :class:`FillPattern` per ``patterns`` entry, in file order."""
    if not isinstance(data, dict):
        raise FillError(f"--rules must decode to a JSON object, got {_kind(data)}")
    _refuse_unknown(data, "--rules", {"layers", "patterns"})
    entries = data.get("layers")
    patterns = data.get("patterns")
    if entries is None and patterns is None:
        raise FillError("--rules needs a non-empty 'layers' or 'patterns' array")
    if entries is not None and (not isinstance(entries, list) or not entries):
        raise FillError("--rules needs a non-empty 'layers' array")
    if patterns is not None and (not isinstance(patterns, list) or not patterns):
        raise FillError("--rules needs a non-empty 'patterns' array")
    rules = [
        _parse_rule(entry, f"layers[{index}]")
        for index, entry in enumerate(entries or [])
    ]
    tiles = [
        _parse_pattern(entry, f"patterns[{index}]")
        for index, entry in enumerate(patterns or [])
    ]
    seen: set[tuple[int, int]] = set()
    for rule in rules:
        if rule.layer in seen:
            raise FillError(f"--rules names drawing layer {rule.name} twice")
        seen.add(rule.layer)
    _check_fill_layers(rules, tiles)
    return FillRules(rules, tiles)


def _check_fill_layers(rules: list[FillRule], patterns: list[FillPattern]) -> None:
    """No entry names another's fill layer, in any role, and every fill layer
    is written by one entry alone. Each ``layers`` entry is filled from the
    input layout alone, so it would not see the fill another one adds: it
    could pass a maximum, or enter that fill. A pattern's level owns its fill
    layer just the same."""
    writers: list[tuple[str, tuple[int, int], list[tuple[str, tuple[int, int]]]]] = []
    for index, rule in enumerate(rules):
        writers.append(_writer(f"layers[{index}]", rule))
    for index, pattern in enumerate(patterns):
        for sub, level in enumerate(pattern.levels):
            writers.append(_writer(f"patterns[{index}].levels[{sub}]", level))
    owners: dict[tuple[int, int], str] = {}
    for label, fill_layer, _read in writers:
        if fill_layer in owners:
            layer, datatype = fill_layer
            raise FillError(
                f"--rules names fill layer {layer}/{datatype} twice "
                f"({owners[fill_layer]} and {label})"
            )
        owners[fill_layer] = label
    for label, _fill_layer, read in writers:
        for key, (layer, datatype) in read:
            owner = owners.get((layer, datatype))
            if owner is not None and owner != label:
                raise FillError(
                    f"--rules {label}: {key} {layer}/{datatype} is the "
                    f"fill_layer of {owner}"
                )


def _writer(
    label: str, entry: FillRule | PatternLevel
) -> tuple[str, tuple[int, int], list[tuple[str, tuple[int, int]]]]:
    """``(label, its fill layer, the layers it reads by key)`` of an entry."""
    read = [("layer", entry.layer)]
    read += [(f"exclude_layers[{i}]", m) for i, m in enumerate(entry.exclude_layers)]
    return label, entry.fill_layer, read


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
    low, high = _limits_of(entry, where)
    return FillRule(
        layer=_layer(entry["layer"], where, "layer"),
        fill_layer=_layer(entry["fill_layer"], where, "fill_layer"),
        spacing_um=_number(entry["spacing_um"], where, "spacing_um", True),
        fill_size_um=size,
        fill_gap_um=gap,
        grid_um=grid,
        exclude_layers=_layers(entry.get("exclude_layers", []), where),
        min_density=low,
        max_density=high,
    )


def _parse_pattern(entry: Any, where: str) -> FillPattern:
    if not isinstance(entry, dict):
        raise FillError(f"--rules {where} must be a JSON object, got {entry!r}")
    _refuse_unknown(entry, f"--rules {where}", {"pitch_um", "levels", "members"})
    missing = [key for key in ("pitch_um", "levels", "members") if key not in entry]
    if missing:
        raise FillError(f"--rules {where}: missing {', '.join(missing)}")
    levels = _levels(entry["levels"], where)
    members = _members(entry["members"], where, levels)
    for sub, level in enumerate(levels):
        if all(member.fill_layer != level.fill_layer for member in members):
            layer, datatype = level.fill_layer
            raise FillError(
                f"--rules {where}.levels[{sub}]: fill layer {layer}/{datatype} "
                "has no member"
            )
    pitch = _pair(entry["pitch_um"], where, "pitch_um", False)
    _check_replicas(pitch, members, where)
    return FillPattern(pitch_um=pitch, levels=tuple(levels), members=tuple(members))


def _levels(value: Any, where: str) -> list[PatternLevel]:
    """A pattern's ``levels``: each a fill layer with an entry's per-layer
    values, minus the rectangle."""
    if not isinstance(value, list) or not value:
        raise FillError(f"--rules {where}: levels must be a non-empty array")
    out: list[PatternLevel] = []
    for sub, item in enumerate(value):
        label = f"{where}.levels[{sub}]"
        if not isinstance(item, dict):
            raise FillError(f"--rules {label} must be a JSON object, got {item!r}")
        _refuse_unknown(
            item, f"--rules {label}", set(_LEVEL_REQUIRED) | set(_LEVEL_OPTIONAL)
        )
        missing = [key for key in _LEVEL_REQUIRED if key not in item]
        if missing:
            raise FillError(f"--rules {label}: missing {', '.join(missing)}")
        low, high = _limits_of(item, label)
        out.append(
            PatternLevel(
                layer=_layer(item["layer"], label, "layer"),
                fill_layer=_layer(item["fill_layer"], label, "fill_layer"),
                spacing_um=_number(item["spacing_um"], label, "spacing_um", True),
                exclude_layers=_layers(item.get("exclude_layers", []), label),
                min_density=low,
                max_density=high,
            )
        )
    return out


def _members(value: Any, where: str, levels: list[PatternLevel]) -> list[PatternMember]:
    """A pattern's ``members``: rectangles on the pattern's own levels."""
    if not isinstance(value, list) or not value:
        raise FillError(f"--rules {where}: members must be a non-empty array")
    known = {level.fill_layer for level in levels}
    out: list[PatternMember] = []
    for sub, item in enumerate(value):
        label = f"{where}.members[{sub}]"
        if not isinstance(item, dict):
            raise FillError(f"--rules {label} must be a JSON object, got {item!r}")
        _refuse_unknown(
            item, f"--rules {label}", {"fill_layer", "offset_um", "size_um"}
        )
        missing = [key for key in ("fill_layer", "size_um") if key not in item]
        if missing:
            raise FillError(f"--rules {label}: missing {', '.join(missing)}")
        fill_layer = _layer(item["fill_layer"], label, "fill_layer")
        if fill_layer not in known:
            layer, datatype = fill_layer
            raise FillError(
                f"--rules {label}: fill_layer {layer}/{datatype} is not a "
                f"level of {where}"
            )
        out.append(
            PatternMember(
                fill_layer=fill_layer,
                offset_um=_offset(item.get("offset_um", 0), label, "offset_um"),
                size_um=_pair(item["size_um"], label, "size_um", False),
            )
        )
    return out


def _limits_of(entry: dict[str, Any], where: str) -> tuple[float | None, float | None]:
    """An entry's or a level's ``(min_density, max_density)``, or ``None``."""
    low = _limit(entry.get("min_density"), where, "min_density")
    high = _limit(entry.get("max_density"), where, "max_density")
    if low is not None and high is not None and low > high:
        raise FillError(
            f"--rules {where}: min_density {low} is above max_density {high}"
        )
    return low, high


def _check_replicas(
    pitch: tuple[float, float], members: list[PatternMember], where: str
) -> None:
    """The pattern can repeat: on no fill layer do two replicas of it
    overlap. Two members of one tile on one layer count, as does a member
    and its own neighbour when the pitch is too small for it."""
    for first, a in enumerate(members):
        for second in range(first, len(members)):
            b = members[second]
            if a.fill_layer != b.fill_layer:
                continue
            xs, ys = _overlap_range(a, b, pitch, 0), _overlap_range(a, b, pitch, 1)
            if xs is None or ys is None:
                continue
            (k0, k1), (l0, l1) = xs, ys
            layer, datatype = a.fill_layer
            if k0 <= 0 <= k1 and l0 <= 0 <= l1 and first != second:
                raise FillError(
                    f"--rules {where}: members[{first}] overlaps "
                    f"members[{second}] on fill layer {layer}/{datatype}"
                )
            if (k0, l0) == (0, 0):
                continue
            other = f"members[{second}]" if first != second else "itself"
            raise FillError(
                f"--rules {where}: pitch_um [{pitch[0]}, {pitch[1]}] is too "
                f"small: members[{first}] overlaps {other} on fill layer "
                f"{layer}/{datatype} at lattice offset [{k0}, {l0}]"
            )


def _overlap_range(
    a: PatternMember, b: PatternMember, pitch: tuple[float, float], axis: int
) -> tuple[int, int] | None:
    """The first and last lattice steps ``n`` by which ``b``'s replica
    overlaps ``a`` on ``axis`` (touching does not count), or ``None`` when
    none does. The overlapping steps are one run: ``n * pitch`` falls
    strictly between ``a``'s two edges as seen from the replica."""
    base = a.offset_um[axis] - b.offset_um[axis]
    low, high, step = base - b.size_um[axis], base + a.size_um[axis], pitch[axis]
    first = math.floor((low + TOUCH_EPS) / step) + 1
    last = math.ceil((high - TOUCH_EPS) / step) - 1
    return None if first > last else (first, last)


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


def _offset(value: Any, where: str, name: str) -> tuple[float, float]:
    """A number, which both axes take, or an ``[x, y]`` pair: any finite
    number, so a member may sit before the tile origin."""
    if isinstance(value, list) and len(value) == 2:
        return (
            _finite(value[0], f"--rules {where}: {name}[0]"),
            _finite(value[1], f"--rules {where}: {name}[1]"),
        )
    return (_finite(value, f"--rules {where}: {name}"),) * 2


def _finite(value: Any, name: str) -> float:
    if not is_finite_number(value):
        raise FillError(f"{name} must be a finite number, got {value!r}")
    return float(value)


def _layer(value: Any, where: str, name: str) -> tuple[int, int]:
    ok = isinstance(value, list) and len(value) == 2
    if ok and all(is_int(v) and 0 <= v <= MAX_LAYER for v in value):
        return value[0], value[1]
    raise FillError(
        f"--rules {where}: {name} must be a [layer, datatype] pair of "
        f"integers in 0..{MAX_LAYER}, got {value!r}"
    )


def _layers(value: Any, where: str) -> tuple[tuple[int, int], ...]:
    """``exclude_layers``: an array of ``[layer, datatype]`` pairs."""
    if not isinstance(value, list):
        raise FillError(
            f"--rules {where}: exclude_layers must be an array of "
            f"[layer, datatype] pairs, got {value!r}"
        )
    return tuple(
        _layer(marker, where, f"exclude_layers[{index}]")
        for index, marker in enumerate(value)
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
