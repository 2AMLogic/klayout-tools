"""Verilog-top (self-checking Verilog testbench) path of the cocotb
functional-verification flow.

Split out of ``functional_verification.py`` (the #1909 SDF-split precedent).
Names that stay in ``functional_verification.py`` are reached as
``_fv.<name>`` at call time, so monkeypatching them on
``klayout_tools.functional_verification`` still takes effect.
"""

from __future__ import annotations

import os
import subprocess
from typing import Any

from ._artifact_envelope import hashed_path_envelope as _hashed_path_envelope
from ._artifact_envelope import source_defines_envelope as _source_defines_envelope
from ._verilog_top import require_module_declared
from .env_provenance_repo import output_root
from .functional_verification_hdl_units import (
    _active_sources,
    _build_system_verilog,
    direct_instance_names,
)
from .functional_verification_initial_state import resolve_module_plusargs
from .functional_verification_sdf_pipeline import verify_sdf_diagnostics

VERILOG_TOP_FIELDS = (
    "verilog_top",
    "pass_marker",
    "fail_marker",
    "dut_instance",
)

#: ``options`` keys the Verilog-top path cannot honor (each depends on cocotb
#: or on a per-test result stream), mapped to the value that means "unset".
_VERILOG_TOP_REJECTED_OPTIONS = (
    ("coverage", False),
    ("trace", False),
    ("random_seed", None),
    ("timescale", None),
)


def _verilog_top_fields(testbench: dict[str, Any], options: Any) -> dict[str, Any]:
    """Shape-check the ``verilog_top`` testbench fields."""
    if "module" in testbench:
        raise _fv.FunctionalVerificationError(
            "request.testbench must give exactly one of 'module' (cocotb) or "
            "'verilog_top' (Verilog bench), not both"
        )
    unknown = sorted(
        set(testbench)
        - set(VERILOG_TOP_FIELDS)
        - {"search_path", "testcase", "plusargs"}
    )
    if unknown:
        raise _fv.FunctionalVerificationError(
            "request.testbench has unknown field(s) for verilog_top: "
            + ", ".join(unknown)
        )
    for cocotb_only in ("search_path", "testcase"):
        if testbench.get(cocotb_only) is not None:
            raise _fv.FunctionalVerificationError(
                f"request.testbench.{cocotb_only} applies to a cocotb "
                "testbench and cannot be combined with verilog_top"
            )
    resolved: dict[str, Any] = {}
    for name in VERILOG_TOP_FIELDS:
        value = testbench.get(name)
        if value is None and name == "verilog_top":
            raise _fv.FunctionalVerificationError(
                "request.testbench.verilog_top must be a non-empty string"
            )
        if value is not None and (not isinstance(value, str) or not value):
            raise _fv.FunctionalVerificationError(
                f"request.testbench.{name} must be a non-empty string when given"
            )
        resolved[name] = value
    state = options.get("initial_state") if isinstance(options, dict) else None
    resolved["plusargs"] = resolve_module_plusargs(
        testbench,
        _fv.FunctionalVerificationError,
        reserve_seed=isinstance(state, dict) and state.get("mode") == "random",
    )
    return resolved


def _reject_verilog_top_options(engine: str, options: Any) -> None:
    if engine != "icarus":
        raise _fv.FunctionalVerificationError(
            f"testbench.verilog_top requires engine 'icarus' -- engine "
            f"'{engine}' has no Verilog-bench path"
        )
    opts = options if isinstance(options, dict) else {}
    for key, unset in _VERILOG_TOP_REJECTED_OPTIONS:
        if opts.get(key, unset) != unset:
            raise _fv.FunctionalVerificationError(
                f"options.{key} cannot be combined with testbench.verilog_top "
                "-- not supported on the Verilog-bench path (it has no cocotb "
                "run to apply it to)"
            )


def _check_dut_instance(dut_instance: str | None, options: Any) -> None:
    """``testbench.dut_instance`` exists for exactly two consumers -- the
    ``$sdf_annotate`` scope of ``options.sdf`` and the drive scope of
    ``options.initial_state`` (issue #9111) -- so with neither it is a
    request error. Read off the raw ``options``: this runs before either
    option is resolved."""
    opts = options if isinstance(options, dict) else {}
    if dut_instance and opts.get("sdf") is None and "initial_state" not in opts:
        raise _fv.FunctionalVerificationError(
            "request.testbench.dut_instance only applies together with "
            "options.sdf or options.initial_state"
        )


def _resolve_verilog_top(
    testbench: Any, sources: list[str] | None, engine: str, options: Any
) -> dict[str, Any] | None:
    """Validate the Verilog-bench form of ``request.testbench`` (issue #4083).

    Returns ``None`` when ``testbench.verilog_top`` is absent (the ordinary
    cocotb path), else ``{"verilog_top", "pass_marker", "fail_marker",
    "dut_instance", "plusargs"}``. ``testbench.module`` and
    ``testbench.verilog_top`` are mutually exclusive. The bench's verdict is
    derived without cocotb (see :func:`_run_verilog_top`), so every option
    that needs cocotb is rejected here rather than silently ignored, and so
    is a ``dut_instance`` with neither of its two consumers.
    """
    if not isinstance(testbench, dict) or "verilog_top" not in testbench:
        return None
    resolved = _verilog_top_fields(testbench, options)
    _reject_verilog_top_options(engine, options)
    _check_dut_instance(resolved["dut_instance"], options)
    top = resolved["verilog_top"]
    assert top is not None
    if sources is not None:  # During a run, also check the module declaration.
        try:
            require_module_declared(top, sources, _fv.FunctionalVerificationError)
        except _fv.FunctionalVerificationError as exc:
            exc.carried = (top,)
            raise
    return resolved


def _resolve_testbench_target(
    verilog_tb: dict[str, Any] | None, testbench: Any, request_dir: str
) -> tuple[str, list[str], str | list[str] | None, list[str]]:
    """``(module, module_dirs, testcase, plusargs)`` for either testbench
    form. On the cocotb path the plusargs are the user's validated
    ``testbench.plusargs`` (issue #6906); on a Verilog bench they are the
    form's own already-validated entries."""
    if verilog_tb is None:
        module, module_dirs, testcase = _fv._resolve_testbench(testbench, request_dir)
        plusargs = resolve_module_plusargs(testbench, _fv.FunctionalVerificationError)
        return module, module_dirs, testcase, plusargs
    top = verilog_tb["verilog_top"]
    assert top is not None
    return top, [request_dir], None, verilog_tb["plusargs"]


def _check_verilog_top_sdf(
    verilog_tb: dict[str, Any] | None, sdf: Any, parameters: Any
) -> None:
    """``testbench.dut_instance`` is the SDF scope, so it is required with
    ``options.sdf``. ``options.sdf.scope`` is the cocotb path's spelling of
    that scope and ``request.parameters`` would target the bench, not the
    DUT; both are rejected. A no-op on cocotb. (That ``dut_instance`` is
    refused without ``options.sdf`` *and* ``options.initial_state`` is
    :func:`_check_dut_instance`'s, which sees the raw options.)"""
    if verilog_tb is None:
        return
    if parameters:
        raise _fv.FunctionalVerificationError(
            "request.parameters cannot be combined with testbench.verilog_top"
        )
    if sdf is not None and sdf.get("scope"):
        raise _fv.FunctionalVerificationError(
            "options.sdf.scope only applies to the cocotb path; with "
            "testbench.verilog_top the scope is testbench.dut_instance"
        )
    if sdf is not None and not verilog_tb["dut_instance"]:
        raise _fv.FunctionalVerificationError(
            "options.sdf with testbench.verilog_top requires "
            "testbench.dut_instance (the DUT's hierarchical path inside the "
            "bench, e.g. 'tb.dut') -- it is the $sdf_annotate scope"
        )


def _initial_state_scope(
    verilog_tb: dict[str, Any] | None,
    hdl_toplevel: str,
    sdf: dict[str, str] | None,
    sources: list[str],
    includes: list[str],
    defines: dict[str, str | None],
    build_args: list[str],
) -> str:
    """The elaborated scope that the power-up shim drives."""
    if sdf is not None:
        return _fv._sdf_annotate_scope(verilog_tb)
    if verilog_tb is None:
        return hdl_toplevel
    if verilog_tb["dut_instance"]:
        return verilog_tb["dut_instance"]
    top = verilog_tb["verilog_top"]
    diagnostic = (
        "options.initial_state with testbench.verilog_top requires "
        f"testbench.dut_instance unless bench '{top}' has a single plain, direct "
        f"instance of module '{hdl_toplevel}' (e.g. '{top}.u_dut')"
    )
    try:
        system_verilog = _build_system_verilog(build_args)
        texts = _active_sources(sources, includes, defines, build_args, None)
    except _fv.FunctionalVerificationError as exc:
        raise _fv.FunctionalVerificationError(f"{diagnostic}: {exc}") from exc
    names = direct_instance_names(
        texts, top, hdl_toplevel, system_verilog=system_verilog
    )
    if len(names) == 1:
        return f"{top}.{names[0]}"
    raise _fv.FunctionalVerificationError(diagnostic)


def _verilog_top_sdf_gate(
    sdf: dict[str, Any] | None,
    engine: str,
    build_log: str,
    test_logs: str | list[str],
    sdf_pre_dropped_counts: dict[str, int],
    sdf_pre_dropped_arcs: dict[str, list[dict[str, str]]],
) -> dict[str, int]:
    """Raise on SDF back-annotation diagnostics; return the dropped counts.

    The Verilog bench's entry into the gate both report builders share,
    :func:`verify_sdf_diagnostics`: the build log and one transcript per run
    -- one per seed under ``options.initial_state``, so an annotation error
    in a later seed is still seen. Issue #5854: the raised error carries the
    same ``sdf.dropped`` accounting the success path emits; issue #5769's
    attribution suffix reads the annotation context stashed into the resolved
    ``sdf`` dict.
    """
    logs = [test_logs] if isinstance(test_logs, str) else test_logs
    return verify_sdf_diagnostics(
        sdf, engine, build_log, logs, sdf_pre_dropped_counts, sdf_pre_dropped_arcs
    )


def _verilog_top_error(
    returncode: int, transcript: str, pass_marker: str | None, fail_marker: str | None
) -> str | None:
    """Why the bench run failed, or ``None`` when it passed."""
    if returncode != 0:
        return f"vvp exited with status {returncode}"
    if fail_marker and fail_marker in transcript:
        return f"fail_marker {fail_marker!r} found in the transcript"
    if pass_marker and pass_marker not in transcript:
        return (
            f"pass_marker {pass_marker!r} not found in the transcript "
            "(vvp exited 0 without reporting a pass)"
        )
    return None


def _run_bench(vvp_path: str, spec: dict[str, Any], build_dir: str) -> tuple[int, str]:
    """One ``vvp`` run of the built bench with ``spec``'s plusargs, its
    transcript written to ``spec["test_log"]``: ``(returncode, transcript)``."""
    try:
        with open(spec["test_log"], "w", encoding="utf-8") as handle:
            ran = subprocess.run(
                ["vvp", vvp_path, *spec["plusargs"]],
                stdout=handle,
                stderr=subprocess.STDOUT,
                cwd=build_dir,
                check=False,
            )
    except OSError as exc:
        raise _fv.FunctionalVerificationError(f"could not launch vvp: {exc}") from exc
    with open(spec["test_log"], encoding="utf-8", errors="replace") as handle:
        return ran.returncode, handle.read()


def _verilog_top_entry(
    top: str,
    spec: dict[str, Any],
    returncode: int,
    transcript: str,
    pass_marker: str | None,
    fail_marker: str | None,
) -> dict[str, Any]:
    """One ``tests`` entry for a bench run -- the marker verdict of
    :func:`_verilog_top_error`, tagged with the run's seed when it had one."""
    error_message = _verilog_top_error(returncode, transcript, pass_marker, fail_marker)
    entry: dict[str, Any] = {
        "name": top,
        "status": "failed" if error_message else "passed",
        "sim_time_ns": None,
        "real_time_s": None,
    }
    if error_message:
        entry["error_type"] = "VerilogBenchFailure"
        entry["error_message"] = error_message
    if spec["seed"] is not None:
        entry["initial_state_seed"] = spec["seed"]
    return entry


def _initial_state_runs(
    run_specs: list[dict[str, Any]], tests: list[dict[str, Any]], repo_root: str | None
) -> list[dict[str, Any]]:
    """``environment.initial_state.runs``: one ``{seed, status, results_xml}``
    per seeded run in request order, as on the cocotb path -- except that no
    JUnit file exists on this backend, so the envelope is the absent one and
    each seed's transcript (``test_<engine>_init_seed<n>.log``) is its
    evidence."""
    return [
        {
            "seed": spec["seed"],
            "status": "pass" if entry["status"] == "passed" else "fail",
            "results_xml": _hashed_path_envelope(None, repo_root=repo_root),
        }
        for spec, entry in zip(run_specs, tests, strict=True)
        if spec["seed"] is not None
    ]


def _run_verilog_top(
    verilog_tb: dict[str, Any],
    *,
    engine: str,
    hdl_toplevel: str,
    sources: list[str],
    build_args: list[str],
    defines: dict[str, str | None],
    includes: list[str],
    build_dir: str,
    build_log: str,
    test_log: str,
    sdf: dict[str, str] | None,
    sdf_vvp_args: list[str],
    sdf_pre_dropped_counts: dict[str, int],
    sdf_pre_dropped_arcs: dict[str, list[dict[str, str]]],
    sdf_renamed: list[dict[str, str]],
    source_defines: dict[str, Any],
    tools: list[dict[str, Any]],
    repo_root: str | None,
    initial_state: dict[str, Any] | None = None,
    initial_state_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the bench with ``iverilog``, run it with ``vvp`` and assemble the
    ordinary report (issue #4083). No cocotb is involved. ``repo_root`` is the
    request's repo, which the report's artifact envelopes are relative to
    (issue #6762). ``sdf_vvp_args`` (``vvp`` arguments the annotation needs
    after the compiled design, issue #9917) ride in each run's plusargs, ahead
    of the request's own; ``environment.plusargs`` echoes the request's alone.

    The verdict never trusts an exit code alone: the run passes only when
    ``vvp`` exits 0, no ``fail_marker`` substring appears in the transcript
    and, when ``pass_marker`` is declared, that substring does appear. A
    ``$fatal`` exits nonzero and so fails. A bench that exits 0 without ever
    printing its ``pass_marker`` fails, so a bench that silently did nothing
    cannot read as green. The SDF diagnostic gate runs first, exactly as on
    the cocotb path.

    Under ``options.initial_state`` (issue #9111) the one build runs once per
    seed, each run judged by the same rules and tagged with its seed, exactly
    as the cocotb path runs its seeds; ``initial_state``/``initial_state_info``
    are the resolved option and the written shim's account of it.
    """
    top = verilog_tb["verilog_top"]
    pass_marker = verilog_tb["pass_marker"]
    fail_marker = verilog_tb["fail_marker"]
    plusargs: list[str] = verilog_tb["plusargs"]
    assert top is not None

    os.makedirs(build_dir, exist_ok=True)
    vvp_path = os.path.join(build_dir, "sim.vvp")
    cmd = ["iverilog", "-o", vvp_path, "-s", top, "-g2012"]
    cmd += [f"-I{path}" for path in includes]
    for key, value in defines.items():
        cmd.append(f"-D{key}" if value is None else f"-D{key}={value}")
    cmd += build_args + sources
    try:
        with open(build_log, "w", encoding="utf-8") as handle:
            built = subprocess.run(
                cmd, stdout=handle, stderr=subprocess.STDOUT, check=False
            )
    except OSError as exc:
        raise _fv.FunctionalVerificationError(
            f"could not launch the icarus build: {exc}"
        ) from exc
    if built.returncode != 0:
        raise _fv.FunctionalVerificationError(
            f"icarus build/elaboration failed (exit {built.returncode}): "
            f"{_fv._log_tail(build_log)}"
        )

    run_specs = _fv._initial_state_run_specs(
        initial_state,
        [*sdf_vvp_args, *plusargs],
        engine=engine,
        output_dir=os.path.dirname(test_log),
        results_xml=None,
        test_log=test_log,
    )
    tests = []
    for spec in run_specs:
        returncode, transcript = _run_bench(vvp_path, spec, build_dir)
        tests.append(
            _verilog_top_entry(
                top, spec, returncode, transcript, pass_marker, fail_marker
            )
        )
    sdf_dropped_counts = _verilog_top_sdf_gate(
        sdf,
        engine,
        build_log,
        [spec["test_log"] for spec in run_specs],
        sdf_pre_dropped_counts,
        sdf_pre_dropped_arcs,
    )
    failed_count = sum(entry["status"] == "failed" for entry in tests)
    test_log = run_specs[0]["test_log"]
    # The transcripts are outputs: they follow the request's directory (#9460).
    out_root = output_root(repo_root)

    report = _fv._Report(
        {
            "schema_version": _fv.SCHEMA_VERSION,
            "engine": engine,
            "hdl_toplevel": hdl_toplevel,
            "testbench": top,
            "status": "fail" if failed_count else "pass",
            "test_count": len(tests),
            "passed_count": len(tests) - failed_count,
            "failed_count": failed_count,
            "skipped_count": 0,
            "tests": tests,
            "coverage": None,
            "trace": None,
            "environment": {
                "engine": engine,
                "engine_version": _fv._engine_version(engine),
                "tools": tools,
                "cocotb_version": None,
                "results_xml": _hashed_path_envelope(None, repo_root=out_root),
                "test_log": _hashed_path_envelope(test_log, repo_root=out_root),
                "build_log": _hashed_path_envelope(build_log, repo_root=out_root),
                "random_seed": None,
                # Retyped (issue #5784) to [{source, defines}]; `[]` when absent.
                "source_defines": _source_defines_envelope(source_defines, repo_root),
                "parameters": {},  # issue #5697; always `{}` -- rejected upstream
                "plusargs": plusargs,  # issue #5006; `[]` when absent
                "initial_state": _fv._initial_state_echo(
                    initial_state,
                    initial_state_info or {},
                    _initial_state_runs(run_specs, tests, repo_root),
                    repo_root,
                ),
                "sdf": (
                    None
                    if sdf is None
                    else _fv._sdf_annotation_report(
                        sdf,
                        repo_root,
                        sdf_dropped_counts,
                        sdf_pre_dropped_arcs,
                        sdf_renamed,
                    )
                ),
            },
        }
    )
    report.local_paths = {
        "results_xml": None,
        "test_log": test_log,
        "build_log": build_log,
        "sdf": None if sdf is None else sdf["file"],
        "initial_state_netlist": (
            None if initial_state is None else initial_state["netlist"]
        ),
    }
    _fv.sdf_timing_checks_verdict(
        sdf, report, run_specs, bench=top, repo_root=repo_root
    )
    return report


def _reject_verilog_top_mutations(testbench: Any) -> None:
    if isinstance(testbench, dict) and "verilog_top" in testbench:
        raise _fv.FunctionalVerificationError(
            "testbench.verilog_top cannot be combined with --mutations -- "
            "not yet designed (the Verilog-top path has no per-test results "
            "to attribute a kill to)"
        )


# Imported last so that whichever of the two modules is imported first, the
# other finds every name it needs already defined (no load-time cycle).
from . import functional_verification as _fv  # noqa: E402
