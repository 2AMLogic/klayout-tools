"""Delta rows ``klt pex`` builds for measurements an extracted leg did not grade.

The row builders that need only a `klt sim` report live in
:mod:`klayout_tools.pex`; these are the ones that also read what the run
asked of the extracted leg. Split out of ``pex.py`` (file-size ratchet,
#2766). The ``pex`` helpers they share are imported when called, which keeps
module import free of a cycle and keeps selecting a schematic probe from
loading the whole driver (:func:`klayout_tools.pex_sim_evidence._selected_probes`).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from . import pex_net_map
from .pex_sim_evidence import delta_labels


def _unextracted_delta_rows(
    *,
    testbench: str | None = None,
    spec_row_prefix: str | None,
    schematic_report: dict[str, Any],
    failure_message: str | None = None,
    failure_code: str | None = None,
    device_only_leg: bool = False,
    schematic_probes: tuple[str, ...] = (),
    net_map: pex_net_map.NetMaps = pex_net_map.NONE,
) -> list[dict[str, Any]]:
    """Delta rows for a testbench whose *extracted* side never produced a
    response at all (issue #1030's pin-count mismatch, surfaced as a
    :class:`~klayout_tools.sim.SimError`): one row per schematic-side
    ``(corner, measurement)`` with a ``null`` extracted value and ``status:
    "error"``.

    Same row shape as :func:`klayout_tools.pex._build_delta_rows` -- a caller
    still gets a per-corner JSON report naming exactly which rows have no
    trustworthy extracted value, instead of the whole run aborting with only
    a stderr message.
    """
    from .pex import _device_only_fields, _side_error, _side_status

    rows: list[dict[str, Any]] = []
    for corner in schematic_report["corners"]:
        for measurement in corner["measurements"]:
            name = measurement["name"]
            if name in schematic_probes:
                continue
            row = {
                **delta_labels(testbench, spec_row_prefix, name),
                "corner_id": corner["corner_id"],
                "schematic_value": measurement["value"],
                "extracted_value": None,
                "delta_pct": None,
                "status": "error",
                "schematic_status": _side_status(measurement),
                "extracted_status": "error",
                # Issue #3062: the extracted side has no report, so the
                # cause is the failure the caller recorded, if any.
                "error": _side_error(
                    "extracted",
                    None,
                    corner["corner_id"],
                    message=failure_message,
                    code=failure_code,
                ),
            }
            if device_only_leg:
                row.update(_device_only_fields(measurement["value"], None, None))
            rows.append(row)
    net_map.disclose(rows)
    return rows


def _comparison_rows(
    *,
    testbench: str,
    spec_row_prefix: str | None,
    schematic_report: dict[str, Any],
    extracted_report: dict[str, Any],
    device_only_report: dict[str, Any] | None,
    device_only_leg: bool,
    net_map: pex_net_map.NetMaps,
) -> list[dict[str, Any]]:
    """The delta rows of a testbench whose extracted side ran:
    :func:`klayout_tools.pex._build_delta_rows`, then the issue #9560
    additions of ``net_map`` -- each mapped measurement's row says which node
    it compared, and a measurement kept off the extracted leg gets its error
    rows."""
    from .pex import _build_delta_rows

    rows = _build_delta_rows(
        testbench=testbench,
        spec_row_prefix=spec_row_prefix,
        schematic_report=schematic_report,
        extracted_report=extracted_report,
        device_only_report=device_only_report,
        device_only_leg=device_only_leg,
    )
    left_out = net_map.left_out.get("extracted", {})
    if left_out:
        rows.extend(
            _absent_net_rows(
                left_out,
                net_map.declarations,
                schematic_report,
                extracted_report,
                testbench=testbench,
                spec_row_prefix=spec_row_prefix,
                device_only_leg=device_only_leg,
            )
        )
    net_map.disclose(rows)
    return rows


def _absent_net_rows(
    left_out: Mapping[str, tuple[str, ...]],
    declarations: Mapping[str, pex_net_map.Declaration],
    schematic_report: dict[str, Any],
    extracted_report: dict[str, Any],
    *,
    testbench: str,
    spec_row_prefix: str | None,
    device_only_leg: bool,
) -> list[dict[str, Any]]:
    """Issue #9560: one error row per corner for each measurement
    ``left_out`` of the extracted leg, because ``extracted_nets`` maps a
    schematic net to a name that is not a net of the extracted netlist. Same
    row shape as :func:`_unextracted_delta_rows` -- the schematic value is
    kept, the extracted value is ``null`` -- with the message naming the net
    instead of an engine diagnostic that never happened."""
    from .pex import (
        _device_only_fields,
        _index_corner_measurements,
        _side_error,
        _side_status,
    )

    by_corner = _index_corner_measurements(schematic_report)
    corners = dict.fromkeys(
        [*by_corner, *(c["corner_id"] for c in extracted_report["corners"])]
    )
    rows: list[dict[str, Any]] = []
    for corner_id in corners:
        for name, keys in left_out.items():
            measurement = by_corner.get(corner_id, {}).get(name)
            value = measurement["value"] if measurement else None
            row = {
                **delta_labels(testbench, spec_row_prefix, name),
                "corner_id": corner_id,
                "schematic_value": value,
                "extracted_value": None,
                "delta_pct": None,
                "status": "error",
                "schematic_status": _side_status(measurement),
                "extracted_status": "error",
                "error": _side_error(
                    "extracted",
                    None,
                    corner_id,
                    message=declarations[name].absent_message(keys),
                    code=pex_net_map.ABSENT_NET_CODE,
                ),
            }
            if device_only_leg:
                row.update(_device_only_fields(value, None, None))
            rows.append(row)
    return rows


def _measurement_names(
    schematic_report: dict[str, Any],
    extracted_report: dict[str, Any],
    *,
    probes: tuple[str, ...],
    net_map: pex_net_map.NetMaps,
) -> list[str]:
    """``testbenches[].measurement_names``: the extracted leg's own names,
    or the schematic leg's whenever the extracted request left measurements
    out -- schematic probes (issue #6990) or unmappable nets (issue #9560)."""
    left_out = probes or net_map.left_out.get("extracted")
    source = schematic_report if left_out else extracted_report
    return [m["name"] for m in source["measurements"]]
