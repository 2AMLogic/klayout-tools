"""``klt sta`` command: serialise the standalone post-route STA/power report
(``klayout_tools.post_route_sta``) as text or JSON.

Output goes through the shared envelope helpers in :mod:`.output`, as with
every other ``klt`` subcommand -- see ``docs/json-contract.md``.

Exit codes (see ``docs/cli/sta.md`` for the full table):
    0 - the analysis completed
    1 - failed to run (bad request, unresolvable def/PDK/LEF/spef, a missing
        clock constraint, an OpenROAD engine error, or another run owning the
        scratch directory -- ``error.code`` ``outdir_locked``) -- returned by
        ``emit_error`` as ``output.ERROR_EXIT_CODE``
    3 - ``--check`` only: the committed report no longer reproduces
        (``status: "drifted"``)
(2 is reserved for argparse usage errors, as with every other ``klt``
subcommand. A *fresh* run never exits 3 -- this command has no pass/fail
concept of its own; timing slack/violation counts are data, not a built-in
gate.)

``--check <report>`` (issue #5841) verifies a previously committed report
still reproduces from the request given positionally -- see
``docs/cli/sta.md``, "--check / --rerun". Cheap mode (default): re-hash the
request's geometry source and liberty(ies) and compare against the report's
recorded ``provenance`` digests, no OpenROAD run. Full mode (``--check
<report> --rerun``): re-run the analysis and diff verdict-bearing fields.

``--work-dir DIR`` (issue #10184) moves everything a run writes out of the
default ``.klt/sta/`` next to the request -- see ``docs/cli/sta.md``,
"Scratch directory". That directory is the run's alone while it runs (issue
#10330): a second run on it, fresh or ``--check --rerun``, is refused with
``error.code`` ``outdir_locked`` instead of executing a script another run
wrote.
"""

import argparse

from ..env_provenance import render_path_field
from ..output_lock import OutputLockError
from ..post_route_sta import PostRouteStaError, run_sta
from ..post_route_sta_clock_propagation import SKEW_NOT_IN_SLACKS
from ..post_route_sta_verify import check_sta_report, rerun_sta_report
from .output import emit_error, emit_success, render_check_text, render_rerun_drift
from .sta_group_stages_text import print_path_group_stages

#: The --check/--rerun outcome (issue #5841) -- the same 0/3 split `klt
#: place-and-route --check` uses. A fresh run never exits 3, so 3 means, and
#: only means, "the committed report no longer reproduces".
EXIT_MATCH = 0
EXIT_DRIFTED = 3


def configure(
    sta_parser: argparse.ArgumentParser, add_format_arg, add_verify_args
) -> None:
    """Attach ``--work-dir`` (issue #10184), ``--format`` and the shared
    ``--check``/``--rerun`` flags (issue #5841), and bind :func:`run`. Called
    from ``parser._add_sta_parser``."""
    sta_parser.add_argument(
        "--work-dir",
        dest="work_dir",
        metavar="DIR",
        type=_work_dir,
        default=None,
        help=(
            "directory for everything the run writes: the generated Tcl, the "
            "OpenROAD metrics, the per-invocation logs under "
            "DIR/openroad-logs/ and any `sdf` (default: .klt/sta/ next to the "
            "request file). DIR itself is used, and created if missing; a "
            "relative DIR resolves from the current directory. The request's "
            "def/verilog/spef still resolve from the request file's own "
            "directory. Also where `--check --rerun` runs; a plain `--check` "
            "writes nothing -- see docs/cli/sta.md, 'Scratch directory'"
        ),
    )
    add_format_arg(sta_parser)
    add_verify_args(
        sta_parser,
        verb="sta",
        inputs="geometry source (def/verilog) and liberty",
        engine="OpenSTA",
        docs="docs/cli/sta.md",
    )
    sta_parser.set_defaults(func=run)


def _work_dir(value: str) -> str:
    """``--work-dir``'s value, refusing an empty one: an unset shell variable
    would otherwise resolve to the caller's cwd and scatter scratch files there."""
    if not value:
        raise argparse.ArgumentTypeError("DIR must not be empty")
    return value


def run(args: argparse.Namespace) -> int:
    if args.check is not None:
        return _run_check(args)
    if args.rerun:
        return emit_error("sta", "--rerun requires --check <report>", args.format)

    try:
        report = run_sta(
            args.request,
            pdk_variant=args.pdk,
            pdk_root=args.pdk_root,
            work_dir=args.work_dir,
        )
    except PostRouteStaError as exc:
        return emit_error("sta", str(exc), args.format)
    except OutputLockError as exc:
        return emit_error("sta", str(exc), args.format, code=exc.code)

    emit_success(report, args.format, _print_text)

    return 0


def _run_check(args: argparse.Namespace) -> int:
    """`--check <report>` (and `--rerun`): verify committed evidence against
    the request still on disk (issue #5841). The positional `request` stays
    required: a `klt sta` report does not echo the request that produced it
    (see `_report_verify.py`'s module docstring)."""
    try:
        if args.rerun:
            result = rerun_sta_report(
                args.check,
                args.request,
                pdk_variant=args.pdk,
                pdk_root=args.pdk_root,
                work_dir=args.work_dir,
            )
        else:
            result = check_sta_report(
                args.check, args.request, pdk_variant=args.pdk, pdk_root=args.pdk_root
            )
    except PostRouteStaError as exc:
        return emit_error("sta", str(exc), args.format)
    except OutputLockError as exc:
        return emit_error("sta", str(exc), args.format, code=exc.code)

    emit_success(
        result, args.format, render_rerun_drift if args.rerun else render_check_text
    )
    return EXIT_MATCH if result["status"] == "match" else EXIT_DRIFTED


def _print_text(report: dict) -> None:
    print(f"engine: {report['engine']} {report['engine_version'] or ''}".rstrip())
    if report["hdl_toplevel"]:
        print(f"hdl_toplevel: {report['hdl_toplevel']}")
    print(f"status: {report['status']}")
    print()

    # Issue #1871: `request.pdk.corners` (a list) response shape -- one
    # `corners[]` entry per requested corner, printed above the
    # shared/hoisted fields (def_path/verilog_path/geometry_source/spef_path)
    # every response (single- or multi-corner) carries once, at the bottom.
    if "corners" in report:
        for entry in report["corners"]:
            print(f"corner: {entry['corner']}")
            if "interconnect_corner" in entry:
                print(f"interconnect_corner: {entry['interconnect_corner']}")
                print(f"spef_path: {_render_input_path(entry['spef_path'])}")
            _print_slack_fields(entry, indent="  ")
            _print_spef_annotation(entry.get("spef_annotation"), indent="  ")
            print()
    else:
        _print_slack_fields(report, indent="")

    if "corners" not in report:
        print()
    print(f"def_path: {_render_input_path(report['def_path'])}")
    print(f"verilog_path: {_render_input_path(report['verilog_path'])}")
    print(f"geometry_source: {report['geometry_source']}")
    print(f"clock_mode: {report['clock_mode']}")
    if report["geometry_source"] == "netlist_estimate":
        print(f"wire_load_model: {report['wire_load_model']}")
        print(f"wire_load_mode: {report['wire_load_mode']}")
    print(f"spef_path: {_render_input_path(report['spef_path'])}")

    if "corners" not in report:
        _print_spef_annotation(report.get("spef_annotation"), indent="  ")


def _render_input_path(value) -> str:
    """Issue #2879: `def_path`/`verilog_path`/`spef_path` are `{path, scope}`
    envelopes (schema 2) -- rendered through the same `render_path_field`
    helper `klt sim`/`klt pex` use, so an input outside the repository
    prints `<outside repo>`, never an absolute host path. `None` (the input
    is not used by this request) keeps its pre-#2879 `None` rendering."""
    if value is None:
        return "None"
    if isinstance(value, str):
        return value
    return render_path_field(value)


def _print_path_record(label: str, path: dict | None) -> None:
    if not path:
        return
    if path.get("startpoint") is None:
        print(f"{label}: {path.get('status')}")
    else:
        print(
            f"{label}: {path['check_type']} {path['startpoint']} -> "
            f"{path['endpoint']} slack_ns={path['slack_ns']} ({path['status']})"
        )


#: Suffix qualifying every non-`None` `fmax_mhz` in text output (issue
#: #7005): `timing__fmax`'s eligible clock paths exclude opposite-edge
#: paths, so the figure can overstate achievable frequency. Shared with
#: `place-and-route`'s text formatter (issue #7522) so the two commands
#: cannot drift apart -- the same OpenROAD metric feeds both.
FMAX_CAVEAT = (
    " (clock estimate excludes opposite-edge paths"
    " and can overstate achievable frequency)"
)


#: Suffix on a text `clock_skew_ns` the slacks were not timed with (issue
#: #11856): the engine propagates the clock network for this metric only.
IDEAL_CLOCK_SKEW_CAVEAT = (
    " (propagated through the clock network;"
    " not in the reported slacks, which use ideal clocks)"
)


def _print_slack_fields(fields: dict, *, indent: str) -> None:
    print(f"{indent}worst_slack_ns: {fields['worst_slack_ns']}")
    print(f"{indent}total_negative_slack_ns: {fields['total_negative_slack_ns']}")
    print(f"{indent}worst_hold_slack_ns: {fields['worst_hold_slack_ns']}")
    print(
        f"{indent}total_negative_hold_slack_ns: "
        f"{fields['total_negative_hold_slack_ns']}"
    )
    fmax = fields["fmax_mhz"]
    caveat = "" if fmax is None else FMAX_CAVEAT
    print(f"{indent}fmax_mhz: {fmax}{caveat}")
    print(f"{indent}setup_violation_count: {fields['setup_violation_count']}")
    print(f"{indent}hold_violation_count: {fields['hold_violation_count']}")
    _print_constraint_completeness(fields.get("constraint_completeness"), indent=indent)
    _print_liberty_warnings(fields.get("liberty_warnings"), indent=indent)
    for key in ("worst_setup_path", "worst_hold_path"):
        _print_path_record(f"{indent}{key}", fields.get(key))
    for port, entry in (fields.get("port_paths") or {}).items():
        for side in ("setup", "hold"):
            _print_path_record(f"{indent}port_paths[{port}].{side}", entry[side])
    for entry in fields.get("derived_input_delays") or ():
        print(
            f"{indent}derived_input_delays[{entry['port']}]: after "
            f"{entry['after_port']} + {entry['delay_ns']} ns "
            f"(clock {entry['clock']}) min_ns={entry['min_ns']} "
            f"max_ns={entry['max_ns']}"
        )
    _print_instance_paths(fields, indent=indent)
    _print_selected_paths(fields, indent=indent)
    _print_reg_to_reg(fields.get("reg_to_reg"), indent=indent)
    print_path_group_stages(fields.get("path_group_stages"), indent=indent)
    _print_path_classes(fields.get("path_classes"), indent=indent)
    unapplied = fields.get("clock_skew_basis") == SKEW_NOT_IN_SLACKS
    caveat = IDEAL_CLOCK_SKEW_CAVEAT if unapplied else ""
    print(f"{indent}clock_skew_ns: {fields['clock_skew_ns']}{caveat}")
    _print_clock_propagation(fields.get("clock_propagation"), indent=indent)
    print(f"{indent}estimated_power_mw: {fields['estimated_power_mw']}")
    _print_power_breakdown(fields.get("power_breakdown_mw"), indent=indent)
    basis = fields.get("power_basis")
    if basis is not None:
        print(
            f"{indent}power_basis: activity_source={basis['activity_source']} "
            f"activity={basis['activity']} duty={basis['duty']} "
            f"parasitics={basis['parasitics']}"
        )
        if "activity_file" in basis:  # issue #12032
            file = basis["activity_file"]
            print(
                f"{indent}activity_file: dut_scope={file['dut_scope']} annotated="
                f"{file['design_nets_annotated']}/{file['design_nets_total']} nets "
                f"clock_period_mismatch={file['clock_period_mismatch']}"
            )
    # Issue #2886: the per-corner SDF, only when `request.sdf` asked for one
    # (text output for a request without it stays unchanged).
    sdf = fields.get("sdf")
    if sdf is not None:
        print(f"{indent}sdf: {_render_input_path(sdf)} ({sdf['content_hash']})")


def _print_power_breakdown(block: dict | None, *, indent: str) -> None:
    """Issue #11113: the total's internal / switching / leakage terms (mW),
    then one line per cell group when the by-group split is available."""
    if block is None:
        return
    rows = [("power_breakdown_mw", block)] + [
        (f"  {group}", terms) for group, terms in (block["by_group"] or {}).items()
    ]
    for label, terms in rows:
        values = " ".join(
            f"{key}={terms[key]}"
            for key in ("internal", "switching", "leakage", "total")
        )
        print(f"{indent}{label}: {values}")


def _print_clock_propagation(block: dict | None, *, indent: str) -> None:
    """The propagated-clock evidence: one line for a single port clock, or
    one line per port clock, naming it, when the request declared several
    (issue #10480)."""
    if block is None:
        return
    by_clock = block.get("by_clock") or {}
    entries = (
        [(f"clock_propagation[{name}]", entry) for name, entry in by_clock.items()]
        if len(by_clock) > 1
        else [("clock_propagation", block)]
    )
    for label, entry in entries:
        print(
            f"{indent}{label}: sinks={entry['clock_sinks']} "
            f"max_network_latency_ns={entry['max_network_latency_ns']}"
        )
        if entry["clock_sinks_sample"]:
            print(f"{indent}  sinks (sample): {', '.join(entry['clock_sinks_sample'])}")


def _print_instance_paths(fields: dict, *, indent: str) -> None:
    """Issue #5754: four records per requested instance (into/out_of x
    setup/hold), rendered like the port records above."""
    for instance, sides in (fields.get("instance_paths") or {}).items():
        for group in ("into", "out_of"):
            for side in ("setup", "hold"):
                _print_path_record(
                    f"{indent}instance_paths[{instance}].{group}.{side}",
                    sides[group][side],
                )


def _print_selected_paths(fields: dict, *, indent: str) -> None:
    """Issue #10679: per `constraints.report_paths` entry, the selection as
    requested and its two records, rendered like the records above. Issue
    #11198: a bounded entry's `worst_paths` rows follow, one line each worst
    first; the `stages` blocks stay JSON-only, like `report_path_stages`'."""
    for entry in fields.get("selected_paths") or ():
        label = f"{indent}selected_paths[{entry['index']}]"
        selection = " ".join(
            f"{key}={value}"
            for key, value in entry.items()
            if key not in ("index", "setup", "hold", "worst_paths")
            and value is not None
        )
        print(f"{label}: {selection}")
        for side in ("setup", "hold"):
            _print_path_record(f"{label}.{side}", entry[side])
        block = entry.get("worst_paths")
        if block is None:
            continue
        if block["status"] != "ok":
            print(f"{label}.worst_paths: {block['status']} ({block['reason']})")
            continue
        for side in ("setup", "hold"):
            for index, row in enumerate(block[side]):
                print(
                    f"{label}.worst_paths.{side}[{index}]: {row['check_type']} "
                    f"{row['startpoint']} -> {row['endpoint']} "
                    f"slack_ns={row['slack_ns']}"
                )


def _print_reg_to_reg(block: dict | None, *, indent: str) -> None:
    """Issue #10955: one line per register-to-register path, worst first, or
    the block's status and reason when the query did not run. Nothing is
    printed for a request without ``report_reg_to_reg``, and a side with no
    such path prints no line."""
    if not block:
        return
    if block["status"] != "ok":
        print(f"{indent}reg_to_reg: {block['status']} ({block['reason']})")
        return
    for side in ("setup", "hold"):
        for index, row in enumerate(block[side]):
            print(
                f"{indent}reg_to_reg.{side}[{index}]: {row['check_type']} "
                f"{row['startpoint']} -> {row['endpoint']} "
                f"slack_ns={row['slack_ns']}"
            )


def _print_path_classes(block: dict | None, *, indent: str) -> None:
    """Issue #11747: one line per class and side -- reachable, timed and
    violating endpoint counts, then the worst path when there is one. An
    ``inconsistent`` block prints its status and reason above its counts, an
    ``unavailable`` one prints only that line, and nothing is printed for a
    request without ``report_path_classes``."""
    if not block:
        return
    if block["status"] != "ok":
        print(f"{indent}path_classes: {block['status']} ({block['reason']})")
        if block["status"] == "unavailable":
            return
    for name, sides in block.items():
        if name in ("status", "reason"):
            continue
        for side, counts in sides.items():
            summary = " ".join(
                f"{key.removesuffix('_endpoints')}={value}"
                for key, value in counts.items()
                if key != "worst_path"
            )
            worst = counts["worst_path"]
            if worst:
                summary += (
                    f" worst={worst['check_type']} {worst['startpoint']} -> "
                    f"{worst['endpoint']} slack_ns={worst['slack_ns']}"
                )
            print(f"{indent}path_classes.{name}.{side}: {summary}")


#: The completeness records in print order; a report written before the
#: third existed (issue #11277) carries the first two only.
_COMPLETENESS_KEYS = (
    "unconstrained_endpoints",
    "unclocked_registers",
    "unconstrained_inputs",
)


def _print_constraint_completeness(block: dict | None, *, indent: str) -> None:
    """Issue #2780: one summary line plus a sample line per check that found
    offending pins. A check that could not run prints its status
    (``unavailable``) in place of a count -- never ``0``. The
    ``unconstrained_inputs`` sample (issue #11277) names each port with the
    bound(s) it lacks, e.g. ``rst_n (max)``."""
    if not block:
        return
    keys = [key for key in _COMPLETENESS_KEYS if key in block]
    summary = ", ".join(
        f"{key}="
        + str(
            block[key]["count"]
            if block[key]["status"] == "ok"
            else block[key]["status"]
        )
        for key in keys
    )
    print(f"{indent}constraint_completeness: {block['status']} ({summary})")
    for key in keys:
        check = block[key]
        if not check["sample"]:
            continue
        more = f" ... ({check['count']} total)" if check["truncated"] else ""
        sample = check["sample"]
        names = (
            ", ".join(f"{row['port']} ({','.join(row['bounds'])})" for row in sample)
            if key == "unconstrained_inputs"
            else ", ".join(sample)
        )
        print(f"{indent}  {key} (sample): {names}{more}")


def _print_liberty_warnings(block: dict | None, *, indent: str) -> None:
    """Issue #7411: one summary line naming the two Liberty-model codes,
    plus the capped verbatim sample. Silent on a clean deck -- `count: 0`
    has nothing to say, and the always-present JSON field is the stable
    contract, not the text rendering."""
    if not block or not block.get("count"):
        return
    counts = ", ".join(
        f"{code}={block['by_code'].get(code, 0)}" for code in ("STA-1253", "STA-1311")
    )
    print(f"{indent}liberty_warnings: count={block['count']} ({counts})")
    for line in block.get("sample") or []:
        print(f"{indent}  {line}")


def _print_spef_annotation(annotation: dict | None, *, indent: str) -> None:
    if annotation is None:
        return
    print()
    print(
        "spef_annotation: "
        f"{annotation['design_nets_annotated']}/"
        f"{annotation['design_nets_total']} design nets annotated "
        f"(complete={annotation['annotation_complete']})"
    )
    print(f"{indent}delay_changed: {annotation.get('delay_changed')}")
    print(f"{indent}reader_warning_count: {annotation.get('reader_warning_count')}")
    print(
        f"{indent}unannotated_driver_count: "
        f"{annotation.get('unannotated_driver_count')} "
        f"(partial: {annotation.get('partially_unannotated_driver_count')})"
    )
    if annotation["annotation_warning"]:
        print(f"{indent}warning: {annotation['annotation_warning']}")
    missing_sample = annotation.get("design_nets_missing_sample")
    if missing_sample:
        print(f"{indent}missing nets (sample): {', '.join(missing_sample)}")
    for key, label in (
        ("unannotated_driver_sample", "unannotated drivers (sample)"),
        ("partially_unannotated_driver_sample", "partial drivers (sample)"),
        ("floating_driver_sample", "floating no-net drivers (sample)"),
    ):
        pins = annotation.get(key)
        if pins:
            print(f"{indent}{label}: {', '.join(pins)}")
    warning_sample = annotation.get("reader_warning_sample")
    if warning_sample:
        print(f"{indent}reader warnings (sample):")
        for line in warning_sample:
            print(f"{indent}  {line}")
