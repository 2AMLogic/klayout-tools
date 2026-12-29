"""``klt synthesize`` command: serialise the Yosys synthesis report as text
or JSON.

Output goes through the shared envelope helpers in :mod:`.output`, as with
every other ``klt`` subcommand -- see ``docs/json-contract.md``.

Exit codes (see ``docs/cli/synthesize.md`` for the full table):
    0 - synthesis succeeded, netlist written (and, with `--verify-
        equivalence` and/or `--restructure-timing`, proven equivalent to its
        source RTL), and `structural.has_critical` is `false`
    1 - failed to run (bad request, unreadable RTL source, elaboration/
        hierarchy error, unresolvable pdk.cell_library/corner, a Yosys/ABC
        engine error) -- or, with `--verify-equivalence`, a non-equivalent
        or inconclusive `klt equiv` verdict against the produced netlist --
        or, with `--restructure-timing`, a missing `constraints.
        clock_period_ns`/`sta` stage, or a non-equivalent verdict against
        a netlist it actually resized -- returned by ``emit_error`` as
        ``output.ERROR_EXIT_CODE``
    3 - synthesis succeeded (netlist written, `status` stays `"ok"`), but
        `structural.has_critical` is `true` -- an inferred latch beyond
        `structural.expected_latches`, a combinational loop, a
        multiply-driven net (issue #1588), and/or an open input: an instance
        input port nothing connects, or a net cells read and nothing drives
        (issue #11674). Follows `klt drc`'s own convention of a nonzero
        exit on findings from an otherwise successful run.
    4 - generic ABC timed out with a retained pre-ABC checkpoint (the report
        carries it and `status` stays `"inconclusive"`); under `--check`
        without `--rerun`, a recorded `netlist_sha256` whose netlist is not on
        disk while nothing else drifted (`status: "unverifiable"`, issue
        #10946)
(2 is reserved for argparse usage errors, as with every other ``klt``
subcommand. A failed equivalence gate is folded into exit 1 rather than
reusing `klt equiv`'s own 3/4 split -- `klt synthesize`'s own pass/fail
concept is `structural.has_critical` above, see docs/cli/synthesize.md's
"Equivalence gate" section for why a failed gate is still exit 1, not 3.)

``--check <report>`` (issue #2224) switches this verb from running a fresh
synthesis to *verifying a previously committed one* still reproduces from the
request given positionally -- see ``docs/cli/synthesize.md``, "--check".
Cheap mode (default): re-resolve and re-hash the request's RTL sources and
liberty and compare against the recorded ``provenance`` digests, no Yosys
run. Full mode (``--check <report> --rerun``): actually re-synthesize and
diff verdict-bearing fields. Both report ``status: "match"`` (exit 0) or
``"drifted"`` (exit 3). Cheap mode alone also reports ``"unverifiable"``
(exit 4) when the netlist a recorded ``netlist_sha256`` names cannot be read
and no check drifted (issue #10946); a report that cannot be verified at all
is exit 1, never a false pass.
"""

import argparse
import os
import shutil
import sys
import tempfile
from contextlib import ExitStack

from ..env_provenance import render_path_field
from ..synthesize import (
    SynthesizeError,
    check_synthesize_report,
    rerun_synthesize_report,
    run_synthesize,
)
from .output import (
    emit_error,
    emit_success,
    render_check_text,
    render_rerun_drift,
)
from .synthesize_text import (
    _print_arithmetic,
    print_sensitivity,
    print_structural,
    print_target,
    print_unused_sources,
)

#: Returned when a successful run's `structural.has_critical` is `true` --
#: see this module's docstring "Exit codes" and `docs/cli/synthesize.md`.
EXIT_STRUCTURAL_CRITICAL = 3

#: Aliases for the --check/--rerun outcome (issue #2224) -- the same 0/3
#: split `klt drc --check` uses (`drc_cmd.EXIT_MATCH`/`EXIT_DRIFTED`), named
#: for the "match"/"drifted" vocabulary those modes report under. Reusing
#: exit 3 is deliberate: in both modes 3 means "the run succeeded and has a
#: finding to report", and `--check` never produces a `structural` verdict of
#: its own to confuse it with.
EXIT_MATCH = 0
EXIT_DRIFTED = 3
#: Cheap `--check` could not read a file whose digest the report records (the
#: netlist, issue #10946) and no check drifted -- the code `klt extract
#: --check` (`extract_cmd.EXIT_UNVERIFIABLE`) and `klt lvs --check` return for
#: an unavailable input. Not `EXIT_DRIFTED`: an absent file is not evidence
#: that anything moved, and calling it drift would train a reader to ignore
#: that verdict. Not `EXIT_MATCH` either: #4313's rule that a missing netlist
#: is never silently skipped stands.
EXIT_UNVERIFIABLE = 4


def configure(parser: argparse.ArgumentParser) -> None:
    """Add ``--yosys-timeout-s`` (issue #5773) and bind ``run`` as the handler.

    Lives here, not in ``parser.py``, to keep that file under its size
    ratchet -- the same split as :func:`.lvs_cmd.configure`.
    """
    parser.add_argument(
        "--yosys-timeout-s",
        dest="yosys_timeout_s",
        default=None,
        help=(
            "per-invocation Yosys wall-clock budget in seconds for this run "
            "(default: 300; cap 3600) -- overrides the request document's "
            "`yosys_timeout_s` field. The KLT_YOSYS_TIMEOUT_S environment "
            "variable also overrides the request field; the flag wins over "
            "the env var. Must be re-passed with `--check --rerun`, like "
            "`--equiv-timeout-s`. See docs/cli/synthesize.md's 'Yosys "
            "budget overrides' section."
        ),
    )
    parser.set_defaults(func=run)


def run(args: argparse.Namespace) -> int:
    if args.request != "-":
        return _run_request(args)
    # The engine reopens its request for provenance and replay. Spool stdin
    # beside its relative inputs so every reader sees the same request bytes.
    with ExitStack() as cleanup:
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=".", delete=False
            ) as doc:
                cleanup.callback(os.unlink, doc.name)
                shutil.copyfileobj(sys.stdin, doc)
        except (OSError, UnicodeError) as exc:
            return emit_error(
                "synthesize", f"could not read stdin request: {exc}", args.format
            )
        return _run_request(argparse.Namespace(**{**vars(args), "request": doc.name}))


def _run_request(args: argparse.Namespace) -> int:
    if args.check is not None:
        return _run_check(args)

    if args.rerun:
        return emit_error(
            "synthesize", "--rerun requires --check <report>", args.format
        )
    if args.skip_deck:
        return emit_error(
            "synthesize", "--skip-deck requires --check <report>", args.format
        )

    try:
        report = run_synthesize(
            args.request,
            pdk_variant=args.pdk,
            pdk_root=args.pdk_root,
            verify_equivalence=args.verify_equivalence,
            equiv_timeout_s=args.equiv_timeout_s,
            equiv_engine=args.equiv_engine,
            yosys_timeout_s=args.yosys_timeout_s,
            restructure_timing=args.restructure_timing,
            restructure_max_iterations=args.restructure_max_iterations,
            order_sensitivity=args.order_sensitivity,
            order_seed=args.order_seed,
        )
    except SynthesizeError as exc:
        return emit_error("synthesize", str(exc), args.format)

    if report["status"] == "inconclusive":
        emit_success(report, args.format, _print_partial)
        return 4
    emit_success(report, args.format, _print_text)

    if report["structural"]["has_critical"]:
        return EXIT_STRUCTURAL_CRITICAL
    return 0


def _run_check(args: argparse.Namespace) -> int:
    """`--check <report>` (and `--rerun`): verify committed flow evidence
    against the request still on disk (issue #2224).

    Unlike `klt drc`/`klt lvs`, the positional `request` stays *required*
    here -- a `klt synthesize` report echoes its outputs and its provenance
    hashes but never the request that produced it, so there is nothing to
    reconstruct the inputs from. See `_report_verify.py`'s module docstring.
    """
    if args.order_sensitivity is not None:
        return emit_error(
            "synthesize",
            "--order-sensitivity measures a fresh run; it is not valid with "
            "--check (a committed sensitivity block is not compared)",
            args.format,
        )
    if args.skip_deck and args.rerun:
        return emit_error(
            "synthesize",
            "--skip-deck is cheap-mode only; --rerun runs Yosys and needs the liberty",
            args.format,
        )
    try:
        if args.rerun:
            result = rerun_synthesize_report(
                args.check,
                args.request,
                pdk_variant=args.pdk,
                pdk_root=args.pdk_root,
                verify_equivalence=args.verify_equivalence,
                equiv_timeout_s=args.equiv_timeout_s,
                equiv_engine=args.equiv_engine,
                yosys_timeout_s=args.yosys_timeout_s,
                restructure_timing=args.restructure_timing,
                restructure_max_iterations=args.restructure_max_iterations,
            )
        else:
            result = check_synthesize_report(
                args.check,
                args.request,
                pdk_variant=args.pdk,
                pdk_root=args.pdk_root,
                netlist_override=args.netlist,
                skip_deck=args.skip_deck,
            )
    except SynthesizeError as exc:
        return emit_error("synthesize", str(exc), args.format)

    text_renderer = render_rerun_drift if args.rerun else render_check_text
    emit_success(result, args.format, text_renderer)

    return {"match": EXIT_MATCH, "unverifiable": EXIT_UNVERIFIABLE}.get(
        result["status"], EXIT_DRIFTED
    )


def _print_abc_timing(report: dict) -> None:
    timing = report["timing"]
    if timing is None:
        return
    target = timing["delay_target_ps"]
    target_text = "none" if target is None else f"{target} ps"
    wire_load = timing["wire_load"] or (
        "none" if timing["wire_load_reported"] else "unknown"
    )
    print(
        f"critical_path_ps: {timing['critical_path_ps']} "
        f"({timing['scope'].replace('_', '-')} pre-layout estimate, "
        f"source: {timing['source']}, target: {target_text}, "
        f"wire_load: {wire_load}, output_load: {report['abc_constr']['load_ff']:g} fF)"
    )
    print(f"  {timing['scope_note']}")


def _print_sta(report: dict) -> None:
    """`--format text` rendering of the native gate-level `sta` stage.

    Extracted from :func:`_print_text` (issue #2628) so the "why is there no
    number?" branch below can exist without pushing that already-long
    renderer further up the C901 ratchet -- same shape as the existing
    :func:`_print_cell_exclusions` helper.
    """
    sta = report["sta"]
    if not sta:
        # A text reader previously saw *nothing* here, with no way to tell
        # "the optional extension is missing -- install it and re-run" from
        # "the engine ran and could not analyze this netlist". The JSON
        # contract's `sta_unavailable_reason` says which; echo it.
        reason = report.get("sta_unavailable_reason")
        if reason:
            print(f"sta: none ({reason})")
        return

    worst = sta["worst_path"]
    print(
        f"sta.worst_path: {worst['delay_ns']:.4f} ns "
        f"({worst['startpoint']} -> {worst['endpoint']}, source: "
        f"{sta['source']})"
    )
    r2r = sta.get("worst_reg_to_reg_path")
    if r2r:
        print(
            f"sta.worst_reg_to_reg_path: {r2r['delay_ns']:.4f} ns "
            f"({r2r['startpoint']} -> {r2r['endpoint']})"
        )


def _print_memory_mapping(report: dict) -> None:
    """Render `memory_mapping` / `blackbox_modules` (issue #2745). `.get` so a
    pre-#2745 report (e.g. `--check` input) still renders."""
    memory_mapping = report.get("memory_mapping")
    if memory_mapping is not None:
        line = f"memory_mapping: {memory_mapping['status']}"
        if memory_mapping.get("reason"):
            line += f" ({memory_mapping['reason']})"
        print(line)
        for row in memory_mapping.get("modules") or []:
            print(
                f"  {row['module']}: {row['status']} "
                f"(elaborated={row['elaborated_memories']}, "
                f"pre_lowering={row['pre_lowering_memories']}, "
                f"final={row['final_memories']})"
            )
    blackboxes = report.get("blackbox_modules")
    if blackboxes:
        print(f"blackbox_modules (area not included): {', '.join(blackboxes)}")


def _print_elaborated_design(report: dict) -> None:
    """Render the opt-in elaborated design (issue #11250): one line only
    when the request asked for it, nothing for every other report."""
    elaborated = report.get("elaborated_design_path")
    if elaborated is not None:
        print(
            f"elaborated_design_path: {render_path_field(elaborated)} "
            f"(sha256 {report['elaborated_design_sha256']})"
        )


def _print_partial(report: dict) -> None:
    partial = report["partial"]
    print(f"status: {report['status']} ({report['reason']})")
    print(f"stage: {partial['stage']} (ABC budget {partial['abc_timeout_s']:g} s)")
    print(f"netlist_path: {render_path_field(partial['netlist_path'])}")
    print(f"stats_path: {render_path_field(partial['stats_path'])}")
    print("cell_counts:")
    for cell, count in sorted(partial["cell_counts"].items()):
        print(f"  {cell}: {count}")
    for capability in ("equivalence", "restructuring", "sensitivity"):
        if report.get(capability):
            print(f"{capability}: {report[capability]['status']}")


def _print_text(report: dict) -> None:
    print(f"engine: {report['engine']} {report['engine_version'] or ''}".rstrip())
    print(f"hdl_toplevel: {report['hdl_toplevel']}")
    print(f"status: {report['status']}")
    print_target(report.get("target"))
    print(f"instance_count: {report['instance_count']}")
    print(f"area_um2: {report['area_um2']}")
    print(f"sequential_area_um2: {report['sequential_area_um2']}")
    print(f"leakage_power_nw: {report.get('leakage_power_nw')}")

    _print_abc_timing(report)
    _print_sta(report)
    _print_genlib(report)

    instance_counts_by_type = report["instance_counts_by_type"]
    if instance_counts_by_type:
        print()
        print("instance_counts_by_type:")
        for cell_type in sorted(instance_counts_by_type):
            print(f"  {cell_type}: {instance_counts_by_type[cell_type]}")

    leakage_by_type_nw = report.get("leakage_by_type_nw")
    if leakage_by_type_nw:
        print()
        print("leakage_by_type_nw:")
        for cell_type in sorted(leakage_by_type_nw):
            print(f"  {cell_type}: {leakage_by_type_nw[cell_type]}")

    _print_cell_exclusions(report)
    print_unused_sources(report)

    print_structural(report["structural"])

    warnings = report["warnings"]
    print(f"warnings: total={warnings['total']}")
    for category in sorted(warnings["by_category"]):
        print(f"  {category}: {warnings['by_category'][category]}")

    _print_memory_mapping(report)
    _print_elaborated_design(report)
    _print_preplacement_repair(report.get("preplacement_repair"))

    print()
    # Issue #1844: `netlist_path`/`script_path` are the `{path, scope}`
    # shape `env_provenance.repo_relative_path` defines -- `render_path_field`
    # is the same courtesy-rendering helper `klt pex`/`klt sim`'s own text
    # output already uses (issue #1261) so text mode never prints a Python
    # dict repr here.
    print(f"netlist_path: {render_path_field(report['netlist_path'])}")
    print(f"script_path: {render_path_field(report['script_path'])}")
    # Issue #1870: only worth a line when it differs from `script_path` --
    # they are the same file unless the liberty was written as a
    # `$PDK_ROOT`-relative token and a rehydrated sibling had to be emitted.
    if report.get("run_script_path") not in (None, report["script_path"]):
        print(f"run_script_path: {render_path_field(report['run_script_path'])}")

    baseline = report.get("baseline")
    if baseline is not None:
        print()
        delta_pct = baseline["delta_pct"]
        parts = [f"instance_count={delta_pct['instance_count']}"]
        if "area_um2" in delta_pct:
            parts.append(f"area_um2={delta_pct['area_um2']}")
        if "critical_path_ns" in delta_pct:
            parts.append(f"critical_path_ns={delta_pct['critical_path_ns']}")
        print(f"baseline: ref={baseline['ref']} delta_pct: {', '.join(parts)}")

    equivalence = report.get("equivalence")
    if equivalence is not None:
        print()
        print(f"equivalence: {equivalence['status']}")

    restructuring = report.get("restructuring")
    if restructuring is not None:
        print()
        print(
            f"restructuring: converged={restructuring['converged']} "
            f"target={restructuring['target_period_ns']:.4f}ns "
            f"delay {restructuring['initial_worst_path_delay_ns']:.4f}ns -> "
            f"{restructuring['final_worst_path_delay_ns']:.4f}ns "
            f"({len(restructuring['resizes_applied'])} resize(s), "
            f"{restructuring['iterations_used']} iteration(s))"
        )
        if restructuring["gave_up_reason"]:
            print(f"  gave_up_reason: {restructuring['gave_up_reason']}")
        if restructuring["restructured_netlist_path"]:
            # `restructured_netlist_path` stays the bare `None` (falsy,
            # never printed) when no resize was applied; when it is the
            # `{path, scope}` object (issue #1844), render it the same way
            # as `netlist_path`/`script_path` above.
            print(
                "  restructured_netlist_path: "
                f"{render_path_field(restructuring['restructured_netlist_path'])}"
            )

    arithmetic = report.get("arithmetic")
    if arithmetic is not None:
        _print_arithmetic(arithmetic)

    print_sensitivity(report.get("sensitivity"))


def _print_preplacement_repair(stage: dict | None) -> None:
    if stage is None:
        return
    print(f"preplacement_repair: {stage['status']}")
    path = stage["repaired_netlist_path"]
    if path is not None:
        print(f"  repaired_netlist_path: {render_path_field(path)}")
    if (checks := stage.get("verification")) is not None:
        instances = checks["deltas"]["instances"]
        proof = checks.get("equivalence", {})
        proven = "accepted_on" not in proof
        print(
            f"  verified: connectivity, scope, {'equivalence, ' if proven else ''}"
            f"determinism; {instances['after'] - instances['before']:+d} instances"
        )
        if not proven:
            print(f"  equivalence NOT proven: {proof['reason']}")
    print(f"  {stage['disclosure']}")


def _print_genlib(report: dict) -> None:
    """Render the genlib path's `synthesis.abc_genlib` block (issue #11667) --
    one line naming the generated library, only when the run used one."""
    genlib = (report.get("synthesis") or {}).get("abc_genlib") or {}
    if genlib.get("path"):
        print(
            f"abc_genlib: {render_path_field(genlib['path'])} "
            f"({len(genlib['cells'])} liberty cells; ABC constraints not applied)"
        )


def _print_cell_exclusions(report: dict) -> None:
    """Render the `cell_exclusions` block (issue #2382) -- only worth a line
    when this run actually excluded something (or was asked to).

    A library with no built-in exclusion entry and a request with no
    `constraints.dont_use` has nothing to report here, so the whole block is
    skipped. `.get()` because a committed pre-#2382 report read back by
    `--check` has no such block.

    A courtesy rendering of the JSON contract, not part of it -- see
    ``docs/json-contract.md``. Split out of `_print_text` (the same shape
    `_print_arithmetic` already uses) to keep that function under the repo's
    cyclomatic-complexity ratchet.
    """
    cell_exclusions = report.get("cell_exclusions") or {}
    if not (cell_exclusions.get("effective") or cell_exclusions.get("requested")):
        return
    print()
    print(
        f"cell_exclusions: mode={cell_exclusions['mode']} "
        f"effective={len(cell_exclusions['effective'])} "
        f"(requested={len(cell_exclusions['requested'])}, "
        f"library_defaults={len(cell_exclusions['library_defaults'])})"
    )
    for pattern in cell_exclusions["effective"]:
        print(f"  {pattern}")
    # Issue #11930: patterns a sequential cell in the netlist still matches.
    not_applied = cell_exclusions.get("not_applied", [])
    for entry in not_applied:
        print(f"  {entry['pattern']} NOT applied: {', '.join(entry['cells'])}")
    if not (cell_exclusions["effective"] or not_applied):
        print("  (none applied -- abc -dont_use unsupported by this build)")
