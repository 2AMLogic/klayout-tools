"""Per-run result collection of the cocotb functional-verification flow.

Split out of ``functional_verification.py`` (the #1909 SDF-split precedent):
that module sits at its per-file size ceiling, and threading the request's
repo root into the per-seed ``results_xml`` envelope (issue #6762) would have
grown it. Names that stay in ``functional_verification.py`` are reached as
``_fv.<name>`` at call time, so monkeypatching them on
``klayout_tools.functional_verification`` still takes effect.
"""

from __future__ import annotations

from typing import Any

from ._artifact_envelope import RepoRoot, hashed_output_envelope


def _collect_run_results(
    run_specs: list[dict[str, Any]],
    *,
    engine: str,
    module: str,
    build_log: str,
    repo_root: RepoRoot,
) -> tuple[
    list[dict[str, Any]],
    tuple[int, int, int],
    list[dict[str, Any]],
    list[dict[str, Any]],
]:
    """Parse every run's results: ``(tests, (passed, failed, skipped),
    per-seed run reports, run-list reports)``. A seeded run's tests carry
    ``initial_state_seed`` (issue #2998); a run list's carry ``run_index``
    (issue #11696), and its reports are the ``environment.runs`` entries --
    effective selection, plusargs and env, outcome, counts and the
    ``results.xml`` / transcript envelopes, one per run in request order.
    A run of a list that produced no trustworthy evidence (no ``results.xml``,
    zero tests, all skipped) fails the request naming its entry.
    ``repo_root`` is the request's checkout, which the per-run envelopes
    follow like every output -- never the cwd's (issues #6762, #11483);
    required so no caller can fall back by omission."""
    tests: list[dict[str, Any]] = []
    totals = [0, 0, 0]
    run_reports: list[dict[str, Any]] = []
    runs_reports: list[dict[str, Any]] = []
    for spec in run_specs:
        try:
            spec_tests = _fv._parse_run_results(
                spec, engine=engine, build_log=build_log
            )
            counts = _fv._executed_result_counts(spec_tests, module)
        except _fv.FunctionalVerificationError as exc:
            if "index" not in spec:
                raise
            raise _fv._CarriedMessageError(
                f"request.testbench.runs[{spec['index']}]: {exc}"
            ) from exc
        totals = [total + count for total, count in zip(totals, counts, strict=True)]
        if spec["seed"] is not None:
            for test in spec_tests:
                test["initial_state_seed"] = spec["seed"]
            run_reports.append(
                {
                    "seed": spec["seed"],
                    "status": "fail" if counts[1] else "pass",
                    "results_xml": hashed_output_envelope(
                        spec["results_xml"], checkout=repo_root
                    ),
                }
            )
        elif "index" in spec:
            for test in spec_tests:
                test["run_index"] = spec["index"]
            runs_reports.append(
                {
                    "index": spec["index"],
                    "testcase": spec["testcase"],
                    "plusargs": spec["echo_plusargs"],
                    "env": spec["env"],
                    "status": "fail" if counts[1] else "pass",
                    "passed_count": counts[0],
                    "failed_count": counts[1],
                    "skipped_count": counts[2],
                    "results_xml": hashed_output_envelope(
                        spec["results_xml"], checkout=repo_root
                    ),
                    "test_log": hashed_output_envelope(
                        spec["test_log"], checkout=repo_root
                    ),
                }
            )
        tests.extend(spec_tests)
    return tests, (totals[0], totals[1], totals[2]), run_reports, runs_reports


from . import functional_verification as _fv  # noqa: E402
