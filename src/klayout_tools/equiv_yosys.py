"""Yosys runner and SAT-output helpers shared by every ``klt equiv`` engine.

Leaf module of the ``equiv`` verb group (#8630): ``yosys`` binary resolution,
the one ``yosys -s`` subprocess launcher, the combinational ``.ys`` script
builder, and the ``sat -prove-asserts`` output classifier / counterexample
parser. Split out of ``equiv.py`` so that ``equiv_sequential``,
``equiv_transition`` and ``equiv_counterexample`` import these helpers
directly instead of back through the ``equiv`` facade, which is what broke the
``equiv`` <-> ``equiv_sequential`` import cycle. Behaviour and JSON output are
unchanged; ``equiv.py`` re-exports every name moved here.

This module imports nothing from the ``equiv`` group except ``equiv_errors``.
"""

from __future__ import annotations

import os
import re
import subprocess
import time
from dataclasses import dataclass
from typing import Any

from ._engine_proc import run_in_group
from ._paths import resolve_tool_binary
from ._verilog_params import chparam_lines, read_verilog_line
from .equiv_errors import EquivError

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
#: variants, all sharing these prefixes), latches, memories, and Yosys's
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
    script_path: str, timeout_s: float, binary: str = "yosys"
) -> _YosysRunResult:
    """Run ``<binary> -s <script_path>``, bounded by ``timeout_s`` -- the
    one Yosys launcher behind every stage of both engines. ``binary``
    (issue #2423) is the path ``_resolve_yosys_binary`` settled on for the
    run; the ``"yosys"`` default only spares a direct test a resolution
    stub. A process timeout is returned, never raised; only a binary that
    cannot be launched raises :class:`EquivError`."""
    started = time.monotonic()
    timed_out = False
    stdout = stderr = ""
    returncode: int | None = None
    try:
        completed = run_in_group(
            [binary, "-s", script_path],
            capture_output=True,
            text=True,
            timeout=timeout_s,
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
    resolved = os.path.realpath(path)
    if resolved == path:
        return path

    # POSIX can return undecodable filename bytes as surrogate characters.
    # Keep the link name when the UTF-8 script cannot represent its target.
    try:
        resolved.encode("utf-8")
    except UnicodeEncodeError:
        return path

    # Preserve the supplied link if its target cannot be quoted safely.
    # Yosys expands filename patterns and backslash escapes even in quotes,
    # so resolving such a target could select a different library.
    # Native Yosys can still follow the link, and sandbox failures get a hint.
    if re.search(r'["\r\n*?\[\]\\]', resolved):
        return path
    # A link target may introduce Yosys token delimiters.
    if re.search(r"[\s;#]", resolved):
        return f'"{resolved}"'
    return resolved


def _side_prep_lines(
    label: str,
    side: dict[str, Any],
    port_map: dict[str, str],
    *,
    extra_opt: bool = False,
) -> list[str]:
    """Build the ``.ys`` script lines that read, elaborate, flatten, and
    stash one side (``"gold"``/``"gate"``) of an equivalence request --
    shared between the combinational engine's own miter/sat script
    (:func:`_write_script`) and the ``"yosys-sequential"`` engine's
    ``equiv_make``-based scripts (:func:`_write_sequential_stage1_script`/
    :func:`_write_sequential_stage2_script`).

    ``extra_opt`` (issue #1353): runs a real ``opt -noff`` pass (the full
    ``opt_expr``/``opt_muxtree``/``opt_reduce``/``opt_merge``/``opt_clean``
    convergence loop, ``-noff`` skipping only the ``opt_dff`` sub-pass)
    after ``flatten``, in addition to the plain dead-code-only ``opt_clean``
    both engines already ran. Only the ``"yosys-sequential"`` engine's own
    script writers pass ``extra_opt=True`` -- the combinational engine
    (:func:`_write_script`) keeps its original, narrower ``opt_clean``-only
    normalization unchanged.

    **What it buys, measured rather than assumed.** Every liberty cell here
    was already expanded into real primitive logic by ``read_liberty``'s own
    ``function``/``ff`` group parsing (no ``-lib``, see the ``liberty``
    branch above) *before* ``flatten`` inlines it, so a resizer-inserted
    identity buffer chain or a same-function drive-strength swap
    (``a21oi_1`` -> ``a21oi_2``, an inserted ``buf_4``) becomes ordinary
    foldable primitive logic that ``opt`` collapses, where ``opt_clean``
    alone would only have removed already-dead cells. On the real GCD
    pre/post-route pair this repo's own canary runs, that takes stage 1's
    residual unproven-``$equiv``-cell count from 98 to 93 (controlled A/B on
    one netlist pair, ``openroad`` 26Q3-1510-g6cb3f2b704 + sky130A, Yosys
    ``0.67+post``, 2026-08-24). It does **not** on its own make that design
    converge -- what closes the remaining gap is stage 1's cut-point
    refinement loop (see this module's docstring); the value of this pass is
    that fewer wrongly-paired wires survive to be blacklisted there, so the
    proof that does converge drops fewer obligations.

    ``-noff`` (skip the ``opt_dff`` sub-pass) is deliberate, not incidental:
    it keeps every flip-flop cell and name **completely untouched** by this
    normalization -- ``opt_dff`` can merge/retime/remove registers, which
    would undercut the register-name correspondence ``equiv_make``'s
    name-based matching (and so this whole engine) depends on.

    ``side["opaque_cut"]`` (issue #10869) names a declared-blackbox instance
    that :func:`klayout_tools.equiv_opaque.plan_opaque_cut` matched on both
    sides; right after ``flatten`` ``expose -evert`` replaces it with module
    ports, so every proof built on these lines proves the logic *around* it.

    Liberty inputs (``liberty``, ``liberty_fallback``, ``blackbox_liberty``)
    reach the engine through :func:`_engine_liberty_path`, i.e. with symbolic
    links resolved where representable (issue #10195). Verilog inputs (``sources``,
    ``blackbox_verilog``) keep the path as given: resolving one would move
    its `` `include `` lookup away from the link's own directory.
    """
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
    # `-nowb` (issue #10929): a `(* whitebox *)` module of the sources is this
    # side's logic -- left marked it is never derived, lowered or flattened.
    defines, parameters = side.get("defines") or {}, side.get("parameters")
    for path in side["sources"]:
        lines.append(read_verilog_line(path, defines, parameters, no_whitebox=True))
    lines.append("setattr -mod -unset whitebox =A:whitebox")  # `-defer` placeholders
    # Issue #9652: modules the sources leave undefined, loaded after them and
    # before `hierarchy` -- the position `klt synthesize`'s own script uses, so
    # its `--verify-equivalence` gate elaborates the design it just synthesized.
    # A library cell the RTL names resolves from the liberty as real logic
    # (`liberty`'s own reading, so both sides expand it identically);
    # `-ignore_redef` keeps a stub the RTL itself defines, which a plain read
    # would reject as a re-definition. A macro stays an opaque `-lib` module:
    # `-nowb` drops a stub's `(* whitebox *)`, which `-lib` alone keeps (#10929).
    if side.get("liberty_fallback"):
        fallback = _engine_liberty_path(side["liberty_fallback"])
        lines.append(f"read_liberty -ignore_miss_func -ignore_redef {fallback}")
    lines += [
        f"read_verilog -lib -nowb {path}" for path in side.get("blackbox_verilog", ())
    ]
    lines += [
        f"read_liberty -lib {_engine_liberty_path(path)}"
        for path in side.get("blackbox_liberty", ())
    ]
    # Issue #3466: optional top-level parameter overrides.
    lines += chparam_lines(side.get("parameters") or {}, side["top"])
    hierarchy = f"hierarchy -check -top {side['top']}"
    if extra_opt:
        # Every sequential-engine script writer (stage 1, stage 2 and the
        # transition check) passes extra_opt=True; the combinational engine
        # does not. `hierarchy` precedes `proc` because module-qualified
        # overrides defer elaboration (issue #9770). `memory_map` (issue
        # #5369) lowers every inferred memory to logic and flip-flops: one
        # flip-flop per bit of a writable array, read logic for an array that
        # is never written. equiv_make refuses a module that still has one.
        lines += [hierarchy, "proc", "memory_map", "opt_clean"]
    else:
        # Issue #9770: elaborate before lowering. A module-qualified override
        # (#4698) reads the RTL with `-defer`, so modules stay abstract until
        # `hierarchy`; a `proc` that runs first lowers nothing, Yosys then
        # skips the still-unlowered top ("Ignoring module top because it
        # contains processes"), and `miter -equiv` emits a constant-`1`
        # assertion -- a vacuous "equivalent" that also hides every `$dff`
        # from the sequential-scope guard in `_write_script`.
        lines += [hierarchy, "proc", "opt_clean"]
    # Issue #10919: `flatten` keeps a `(* keep_hierarchy *)` module or
    # instance intact, and `equiv_make` then pairs it as a shared free
    # source whose inputs and body are never compared. Clear the attribute
    # on modules and on cells so `flatten` inlines it on both sides.
    lines += ["setattr -mod -unset keep_hierarchy", "setattr -unset keep_hierarchy */*"]
    lines += ["flatten", "opt_clean"]
    if side.get("opaque_cut"):
        lines.append(f"expose -evert c:{side['opaque_cut']['instance']}")
    if extra_opt:
        lines.append("opt -noff")
    if label == "gate" and port_map:
        lines.append(f"select -module {side['top']}")
        for gate_port, gold_port in port_map.items():
            lines.append(f"rename {gate_port} {gold_port}")
        lines.append("select -clear")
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
