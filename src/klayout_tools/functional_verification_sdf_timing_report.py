"""Issue #10915: ``environment.sdf.timing_checks`` from the monitors' log.

The companion of ``functional_verification_sdf_timing_monitors``, which
writes the monitors: after the runs, :func:`sdf_timing_checks_verdict` reads
what they logged -- one ``E`` line per check at its first comparison, one
``V`` line per violation, a ``RUN`` line per ``vvp`` run -- and builds the
report block every declared check appears in, either evaluated or listed
under the reason it was not. Any violation fails the run although every
bench test passed, through one ``sdf_timing_checks`` entry in ``tests``.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator, Sequence
from typing import Any

from ._artifact_envelope import RepoRoot, hashed_output_envelope
from .functional_verification_base import FunctionalVerificationError
from .functional_verification_results import testcase_intervals_ns
from .functional_verification_sdf_timing_monitors import (
    _EVALUATED_KINDS,
    EVENTS_NEVER_SEEN,
    TIMING_CHECKS_TEST,
    TIMING_RUN_PLUSARG,
    TIMING_TICK_PLUSARG,
    _Declared,
)

_FS_PER_NS = 10**6
#: Violations, and unevaluated checks per reason, listed in the report before
#: the count alone stands: a large post-route SDF violates in the thousands.
_MAX_LISTED = 50
_VVP_PRECISION = re.compile(rb":vpi_time_precision ([+-])\s*(\d+);")


def _tick_fs(build_dir: str) -> int:
    """Read the elaborated Icarus design's global time precision."""
    path = os.path.join(build_dir, "sim.vvp")
    try:
        with open(path, "rb") as handle:
            # The precision is a VVP header directive, before the first scope.
            for line in handle:
                if match := _VVP_PRECISION.fullmatch(line.strip()):
                    exponent = int(match[1] + match[2])
                    if -15 <= exponent <= 2:
                        return 10 ** (15 + exponent)
                    break
                if line.startswith(b"S_"):
                    break
    except OSError as exc:
        raise FunctionalVerificationError(
            f"options.sdf.timing_checks: cannot read Icarus precision from {path!r}"
        ) from exc
    raise FunctionalVerificationError(
        f"options.sdf.timing_checks: no supported Icarus precision in {path!r}"
    )


def timing_check_runs(
    sdf: dict[str, Any] | None, build_dir: str, run_specs: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Pass the simulator tick and a run ordinal to each timing monitor."""
    if not (sdf or {}).get("timing_checks_plan"):
        return run_specs
    tick = f"+{TIMING_TICK_PLUSARG}={_tick_fs(build_dir)}"
    return [
        {
            **spec,
            "plusargs": [f"+{TIMING_RUN_PLUSARG}={index}", tick, *spec["plusargs"]],
        }
        for index, spec in enumerate(run_specs)
    ]


def _entry(check: _Declared, **extra: Any) -> dict[str, Any]:
    """One check as a report lists it: its kind, instance and pins as the
    SDF spells them, then the caller's fields."""
    return {
        "check": check.kind,
        "instance": check.instance,
        "pins": [pin.sdf for pin in check.pins],
        **extra,
    }


def _read_log(path: str, expected_runs: int) -> Iterator[tuple[int, list[str]]]:
    """Yield each record with its run ordinal and require evidence for every run."""
    run = -1
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            words = line.split()
            if not words:
                continue
            if words[0] == "RUN":
                run += 1
                if words != ["RUN", str(run)] or run >= expected_runs:
                    raise FunctionalVerificationError(
                        f"options.sdf.timing_checks: unrecognized run evidence "
                        f"{line.strip()!r} in {path!r}"
                    )
            elif run >= 0:
                yield run, words
            else:
                raise FunctionalVerificationError(
                    f"options.sdf.timing_checks: record before first RUN in {path!r}"
                )
    if run + 1 != expected_runs:
        raise FunctionalVerificationError(
            f"options.sdf.timing_checks: expected evidence for {expected_runs} "
            f"simulation run(s), found {run + 1} in {path!r}"
        )


def _record(
    words: list[str], checks: dict[int, _Declared], log_path: str
) -> tuple[_Declared, tuple[int, ...]]:
    """Validate a comparison or violation record from the monitor."""
    kind, *tokens = words
    try:
        ident, *fields = (int(token) for token in tokens)
        check = checks[ident]
        if check.refs and kind == "E" and len(fields) == 1 and fields[0] >= 0:
            return check, ()
        if check.refs and kind == "V" and len(fields) == 3:
            sub, separation, time = fields
            if 0 <= sub < len(check.limits_fs) and min(separation, time) >= 0:
                return check, (sub, separation, time)
    except (KeyError, ValueError):
        pass
    raise FunctionalVerificationError(
        f"options.sdf.timing_checks: invalid record {' '.join(words)!r} in {log_path!r}"
    )


def _violation(
    check: _Declared,
    fields: tuple[int, ...],
    spec: dict[str, Any],
    intervals: Sequence[tuple[float, float, str]],
    bench: str,
) -> dict[str, Any]:
    """One ``V`` row as the report lists it."""
    sub, separation_fs, time_fs = fields
    time_ns = time_fs / _FS_PER_NS
    return _entry(
        check,
        violation=_EVALUATED_KINDS[check.kind][sub],
        limit_ns=check.limits_fs[sub] / _FS_PER_NS,
        observed_ns=separation_fs / _FS_PER_NS,
        time_ns=time_ns,
        seed=spec["seed"],
        test=next(
            (name for start, stop, name in intervals if start <= time_ns <= stop), bench
        ),
    )


def timing_checks_report(
    checks: Sequence[_Declared],
    log_path: str,
    run_specs: Sequence[dict[str, Any]],
    bench: str,
    repo_root: RepoRoot,
) -> dict[str, Any]:
    """``environment.sdf.timing_checks``: the declared, evaluated and
    violated counts, the violations (the first ``_MAX_LISTED``), and each
    unevaluated check under its reason (as many each). One ``vvp`` run
    appends to the log from its ``RUN`` line; a row belongs to the run whose
    ordinal that line names."""
    by_ident = {check.ident: check for check in checks}
    evaluated: set[int] = set()
    violations: list[dict[str, Any]] = []
    intervals = [testcase_intervals_ns(spec.get("results_xml")) for spec in run_specs]
    for run, words in _read_log(log_path, len(run_specs)):
        check, fields = _record(words, by_ident, log_path)
        evaluated.add(check.ident)
        if fields:
            violations.append(
                _violation(check, fields, run_specs[run], intervals[run], bench)
            )
    unevaluated: dict[str, dict[str, Any]] = {}
    for check in checks:
        if check.ident in evaluated:
            continue
        reason = check.reason or EVENTS_NEVER_SEEN
        group = unevaluated.setdefault(reason, {"count": 0, "checks": []})
        group["count"] += 1
        if len(group["checks"]) < _MAX_LISTED:
            group["checks"].append(
                _entry(check, detail=check.detail) if check.detail else _entry(check)
            )
    for group in unevaluated.values():
        group["truncated"] = group["count"] > len(group["checks"])
    return {
        "declared": len(checks),
        "evaluated": len(evaluated),
        "violation_count": len(violations),
        "violations": violations[:_MAX_LISTED],
        "violations_truncated": len(violations) > _MAX_LISTED,
        "unevaluated": unevaluated,
        # An output: it follows the request's checkout, located relative to
        # the request's directory when the handle is withheld (#11483).
        "log": hashed_output_envelope(log_path, checkout=repo_root),
    }


def _violation_message(violations: Sequence[dict[str, Any]], count: int) -> str:
    """The failed ``tests`` entry's message: the total ``count``, then up to
    three of the listed ``violations``, which may be capped below it."""
    shown = "; ".join(
        f"{v['violation']} {v['instance'] or '<root>'} {'/'.join(v['pins'])} limit "
        f"{v['limit_ns']} ns observed {v['observed_ns']} ns at {v['time_ns']} ns"
        for v in violations[:3]
    )
    more = count - len(violations[:3])
    return (
        f"{count} SDF timing check violation(s), see "
        f"environment.sdf.timing_checks: {shown}"
        + (f"; and {more} more" if more > 0 else "")
    )


def sdf_timing_checks_verdict(
    sdf: dict[str, Any] | None,
    report: dict[str, Any],
    run_specs: Sequence[dict[str, Any]],
    *,
    bench: str,
    repo_root: RepoRoot,
) -> bool:
    """After the runs, with the report dict just built: set
    ``environment.sdf.timing_checks`` from the monitor log and, when any
    check violated, fail the run -- one ``sdf_timing_checks`` entry appended
    to ``tests`` and the status and counts follow -- although every bench
    test passed. Returns whether it did; with the option off nothing changes.

    A missing log is an error: the request asked for timing checks, and a
    report without their evidence would read as a clean one."""
    plan = (sdf or {}).get("timing_checks_plan")
    if not plan:
        return False
    checks, log_path = plan
    if not os.path.isfile(log_path):
        raise FunctionalVerificationError(
            "options.sdf.timing_checks: the monitors wrote no log at "
            f"{log_path!r}, so this run has no evidence for the SDF's timing "
            "checks and cannot report them"
        )
    block = timing_checks_report(checks, log_path, run_specs, bench, repo_root)
    assert report["environment"]["sdf"] is not None
    report["environment"]["sdf"]["timing_checks"] = block
    if not block["violation_count"]:
        return False
    report["tests"].append(
        {
            "name": TIMING_CHECKS_TEST,
            "status": "failed",
            "sim_time_ns": None,
            "real_time_s": None,
            "error_type": "SdfTimingCheckViolation",
            "error_message": _violation_message(
                block["violations"], block["violation_count"]
            ),
        }
    )
    report["status"] = "fail"
    report["test_count"] += 1
    report["failed_count"] += 1
    return True
