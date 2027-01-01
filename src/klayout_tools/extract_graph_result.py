"""Select the per-net matrix or retained mesh after graph admission."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .extract_graph_terminals import terminal_details
from .extract_network_mapping import (
    _grouped_terminal_mismatch,
    _map_extracted_terminals,
    _pair_ownership_mismatch,
    _with_selected_resistance,
)
from .extract_resistance_split import split_report

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from .extract_graph_admission import PortGrouping
    from .extract_graph_terminals import ResistorEnds
    from .extract_mesh_network import MeshCandidate
    from .extract_network_mapping import PortOwner, TerminalMapping
    from .extract_resistance_graph import PortInput, ResistanceGraph


def graph_port_result(
    graph: ResistanceGraph,
    grouping: PortGrouping | None,
    ports: list[PortInput],
    owners: list[PortOwner],
    ends: ResistorEnds,
    *,
    mesh: MeshCandidate | None,
    dbu: float,
    legacy_ohm: float,
    device_count: int,
    external_pins: int,
    unattached_plates: int,
    device_to_pin: bool,
    pin_required: bool,
) -> tuple[dict[str, Any], list[PortOwner]]:
    """Keep the admitted port ordering for both measurements and card mapping."""
    from .extract_resistance_graph import terminal_resistance_matrix

    reported = list(graph.diagnostics)
    retained = mesh is not None and mesh.retain(graph)
    if retained:
        status = graph.status
        names = tuple(name for name, _ in graph.terminals)
        measurements: dict[str, Any] = {
            "pair_matrix_status": "omitted_for_mesh",
            "pair_resistance_ohm": [],
            "pair_sheet_resistance_ohm": [],
            "pair_cut_resistance_ohm": [],
        }
    else:
        matrix = terminal_resistance_matrix(graph, dbu=dbu)
        status, names = matrix.status, matrix.terminals
        measurements = {
            "pair_resistance_ohm": [list(row) for row in matrix.pair_resistance_ohm],
            **split_report(matrix),
        }
        if graph.status == "ok":
            reported.extend(matrix.diagnostics)
    grouped = grouping is not None and len(grouping.ports) < len(ports)
    if grouping is not None and grouping.owners is not None:
        owners = list(grouping.owners)
    mismatch = _attachment_check(
        names,
        owners,
        grouped,
        device_to_pin,
        device_count,
        external_pins,
        unattached_plates if status == "ok" else 0,
        retained or pin_required,
    )
    diagnostics = [
        {"code": d.code, "message": d.message, "detail": d.detail} for d in reported
    ]
    if mesh is not None and mismatch and status in ("ok", "skipped"):
        diagnostics.append(
            {
                "code": "terminal_mismatch",
                "message": "graph attachments do not match the card terminals and pins",
                "detail": {
                    "stage": "graph_attachment",
                    "check": mismatch,
                    "card_terminals": device_count,
                    "external_pins": external_pins,
                    "graph_ports": len(names),
                    "unattached_plates": unattached_plates,
                },
            }
        )
    report = {
        "status": status,
        "terminals": list(names),
        **measurements,
        "terminal_details": terminal_details(
            names, ports if grouping is None else grouping.ports, ends
        ),
        "legacy_resistance_ohm": legacy_ohm,
        "nodes": len(graph.nodes),
        "edges": len(graph.edges),
        "diagnostics": sorted(diagnostics, key=lambda d: (d["code"], d["message"])),
    }
    return _with_selected_resistance(
        report, terminal_mismatch=mismatch is not None
    ), owners


def _attachment_check(
    names: tuple[str, ...],
    owners: list[PortOwner],
    grouped: bool,
    device_to_pin: bool,
    device_count: int,
    external_pins: int,
    unattached_plates: int,
    needs_pins: bool,
) -> str | None:
    if unattached_plates:
        return "unattached_plate"
    if len(names) == 2 and _pair_ownership_mismatch(owners):
        return "pair_ownership"
    if needs_pins and external_pins != sum(name.startswith("pin:") for name in names):
        return "external_pin_count"
    if (grouped or (device_to_pin and len(names) == 2)) and _grouped_terminal_mismatch(
        names, owners, device_count, external_pins
    ):
        return "grouped_terminal_count"
    return None


def map_report_terminals(
    report: dict[str, Any],
    refs: list[Any],
    owners: Sequence[PortOwner],
    external_pins: int,
    *,
    max_pins: int = 1,
    unverified: Sequence[tuple[int, int]] = (),
) -> tuple[TerminalMapping | None, str | None]:
    """Keep mapping refusals on the graph whose ports were tested."""
    detail: dict[str, Any] = {}
    mapping, reason = _map_extracted_terminals(
        report["terminals"],
        refs,
        owners,
        external_pins,
        max_pins=max_pins,
        unverified=unverified,
        detail=detail,
    )
    if reason is not None:
        record_refusal(report, reason, "terminal_mapping", detail)
    return mapping, reason


def record_refusal(
    report: dict[str, Any], reason: str, stage: str, detail: dict[str, Any]
) -> None:
    diagnostics = report.setdefault("diagnostics", [])
    diagnostics.append(
        {
            "code": reason,
            "message": f"{stage} refused the network",
            "detail": {"stage": stage, **detail},
        }
    )
    diagnostics.sort(key=lambda d: (d["code"], d.get("message", "")))


def network_written_report(
    graph: Mapping[str, Any],
    *,
    emit_selected_resistance: bool,
    reduced: bool,
    resistor_count: int | None,
    fallback_reason: str | None,
) -> dict[str, Any]:
    """The additive ``resistance_graph.network`` block for one net (present
    only when the emission mode is on): which network the written netlist
    carried and, for anything but ``reduced``, why not.

    ``scalar`` is the two-terminal graph net whose
    ``selected_resistance_ohm`` issue #4037's ``emit_selected_resistance``
    writes; ``reduced`` is this issue's terminal network; every other net is
    ``legacy`` with a reason -- the emission-time token
    (``terminal_mismatch`` / ``singular_system`` / ``mom_rlc_override`` /
    ``parasitic_variant``) when the mode itself caused the fallback, else
    the net's established fallback vocabulary (first ``unsupported``
    diagnostic code, else ``resistance_source_reason``)."""
    written = "reduced" if reduced else "legacy"
    if not reduced and graph.get("resistance_source") == "graph":
        written = "scalar" if emit_selected_resistance else "legacy"
    if fallback_reason is None and written == "legacy":
        fallback_reason = _legacy_fallback_reason(graph)
    return {
        "written": written,
        "resistor_count": resistor_count if reduced else None,
        "fallback_reason": fallback_reason,
    }


def _legacy_fallback_reason(graph: Mapping[str, Any]) -> str | None:
    """Why a non-reduced net kept the legacy network, in the established
    vocabulary: the first diagnostic ``code`` for an ``unsupported`` graph
    (``klt extract`` sorts them by code, so this is deterministic), else the
    graph's own ``resistance_source_reason``."""
    if graph.get("status") == "unsupported":
        for diagnostic in graph.get("diagnostics") or []:
            code = diagnostic.get("code") if isinstance(diagnostic, dict) else None
            if code:
                return str(code)
    return graph.get("resistance_source_reason")
