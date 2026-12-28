"""Detailed-route pass artifacts and authoritative final DRC metrics."""

from __future__ import annotations

import json
import os
import re
import tempfile
from typing import Any

from .place_and_route_base import (
    _ANTENNA_CANDIDATES_BEGIN,
    _ANTENNA_CANDIDATES_END,
    _ANTENNA_REPAIR_PASS_LINE,
)

# The routing completeness block lives in ``place_and_route_completeness``;
# its public names stay importable from here for the route script, the flow
# and the tests that read them.
from .place_and_route_completeness import _NO_PIN_SHAPES
from .place_and_route_completeness import (
    ROUTING_COMPLETENESS_BEGIN as ROUTING_COMPLETENESS_BEGIN,
)
from .place_and_route_completeness import (
    ROUTING_COMPLETENESS_END as ROUTING_COMPLETENESS_END,
)
from .place_and_route_completeness import (
    parse_routing_completeness as parse_routing_completeness,
)
from .place_and_route_completeness import (
    routing_completeness_lines as routing_completeness_lines,
)
from .place_and_route_detour import detour_congestion
from .place_and_route_pin_access import PinAccessSettings
from .place_and_route_progress import route_operation_lines

# Supports both TritonRoute's inline ``on Layer Metal2`` and its multiline
# ``Layer: met1`` spelling. Retain all four identity fields: two violations
# at the same coordinates can still differ in type, source, or layer.
_DRC_RECORD = re.compile(
    r"([^\n]+)\n\s*srcs:\s*(.*?)\s*bbox\s*=\s*(.*?)"
    r"\s*(?:on Layer\s+|Layer:\s*)(\S+)",
    re.DOTALL,
)


def detailed_route_lines(
    output_dir: str,
    top: str,
    seed: int,
    pass_index: int,
    final_pass: int,
    *,
    pin_access: PinAccessSettings | None = None,
) -> list[str]:
    """Keep the historical paths for the final pass, isolate earlier passes.

    Delete this pass's artifacts first: rerunning the same request must not
    append yesterday's violations to today's report. Nonfinal metrics use
    OpenROAD's metrics-stage formatter so their counters cannot collide with
    the final pass's unqualified keys (including the entire iteration series).
    The pre-repair antenna check names candidates for the upcoming repair and
    attributes its net and pin counts to the detailed route it just measured.
    API: OpenROAD src/utl/include/utl/Logger.h, log_metric / metrics_stages_.
    ``pin_access`` (issue #10349) appends ``request.route_pin_access``'s
    arguments after the seed, so the report and maze paths keep their
    positions for the parsers that index them. The ``detailed_route`` call
    itself sits between flushed boundaries (issue #11564).
    """
    suffix = "" if pass_index == final_pass else f"_pass_{pass_index}"
    drc_report = os.path.join(output_dir, f"{top}_route{suffix}_drc.rpt")
    maze_log = os.path.join(output_dir, f"{top}_route{suffix}_maze.log")
    lines = [f"file delete -force {drc_report} {maze_log}"]
    if pass_index != final_pass:
        lines.append(f'utl::push_metrics_stage "route_pass:{pass_index}__{{}}"')
    lines += route_operation_lines(
        f"detailed_route:{pass_index}",
        [
            f"detailed_route -output_drc {drc_report} -output_maze {maze_log} "
            f"-or_seed {seed}{pin_access.tcl_flags() if pin_access else ''}"
        ],
    )
    if pass_index != final_pass:
        repair_pass = _ANTENNA_REPAIR_PASS_LINE.format(
            index=pass_index + 1, count=final_pass
        )
        lines.extend(
            [
                f'puts "{_ANTENNA_CANDIDATES_BEGIN}"',
                f'puts "{repair_pass}"',
                "check_antennas -verbose",
                f'puts "{_ANTENNA_CANDIDATES_END}"',
                "utl::pop_metrics_stage",
            ]
        )
    return lines


def count_route_drc_violations(drc_report_path: str) -> int | None:
    """Count distinct complete (type, sources, bbox, layer) records.

    OpenROAD can repeat a violation even within a single detailed-route pass
    (#2089). Header counts therefore overstate distinct sites. Incomplete
    records are counted individually, never collapsed on insufficient evidence.
    An empty report means zero; an unreadable report means unknown (None).
    Earlier passes must be isolated by the producer: deduplication alone cannot
    discard a distinct violation that was fixed before the final pass.
    """
    try:
        with open(drc_report_path, encoding="utf-8") as handle:
            content = handle.read()
    except (OSError, UnicodeDecodeError):
        return None
    records = re.split(r"(?m)^violation type:[ \t]*", content)[1:]
    distinct = set()
    incomplete = 0
    for record in records:
        match = _DRC_RECORD.match(record)
        if match is None:
            incomplete += 1
        else:
            distinct.add(tuple(" ".join(field.split()) for field in match.groups()))
    return len(distinct) + incomplete


def route_metrics_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Resolve repeated engine diagnostics explicitly and retain their history.

    Pass scoping prevents cross-pass collisions in newly generated scripts.
    Engine versions may still repeat keys within a pass. Expose the last emitted
    diagnostic while retaining *every* value for repeated keys; final DRC count
    is replaced separately from the authoritative report, never from this rule.
    """
    data: dict[str, Any] = {}
    repeated: dict[str, list[Any]] = {}
    for key, value in pairs:
        if key in data:
            repeated.setdefault(key, [data[key]]).append(value)
        data[key] = value
    if repeated:
        data["klt__repeated_metrics"] = repeated
    return data


def write_route_metrics(
    metrics_path: str,
    metrics: dict[str, Any],
    drc_count: int | None,
    *,
    error_cls: type[Exception],
) -> None:
    """Publish one authoritative DRC summary in the saved metrics artifact.

    None deliberately replaces an engine counter when the final report is
    unavailable: the saved metric and response must agree that count is unknown.
    Replace the inode atomically: a Docker engine may own the readable
    original file even though its containing directory belongs to this user.
    """
    metrics["route__drc_errors"] = drc_count
    try:
        with tempfile.TemporaryDirectory(
            prefix=".klt-route-metrics-", dir=os.path.dirname(metrics_path) or "."
        ) as temporary:
            replacement = os.path.join(temporary, "metrics.json")
            with open(replacement, "w", encoding="utf-8") as handle:
                json.dump(metrics, handle, indent=2)
                handle.write("\n")
            os.replace(replacement, metrics_path)
    except OSError as exc:
        raise error_cls(
            f"could not write final route metrics '{metrics_path}': {exc}"
        ) from exc


# Routability / congestion block (issue #2994)

# One row of `global_route -verbose`'s "[INFO GRT-0096] Final congestion
# report:" table (verified live, OpenROAD 26Q3-1510-g6cb3f2b704):
#   met1   2811   695   24.72%   0 /  0 /  0
# The trailing triple is Max H / Max V / Total congestion (overflow).
_GRT_ROW_RE = re.compile(
    r"^(?P<layer>\S+)\s+(?P<resource>\d+)\s+(?P<demand>\d+)\s+"
    r"(?P<usage>\d+(?:\.\d+)?)%\s+(?P<max_h>\d+)\s*/\s*(?P<max_v>\d+)\s*/\s*"
    r"(?P<total>\d+)\s*$"
)
_GRT_ROUTED_NETS_RE = re.compile(r"GRT-0014\]\s+Routed nets:\s*(\d+)")
_GPL_OVERFLOW_RE = re.compile(r"GPL-0041\]\s+Total routing overflow:\s*([\d.eE+-]+)")
_GPL_TILES_RE = re.compile(r"GPL-0042\]\s+Number of overflowed tiles:\s*(\d+)")
_GPL_FINAL_RE = re.compile(
    r"GPL-1005\]\s+Routability final weighted congestion:\s*([\d.eE+-]+)"
)
_ITER_KEY_RE = re.compile(r"route__drc_errors__iter:(\d+)$")

_NOT_REPORTED = "the engine did not print this figure in the stage log"
_NO_GCELL_USAGE = (
    "OpenROAD's global router reports usage per routing layer, not per GCell"
)
_NO_CONGESTION_REPORT = (
    "no `global_route -congestion_report_file` report was produced or it held "
    "no congestion violations"
)
_NO_PARTIAL_ROUTE_CHECK = "Final-stream pin connectivity has not been checked."

# One violation record of `global_route -congestion_report_file` (captured
# live from OpenROAD 26Q3-1510-g6cb3f2b704, fixture
# tests/fixtures/place_and_route/gcd_global_route_congestion.rpt):
#   violation type: Horizontal congestion
#       srcs: net:_005_ net:_118_
#       comment: capacity:3 usage:7 congestion:4
#       bbox = (48.3000, 27.6000) - (55.2000, 34.5000) on Layer -
# The layer is printed as ``-`` in that capture, so it is reported as null
# rather than guessed.
_CONG_RECORD_RE = re.compile(
    r"violation type:\s*(?P<dir>\w+) congestion\s*\n"
    r"(?:\s*srcs:(?P<srcs>[^\n]*)\n)?"
    r"\s*comment:\s*capacity:(?P<cap>-?\d+)\s+usage:(?P<use>-?\d+)\s+"
    r"congestion:(?P<cong>-?\d+)\s*\n"
    r"\s*bbox\s*=\s*\((?P<x1>[-\d.]+),\s*(?P<y1>[-\d.]+)\)\s*-\s*"
    r"\((?P<x2>[-\d.]+),\s*(?P<y2>[-\d.]+)\)\s+on Layer\s+(?P<layer>\S+)"
)
OVERFLOW_REGIONS_TOP_N = 20


def _attribute_region(
    cx: float, cy: float, macro_boxes: list[dict[str, Any]]
) -> dict[str, str] | None:
    for box in macro_boxes:
        x1, y1, x2, y2 = box["footprint"]
        if x1 <= cx <= x2 and y1 <= cy <= y2:
            return {"macro": box["instance"], "where": "inside_footprint"}
    for box in macro_boxes:
        x1, y1, x2, y2 = box["footprint"]
        m = box["margin"]
        if (
            x1 - m["left"] <= cx <= x2 + m["right"]
            and y1 - m["bottom"] <= cy <= y2 + m["top"]
        ):
            return {"macro": box["instance"], "where": "keepout_band"}
    return None


def parse_congestion_report_records(
    report_path: str,
    macro_boxes: list[dict[str, Any]],
) -> list[dict[str, Any]] | None:
    """Every violation record of a ``-congestion_report_file``, with its
    region attribution, in report order (issue #6949: the full population
    both the worst-N ranking and the per-region aggregates derive from);
    ``None`` when the file is absent/unreadable or holds no violation.

    ``macro_boxes`` is ``[{instance, footprint=(x1,y1,x2,y2), margin}]``; a
    region is attributed to the first macro whose footprint holds its GCell
    centre (``inside_footprint``), else whose footprint + keep-out margin does
    (``keepout_band``); otherwise ``macro`` is ``null``. ``nets`` (issue
    #10002) lists every net the engine's ``srcs:`` line names on the record.
    """
    try:
        with open(report_path, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError:
        return None
    regions: list[dict[str, Any]] = []
    for m in _CONG_RECORD_RE.finditer(text):
        x1, y1, x2, y2 = (float(m[k]) for k in ("x1", "y1", "x2", "y2"))
        attribution = _attribute_region((x1 + x2) / 2, (y1 + y2) / 2, macro_boxes)
        regions.append(
            {
                "direction": m["dir"].lower(),
                "layer": None if m["layer"] == "-" else m["layer"],
                "bbox_um": [x1, y1, x2, y2],
                "capacity": int(m["cap"]),
                "usage": int(m["use"]),
                "overflow": int(m["cong"]),
                "macro": attribution["macro"] if attribution else None,
                "where": attribution["where"] if attribution else None,
                # Issue #10002: every net whose route crosses this GCell
                # edge, as the engine's `srcs:` line names it.
                "nets": _report_nets(m["srcs"]),
            }
        )
    if not regions:
        return None
    return regions


def _report_nets(srcs: str | None) -> list[str]:
    """Net names of a record's ``srcs:`` list with the ``net:`` prefix
    dropped; a report that carries no such line yields ``[]``."""
    return [name[4:] for name in (srcs or "").split() if name.startswith("net:")]


def rank_overflow_regions(
    records: list[dict[str, Any]], top_n: int = OVERFLOW_REGIONS_TOP_N
) -> list[dict[str, Any]]:
    """Worst overflow first, ties keep report order (stable sort)."""
    return sorted(records, key=lambda r: -r["overflow"])[:top_n]


def parse_congestion_report(
    report_path: str,
    macro_boxes: list[dict[str, Any]],
    top_n: int = OVERFLOW_REGIONS_TOP_N,
) -> list[dict[str, Any]] | None:
    """Worst-``top_n`` overflow regions from a ``-congestion_report_file``;
    ``None`` when the file is absent/unreadable or holds no violation."""
    records = parse_congestion_report_records(report_path, macro_boxes)
    if records is None:
        return None
    return rank_overflow_regions(records, top_n)


def parse_global_route_congestion(stdout: str) -> dict[str, Any] | None:
    """Parse verified CUGR congestion or the first FastRoute GRT-0096 table."""
    if "\nKLT_VERIFIED_GCELL_DETOUR\n" in stdout:
        routed = _GRT_ROUTED_NETS_RE.search(stdout)
        return detour_congestion(stdout, int(routed.group(1)) if routed else None)
    marker = stdout.find("Final congestion report:")
    if marker < 0:
        return None
    layers: dict[str, dict[str, Any]] = {}
    total: dict[str, Any] | None = None
    for line in stdout[marker:].splitlines()[1:]:
        row = _GRT_ROW_RE.match(line.strip())
        if row is None:
            if layers and total is not None:
                break
            continue
        entry = {
            "resource": int(row["resource"]),
            "demand": int(row["demand"]),
            "usage_pct": float(row["usage"]),
            "max_horizontal_overflow": int(row["max_h"]),
            "max_vertical_overflow": int(row["max_v"]),
            "total_overflow": int(row["total"]),
        }
        if row["layer"] == "Total":
            total = entry
        else:
            layers[row["layer"]] = entry
    if total is None or not layers:
        return None
    routed = _GRT_ROUTED_NETS_RE.search(stdout[marker:])
    return {
        "total_overflow": total["total_overflow"],
        "max_horizontal_overflow": total["max_horizontal_overflow"],
        "max_vertical_overflow": total["max_vertical_overflow"],
        "usage_pct": total["usage_pct"],
        "max_layer_usage_pct": max(v["usage_pct"] for v in layers.values()),
        "overflow_per_layer": layers,
        "routed_net_count": int(routed.group(1)) if routed else None,
    }


def parse_placement_routability(stdout: str) -> dict[str, Any]:
    """Routability-driven placement figures from ``global_placement`` output:
    the last routability iteration's ``GPL-0041``/``GPL-0042`` and the final
    ``GPL-1005`` weighted congestion. Missing figures are ``None``."""
    overflow = _GPL_OVERFLOW_RE.findall(stdout)
    tiles = _GPL_TILES_RE.findall(stdout)
    final = _GPL_FINAL_RE.findall(stdout)
    return {
        "total_routing_overflow": float(overflow[-1]) if overflow else None,
        "overflowed_tile_count": int(tiles[-1]) if tiles else None,
        "final_weighted_congestion": float(final[-1]) if final else None,
    }


def detailed_route_convergence(metrics: dict[str, Any]) -> dict[str, Any]:
    """Per-iteration violation series of the *first* ``detailed_route`` pass
    (the primary route, before any antenna-repair reroute) from the saved
    metrics. That pass is scoped ``route_pass:0__`` when antenna-repair passes
    follow it (see :func:`detailed_route_lines`) and unqualified otherwise."""
    prefix = "route_pass:0__"
    series = _iteration_series(metrics, prefix)
    if not series:
        prefix = ""
        series = _iteration_series(metrics, prefix)
    if not series:
        return {
            "first_iteration_drc_violation_count": None,
            "iteration_count": None,
            "drc_violations_per_iteration": None,
            "converged": None,
        }
    return {
        "first_iteration_drc_violation_count": series[0],
        "iteration_count": len(series),
        "drc_violations_per_iteration": series,
        "converged": series[-1] == 0,
    }


def _iteration_series(metrics: dict[str, Any], prefix: str) -> list[int]:
    found: dict[int, int] = {}
    for key, value in metrics.items():
        if not key.startswith(prefix):
            continue
        match = _ITER_KEY_RE.match(key[len(prefix) :])
        if match and isinstance(value, int):
            found[int(match.group(1))] = value
    if not found or sorted(found) != list(range(len(found))):
        return []
    return [found[index] for index in range(len(found))]


def build_congestion(
    *,
    global_route: dict[str, Any] | None,
    completeness: dict[str, Any] | None,
    placement: dict[str, Any],
    detailed: dict[str, Any],
    overflow: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble the route-stage ``congestion`` block. Every field the engine
    could not produce is ``null`` and named, with its reason, in
    ``null_reasons`` -- a missing value is never silently ``0``. ``overflow``
    is the route stage's congestion-report digest
    (:func:`place_and_route_route_overflow.grt_overflow`): the capped
    worst-N ``overflow_regions`` list, the full-population
    ``overflow_by_region`` aggregates and the ``blocked_gcell_segments``
    diagnostic (issue #10002), all ``null`` (same reason) when no report was
    produced. ``completeness.abutted_net_count``/``abutted_nets`` (issue
    #10154) count the wireless nets whose terminals meet by pin contact and
    are ``null`` when the engine reported no placed pin shapes."""
    reasons: dict[str, str] = {}
    gr_keys = (
        "total_overflow",
        "max_horizontal_overflow",
        "max_vertical_overflow",
        "usage_pct",
        "max_layer_usage_pct",
        "overflow_per_layer",
        "routed_net_count",
    )
    gr: dict[str, Any] = {}
    for key in gr_keys:
        gr[key] = None if global_route is None else global_route[key]
        if gr[key] is None:
            reasons[f"global_route.{key}"] = _NOT_REPORTED
    gr["overflow_regions"] = overflow["overflow_regions"] if overflow else None
    gr["overflow_by_region"] = overflow["overflow_by_region"] if overflow else None
    gr["blocked_gcell_segments"] = (
        overflow["blocked_gcell_segments"] if overflow else None
    )
    if overflow is None:
        reasons["global_route.overflow_regions"] = _NO_CONGESTION_REPORT
        reasons["global_route.overflow_by_region"] = _NO_CONGESTION_REPORT
        reasons["global_route.blocked_gcell_segments"] = _NO_CONGESTION_REPORT
    reasons.update((overflow or {}).get("null_reasons", {}))
    gr["max_gcell_usage_pct"] = None
    reasons["global_route.max_gcell_usage_pct"] = _NO_GCELL_USAGE

    plc = dict(placement)
    for key, value in plc.items():
        if value is None:
            reasons[f"placement.{key}"] = _NOT_REPORTED

    det = dict(detailed)
    for key, value in det.items():
        if value is None:
            reasons[f"detailed_route.{key}"] = (
                "the saved route metrics carry no per-iteration "
                "route__drc_errors__iter:N series"
            )

    comp = {
        "signal_net_count": None
        if completeness is None
        else completeness["signal_net_count"],
        "unrouted_net_count": None
        if completeness is None
        else completeness["unrouted_net_count"],
        "abutted_net_count": (completeness or {}).get("abutted_net_count"),
        "abutted_nets": (completeness or {}).get("abutted_nets"),
        "partially_routed_net_count": None,
    }
    if completeness is None:
        reasons["completeness.signal_net_count"] = _NOT_REPORTED
        reasons["completeness.unrouted_net_count"] = _NOT_REPORTED
        reasons["completeness.abutted_net_count"] = _NOT_REPORTED
        reasons["completeness.abutted_nets"] = _NOT_REPORTED
    elif comp["abutted_net_count"] is None:
        reason = completeness.get("abutment_reason") or _NO_PIN_SHAPES
        reasons["completeness.abutted_net_count"] = reason
        reasons["completeness.abutted_nets"] = reason
    reasons["completeness.partially_routed_net_count"] = _NO_PARTIAL_ROUTE_CHECK

    return {
        "global_route": gr,
        "detailed_route": det,
        "completeness": comp,
        "placement": plc,
        "null_reasons": reasons,
    }
