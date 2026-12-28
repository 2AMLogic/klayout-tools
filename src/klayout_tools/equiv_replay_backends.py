"""Replay-backend constants, binary resolution, and subprocess execution for
:mod:`klayout_tools.equiv_replay` (#8734).

Split out of ``equiv_replay.py`` to keep it under the file-size ceiling; every
public name is re-exported from :mod:`klayout_tools.equiv_replay`, which is
where callers (and tests patching ``equiv_replay.<name>``) resolve them.
"""

from __future__ import annotations

import os
import re
import subprocess
from typing import Any

from ._engine_proc import run_in_group
from ._jsonnum import is_finite_number
from ._paths import resolve_tool_binary
from .equiv_errors import EquivError

#: Replay backends are independent of the proof engine (see #2223).
SUPPORTED_SIM_BACKENDS = ("iverilog", "verilator", "both")

#: Omitting ``request.sim_backend`` preserves the historical Icarus replay.
DEFAULT_SIM_BACKEND = "iverilog"

#: The backend whose replay is **canonical for evidence** -- it is the one
#: that populates ``counterexample.simulation``/``confirmed_by_simulation``
#: under ``"both"``. Verilator is a cross-check/fast path, never a silent
#: replacement for it.
CANONICAL_SIM_BACKEND = "iverilog"

#: The cross-check backend ``"both"`` pairs :data:`CANONICAL_SIM_BACKEND`
#: with.
CROSS_CHECK_SIM_BACKEND = "verilator"

#: Per-backend ``(version command, version regex)`` -- mirrors
#: ``functional_verification.py``'s own ``_ENGINE_VERSION_COMMANDS`` table
#: rather than inventing a parallel convention.
_SIM_BACKEND_VERSION_COMMANDS = {
    "iverilog": (["iverilog", "-V"], re.compile(r"Icarus Verilog version (\S+)")),
    "verilator": (["verilator", "--version"], re.compile(r"Verilator (\S+)")),
}

#: On-the-wire ``simulation.engine`` label per replay backend. ``"icarus"``
#: is the value this command has always emitted for the ``iverilog``/``vvp``
#: path -- kept verbatim (it is the same name
#: ``functional_verification.py``'s own engine axis uses), so no existing
#: consumer sees a changed value.
SIM_ENGINE_LABEL = {"iverilog": "icarus", "verilator": "verilator"}

#: Human-readable tool label used in this module's own diagnostics.
SIM_BACKEND_LABEL = {"iverilog": "iverilog/vvp", "verilator": "verilator"}

#: Whether a backend models 4-state (``0``/``1``/``x``/``z``) values.
#: Verilator is 2-state: an undriven register reads ``0`` where Icarus
#: reads ``x``. Declared per-run in ``simulation.four_state`` so a
#: cross-backend bit difference can be *explained* rather than silently
#: tolerated -- see :func:`compare_replay_outputs`.
SIM_BACKEND_FOUR_STATE = {"iverilog": True, "verilator": False}

#: Default compile-step budget for the ``iverilog`` replay backend, used when
#: the request does not set ``replay_compile_timeout_s`` (#11624). A large
#: netlist's parse depends on host load, so a request can raise it.
_IVERILOG_COMPILE_TIMEOUT_S = 30

#: Default compile-step budget for the ``verilator`` replay backend, used when
#: the request does not set ``replay_compile_timeout_s`` (#11624). Verilator
#: front-ends *and then C++-compiles* the design, so its one-off build cost
#: is much larger than Icarus's parse -- that upfront cost is exactly what
#: the per-vector speedup pays back on a long run. Generous enough for a
#: real netlist's C++ build, still bounded.
_VERILATOR_COMPILE_TIMEOUT_S = 300

#: Run-step budget, shared by both replay backends.
_REPLAY_RUN_TIMEOUT_S = 30

#: Request field that overrides both compile-step defaults (#11624): a
#: positive number of seconds up to :data:`MAX_REPLAY_COMPILE_TIMEOUT_S`, or
#: ``null``/omitted for the defaults above.
REPLAY_COMPILE_TIMEOUT_FIELD = "replay_compile_timeout_s"

#: The longest accepted compile budget, in seconds (about 23 days). The OS
#: wait behind it counts milliseconds in a C ``int`` and raises
#: ``OverflowError`` a little above this.
MAX_REPLAY_COMPILE_TIMEOUT_S = 2_000_000

#: Replay-binary env overrides / PATH names (issue #2423), resolved like
#: ``KLT_YOSYS_BINARY`` in ``equiv.py``.
_IVERILOG_BINARY_ENV_VAR = "KLT_IVERILOG_BINARY"
_VVP_BINARY_ENV_VAR = "KLT_VVP_BINARY"

_IVERILOG_BINARY_NAMES: tuple[str, ...] = ("iverilog",)
_VVP_BINARY_NAMES: tuple[str, ...] = ("vvp",)


def resolve_sim_backend(sim_backend: str | None, request_doc: dict[str, Any]) -> str:
    """The effective replay backend: the explicit ``sim_backend`` argument
    (the CLI's ``--sim-backend``) when given, else ``request.sim_backend``,
    else :data:`DEFAULT_SIM_BACKEND` -- the same override-the-request-field
    precedence ``timeout_s`` already has.

    Raises :class:`EquivError` for an unsupported value, exactly as an
    unsupported ``engine`` does.
    """
    effective = sim_backend
    if effective is None:
        effective = request_doc.get("sim_backend", DEFAULT_SIM_BACKEND)
    if effective not in SUPPORTED_SIM_BACKENDS:
        raise EquivError(
            f"unsupported sim_backend '{effective}' "
            f"(supported: {', '.join(SUPPORTED_SIM_BACKENDS)})"
        )
    return effective


def replay_backends(sim_backend: str) -> tuple[str, str | None]:
    """``(canonical, cross_check)`` replay backends for ``sim_backend``.

    ``"both"`` pairs the canonical ``iverilog`` replay with a ``verilator``
    cross-check; every other value runs that one backend alone (no
    cross-check, and -- importantly -- no silent fallback to the other).
    """
    if sim_backend == "both":
        return (CANONICAL_SIM_BACKEND, CROSS_CHECK_SIM_BACKEND)
    return (sim_backend, None)


def replay_compile_timeout_s(backend: str, request_doc: dict[str, Any]) -> float:
    """The compile-step budget, in seconds, for replay ``backend`` (#11624):
    ``request.replay_compile_timeout_s`` when the request sets it, else the
    backend's own default (:data:`_IVERILOG_COMPILE_TIMEOUT_S` or
    :data:`_VERILATOR_COMPILE_TIMEOUT_S`) -- so a request that sets nothing
    gets exactly the budget it always had. Raises :class:`EquivError` for a
    value that is not a positive finite number of at most
    :data:`MAX_REPLAY_COMPILE_TIMEOUT_S`; ``null`` is the same as omitted.
    """
    requested = request_doc.get(REPLAY_COMPILE_TIMEOUT_FIELD)
    if requested is None:
        if backend == "verilator":
            return _VERILATOR_COMPILE_TIMEOUT_S
        return _IVERILOG_COMPILE_TIMEOUT_S
    if not is_finite_number(requested) or not (
        0 < requested <= MAX_REPLAY_COMPILE_TIMEOUT_S
    ):
        raise EquivError(
            f"request.{REPLAY_COMPILE_TIMEOUT_FIELD} must be a positive finite "
            f"number, at most {MAX_REPLAY_COMPILE_TIMEOUT_S}"
        )
    return requested


def check_replay_compile_timeout_s(request_doc: dict[str, Any]) -> None:
    """Fail fast (exit ``1``) on a malformed ``request.replay_compile_timeout_s``
    before any proof runs, as ``timeout_s`` is checked -- rather than only
    when a counterexample happens to reach the replay compile that reads it."""
    replay_compile_timeout_s(CANONICAL_SIM_BACKEND, request_doc)


def resolve_iverilog_binary(
    request_doc: dict[str, Any], request_dir: str
) -> str | None:
    """Resolve the ``iverilog`` binary for the counterexample-replay path
    (issue #2423), via ``request.iverilog_binary`` -> ``$KLT_IVERILOG_BINARY``
    -> ``iverilog`` on ``PATH``. ``required=False``: unlike
    :func:`_resolve_yosys_binary`, a bare ``iverilog`` genuinely absent from
    ``PATH`` (no override given) is not an application error here -- it is
    ``run_replay_backend``'s own long-standing "simulator not installed"
    degrade to a diagnostic, which this function must not disturb. An
    *explicitly-named* override that is not runnable still raises
    (never a silent fallback), exactly like every other tool this issue
    covers."""
    return resolve_tool_binary(
        "iverilog",
        request_doc,
        option_key="iverilog_binary",
        option_label="request.iverilog_binary",
        env_var=_IVERILOG_BINARY_ENV_VAR,
        request_dir=request_dir,
        fallback_names=_IVERILOG_BINARY_NAMES,
        error_cls=EquivError,
        install_hint="Install Icarus Verilog (https://steveicarus.github.io/iverilog/).",
        required=False,
    )


def resolve_vvp_binary(request_doc: dict[str, Any], request_dir: str) -> str | None:
    """Resolve the ``vvp`` binary for the counterexample-replay path (issue
    #2423) -- the ``vvp`` counterpart of :func:`resolve_iverilog_binary`;
    see that function's docstring for the shared ``required=False``
    rationale."""
    return resolve_tool_binary(
        "vvp",
        request_doc,
        option_key="vvp_binary",
        option_label="request.vvp_binary",
        env_var=_VVP_BINARY_ENV_VAR,
        request_dir=request_dir,
        fallback_names=_VVP_BINARY_NAMES,
        error_cls=EquivError,
        install_hint="Install Icarus Verilog (https://steveicarus.github.io/iverilog/).",
        required=False,
    )


def run_replay_backend(
    *,
    backend: str,
    netlist_path: str,
    tb_path: str,
    output_dir: str,
    stem: str,
    request_doc: dict[str, Any],
    request_dir: str,
) -> tuple[str | None, str | None, dict[str, str | None]]:
    """Compile and run the generated replay testbench ``tb_path`` against
    the flattened ``netlist_path`` under ``backend``.

    Returns ``(stdout, failure_message, binaries)``: ``(stdout, None, ...)``
    on a completed run, or ``(None, message, ...)`` naming exactly why the
    replay could not be completed (missing binary, compile timeout, compile
    error, run failure). ``binaries`` is ``{"iverilog_binary": ...,
    "vvp_binary": ...}`` for the ``iverilog`` backend (``None`` for whichever
    of the two never got resolved/attempted), or ``{}`` for ``verilator``
    (issue #2423 adds no override for that backend -- see this module's own
    docstring, "Replay backend"). The compile step runs under
    :func:`replay_compile_timeout_s` of ``backend`` and ``request_doc``, and
    a compile that exceeds that budget is reported naming it (#11624). The
    compile is stopped as a process group, so ``verilator``'s ``make``/C++
    compiler children do not outlive the attempt.

    Never raises for a plain "not installed" absence -- an unavailable
    backend is reported as unavailable, never fabricated, per this repo's
    own convention -- **except** when ``request.iverilog_binary``/
    ``request.vvp_binary`` (or their ``$KLT_*_BINARY`` env var counterparts)
    explicitly names a binary that turns out not to be runnable: that one
    case *does* raise :class:`EquivError` (issue #2423, mirrors
    ``lvs_netgen._resolve_netgen_binary``'s "never a silent fallback" rule)
    rather than silently degrading to the same diagnostic a simple absence
    produces -- an override the caller believes is in force but is not
    would otherwise go unnoticed.
    """
    if backend == "verilator":
        mdir = os.path.join(output_dir, f"{stem}_verilator")
        exe_name = f"{stem}_verilator_bin"
        compile_cmd = [
            "verilator",
            "--binary",
            # Yosys-written netlists routinely trip Verilator *lint*
            # warnings (module name vs. file name, unused signals) that say
            # nothing about the replayed values; the replay is a value
            # check, not a lint gate. Real errors still fail the compile.
            "-Wno-fatal",
            "--top-module",
            "equiv_tb",
            "--Mdir",
            mdir,
            "-o",
            exe_name,
            netlist_path,
            tb_path,
        ]
        compile_tool = "verilator"
        compile_timeout_s = replay_compile_timeout_s(backend, request_doc)
        run_cmd = [os.path.join(mdir, exe_name)]
        run_tool = "the verilator --binary executable"
        binaries: dict[str, str | None] = {}
    else:
        iverilog_binary = resolve_iverilog_binary(request_doc, request_dir)
        vvp_binary = resolve_vvp_binary(request_doc, request_dir)
        binaries = {"iverilog_binary": iverilog_binary, "vvp_binary": vvp_binary}
        if iverilog_binary is None:
            return (
                None,
                "iverilog not found on $PATH -- counterexample reported by "
                "the solver only, not independently confirmed by simulation",
                binaries,
            )
        vvp_path = os.path.join(output_dir, f"{stem}.vvp")
        compile_cmd = [
            iverilog_binary,
            "-g2012",
            # Icarus reserves `bool`/`wreal` as extension types by default.
            # Yosys does not, and writes such a port unescaped into the
            # netlist, which then fails to compile (#11562). Neither input
            # uses an extension type.
            "-gno-xtypes",
            "-o",
            vvp_path,
            netlist_path,
            tb_path,
        ]
        compile_tool = "iverilog"
        compile_timeout_s = replay_compile_timeout_s(backend, request_doc)
        if vvp_binary is None:
            return (
                None,
                "vvp not found on $PATH -- counterexample reported by the "
                "solver only, not independently confirmed by simulation",
                binaries,
            )
        run_cmd = [vvp_binary, vvp_path]
        run_tool = "vvp"

    try:
        compiled = run_in_group(
            compile_cmd,
            capture_output=True,
            text=True,
            timeout=compile_timeout_s,
        )
    except FileNotFoundError:
        return (
            None,
            f"{compile_tool} not found on $PATH -- counterexample "
            "reported by the solver only, not independently confirmed "
            "by simulation",
            binaries,
        )
    except subprocess.TimeoutExpired:
        return (
            None,
            f"{compile_tool} did not complete within {compile_timeout_s}s "
            "while compiling the counterexample-confirmation testbench",
            binaries,
        )

    if compiled.returncode != 0:
        tail = (compiled.stderr or compiled.stdout).strip()[-500:]
        return (
            None,
            f"{compile_tool} failed to compile the counterexample-"
            f"confirmation testbench: {tail}",
            binaries,
        )

    try:
        ran = subprocess.run(
            run_cmd, capture_output=True, text=True, timeout=_REPLAY_RUN_TIMEOUT_S
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
        return (
            None,
            f"could not run confirmation testbench with {run_tool}: {exc}",
            binaries,
        )

    return (ran.stdout or "", None, binaries)


def sim_backend_version(backend: str, binary: str | None = None) -> str | None:
    """The replay ``backend``'s own reported version string, or ``None``
    when it is not installed / does not report one -- the per-backend
    generalisation of the old ``iverilog -V``-only probe, mirroring
    ``functional_verification.py``'s ``_ENGINE_VERSION_COMMANDS`` table.

    ``binary`` (issue #2423), when given, replaces the version command's own
    bare tool name with the resolved absolute path the caller actually
    invoked for compile/run -- so a ``request.iverilog_binary``/
    ``$KLT_IVERILOG_BINARY`` override never reports the bare-PATH
    ``iverilog``'s version (or ``None``) for a replay that used a different
    build. Left ``None`` (the default) for the ``verilator`` backend, which
    this issue's scope does not add an override for.
    """
    command, pattern = _SIM_BACKEND_VERSION_COMMANDS[backend]
    if binary is not None:
        command = [binary, *command[1:]]
    try:
        completed = subprocess.run(command, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    text = (completed.stdout or "") + (completed.stderr or "")
    match = pattern.search(text)
    return match.group(1) if match else None
