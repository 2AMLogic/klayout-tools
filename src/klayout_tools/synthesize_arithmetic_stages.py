"""Yosys probe, adder equivalence, and trial mapping for arithmetic selection.

Synthesis helpers are imported at call time to preserve the public module's
initialization order and its shared engine hooks.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any

from . import env_provenance
from ._verilog_params import (
    chparam_lines,
    macro_blackbox_lines,
    synthesize_source_lines,
)
from .arith_gen import ArithGenError, emit_techmap_verilog, generate_adder
from .synthesize_abc import FastMode
from .synthesize_abc_stages import run_mapping
from .synthesize_abc_timing import plan_abc_stats_capture
from .synthesize_state import DEFAULT_STATE, StateOptions


@dataclass(slots=True, kw_only=True)
class _EngineOptions:
    """Engine settings shared by the final synthesis and arithmetic candidates."""

    liberty_path: str
    cell_library: str
    delay_target_ps: int | None
    dont_use_globs: tuple[str, ...]
    tie_cells: tuple[tuple[str, str], tuple[str, str]] | None
    constr_inputs: tuple[str, float] | None
    abc_fast: FastMode = None
    abc_script_path: str | None = None
    abc_timeout_s: float | None = None
    state: StateOptions = DEFAULT_STATE
    #: Issue #11667: the staged genlib every trial maps through, or `None`.
    genlib_path: str | None = None
    #: Issue #11986: flatten the elaborated design before mapping.
    flatten_command: str | None = None

    def script_settings(self) -> dict[str, Any]:
        """The :func:`klayout_tools.synthesize._write_script` arguments the
        final, trial and variant scripts must all pass unchanged."""
        return {
            "abc_timeout_s": self.abc_timeout_s,
            "abc_fast": self.abc_fast,
            "abc_script_path": self.abc_script_path,
            "state": self.state,
            "flatten_command": self.flatten_command,
            "genlib_path": self.genlib_path,
        }

    @property
    def target_period_ns(self) -> float | None:
        if self.delay_target_ps is None:
            return None
        return self.delay_target_ps / 1000.0


def _probe_add_widths(
    *,
    resolved_sources: list[str],
    hdl_toplevel: str,
    output_dir: str,
    min_width: int,
    parameters: dict[str, int | str] | None = None,
    defines: dict[str, str | None] | None = None,
    macro_inputs: tuple[dict[str, str], ...] = (),
    liberty_path: str = "",
) -> list[int]:
    """Return the sorted, distinct result widths of the ``$add`` cells the
    elaborated design contains, filtered to ``>= min_width``.

    Runs one extra, cheap Yosys pass (``read_verilog`` -> ``hierarchy`` ->
    ``proc`` -> ``opt_expr``/``opt_clean`` -> ``write_json``) and reads the
    cells straight out of the emitted JSON. This is deliberately **not**
    regexed out of the RTL: a ``+`` in the source can be constant-folded
    away, widened by context, or shared, and only the elaborated netlist
    knows the width Yosys will actually build -- which is the width the
    ``techmap`` rule has to match on. The sources are read ``-nowb`` as the
    production script reads them (issue #10949), so an adder inside a
    ``(* whitebox *)`` module is elaborated and seen.

    ``macro_inputs`` (issue #11766, :func:`klayout_tools.synthesize.
    _macro_blackbox_inputs`' own return value) is read exactly as the mapping
    script reads it -- after the RTL, before ``hierarchy`` -- because this
    probe re-elaborates the sources on its own: without the declarations,
    ``hierarchy -check`` rejects the instance of a declared hard macro and
    ``arithmetic`` plus ``macros`` cannot be combined at all. ``()`` (every
    request without ``macros``) emits nothing and leaves the script unchanged.

    ``liberty_path`` (issue #12332) is the run's own cell library, loaded
    ``-lib`` ahead of the RTL as the mapping script loads it (issue #4205), so
    RTL that instantiates a library cell by name passes ``hierarchy -check``
    here too. ``""`` (the generic target) reads no library.
    """
    from .synthesize import SynthesizeError, _run_yosys

    try:
        os.makedirs(output_dir, exist_ok=True)
    except OSError as exc:
        raise SynthesizeError(
            f"could not create arithmetic output directory '{output_dir}': {exc}"
        ) from exc

    script_path = os.path.join(output_dir, f"probe_{hdl_toplevel}.ys")
    json_path = os.path.join(output_dir, f"probe_{hdl_toplevel}.json")
    lines = [f"read_liberty -lib {liberty_path}"] if liberty_path else []
    lines += synthesize_source_lines(resolved_sources, defines, parameters)
    lines += macro_blackbox_lines(macro_inputs)
    lines += chparam_lines(parameters or {}, hdl_toplevel)
    lines += [
        f"hierarchy -check -top {hdl_toplevel}",
        "proc",
        "opt_expr",
        "opt_clean",
        f"write_json {json_path}",
    ]
    try:
        with open(script_path, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
    except OSError as exc:
        raise SynthesizeError(
            f"could not write arithmetic probe script '{script_path}': {exc}"
        ) from exc

    _run_yosys(script_path)

    try:
        with open(json_path, encoding="utf-8") as handle:
            document = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        raise SynthesizeError(
            f"could not read the arithmetic probe output '{json_path}': {exc}"
        ) from exc

    widths: set[int] = set()
    for module in (document.get("modules") or {}).values():
        for cell in (module.get("cells") or {}).values():
            if cell.get("type") != "$add":
                continue
            width = _parse_yosys_param_int(
                (cell.get("parameters") or {}).get("Y_WIDTH")
            )
            if width is not None and width >= min_width:
                widths.add(width)
    return sorted(widths)


def _parse_yosys_param_int(value: Any) -> int | None:
    """Decode a Yosys ``write_json`` cell parameter as an integer.

    Yosys emits parameters either as plain JSON integers or as MSB-first
    binary strings (``"00000000000000000000000000010010"`` for 18) depending
    on the parameter's declared type and width -- both spellings appear in
    the same file. Anything else (``"x"``/``"z"`` bits, a non-numeric string)
    is reported as ``None`` rather than guessed at.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        text = value.strip()
        if text and set(text) <= {"0", "1"}:
            return int(text, 2)
    return None


def _prepare_adder_candidate(
    *,
    architecture: str,
    widths: list[int],
    arith_dir: str,
    verify_adders: bool,
    equiv_timeout_s: float | None,
) -> dict[str, Any]:
    """Generate one architecture's adder modules (one per probed width) plus
    the shared ``techmap`` rule file, and -- when ``verify_adders`` is set --
    prove each of them equivalent to a behavioural ``a + b + cin``.

    The proof is the issue's step 3 gate, deliberately scoped to the
    *generated adder*, not to the whole substituted design: it is what makes
    "this structure computes addition" a checked claim rather than an assumed
    one, it is cheap (an N-bit adder miter, far cheaper than the whole
    design), and -- unlike a whole-design check -- it works even when the
    design itself is sequential, which the fleet's adder-bound canaries are.

    Never raises for a failed proof: the candidate comes back with a
    ``disqualified_reason``, which the ``auto`` sweep drops from the table
    and an explicit request turns into a hard :class:`SynthesizeError` one
    level up.
    """
    from .synthesize import SynthesizeError, _write_text_file

    candidate_dir = os.path.join(arith_dir, architecture, "rtl")
    try:
        os.makedirs(candidate_dir, exist_ok=True)
    except OSError as exc:
        raise SynthesizeError(
            f"could not create adder output directory '{candidate_dir}': {exc}"
        ) from exc

    sources: list[str] = []
    techmap_entries: dict[int, str] = {}
    equivalence: list[dict[str, Any]] = []
    disqualified: str | None = None
    prefix_cells = 0
    logic_levels = 0
    max_fanout = 0

    for width in widths:
        try:
            built = generate_adder(width=width, architecture=architecture)
        except ArithGenError as exc:
            raise SynthesizeError(
                f"could not generate a {width}-bit '{architecture}' adder: {exc}"
            ) from exc

        module = built["module_name"]
        adder_path = os.path.join(candidate_dir, f"{module}.v")
        reference_path = os.path.join(candidate_dir, f"{module}_ref.v")
        _write_text_file(adder_path, built["verilog"])
        _write_text_file(reference_path, built["reference_verilog"])
        sources.append(adder_path)
        techmap_entries[width] = module
        prefix_cells += built["metrics"]["prefix_cells"]
        logic_levels = max(logic_levels, built["metrics"]["logic_levels"])
        max_fanout = max(max_fanout, built["metrics"]["max_fanout"])

        if not verify_adders:
            continue
        verdict = _verify_generated_adder(
            candidate_dir=candidate_dir,
            module=module,
            reference_module=built["reference_name"],
            adder_path=adder_path,
            reference_path=reference_path,
            width=width,
            timeout_s=equiv_timeout_s,
        )
        equivalence.append(verdict)
        if verdict["status"] != "equivalent" and disqualified is None:
            disqualified = (
                f"the generated {width}-bit '{architecture}' adder was not "
                f"proven equivalent to `a + b + cin` (klt equiv reported "
                f"'{verdict['status']}'"
                + (f": {verdict['detail']}" if verdict["detail"] else "")
                + ")"
            )

    techmap_path = os.path.join(candidate_dir, f"{architecture}_add_techmap.v")
    try:
        _write_text_file(techmap_path, emit_techmap_verilog(techmap_entries))
    except ArithGenError as exc:  # pragma: no cover - widths is non-empty
        raise SynthesizeError(str(exc)) from exc

    return {
        "architecture": architecture,
        "sources": sources,
        "techmap_path": techmap_path,
        "adder_equivalence": equivalence,
        "disqualified_reason": disqualified,
        "prefix_cells": prefix_cells,
        "logic_levels": logic_levels,
        "max_fanout": max_fanout,
    }


def _verify_generated_adder(
    *,
    candidate_dir: str,
    module: str,
    reference_module: str,
    adder_path: str,
    reference_path: str,
    width: int,
    timeout_s: float | None,
) -> dict[str, Any]:
    """Prove one generated adder equivalent to its behavioural reference via
    :func:`klayout_tools.equiv.run_equiv`, returning
    ``{width, status, detail}``.

    A :class:`~klayout_tools.equiv.EquivError` (a missing Yosys, an
    unreadable source) is reported as ``status: "error"`` with the message as
    ``detail`` -- the caller decides whether that disqualifies the candidate
    or fails the run, exactly as it does for a ``"counterexample"``.
    """
    # `run_equiv`/`EquivError` are reached through `synthesize.py` rather
    # than straight from `equiv.py` so that a `monkeypatch.setattr(
    # synthesize, "run_equiv", ...)` still reaches this gate, exactly as it
    # did while this function lived in that module.
    from .synthesize import EquivError, SynthesizeError, run_equiv

    request_path = os.path.join(candidate_dir, f"{module}_equiv_request.json")
    request = {
        "gold": {"sources": [reference_path], "top": reference_module},
        "gate": {"sources": [adder_path], "top": module},
    }
    try:
        with open(request_path, "w", encoding="utf-8") as handle:
            json.dump(request, handle, indent=2)
    except OSError as exc:
        raise SynthesizeError(
            f"could not write adder equivalence request '{request_path}': {exc}"
        ) from exc

    try:
        report = run_equiv(request_path, timeout_s=timeout_s)
    except EquivError as exc:
        return {"width": width, "status": "error", "detail": str(exc)}

    detail = None
    if report["status"] == "counterexample":
        diverging = (report.get("counterexample") or {}).get("diverging_outputs")
        if diverging:
            detail = f"diverging outputs: {', '.join(diverging)}"
    elif report["status"] != "equivalent":
        diagnostics = report.get("diagnostics") or []
        if diagnostics:
            detail = diagnostics[0]["message"]
    return {"width": width, "status": report["status"], "detail": detail}


def _measure_candidate(
    *,
    label: str,
    trial_dir: str,
    resolved_sources: list[str],
    hdl_toplevel: str,
    engine_options: _EngineOptions,
    adder_sources: tuple[str, ...],
    adder_techmap_path: str | None,
    repo_root: str | None = None,
    parameters: dict[str, int | str] | None = None,
    defines: dict[str, str | None] | None = None,
    macro_inputs: tuple[dict[str, str], ...] = (),
) -> dict[str, Any] | None:
    """Measure one architecture in its own directory. An engine failure
    disqualifies this candidate while leaving the other trials eligible.

    ``macro_inputs`` (issue #11766) reaches the trial script through
    ``_write_script`` exactly as it does the final mapping script, so a trial
    never fails ``hierarchy -check`` on a declared hard macro -- a failure
    that would otherwise disqualify every candidate in ``auto`` mode. The
    trial script is an absolute-path artifact (no ``repo_root``/``pdk_root``),
    so each macro is spelled the same way as the trial's other inputs.
    """
    from .synthesize import (
        SynthesizeError,
        _read_produced_abc_timing,
        _read_produced_netlist,
        _read_sta_timing,
        _read_stats,
        _write_constr,
        _write_script,
    )

    try:
        os.makedirs(trial_dir, exist_ok=True)
    except OSError as exc:
        raise SynthesizeError(
            f"could not create arithmetic trial directory '{trial_dir}': {exc}"
        ) from exc

    script_path = os.path.join(trial_dir, f"synth_{hdl_toplevel}.ys")
    netlist_path = os.path.join(trial_dir, f"{hdl_toplevel}_synth.v")
    stats_path = os.path.join(trial_dir, f"{hdl_toplevel}_stats.json")
    constr_path: str | None = None
    abc_log_path: str | None = None
    if engine_options.constr_inputs is not None:
        constr_path = os.path.join(trial_dir, f"{hdl_toplevel}_abc.constr")
        abc_log_path = os.path.join(trial_dir, f"{hdl_toplevel}_abc.log")
        _write_constr(constr_path, *engine_options.constr_inputs)

    capture = plan_abc_stats_capture(
        trial_dir,
        constrained=constr_path is not None,
        user_script=engine_options.abc_script_path,
        abc_fast=engine_options.abc_fast,
        delay_target_ps=engine_options.delay_target_ps,
    )
    scripts = _write_script(
        **engine_options.script_settings(),
        script_path=script_path,
        sources=resolved_sources,
        hdl_toplevel=hdl_toplevel,
        liberty_path=engine_options.liberty_path,
        stats_path=stats_path,
        netlist_path=netlist_path,
        constr_path=constr_path,
        abc_log_path=abc_log_path,
        delay_target_ps=engine_options.delay_target_ps,
        dont_use_globs=engine_options.dont_use_globs,
        tie_cells=engine_options.tie_cells,
        adder_sources=adder_sources,
        adder_techmap_path=adder_techmap_path,
        macro_inputs=macro_inputs,
        parameters=parameters,
        defines=defines,
        stats_capture=capture,
    )

    try:
        run_mapping(scripts, cwd=trial_dir if capture else None)
        _read_produced_netlist(netlist_path)
        module_stats = _read_stats(
            stats_path, hdl_toplevel, abc_script_path=engine_options.abc_script_path
        )
        abc_timing = _read_produced_abc_timing(
            abc_log_path,
            engine_options.delay_target_ps,
            stats_path=capture.stats_path if capture else None,
        )
    except SynthesizeError:
        return None

    # The top-level report already gives the shared STA unavailability reason.
    sta, _sta_unavailable_reason = _read_sta_timing(
        netlist_path, engine_options.liberty_path, hdl_toplevel
    )

    measurement = _candidate_measurement(
        instance_count=module_stats["num_cells"],
        area_um2=module_stats["area"],
        sta=sta,
        abc_timing=abc_timing,
        target_period_ns=engine_options.target_period_ns,
    )
    measurement["label"] = label
    # Normalize reported paths after all trial I/O (#1844).
    measurement["netlist_path"] = env_provenance.repo_relative_path(
        netlist_path, repo_root=repo_root
    )
    measurement["script_path"] = env_provenance.repo_relative_path(
        script_path, repo_root=repo_root
    )
    return measurement


def _candidate_measurement(
    *,
    instance_count: int,
    area_um2: float | None,
    sta: dict[str, Any] | None,
    abc_timing: dict[str, Any] | None,
    target_period_ns: float | None,
) -> dict[str, Any]:
    """Normalise one candidate's measured QoR into the comparable triple the
    selection rule uses.

    ``delay_ns`` prefers the native whole-netlist ``sta`` worst path and
    falls back to ABC's own ``stime`` estimate, recording which one it used
    in ``delay_source`` -- the two are **not** interchangeable numbers (see
    this module's docstring and ``docs/cli/synthesize.md``), so a caller
    comparing two runs must check they came from the same source. Every
    candidate in a single sweep is measured the same way, so the *ranking*
    within one report is always consistent even when the extension is
    missing.
    """
    delay_ns: float | None = None
    delay_source: str | None = None
    scope_fields = {}
    worst_path = (sta or {}).get("worst_path") if sta else None
    if worst_path and worst_path.get("delay_ns") is not None:
        delay_ns = float(worst_path["delay_ns"])
        delay_source = "sta"
    elif abc_timing and abc_timing.get("critical_path_ps") is not None:
        delay_ns = float(abc_timing["critical_path_ps"]) / 1000.0
        delay_source = "abc_stime"
        scope_fields = {
            "scope": abc_timing["scope"],
            "scope_note": abc_timing["scope_note"],
        }

    meets = None
    if target_period_ns is not None and delay_ns is not None:
        meets = delay_ns <= target_period_ns
    return {
        "instance_count": instance_count,
        "area_um2": area_um2,
        "delay_ns": delay_ns,
        "delay_source": delay_source,
        "meets_constraint": meets,
        **scope_fields,
    }
