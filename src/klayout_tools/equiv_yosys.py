"""Yosys runner and SAT-output helpers shared by every ``klt equiv`` engine.

Leaf module of the ``equiv`` verb group (#8630): ``yosys`` binary resolution,
the one ``yosys -s`` subprocess launcher, the combinational ``.ys`` script
builder, and the ``sat -prove-asserts`` output classifier / counterexample
parser. Split out of ``equiv.py`` so that ``equiv_sequential``,
``equiv_transition`` and ``equiv_counterexample`` import these helpers
directly instead of back through the ``equiv`` facade, which is what broke the
``equiv`` <-> ``equiv_sequential`` import cycle. Behaviour and JSON output are
unchanged; ``equiv.py`` re-exports every name moved here.

Its only imports from the ``equiv`` group are two leaves: errors and flatten.
"""

from __future__ import annotations

import os
import re
import subprocess
import time
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from ._engine_proc import run_in_group
from ._paths import resolve_tool_binary
from ._verilog_params import (
    chparam_lines,
    engine_liberty_target,
    equiv_source_lines,
    equiv_stub_lines,
    yosys_filename,
)
from .equiv_errors import EquivError
from .equiv_flatten import flatten_command

#: Environment-variable overrides for this module's three wrapped engine
#: binaries (issue #2423, the ``equiv.py``/``sim.py`` port of
#: ``lvs_netgen.py``'s ``$KLT_NETGEN_BINARY``, issue #2373) -- checked after
#: the matching ``request.<name>_binary`` field and before the bare name on
#: ``PATH``. ``request.<name>_binary`` rather than an ``options.<name>_binary``
#: sub-object: unlike ``klt lvs``'s ``options`` block, every other
#: ``klt equiv`` request field (``engine``, ``timeout_s``, ``sim_backend``,
#: ``induction_depth``) already sits directly on the request document, so
#: these three match that existing convention instead of introducing a new
#: nesting shape this module has never had.
_YOSYS_BINARY_ENV_VAR = "KLT_YOSYS_BINARY"

OPAQUE_CUT_READY = "equiv_opaque_cut_ready"
#: Set on each module of a declared library by the opaque-instance check's reads.
DECLARED_BLACKBOX_ATTR = "klt_declared_blackbox"

#: Unlike ``netgen``/``netgen-lvs`` (issue #2373), there is no known
#: distro-name collision for any of these three -- a single bare name each.
_YOSYS_BINARY_NAMES: tuple[str, ...] = ("yosys",)


def _resolve_yosys_binary(request_doc: dict[str, Any], request_dir: str) -> str:
    """Resolve the ``yosys`` binary to invoke for this run (issue #2423),
    via ``request.yosys_binary`` -> ``$KLT_YOSYS_BINARY`` -> ``yosys`` on
    ``PATH`` (:func:`klayout_tools._paths.resolve_tool_binary`).

    Concretely fixes the friction issue #2423 names: on a host whose
    ``yosys`` on ``PATH`` is a WASI-sandboxed build (e.g. ``yowasp-yosys``,
    issue #1755/#1368) that cannot read this module's own generated
    ``.ys`` script off disk, a caller can now point at a native build
    elsewhere instead of having to reshape ``$PATH``.
    """
    resolved = resolve_tool_binary(
        "yosys",
        request_doc,
        option_key="yosys_binary",
        option_label="request.yosys_binary",
        env_var=_YOSYS_BINARY_ENV_VAR,
        request_dir=request_dir,
        fallback_names=_YOSYS_BINARY_NAMES,
        error_cls=EquivError,
        install_hint="Install yosys (https://github.com/YosysHQ/yosys).",
    )
    # `resolve_tool_binary` is typed `-> str | None` because `required=False`
    # callers may get `None`; with its default `required=True` it either
    # returns a path or raises `error_cls`, so narrow it for the caller
    # (same idiom as `_geode.py` / `drc_klayout_app.py`).
    assert resolved is not None
    return resolved


#: RTLIL cell-type prefixes that mean "this module has state" -- flip-flops
#: (``$dff``/``$adff``/``$sdff`` and their enable/async-reset/set-reset
#: variants, all sharing these prefixes), latches, writable memories, Yosys's
#: internal set/reset cell. Detected *before* the SAT run via a
#: ``select -assert-none`` guard (see :func:`_write_script`) -- this MVP is
#: combinational-only (see module docstring).
_SEQUENTIAL_CELL_GLOBS = (
    "$dff*",
    "$adff*",
    "$sdff*",
    "$dlatch*",
    "$sr*",
    "$mem*",
    "$fsm*",
)

_SAT_SUCCESS_RE = re.compile(r"SAT proof finished - no model found: SUCCESS!")
_SAT_FAIL_RE = re.compile(r"SAT proof finished - model found: FAIL!")
_SAT_TIMEOUT_RE = re.compile(r"Interrupted SAT solver: TIMEOUT!")

#: A plain ``sat`` model query's two verdicts, and the pass's banner that
#: opens each invocation's section of a log.
_SAT_MODEL_RE = re.compile(r"^SAT solving finished - model found:$", re.MULTILINE)
_SAT_NO_MODEL_RE = re.compile(
    r"^SAT solving finished - no model found\.$", re.MULTILINE
)
_SAT_PASS_RE = re.compile(r"^\d+\. Executing SAT pass.*$", re.MULTILINE)

_SIGNAL_TABLE_HEADER_RE = re.compile(r"Signal Name.*Bin\s*$")


@dataclass(frozen=True)
class _YosysRunResult:
    """One ``yosys -s`` invocation's captured outcome (see
    :func:`_run_yosys_subprocess`)."""

    timed_out: bool
    returncode: int | None
    stdout: str
    stderr: str
    elapsed_s: float


def _run_yosys_subprocess(
    script_path: str,
    timeout_s: float,
    binary: str = "yosys",
    deps: str | None = None,
    cwd: str | None = None,
) -> _YosysRunResult:
    """Run ``<binary> -s <script_path>``, bounded by ``timeout_s`` -- the
    one Yosys launcher behind every stage of both engines. ``binary``
    (issue #2423) is the path ``_resolve_yosys_binary`` settled on for the
    run; the ``"yosys"`` default only spares a direct test a resolution
    stub. A process timeout is returned, never raised; only a binary that
    cannot be launched raises :class:`EquivError`."""
    # A relative binary path is relative to this process, not to ``cwd``.
    if cwd and os.path.dirname(binary):
        binary = os.path.abspath(binary)
    started = time.monotonic()
    timed_out = False
    stdout = stderr = ""
    returncode: int | None = None
    try:
        completed = run_in_group(
            [binary, "-s", script_path] + (["-E", deps] if deps else []),
            capture_output=True,
            text=True,
            timeout=timeout_s,
            cwd=cwd,
        )
        stdout = completed.stdout or ""
        stderr = completed.stderr or ""
        returncode = completed.returncode
    except subprocess.TimeoutExpired:
        # Mirrors `sim.py`'s `_run_corner`: a killed process's partial
        # output is not trusted -- the run is classified purely on
        # `timed_out`, never on whatever text happened to be captured
        # before the kill.
        timed_out = True
    except OSError as exc:
        raise EquivError(f"could not launch yosys: {exc}") from exc
    return _YosysRunResult(
        timed_out, returncode, stdout, stderr, round(time.monotonic() - started, 3)
    )


def _write_yosys_log(log_path: str, run: _YosysRunResult) -> None:
    try:
        with open(log_path, "w", encoding="utf-8") as handle:
            handle.write(run.stdout)
            if run.stderr:
                handle.write("\n--- stderr ---\n")
                handle.write(run.stderr)
    except OSError:
        pass


def _engine_liberty_path(path: str) -> str:
    """A liberty input argument for the engine (issue #10195). Paths reached
    through links use ``os.path.realpath``, quoted as needed for ``read_liberty``,
    whenever the target can be represented safely in a Yosys script.

    A WASI-sandboxed Yosys build (e.g. ``yowasp-yosys``) preopens each
    top-level host directory separately and does not follow a link whose
    target is an absolute path, so it reports a linked liberty as ``File
    `<path>' not found or is a directory`` right after request validation
    read it. A native build follows the link, so the same request passes
    there and fails only under the sandbox. Only this ``.ys`` line changes:
    the resolved side keeps ``os.path.abspath`` of the path as given (the
    link), so the report's ``gold`` / ``gate`` path fields and the stage
    fingerprint are unchanged. Resolving a liberty cannot change what is
    read, because Yosys does not follow a liberty ``include_file(...)`` --
    which is exactly why Verilog inputs are not resolved too.
    """
    return yosys_filename(engine_liberty_target(path))


def new_declaration_marker() -> str:
    """A frontend attribute reserved for this elaboration's library reads."""
    return f"{DECLARED_BLACKBOX_ATTR}_{uuid4().hex}"


def declaration_marker_lines(marker: str) -> list[str]:
    """Canonicalize declaration origin after parameter derivation.

    A source's own attributes can survive in the frontend AST even after
    `setattr` unsets them on the initial RTLIL module. Give library reads a
    fresh marker, then clear any source-supplied canonical marker and replace
    the fresh one only after hierarchy. The dumps remain deterministic.
    """
    return [
        f"setattr -mod -unset {DECLARED_BLACKBOX_ATTR} =A:{DECLARED_BLACKBOX_ATTR}",
        f"setattr -mod -set {DECLARED_BLACKBOX_ATTR} 1 -unset {marker} =A:{marker}",
    ]


def _side_read_lines(side: dict[str, Any], *, marker: str = "") -> list[str]:
    """Read this side's sources, declarations and parameters in proof order.

    ``marker`` tags declared modules for the opaque-instance check.
    """
    mark = f" -setattr {marker}" if marker else ""
    lines: list[str] = []
    if side.get("liberty"):
        # No `-lib`: turns each cell's liberty `function` string into
        # real logic (a plain module `flatten` can inline), not an
        # opaque blackbox -- see `_resolve_side`'s `liberty` docs.
        # `-ignore_miss_func` skips any cell lacking a `function` spec
        # (e.g. a pure sequential cell) rather than erroring the whole
        # liberty read; such a cell surfaces instead as a missing-submodule
        # `hierarchy` error if the netlist actually instantiates it.
        liberty = _engine_liberty_path(side["liberty"])
        lines.append(f"read_liberty -ignore_miss_func {liberty}")
    lines += equiv_source_lines(side)
    # Issue #9652: modules the sources leave undefined, loaded after them and
    # before `hierarchy` -- the position `klt synthesize`'s own script uses, so
    # its `--verify-equivalence` gate elaborates the design it just synthesized.
    # A library cell the RTL names resolves from the liberty as real logic
    # (`liberty`'s own reading, so both sides expand it identically);
    # `-ignore_redef` keeps a stub the RTL itself defines, which a plain read
    # would reject as a re-definition. A macro stays an opaque `-lib` module.
    if side.get("liberty_fallback"):
        fallback = _engine_liberty_path(side["liberty_fallback"])
        lines.append(f"read_liberty -ignore_miss_func -ignore_redef {fallback}")
    lines += [
        line.replace(" -lib", f" -lib{mark}", 1) for line in equiv_stub_lines(side)
    ]
    lines += [
        f"read_liberty -lib{mark} {_engine_liberty_path(path)}"
        for path in side.get("blackbox_liberty", ())
    ]
    # Issue #3466: optional top-level parameter overrides.
    lines += chparam_lines(side.get("parameters") or {}, side["top"])
    return lines


def _port_rename_lines(label: str, top: str, port_map: dict[str, str]) -> list[str]:
    lines: list[str] = []
    if label == "gate" and port_map:
        lines.append(f"select -module {top}")
        for gate_port, gold_port in port_map.items():
            lines.append(f"rename {gate_port} {gold_port}")
        lines.append("select -clear")
    return lines


def _side_prep_lines(
    label: str,
    side: dict[str, Any],
    port_map: dict[str, str],
    *,
    extra_opt: bool = False,
    coalesce: bool = True,
) -> list[str]:
    """Elaborate one side, or load the design already validated for the
    opaque cut or inspected by the opaque-instance check.

    The sequential stages map memories and normalize combinational logic with
    `opt -noff`; the combinational engine keeps its narrower dead-code-only
    normalization. `-noff` skips `opt_dff`, which can merge, retime or remove
    registers and so undercut name-based correspondence. It does not keep
    flip-flops untouched though (issue #11227): `opt_merge` still merges
    flip-flops whose inputs are visibly identical, and `opt_clean` drops unused
    ones. ``coalesce=False`` omits it, keeping every register as stored.
    """
    if side.get("opaque_cut"):
        if not extra_opt:
            raise EquivError("request.opaque_cut needs a prepared sequential proof")
        cut = side["opaque_cut"]
        lines = [f"read_rtlil {cut.design if coalesce else cut.stored}"]
    else:
        if design := side.get("checked_design"):
            lines = [f"read_rtlil {yosys_filename(design)}"]
        else:
            lines = _side_read_lines(side)
            # Module-qualified overrides defer elaboration until hierarchy (#9770).
            lines += [f"hierarchy -check -top {side['top']}", "proc"]
        # Sequential stages (extra_opt): `memory_map` (#5369) attempts to lower
        # memories to flops, latches or logic; mixed write clocks/edges can
        # leave one, which equiv_make refuses. Combinational proofs lower ROMs
        # only (#11164) and still reject writable memories.
        lines.append("memory_map" if extra_opt else "memory_map -rom-only")
        # A retained instance can hide differences from equiv_make (#10919).
        lines += [
            "opt_clean",
            "setattr -mod -unset keep_hierarchy",
            "setattr -unset keep_hierarchy */*",
            flatten_command(side),
            "opt_clean",
        ]
        if extra_opt and coalesce:
            lines.append("opt -noff")
        lines += _port_rename_lines(label, side["top"], port_map)
    lines.append(f"design -stash {label}_design")
    return lines


def _write_script(
    *,
    script_path: str,
    gold: dict[str, Any],
    gate: dict[str, Any],
    port_map: dict[str, str],
    netlist_path: str,
    sat_timeout_s: int,
) -> None:
    """Generate the ``.ys`` equivalence-check script.

    The recipe (canonical, from the Yosys manual's own equivalence-checking
    worked example): read + ``hierarchy`` + ``proc`` + flatten each side into a single
    module under its own design *stash* namespace (so both sides may
    legally share a top-level module name, e.g. both called ``top``);
    reject either side if it contains sequential cells (combinational-only
    MVP -- see :data:`_SEQUENTIAL_CELL_GLOBS`); copy both stashed
    top-modules into the current design as ``gold``/``gate``; write them
    out as one combined, flattened Verilog file (reused for the
    counterexample-confirmation testbench, see :func:`confirm_counterexample`);
    build a ``miter -equiv`` circuit with an assertion that the two never
    diverge; and ask ``sat -prove-asserts`` to prove or refute it.

    Every path embedded in the script is absolute, so the script runs
    correctly regardless of the invoking process's own working directory.
    """
    lines: list[str] = []

    for label, side in (("gold", gold), ("gate", gate)):
        lines += _side_prep_lines(label, side, port_map)

    lines.append(f"design -copy-from gold_design -as gold {gold['top']}")
    lines.append(f"design -copy-from gate_design -as gate {gate['top']}")
    lines.append(
        "select -assert-none "
        + " ".join(f"gold/t:{glob} gate/t:{glob}" for glob in _SEQUENTIAL_CELL_GLOBS)
    )
    lines.append(f"write_verilog -noattr {netlist_path}")
    lines.append("miter -equiv -make_assert -make_outputs -flatten gold gate miter")
    lines.append("flatten miter")
    lines.append("hierarchy -top miter")
    lines.append(f"sat -prove-asserts -show-ports -timeout {sat_timeout_s} miter")

    try:
        with open(script_path, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
    except OSError as exc:
        raise EquivError(
            f"could not write equiv script '{script_path}': {exc}"
        ) from exc


def _sequential_error_message(stdout: str, stderr: str) -> str | None:
    """Translate the ``select -assert-none`` sequential-cell guard's Yosys
    error into a clear, actionable :class:`EquivError` message -- ``None``
    if neither stream shows that specific failure (the caller falls back to
    :func:`yosys_error_message`).
    """
    combined = f"{stdout}\n{stderr}"
    if "Assertion failed: selection is not empty:" not in combined:
        return None
    if not any(f"t:{glob}" in combined for glob in _SEQUENTIAL_CELL_GLOBS):
        return None
    return (
        "combinational-only MVP: gold and/or gate contains sequential "
        "elements (flip-flops, latches, or memories). klt equiv's Phase 0 "
        "scope (issue #707) is combinational equivalence only -- sequential "
        "designs need a future phase (temporal induction / BMC via "
        "SymbiYosys)."
    )


def _classify_sat_result(stdout: str) -> tuple[str, list[dict[str, str]]]:
    """Classify a completed ``sat -prove-asserts`` run's stdout into
    ``(status, diagnostics)``.

    Precedence: an internal solver timeout always wins (never
    ``"equivalent"``, per this module's own scope), then a proven
    counterexample, then a proven equivalence. Anything else (unexpected
    output shape -- should not happen with the fixed recipe this module
    generates, but defensively handled rather than crashing) is reported
    ``"inconclusive"`` with a diagnostic explaining why.
    """
    if _SAT_TIMEOUT_RE.search(stdout):
        return "inconclusive", [
            {
                "severity": "error",
                "code": "solver_timeout",
                "message": "yosys's internal SAT solver hit its own --timeout "
                "before reaching a verdict -- proof is inconclusive, not "
                "'equivalent'",
            }
        ]
    if _SAT_FAIL_RE.search(stdout):
        return "counterexample", []
    if _SAT_SUCCESS_RE.search(stdout):
        return "equivalent", []
    return "inconclusive", [
        {
            "severity": "error",
            "code": "unrecognized_solver_output",
            "message": "could not determine a SAT proof verdict from yosys's "
            "output -- proof is inconclusive, not 'equivalent'",
        }
    ]


def _parse_signal_table(stdout: str) -> dict[str, str]:
    """Parse the ``Signal Name / Dec / Hex / Bin`` table ``sat -show-ports``
    prints for a found model into ``{signal_name: bin_string}``.

    Only the ``Bin`` column is used -- ``sat``'s ``Dec``/``Hex`` columns
    render as ``--`` for wide buses (observed live on a 24x24-bit
    multiplier miter: Yosys 0.33), while ``Bin`` always carries the full,
    exact-width bit string. Empty dict if the table is not found (should
    not happen when :func:`_classify_sat_result` reported
    ``"counterexample"``).
    """
    lines = stdout.splitlines()
    signals: dict[str, str] = {}
    seen_header = False
    in_table = False
    for line in lines:
        if not seen_header:
            if _SIGNAL_TABLE_HEADER_RE.search(line):
                seen_header = True
            continue
        if not in_table:
            if line.strip().startswith("---"):
                in_table = True
            continue
        stripped = line.strip()
        if not stripped:
            break
        parts = stripped.split()
        if len(parts) < 2:
            break
        name = parts[0].lstrip("\\")
        signals[name] = parts[-1]
    return signals


def _decode_bin(bin_str: str) -> int | None:
    """Decode a solver ``Bin`` value to an ``int``, or ``None`` when it
    contains an undef/don't-care bit (``x``/``-``/``z``)."""
    if all(ch in "01" for ch in bin_str):
        return int(bin_str, 2)
    return None


def _build_counterexample(signals: dict[str, str]) -> dict[str, Any]:
    """Turn the parsed miter signal table into the documented
    ``counterexample`` shape: ``inputs``/``gold_outputs``/``gate_outputs``
    (each ``{name: {bin, width, value}}``) plus ``diverging_outputs``.
    """
    inputs: dict[str, Any] = {}
    gold_outputs: dict[str, Any] = {}
    gate_outputs: dict[str, Any] = {}

    for name, bin_str in signals.items():
        entry = {"bin": bin_str, "width": len(bin_str), "value": _decode_bin(bin_str)}
        if name.startswith("in_"):
            inputs[name[len("in_") :]] = entry
        elif name.startswith("gold_"):
            gold_outputs[name[len("gold_") :]] = entry
        elif name.startswith("gate_"):
            gate_outputs[name[len("gate_") :]] = entry
        # "trigger" (and any other miter-internal signal) is intentionally
        # ignored -- it is not part of either module's own interface.

    diverging = sorted(
        name
        for name in gold_outputs
        if name in gate_outputs
        and gold_outputs[name]["bin"] != gate_outputs[name]["bin"]
    )

    return {
        "inputs": inputs,
        "gold_outputs": gold_outputs,
        "gate_outputs": gate_outputs,
        "diverging_outputs": diverging,
        "confirmed_by_simulation": None,
        "simulation": None,
        "simulation_cross_check": None,
    }
