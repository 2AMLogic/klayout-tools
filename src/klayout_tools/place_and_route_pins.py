"""Top-level pin placement for ``klt place-and-route`` (issue #3885).

Four small, independent pieces, kept out of ``place_and_route.py`` so the
latter's module-level complexity does not grow:

* :func:`netlist_top_ports` -- the top module's port bits, read from the
  gate-level Verilog, so ``io.pin_constraints`` patterns can be checked at
  request time (a pattern that matches nothing is an error, never a silent
  no-op -- the same failure class as issue #2473).
* :func:`pin_constraint_lines` -- the ``set_io_pin_constraint`` Tcl emitted
  before ``place_pins``.
* :func:`read_def_pins` -- the final edge/coordinate of every top-level pin,
  read from the DEF the run already wrote, for the response's ``pins[]``.
* :func:`def_pins_preplaced` -- whether a ``floorplan.def_path`` DEF already
  places every port (issue #8293), in which case the ``place`` stage omits
  ``set_io_pin_constraint``/``place_pins`` and ``io.pin_constraints`` is a
  request error (:func:`check_preplaced_pin_constraints`).

OpenROAD region names are ``top``/``right``/``bottom``/``left``; the request
uses compass names (``north``/``east``/``south``/``west``).
"""

from __future__ import annotations

import fnmatch
import re
from collections.abc import Sequence
from typing import Any

from .place_and_route_base import PlaceAndRouteError

EDGE_TO_REGION = {
    "north": "top",
    "east": "right",
    "south": "bottom",
    "west": "left",
}

_MODULE_START_RE = re.compile(r"^\s*module\s+(\\?\S+?)\s*[\s(;]")
_MODULE_END_RE = re.compile(r"^\s*endmodule\b")
_PORT_NAME = r"(?:\\\S+|(?!(?:input|output|inout)\b)[A-Za-z_][\w$]*)"
_PORT_DECL_RE = re.compile(
    r"\b(?:input|output|inout)\b\s*(?:wire\s+|reg\s+)?"
    r"(?:\[\s*(\d+)\s*:\s*(\d+)\s*\]\s*)?"
    rf"({_PORT_NAME}(?:\s*,\s*{_PORT_NAME})*)"
)
_PORT_NAME_RE = re.compile(_PORT_NAME)
_UNITS_RE = re.compile(r"UNITS\s+DISTANCE\s+MICRONS\s+(\d+)\s*;")
_DIEAREA_RE = re.compile(
    r"DIEAREA\s+\(\s*(-?\d+)\s+(-?\d+)\s*\)\s*\(\s*(-?\d+)\s+(-?\d+)\s*\)"
)
_PIN_START_RE = re.compile(r"^\s*-\s+(\S+)\s+\+\s+NET\b")
_PIN_LAYER_RE = re.compile(
    r"\+\s*LAYER\s+(\S+)\s+\(\s*(-?\d+)\s+(-?\d+)\s*\)\s*\(\s*(-?\d+)\s+(-?\d+)\s*\)"
)
_PIN_PLACED_RE = re.compile(
    r"\+\s*(?:PLACED|FIXED|COVER)\s+\(\s*(-?\d+)\s+(-?\d+)\s*\)"
)


def _port_bits(name: str, msb: str, lsb: str) -> list[str]:
    """``name`` itself, or ``name[i]`` for each bit of its ``[msb:lsb]`` range."""
    if msb == "":
        return [name]
    hi, lo = int(msb), int(lsb)
    step = -1 if hi >= lo else 1
    return [f"{name}[{i}]" for i in range(hi, lo + step, step)]


def netlist_top_ports(netlist_path: str, module_name: str) -> list[str] | None:
    """Port bit names (``a[3]`` for a bus bit) of ``module_name`` in the
    Verilog at ``netlist_path``, or ``None`` when the file or module cannot
    be read/found (the caller then skips the match check rather than guess)."""
    try:
        with open(netlist_path, encoding="utf-8", errors="replace") as handle:
            lines = handle.read().splitlines()
    except OSError:
        return None
    ports: list[str] = []
    in_module = False
    found = False
    for line in lines:
        if not in_module:
            match = _MODULE_START_RE.match(line)
            if match and match.group(1).lstrip("\\") == module_name:
                in_module = found = True
            else:
                continue
        elif _MODULE_END_RE.match(line):
            break
        for msb, lsb, names in _PORT_DECL_RE.findall(line):
            for name in _PORT_NAME_RE.findall(names):
                for bit in _port_bits(name.lstrip("\\"), msb, lsb):
                    if bit not in ports:
                        ports.append(bit)
    return ports if found else None


def match_pins(pattern: str, ports: list[str]) -> list[str]:
    """Ports matching ``pattern`` as a glob, with ``[``/``]`` literal (so
    ``a[3]`` names that bit rather than a character class)."""
    escaped = pattern.replace("[", "[[]")
    return [port for port in ports if fnmatch.fnmatchcase(port, escaped)]


def check_pin_constraints(
    constraints: list[dict[str, Any]], ports: list[str] | None
) -> None:
    """Raise when a pattern matches no top-level port, or a port is matched by
    two entries. No-op when the port list is unknown."""

    if ports is None:
        return
    owner: dict[str, int] = {}
    for index, entry in enumerate(constraints):
        for pattern in entry["pins"]:
            hits = match_pins(pattern, ports)
            if not hits:
                raise PlaceAndRouteError(
                    f"request.io.pin_constraints[{index}].pins pattern "
                    f"'{pattern}' matches no top-level port of the netlist"
                )
            for hit in hits:
                if owner.setdefault(hit, index) != index:
                    raise PlaceAndRouteError(
                        f"request.io.pin_constraints: pin '{hit}' is matched "
                        f"by entries {owner[hit]} and {index}"
                    )


def check_io_pin_constraints(
    io_spec: dict[str, Any] | None, netlist_path: str, hdl_toplevel: str
) -> None:
    """:func:`check_pin_constraints` for a validated ``request.io`` (or none)."""
    if io_spec and io_spec.get("pin_constraints"):
        check_pin_constraints(
            io_spec["pin_constraints"], netlist_top_ports(netlist_path, hdl_toplevel)
        )


def def_pins_preplaced(
    floorplan: dict[str, Any], netlist_path: str, module_name: str
) -> bool:
    """``True`` when ``floorplan`` is ``method: "def"`` and the DEF at its
    ``def_path`` already places every port bit of ``module_name`` (issue
    #8293), so the ``place`` stage has nothing left for ``place_pins``.

    ``def_path`` is read as the very literal the stage script embeds in its
    ``read_def`` call -- never resolved against the request directory -- so
    this decision and the engine's own read always see the same file. Any
    unknown is ``False`` (keep ``place_pins``): a non-``"def"`` method, an
    unreadable DEF or netlist, a DEF without ``DIEAREA``, or a netlist with
    no ports at all.
    """
    if floorplan.get("method") != "def":
        return False
    pins = read_def_pins(floorplan["def_path"])
    ports = netlist_top_ports(netlist_path, module_name)
    if pins is None or not ports:
        return False
    placed = {pin["name"] for pin in pins}
    return all(port in placed for port in ports)


def check_preplaced_pin_constraints(
    floorplan: dict[str, Any],
    io_spec: dict[str, Any] | None,
    netlist_path: str,
    hdl_toplevel: str,
) -> None:
    """Issue #8293: ``io.pin_constraints`` on a DEF that already places every
    port is a request error. That DEF makes the ``place`` stage emit no
    ``set_io_pin_constraint``/``place_pins``, so the constraints could not
    take effect -- and silently ignoring them repeats #2473's failure class.
    """
    if not io_spec or not io_spec.get("pin_constraints"):
        return
    if def_pins_preplaced(floorplan, netlist_path, hdl_toplevel):
        raise PlaceAndRouteError(
            "request.io.pin_constraints cannot apply: the DEF at "
            f"request.floorplan.def_path ('{floorplan['def_path']}') already "
            "places every top-level port, so the 'place' stage runs no "
            "place_pins -- drop io.pin_constraints to continue from that DEF"
        )


def pin_constraint_lines(constraints: list[dict[str, Any]]) -> list[str]:
    """``set_io_pin_constraint`` Tcl, one command per entry; ``[]`` for none."""
    lines: list[str] = []
    for entry in constraints:
        region = EDGE_TO_REGION[entry["edge"]]
        span = entry.get("range_um")
        interval = f"{span[0]:g}-{span[1]:g}" if span else "*"
        names = " ".join(_tcl_word(p) for p in entry["pins"])
        flags = " -group -order" if entry.get("ordered") else ""
        lines.append(
            f"set_io_pin_constraint -pin_names {{{names}}} "
            f"-region {region}:{interval}{flags}"
        )
    return lines


_PPL_0110_RE = re.compile(
    r"PPL-0110\]?\s*Constraint has (?P<pins>\d+) pins?, "
    r"but only (?P<slots>\d+) available slots?"
)


def slot_shortage_hint(
    log: str,
    constraints: list[dict[str, Any]] | None,
    ports: list[str] | None,
) -> str | None:
    """Hint for a failed ``place`` whose log holds ``PPL-0110`` lines, else
    ``None`` (issue #4155).

    OpenROAD's ``PPL-0111`` summary only counts the over-subscribed
    constraints; the useful ``PPL-0110`` line (pins vs. slots) does not name
    the entry. An entry is named only when its glob-expanded pin count equals
    the line's pin count and no other entry does; otherwise the ``PPL-0110``
    line is quoted verbatim.
    """
    found = list(_PPL_0110_RE.finditer(log))
    if not found:
        return None
    parts: list[str] = []
    for match in found:
        want = int(match.group("pins"))
        candidates: list[int] = []
        if constraints and ports is not None:
            for index, entry in enumerate(constraints):
                bits = {hit for pat in entry["pins"] for hit in match_pins(pat, ports)}
                if len(bits) == want:
                    candidates.append(index)
        if len(candidates) == 1:
            parts.append(
                f"io.pin_constraints[{candidates[0]}] has {want} pins but its "
                f"range has only {match.group('slots')} available slots"
            )
        else:
            parts.append(match.group(0))
    return "; ".join(parts) + " -- widen range_um or drop it for those entries"


def _tcl_word(pattern: str) -> str:
    # Inside a braced word `[`/`]` are literal, which is what `a[3]` needs.
    return pattern


def read_def_pins(def_path: str) -> list[dict[str, Any]] | None:
    """Final edge and coordinates of every top-level pin in ``def_path``
    (``[{name, edge, x_um, y_um, layer}]``), or ``None`` when the DEF is
    unreadable or has no ``DIEAREA``."""
    try:
        with open(def_path, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError:
        return None
    units = _UNITS_RE.search(text)
    die = _DIEAREA_RE.search(text)
    if units is None or die is None:
        return None
    scale = int(units.group(1))
    x0, y0, x1, y1 = (int(v) for v in die.groups())
    start = text.find("\nPINS ")
    end = text.find("END PINS", start)
    if start < 0 or end < 0:
        return []
    pins: list[dict[str, Any]] = []
    for block in re.split(r"(?m)^\s*-\s+", text[start:end])[1:]:
        block = "- " + block
        head = _PIN_START_RE.match(block)
        placed = _PIN_PLACED_RE.search(block)
        if head is None or placed is None:
            continue
        layer = _PIN_LAYER_RE.search(block)
        px, py = int(placed.group(1)), int(placed.group(2))
        # Pin geometry is relative to the placed origin; use its centre.
        if layer:
            cx = px + (int(layer.group(2)) + int(layer.group(4))) / 2
            cy = py + (int(layer.group(3)) + int(layer.group(5))) / 2
        else:
            cx, cy = px, py
        dist = {
            "west": abs(px - x0),
            "east": abs(x1 - px),
            "south": abs(py - y0),
            "north": abs(y1 - py),
        }
        pins.append(
            {
                "name": head.group(1).replace("\\", ""),
                "edge": min(dist, key=lambda edge: dist[edge]),
                "x_um": round(cx / scale, 4),
                "y_um": round(cy / scale, 4),
                "layer": layer.group(1) if layer else None,
            }
        )
    return pins


#: Facing edges and the coordinate their pins must share to abut (issue #4156).
_FACING_AXIS = {
    frozenset({"north", "south"}): "x_um",
    frozenset({"east", "west"}): "y_um",
}
#: Largest coordinate difference (um) still reported as ``aligned``.
ABUTMENT_TOLERANCE_UM = 0.01


def pin_abutment(
    constraints: list[dict[str, Any]] | None,
    ports: list[str] | None,
    pins: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Response-side abutment check over ``pins[]`` (issue #4156).

    For each pair of ``io.pin_constraints`` entries on opposite edges, the
    k-th matched port of one is compared with the k-th of the other (ports in
    netlist order): north/south pairs must share ``x_um``, east/west pairs
    ``y_um``. Measurement only -- a mismatch never fails the run. Entries with
    different match counts, or a pin missing from ``pins[]``, are reported
    with ``aligned: null`` and a ``reason`` rather than guessed at.
    """
    if not constraints or ports is None or pins is None:
        return []
    placed = {pin["name"]: pin for pin in pins}
    members = [
        [port for port in ports if any(match_pins(p, [port]) for p in entry["pins"])]
        for entry in constraints
    ]
    results: list[dict[str, Any]] = []
    for i, first in enumerate(constraints):
        for j in range(i + 1, len(constraints)):
            edges = frozenset({first["edge"], constraints[j]["edge"]})
            coord = _FACING_AXIS.get(edges)
            if coord is None:
                continue
            record: dict[str, Any] = {
                "entries": [i, j],
                "shared": coord[0],
                "tolerance_um": ABUTMENT_TOLERANCE_UM,
                "pairs": [],
                "aligned": None,
                "reason": None,
            }
            results.append(record)
            if len(members[i]) != len(members[j]):
                record["reason"] = (
                    f"entries match {len(members[i])} and {len(members[j])} "
                    "ports; cannot pair them"
                )
                continue
            for a, b in zip(members[i], members[j], strict=True):
                if a not in placed or b not in placed:
                    record["reason"] = f"pin '{a if a not in placed else b}' not placed"
                    record["pairs"] = []
                    break
                delta = round(placed[b][coord] - placed[a][coord], 4)
                record["pairs"].append(
                    {
                        "a": a,
                        "b": b,
                        "a_um": placed[a][coord],
                        "b_um": placed[b][coord],
                        "delta_um": delta,
                        "aligned": abs(delta) <= ABUTMENT_TOLERANCE_UM,
                    }
                )
            else:
                record["aligned"] = all(p["aligned"] for p in record["pairs"])
    return results


_COMPONENTS_STMT_RE = re.compile(r"-\s+(\S+)\s+\S+([^;]*);")


def read_def_instance_groups(
    def_path: str, groups: list[dict[str, Any]]
) -> list[dict[str, Any]] | None:
    """Placed-origin bounding box of each ``request.instance_groups`` entry,
    read from the DEF ``COMPONENTS`` section (issue #4344), or ``None`` when
    the DEF is unreadable or has no ``UNITS``.

    Each result is ``{name, matched, bbox, max_extent_um, within_extent}``:
    ``matched`` counts the instances whose name matches any glob of the group;
    ``bbox`` is ``{x_min_um, x_max_um, y_min_um, y_max_um}`` over the *origins*
    of those that are placed (COMPONENTS carries no master size), or ``None``
    when none are; ``within_extent`` is ``None`` unless ``max_extent_um`` was
    given and a ``bbox`` exists.
    """
    try:
        with open(def_path, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError:
        return None
    units = _UNITS_RE.search(text)
    if units is None:
        return None
    scale = int(units.group(1))
    start = text.find("\nCOMPONENTS ")
    end = text.find("END COMPONENTS", start)
    placed: list[tuple[str, int | None, int | None]] = []
    if start >= 0 and end >= 0:
        for name, rest in _COMPONENTS_STMT_RE.findall(text[start:end]):
            at = _PIN_PLACED_RE.search(rest)
            placed.append(
                (
                    name.replace("\\", ""),
                    int(at.group(1)) if at else None,
                    int(at.group(2)) if at else None,
                )
            )
    names = [name for name, _, _ in placed]
    results: list[dict[str, Any]] = []
    for group in groups:
        hits = {
            hit for pattern in group["instances"] for hit in match_pins(pattern, names)
        }
        origins = [
            (x, y)
            for name, x, y in placed
            if name in hits and x is not None and y is not None
        ]
        bbox = None
        if origins:
            xs: list[int] = [x for x, _ in origins if x is not None]
            ys: list[int] = [y for _, y in origins if y is not None]
            bbox = {
                "x_min_um": round(min(xs) / scale, 4),
                "x_max_um": round(max(xs) / scale, 4),
                "y_min_um": round(min(ys) / scale, 4),
                "y_max_um": round(max(ys) / scale, 4),
            }
        bound = group.get("max_extent_um")
        within = None
        if bbox is not None and bound is not None:
            span = max(
                bbox["x_max_um"] - bbox["x_min_um"], bbox["y_max_um"] - bbox["y_min_um"]
            )
            within = span <= bound
        result: dict[str, Any] = {
            "name": group["name"],
            "matched": len(hits),
            "bbox": bbox,
            "max_extent_um": bound,
            "within_extent": within,
        }
        region = group.get("region_um")
        if region is not None:
            result["region_um"] = region
            unmatched = any(not match_pins(pat, names) for pat in group["instances"])
            result["within_region"] = (
                None if unmatched else _within_region(origins, region, scale, hits)
            )
        order = group.get("order")
        if order is not None:
            result["order"] = _measure_order(group["instances"], placed, order, scale)
        results.append(result)
    return results


def _within_region(
    origins: Sequence[tuple[int | None, int | None]],
    region: list[float],
    scale: int,
    hits: set[str],
) -> bool | None:
    """All placed origins inside the (closed) rectangle; ``None`` if no
    member is placed or any matched member is unplaced."""
    if not origins or len(origins) != len(hits):
        return None
    x0, y0, x1, y1 = region
    return all(
        x0 <= x / scale <= x1 and y0 <= y / scale <= y1
        for x, y in origins
        if x is not None and y is not None
    )


def _measure_order(
    members: list[str],
    placed: list[tuple[str, int | None, int | None]],
    order: dict[str, Any],
    scale: int,
) -> dict[str, Any]:
    """Order/pitch of exact-named ``members`` along ``order['axis']``."""
    axis = order["axis"]
    pitch = order.get("pitch_um")
    by_name = {name: (x, y) for name, x, y in placed}
    coords: list[float | None] = []
    for member in members:
        x, y = by_name.get(member, (None, None))
        value = x if axis == "x" else y
        coords.append(None if value is None else value / scale)
    block: dict[str, Any] = {
        "axis": axis,
        "members": list(members),
        "ordered": None,
        "pitch_um_measured": [],
        "pitch_ok": None,
    }
    if pitch is not None:
        block["pitch_um"] = pitch
    known = [c for c in coords if c is not None]
    if len(known) != len(coords):
        return block
    deltas = [round(b - a, 4) for a, b in zip(known, known[1:], strict=False)]
    block["pitch_um_measured"] = deltas
    block["ordered"] = all(d > 0 for d in deltas) or all(d < 0 for d in deltas)
    if pitch is not None:
        block["pitch_ok"] = all(
            abs(abs(d) - pitch) <= ABUTMENT_TOLERANCE_UM for d in deltas
        )
    return block
