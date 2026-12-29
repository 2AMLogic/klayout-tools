"""Several simulator runs on one build for ``klt functional-verification``
(``testbench.runs``, issue #11696).

Split out of ``functional_verification.py`` like the run-results and
initial-state modules: that file sits at its per-file size ceiling. Names
that stay there are reached as ``_fv.<name>`` at call time, so monkeypatching
them on ``klayout_tools.functional_verification`` still takes effect.

A request names an ordered, non-empty list of runs, each with its own
``testcase`` selection and ``plusargs`` (optionally ``env``). Every run is a
fresh simulator process against the one build ``Runner.build(always=True)``
produced -- an N tests x M runtime seeds matrix is N x M entries and one
build, instead of N x M requests and builds.

**Inheritance rule.** The request-level ``testbench.testcase`` and
``testbench.plusargs`` are the defaults every run inherits when its entry
omits the key. A key present in an entry replaces the request-level value for
that run alone, wholesale -- never merged -- and ``null`` means what it means
at request level: ``"testcase": null`` runs every test, ``"plusargs": null``
adds nothing. ``env`` is the exception in form only: an entry's ``env`` is
laid over ``request.env`` key by key (the request's variables stay visible),
and the entry reports the merged result.

**Out of this slice**, and refused before any build rather than ignored:
``options.initial_state`` (a seed sweep is a run list of its own),
``options.trace`` and ``options.coverage`` (every run would overwrite the one
waveform / ``coverage.dat`` the report names, so the report would describe the
last run alone), a Verilog bench, ``testbench.command`` and ``--mutations``.
``options.sdf`` composes: its ``vvp`` arguments ride ahead of every run's own
plusargs and the diagnostic gate reads every run's transcript.
"""

from __future__ import annotations

import os
from typing import Any

from ._verilog_top import testcase
from .functional_verification_initial_state import resolve_module_plusargs

RUNS_FIELD = "runs"
_RUN_KEYS = frozenset({"testcase", "plusargs", "env"})


def reject_runs_with_mutations(testbench: Any) -> None:
    """A run list has no mutation-testing counterpart: the baseline must be
    one verdict, and each isolated variant would need the same run list."""
    if isinstance(testbench, dict) and testbench.get(RUNS_FIELD) is not None:
        raise _fv.FunctionalVerificationError(
            "request.testbench.runs cannot currently be combined with "
            "--mutations -- not yet designed (the baseline must be one verdict "
            "and every variant would need the same run list)"
        )


def _reject_runs_options(options: Any) -> None:
    """Refuse, before any build, the options a run list has no designed
    counterpart for (see the module docstring). Read off the raw ``options``
    so the rule holds whichever order the callers resolve them in."""
    opts = options if isinstance(options, dict) else {}
    if "initial_state" in opts:
        raise _fv.FunctionalVerificationError(
            "request.testbench.runs cannot be combined with "
            "options.initial_state -- not yet designed (the seed sweep is a "
            "run list of its own)"
        )
    for key, artifact in (("trace", "a waveform file"), ("coverage", "coverage.dat")):
        if opts.get(key):
            raise _fv.FunctionalVerificationError(
                f"request.testbench.runs cannot be combined with "
                f"options.{key} -- not yet designed (every run would "
                f"overwrite the one {artifact} the report names)"
            )


def _run_entry(entry: Any, index: int) -> dict[str, Any]:
    """One validated run: ``{"index", ...}`` plus the keys the entry gave,
    under the request-level rules for each. Every error names the entry."""
    error = _fv.FunctionalVerificationError
    where = f"request.testbench.runs[{index}]"
    if not isinstance(entry, dict):
        raise error(f"{where} must be a JSON object")
    unknown = sorted(set(entry) - _RUN_KEYS)
    if unknown:
        raise error(f"{where} has unknown key(s): {', '.join(unknown)}")
    run: dict[str, Any] = {"index": index}
    if "testcase" in entry:
        run["testcase"] = testcase(entry["testcase"], f"{where}.testcase", error)
    if "plusargs" in entry:
        run["plusargs"] = resolve_module_plusargs(
            entry, error, where=f"{where}.plusargs"
        )
    if "env" in entry:
        run["env"] = _fv._resolve_env(entry["env"], where=f"{where}.env")
    return run


def resolve_runs(testbench: Any, options: Any) -> list[dict[str, Any]] | None:
    """Validate ``request.testbench.runs``; ``None`` when absent (``null``
    counts as absent). Each entry is ``{"testcase"?, "plusargs"?, "env"?}``
    and comes back validated by :func:`_run_entry`, in request order. Also
    refuses the options a run list cannot combine with
    (:func:`_reject_runs_options`)."""
    if not isinstance(testbench, dict) or testbench.get(RUNS_FIELD) is None:
        return None
    raw = testbench[RUNS_FIELD]
    if not isinstance(raw, list) or not raw:
        raise _fv.FunctionalVerificationError(
            "request.testbench.runs must be a non-empty array of run objects"
        )
    _reject_runs_options(options)
    return [_run_entry(entry, index) for index, entry in enumerate(raw)]


def resolve_run_specs(
    runs: list[dict[str, Any]] | None,
    initial_state: dict[str, Any] | None,
    *,
    testcase: str | list[str] | None,
    plusargs: list[str],
    env: dict[str, str],
    engine: str,
    output_dir: str,
    results_xml: str | None,
    test_log: str,
    vvp_args: list[str],
) -> list[dict[str, Any]]:
    """The run specs of a cocotb request: without a run list the seed sweep's
    (:func:`functional_verification._initial_state_run_specs` -- one run, or
    one per seed), else one per entry in request order. ``vvp_args`` (the
    SDF flags, if any) ride first on every run's plusargs.

    A run-list spec has the sweep's shape (``seed`` is ``None``) plus what
    varies per run: the effective ``testcase``, ``env`` and ``plusargs`` (the
    simulator argv) alongside ``echo_plusargs``, the entry's own effective
    plusargs for the report. Its artifacts are ``results_<engine>_run<i>.xml``
    / ``test_<engine>_run<i>.log``, so repeated testcase names stay
    attributable to their runs."""
    if runs is None:
        return _fv._initial_state_run_specs(
            initial_state,
            [*vvp_args, *plusargs],
            engine=engine,
            output_dir=output_dir,
            results_xml=results_xml,
            test_log=test_log,
        )
    specs: list[dict[str, Any]] = []
    for run in runs:
        index = run["index"]
        entries = run.get("plusargs", plusargs)
        specs.append(
            {
                "index": index,
                "seed": None,
                "testcase": run.get("testcase", testcase),
                "plusargs": [*vvp_args, *entries],
                "echo_plusargs": entries,
                "env": {**env, **run.get("env", {})},
                "results_xml": os.path.join(
                    output_dir, f"results_{engine}_run{index}.xml"
                ),
                "test_log": os.path.join(output_dir, f"test_{engine}_run{index}.log"),
            }
        )
    return specs


from . import functional_verification as _fv  # noqa: E402
