#!/usr/bin/env python3
"""Per-module coverage floor, a ratchet not a target (issue #3312).

Follow-up to the report-only coverage measurement of #3223
(`docs/guides/test-coverage.md`). `coverage-baseline.json` (repo root) records
a line and a branch floor, in percent, per `src/` module, mirroring
`scripts/check_type_baseline.py` / `type-baseline.json`:

* Check mode (default) reads the `coverage.json` that CI combines from the
  Python 3.12 shards and fails when a baselined module's line or branch coverage drops
  more than `tolerance_pct` below its floor, or when the *total* does, or when
  a module absent from the baseline lands below `new_module_floor_pct`. A
  module that improves, or that disappears, never fails: the floor is only
  re-tightened on purpose.
* `--update-baseline` rewrites the floors from one or more reports. With
  several reports each floor is the *minimum* across them, because coverage of
  skip-gated tests (Docker/oracle-only) varies run to run; seed it from
  completed `main` runs (the `coverage-report` artifact), not one run.

Floors are rounded *down* to one decimal so a rerun of the same report always
passes. Modules with no branches have no branch floor.

`--module` (repeatable, issue #10132) narrows the check to the named modules
of a *subset* run -- only the tests that exercise the files a PR changes -- and
never checks the total. PR CI collects no coverage, so without it a floor
breach first surfaces when the merge queue ejects the PR. A subset can only
*lower* a module's coverage, so a scoped pass is trustworthy, and a scoped
failure means the test selection or the change needs work. It cannot be
combined with `--update-baseline` (a subset report must never seed the floors).

Usage::

    # CI's step (reads the report ci_combine_coverage.py just wrote)
    python3 scripts/check_coverage_baseline.py coverage.json

    # local pre-queue check of the modules a PR changes
    # (docs/guides/test-coverage.md#pre-queue-scoped-check)
    python3 scripts/check_coverage_baseline.py coverage.json \
        --module src/klayout_tools/gen_spec.py --module src/klayout_tools/gen.py

    # re-seed from completed main runs (download the coverage-report artifacts)
    python3 scripts/check_coverage_baseline.py --update-baseline \
        run1/coverage.json run2/coverage.json
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BASELINE_PATH = REPO_ROOT / "coverage-baseline.json"
BASELINE_SCHEMA_VERSION = 1
DEFAULT_TOLERANCE_PCT = 1.0
DEFAULT_NEW_MODULE_FLOOR_PCT = 80.0
# The only tree [tool.coverage.run] measures and the baseline keys.
MODULE_PREFIX = "src/klayout_tools/"
# Not measured (pyproject's [tool.coverage.run] omits it), so never reported.
OMITTED_PART = "_vendor"

# (line %, branch % or None when the module has no branches)
Pcts = tuple[float, "float | None"]


def _pct(covered: int, total: int) -> float | None:
    return None if total == 0 else 100.0 * covered / total


def _floor1(value: float) -> float:
    return math.floor(value * 10 + 1e-9) / 10


def module_pcts(report: dict) -> dict[str, Pcts]:
    """Per-file `(line %, branch %)` from a coverage.py JSON report."""
    out: dict[str, Pcts] = {}
    for name, entry in report.get("files", {}).items():
        # Tests that import generated modules from tmp dirs get measured too;
        # only repo-relative paths are stable enough to baseline.
        if Path(name).is_absolute():
            continue
        s = entry["summary"]
        line = _pct(s["covered_lines"], s["num_statements"])
        # A file with no statements (e.g. an empty __init__) is fully covered.
        out[Path(name).as_posix()] = (
            100.0 if line is None else line,
            _pct(s.get("covered_branches", 0), s.get("num_branches", 0)),
        )
    return out


def total_pcts(report: dict) -> Pcts:
    t = report.get("totals", {})
    line = _pct(t.get("covered_lines", 0), t.get("num_statements", 0))
    return (100.0 if line is None else line,
            _pct(t.get("covered_branches", 0), t.get("num_branches", 0)))  # fmt: skip


def _branch_measured_modules(report: dict) -> set[str]:
    """Distinguish missing branch measurements from measured zero branches."""
    if report.get("meta", {}).get("branch_coverage") is False:
        return set()
    return {
        Path(name).as_posix()
        for name, entry in report.get("files", {}).items()
        if {"num_branches", "covered_branches"} <= entry["summary"].keys()
    }


def _min_opt(a: float | None, b: float | None) -> float | None:
    if a is None or b is None:
        return a if b is None else b
    return min(a, b)


def build_baseline(
    reports: list[dict],
    tolerance_pct: float = DEFAULT_TOLERANCE_PCT,
    new_module_floor_pct: float = DEFAULT_NEW_MODULE_FLOOR_PCT,
) -> dict:
    """Floors = per-module minimum over `reports`, rounded down to 0.1."""
    modules: dict[str, Pcts] = {}
    for report in reports:
        for name, (line, branch) in module_pcts(report).items():
            if name in modules:
                prev_line, prev_branch = modules[name]
                modules[name] = (min(prev_line, line), _min_opt(prev_branch, branch))
            else:
                modules[name] = (line, branch)
    totals = [total_pcts(r) for r in reports]
    total_line = min(t[0] for t in totals)
    branches = [t[1] for t in totals if t[1] is not None]
    return {
        "schema_version": BASELINE_SCHEMA_VERSION,
        "generated_by": (
            f"scripts/check_coverage_baseline.py --update-baseline "
            f"({len(reports)} report(s))"
        ),
        "tolerance_pct": tolerance_pct,
        "new_module_floor_pct": new_module_floor_pct,
        "total": {
            "line": _floor1(total_line),
            "branch": _floor1(min(branches)) if branches else None,
        },
        "modules": {
            name: {
                "line": _floor1(line),
                "branch": None if branch is None else _floor1(branch),
            }
            for name, (line, branch) in sorted(modules.items())
        },
    }


def _regression(
    label: str, kind: str, cur: float | None, floor: float | None, tol: float
) -> str | None:
    """The breach line for one metric, or None when it meets its floor."""
    if floor is None or cur is None or cur >= floor - tol:
        return None
    return f"{label}: {kind} {cur:.1f}% < floor {floor:.1f}% (tolerance {tol:.1f})"


def _check_module(
    name: str, pcts: Pcts, base_modules: dict, tol: float, new_floor: float
) -> tuple[list[str], list[str]]:
    """`(regressions, new_module_failures)` for one measured module."""
    line, branch = pcts
    floors = base_modules.get(name)
    if floors is None:
        if line < new_floor:
            return [], [f"{name}: line {line:.1f}% < new-module floor {new_floor:.1f}%"]
        return [], []
    regressions: list[str] = []
    for kind, cur in (("line", line), ("branch", branch)):
        found = _regression(name, kind, cur, floors.get(kind), tol)
        if found is not None:
            regressions.append(found)
    return regressions, []


def _met(kind: str, cur: float | None, floor: float | None) -> str | None:
    """How one metric of a module that passed relates to its floor."""
    if cur is None:
        return None
    if floor is None:
        return f"{kind} {cur:.1f}% (no floor)"
    return f"{kind} {cur:.1f}% (floor {floor:.1f}%)"


def compare(report: dict, baseline: dict) -> tuple[list[str], list[str]]:
    """Return `(regressions, new_module_failures)` as human-readable lines."""
    tol = baseline.get("tolerance_pct", DEFAULT_TOLERANCE_PCT)
    new_floor = baseline.get("new_module_floor_pct", DEFAULT_NEW_MODULE_FLOOR_PCT)
    regressions: list[str] = []
    new_failures: list[str] = []

    base_modules = baseline.get("modules", {})
    for name, pcts in sorted(module_pcts(report).items()):
        found, new = _check_module(name, pcts, base_modules, tol, new_floor)
        regressions += found
        new_failures += new
    t_line, t_branch = total_pcts(report)
    total = baseline.get("total", {})
    for kind, cur in (("line", t_line), ("branch", t_branch)):
        found = _regression("TOTAL", kind, cur, total.get(kind), tol)
        if found is not None:
            regressions.append(found)
    return regressions, new_failures


def compare_scoped(
    report: dict, baseline: dict, modules: list[str]
) -> tuple[list[str], list[str], list[str], list[str]]:
    """`compare` restricted to `modules`: `(regressions, new_failures, ok, unusable)`.

    Same per-module floors, tolerance and new-module policy; the total is not
    checked, because a subset run cannot establish it. `unusable` carries
    diagnostics for absent modules and unmeasured required branch metrics;
    `ok` carries one line per selected module at or above its floor(s).
    """
    tol = baseline.get("tolerance_pct", DEFAULT_TOLERANCE_PCT)
    new_floor = baseline.get("new_module_floor_pct", DEFAULT_NEW_MODULE_FLOOR_PCT)
    base_modules = baseline.get("modules", {})
    measured = module_pcts(report)
    branch_measured = _branch_measured_modules(report)
    regressions: list[str] = []
    new_failures: list[str] = []
    ok: list[str] = []
    unusable: list[str] = []
    for name in sorted(set(modules)):
        pcts = measured.get(name)
        if pcts is None:
            unusable.append(f"selected module not in the report: {name}")
            continue
        floors = base_modules.get(name)
        if (
            floors is not None
            and floors.get("branch") is not None
            and name not in branch_measured
        ):
            unusable.append(
                f"{name}: branch coverage was not measured "
                f"(floor {floors['branch']:.1f}%)"
            )
            continue
        found, new = _check_module(name, pcts, base_modules, tol, new_floor)
        regressions += found
        new_failures += new
        if not found and not new:
            if floors is None:
                ok.append(
                    f"{name}: new module, line {pcts[0]:.1f}% "
                    f">= new-module floor {new_floor:.1f}%"
                )
                continue
            met = [
                part
                for kind, cur, floor in (
                    ("line", pcts[0], floors.get("line")),
                    ("branch", pcts[1], floors.get("branch")),
                )
                if (part := _met(kind, cur, floor)) is not None
            ]
            ok.append(f"{name}: {', '.join(met)}")
    return regressions, new_failures, ok, unusable


def _selectable_module(raw: str) -> str | None:
    """Repo-relative path for a `--module` argument, or None when it is not a
    measured source module that exists on this branch (a deleted module is
    simply left out of the selection)."""
    path = Path(raw)
    if path.is_absolute() or ".." in path.parts or OMITTED_PART in path.parts:
        return None
    name = path.as_posix()
    if not name.startswith(MODULE_PREFIX) or path.suffix != ".py":
        return None
    if not (REPO_ROOT / name).is_file():
        return None
    return name


def _select_modules(requested: list[str]) -> list[str] | None:
    """Validated, de-duplicated `--module` selections, or None (after saying
    which, and why) when any of them is not a selectable module."""
    selected: list[str] = []
    invalid: list[str] = []
    for raw in requested:
        name = _selectable_module(raw)
        if name is None:
            invalid.append(raw)
        elif name not in selected:
            selected.append(name)
    if invalid:
        for raw in invalid:
            print(
                f"check_coverage_baseline: invalid --module selection: {raw}",
                file=sys.stderr,
            )
        print(
            "Select measured source modules by repo-relative path, e.g. "
            f"{MODULE_PREFIX}gen_spec.py; a module this PR deletes is simply "
            "left out of the selection.",
            file=sys.stderr,
        )
        return None
    return selected


def _load_reports(paths: list[Path]) -> list[dict] | None:
    reports = []
    for p in paths:
        if not p.is_file():
            print(f"check_coverage_baseline: no such report: {p}", file=sys.stderr)
            return None
        reports.append(json.loads(p.read_text(encoding="utf-8")))
    return reports


def _print_failures(
    regressions: list[str], new_failures: list[str], scoped: bool
) -> None:
    summary = (f"{len(regressions)} coverage regression(s), "
               f"{len(new_failures)} under-covered new module(s):")  # fmt: skip
    print(f"::error::{summary}", file=sys.stderr)
    print(summary, file=sys.stderr)
    for line in regressions + new_failures:
        print(f"  {line}")
    if scoped:
        print(
            "\nThe test subset did not exercise every line the merge queue's "
            "full run does. Widen it and re-run "
            "(docs/guides/test-coverage.md#pre-queue-scoped-check); never "
            "re-seed the baseline from a subset report.",
            file=sys.stderr,
        )
    else:
        print(
            "\nAdd tests. If the drop is intended, with reviewer sign-off, "
            "re-seed from completed main runs:\n"
            "  python3 scripts/check_coverage_baseline.py --update-baseline "
            "<coverage.json>...",
            file=sys.stderr,
        )


def _run_scoped(
    report: dict, baseline: dict, selected: list[str], baseline_path: Path
) -> int:
    regressions, new_failures, ok, unusable = compare_scoped(report, baseline, selected)
    for line in ok:
        print(f"OK: {line}")
    for problem in unusable:
        print(f"check_coverage_baseline: {problem}", file=sys.stderr)
    if unusable:
        print(
            "Collect the report with --cov --cov-branch over tests that import "
            "the module; unmeasured modules or metrics cannot be checked.",
            file=sys.stderr,
        )
    if regressions or new_failures:
        _print_failures(regressions, new_failures, scoped=True)
        return 2 if unusable else 1
    if unusable:
        return 2
    print(
        f"OK: scoped coverage at or above the floors in {baseline_path.name} "
        f"({len(selected)} selected module(s)); the TOTAL is not checked by a "
        "scoped run."
    )  # fmt: skip
    return 0


def _update_baseline(baseline_path: Path, reports: list[dict]) -> int:
    old = {}
    if baseline_path.exists():
        old = json.loads(baseline_path.read_text(encoding="utf-8"))
    data = build_baseline(
        reports,
        old.get("tolerance_pct", DEFAULT_TOLERANCE_PCT),
        old.get("new_module_floor_pct", DEFAULT_NEW_MODULE_FLOOR_PCT),
    )
    baseline_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote floors for {len(data['modules'])} module(s) to {baseline_path}.")
    return 0


def _check_report(
    report: dict, baseline: dict, baseline_path: Path, selected: list[str] | None
) -> int:
    """Check one report; scoped to `selected` when given, every module and the
    total otherwise."""
    if selected is not None:
        return _run_scoped(report, baseline, selected, baseline_path)
    regressions, new_failures = compare(report, baseline)
    if regressions or new_failures:
        _print_failures(regressions, new_failures, scoped=False)
        return 1
    print(f"OK: coverage at or above the floors in {baseline_path.name} "
          f"({len(baseline.get('modules', {}))} modules).")  # fmt: skip
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("reports", nargs="+", type=Path, help="coverage.json file(s)")
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE_PATH)
    parser.add_argument(
        "--update-baseline",
        action="store_true",
        help="rewrite the floors from the report(s) instead of checking",
    )
    parser.add_argument(
        "--module",
        action="append",
        default=[],
        metavar="PATH",
        help=(
            "check only this module of a subset report (repeatable), e.g. "
            "src/klayout_tools/gen_spec.py; never checks the total"
        ),
    )
    args = parser.parse_args(argv)

    selected: list[str] | None = None
    if args.module:
        if args.update_baseline:
            print(
                "check_coverage_baseline: --module cannot be combined with "
                "--update-baseline: the floors are seeded from full-suite "
                "reports only.",
                file=sys.stderr,
            )
            return 2
        selected = _select_modules(args.module)
        if selected is None:
            return 2

    reports = _load_reports(args.reports)
    if reports is None:
        return 2
    if args.update_baseline:
        return _update_baseline(args.baseline, reports)

    if len(reports) != 1:
        print("check mode takes exactly one coverage.json", file=sys.stderr)
        return 2
    if not args.baseline.exists():
        print(
            f"check_coverage_baseline: baseline missing: {args.baseline}",
            file=sys.stderr,
        )
        return 2
    baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
    return _check_report(reports[0], baseline, args.baseline, selected)


if __name__ == "__main__":
    sys.exit(main())
