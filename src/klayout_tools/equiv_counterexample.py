"""Stage 2 of the ``"yosys-sequential"`` engine: the bounded counterexample
search and its independent simulation replay (#1313, #1349, #2223).

Runs only when stage 1 -- and, since #8185, the register-transition check
that follows it -- left the pair undecided. It rebuilds the pairing with
``equiv_make -make_assert`` and runs a bounded ``sat -seq <depth>
-set-init-zero`` search. After refinement, or when the first trace shows no
output difference (#12649), it compares output ports directly.
A replay through ``iverilog``/``vvp`` (or Verilator) that cannot reproduce
the divergence downgrades the trace to ``"inconclusive"``. A request
naming a reset (``request.reset``, issue
#11563) starts the search from that reset's state instead of the zero
one, through :mod:`klayout_tools.equiv_reset_start`. See
:mod:`klayout_tools.equiv_sequential` and
``docs/cli/equiv.md``, "yosys-sequential", for the rationale. Split out of
``equiv_sequential.py`` when that file reached its file-size ceiling
(#8185); behaviour and JSON output are unchanged. It no longer imports
``equiv_sequential`` (#8734): ``_run_sequential`` threads its own
``parse_module_ports`` and ``confirm_counterexample`` into :func:`run_stage2`
(as it does ``run_yosys``), so a patch of ``equiv_sequential.<name>`` (as the
tests do) is honored here too.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Collection
from typing import TYPE_CHECKING, Any

from ._yosys_error_messages import yosys_error_message
from .equiv_elaboration import paired_design_lines
from .equiv_errors import EquivError
from .equiv_fsm_encoding import _equiv_make_options, yosys_signal_name
from .equiv_paths import engine_run_kwargs
from .equiv_replay import replay_evidence_is_untrustworthy
from .equiv_reset_start import (
    RESET_CYCLES,
    check_reset_port,
    reset_start_options,
    with_reset_cycles,
)
from .equiv_seq_ports import _clock_inputs, _parse_module_port_decls
from .equiv_seq_trace import (
    _build_sequential_counterexample,
    _confirm_sequential_counterexample,
    _parse_module_ports,
    _parse_multicycle_signal_table,
)
from .equiv_yosys import (
    _classify_sat_result,
    _write_yosys_log,
    _YosysRunResult,
)

if TYPE_CHECKING:
    from .equiv_seq_stage1 import _SequentialReportContext
    from .equiv_transition import TransitionOutcome


def _unanchored_trace(reset: dict[str, Any] | None) -> dict[str, str]:
    """Why a map-based run reports a stage-2 trace as ``"inconclusive"``:
    the start the trace was found from -- the all-registers-zero one, or
    the state ``request.reset`` produces (issue #11563) -- is not one the
    re-encoded registers are proven to correspond on."""
    start = (
        "the state request.reset produces"
        if reset is not None
        else "an all-registers-zero start"
    )
    return {
        "severity": "warning",
        "code": "fsm_counterexample_start_unverified",
        "message": (
            f"the bounded search found a violating trace from {start}, "
            "which is not a corresponding start for a pair with an FSM "
            "encoding map, so it does not show that the two designs differ "
            "-- treating as inconclusive rather than 'counterexample'"
        ),
    }


def _write_sequential_stage2_script(
    *,
    script_path: str,
    gold: dict[str, Any],
    gate: dict[str, Any],
    port_map: dict[str, str],
    ports: dict[str, str],
    bmc_depth: int,
    sat_timeout_s: int,
    outputs_only: bool = False,
    encfile: str | None = None,
    elaborated_path: str | None = None,
    reset: dict[str, Any] | None = None,
    clock_names: Collection[str] = frozenset(),
) -> None:
    """Generate stage 2's ``.ys`` script: a genuinely bounded (not
    inductive) ``sat -seq <bmc_depth> -set-init-zero`` search
    for an actual violating trace, over the same gold/gate pairing rebuilt
    with ``equiv_make -make_assert`` -- see this module's docstring "Engine:
    yosys-sequential" section for why this stage exists and why
    ``-set-init-zero`` is required.

    ``-show <name>_gold -show <name>_gate`` is passed explicitly for every
    port in ``ports`` (rather than the broader ``-show-public``) so a
    genuine counterexample's dump is limited to the design's own actual
    interface -- :func:`_parse_module_ports` discovers ``ports`` from the
    plain netlist stage 1 already wrote.

    ``outputs_only`` searches only for a difference on ports visible to
    replay. An internal wire alone cannot witness one. :func:`run_stage2`
    sets it after stage 1 has refined the pairing, and to search again after
    a trace that :func:`_only_internal_difference` rejects.

    ``encfile`` (issue #10176) rebuilds the pairing with the same FSM
    encoding map stage 1 used, so the two stages speak of the same
    correspondence. The start stays the all-zero anchor: a re-encoded
    register that resets to another code simply does not correspond there,
    so :func:`run_stage2` never reports a map-based pair's trace as
    ``"counterexample"``.

    ``reset`` (issue #11563), the request's ``{"input", "active_level"}``,
    starts the search from the state that reset produces instead: the
    options :func:`klayout_tools.equiv_reset_start.reset_start_options`
    builds over ``clock_names``, the input ports that clock a register. The
    caller adds ``RESET_CYCLES`` steps to ``bmc_depth`` for them."""
    lines = paired_design_lines(gold, gate, port_map, elaborated_path)
    options = _equiv_make_options(encfile=encfile)
    lines.append(f"equiv_make -make_assert{options} gold gate equiv2")
    lines.append("hierarchy -top equiv2")
    show = []
    outputs = []
    for port, direction in sorted(ports.items()):
        name = yosys_signal_name(f"\\{port}")
        show.append(f"-show {name}_gold -show {name}_gate")
        if direction != "input":
            outputs.append(f"-prove {name}_gold {name}_gate")
    proof = "-prove-asserts"
    if outputs_only:
        # equiv_make provides the two designs with shared inputs. Drop its
        # name-based assertions before lowering and compare only ports that
        # replay observes. A design without outputs cannot witness divergence.
        lines.append("chformal -assert -remove")
        proof = " ".join(outputs) or "-prove 0 0"
    lines.append("clk2fflogic")
    show_args = " ".join(show)
    start = f"{reset_start_options(reset, clock_names)} " if reset is not None else ""
    lines.append(
        f"sat -seq {bmc_depth} -set-init-zero {start}{proof} -show-ports "
        f"{show_args} -timeout {sat_timeout_s} equiv2"
    )

    try:
        with open(script_path, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
    except OSError as exc:
        raise EquivError(
            f"could not write equiv script '{script_path}': {exc}"
        ) from exc


def _only_internal_difference(
    stage2: _YosysRunResult, ports: dict[str, str], skipped_cycles: int
) -> bool:
    """Whether the search stopped at a trace on which every output agrees.

    Only an internal wire pair then differs, such as an unread bit one side
    ties off. Replay cannot confirm that, while another trace within the same
    bound may show an output difference (issue #12649). The first
    ``skipped_cycles`` cycles hold the request's reset and are not searched,
    so a difference there is not what the solver found."""
    if stage2.timed_out or stage2.returncode != 0:
        return False
    if _classify_sat_result(stage2.stdout)[0] != "counterexample":
        return False
    trace = _build_sequential_counterexample(
        _parse_multicycle_signal_table(stage2.stdout), ports
    )
    searched = [cycle for cycle in trace["cycles"] if cycle["time"] > skipped_cycles]
    return bool(searched) and not any(cycle["diverging_outputs"] for cycle in searched)


def run_stage2(
    *,
    report_ctx: _SequentialReportContext,
    gold: dict[str, Any],
    gate: dict[str, Any],
    port_map: dict[str, str],
    output_dir: str,
    effective_timeout_s: float,
    induction_depth: int,
    int_timeout: int,
    yosys_binary: str,
    sim_backend: str,
    request_doc: dict[str, Any],
    request_dir: str,
    netlist_path: str,
    refinement_diagnostics: list[dict[str, str]],
    active_blacklist_path: str | None,
    transition: TransitionOutcome | None,
    total_elapsed_s: float,
    run_yosys: Callable[..., Any],
    parse_module_ports: Callable[[str, str], dict[str, str]] = _parse_module_ports,
    confirm_counterexample: Callable[..., None] = _confirm_sequential_counterexample,
    encfile: str | None = None,
    reset: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The stage-2 driver, called by :func:`equiv_sequential._run_sequential`
    once the pair is still undecided: the final ``report_ctx`` envelope. Every
    argument is the caller's own local of the same name; ``run_yosys`` is the
    caller's resolved launcher so a patched ``_run_yosys_subprocess`` is
    honored here too; ``parse_module_ports`` and ``confirm_counterexample``
    are likewise the caller's resolved helpers. ``encfile`` (issue #10176)
    is the FSM encoding snapshot stage 1 used to build the pairing.
    ``reset`` (issue #11563) is the request's ``request.reset``, which
    starts the search from the state that reset produces -- see
    :mod:`klayout_tools.equiv_reset_start`; its port is checked against the
    flattened netlist here too, so a direct caller is guarded as well."""

    ports = parse_module_ports(netlist_path, "gold")
    clock_names: Collection[str] = frozenset()
    if reset is not None:
        check_reset_port(_parse_module_port_decls(netlist_path, "gold"), reset)
        clock_names = _clock_inputs(netlist_path)

    script2_path = os.path.join(output_dir, "equiv_seq_stage2.ys")
    log2_path = os.path.join(output_dir, "equiv_seq_stage2.log")

    skipped_cycles = RESET_CYCLES if reset is not None else 0

    def search(timeout_s: float, *, outputs_only: bool) -> _YosysRunResult:
        _write_sequential_stage2_script(
            script_path=script2_path,
            gold=gold,
            gate=gate,
            port_map=port_map,
            ports=ports,
            bmc_depth=induction_depth + skipped_cycles,
            sat_timeout_s=min(int_timeout, max(1, round(timeout_s))),
            outputs_only=outputs_only,
            encfile=encfile,
            elaborated_path=report_ctx.elaborated_path,
            reset=reset,
            clock_names=clock_names,
        )
        result = run_yosys(
            script2_path, timeout_s, yosys_binary, **engine_run_kwargs(encfile)
        )
        _write_yosys_log(log2_path, result)
        return result

    outputs_only = active_blacklist_path is not None
    stage2 = search(effective_timeout_s, outputs_only=outputs_only)
    total_elapsed_s = round(total_elapsed_s + stage2.elapsed_s, 3)

    # Search again, in what is left of this stage's budget, when the trace
    # witnesses no output difference. No trace can change the verdict of a
    # map-based pair (see the end of this function), so its first one stands.
    remaining_s = effective_timeout_s - stage2.elapsed_s
    if (
        not outputs_only
        and encfile is None
        and remaining_s > 0
        and _only_internal_difference(stage2, ports, skipped_cycles)
    ):
        stage2 = search(remaining_s, outputs_only=True)
        total_elapsed_s = round(total_elapsed_s + stage2.elapsed_s, 3)

    if stage2.timed_out:
        return report_ctx.build(
            status="inconclusive",
            elapsed_s=total_elapsed_s,
            counterexample=None,
            diagnostics=refinement_diagnostics
            + [
                {
                    "severity": "error",
                    "code": "process_timeout",
                    "message": (
                        "yosys (stage 2: bounded counterexample search) did "
                        f"not complete within {effective_timeout_s}s "
                        "(process killed) -- proof is inconclusive, not "
                        "'equivalent'"
                    ),
                }
            ],
            stage2_script_path=script2_path,
            stage2_log_path=log2_path,
            stage1_blacklist_path=active_blacklist_path,
            transition=transition,
        )

    if stage2.returncode != 0:
        message = yosys_error_message(stage2.stdout, stage2.stderr, stage2.returncode)
        raise EquivError(message)

    status2, diagnostics2 = _classify_sat_result(stage2.stdout)

    if status2 != "counterexample":
        if status2 == "equivalent":
            # A bounded, all-zero-start search found no violation within
            # `induction_depth` cycles -- weaker than the general,
            # unbounded claim register-correspondence induction itself
            # could not prove (see module docstring). Never silently
            # upgraded to "equivalent".
            start = (
                "the state request.reset produces"
                if reset is not None
                else "an all-registers-zero start state"
            )
            diagnostics2 = diagnostics2 + [
                {
                    "severity": "warning",
                    "code": "unproven_by_induction",
                    "message": (
                        "register-correspondence induction (equiv_induct) "
                        f"could not prove full equivalence within "
                        f"{induction_depth} induction cycles, and a bounded "
                        f"confirmation search (from {start}) found no "
                        "counterexample either -- "
                        "treating as inconclusive rather than silently "
                        "upgrading to 'equivalent'"
                    ),
                }
            ]
        return report_ctx.build(
            status="inconclusive",
            elapsed_s=total_elapsed_s,
            counterexample=None,
            diagnostics=refinement_diagnostics + diagnostics2,
            stage2_script_path=script2_path,
            stage2_log_path=log2_path,
            stage1_blacklist_path=active_blacklist_path,
            transition=transition,
        )

    cycles = _parse_multicycle_signal_table(stage2.stdout)
    counterexample = _build_sequential_counterexample(cycles, ports)
    if reset is not None:
        counterexample = with_reset_cycles(counterexample)
    confirm_counterexample(
        counterexample=counterexample,
        ports=ports,
        netlist_path=netlist_path,
        output_dir=output_dir,
        diagnostics=diagnostics2,
        sim_backend=sim_backend,
        request_doc=request_doc,
        request_dir=request_dir,
    )

    # Mirrors the combinational engine's own downgrade (see `run_equiv`
    # above): a stage-2 counterexample whose own iverilog/vvp replay does
    # not reproduce a diverging output on any cycle is not a demonstrated
    # functional difference -- it is an unproven-`$equiv`-cell artifact of
    # `equiv_make`'s name-based wire matching (see this module's own
    # docstring and issue #1349). Reporting it as "counterexample" would be
    # unsound: "inconclusive" is the honest verdict. `confirmed_by_simulation
    # is None` (simulation could not be attempted at all) is left alone --
    # that case has no evidence either way, so the solver's own verdict
    # stands, exactly as the combinational path does.
    #
    # A `sim_backend: "both"` run whose two replay backends *disagreed*
    # (issue #2223) is downgraded the same way, for the same reason: the
    # replay evidence is not trustworthy, and neither backend's verdict is
    # silently preferred over the other's.
    status3 = (
        "inconclusive"
        if replay_evidence_is_untrustworthy(counterexample)
        else "counterexample"
    )
    # A map-based pair has no such verdict from here (issue #10176): the
    # all-zero start is not one the re-encoded registers correspond on, and
    # the assertion that failed may be an internal one. Neither the solver's
    # trace nor a replay from unreset registers shows that the outputs differ
    # from a corresponding start. The trace stays attached as evidence, and
    # every such trace says so, whatever its replay concluded.
    if encfile is not None:
        status3 = "inconclusive"
        diagnostics2.append(_unanchored_trace(reset))

    return report_ctx.build(
        status=status3,
        elapsed_s=total_elapsed_s,
        counterexample=counterexample,
        diagnostics=refinement_diagnostics + diagnostics2,
        stage2_script_path=script2_path,
        stage2_log_path=log2_path,
        stage1_blacklist_path=active_blacklist_path,
        transition=transition,
    )
