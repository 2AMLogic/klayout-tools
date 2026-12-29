"""What one corner of ``checks.terminal_voltage`` observed (issue #12146).

The reading half of :mod:`klayout_tools.sim_terminal_voltage`, which grades
it: the netlist's MOS devices, the peak voltage of each of their node pairs
from the transient rawfile, and ngspice's own flattened circuit, against
which the discovered devices are cross-checked.
"""

from __future__ import annotations

import math
import os
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from . import sim_raw
from ._spice_text import logical_lines
from .sim_errors import SimError

_LISTING_LINE_RE = re.compile(r"^\s*\d+\s*:\s*(\S.*)$")
#: An OSDI (``n``) element reads as a MOS transistor when its model name or
#: ``.model`` type says so; resistors and bipolars are ``n`` elements too.
_OSDI_MOS_RE = re.compile(r"mos|fet|psp|bsim|ekv", re.IGNORECASE)


@dataclass
class Primitive:
    """One ``m``/``n`` element of ngspice's flattened circuit."""

    path: str
    model: str
    is_mos: bool


@dataclass
class Waveforms:
    """Peak ``|V(a) - V(b)|`` per node pair over the recorded samples, as
    ``(volts, seconds)``."""

    start: float | None = None
    stop: float | None = None
    peaks: dict[tuple[str, str], tuple[float, float]] = field(default_factory=dict)


# --------------------------------------------------------------------------- #
# Devices, from the netlist
# --------------------------------------------------------------------------- #


def _global_nodes(text: str, base_dir: str) -> set[str]:
    """Every node a ``.global`` card declares, in the netlist or its includes."""
    from .op_sanity_includes import IncludeState, expand_includes

    lines = expand_includes(logical_lines(text), base_dir, IncludeState(base_dir))
    return {
        node
        for line in lines
        if line.lower().startswith(".global")
        for node in line.lower().split()[1:]
    }


def _ngspice_node(node: str, global_nodes: set[str]) -> str:
    """The parser's node name as ngspice spells its vector: ``gnd`` is ground
    and a global keeps its bare name inside a subcircuit."""
    leaf = node.rsplit(".", 1)[-1]
    if leaf == "gnd":
        return "0"
    return leaf if leaf in global_nodes else node


def discover(netlist_path: str, rated_models: Iterable[str]) -> list[Any]:
    """The netlist's MOS devices (``op_sanity.MosInstance``), their four
    terminal nodes named as the simulator's vectors name them."""
    from .op_sanity import parse_netlist

    with open(netlist_path, encoding="utf-8", errors="replace") as handle:
        text = handle.read()
    base_dir = os.path.dirname(netlist_path)
    # A rated model is a MOS device cell even when its name does not say so.
    overrides = {model: {"kind": "nmos"} for model in rated_models}
    devices = parse_netlist(text, overrides, base_dir).devices
    global_nodes = _global_nodes(text, base_dir)
    for device in devices:
        device.nodes = {
            terminal: _ngspice_node(node, global_nodes)
            for terminal, node in device.nodes.items()
        }
    return devices


# --------------------------------------------------------------------------- #
# Peaks, from the transient rawfile
# --------------------------------------------------------------------------- #


def _pair_columns(
    variables: list[dict[str, Any]], pairs: list[tuple[str, str]]
) -> dict[tuple[str, str], tuple[int, int]]:
    """The rawfile columns of each pair whose two nodes it holds. Index
    ``len(variables)`` is the all-zero column the reader appends: ground."""
    ground = len(variables)
    columns = {"0": ground}
    for index, variable in enumerate(variables):
        name = variable["name"].lower()
        if name.startswith("v(") and name.endswith(")"):
            columns[name[2:-1]] = index
    wanted: dict[tuple[str, str], tuple[int, int]] = {}
    for a, b in pairs:
        if a == b:
            # A node against itself is zero whether or not it was saved.
            wanted[a, b] = (ground, ground)
        elif a in columns and b in columns:
            wanted[a, b] = (columns[a], columns[b])
    return wanted


def _reduce(
    points: Iterable[list[float]], wanted: dict[tuple[str, str], tuple[int, int]]
) -> Waveforms:
    result = Waveforms()
    indexes = list(wanted.values())
    peaks = [(-1.0, 0.0)] * len(indexes)
    for point in points:
        point.append(0.0)
        time = point[0]
        if result.start is None:
            result.start = time
        result.stop = time
        for k, (i, j) in enumerate(indexes):
            value = abs(point[i] - point[j])
            # `value != value` keeps a NaN sample from being skipped.
            if value > peaks[k][0] or value != value:
                peaks[k] = (value, time)
    result.peaks = {
        pair: peak
        for pair, peak in zip(wanted, peaks, strict=True)
        if math.isfinite(peak[0]) and peak[0] >= 0
    }
    return result


def read_waveforms(path: str, pairs: list[tuple[str, str]]) -> Waveforms:
    """Reduce the transient rawfile point by point (memory does not grow with
    the sample count). A pair with a node the rawfile lacks gets no peak, as
    does every pair of an unreadable or non-transient rawfile."""
    try:
        with sim_raw.open_ascii_rawfile(path) as (plotname, variables, points):
            if plotname != "Transient Analysis":
                return Waveforms()
            return _reduce(points, _pair_columns(variables, pairs))
    except (SimError, ValueError, IndexError):
        return Waveforms()


# --------------------------------------------------------------------------- #
# The simulated circuit, from `listing expand`
# --------------------------------------------------------------------------- #


def _split_model_card(card: str) -> tuple[str, str] | None:
    tokens = card.replace("(", " ").split()
    if len(tokens) < 3 or tokens[0].lower() != ".model":
        return None
    return tokens[1].lower(), tokens[2].lower()


def _primitive(card: str, model_types: dict[str, str]) -> Primitive | None:
    tokens = card.lower().split()
    name = tokens[0]
    if name[0] not in "mn":
        return None
    positional: list[str] = []
    for token in tokens[1:]:
        if "=" in token:
            break
        positional.append(token)
    if not positional:
        return None
    # The model is the first token a `.model` card names; before it are nodes.
    at = next(
        (i for i, token in enumerate(positional) if token in model_types),
        len(positional) - 1,
    )
    model = positional[at]
    described = f"{model} {model_types.get(model, '')}"
    is_mos = name[0] == "m" or (at >= 4 and bool(_OSDI_MOS_RE.search(described)))
    # `m.x1.m1` is element `m1` of instance `x1`; a top-level `m1` has no prefix.
    path = name[2:] if name[1:2] == "." else name
    return Primitive(path=path, model=model.rsplit(":", 1)[-1], is_mos=is_mos)


def read_listing(path: str) -> list[Primitive] | None:
    """The MOS-capable elements ngspice simulated, or ``None`` when its
    expanded listing is missing or empty."""
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            matches = (_LISTING_LINE_RE.match(line) for line in handle)
            cards = [match.group(1) for match in matches if match]
    except OSError:
        return None
    if not cards:
        return None
    model_types = dict(filter(None, map(_split_model_card, cards)))
    found = (_primitive(card, model_types) for card in cards)
    return [primitive for primitive in found if primitive is not None]


def _owner(path: str, devices: set[str]) -> str | None:
    parts = path.split(".")
    for end in range(len(parts), 0, -1):
        candidate = ".".join(parts[:end])
        if candidate in devices:
            return candidate
    return None


def unresolved(devices: list[Any], primitives: list[Primitive]) -> list[dict[str, str]]:
    """Where the netlist's devices and ngspice's flattened circuit disagree:
    a transistor no device covers, a device nothing was simulated for, or one
    "device" holding several transistors whose inner nodes go unchecked."""
    names = {device.name.lower() for device in devices}
    elements: Counter[str] = Counter()
    transistors: Counter[str] = Counter()
    problems: list[dict[str, str]] = []
    for primitive in primitives:
        owner = _owner(primitive.path, names)
        if owner is not None:
            elements[owner] += 1
            transistors[owner] += primitive.is_mos
        elif primitive.is_mos:
            problems.append(
                {
                    "instance": primitive.path,
                    "model": primitive.model,
                    "reason": "undiscovered_device",
                }
            )
    for device in devices:
        name = device.name.lower()
        if elements[name] and transistors[name] <= 1:
            continue
        reason = "wraps_multiple_devices" if elements[name] else "not_instantiated"
        problems.append(
            {"instance": device.name, "model": device.model, "reason": reason}
        )
    return problems
