"""``klt functional-verification`` command: serialise the cocotb regression
report as text or JSON.

Output goes through the shared envelope helpers in :mod:`.output`, as with
every other ``klt`` subcommand -- see ``docs/json-contract.md``.

Exit codes (see ``docs/cli/functional-verification.md`` for the full table):
    0 - all input hashes matched under ``--check``, or every test passed in
        a run (``status: "pass"``). Under ``--mutations``, the baseline passed
        and no valid proposal survived
    1 - failed to run (bad request, unresolvable RTL source or testbench
        module, coverage requested on an engine that has none, missing
        cocotb/simulator install, build/elaboration error, simulator crash,
        no ``results.xml`` produced) -- returned by ``emit_error`` as
        ``output.ERROR_EXIT_CODE``; under ``--mutations``, additionally: a
        malformed ``<proposals>`` document, a ``<proposals>.scope`` entry
        outside ``request.sources``, the baseline itself failing (the
        mutation-testing "baseline-must-pass gate"), or every proposal
        ending up ``"rejected"``
    3 - input hashes drifted under ``--check``, or at least one test failed
        in a run (``status: "fail"``). Under ``--mutations``, the baseline
        passed but at least one valid proposal ``"survived"``
(2 is reserved for argparse usage errors, as with every other ``klt``
subcommand. This is the same 0/1/2/3 trichotomy ``klt drc`` uses,
not ``klt sim``'s 3/4 split -- a cocotb regression has no "ran but part of
the batch is untrustworthy" outcome; either the build+run pipeline produced a
``results.xml`` to report from, or it did not. See
``docs/design/cocotb-verification-spike.md`` section 7.)

The ``status: "pass"`` -> exit 0 / ``status: "fail"`` -> exit 3 split is what
``klt eval``'s ``valid`` gate consumes (issue #387) -- an optimizer must
never read exit 1 (never ran) as exit 3 (ran, verdict was bad).

``--mutations`` (issue #1592, ``docs/design/mutation-testing-spike.md``
section 3) adds a ``mutation_testing`` block to the same response shape and
reuses this exact 0/1/2/3 trichotomy: exit 3 means "ran fine, found
[surviving mutants]" the same way it means "ran fine, found violations" for
``klt drc``.
"""

import argparse
import os
import re

from .._text import inline_excerpt
from ..env_provenance import render_path_field
from ..functional_verification import (
    FunctionalVerificationError,
    _log_tail,
    run_functional_verification,
    run_functional_verification_with_mutations,
)
from ..functional_verification_check import check_functional_verification_report
from ._stdout_encoding import escaped
from .output import emit_error, emit_success, render_check_text

EXIT_PASS = 0
EXIT_TESTS_FAILED = 3


def run(args: argparse.Namespace) -> int:
    mutations_path = getattr(args, "mutations", None)
    outdir = getattr(args, "outdir", None)
    base_dir = getattr(args, "base_dir", None)
    pdk_variant = getattr(args, "pdk", None)
    pdk_root = getattr(args, "pdk_root", None)
    try:
        if getattr(args, "check", None) is not None:
            result = check_functional_verification_report(
                args.check,
                args.request,
                base_dir=base_dir,
                pdk_variant=pdk_variant,
                pdk_root=pdk_root,
            )
            emit_success(result, args.format, render_check_text)
            return 0 if result["status"] == "match" else 3
        if mutations_path:
            report = run_functional_verification_with_mutations(
                args.request,
                mutations_path,
                output_dir=outdir,
                base_dir=base_dir,
                pdk_variant=pdk_variant,
                pdk_root=pdk_root,
            )
        else:
            report = run_functional_verification(
                args.request,
                output_dir=outdir,
                base_dir=base_dir,
                pdk_variant=pdk_variant,
                pdk_root=pdk_root,
            )
    except FunctionalVerificationError as exc:
        return emit_error(
            "functional-verification",
            str(exc),
            args.format,
            code=getattr(exc, "code", None),
            details=getattr(exc, "details", None),
            carried=_carried(args, exc),
        )

    emit_success(report, args.format, _print_text)

    mutation_testing = report.get("mutation_testing")
    if mutation_testing is not None:
        # Baseline-must-pass (spike §3d) means `report["status"]` is always
        # "pass" by the time a `mutation_testing` block exists at all -- see
        # `run_functional_verification_with_mutations`'s docstring. Exit 3
        # is therefore driven by `survived_count`, matching `klt drc`'s
        # "ran fine, found violations" convention (spike "Exit codes").
        return (
            EXIT_TESTS_FAILED if mutation_testing["survived_count"] > 0 else EXIT_PASS
        )

    return EXIT_TESTS_FAILED if report["status"] == "fail" else EXIT_PASS


#: The path options an error message may name: as the CLI was given them
#: and as the absolute path the run resolved them to.
_PATH_OPTIONS = ("check", "mutations", "base_dir", "outdir", "pdk_root")


def _carried(
    args: argparse.Namespace, exc: FunctionalVerificationError
) -> tuple[str, ...]:
    """The caller's strings an error message may name, for the ``--format
    text`` line to show each of their control characters as an escape
    (issues #10824, #10926): the ``request``, ``--check``, ``--mutations``,
    ``--base-dir``, ``--outdir`` and ``--pdk-root`` paths, the ``--pdk``
    variant, and the request-file values the error carries. A request path
    is carried as the excerpt a missing-request message quotes it through
    as well, since a path longer than that excerpt is not in the message
    whole. The JSON envelope keeps the message as composed."""
    request = getattr(args, "request", None)
    return tuple(
        value
        for value in (
            *getattr(exc, "carried", ()),
            request,
            inline_excerpt(request) if request else None,
            *(
                form
                for name in _PATH_OPTIONS
                for form in _path_forms(getattr(args, name, None))
            ),
            getattr(args, "pdk", None),
        )
        if value
    )


def _path_forms(path: str | None) -> tuple[str, ...]:
    """``path`` as the CLI was given it and as an absolute path: a message
    names a missing ``--mutations`` file or ``--base-dir`` as given, and
    ``--outdir`` and ``--pdk-root`` resolved."""
    if not path:
        return ()
    return path, os.path.abspath(os.path.expanduser(path))


def _print_initial_state(initial_state: dict | None) -> None:
    """One line, only when `options.initial_state` was requested (issue #2998)."""
    if initial_state is None:
        return
    seeds = ",".join(str(seed) for seed in initial_state["seeds"]) or "-"
    print(
        f"initial_state: {initial_state['mode']}  seeds: {seeds}  "
        f"state_elements: {initial_state['state_elements']}  "
        f"clock: {escaped(initial_state['clock'])}"
    )


def _local_path(report: dict, key: str) -> str | None:
    """The resolved absolute path for ``environment.<key>``. The JSON carries
    only a repo-relative ``{path, scope}`` envelope (#2224), which is null for
    an external outdir, so the text view reads the path the run kept aside."""
    local_paths = getattr(report, "local_paths", None)
    if local_paths is not None:
        return local_paths.get(key)
    return (report["environment"].get(key) or {}).get("path")


def _print_runs(runs: list | None) -> None:
    """One line per run of a `testbench.runs` list (issue #11696); nothing
    on an ordinary request."""
    if runs is None:
        return
    for run in runs:
        selection = run["testcase"]
        if selection is None:
            selection = "*"
        elif isinstance(selection, list):
            selection = ",".join(selection)
        print(
            f"run[{run['index']}]: {run['status']}  "
            f"passed: {run['passed_count']}  failed: {run['failed_count']}  "
            f"skipped: {run['skipped_count']}  testcase: {escaped(selection)}  "
            f"plusargs: {escaped(' '.join(run['plusargs']))}"
        )


def _print_log_lines(report: dict) -> None:
    test_log = _local_path(report, "test_log")
    status = report["status"]
    if test_log is None:
        return
    print(f"test_log: {escaped(test_log)}")
    if status == "fail":
        print(f"test_log tail: {escaped(_log_tail(test_log, lines=40))}")


def _print_results_xml(report: dict) -> None:
    # Null on the Verilog-bench path (issue #4083): no cocotb run, no XML.
    results_xml = _local_path(report, "results_xml")
    if results_xml is not None:
        print(f"results_xml: {escaped(results_xml)}")


def _print_failure(test: dict) -> None:
    """A failed test's ``error_type`` and ``error_message`` under its row.
    The message keeps its own line breaks: each line after the first starts
    a line indented past the ``error_type:`` row, so a long one stays
    readable. A CRLF is one break, where a lone CR shows as ``\\r``, and the
    message's trailing whitespace is trimmed (issue #10824)."""
    error_type = test.get("error_type") or "failure"
    first, *further = re.split(r"\r\n|\n", (test.get("error_message") or "").rstrip())
    print(f"    {escaped(error_type)}: {escaped(first)}".rstrip())
    for line in further:
        print(f"      {escaped(line)}".rstrip())


def _print_input_race(sdf: dict) -> None:
    """A bench that drove inputs ahead of the annotated clock (issue #11859)."""
    race = sdf.get("input_race")
    if race:
        print(
            f"sdf: input race -- {race['count']} pin(s) sampled a data input "
            "before the annotated clock arrived (environment.sdf.input_race)"
        )


def _print_text(report: dict) -> None:
    environment = report["environment"]
    engine_version = environment.get("engine_version") or ""
    print(f"engine: {report['engine']} {escaped(engine_version)}".rstrip())
    print(f"hdl_toplevel: {escaped(report['hdl_toplevel'])}")
    print(f"testbench: {escaped(report['testbench'])}")
    print(f"status: {report['status']}")
    print(
        f"tests: {report['test_count']}  passed: {report['passed_count']}  "
        f"failed: {report['failed_count']}  skipped: {report['skipped_count']}"
    )

    print()
    for test in report["tests"]:
        sim_time = test.get("sim_time_ns")
        sim_time_text = "" if sim_time is None else f"  {sim_time:.1f} ns"
        run_text = "" if "run_index" not in test else f"  run: {test['run_index']}"
        print(f"[{test['status']}] {escaped(test['name'])}{run_text}{sim_time_text}")
        if test["status"] == "failed":
            _print_failure(test)

    coverage = report["coverage"]
    if coverage is not None:
        print()
        print("coverage:")
        for key in ("line_pct", "toggle_pct", "branch_pct", "expr_pct"):
            value = coverage.get(key)
            print(f"  {key}: {'n/a' if value is None else value}")
        info_path = getattr(report, "local_paths", {}).get("coverage_info_path")
        print(
            "  info_path: "
            f"{escaped(info_path or render_path_field(coverage['info_path']))}"
        )

    # wave build consumes the path and format. The size describes the response.
    trace = report.get("trace")
    if trace is not None:
        print()
        print(
            f"trace: {escaped(trace['path'])}  format: {trace['format']}  "
            f"size_bytes: {trace['size_bytes']}"
        )

    print()
    _print_results_xml(report)
    _print_log_lines(report)
    random_seed = environment.get("random_seed")
    if random_seed is not None:
        print(f"random_seed: {random_seed}")
    _print_initial_state(environment.get("initial_state"))
    _print_runs(environment.get("runs"))
    # Printed only on an SDF-annotated run (issue #1002): a reader glancing
    # at a gate-level report has no other way to tell a delay-annotated
    # verdict from a zero-delay one, and the two mean very different things.
    sdf = environment.get("sdf")
    if sdf is not None:
        # Issue #2364: the entry population is part of what a glance must
        # convey -- "interconnect" means every IOPATH delay was deliberately
        # set aside (net-delay back-annotation only), which changes what the
        # verdict below means. Omitted on the default "all" mode so the line
        # stays byte-identical to before the field existed.
        entries_note = (
            "" if sdf.get("entries", "all") == "all" else f"  entries: {sdf['entries']}"
        )
        # `file` is the committable {path, scope} envelope (#5784), so the
        # absolute path comes from the run's own `local_paths` side-channel,
        # like `test_log`/`results_xml` above.
        print(
            f"sdf: {escaped(_local_path(report, 'sdf'))}  "
            f"corner: {escaped(sdf['corner'])}{entries_note}"
        )
        # Printed only when a benign diagnostic class was dropped (issue
        # #1102): `annotated: true` alone cannot distinguish "every check in
        # the SDF applied" from "every TIMINGCHECK section was dropped" --
        # this line makes that distinction visible without opening a
        # transcript.
        dropped = sdf.get("dropped") or {}
        if dropped:
            classes = ", ".join(
                f"{klass} (x{info['count']})" for klass, info in sorted(dropped.items())
            )
            print(f"sdf: partial annotation -- dropped: {classes}")
        _print_input_race(sdf)

    mutation_testing = report.get("mutation_testing")
    if mutation_testing is not None:
        print()
        print(
            "mutations: {proposal_count} proposed  {valid_count} valid  "
            "{killed_count} killed  {survived_count} survived  "
            "{rejected_count} rejected  score: {score}".format(
                proposal_count=mutation_testing["proposal_count"],
                valid_count=mutation_testing["valid_count"],
                killed_count=mutation_testing["killed_count"],
                survived_count=mutation_testing["survived_count"],
                rejected_count=mutation_testing["rejected_count"],
                score=(
                    "n/a"
                    if mutation_testing["mutation_score"] is None
                    else f"{mutation_testing['mutation_score']:.2f}"
                ),
            )
        )
        for entry in mutation_testing["results"]:
            detail = ""
            if entry["status"] == "rejected":
                detail = f"  ({escaped(entry['reason'])})"
            elif entry.get("first_killing_test"):
                detail = f"  (killed by {escaped(entry['first_killing_test'])})"
            print(
                f"  [{entry['status']}] #{entry['index']} "
                f"{escaped(entry['category'])} {escaped(entry['file'])}:"
                f"{entry['line']}{detail}"
            )
