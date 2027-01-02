"""``klt place-and-route --eco`` (issue #11364): the flag, its refusals, and
the ``--format text`` rendering of an incremental repair -- split out of
``place_and_route_cmd.py`` to keep that module under its size ceiling, the
way ``place_and_route_async_cmd.py`` and ``place_and_route_search_cmd.py`` are.

Exit codes follow the verb's table: ``0`` for a repair that legalized,
rerouted clean and was measured, ``1`` for a refusal, a failed repair (the
full report is still emitted, with ``status: "failed"``) or an engine error.
"""

from __future__ import annotations

import argparse

from .._broken_pipe import print_diagnostic
from ..output_lock import OutputLockError
from ..place_and_route_base import PlaceAndRouteError, format_warning_line
from ..place_and_route_eco import run_eco
from .output import emit_error, emit_success

#: Flags ``--eco`` cannot run with: the ones that name work only a stage
#: run, a flow verification or a fleet dispatch can do. ``_VALUE_CONFLICTS``
#: are active when their value is not ``None``, ``_SWITCH_CONFLICTS`` when
#: they are set at all.
_VALUE_CONFLICTS = (
    ("--from-def", "from_def"),
    ("--check", "check"),
    ("--backend", "backend"),
    ("--wait-for-capacity", "wait_for_capacity"),
    ("--attach", "attach_manifest"),
    ("--request-sha256", "request_sha256"),
    ("--job-status", "job_status"),
    ("--route-checkpoint", "route_checkpoint"),
)
_SWITCH_CONFLICTS = (
    ("--rerun", "rerun"),
    ("--resume", "resume"),
    ("--submit-only", "submit_only"),
)


def add_eco_argument(parser: argparse.ArgumentParser) -> None:
    """Register ``--eco`` on ``klt place-and-route``."""
    parser.add_argument(
        "--eco",
        dest="eco",
        metavar="ECO",
        default=None,
        help=(
            "apply a caller-listed edit set to an already-routed database, "
            "incrementally (issue #11364): ECO is a JSON document naming the "
            "routed `odb` (or `def` plus its `guides` file), an optional "
            "`spef` the violator list was measured against, and `edits` "
            "(driver `resize`, `insert_buffer`). The edits are applied inside "
            "one global_route -start_incremental/-end_incremental session, "
            "then detailed_placement, check_placement and detailed_route run; "
            "no floorplan, placement, CTS or from-scratch global route. Writes "
            "<top>_eco.odb/.def/.v and reports before/after max-transition "
            "and max-capacitance violators, the nets whose guides changed, "
            "the route DRC and unrouted-net counts, and the antenna-violating "
            "nets before and after (no antenna repair runs). The request resolves "
            "the PDK views and constraints exactly as the original run's. "
            "Not combinable with --from-def, --check, --rerun, --resume or "
            "the dispatch flags. See docs/cli/place-and-route.md, "
            "'Incremental post-route repair (--eco)'"
        ),
    )


def eco_conflict(args: argparse.Namespace) -> str | None:
    """Why ``--eco`` cannot run with the other flags given, or ``None``."""
    if getattr(args, "eco", None) is None:
        return None
    for flag, attribute in _VALUE_CONFLICTS:
        if getattr(args, attribute, None) is not None:
            return f"--eco cannot be combined with {flag}"
    for flag, attribute in _SWITCH_CONFLICTS:
        if getattr(args, attribute, False):
            return f"--eco cannot be combined with {flag}"
    return None


def run_eco_command(args: argparse.Namespace) -> int:
    """Run the repair and emit its report in the requested format."""
    try:
        report = run_eco(
            args.request, args.eco, pdk_variant=args.pdk, pdk_root=args.pdk_root
        )
    except PlaceAndRouteError as exc:
        return emit_error(
            "place-and-route", str(exc), args.format, code=exc.code, details=exc.details
        )
    except OutputLockError as exc:
        return emit_error("place-and-route", str(exc), args.format, code=exc.code)
    emit_success(report, args.format, print_eco_text)
    # The response's own `warnings` go to stderr in both formats, exactly as
    # a flow run's do (`_emit_fresh_run_report`, issue #2086).
    for warning in report["warnings"]:
        print_diagnostic(format_warning_line(warning))
    return 0 if report["status"] == "ok" else 1


def print_eco_text(report: dict) -> None:
    """``--format text``: the measurements a caller acts on, one per line."""
    eco = report["eco"]
    print(f"engine: {report['engine']} {report['engine_version'] or ''}".rstrip())
    print(f"hdl_toplevel: {report['hdl_toplevel']}")
    print(f"status: {report['status']}")
    print(f"corner: {report['corner'] or '(nominal)'}")
    inputs = eco["input"]
    print(f"input: {inputs['kind']} {inputs['path']}")
    edits = eco["edits"]
    applied = len(edits["resized_instances"]) + len(edits["inserted_buffers"])
    print(
        f"edits: {edits['requested_count']} requested "
        f"({edits['resize_count']} resize, {edits['buffer_count']} buffer), "
        f"{applied} applied"
    )
    for entry in edits["resized_instances"]:
        print(f"  resized: {_placed(entry)} {entry['from']} -> {entry['to']}")
    for entry in edits["inserted_buffers"]:
        print(f"  inserted: {_placed(entry)} {entry['cell']} on {entry['net']}")
    placement = eco["placement"]
    print(
        f"placement: moved_unedited_instances={placement['moved_instance_count']} "
        f"fillers={placement['filler_count']}"
    )
    checks = eco["electrical_checks"]
    print("electrical checks (max_transition / max_capacitance violators):")
    for basis, measurement in checks["before"].items():
        print(f"  before {basis}: {_counts(measurement)}")
    after = checks["after"]
    print(f"  after  {after['parasitic_basis']}: {_counts(after)}")
    guides = eco["guide_changes"]
    if "reason" in guides:
        print(f"guide changes: unavailable ({guides['reason']})")
    else:
        print(
            f"guide changes: {guides['changed_net_count']} of "
            f"{guides['compared_net_count']} compared nets "
            f"({guides['targeted_changed_net_count']} targeted, "
            f"{guides['untargeted_changed_net_count']} untargeted); "
            f"new nets: {len(guides['new_nets'])}"
        )
    routing = eco["routing"]
    print(
        f"routing: design_is_routed={routing['design_is_routed']} "
        f"route_drc_violation_count={routing['route_drc_violation_count']} "
        f"unrouted_net_count={routing['unrouted_net_count']}"
    )
    print(_antenna_line(eco["antenna_checks"]))
    print(f"odb_path: {report['odb_path']}")
    print(f"def_path: {report['def_path']}")
    print(f"verilog_path: {report['verilog_path']}")


def _antenna_line(checks: dict) -> str:
    before, after = (
        "unmeasured" if count is None else count
        for count in (
            checks[side]["antenna_violation_count"] for side in ("before", "after")
        )
    )
    line = f"antenna violating nets: before={before} after={after}"
    if checks["new_violating_nets"] is None:
        return line
    return (
        f"{line} (new={len(checks['new_violating_nets'])} "
        f"fixed={len(checks['fixed_violating_nets'])} "
        f"persisting={len(checks['persisting_violating_nets'])})"
    )


def _placed(entry: dict) -> str:
    if entry.get("x_um") is None:
        return entry["instance"]
    return f"{entry['instance']} at ({entry['x_um']}, {entry['y_um']})"


def _counts(measurement: dict) -> str:
    return " / ".join(
        _count(measurement[key]) for key in ("max_transition", "max_capacitance")
    )


def _count(check: dict) -> str:
    if check["coverage"] != "checked":
        return check["coverage"]
    return str(check["violation_count"])
