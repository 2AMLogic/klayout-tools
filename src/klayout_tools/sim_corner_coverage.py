"""``environment.corner_coverage`` for ``klt sim``'s corner-sweep report.

Split out of :mod:`klayout_tools.sim_environment_report` (size ratchet,
#2766), which re-exports the names ``sim.py`` imports. The helper shares the
PDK's per-flavour classification with the sweep report (#5663).
"""

from __future__ import annotations

from typing import Any

from .pdk import PdkNotFoundError, list_corners


def _corner_process_sections(corner_points: list[Any]) -> list[str]:
    """List process sections in sweep order for coverage and Monte Carlo reports."""
    return [
        name
        for point in corner_points
        for name in (
            point.process_sections
            if point.process_sections is not None
            else ([point.process] if point.process else [])
        )
    ]


def corner_coverage_environment(
    request: dict[str, Any], corner_points: list[Any]
) -> dict[str, Any]:
    """Report typical and unknown device flavours at requested non-typical corners.

    Use :func:`klayout_tools.pdk.list_corners`'s classification (#3794, #5663).
    Each section lists proven typical flavours in ``unmoved_devices`` and
    inconclusive ones in ``unknown_devices``. Omit empty lists, empty sections,
    and the whole fragment when no PDK data or reportable sections remain.
    """
    models = request.get("models") or {}
    if not (models.get("pdk") or models.get("pdk_root")):
        return {}
    process_sections = list(dict.fromkeys(_corner_process_sections(corner_points)))
    if not process_sections:
        return {}
    try:
        report = list_corners(variant=models.get("pdk"), root=models.get("pdk_root"))
    except PdkNotFoundError:
        return {}
    by_corner = {entry["corner"]: entry for entry in report["corners"]}
    entries: list[dict[str, Any]] = []
    for name in process_sections:
        corner = by_corner.get(name)
        if corner is None:
            continue
        devices = [
            device
            for section in corner["sections"]
            for device in section.get("devices", [])
        ]
        if not devices:
            continue
        entry = _corner_coverage_entry(name, devices)
        if entry is not None:
            entries.append(entry)
    if not entries:
        return {}
    return {"corner_coverage": {"pdk": report["pdk"], "sections": entries}}


def _corner_coverage_entry(
    name: str, devices: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """One ``corner_coverage.sections[]`` row, or ``None`` when it must be
    omitted (the typical section, or nothing to report either way)."""
    unmoved = [d["flavour"] for d in devices if d["skew"] == "typical"]
    unknown = [d["flavour"] for d in devices if d["skew"] == "unknown"]
    if name == "typical" or not (unmoved or unknown):
        return None
    entry: dict[str, Any] = {"process": name}
    if unmoved:
        entry["unmoved_devices"] = unmoved
    if unknown:
        entry["unknown_devices"] = unknown
    return entry
