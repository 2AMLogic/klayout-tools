"""Counterexample replay and cross-check helpers of :mod:`klayout_tools.equiv`.

The replay backends (``iverilog``/``vvp``, ``verilator``) that re-simulate a
solver counterexample against both sides of a design, the cross-backend
agreement bookkeeping, and the replay-backend binary resolution. See
:mod:`klayout_tools.equiv`'s docstring, "Replay backend", for the contract.
Shared by the combinational path (``equiv.py``) and the ``"yosys-sequential"``
engine (``equiv_sequential.py``); split out of ``equiv.py`` (#4032) with
behaviour and JSON output unchanged. The generated Verilog itself -- the
combinational testbench and the identifier helper both testbenches share --
lives in :mod:`klayout_tools.equiv_replay_testbench` (#11562).
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from typing import Any

from ._paths import resolve_tool_binary as resolve_tool_binary
from .equiv_errors import EquivError as EquivError
from .equiv_gold_x import bits_differ
from .equiv_replay_async import level_async_replay_netlist
from .equiv_replay_backends import (  # noqa: F401  (re-exported)
    _IVERILOG_BINARY_ENV_VAR,
    _IVERILOG_BINARY_NAMES,
    _IVERILOG_COMPILE_TIMEOUT_S,
    _REPLAY_RUN_TIMEOUT_S,
    _SIM_BACKEND_VERSION_COMMANDS,
    _VERILATOR_COMPILE_TIMEOUT_S,
    _VVP_BINARY_ENV_VAR,
    _VVP_BINARY_NAMES,
    CANONICAL_SIM_BACKEND,
    CROSS_CHECK_SIM_BACKEND,
    DEFAULT_SIM_BACKEND,
    SIM_BACKEND_FOUR_STATE,
    SIM_BACKEND_LABEL,
    SIM_ENGINE_LABEL,
    SUPPORTED_SIM_BACKENDS,
    check_replay_compile_timeout_s,
    replay_backends,
    resolve_iverilog_binary,
    resolve_sim_backend,
    resolve_vvp_binary,
    run_replay_backend,
    sim_backend_version,
)
from .equiv_replay_testbench import build_testbench

_SIM_DISPLAY_RE = re.compile(r"^EQUIV_SIM (gold|gate) (\S+) ([01xz]+)$")


def _parse_replay_outputs(stdout: str) -> tuple[dict[str, str], dict[str, str]]:
    """Split a single-vector replay run's ``stdout`` into
    ``({gold outputs}, {gate outputs})`` raw ``{name: bit string}`` maps."""
    sim_gold: dict[str, str] = {}
    sim_gate: dict[str, str] = {}
    for line in stdout.splitlines():
        match = _SIM_DISPLAY_RE.match(line.strip())
        if not match:
            continue
        side, name, bits = match.groups()
        (sim_gold if side == "gold" else sim_gate)[name] = bits
    return sim_gold, sim_gate


def diverging_names(
    gold: dict[str, str],
    gate: dict[str, str],
    solver_gold: dict[str, dict[str, Any]] | None = None,
) -> list[str]:
    """Output names present on both sides whose replayed bits differ.

    ``solver_gold`` (the counterexample's ``gold_outputs``) selects the
    ``ignore_gold_x`` rule: a bit counts only where gold is ``x`` in neither
    the replay nor that model."""

    def _differs(name: str) -> bool:
        if solver_gold is None:
            return gold[name] != gate[name]
        entry = solver_gold.get(name)
        masks = () if entry is None else (entry["bin"],)
        return bits_differ(gold[name], gate[name], *masks)

    return sorted(name for name in gold if name in gate and _differs(name))


def explains_two_state(canonical: str | None, cross: str | None) -> bool:
    """Whether a 2-state backend's ``cross`` value differs from the 4-state
    canonical value ``canonical`` *only* where the canonical value is
    undefined (``x``/``z``).

    This is the single declared backend-specific difference between the two
    replay backends (see this module's docstring): Verilator reads ``0``
    where Icarus reads ``x``. Any other difference -- a differing *defined*
    bit, a differing width, a signal one backend did not report at all --
    is a real disagreement, never explained away.
    """
    if canonical is None or cross is None:
        return False
    if len(canonical) != len(cross):
        return False
    return all(
        canonical_bit == cross_bit or canonical_bit in "xzXZ"
        for canonical_bit, cross_bit in zip(canonical, cross, strict=True)
    )


def compare_replay_outputs(
    *,
    canonical: dict[str, dict[str, str]],
    cross: dict[str, dict[str, str]],
    cross_four_state: bool,
    cycle: int | None = None,
) -> list[dict[str, Any]]:
    """Per-signal differences between two backends' replayed outputs.

    ``canonical``/``cross`` are ``{"gold": {name: bits}, "gate": {...}}``.
    Each returned entry is ``{side, name, canonical, cross_check,
    explained_by}`` (plus ``cycle`` for a multi-cycle replay), where
    ``explained_by`` is ``"two_state_backend"`` for a difference the
    declared 2-state/4-state modelling gap accounts for and ``None`` for a
    genuine disagreement.
    """
    mismatches: list[dict[str, Any]] = []
    for side in ("gold", "gate"):
        canonical_side = canonical.get(side, {})
        cross_side = cross.get(side, {})
        for name in sorted(set(canonical_side) | set(cross_side)):
            canonical_bits = canonical_side.get(name)
            cross_bits = cross_side.get(name)
            if canonical_bits == cross_bits:
                continue
            explained = (
                "two_state_backend"
                if not cross_four_state
                and explains_two_state(canonical_bits, cross_bits)
                else None
            )
            entry: dict[str, Any] = {
                "side": side,
                "name": name,
                "canonical": canonical_bits,
                "cross_check": cross_bits,
                "explained_by": explained,
            }
            if cycle is not None:
                entry["cycle"] = cycle
            mismatches.append(entry)
    return mismatches


def cross_check_block(backend: str, *, sequential: bool) -> dict[str, Any]:
    """A ``simulation_cross_check`` block pre-filled for a cross-check that
    has not run (yet, or at all): every result field ``None``,
    ``agreement: "unavailable"``.

    A cross-check backend that could not be run is reported as absent, never
    fabricated and never silently replaced by the canonical backend's own
    numbers -- the caller fills the result fields in only when the run
    actually completed.
    """
    block: dict[str, Any] = {
        "engine": SIM_ENGINE_LABEL[backend],
        "engine_version": sim_backend_version(backend),
        "four_state": SIM_BACKEND_FOUR_STATE[backend],
        "confirmed_by_simulation": None,
        "agreement": "unavailable",
        "output_mismatches": [],
    }
    if sequential:
        block["cycles"] = None
        block["diverging_outputs"] = None
    else:
        block["gold_outputs"] = None
        block["gate_outputs"] = None
        block["diverging_outputs"] = None
    return block


def record_cross_check_agreement(
    *,
    counterexample: dict[str, Any],
    cross_check: dict[str, Any],
    canonical_backend: str,
    cross_backend: str,
    canonical_confirmed: bool,
    cross_confirmed: bool,
    mismatches: list[dict[str, Any]],
    diagnostics: list[dict[str, str]],
) -> None:
    """Apply this module's backend-agreement policy to a completed
    cross-check run, mutating ``counterexample`` and ``diagnostics``.

    Agreement requires **both** the same confirmation verdict and no
    unexplained replayed-output difference. On a disagreement the canonical
    verdict is *not* silently preferred: ``confirmed_by_simulation`` is
    reset to ``None`` and an error-severity ``sim_backend_disagreement``
    diagnostic is appended (the caller downgrades ``status`` to
    ``"inconclusive"``).
    """
    unexplained = [entry for entry in mismatches if entry["explained_by"] is None]
    verdicts_agree = cross_confirmed == canonical_confirmed
    agree = verdicts_agree and not unexplained

    cross_check["confirmed_by_simulation"] = cross_confirmed
    cross_check["agreement"] = "agree" if agree else "disagree"
    cross_check["output_mismatches"] = mismatches
    counterexample["simulation_cross_check"] = cross_check

    if not agree:
        reasons = []
        if not verdicts_agree:
            reasons.append(
                f"{canonical_backend} reported "
                f"confirmed_by_simulation={canonical_confirmed} but "
                f"{cross_backend} reported {cross_confirmed}"
            )
        if unexplained:
            differing = ", ".join(
                f"{entry['side']}.{entry['name']} "
                f"({canonical_backend}={entry['canonical']!r}, "
                f"{cross_backend}={entry['cross_check']!r})"
                for entry in unexplained[:5]
            )
            reasons.append(f"replayed outputs differ on {differing}")
        counterexample["confirmed_by_simulation"] = None
        diagnostics.append(
            {
                "severity": "error",
                "code": "sim_backend_disagreement",
                "message": "the two counterexample-replay backends "
                f"disagreed: {'; '.join(reasons)} -- neither verdict is "
                "adopted (a backend disagreement is never silently "
                "resolved in favour of one backend), so the replay "
                "evidence is not trustworthy and the proof is reported "
                "inconclusive",
            }
        )
    elif mismatches:
        differing = ", ".join(
            f"{entry['side']}.{entry['name']}" for entry in mismatches[:5]
        )
        diagnostics.append(
            {
                "severity": "info",
                "code": "sim_backend_output_difference",
                "message": f"{cross_backend}'s replay agreed with "
                f"{canonical_backend}'s verdict; the replayed bits differ "
                f"on {differing}, entirely where the 4-state "
                f"{canonical_backend} run reported x/z and the 2-state "
                f"{cross_backend} run reported a defined value "
                "(explained_by: two_state_backend)",
            }
        )


def replay_backends_disagreed(counterexample: dict[str, Any]) -> bool:
    """Whether a ``sim_backend: "both"`` run's two replay backends
    disagreed -- the caller's signal to downgrade ``status``."""
    cross_check = counterexample.get("simulation_cross_check")
    return bool(cross_check is not None and cross_check.get("agreement") == "disagree")


def replay_evidence_is_untrustworthy(counterexample: dict[str, Any]) -> bool:
    """Whether the replay evidence for ``counterexample`` forbids reporting
    ``status: "counterexample"``: either the replay ran and did *not*
    reproduce the divergence, or the two replay backends disagreed.

    ``confirmed_by_simulation is None`` *because the replay could not be
    attempted at all* is deliberately not included -- that case has no
    evidence either way, so the solver's own verdict stands (a disagreement
    also sets the field to ``None``, and is caught by the second clause)."""
    return counterexample[
        "confirmed_by_simulation"
    ] is False or replay_backends_disagreed(counterexample)


def _run_cross_check_replay(
    *,
    counterexample: dict[str, Any],
    canonical_backend: str,
    cross_backend: str,
    sequential: bool,
    by_time: dict[Any, dict[str, Any]],
    confirmed: bool,
    run: Callable[[str], tuple[str | None, str | None, dict[str, str | None]]],
    confirms: Callable[[dict[str, Any]], bool],
    parse_outputs: Callable[[str], tuple[dict[str, Any], dict[Any, dict[str, Any]]]],
    diagnostics: list[dict[str, str]],
) -> None:
    """The ``sim_backend: "both"`` cross-check half of
    :func:`run_counterexample_confirmation`: replay through ``cross_backend``,
    compare against the canonical replay's ``by_time`` outputs, and record the
    agreement (or a warning when the cross-check backend could not run)."""
    cross_stdout, cross_failure, _cross_binaries = run(cross_backend)
    if cross_stdout is None:
        counterexample["simulation_cross_check"] = cross_check_block(
            cross_backend, sequential=sequential
        )
        diagnostics.append(
            {
                "severity": "warning",
                "code": "sim_backend_cross_check_unavailable",
                "message": f"{cross_failure} -- the canonical {canonical_backend} "
                "replay above stands unchanged",
            }
        )
        return
    cross_fields, cross_by_time = parse_outputs(cross_stdout)
    cross_check = cross_check_block(cross_backend, sequential=sequential)
    cross_check.update(cross_fields)
    mismatches: list[dict[str, Any]] = []
    for time_value in sorted(set(by_time) | set(cross_by_time)):
        mismatches.extend(
            compare_replay_outputs(
                canonical=by_time.get(time_value, {"gold": {}, "gate": {}}),
                cross=cross_by_time.get(time_value, {"gold": {}, "gate": {}}),
                cross_four_state=SIM_BACKEND_FOUR_STATE[cross_backend],
                cycle=time_value if sequential else None,
            )
        )
    record_cross_check_agreement(
        counterexample=counterexample,
        cross_check=cross_check,
        canonical_backend=canonical_backend,
        cross_backend=cross_backend,
        canonical_confirmed=confirmed,
        cross_confirmed=confirms(cross_fields),
        mismatches=mismatches,
        diagnostics=diagnostics,
    )


def _searched_divergence(trace: dict[str, Any], reset_cycles: int) -> set[str]:
    """Outputs that diverge after ``trace``'s leading ``reset_cycles`` cycles,
    which hold ``request.reset`` and which the search does not prove."""
    if not reset_cycles:
        return set(trace["diverging_outputs"])
    searched = (cycle for cycle in trace["cycles"] if cycle["time"] > reset_cycles)
    return {name for cycle in searched for name in cycle["diverging_outputs"]}


def run_counterexample_confirmation(
    *,
    counterexample: dict[str, Any],
    netlist_path: str,
    output_dir: str,
    diagnostics: list[dict[str, str]],
    tb_source: str,
    sequential: bool,
    parse_outputs: Callable[[str], tuple[dict[str, Any], dict[int, dict[str, Any]]]],
    sim_backend: str = DEFAULT_SIM_BACKEND,
    request_doc: dict[str, Any],
    request_dir: str,
) -> None:
    """Replay a counterexample and update it in place: ``confirmed_by_simulation``,
    ``simulation``, and (for ``both``) ``simulation_cross_check``. Degraded
    confirmation or backend disagreement appends warnings to ``diagnostics``.
    Pass ``request_doc`` and ``request_dir`` to the backend for binary resolution
    (#2423). ``parse_outputs(stdout)`` returns simulation fields and gold/gate
    outputs by time. ``sequential`` selects the stem, block shape, cycle key,
    verdict rule and wording for the two wrapper functions."""
    stem = "equiv_seq_tb" if sequential else "equiv_tb"
    reset_cycles = counterexample.get("reset_cycles", 0)
    tb_path = os.path.join(output_dir, f"{stem}.v")
    if sequential:  # asynchronous controls act as levels, as they do in the proof
        netlist_path = level_async_replay_netlist(netlist_path, output_dir)

    def _warn(code: str, message: str) -> None:
        diagnostics.append({"severity": "warning", "code": code, "message": message})

    def _run(backend: str) -> tuple[str | None, str | None, dict[str, str | None]]:
        return run_replay_backend(
            backend=backend,
            netlist_path=netlist_path,
            tb_path=tb_path,
            output_dir=output_dir,
            stem=stem,
            request_doc=request_doc,
            request_dir=request_dir,
        )

    def _confirms(fields: dict[str, Any]) -> bool:
        if not sequential:
            return bool(fields["diverging_outputs"])
        solver = _searched_divergence(counterexample, reset_cycles)
        return bool(solver & _searched_divergence(fields, reset_cycles))

    try:
        with open(tb_path, "w", encoding="utf-8") as handle:
            handle.write(tb_source)
    except OSError as e:
        _warn("simulation_unavailable", f"could not write confirmation testbench: {e}")
        return
    canonical_backend, cross_backend = replay_backends(sim_backend)
    stdout, failure, canonical_binaries = _run(canonical_backend)
    if stdout is None:
        _warn("simulation_unavailable", failure or "counterexample replay did not run")
        return
    fields, by_time = parse_outputs(stdout)
    counterexample["simulation"] = {
        "engine": SIM_ENGINE_LABEL[canonical_backend],
        "engine_version": sim_backend_version(
            canonical_backend, canonical_binaries.get("iverilog_binary")
        ),
        "four_state": SIM_BACKEND_FOUR_STATE[canonical_backend],
        **fields,
        # #2423: record the resolved absolute iverilog/vvp paths actually invoked,
        # so a saved report identifies the build, including request overrides.
        # Verilator has no override and returns {} (both keys absent).
        **canonical_binaries,
    }
    confirmed = _confirms(fields)
    counterexample["confirmed_by_simulation"] = confirmed
    if not confirmed:
        scope, reach = (" trace", " on any replayed cycle") if sequential else ("", "")
        reach += " after the reset" if reset_cycles else ""
        _warn(
            "counterexample_not_reproduced",
            f"re-running the solver's counterexample{scope} through the flattened "
            f"netlists via {SIM_BACKEND_LABEL[canonical_backend]} did not "
            f"reproduce a diverging output{reach} -- treat this counterexample "
            "with suspicion",
        )
    if cross_backend is None:
        return
    _run_cross_check_replay(
        counterexample=counterexample,
        canonical_backend=canonical_backend,
        cross_backend=cross_backend,
        sequential=sequential,
        by_time=by_time,
        confirmed=confirmed,
        run=_run,
        confirms=_confirms,
        parse_outputs=parse_outputs,
        diagnostics=diagnostics,
    )


def confirm_counterexample(
    *,
    counterexample: dict[str, Any],
    netlist_path: str,
    output_dir: str,
    diagnostics: list[dict[str, str]],
    sim_backend: str = DEFAULT_SIM_BACKEND,
    request_doc: dict[str, Any],
    request_dir: str,
    ignore_gold_x: bool = False,
) -> None:
    """Independently confirm ``counterexample`` by actually running it
    through the flattened netlists: the combinational single-vector mode
    of :func:`run_counterexample_confirmation` (shared contract there).

    A confirming replay also widens ``diverging_outputs`` (issue #11255):
    the solver's table prints an ``x`` output as ``0``, so an
    ``x``-against-a-value difference can leave that list empty or short
    while the 4-state replay shows the port diverging. The list becomes
    the sorted union with the replay's own; ``gold_outputs`` /
    ``gate_outputs`` stay the solver's model.

    Under ``ignore_gold_x`` (#11742) a replayed bit counts only where neither
    the replay nor the solver's model holds gold ``x``. The solver's half
    covers what a replay cannot show as ``x``: every bit under a two-state
    backend, and an undriven gold bit, which Icarus reads as ``z``."""

    solver_gold = counterexample["gold_outputs"]

    def _summary(stdout):
        gold, gate = _parse_replay_outputs(stdout)
        fields = {"gold_outputs": gold, "gate_outputs": gate}
        fields["diverging_outputs"] = diverging_names(
            gold, gate, solver_gold if ignore_gold_x else None
        )
        return fields, {0: {"gold": gold, "gate": gate}}

    run_counterexample_confirmation(
        counterexample=counterexample,
        netlist_path=netlist_path,
        output_dir=output_dir,
        diagnostics=diagnostics,
        tb_source=build_testbench(counterexample),
        sequential=False,
        parse_outputs=_summary,
        sim_backend=sim_backend,
        request_doc=request_doc,
        request_dir=request_dir,
    )
    if counterexample["confirmed_by_simulation"]:
        counterexample["diverging_outputs"] = sorted(
            set(counterexample["diverging_outputs"])
            | set(counterexample["simulation"]["diverging_outputs"])
        )
