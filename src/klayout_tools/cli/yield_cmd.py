"""``klt yield`` command: serialise the statistical yield report as text or
JSON.

Output goes through the shared envelope helpers in :mod:`.output`, as with
every other ``klt`` subcommand -- see ``docs/json-contract.md``.

Exit codes (see ``docs/cli/yield.md`` for the full table):
    0 - analysis ran; every declared criterion (target_yield, target_sigma,
        min_converged_samples, and each count criterion of an operating
        point) was met (or none was declared). With ``--check``: every input
        the report names re-hashes to the digest it recorded
    1 - failed to run (bad/missing input, no spec limits, a sample set too
        small to carry a confidence interval, an invalid count pair, native
        extension not built) --
        returned by ``emit_error`` as ``output.ERROR_EXIT_CODE``. With
        ``--check``: the report itself is missing or unreadable
    3 - analysis ran; at least one measurement's yield or sigma claim, or at
        least one operating point's count criterion, was not met at the
        stated confidence (status "fail"). With ``--check``: an input was
        edited, cannot be located, or has no recorded digest (``drifted``)
    4 - analysis ran; nothing failed but the evidence is insufficient to
        decide (status "insufficient_evidence": fewer converged samples than
        min_converged_samples, or a target_sigma that is not evaluable)
(2 is reserved for argparse usage errors, as with every other ``klt``
subcommand.)

Exit code 3 matches ``klt sim``'s "ran successfully, a limit was missed"
precedent rather than inventing a new number, and ``--check``'s 0/3/1 match
``klt sim --check``'s match/drifted/unreadable.
"""

import argparse

from ..yield_analysis import YieldError, run_yield
from ..yield_report_check import check_yield_report
from ._stdout_encoding import escaped
from .output import (
    EXIT_USAGE_ERROR,
    emit_error,
    emit_success,
    render_check_text,
)

EXIT_PASS = 0
EXIT_TARGET_MISSED = 3
EXIT_INSUFFICIENT_EVIDENCE = 4
EXIT_DRIFTED = 3

#: The analysis options ``--check`` refuses by name: it re-hashes a finished
#: report and runs none of the analysis they shape.
_ANALYSIS_OPTIONS = (
    ("--limits", "limits"),
    ("--confidence", "confidence"),
    ("--target-ci-halfwidth", "target_ci_halfwidth"),
    ("--min-samples", "min_samples"),
    ("--measurement", "measurement"),
)


def run(args: argparse.Namespace) -> int:
    if args.samples is None and args.check is None:
        return emit_error(
            "yield",
            "a samples document is required, or --check REPORT to re-verify a "
            "finished report",
            args.format,
            exit_code=EXIT_USAGE_ERROR,
        )
    if args.check is not None:
        return _check(args)

    measurements = None
    if args.measurement:
        measurements = [name for spec in args.measurement for name in spec.split(",")]
        measurements = [name.strip() for name in measurements if name.strip()]
        if not measurements:
            return emit_error("yield", "--measurement given but empty", args.format)

    try:
        report = run_yield(
            args.samples,
            limits_path=args.limits,
            confidence=args.confidence,
            target_ci_halfwidth=args.target_ci_halfwidth,
            min_samples=args.min_samples,
            measurements=measurements,
        )
    except YieldError as exc:
        return emit_error("yield", str(exc), args.format)

    emit_success(report, args.format, print_yield_report)

    if report["status"] == "fail":
        return EXIT_TARGET_MISSED
    if report["status"] == "insufficient_evidence":
        return EXIT_INSUFFICIENT_EVIDENCE
    return EXIT_PASS


def _check(args: argparse.Namespace) -> int:
    """``klt yield --check REPORT``. The samples positional is already
    refused by argparse (the two are one mutually exclusive input slot); the
    analysis options are refused here, by name."""
    given = [
        flag for flag, dest in _ANALYSIS_OPTIONS if getattr(args, dest) is not None
    ]
    if given:
        return emit_error(
            "yield",
            "--check re-hashes a finished report's recorded inputs and cannot "
            "be combined with " + ", ".join(given),
            args.format,
            exit_code=EXIT_USAGE_ERROR,
        )
    try:
        result = check_yield_report(args.check)
    except YieldError as exc:
        return emit_error("yield", str(exc), args.format)
    emit_success(result, args.format, _render_check)
    return EXIT_PASS if result["status"] == "match" else EXIT_DRIFTED


def _render_check(result: dict) -> None:
    render_check_text(result)
    for check in result["checks"]:
        if check.get("error"):
            print(f"      error: {escaped(check['error'])}")
    if result.get("note"):
        print(f"note: {escaped(result['note'])}")


def _fmt(value, spec: str = ".6g") -> str:
    return "-" if value is None else format(value, spec)


#: How a ``met`` verdict reads in the text report -- for the measurement and
#: for each corner of a per-corner ``target_sigma`` gate (issue #9408).
_MET_TEXT = {True: "met", False: "NOT met", None: "not evaluable"}


def _print_qualification(m: dict) -> None:
    """Print the issue-#2873 ``sigma_target`` / ``converged_n`` lines for one
    measurement (each only when present), followed by one line per corner
    when the sigma target was judged per corner (issue #9408)."""
    st = m.get("sigma_target")
    if st is not None:
        corners = st.get("corners") or []
        print(
            f"  sigma target: k={_fmt(st['k'])} "
            f"sigma_to_spec={_fmt(st['sigma_to_spec'], '.4f')} "
            f"lower_bound={_fmt(st['lower_bound'], '.4f')} -> {_MET_TEXT[st['met']]}"
            + (" (pooled figures; verdict per corner)" if corners else "")
            + (f" ({st['reason']})" if st.get("reason") and not corners else "")
        )
        for c in corners:
            print(
                f"    corner {c['corner']}: n={c['n']} "
                f"sigma_to_spec={_fmt(c['sigma_to_spec'], '.4f')} "
                f"lower_bound={_fmt(c['lower_bound'], '.4f')} -> {_MET_TEXT[c['met']]}"
                + (f" ({c['reason']})" if c.get("reason") else "")
            )
    cn = m.get("converged_n")
    if cn is not None:
        print(
            f"  converged N: {cn['n_converged']} of {cn['n_requested']} "
            f"requested (min {cn['min_converged_samples']}) -> {cn['verdict']}"
        )


def _print_negative_control(nc: dict | None) -> None:
    if nc is None:
        print("  negative control: none declared")
    elif nc["verdict"] == "not_applicable":
        print(f"  negative control: not_applicable -- {nc['reason']}")
    else:
        nc_emp = nc["yield"]["empirical"]
        nc_ci = nc_emp["confidence_interval"]
        desc = f" ({nc['description']})" if nc.get("description") else ""
        print(
            f"  negative control{desc}: {nc['verdict']} -- yield "
            f"{nc_emp['estimate']:.6f} [{nc_ci['low']:.6f}, {nc_ci['high']:.6f}] "
            f"vs nominal {nc['nominal_empirical_estimate']:.6f}, N={nc['n']}"
        )


def _print_operating_point(p: dict) -> None:
    """Print one count entry's report (issue #9989): the operating point's
    carried-through provenance, then one comparison line per criterion with
    the exact interval and precision verdict it was graded against."""
    print()
    print(f"{p['name']}  status: {p['status']}  criteria: {len(p['criteria'])}")
    if p.get("seed") is not None:
        print(f"  seed: {p['seed']}")
    stop = p.get("stop")
    if stop is not None:
        cap = stop.get("cap")
        print(
            f"  stop: {stop['outcome']}" + (f" (cap {cap})" if cap is not None else "")
        )
    for c in p["criteria"]:
        ci = c["estimate"]["confidence_interval"]
        ss = c["sample_size"]
        print(
            f"  criterion {c['name']} [{c['unit']}]: "
            f"{c['numerator']}/{c['denominator']} "
            f"{c['statistic']}={c['value']:.6f} "
            f"{c['comparator']} {_fmt(c['threshold'])} -> "
            f"{_MET_TEXT[c['verdict'] == 'pass']}"
        )
        print(
            f"    interval [{ci['low']:.6f}, {ci['high']:.6f}] "
            f"at {c['estimate']['confidence']:.0%}, N={c['denominator']}; "
            f"precision {ss['verdict']} "
            f"(+/-{ss['observed_ci_halfwidth']:.6f} vs target "
            f"+/-{ss['target_ci_halfwidth']})"
        )
    nc = p.get("negative_control")
    if nc is None:
        print("  negative control: none declared")
    elif nc.get("verdict") == "not_applicable":
        print(f"  negative control: not_applicable -- {nc['reason']}")
    else:
        estimate = nc["estimate"]
        ci = estimate["confidence_interval"]
        desc = f" ({nc['description']})" if nc.get("description") else ""
        print(
            f"  negative control{desc} [{nc['unit']}]: "
            f"{nc['numerator']}/{nc['denominator']} = "
            f"{estimate['estimate']:.6f} [{ci['low']:.6f}, {ci['high']:.6f}] "
            f"at {estimate['confidence']:.0%}, N={nc['denominator']}"
        )
    for warning in p["warnings"]:
        print(f"  warning: {warning}")


def print_yield_report(report: dict) -> None:
    """The text form of a yield report -- shared with ``klt yield-campaign``,
    which prints its own ``campaign`` header and then delegates here."""
    print(f"samples: {report['samples']}")
    if report.get("limits"):
        print(f"limits: {report['limits']}")
    source = report["source"]
    print(f"source: {source['kind']}  samples_analyzed: {source['sample_count']}")
    print(
        f"confidence: {report['confidence']}  "
        f"target_ci_halfwidth: {report['target_ci_halfwidth']}"
    )
    operating_points = report.get("operating_points") or []
    status_line = (
        f"status: {report['status']}  measurements: {report['measurement_count']}"
    )
    # Issue #9989: the count line is appended only when count entries were
    # graded, so a sample-array report's text is byte-for-byte unchanged.
    if operating_points:
        status_line += f"  operating_points: {len(operating_points)}"
    print(status_line)

    for m in report["measurements"]:
        _print_measurement(m)
    for p in operating_points:
        _print_operating_point(p)

    warnings = report.get("warnings") or []
    if warnings:
        print()
        print("warnings:")
        for warning in warnings:
            print(f"  {warning}")


def _print_measurement(m: dict) -> None:
    unit = f" [{m['unit']}]" if m.get("unit") else ""
    print()
    print(f"{m['name']}{unit}  status: {m['status']}  N: {m['n']}")
    limits = m["limits"]
    min_op = ">" if limits.get("exclusive_min") else ">="
    max_op = "<" if limits.get("exclusive_max") else "<="
    print(
        f"  limits: min({min_op})={_fmt(limits.get('min'))} "
        f"max({max_op})={_fmt(limits.get('max'))} "
        f"target_yield={_fmt(limits.get('target_yield'))}"
    )
    dist = m["distribution"]
    print(
        f"  fit ({dist['model']}): mean={_fmt(dist['mean'])} "
        f"stddev={_fmt(dist['stddev'])} "
        f"normality={dist['normality']['verdict']}"
    )
    emp = m["yield"]["empirical"]
    print(
        f"  yield (empirical, {emp['method']}): {emp['estimate']:.6f} "
        f"[{emp['confidence_interval']['low']:.6f}, "
        f"{emp['confidence_interval']['high']:.6f}] "
        f"at {emp['confidence']:.0%}, N={emp['n']}"
    )
    norm = m["yield"]["normal"]
    if norm is None:
        print("  yield (normal fit): - (degenerate fit)")
    else:
        print(
            f"  yield (normal, {norm['method']}): {norm['estimate']:.6f} "
            f"[{norm['confidence_interval']['low']:.6f}, "
            f"{norm['confidence_interval']['high']:.6f}] "
            f"at {norm['confidence']:.0%}, N={norm['n']}"
        )
    vr = m["yield"]["variance_reduced"]
    if vr is not None:
        sampling = m["sampling"]
        extra = (
            f" replicates={sampling['replicates']}"
            if sampling.get("replicates") is not None
            else (
                f" effective_n={sampling['effective_sample_size']:.1f}"
                if sampling.get("effective_sample_size") is not None
                else ""
            )
        )
        print(
            f"  yield ({sampling['strategy']}, {vr['method']}): "
            f"{vr['estimate']:.6f} "
            f"[{vr['confidence_interval']['low']:.6f}, "
            f"{vr['confidence_interval']['high']:.6f}] "
            f"at {vr['confidence']:.0%}, N={vr['n']}{extra}"
        )
    cap = m["capability"]
    cpk_ci = cap["cpk_confidence_interval"]
    ci_text = "" if cpk_ci is None else f" [{cpk_ci['low']:.4f}, {cpk_ci['high']:.4f}]"
    print(
        f"  capability: cp={_fmt(cap['cp'], '.4f')} "
        f"cpk={_fmt(cap['cpk'], '.4f')}{ci_text} "
        f"sigma_to_spec={_fmt(cap['sigma_to_spec'], '.4f')} "
        f"limiting={cap['limiting_side'] or '-'}"
    )
    _print_qualification(m)
    ss = m["sample_size"]
    print(
        f"  sample size: {ss['verdict']} (N={ss['n']}, "
        f"required>={ss['required_n']}, "
        f"observed +/-{ss['observed_ci_halfwidth']:.6f} vs target "
        f"+/-{ss['target_ci_halfwidth']})"
    )
    if limits.get("target_yield") is not None:
        needed = ss["required_n_for_target"]
        print(
            "    to claim target_yield="
            f"{limits['target_yield']}: "
            + (
                f"N>={needed}"
                if needed is not None
                else "unreachable at the observed pass rate"
            )
        )
    vr_ss = ss.get("variance_reduced")
    if vr_ss is not None:
        print(
            f"    variance-reduced ({m['sampling']['strategy']}): "
            f"{vr_ss['verdict']} "
            f"(observed +/-{vr_ss['observed_ci_halfwidth']:.6f} vs target "
            f"+/-{vr_ss['target_ci_halfwidth']})"
        )
    _print_negative_control(m.get("negative_control"))
    check = m.get("analytic_cross_check")
    if check is not None:
        print(
            f"  analytic cross-check ({check['kind']}): {check['verdict']} -- "
            f"analytic stddev={check['analytic_stddev']:.6g} "
            f"empirical stddev={check['empirical_stddev']:.6g} "
            f"[{check['empirical_stddev_confidence_interval']['low']:.6g}, "
            f"{check['empirical_stddev_confidence_interval']['high']:.6g}] "
            f"(delta {check['stddev_relative_delta']:+.2%})"
        )
    for warning in m["warnings"]:
        print(f"  warning: {warning}")
