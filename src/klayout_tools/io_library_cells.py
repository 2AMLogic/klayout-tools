"""The LEF-side checks on one cell of an I/O library description (issue #11567).

One function per concern, each appending to the shared ``findings`` list and
returning the fragment of the cell's report it owns: the LEF macro, the rail
pins' ``USE``, the bond landing, the core terminals and their core-edge
access, the modes, the feed rail and the breaker's rails. What a check
decides is documented in ``docs/cli/chip.md`` ("What the loader verifies").
:func:`load_cell` in :mod:`klayout_tools.io_library_cell_facts` runs these
with the stream-side checks for one cell; :class:`LoadContext` is what they
share.

A leaf of the ``klt chip`` verb group: it imports the description vocabulary
and nothing of the loader's other halves.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .io_library_description import SUPPLY_ROLES, finding
from .io_library_stream import ConductorModel
from .lef_header import parse_lef_macro_pin_ports

Probe = tuple[str, tuple[int, int], float, float]


@dataclass
class LoadContext:
    """Everything the per-cell checks share, built once per load."""

    macros: dict[str, dict[str, Any]]
    headers: dict[str, str]
    layout: Any
    rail_roles: dict[str, str]
    default_landing: dict[str, Any]
    model: ConductorModel | None = None
    liberty: Any = None
    liberty_unit_amps: float = 0.0
    corner: str | None = None
    findings: list[dict[str, Any]] = field(default_factory=list)
    widths: dict[str, float] = field(default_factory=dict)
    rail_pin_uses: dict[str, str] = field(default_factory=dict)


def _on_core_edge(
    boxes: list[dict[str, Any]], height: float | None
) -> list[dict[str, Any]]:
    """``boxes`` that touch the core-facing edge (``y1`` equals the LEF ``SIZE``
    height); none when the height is unknown."""
    if height is None:
        return []
    return [box for box in boxes if box["bbox_um"][3] == height]


def check_lef(
    ctx: LoadContext, name: str, report: dict[str, Any]
) -> tuple[dict | None, dict, dict]:
    """The cell's LEF macro header, its pins by name and its pin ports."""
    macro = ctx.macros.get(name)
    if macro is None:
        ctx.findings.append(
            finding(
                "chip.cell_lef_missing",
                f"cell '{name}' has no LEF macro",
                ("cell", name),
            )
        )
        report.update(size_um=None, site=None, symmetry=[], pins=[])
        return None, {}, {}
    report["size_um"] = [macro["width_um"], macro["height_um"]]
    report["site"] = macro["site"]
    report["symmetry"] = list(macro["symmetry"])
    report["pins"] = [
        {"name": p["name"], "direction": p["direction"], "use": p["use"]}
        for p in macro["pins"]
    ]
    if macro["width_um"] is not None:
        ctx.widths[name] = macro["width_um"]
    pins = {p["name"]: p for p in macro["pins"]}
    ports = parse_lef_macro_pin_ports(ctx.headers[name]).get(name, {})
    return macro, pins, ports


def check_rail_pin_uses(
    ctx: LoadContext, name: str, pins: dict[str, dict[str, Any]]
) -> None:
    """Every rail pin's LEF ``USE`` must agree with ``rail_roles``."""
    for rail, pin in pins.items():
        if pin["use"] not in ("POWER", "GROUND") or rail not in ctx.rail_roles:
            continue
        ctx.rail_pin_uses.setdefault(rail, pin["use"])
        expected = "POWER" if ctx.rail_roles[rail] == "power" else "GROUND"
        if pin["use"] != expected:
            ctx.findings.append(
                finding(
                    "chip.rail_role_mismatch",
                    f"rail_roles.{rail} is '{ctx.rail_roles[rail]}' but cell "
                    f"'{name}' declares its pin {rail} USE {pin['use']}",
                    ("cell", name),
                    ("pin", rail),
                )
            )


def check_landing(
    ctx: LoadContext,
    cell: dict[str, Any],
    report: dict[str, Any],
    pins: dict[str, dict[str, Any]],
    ports: dict[str, list[dict[str, Any]]],
) -> None:
    pad_terminal = cell.get("pad_terminal")
    if pad_terminal is None or not pins:
        return
    if pad_terminal not in pins:
        ctx.findings.append(
            finding(
                "chip.pad_terminal_unknown",
                f"cell '{cell['name']}' pad_terminal '{pad_terminal}' is not a LEF pin",
                ("cell", cell["name"]),
                ("pin", pad_terminal),
            )
        )
        return
    rule = cell.get("bond_landing") or ctx.default_landing
    matched = _landing_rectangles(ports.get(pad_terminal, []), rule)
    if len(matched) != 1:
        ctx.findings.append(
            finding(
                "chip.pad_access_ambiguous",
                f"cell '{cell['name']}' pin '{pad_terminal}': bond "
                "landing rule "
                f"({rule['layer']}, sides >= {rule['min_side_um']} um) "
                f"matches {len(matched)} rectangles, expected exactly 1",
                ("cell", cell["name"]),
                ("pin", pad_terminal),
            )
        )
        return
    box = matched[0]["bbox_um"]
    report["bond_landing_um"] = list(box)
    report["bond_center_um"] = [(box[0] + box[2]) / 2, (box[1] + box[3]) / 2]
    report["bond_layer"] = rule["layer"]


def _landing_rectangles(
    boxes: list[dict[str, Any]], rule: dict[str, Any]
) -> list[dict[str, Any]]:
    side = rule["min_side_um"]
    return [
        box
        for box in boxes
        if box["layer"] == rule["layer"]
        and box["bbox_um"][2] - box["bbox_um"][0] >= side
        and box["bbox_um"][3] - box["bbox_um"][1] >= side
    ]


def check_core_terminals(
    ctx: LoadContext,
    cell: dict[str, Any],
    height: float | None,
    pins: dict[str, dict[str, Any]],
    ports: dict[str, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    name = cell["name"]
    out: list[dict[str, Any]] = []
    for terminal in cell.get("core_terminals", ()):
        pin = pins.get(terminal)
        if pin is None or pin["use"] != "SIGNAL":
            ctx.findings.append(
                finding(
                    "chip.core_terminal_not_signal",
                    f"cell '{name}' core_terminal '{terminal}' is "
                    + (
                        "not a LEF pin"
                        if pin is None
                        else f"a USE {pin['use']} pin, not SIGNAL"
                    ),
                    ("cell", name),
                    ("pin", terminal),
                )
            )
            continue
        access = _on_core_edge(ports.get(terminal, []), height)
        if not access:
            ctx.findings.append(
                finding(
                    "chip.pad_access_ambiguous",
                    f"cell '{name}' core terminal '{terminal}' has no "
                    f"rectangle on the core-facing edge (y = {height} um)",
                    ("cell", name),
                    ("pin", terminal),
                )
            )
            continue
        out.append(
            {
                "name": terminal,
                "direction": pin["direction"],
                "layer": access[0]["layer"],
                "access_um": list(access[0]["bbox_um"]),
            }
        )
    return out


def check_modes(ctx: LoadContext, cell: dict[str, Any], report: dict[str, Any]) -> None:
    modes = cell.get("modes", {})
    if not modes:
        return
    report["modes"] = modes
    declared = set(cell.get("core_terminals", ()))
    for io_type, mode in modes.items():
        for terminal in (mode["data_terminal"], *mode["ties"]):
            if terminal not in declared:
                ctx.findings.append(
                    finding(
                        "chip.mode_terminal_unknown",
                        f"cell '{cell['name']}' mode '{io_type}' names "
                        f"'{terminal}', which is not one of its core_terminals",
                        ("cell", cell["name"]),
                        ("pin", terminal),
                    )
                )


def _feed_problems(
    ctx: LoadContext,
    cell: dict[str, Any],
    feeds: str,
    pins: dict[str, dict[str, Any]],
) -> list[str]:
    """What is wrong with a supply pad's ``feeds`` rail, in words."""
    problems = []
    if feeds not in ctx.rail_roles:
        problems.append(f"'{feeds}' is not a rail_roles key")
    elif ctx.rail_roles[feeds] != cell["role"]:
        problems.append(
            f"rail_roles.{feeds} is '{ctx.rail_roles[feeds]}' but the cell's "
            f"role is '{cell['role']}'"
        )
    if not pins:  # no LEF macro: nothing more to say about the pin
        return problems
    pin = pins.get(feeds)
    if pin is None:
        problems.append(f"'{feeds}' is not a LEF pin of the cell")
    else:
        expected = "POWER" if cell["role"] == "power" else "GROUND"
        if pin["use"] != expected:
            problems.append(f"its pin {feeds} is USE {pin['use']}, not {expected}")
    return problems


def check_feed_rail(
    ctx: LoadContext,
    cell: dict[str, Any],
    report: dict[str, Any],
    pins: dict[str, dict[str, Any]],
    ports: dict[str, list[dict[str, Any]]],
    height: float | None,
) -> tuple[str, list[float]] | None:
    """The fed rail of a supply pad: a ``rail_roles`` key of the cell's own
    role, a LEF pin reaching the core edge. Returns ``(layer, access box)``
    of that rectangle, for the stream check."""
    if cell["role"] not in SUPPLY_ROLES:
        return None
    name = cell["name"]
    feeds = cell.get("feeds")
    if feeds is None:
        ctx.findings.append(
            finding(
                "chip.feed_rail_invalid",
                f"cell '{name}' is a {cell['role']} pad but names no feeds rail",
                ("cell", name),
            )
        )
        return None
    report["feeds"] = feeds
    problems = _feed_problems(ctx, cell, feeds, pins)
    if problems:
        ctx.findings.append(
            finding(
                "chip.feed_rail_invalid",
                f"cell '{name}' feeds '{feeds}': " + "; ".join(problems),
                ("cell", name),
                ("pin", feeds),
            )
        )
        return None
    if not pins:
        return None
    reaching = _on_core_edge(ports.get(feeds, []), height)
    if not reaching:
        ctx.findings.append(
            finding(
                "chip.pad_access_ambiguous",
                f"cell '{name}' fed rail '{feeds}' has no rectangle on the "
                f"core-facing edge (y = {height} um)",
                ("cell", name),
                ("pin", feeds),
            )
        )
        return None
    box = reaching[0]["bbox_um"]
    report["feed_access_um"] = list(box)
    return reaching[0]["layer"], box


def _crossing_rails(
    ports: dict[str, list[dict[str, Any]]], width: float | None
) -> set[str]:
    """Rails whose LEF pin touches both side edges of the cell."""
    crossing = set()
    for rail, boxes in ports.items():
        left = any(box["bbox_um"][0] <= 0 for box in boxes)
        right = width is not None and any(box["bbox_um"][2] >= width for box in boxes)
        if left and right:
            crossing.add(rail)
    return crossing


def check_breaker(
    ctx: LoadContext,
    cell: dict[str, Any],
    report: dict[str, Any],
    ports: dict[str, list[dict[str, Any]]],
    width: float | None,
) -> None:
    if cell["role"] != "breaker":
        return
    for key in ("breaks", "keeps"):
        if key in cell:
            report[key] = cell[key]
    crossing = _crossing_rails(ports, width)
    breaks = set(cell.get("breaks", ()))
    keeps = set(cell.get("keeps", ()))
    wrong = sorted((keeps - crossing) | (breaks & crossing))
    unclassified = sorted(set(ctx.rail_roles) - breaks - keeps)
    both = sorted(breaks & keeps)
    if not (wrong or unclassified or both):
        return
    details = []
    if wrong:
        said = ", ".join(
            f"'{r}' {'crosses' if r in crossing else 'does not cross'}" for r in wrong
        )
        details.append(f"the LEF says {said}")
    if unclassified:
        details.append("unclassified: " + ", ".join(f"'{r}'" for r in unclassified))
    if both:
        details.append("both broken and kept: " + ", ".join(f"'{r}'" for r in both))
    ctx.findings.append(
        finding(
            "chip.breaker_rail_mismatch",
            f"breaker '{cell['name']}' breaks/keeps disagree with its LEF: "
            + "; ".join(details),
            ("cell", cell["name"]),
            *(("pin", r) for r in wrong + unclassified + both),
        )
    )


__all__ = [
    "LoadContext",
    "Probe",
    "check_breaker",
    "check_core_terminals",
    "check_feed_rail",
    "check_landing",
    "check_lef",
    "check_modes",
    "check_rail_pin_uses",
]
