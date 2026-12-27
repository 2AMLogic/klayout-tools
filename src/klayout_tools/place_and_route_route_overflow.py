"""Route-stage global-route overflow regions (issues #5313, #6949).

Kept out of ``place_and_route.py`` / ``place_and_route_script.py`` (per-file
size ratchet): resolves the ``-congestion_report_file`` path, builds the macro
boxes congestion regions are attributed to, and parses the report. Issue
#6952 adds the failure-path assembly: the congestion evidence a route stage
that exits nonzero leaves behind, exposed as ``PlaceAndRouteError.details``.
Issue #10002 adds the fully-blocked-GCell diagnostic: the segments the global
router assigned to GCells with no capacity on any signal routing layer, named
per net and refused whichever way the engine exited. Issue #10486 names the
macro pin edge behind each of those nets and sums the overflow per edge.
It also composes the floorplan stage's two macro probes (issues #10486 and
#10922), for the stage script, the stage loop and the response's warnings.
The stage loop also records the supply pin stub outcomes (issue #11122).
"""

from __future__ import annotations

import os
from typing import Any

from .place_and_route_base import PlaceAndRouteError
from .place_and_route_layers import RouteLayerSettings
from .place_and_route_macro_gaps import (
    gap_probe_lines,
    macro_gap_fields,
    macro_gap_warnings,
    net_macro_pins,
    pin_net_path,
)
from .place_and_route_macro_halo import _macro_footprint, merge_macro_margins
from .place_and_route_macro_pg_pins import stub_fields
from .place_and_route_macro_pin_tracks import (
    pin_track_fields,
    pin_track_probe_lines,
    pin_track_warnings,
)
from .place_and_route_reports import (
    build_congestion,
    parse_congestion_report_records,
    parse_global_route_congestion,
    rank_overflow_regions,
)

#: Issue #6949: the region frame `overflow_by_region` always carries -- a
#: group with no record reads as all-zero counters, never as a missing key.
OVERFLOW_REGION_NAMES = ("inside_footprint", "keepout_band", "elsewhere")
_OVERFLOW_DIRECTIONS = ("horizontal", "vertical")
_OVERFLOW_GROUP_COUNTERS = (
    "overflow_sum",
    "violation_tile_count",
    "zero_capacity_tile_count",
    "zero_capacity_overflow_sum",
)

#: Issue #10002: the stable identifier of the route-stage diagnostic for net
#: segments the global router assigned to GCells whose capacity is zero on
#: every signal routing layer. It is the route error's ``code`` and precedes
#: the named nets in its message.
BLOCKED_GCELL_CODE = "route_blocked_gcell_overflow"
#: Nets listed in a ``blocked_gcell_segments`` block, worst first.
BLOCKED_GCELL_NETS_TOP_N = 20
#: Nets the message names before pointing at the block for the rest.
_BLOCKED_GCELL_NAMED = 5


def floorplan_probes(
    macros: list[dict[str, Any]],
    route_layers: RouteLayerSettings | None,
    cell_library: str,
    library: dict[str, Any] | None,
) -> list[str]:
    """The macro probes appended to the floorplan script after its
    checkpoint: pin tracks first (issue #10922), then pin gaps (issue
    #10486). The gap probe empties the design, so the read-only one must run
    before it. ``[]`` without macros."""
    return [
        *pin_track_probe_lines(macros),
        *gap_probe_lines(macros, route_layers, cell_library, library),
    ]


def probe(stage: str, completed: Any, macros: list[dict[str, Any]]) -> dict[str, Any]:
    """Read the floorplan's pin tracks, pin gaps and supply stub outcomes
    from ``completed.stdout``. The two probes warn to stderr here, and the
    track probe fails the stage when ``require_pins_on_track`` is set.
    Other stages return ``{}``."""
    return {
        **pin_track_fields(stage, completed, macros),
        **macro_gap_fields(stage, completed),
        **stub_fields(stage, completed),
    }


def probe_warnings(stages: list[dict[str, Any]]) -> list[str]:
    """The response ``warnings`` slice of both probes, from the floorplan
    stage entry a resumed run replays from its record."""
    return [*pin_track_warnings(stages), *macro_gap_warnings(stages)]


def congestion_report_path(output_dir: str, hdl_toplevel: str) -> str:
    """Where the route stage's ``global_route -congestion_report_file`` lands."""
    return os.path.join(output_dir, f"{hdl_toplevel}_route_congestion.rpt")


def _macro_boxes(macros: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Footprint + keep-out margin per macro, for attributing congestion
    regions to macro channels. Macros whose LEF has no ``SIZE`` are skipped
    (no footprint to test against)."""
    boxes: list[dict[str, Any]] = []
    for macro in macros:
        if macro["width_um"] is None or macro["height_um"] is None:
            continue
        margin = merge_macro_margins(macro["halo"], macro.get("keepout"))
        boxes.append(
            {
                "instance": macro["instance"],
                "footprint": _macro_footprint(macro),
                "margin": margin
                or {"left": 0.0, "right": 0.0, "top": 0.0, "bottom": 0.0},
            }
        )
    return boxes


def overflow_by_region(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Group every parsed congestion record by direction and region (issue
    #6949), using the GCell-centre attribution each record already carries
    (``inside_footprint`` wins over any ``keepout_band``; an unattributed
    record is ``elsewhere``). Each record lands in exactly one group -- a
    GCell shared by both directions contributes once per directional record
    -- so sums over all groups are the full-report totals, the denominator
    the worst-20 ``overflow_regions`` sample cannot provide. Zero-capacity
    tiles are counted apart: on them all tracked usage sits over a capacity
    of 0, the floorplan comparison's "how much of the overflow cannot be
    fixed by widening channels" share."""
    groups = {
        direction: {
            region: dict.fromkeys(_OVERFLOW_GROUP_COUNTERS, 0)
            for region in OVERFLOW_REGION_NAMES
        }
        for direction in _OVERFLOW_DIRECTIONS
    }
    for record in records:
        counters = groups[record["direction"]][record["where"] or "elsewhere"]
        counters["overflow_sum"] += record["overflow"]
        counters["violation_tile_count"] += 1
        if record["capacity"] == 0:
            counters["zero_capacity_tile_count"] += 1
            counters["zero_capacity_overflow_sum"] += record["overflow"]
    return groups


def _by_macro_edge(
    blocked: list[dict[str, Any]], macro_pins: dict[str, list[dict[str, Any]]]
) -> list[dict[str, Any]]:
    """Blocked edges and their overflow per macro pin edge (issue #10486),
    worst first. A record counts once for each distinct ``(instance, side)``
    a net on it has a pin on, however many of its nets share that edge."""
    edges: dict[tuple[str, str], dict[str, Any]] = {}
    for record in blocked:
        touched: dict[tuple[str, str], set[str]] = {}
        for net in set(record["nets"]):
            for pin in macro_pins.get(net, ()):
                if pin["side"] is not None:
                    touched.setdefault((pin["instance"], pin["side"]), set()).add(net)
        for key, nets in touched.items():
            entry = edges.setdefault(
                key, {"nets": set(), "edge_count": 0, "overflow_sum": 0}
            )
            entry["nets"] |= nets
            entry["edge_count"] += 1
            entry["overflow_sum"] += record["overflow"]
    return [
        {
            "instance": instance,
            "side": side,
            "net_count": len(entry["nets"]),
            "edge_count": entry["edge_count"],
            "overflow_sum": entry["overflow_sum"],
        }
        for (instance, side), entry in sorted(
            edges.items(), key=lambda item: (-item[1]["overflow_sum"], item[0])
        )
    ]


def blocked_gcell_segments(
    records: list[dict[str, Any]],
    macro_pins: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Summarize directional edges with zero aggregate signal capacity.

    The pinned engine reports the aggregate as ``on Layer -`` (``layer=None``).
    A violation on a named layer cannot establish capacity on the other
    layers. Count each aggregate record once. For each named net, sum the
    overflow of the edges it uses, including overflow shared with other nets.

    ``macro_pins`` (issue #10486) maps a net to the macro pins on it and the
    footprint side each sits on. Each listed net then carries its
    ``macro_pins``, and ``by_macro_edge`` aggregates every blocked record,
    before the list is capped, by the pin edges of its nets. ``None`` -- no
    pin record for this attempt -- leaves both ``null``.
    """
    nets: dict[str, dict[str, Any]] = {}
    blocked = [r for r in records if r["capacity"] == 0 and r["layer"] is None]
    edge_count = 0
    overflow_sum = 0
    for record in blocked:
        edge_count += 1
        overflow_sum += record["overflow"]
        for net in set(record["nets"]):
            entry = nets.setdefault(
                net,
                {
                    "net": net,
                    "edge_count": 0,
                    "edge_overflow_sum": 0,
                    "macros": {"inside_footprint": set(), "keepout_band": set()},
                },
            )
            entry["edge_count"] += 1
            entry["edge_overflow_sum"] += record["overflow"]
            if record["macro"]:
                entry["macros"][record["where"]].add(record["macro"])
    ranked = sorted(
        nets.values(), key=lambda entry: (-entry["edge_overflow_sum"], entry["net"])
    )
    return {
        "edge_count": edge_count,
        "overflow_sum": overflow_sum,
        "net_count": len(ranked),
        "nets": [
            {
                **entry,
                "macros": {
                    where: sorted(names) for where, names in entry["macros"].items()
                },
                "macro_pins": (
                    None if macro_pins is None else macro_pins.get(entry["net"], [])
                ),
            }
            for entry in ranked[:BLOCKED_GCELL_NETS_TOP_N]
        ],
        "by_macro_edge": (
            None if macro_pins is None else _by_macro_edge(blocked, macro_pins)
        ),
    }


def grt_overflow(
    output_dir: str, hdl_toplevel: str, macros: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """The route stage's congestion-report digest (issue #6949), from one
    read of the report: ``overflow_regions`` (the capped worst-N list),
    ``overflow_by_region`` (aggregates over *every* record, computed before
    truncation) and ``blocked_gcell_segments`` (issue #10002). ``None`` when
    the report is absent, unreadable or holds no parsable violation."""
    records = parse_congestion_report_records(
        congestion_report_path(output_dir, hdl_toplevel), _macro_boxes(macros)
    )
    if records is None:
        return None
    macro_pins = net_macro_pins(output_dir, hdl_toplevel, macros)
    return {
        "overflow_regions": rank_overflow_regions(records),
        "overflow_by_region": overflow_by_region(records),
        "blocked_gcell_segments": blocked_gcell_segments(records, macro_pins),
        "null_reasons": {} if macro_pins is not None else _NO_PIN_RECORD,
    }


_NO_REPORT_REASON = (
    "the route exited before `global_route -congestion_report_file` wrote a report"
)
#: Issue #10486: why a macro-bearing attempt has no pin-edge attribution.
_NO_PIN_RECORD = {
    "global_route.blocked_gcell_segments.by_macro_edge": (
        "the route stage wrote no macro pin net record before `global_route`; "
        "`nets[].macro_pins` is null for the same reason"
    )
}


def clear_congestion_report(
    stage: str, output_dir: str, hdl_toplevel: str
) -> str | None:
    """Remove any pre-existing ``*_route_congestion.rpt`` before the route
    stage launches OpenROAD, so a leftover report in a reused output directory
    can never be mistaken for this attempt's evidence (issue #6952). The
    macro pin net record goes with it (issue #10486)."""
    if stage != "route":
        return None
    path = congestion_report_path(output_dir, hdl_toplevel)
    for stale in (path, pin_net_path(output_dir, hdl_toplevel)):
        try:
            os.unlink(stale)
        except FileNotFoundError:
            pass
    return path


def route_failure_congestion(
    stage: str,
    completed: Any,
    output_dir: str,
    hdl_toplevel: str,
    macros: list[dict[str, Any]],
    antenna_repair: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """The congestion evidence a failed route stage left behind, as a
    ``PlaceAndRouteError.details`` payload (issue #6952); ``None`` for any
    other stage, whose error envelope stays byte-identical.

    ``antenna_repair`` (issue #10015), the context of a failure inside the
    route script's antenna-repair loop, is returned alongside as the
    envelope's ``antenna_repair`` key; ``None`` adds nothing.

    ``completed`` is the stage's ``OpenRoadResult``, duck-typed: this helper
    reads only ``completed.stdout``, so any object exposing ``stdout`` serves
    and the parameter stays typed ``Any`` -- no engine import is needed for
    that one attribute.

    The two evidence sources are independent, and each is ``null`` with a
    field-specific reason in ``null_reasons`` when this attempt did not
    produce it while the other's data is still returned: the ``GRT-0096``
    per-layer table parsed from this attempt's captured stdout, and the
    worst overflow regions from the ``-congestion_report_file`` report this
    stage's own script writes -- whose raw location is exposed alongside as
    ``congestion_report_path``. :func:`clear_congestion_report` removes any
    leftover report from an earlier attempt before OpenROAD launches, so
    file presence on disk is this attempt's evidence without cross-clock
    timestamp comparisons. Field names match the success response's
    ``congestion.global_route`` block by construction -- ``build_congestion``
    assembles both -- so a caller diffing a failed attempt against a
    successful one reads the same shape.
    """
    if stage != "route":
        return None
    report_path = congestion_report_path(output_dir, hdl_toplevel)
    produced = os.path.isfile(report_path)
    block = build_congestion(
        global_route=parse_global_route_congestion(completed.stdout or ""),
        completeness=None,
        placement={},
        detailed={},
        overflow=(grt_overflow(output_dir, hdl_toplevel, macros) if produced else None),
    )
    global_route = block["global_route"]
    reasons = {
        key: reason
        for key, reason in block["null_reasons"].items()
        if key.startswith("global_route.")
    }
    details = _congestion_details(
        global_route, reasons, report_path if produced else None
    )
    if antenna_repair is not None:
        details["antenna_repair"] = antenna_repair
    return details


def _congestion_details(
    global_route: dict[str, Any], reasons: dict[str, str], report_path: str | None
) -> dict[str, Any]:
    """A ``PlaceAndRouteError.details`` payload: ``congestion.global_route``
    with the raw report location, and the reasons for its null fields."""
    global_route = dict(global_route)
    global_route["congestion_report_path"] = report_path
    reasons = dict(reasons)
    if report_path is None:
        reasons["global_route.congestion_report_path"] = _NO_REPORT_REASON
    return {"congestion": {"global_route": global_route, "null_reasons": reasons}}


def blocked_gcell_hint(block: dict[str, Any]) -> str:
    """Name the worst nets and distinguish available detail from omitted nets."""
    shown = []
    for entry in block["nets"][:_BLOCKED_GCELL_NAMED]:
        details = [
            f"{entry['edge_count']} edge(s)",
            f"edge overflow {entry['edge_overflow_sum']}",
        ]
        macros = entry["macros"]
        if macros["inside_footprint"]:
            details.append(f"inside {', '.join(macros['inside_footprint'])}")
        if macros["keepout_band"]:
            details.append(f"in keep-out band of {', '.join(macros['keepout_band'])}")
        shown.append(f"{entry['net']} ({', '.join(details)})")
    extra = len(block["nets"]) - len(shown)
    omitted = block["net_count"] - len(block["nets"])
    if extra:
        shown.append(f"{extra} more in congestion.global_route.blocked_gcell_segments")
    if omitted:
        shown.append(f"{omitted} omitted from the detail list")
    named = "; ".join(shown) or "the engine named no nets"
    # Issue #10486: the pin edges those nets leave from name the undersized gap.
    pin_edges = "; ".join(
        f"{edge['instance']}.{edge['side']} ({edge['net_count']} net(s), "
        f"overflow {edge['overflow_sum']})"
        for edge in (block.get("by_macro_edge") or [])[:_BLOCKED_GCELL_NAMED]
    )
    return (
        f"{BLOCKED_GCELL_CODE}: {block['edge_count']} blocked edge(s), "
        f"{block['net_count']} named net(s). These edges have zero capacity on "
        f"every signal routing layer: {named}. "
        + (f"Their macro pins sit on {pin_edges}. " if pin_edges else "")
        + "`route_allow_congestion` cannot waive it."
    )


def _with_blocked_edges(block: dict[str, Any] | None) -> dict[str, Any] | None:
    """Return the diagnostic only when there is a blocked edge."""
    return block if block and block["edge_count"] else None


def blocked_gcell_failure(
    message: str, details: dict[str, Any] | None
) -> tuple[str, str | None]:
    """``(message, code)`` for a route stage that exited nonzero (issue
    #10002). Its evidence holds segments through fully blocked GCells when the
    report says so: the message then ends in the clause naming the nets and
    the code is :data:`BLOCKED_GCELL_CODE`, whatever engine error it was
    raised under -- ``GRT-0116`` reads as generic congestion otherwise. A
    report with only ordinary overflow, or none at all, changes nothing."""
    congestion = (details or {}).get("congestion") or {}
    block = _with_blocked_edges(
        (congestion.get("global_route") or {}).get("blocked_gcell_segments")
    )
    if block is None:
        return message, None
    return f"{message} -- {blocked_gcell_hint(block)}", BLOCKED_GCELL_CODE


def route_stage_failure(
    message: str, details: dict[str, Any] | None
) -> PlaceAndRouteError:
    """The error for a route stage that exited nonzero: the engine's message
    with the congestion evidence, plus -- when that evidence holds segments
    through fully blocked GCells -- the clause naming them and
    :data:`BLOCKED_GCELL_CODE` (issue #10002)."""
    message, code = blocked_gcell_failure(message, details)
    return PlaceAndRouteError(message, code=code, details=details)


def refuse_blocked(
    congestion: dict[str, Any], output_dir: str, hdl_toplevel: str
) -> None:
    """Fail a route stage that exited ``0`` while its report holds segments
    through fully blocked GCells (issue #10002).

    Only ``route_allow_congestion`` reaches here: the engine continues past
    residual overflow, and the detailed router cannot legalize a segment in
    a GCell with no capacity on any layer -- it routes over the macro
    obstruction or leaves the net open. So the stage fails here, before the
    corner sweep spends a session on a route that cannot ship, with the
    named diagnostic and the same congestion evidence shape a failed stage
    returns. A clean report, or one with only ordinary overflow, passes.
    """
    global_route = congestion["global_route"]
    block = _with_blocked_edges(global_route.get("blocked_gcell_segments"))
    if block is None:
        return
    reasons = {
        key: reason
        for key, reason in congestion["null_reasons"].items()
        if key.startswith("global_route.")
    }
    raise PlaceAndRouteError(
        "openroad 'route' stage failed: the engine exited 0 but global routing "
        f"used {block['edge_count']} fully blocked GCell edge(s) -- "
        f"{blocked_gcell_hint(block)}",
        code=BLOCKED_GCELL_CODE,
        details=_congestion_details(
            global_route, reasons, congestion_report_path(output_dir, hdl_toplevel)
        ),
    )


def record_corner_failure(entry: dict[str, Any], exc: PlaceAndRouteError) -> None:
    """Attach failure evidence while preserving the corner's metadata."""
    entry.update(status="failed", error=str(exc))
    if exc.code is not None:
        entry["error_code"] = exc.code
    if exc.job_id is not None:
        entry["job_id"] = exc.job_id
    for key, value in (exc.details or {}).items():
        # Only the exception attributes can supply these optional fields.
        if key not in ("error_code", "job_id"):
            entry.setdefault(key, value)
