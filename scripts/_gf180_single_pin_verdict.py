"""The acceptance verdict of the gf180mcu single-pin marker live check (#9202).

Companion of ``scripts/gf180_single_pin_live_verify.py``: the three acceptance
boxes over one leg's recorded steps, the grade of the control, and the job's
exit verdict. Each is a pure function of what the driver recorded, so every
way the job can fail is unit-tested offline -- through ``main()`` as well --
without a ``klt``, a PDK or the fleet
(``tests/test_gf180_single_pin_job_verdict.py``). A step that was requested
but did not complete, or whose result was recorded but not graded, is a
failure here: the exit code must never say less than the record does.
"""

from __future__ import annotations

from typing import Any

from _gf180_single_pin_checks import (
    HDL_TOPLEVEL,
    is_dbu_refusal,
    is_required_dbu,
    refusal_names_a_marker,
)


def _markers_box(leg: dict[str, Any], markers: list[dict[str, Any]]) -> dict[str, Any]:
    """Box 1: every 2 x 2 marker has even edges, one per marker the merge
    reports."""
    reported = ((leg.get("merge") or {}).get("payload") or {}).get(
        "def_net_names"
    ) or {}
    even = bool(markers) and all(marker["edges_even"] for marker in markers)
    return {
        "markers_found": len(markers),
        "reported_by_merge": reported.get("single_pin_markers"),
        "unresolved_by_merge": reported.get("unresolved_single_pin_nets"),
        "odd_edged": [marker for marker in markers if not marker["edges_even"]],
        "passed": even and len(markers) == reported.get("single_pin_markers"),
    }


def _compose_box(leg: dict[str, Any], markers: list[dict[str, Any]]) -> dict[str, Any]:
    """Box 2: the composer accepted the block at the required stream dbu, and
    the composed stream holds every source marker exactly once, on its halved
    edges (the read-back the driver took of it). Extraction reads the stream
    from before the compose, so only this read-back can see a marker the
    coarsening lost."""
    compose = leg.get("compose") or {}
    read_back = leg.get("composed_markers")
    read_back = read_back if isinstance(read_back, list) else []
    not_exact = [entry for entry in read_back if entry.get("taken_exactly") is not True]
    one_each = [entry.get("net") for entry in read_back] == [
        marker["net"] for marker in markers
    ]
    return {
        "exit_code": compose.get("exit_code"),
        "refusal": compose.get("refusal"),
        "dbu_um": compose.get("dbu_um"),
        "markers_read_back": len(read_back),
        "not_taken_exactly": not_exact,
        "passed": compose.get("exit_code") == 0
        and is_required_dbu(compose.get("dbu_um"))
        and bool(markers)
        and one_each
        and not not_exact,
    }


def _extract_box(leg: dict[str, Any], expected_nets: list[str]) -> dict[str, Any]:
    """Box 3: each single-pin net still carries its DEF name."""
    extract = leg.get("extract") or {}
    names = {net.get("name") for net in extract.get("nets", [])}
    return {
        "exit_code": extract.get("exit_code"),
        "net_count": extract.get("net_count"),
        "found": {net: net in names for net in expected_nets},
        "passed": extract.get("exit_code") == 0
        and all(net in names for net in expected_nets),
    }


def evaluate_leg(leg: dict[str, Any], expected_nets: list[str]) -> dict[str, Any]:
    """The three acceptance boxes of #9202 over one leg's recorded steps."""
    markers = (leg.get("scan") or {}).get("markers", [])
    boxes = {
        "markers_even_edged": _markers_box(leg, markers),
        "compose_accepts": _compose_box(leg, markers),
        "extract_keeps_names": _extract_box(leg, expected_nets),
    }
    boxes["all_passed"] = all(box["passed"] for box in boxes.values())
    return boxes


def control_acceptance(scan: dict[str, Any], compose: dict[str, Any]) -> dict[str, Any]:
    """Grade the control -- the committed stream composed by the composer under
    test. It counts only when that composer refused it for the reason
    gf180-trng#1075 reported: a nonzero exit, over the required stream dbu,
    at a vertex of the top cell that is a corner of an odd-edged marker on the
    marker's layer. Any other refusal (an unrelated off-grid shape, a request
    error, a timeout) leaves the composer unproven."""
    refusal = compose.get("refusal") or {}
    odd = [marker for marker in scan.get("markers", []) if not marker["edges_even"]]
    exit_code = compose.get("exit_code")
    checks = {
        "refused_nonzero": isinstance(exit_code, int) and exit_code != 0,
        "required_dbu_refusal": is_dbu_refusal(refusal),
        "in_top_cell": refusal.get("cell") == HDL_TOPLEVEL,
        "at_odd_marker_corner": refusal_names_a_marker(refusal, odd),
    }
    return {
        "exit_code": exit_code,
        "odd_markers_in_stream": len(odd),
        **checks,
        "passed": all(checks.values()),
    }


def job_verdict(
    record: dict[str, Any], *, with_route: bool, failure: str | None
) -> dict[str, Any]:
    """The job's verdict and exit code from the finished record.

    Passes only when the ``from-def`` leg holds all three boxes, the control
    was refused as it had to be, and nothing raised. A fresh route leg is
    graded only when the caller asked for one (``with_route``); then it must
    have completed -- merged, composed and extracted -- with all three boxes,
    and a route that timed out, was skipped or failed any box fails the run
    rather than reading as success without the verification the caller
    requested."""
    legs = record.get("legs") or {}
    from_def = (legs.get("from_def") or {}).get("acceptance") or {}
    route = legs.get("route") or {}
    route_boxes = route.get("acceptance") or {}
    control = (record.get("control") or {}).get("acceptance") or {}
    primary_passed = from_def.get("all_passed") is True
    control_refused = control.get("passed") is True
    route_marker_failure = (
        bool(route_boxes) and not route_boxes["markers_even_edged"]["passed"]
    )
    route_passed = route.get("outcome") == "merged" and (
        route_boxes.get("all_passed") is True
    )
    passed = (
        primary_passed
        and control_refused
        and not route_marker_failure
        and (route_passed or not with_route)
        and failure is None
    )
    return {
        "from_def_all_boxes_passed": primary_passed,
        "control_refused": control_refused,
        "route_requested": with_route,
        "route_outcome": route.get("outcome"),
        "route_all_boxes_passed": route_passed if with_route else None,
        "route_odd_edged_marker": route_marker_failure,
        "exit_code": 0 if passed else 1,
    }
