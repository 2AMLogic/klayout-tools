"""The stream- and Liberty-side checks on one cell of an I/O library
description, the per-cell orchestration and the library-level policy (issue
#11567).

``feeds`` and ``joins`` through metal and vias only, the Liberty
``pad_current``, the ESD sub-cells under the cell, :func:`load_cell` (which
runs these beside the LEF-side checks of
:mod:`klayout_tools.io_library_cells`), and :func:`check_library_policy`
(once every cell is loaded). What a check decides is documented in
``docs/cli/chip.md`` ("What the loader verifies").

A leaf of the ``klt chip`` verb group: it imports the cell context, the
description vocabulary and the stream extractor.
"""

from __future__ import annotations

from typing import Any

from .io_library_cells import (
    LoadContext,
    check_breaker,
    check_core_terminals,
    check_feed_rail,
    check_landing,
    check_lef,
    check_modes,
    check_rail_pin_uses,
    landing_rule,
)
from .io_library_companion import check_companion
from .io_library_description import (
    CURATED_LIMIT_KIND,
    LIBERTY_LIMIT_KIND,
    PAD_ROLES,
    SIGNAL_ROLES,
    finding,
)
from .io_library_stream import (
    Access,
    cell_nets,
    descendant_names,
    label_names,
    ties_accesses,
)
from .io_library_views import drive_current_ma


def _check_feed_stream(
    ctx: LoadContext,
    cell: dict[str, Any],
    report: dict[str, Any],
    feed_access: Access,
) -> None:
    """One metal-and-via net under both the cell's pad terminal (the bond
    landing, or a split pad's edge access) and the fed rail's core-edge access;
    a layer the conductor model lacks is a finding, since the claim cannot be
    shown."""
    assert ctx.model is not None  # built for every description with a feeds
    name, feeds = cell["name"], cell["feeds"]
    terminal = _terminal_um(report)
    assert terminal is not None  # the caller checks
    landing = (report["bond_layer"], terminal)
    known = ctx.model.by_name()
    unmapped = sorted({a[0] for a in (landing, feed_access) if a[0] not in known})
    if unmapped:
        why = f"cannot be verified, {', '.join(unmapped)} is not a PDK conductor"
    elif ties_accesses(ctx.layout, name, ctx.model, [landing], [feed_access]):
        return
    else:
        why = "is not shown, no metal-and-via path ties the two"
    ctx.findings.append(
        finding(
            "chip.feed_not_in_stream",
            f"cell '{name}': the path from its bond landing to the core-edge "
            f"access of the '{feeds}' rail {why}",
            ("cell", name),
            ("pin", feeds),
        )
    )


def _terminal_um(report: dict[str, Any]) -> list[float] | None:
    """The pad terminal's rectangle inside the cell: a split pad's edge access,
    else the bond landing; ``None`` when neither was found."""
    return report.get("edge_access_um") or report.get("bond_landing_um")


def _check_joins_stream(
    ctx: LoadContext, name: str, joins: list[str], nets: dict
) -> None:
    if any(set(joins) <= n for n in nets.values()):
        return
    present: set[str] = set()
    for labels in nets.values():
        present |= labels
    missing = [rail for rail in joins if rail not in present]
    detail = (
        f"; no labelled conductor for {', '.join(missing)}"
        if missing
        else "; each rail is a separate net"
    )
    ctx.findings.append(
        finding(
            "chip.joins_not_in_stream",
            f"cell '{name}' joins {', '.join(joins)} but the stream shows "
            f"no metal-and-via path tying them{detail}",
            ("cell", name),
            *(("pin", rail) for rail in joins),
        )
    )


def _check_stream(
    ctx: LoadContext,
    cell: dict[str, Any],
    report: dict[str, Any],
    gds_cell: Any,
    feed_access: Access | None,
) -> None:
    """``feeds`` and ``joins`` through metal and vias only."""
    joins = cell.get("joins")
    if joins:
        report["joins"] = joins
    if gds_cell is None:  # already chip.cell_gds_missing
        return
    # No landing or no access is already a finding of its own.
    if feed_access is not None and _terminal_um(report) is not None:
        _check_feed_stream(ctx, cell, report, feed_access)
    if joins:
        assert ctx.model is not None  # built for every description with a joins
        nets = cell_nets(ctx.layout, cell["name"], ctx.model)
        _check_joins_stream(ctx, cell["name"], joins, nets)


def _check_labels(ctx: LoadContext, cell: dict[str, Any], gds_cell: Any) -> None:
    """The declared ``pad_label``/``core_label`` layers carry the terminals."""
    if gds_cell is None:
        return
    pad = cell.get("pad_terminal")
    claims = (
        ("pad_label", ctx.pad_label, [pad] if pad is not None else []),
        ("core_label", ctx.core_label, list(cell.get("core_terminals", ()))),
    )
    for key, layer, terminals in claims:
        if layer is None or not terminals:
            continue
        present = label_names(ctx.layout, cell["name"], layer)
        for terminal in terminals:
            if terminal not in present:
                ctx.findings.append(
                    finding(
                        "chip.label_not_in_stream",
                        f"cell '{cell['name']}' has no text '{terminal}' on the "
                        f"{key} layer {layer[0]}/{layer[1]}",
                        ("cell", cell["name"]),
                        ("pin", terminal),
                    )
                )


def _liberty_limit(
    ctx: LoadContext, name: str, pad_terminal: str | None
) -> dict[str, Any] | None:
    if ctx.liberty is None or pad_terminal is None:
        return None
    value = drive_current_ma(
        ctx.liberty, name, pad_terminal, current_unit_amps=ctx.liberty_unit_amps
    )
    if value is None:
        return None
    return {
        "value_ma": value,
        "source": "liberty",
        "limit_kind": LIBERTY_LIMIT_KIND,
        "corner": ctx.corner,
    }


def _curated_limit(declared: dict[str, Any]) -> dict[str, Any]:
    out = {
        "value_ma": declared["value"],
        "source": "curated",
        "limit_kind": CURATED_LIMIT_KIND,
        "citation": declared["citation"],
    }
    if "corner" in declared:
        out["corner"] = declared["corner"]
    return out


def _check_pad_current(
    ctx: LoadContext,
    cell: dict[str, Any],
    report: dict[str, Any],
    pad_terminal: str | None,
) -> None:
    """Liberty is the limit of record unless a curated one is declared."""
    if cell["role"] not in PAD_ROLES:
        return
    declared = cell.get("pad_current")
    if declared is not None and declared["source"] == "curated":
        report["pad_current"] = _curated_limit(declared)
        return
    liberty = _liberty_limit(ctx, cell["name"], pad_terminal)
    report["pad_current"] = liberty
    if declared is None:
        return
    value = liberty["value_ma"] if liberty else None
    tol = 1e-6 * max(1.0, abs(value)) if value is not None else 0.0
    if value is not None and abs(value - declared["value"]) <= tol:
        return
    read = "absent or not positive" if value is None else f"{value} mA"
    subjects = [("cell", cell["name"])]
    if pad_terminal is not None:
        subjects.append(("pin", pad_terminal))
    ctx.findings.append(
        finding(
            "chip.pad_current_liberty_mismatch",
            f"cell '{cell['name']}' declares pad_current {declared['value']} mA "
            f"from Liberty corner '{ctx.corner}' but its drive_current is {read}",
            *subjects,
        )
    )


def _check_esd(
    ctx: LoadContext, cell: dict[str, Any], report: dict[str, Any], gds_cell: Any
) -> None:
    structures = cell["esd"]["structures"]
    report["esd"] = {"structures": list(structures), "rating": cell["esd"]["rating"]}
    if gds_cell is None or not structures:
        return
    under = descendant_names(ctx.layout, cell["name"])
    for structure in structures:
        if structure not in under:
            ctx.findings.append(
                finding(
                    "chip.esd_structure_not_in_stream",
                    f"cell '{cell['name']}' lists ESD structure '{structure}' "
                    "but its GDS instantiates no such sub-cell",
                    ("cell", cell["name"]),
                )
            )


def load_cell(ctx: LoadContext, cell: dict[str, Any]) -> dict[str, Any]:
    """Load one described cell: verify its claims and build its report."""
    report: dict[str, Any] = {"name": cell["name"], "role": cell["role"]}
    macro, pins, ports = check_lef(ctx, cell["name"], report)
    gds_cell = ctx.layout.cell(cell["name"])
    if gds_cell is None:
        ctx.findings.append(
            finding(
                "chip.cell_gds_missing",
                f"cell '{cell['name']}' has no cell of that name in the stream",
                ("cell", cell["name"]),
            )
        )
    size = report["size_um"]
    width, height = size if size else (None, None)
    lef_pins = pins if macro is not None else None
    check_rail_pin_uses(ctx, cell["name"], pins)
    check_landing(ctx, cell, report, lef_pins, ports)
    check_companion(ctx, landing_rule(ctx, cell), report)
    if cell.get("core_terminals"):
        report["core_terminals"] = check_core_terminals(ctx, cell, height, pins, ports)
    check_modes(ctx, cell, report)
    feed_access = check_feed_rail(ctx, cell, report, lef_pins, ports, height)
    check_breaker(ctx, cell, report, ports, width)
    _check_stream(ctx, cell, report, gds_cell, feed_access)
    _check_labels(ctx, cell, gds_cell)
    _check_pad_current(ctx, cell, report, cell.get("pad_terminal"))
    _check_esd(ctx, cell, report, gds_cell)
    return report


def _check_rail_roles(ctx: LoadContext) -> None:
    for rail in ctx.rail_roles:
        if rail not in ctx.rail_pin_uses:
            ctx.findings.append(
                finding(
                    "chip.rail_unknown",
                    f"rail_roles.{rail} is not a POWER or GROUND LEF pin of any "
                    "described cell",
                    ("pin", rail),
                )
            )


def _check_unused_cell(
    ctx: LoadContext, cells: dict[str, dict[str, Any]], unused: str
) -> None:
    if unused not in cells or cells[unused]["role"] not in SIGNAL_ROLES:
        ctx.findings.append(
            finding(
                "chip.unused_cell_invalid",
                f"unused_cell '{unused}' is not a signal or analog pad cell of "
                "this library",
                ("cell", unused),
            )
        )


def _check_filler_widths(ctx: LoadContext, fillers: list[str]) -> None:
    known = [ctx.widths[f] for f in fillers if f in ctx.widths]
    if any(a < b for a, b in zip(known, known[1:], strict=False)):
        ctx.findings.append(
            finding(
                "chip.filler_policy_invalid",
                "filler_policy.order is not widest first: "
                + ", ".join(
                    f"{f} ({ctx.widths[f]} um)" for f in fillers if f in ctx.widths
                ),
                *(("cell", f) for f in fillers),
            )
        )


def _check_filler_policy(
    ctx: LoadContext, cells: dict[str, dict[str, Any]], order: list[str]
) -> None:
    fillers = []
    for filler in order:
        if filler in cells and cells[filler]["role"] == "filler":
            fillers.append(filler)
            continue
        ctx.findings.append(
            finding(
                "chip.filler_policy_invalid",
                f"filler_policy.order names '{filler}', which is not a "
                "filler cell of this library",
                ("cell", filler),
            )
        )
    _check_filler_widths(ctx, fillers)


def check_library_policy(ctx: LoadContext, description: dict[str, Any]) -> None:
    """The library-level claims: every ``rail_roles`` key is a rail pin
    somewhere, ``unused_cell`` is a signal or analog pad, and the filler
    policy names fillers widest first."""
    _check_rail_roles(ctx)
    cells = {cell["name"]: cell for cell in description["cells"]}
    if "unused_cell" in description:
        _check_unused_cell(ctx, cells, description["unused_cell"])
    if "filler_policy" in description:
        _check_filler_policy(ctx, cells, description["filler_policy"]["order"])


__all__ = ["check_library_policy", "load_cell"]
