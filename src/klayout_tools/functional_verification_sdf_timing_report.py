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
from collections.abc import Sequence
from typing import Any

from ._artifact_envelope import RepoRoot
from ._artifact_envelope import hashed_path_envelope as _hashed_path_envelope
from .env_provenance_repo import output_root
from .functional_verification_base import FunctionalVerificationError
from .functional_verification_sdf_timing_monitors import (
    _EVALUATED_KINDS,
    EVENTS_NEVER_SEEN,
    TIMING_CHECKS_TEST,
    _Declared,
)

_FS_PER_NS = 10**6
#: Violations, and unevaluated checks per reason, listed in the report before
#: the count alone stands: a large post-route SDF violates in the thousands.
_MAX_LISTED = 50


def _entry(check: _Declared, **extra: Any) -> dict[str, Any]:
    """One check as a report lists it: its kind, instance and pins as the
    SDF spells them, then the caller's fields."""
    return {
        "check": check.kind,
        "instance": check.instance,
        "pins": [pin.sdf for pin in check.pins],
        **extra,
    }


def _test_at(tests: Sequence[dict[str, Any]], time_ns: float) -> str | None:
    """The first of ``tests`` whose recorded end time is at or after
    ``time_ns`` -- a cocotb module's tests share one simulation, so its
    clock runs on across them -- or ``None`` when the end times are not
    numbers in non-decreasing order, or all lie before the violation."""
    ends: list[float] = []
    for test in tests:
        end = test.get("sim_time_ns")
        if not isinstance(end, (int, float)):
            return None
        ends.append(end)
    if any(later < earlier for earlier, later in zip(ends, ends[1:], strict=False)):
        return None
    later = [index for index, end in enumerate(ends) if end >= time_ns]
    return tests[later[0]]["name"] if later else None


def _read_log(path: str) -> list[list[str]]:
    """The monitor log's rows, each split into words."""
    with open(path, encoding="utf-8", errors="replace") as handle:
        return [words for line in handle if (words := line.split())]


def _violation(
    check: _Declared,
    words: list[str],
    spec: dict[str, Any],
    run_tests: list,
    bench: str,
) -> dict[str, Any]:
    """One ``V`` row as the report lists it."""
    sub, time_ns = int(words[2]), int(words[4]) / _FS_PER_NS
    return _entry(
        check,
        violation=_EVALUATED_KINDS[check.kind][sub],
        limit_ns=check.limits_fs[sub] / _FS_PER_NS,
        observed_ns=int(words[3]) / _FS_PER_NS,
        time_ns=time_ns,
        seed=spec["seed"],
        test=_test_at(run_tests, time_ns) or bench,
    )


def timing_checks_report(
    checks: Sequence[_Declared],
    log_path: str,
    run_specs: Sequence[dict[str, Any]],
    tests: Sequence[dict[str, Any]],
    bench: str,
    repo_root: RepoRoot,
) -> dict[str, Any]:
    """``environment.sdf.timing_checks``: the declared, evaluated and
    violated counts, the violations (the first ``_MAX_LISTED``), and each
    unevaluated check under its reason (as many each). One ``vvp`` run
    appends to the log from its ``RUN`` line; a row belongs to the run whose
    seed that line names, or to the only run there was."""
    by_ident = {check.ident: check for check in checks}
    spec_of_seed = {
        spec["seed"]: spec for spec in run_specs if spec["seed"] is not None
    }
    single = run_specs[0] if len(run_specs) == 1 else None
    evaluated: set[int] = set()
    violations: list[dict[str, Any]] = []
    spec = single
    for words in _read_log(log_path):
        if words[0] == "RUN":
            spec = single or spec_of_seed.get(int(words[1]))
            continue
        check = by_ident.get(int(words[1])) if len(words) > 1 else None
        if spec is None or check is None or not check.refs:
            continue
        if words[0] == "E":
            evaluated.add(check.ident)
        elif words[0] == "V" and len(words) == 5:
            run_tests = [
                test
                for test in tests
                if single or test.get("initial_state_seed") == spec["seed"]
            ]
            violations.append(_violation(check, words, spec, run_tests, bench))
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
        "log": _hashed_path_envelope(log_path, repo_root=output_root(repo_root)),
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
    block = timing_checks_report(
        checks, log_path, run_specs, report["tests"], bench, repo_root
    )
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
