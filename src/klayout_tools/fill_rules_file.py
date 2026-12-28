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

See ``docs/cli/fill.md`` for field types, defaults and placement rules.

- ``layer`` / ``fill_layer`` are layer pairs. ``fill_layer`` may give two
  pairs to split fill by lattice column.
- ``spacing_um`` and ``fill_size_um`` are required. Size and gap accept
  scalars or ``[x, y]`` pairs. ``fill_gap_um`` defaults to ``spacing_um``.
- ``fill_size_um`` may instead list pairs, ``[[w, l], ...]``, tried in the
  order written, so list the largest first.
- ``grid_um`` sets an origin-aligned ``[x, y]`` pitch at least as large as
  each listed rectangle plus its gap on each axis, including after DBU
  rounding.
- ``exclude_layers`` gives marker pairs, or objects with ``layer`` and
  ``spacing_um`` to keep fill farther away.
- ``spacing_to`` gives distances to neighbouring drawing layers by ``"l/d"``.
- ``min_density`` / ``max_density`` set per-window limits in ``(0, 1]``.
- ``enclosed_by`` gives groups the entry's fill must lie inside by a margin.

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
lists it first.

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

A level's ``exclude_layers`` takes the same forms as an entry's. A level
takes no ``spacing_to`` or ``enclosed_by``, though a ``layers`` entry's
``spacing_to`` naming a level's drawing layer holds for that level too.

A file needs a ``layers`` array, a ``patterns`` array or both. A drawing
layer is named once among the ``layers`` entries. Each fill destination is
owned by one ``layers`` entry or pattern level. Another may refer to it only
through a ``layers`` entry's ``enclosed_by`` group (``fill_layer``), or its
``spacing_to`` when the owner also draws on that layer.

Every other key, a missing required one, or a value of the wrong shape is
refused. ``fill_rules.py`` applies the rules; this module (with
``fill_rules_pattern.py`` for the ``patterns`` entries) only reads them.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any, NamedTuple

from .fill import FillError
from .fill_rules_pattern import FillPattern, PatternLevel, _parse_pattern
from .fill_rules_values import (
    _check_grid,
    _keep_outs,
    _kind,
    _layer,
    _layers,
    _limits_of,
    _number,
    _pair,
    _refuse_unknown,
    _size_name,
    _sizes,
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
    fill_sizes_um: tuple[tuple[float, float], ...]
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

    @property
    def fill_size_um(self) -> tuple[float, float]:
        """The first listed rectangle, the one fill is tried with first."""
        return self.fill_sizes_um[0]

    def size_name(self, index: int) -> str:
        """How an error names the ``index``-th listed rectangle."""
        return _size_name(len(self.fill_sizes_um), index)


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
    if "layers" not in data and "patterns" not in data:
        raise FillError("--rules needs a non-empty 'layers' or 'patterns' array")
    for key in ("layers", "patterns"):
        if key in data and (not isinstance(data[key], list) or not data[key]):
            raise FillError(f"--rules needs a non-empty '{key}' array")
    rules = [
        _parse_rule(entry, f"layers[{index}]")
        for index, entry in enumerate(data.get("layers", []))
    ]
    tiles = [
        _parse_pattern(entry, f"patterns[{index}]")
        for index, entry in enumerate(data.get("patterns", []))
    ]
    seen: set[tuple[int, int]] = set()
    for rule in rules:
        if rule.layer in seen:
            raise FillError(f"--rules names drawing layer {rule.name} twice")
        seen.add(rule.layer)
    _check_fill_layers(rules, tiles)
    _check_dependencies(rules)
    return FillRules(rules, tiles)


def _check_fill_layers(rules: list[FillRule], patterns: list[FillPattern]) -> None:
    """Keep fill destinations exclusive: every fill layer is written by one
    ``layers`` entry or pattern level alone. Each is filled from the input
    layout, so it would not see the fill another one adds: it could pass a
    maximum, or enter that fill. An ``enclosed_by`` group names its
    producer's fill destination, since the producer runs first, and
    ``spacing_to`` names a producer by its drawing layer even when it also
    fills there."""
    entries = [(f"layers[{index}]", rule) for index, rule in enumerate(rules)]
    writers: list[tuple[str, FillRule | PatternLevel]] = [*entries]
    writers.extend(
        (f"patterns[{index}].levels[{sub}]", level)
        for index, pattern in enumerate(patterns)
        for sub, level in enumerate(pattern.levels)
    )
    owners = _owners(writers)
    for label, entry in writers:
        for key, (layer, datatype) in _read_layers(entry):
            owner = owners.get((layer, datatype))
            if owner is not None and owner[0] != label:
                raise FillError(
                    f"--rules {label}: {key} {layer}/{datatype} is the "
                    f"fill_layer of {owner[0]}"
                )
    for label, rule in entries:
        _check_neighbours(label, rule, owners)


def _owners(
    writers: list[tuple[str, FillRule | PatternLevel]],
) -> dict[tuple[int, int], tuple[str, tuple[int, int]]]:
    """Per fill layer, the ``(label, drawing layer)`` of the one entry or
    level that writes it."""
    owners: dict[tuple[int, int], tuple[str, tuple[int, int]]] = {}
    for label, entry in writers:
        for fill_layer in entry.fill_layers:
            if fill_layer in owners:
                layer, datatype = fill_layer
                raise FillError(
                    f"--rules names fill layer {layer}/{datatype} twice "
                    f"({owners[fill_layer][0]} and {label})"
                )
            owners[fill_layer] = (label, entry.layer)
    return owners


def _read_layers(
    entry: FillRule | PatternLevel,
) -> list[tuple[str, tuple[int, int]]]:
    """The layers an entry or level reads, by key. A group's ``fill_layer`` is
    not among them: naming another entry's is what it is for."""
    read = [("layer", entry.layer)]
    read += [(f"exclude_layers[{i}]", m) for i, m in enumerate(entry.exclude_layers)]
    groups = entry.enclosed_by if isinstance(entry, FillRule) else ()
    for gi, group in enumerate(groups):
        read += [
            (f"enclosed_by[{gi}].drawn_layers[{i}]", m)
            for i, m in enumerate(group.drawn_layers)
        ]
    return read


def _check_neighbours(
    label: str,
    rule: FillRule,
    owners: dict[tuple[int, int], tuple[str, tuple[int, int]]],
) -> None:
    """A ``spacing_to`` key may be another's fill layer only where its owner
    also draws on that layer."""
    for lay in rule.spacing_to:
        owner = owners.get(lay)
        if owner is not None and owner[0] != label and owner[1] != lay:
            layer, datatype = lay
            raise FillError(
                f"--rules {label}: spacing_to['{layer}/{datatype}'] "
                f"{layer}/{datatype} is the fill_layer of {owner[0]}"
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
    low, high = _limits_of(entry, where)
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
        fill_sizes_um=sizes,
        fill_gap_um=gap,
        grid_um=grid,
        exclude_layers=tuple(marker for marker, _spacing in keep_outs),
        exclude_spacing_um=tuple(spacing for _marker, spacing in keep_outs),
        spacing_to=spacing_to,
        min_density=low,
        max_density=high,
        enclosed_by=_enclosures(entry.get("enclosed_by", []), where),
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
