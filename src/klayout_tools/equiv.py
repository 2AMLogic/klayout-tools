"""Prove or refute equivalence between two RTL/gate-level netlists via
Yosys, headless.

Pure library: :func:`run_equiv` returns plain Python data (a ``dict`` of
JSON-serialisable primitives) and never prints, mirroring ``lvs.py``/
``sim.py``/``synthesize.py``. Serialisation and human-readable formatting
live in the CLI command module (``cli/equiv_cmd.py``). The full behaviour
spec (request/response schema, engines, exit codes) is
``docs/cli/equiv.md``.

Public entry points: :func:`run_equiv`, :func:`load_request` /
:func:`load_request_arg`, :func:`check_equiv_report` (``--check``),
:func:`rerun_equiv_report` (``--rerun``) and
:func:`~klayout_tools.equiv_stage.load_committed_stage1` (``--resume``).

Engines (``request.engine``):

- ``"yosys"`` (default): combinational only, via Yosys's ``miter -equiv`` /
  ``sat -prove-asserts`` flow. A design with registers, latches or memories
  is rejected up front (see :func:`_sequential_error_message`).
- ``"yosys-sequential"``: register-correspondence sequential equivalence
  via Yosys's ``equiv_make``/``equiv_induct`` family, with a bounded
  cut-point refinement loop, a register-transition proof (#8185) and a bounded
  SAT search as stage 2. Not SymbiYosys: ``sby`` has no equivalence mode.

Invariants that live only in code, and must be preserved:

- A solver timeout is never ``"equivalent"``: it reports ``"inconclusive"``,
  distinct from a proven ``"counterexample"``.
- ``request.assume`` (issue #11739) is applied or refused, never dropped, and
  one no input satisfies is ``"inconclusive"``. The report echoes it, as it
  does ``request.three_valued``: see ``equiv_policy`` and ``equiv_assume``.
- A solver counterexample is replayed independently through ``iverilog``/
  ``vvp`` (or Verilator, per ``request.sim_backend``). If the replay does
  not reproduce the divergence (``confirmed_by_simulation: False``) the
  status is downgraded to ``"inconclusive"``; ``None`` (no simulator
  available) leaves the solver's verdict standing. With
  ``sim_backend="both"`` a disagreement between the two backends also
  downgrades to ``"inconclusive"``.
- Cut-point refinement only removes assumptions and never blacklists a
  top-level port, so a genuinely different design cannot be laundered into
  ``"equivalent"``. That depends on ``equiv_sequential._parse_module_ports``
  seeing every port. Its ``_PORT_DECL_RE`` matches signed and escaped ports
  (``\\q.x ;``). A header name without a readable declaration raises (#10963).
- ``request.fsm_encoding`` (issue #10176): see ``equiv_fsm_reset``.
- ``request.ignore_gold_x`` (#11742) is off unless asked for, and its report
  says so: see ``equiv_gold_x``.
- Stage 2 uses ``-set-init-zero`` to avoid false positives from an
  unconstrained initial register state, and a bounded search that finds
  nothing is ``"inconclusive"``, never ``"equivalent"``. A request that
  names a reset (``request.reset``, issue #11563) starts that search from
  the reset's state instead, never by forcing a register: see
  ``equiv_reset_start``.
- ``--resume`` adopts only a fully corroborated stage-1 record, after any
  requested early transition proof. A discarded record emits a
  ``resume_stage_record_discarded`` warning. An envelope is never partial.
- An unselected declared macro stops both engines before proof (#10887).
- Engines and replay tools write to a unique attempt directory (#11349).
  Concurrent runs serialize publication of the report paths and checkpoint
  under ``.klt/equiv/``, including runs under a delegated PEX lock.

Yosys execution lives in ``equiv_yosys`` and the combinational run in
``equiv_combinational``; report and verification helpers live in
``equiv_report``, with proof coverage in ``equiv_coverage`` and the rerun
comparison in ``equiv_rerun``. Names used by callers are re-exported here.
"""

from __future__ import annotations

import subprocess  # noqa: F401 -- tests patch ``equiv.subprocess.run``
from typing import Any

from . import equiv_sequential
from ._jsonnum import is_int, is_number
from ._paths import load_request_arg as _shared_load_request_arg
from ._paths import load_request_json, validate_request_shape
from ._yosys_error_messages import yosys_error_message  # noqa: F401 -- test hook
from .equiv_artifacts import artifact_workspace
from .equiv_aux import (
    ProofInputs,  # noqa: F401 -- re-exported: test hook
    _equiv_aux_hash,  # noqa: F401 -- re-exported: test hook
)
from .equiv_combinational import (
    _write_script,  # noqa: F401 -- re-exported for tests
    run_combinational,
)
from .equiv_elaboration import _validate_port_map
from .equiv_errors import EquivError
from .equiv_fsm_encoding import resolve_fsm_encoding
from .equiv_gold_x import resolve_ignore_gold_x
from .equiv_opaque import plan_opaque_cut
from .equiv_paths import validate_engine_paths
from .equiv_pdk import _resolve_request_sides
from .equiv_policy import resolve_policy
from .equiv_replay import (  # noqa: F401 -- sim-backend constants stay public here
    CANONICAL_SIM_BACKEND,
    DEFAULT_SIM_BACKEND,
    SUPPORTED_SIM_BACKENDS,
    check_replay_compile_timeout_s,
    confirm_counterexample,
    resolve_sim_backend,
)
from .equiv_report import (  # noqa: F401 -- re-exported: public + test/canonicalizer hooks
    SCHEMA_VERSION,
    _build_report,
    _build_resume_block,
    _equiv_input_hash,
    _resolve_side,
    check_equiv_report_with,
    rerun_equiv_report_with,
)
from .equiv_rerun import (  # noqa: F401 -- re-exported: the --rerun view (#11252)
    _EQUIV_RERUN_EXCLUDE_PATHS,
    RERUN_BOOKKEEPING_KEYS,
    _canonicalize_equiv_report_for_rerun_diff,
)
from .equiv_reset_start import resolve_reset
from .equiv_yosys import (  # noqa: F401 -- re-exported: test-accessed helpers
    _build_counterexample,
    _classify_sat_result,
    _decode_bin,
    _parse_signal_table,
    _resolve_yosys_binary,
    _run_yosys_subprocess,
    _sequential_error_message,
    _side_prep_lines,
    _write_yosys_log,
    _YosysRunResult,
)

#: ``"yosys"`` (combinational, Phase 0/1) and ``"yosys-sequential"``
#: (register-correspondence sequential, Phase 2) -- see this module's
#: docstring, "Engine" sections.
SUPPORTED_ENGINES = ("yosys", "yosys-sequential")

#: Default per-run wall-clock timeout, overridable via ``request.timeout_s``
#: or the CLI's ``--timeout-s``. Generous enough for a real corpus design's
#: proof, tight enough that an accidentally-hard SAT instance doesn't hang
#: a CI job indefinitely. Applied independently to *each* stage of the
#: ``"yosys-sequential"`` engine's run (see that engine's own docstring) --
#: up to 3x this budget plus applicable checks and cut planning.
DEFAULT_TIMEOUT_S = 60.0

#: Default ``equiv_induct -seq``/stage-2 ``sat -seq`` depth for the
#: ``"yosys-sequential"`` engine, overridable via ``request.induction_depth``
#: -- matches ``equiv_induct``'s own Yosys-internal default, so omitting the
#: field behaves identically to not passing ``-seq`` at all.
DEFAULT_INDUCTION_DEPTH = 4

_REQUIRED_REQUEST_FIELDS = ("gold", "gate")


def load_request(request_path: str) -> dict[str, Any]:
    """Read and minimally validate a ``klt equiv`` request JSON file.

    Raises :class:`EquivError` if the file is missing/unreadable, not valid
    JSON, or missing a required top-level field (``gold``, ``gate``). Does
    not require a ``schema`` field, matching ``klt lvs``/``klt sim``'s
    ``load_request`` (user-authored input, never emitted by this tool).
    """
    request = load_request_json(request_path, EquivError)
    return validate_request_shape(
        request,
        "request file",
        error_cls=EquivError,
        required_fields=_REQUIRED_REQUEST_FIELDS,
    )


def load_request_arg(value: str) -> tuple[dict[str, Any], str]:
    """Resolve the ``klt equiv`` CLI ``request`` argument into a request
    dict plus the directory relative paths inside it should resolve
    against.

    ``value`` is one of three forms, mirroring ``klt lvs``/``klt
    functional-verification`` (see ``docs/cli/equiv.md``): a path to an
    existing request JSON file, ``"-"`` to read the request from stdin, or
    an inline JSON object string. Raises :class:`EquivError` for any read/
    parse/shape failure.
    """
    return _shared_load_request_arg(
        value,
        error_cls=EquivError,
        required_fields=_REQUIRED_REQUEST_FIELDS,
        load_request_fn=load_request,
    )


def _check_engine(request_doc: dict[str, Any]) -> str:
    """``request.engine`` (default ``"yosys"``), or :class:`EquivError` for an
    unsupported value."""
    engine = request_doc.get("engine", "yosys")
    if engine not in SUPPORTED_ENGINES:
        raise EquivError(
            f"unsupported engine '{engine}' (supported: {', '.join(SUPPORTED_ENGINES)})"
        )
    return engine


def _effective_timeout_s(timeout_s: float | None, request_doc: dict[str, Any]) -> float:
    """The per-run timeout: the explicit ``timeout_s`` argument, else
    ``request.timeout_s``, else :data:`DEFAULT_TIMEOUT_S` -- always a positive
    number, or :class:`EquivError`."""
    effective_timeout_s = timeout_s
    if effective_timeout_s is None:
        effective_timeout_s = request_doc.get("timeout_s", DEFAULT_TIMEOUT_S)
    if not is_number(effective_timeout_s) or effective_timeout_s <= 0:
        raise EquivError("timeout_s must be a positive number")
    return effective_timeout_s


def run_equiv(
    request: str,
    *,
    timeout_s: float | None = None,
    sim_backend: str | None = None,
    resume: bool = False,
) -> dict[str, Any]:
    """Run the ``klt equiv`` equivalence check declared by ``request`` (a
    path, ``-`` for stdin, or an inline JSON object string -- see
    :func:`load_request_arg`), via ``request.engine`` (``"yosys"``,
    combinational, or ``"yosys-sequential"``, register-correspondence
    sequential -- see this module's own docstring "Engine" sections).

    ``timeout_s`` (the CLI's ``--timeout-s``) overrides the request's own
    ``timeout_s`` field when given; the request field is used when
    ``timeout_s`` is ``None``; :data:`DEFAULT_TIMEOUT_S` is used when
    neither is given.

    ``sim_backend`` (the CLI's ``--sim-backend``) overrides the request's
    own ``sim_backend`` field the same way, selecting which simulator
    replays a counterexample: ``"iverilog"`` (default/canonical),
    ``"verilator"`` (compiled fast path), or ``"both"`` (run both and
    require agreement) -- see this module's docstring, "Replay backend".

    ``resume`` (the CLI's ``--resume``, issue #2280) enables stage-scoped
    idempotent re-entry from committed stage artifacts under
    ``.klt/equiv/`` -- see this module's docstring, "Resumable runs". For
    the ``"yosys-sequential"`` engine, a fingerprint-matched, fully
    corroborated ``stage1.commit.json`` skips stage 1 entirely; every
    other case re-runs from stage 1. For the combinational engine the
    flag is accepted and without effect beyond the additive ``resume``
    envelope block (re-entry *is* the re-run), so an agent fleet can retry
    uniformly across engines. When given, the returned dict carries that
    block (``{"resumed_stage": 0 | 1, "record_path": ...}``); when
    ``False`` it is omitted, as ``klt sim``'s ``environment.resume`` block is.

    ``request.opaque_cut`` (issue #10869) is validated by
    :func:`~klayout_tools.equiv_opaque.plan_opaque_cut` before any proof is built.
    ``request.ignore_gold_x`` (#11742, ``"yosys"`` only) makes an ``x`` gold
    output bit a don't-care.

    Returns a dict matching the documented JSON schema (see
    ``docs/cli/equiv.md``). Request, engine and artifact errors raise
    :class:`EquivError`. A solver/process timeout returns
    ``status: "inconclusive"``.

    A run owns ``.klt/equiv/`` next to the request (or in the current
    directory for stdin/inline requests) while writing its proof artifacts.
    On contention it waits for the owner, then raises EquivError with the
    lock code and owner details if the wait expires.
    """
    request_doc, request_dir = load_request_arg(request)

    engine = _check_engine(request_doc)

    # Issue #2423: resolve *which* yosys binary to run before launching it
    # (`request.yosys_binary` > `$KLT_YOSYS_BINARY` > `yosys` on PATH),
    # rather than hardcoding the name `yosys` -- both engines (combinational
    # and "yosys-sequential") always invoke Yosys, so this is resolved once
    # up front. The resolved path is what gets spawned, what `yosys_version`
    # below re-derives its `engine_version` from, and what the returned
    # report's own `yosys_binary` field (alongside `engine_version`) records.
    yosys_binary = _resolve_yosys_binary(request_doc, request_dir)

    effective_sim_backend = resolve_sim_backend(sim_backend, request_doc)
    effective_timeout_s = _effective_timeout_s(timeout_s, request_doc)
    # #11624: refuse a malformed replay compile budget before any proof runs,
    # not only once a counterexample reaches the replay compile that reads it.
    check_replay_compile_timeout_s(request_doc)

    # Validation order determines which error a request with several problems
    # reports. Check both timeouts before resolving the sides (pdk first,
    # #10194), then check the port map, FSM encoding, reset, comparison
    # policies and engine paths in that order.
    gold, gate, pdk_liberty = _resolve_request_sides(
        request_doc, request_dir, _resolve_side
    )
    port_map = _validate_port_map(request_doc)
    fsm_encoding = resolve_fsm_encoding(request_doc, request_dir, engine)
    reset = resolve_reset(request_doc, engine)
    ignore_gold_x = resolve_ignore_gold_x(request_doc, engine)
    policy = resolve_policy(request_doc, engine)
    # Issue #10258: last of the request checks, before any engine script is
    # written -- a path Yosys could not open literally is a request error,
    # never a misread file or an injected script command.
    validate_engine_paths(request_dir, gold, gate)

    with artifact_workspace(request_dir, engine) as workspace:
        plan_elapsed, revision = plan_opaque_cut(
            request_doc,
            gold,
            gate,
            port_map,
            str(workspace.path),
            effective_timeout_s,
            yosys_binary,
        )
        resume_block = _build_resume_block(engine, str(workspace.root), resume)

        if engine == "yosys-sequential":
            induction_depth = request_doc.get(
                "induction_depth", DEFAULT_INDUCTION_DEPTH
            )
            if not is_int(induction_depth) or induction_depth < 1:
                raise EquivError("request.induction_depth must be a positive integer")
            report = equiv_sequential._run_sequential(
                gold=gold,
                gate=gate,
                port_map=port_map or {},
                workspace=workspace,
                planning_inputs=revision,
                effective_timeout_s=effective_timeout_s,
                induction_depth=induction_depth,
                engine=engine,
                sim_backend=effective_sim_backend,
                resume_block=resume_block,
                yosys_binary=yosys_binary,
                pdk_liberty=pdk_liberty,
                request_doc=request_doc,
                request_dir=request_dir,
                fsm_encoding=fsm_encoding,
                reset=reset,
            )
        else:
            report = run_combinational(
                engine=engine,
                gold=gold,
                gate=gate,
                port_map=port_map,
                output_dir=str(workspace.path),
                effective_timeout_s=effective_timeout_s,
                sim_backend=effective_sim_backend,
                resume_block=resume_block,
                yosys_binary=yosys_binary,
                pdk_liberty=pdk_liberty,
                request_doc=request_doc,
                request_dir=request_dir,
                ignore_gold_x=ignore_gold_x,
                policy=policy,
                run_yosys_fn=_run_yosys_subprocess,
                confirm_fn=confirm_counterexample,
            )
        report["elapsed_s"] = round(report["elapsed_s"] + plan_elapsed, 3)
        return workspace.report(report)


def check_equiv_report(report_path: str, request: str) -> dict[str, Any]:
    """``klt equiv <request> --check <report>`` (cheap mode, issues #2224 +
    #2280): verify a committed ``klt equiv --format json`` report still
    reproduces from ``request`` by re-hashing its sources and, for mapped
    proofs, checking its Yosys elaboration. Returns the shared ``--check``
    payload (``status``: ``"match"``, ``"drifted"`` or ``"unverifiable"``). A
    missing/unparseable report or a bad request raises :class:`EquivError`.

    The full contract lives on
    :func:`~klayout_tools.equiv_report.check_equiv_report_with`, which this
    wraps with this module's own :func:`load_request_arg`.
    """
    return check_equiv_report_with(report_path, request, load_request_arg)


def rerun_equiv_report(
    report_path: str,
    request: str,
    *,
    timeout_s: float | None = None,
    sim_backend: str | None = None,
) -> dict[str, Any]:
    """``klt equiv <request> --check <report> --rerun`` (full mode, issues
    #2224 + #2280): verify a committed report by re-running the proof the
    request declares (via this module's :func:`run_equiv`) and diffing the
    fresh report against the committed one. Pass the same ``--timeout-s``/
    ``--sim-backend`` the original run used. Raises :class:`EquivError` for a
    missing/unparseable report and propagates errors from :func:`run_equiv`.

    The full contract -- what is excluded from the diff and the cross-host
    limitation -- lives on
    :func:`~klayout_tools.equiv_report.rerun_equiv_report_with`.
    """
    return rerun_equiv_report_with(
        report_path, request, run_equiv, timeout_s=timeout_s, sim_backend=sim_backend
    )
