"""Validate arithmetic synthesis requests and select the measured adder architecture.

The engine stages live in :mod:`klayout_tools.synthesize_arithmetic_stages`.
The synthesis entry point also uses the candidate measurement helper to
report the final mapping with the same fields as each trial.
"""

from __future__ import annotations

import os
from typing import Any

from ._jsonnum import is_int
from .arith_gen import ARCHITECTURES as ADDER_ARCHITECTURES
from .arith_gen import ArithGenError, normalize_architecture
from .synthesize_arithmetic_stages import (
    _candidate_measurement as _candidate_measurement,
)
from .synthesize_arithmetic_stages import (
    _EngineOptions,
    _measure_candidate,
    _prepare_adder_candidate,
    _probe_add_widths,
)
from .synthesize_arithmetic_stages import (
    _parse_yosys_param_int as _parse_yosys_param_int,
)


def _resolve_arithmetic(request: dict[str, Any]) -> dict[str, Any] | None:
    """Validate and normalise ``request.arithmetic`` (issue #1722).

    Returns ``None`` when the field is absent -- the unchanged, pre-#1722
    behaviour for every existing request document. Otherwise returns
    ``{"adders", "min_width", "candidates", "verify_adders"}`` with defaults
    filled in. Raises :class:`SynthesizeError` naming the offending field for
    anything malformed; an unknown architecture name is an error, never a
    silent fallback to Yosys's own expansion.
    """
    from .synthesize import (
        _ADDER_MODES,
        DEFAULT_ADDER_MIN_WIDTH,
        SynthesizeError,
    )

    arithmetic = request.get("arithmetic")
    if arithmetic is None:
        return None
    if not isinstance(arithmetic, dict):
        raise SynthesizeError("request.arithmetic must be a JSON object")

    adders = arithmetic.get("adders")
    if adders is None:
        raise SynthesizeError(
            "request.arithmetic.adders is required when request.arithmetic "
            f"is given (one of: {', '.join(_ADDER_MODES + ADDER_ARCHITECTURES)})"
        )
    if not isinstance(adders, str) or not adders:
        raise SynthesizeError("request.arithmetic.adders must be a non-empty string")
    if adders not in _ADDER_MODES:
        try:
            adders = normalize_architecture(adders)
        except ArithGenError as exc:
            raise SynthesizeError(f"request.arithmetic.adders: {exc}") from exc

    min_width = arithmetic.get("min_width", DEFAULT_ADDER_MIN_WIDTH)
    if not is_int(min_width) or min_width < 2:
        raise SynthesizeError(
            "request.arithmetic.min_width must be an integer >= 2 "
            f"(default {DEFAULT_ADDER_MIN_WIDTH})"
        )

    resolved_candidates = _resolve_arithmetic_candidates(
        arithmetic.get("candidates"), adders
    )

    verify_adders = arithmetic.get("verify_adders", True)
    if not isinstance(verify_adders, bool):
        raise SynthesizeError("request.arithmetic.verify_adders must be a boolean")

    return {
        "adders": adders,
        "min_width": min_width,
        "candidates": resolved_candidates,
        "verify_adders": verify_adders,
    }


def _resolve_arithmetic_candidates(candidates: Any, adders: str) -> list[str]:
    from .synthesize import SynthesizeError

    if candidates is None:
        return list(ADDER_ARCHITECTURES)
    if not isinstance(candidates, list) or not candidates:
        raise SynthesizeError(
            "request.arithmetic.candidates must be a non-empty array of "
            "architecture names"
        )
    resolved_candidates = []
    for entry in candidates:
        try:
            name = normalize_architecture(entry)
        except ArithGenError as exc:
            raise SynthesizeError(f"request.arithmetic.candidates: {exc}") from exc
        if name not in resolved_candidates:
            resolved_candidates.append(name)
    if adders != "auto":
        raise SynthesizeError(
            "request.arithmetic.candidates only applies to "
            'arithmetic.adders: "auto" -- an explicit architecture is '
            "already the only candidate"
        )
    return resolved_candidates


def _run_arithmetic_selection(
    *,
    config: dict[str, Any],
    output_dir: str,
    resolved_sources: list[str],
    hdl_toplevel: str,
    engine_options: _EngineOptions,
    equiv_timeout_s: float | None,
    repo_root: str | None = None,
    parameters: dict[str, int | str] | None = None,
    defines: dict[str, str | None] | None = None,
    macro_inputs: tuple[dict[str, str], ...] = (),
) -> tuple[dict[str, Any], tuple[str, ...], str | None]:
    """Resolve ``request.arithmetic`` into a concrete adder substitution.

    Three stages, all of which can end in "substitute nothing" without
    failing the run:

    1. **Probe.** One extra Yosys pass (:func:`_probe_add_widths`) dumps the
       elaborated design as JSON and reads the ``Y_WIDTH`` of every ``$add``
       cell. Nothing at or above ``min_width`` means there is no wide adder
       to lever on -- reported as ``status: "no-wide-adders"``, with the
       run continuing exactly as it would have without the field.
    2. **Generate + prove.** Each candidate architecture is generated at
       every probed width and (unless ``verify_adders`` is ``false``) proven
       equivalent to a behavioural ``a + b + cin`` of the same width via
       ``klt equiv``. A candidate with an unproven adder is **disqualified**,
       never silently kept -- the issue's own equivalence gate.
    3. **Measure + select.** In ``"auto"`` mode each surviving candidate,
       plus Yosys's own default expansion, gets a full trial synthesis in its
       own artifacts directory, and the winner is the smallest one meeting
       ``constraints.clock_period_ns`` (see
       :func:`_select_arithmetic_candidate` for the complete rule, including
       what happens when none does). With an explicit architecture there is
       nothing to select, so no trials are run at all -- the one requested
       architecture is substituted directly and measured by the real run.

    ``macro_inputs`` (issue #11766) is the run's declared hard macros, read
    by the probe and by every trial script exactly as the final mapping
    script reads them; without it, ``arithmetic`` and ``macros`` could not be
    combined, because each of those passes re-elaborates the sources on its
    own and ``hierarchy -check`` would reject the macro instance.

    Returns ``(report, adder_sources, techmap_path)``: the response's
    ``arithmetic`` field, the generated Verilog files the real synthesis
    script must ``read_verilog``, and the ``techmap -map`` rule file it must
    apply (both empty/``None`` when nothing is substituted).
    """
    from .synthesize import DEFAULT_ADDER_LABEL, SynthesizeError

    mode = config["adders"]
    arith_dir = os.path.join(output_dir, "arith")
    report: dict[str, Any] = {
        "mode": "auto" if mode == "auto" else "explicit",
        "requested": mode,
        "min_width": config["min_width"],
        "status": "ok",
        "reason": None,
        "adder_widths": [],
        "target_period_ns": engine_options.target_period_ns,
        "selected_architecture": DEFAULT_ADDER_LABEL,
        "candidates": [],
        "selected_measured": None,
    }

    if mode == DEFAULT_ADDER_LABEL:
        report["status"] = "not-requested"
        report["reason"] = (
            'arithmetic.adders: "default" leaves Yosys\'s own $add expansion '
            "in place -- nothing was substituted or measured"
        )
        return report, (), None

    widths = _probe_add_widths(
        resolved_sources=resolved_sources,
        hdl_toplevel=hdl_toplevel,
        output_dir=arith_dir,
        min_width=config["min_width"],
        parameters=parameters,
        defines=defines,
        macro_inputs=macro_inputs,
        liberty_path=engine_options.liberty_path,
    )
    report["adder_widths"] = widths
    if not widths:
        report["status"] = "no-wide-adders"
        report["reason"] = (
            f"no $add cell of width >= {config['min_width']} survives "
            f"elaboration of '{hdl_toplevel}' -- nothing was substituted"
        )
        return report, (), None

    architectures = list(config["candidates"]) if mode == "auto" else [mode]
    prepared: dict[str, dict[str, Any]] = {}
    for architecture in architectures:
        prepared[architecture] = _prepare_adder_candidate(
            architecture=architecture,
            widths=widths,
            arith_dir=arith_dir,
            verify_adders=config["verify_adders"],
            equiv_timeout_s=equiv_timeout_s,
        )

    if mode != "auto":
        entry = prepared[mode]
        if entry["disqualified_reason"] is not None:
            raise SynthesizeError(
                f"arithmetic.adders: '{mode}' could not be substituted: "
                f"{entry['disqualified_reason']}"
            )
        report["selected_architecture"] = mode
        report["candidates"] = [
            {
                "architecture": mode,
                "prefix_cells": entry["prefix_cells"],
                "logic_levels": entry["logic_levels"],
                "max_fanout": entry["max_fanout"],
                "adder_equivalence": entry["adder_equivalence"],
                "disqualified_reason": None,
                "measured": None,
            }
        ]
        return report, tuple(entry["sources"]), entry["techmap_path"]

    rows: list[dict[str, Any]] = []
    default_row: dict[str, Any] = {
        "architecture": DEFAULT_ADDER_LABEL,
        "prefix_cells": None,
        "logic_levels": None,
        "max_fanout": None,
        "adder_equivalence": [],
        "disqualified_reason": None,
        "measured": _measure_candidate(
            label=DEFAULT_ADDER_LABEL,
            trial_dir=os.path.join(arith_dir, DEFAULT_ADDER_LABEL),
            resolved_sources=resolved_sources,
            hdl_toplevel=hdl_toplevel,
            engine_options=engine_options,
            adder_sources=(),
            adder_techmap_path=None,
            repo_root=repo_root,
            parameters=parameters,
            defines=defines,
            macro_inputs=macro_inputs,
        ),
    }
    rows.append(default_row)

    for architecture in architectures:
        entry = prepared[architecture]
        row: dict[str, Any] = {
            "architecture": architecture,
            "prefix_cells": entry["prefix_cells"],
            "logic_levels": entry["logic_levels"],
            "max_fanout": entry["max_fanout"],
            "adder_equivalence": entry["adder_equivalence"],
            "disqualified_reason": entry["disqualified_reason"],
            "measured": None,
        }
        if entry["disqualified_reason"] is None:
            row["measured"] = _measure_candidate(
                label=architecture,
                trial_dir=os.path.join(arith_dir, architecture),
                resolved_sources=resolved_sources,
                hdl_toplevel=hdl_toplevel,
                engine_options=engine_options,
                adder_sources=tuple(entry["sources"]),
                adder_techmap_path=entry["techmap_path"],
                repo_root=repo_root,
                parameters=parameters,
                defines=defines,
                macro_inputs=macro_inputs,
            )
        rows.append(row)

    report["candidates"] = rows
    winner, reason = _select_arithmetic_candidate(rows, engine_options.target_period_ns)
    report["reason"] = reason
    if winner is None:
        report["status"] = "no-candidate"
        report["selected_architecture"] = DEFAULT_ADDER_LABEL
        return report, (), None

    report["selected_architecture"] = winner["architecture"]
    if winner["architecture"] == DEFAULT_ADDER_LABEL:
        return report, (), None
    entry = prepared[winner["architecture"]]
    return report, tuple(entry["sources"]), entry["techmap_path"]


def _select_arithmetic_candidate(
    rows: list[dict[str, Any]], target_period_ns: float | None
) -> tuple[dict[str, Any] | None, str | None]:
    """Pick the winning candidate row, and explain the pick when it is not
    the straightforward one.

    The rule, in order:

    1. Candidates that **met** ``constraints.clock_period_ns`` -> the one
       with the smallest ``area_um2`` (the issue's "keeps the one meeting
       ``clock_period_ns`` at least area"), ties broken on delay then on the
       candidate order in :data:`ADDER_ARCHITECTURES`.
    2. No target given -> the fastest candidate, ties broken on area. A
       caller who stated no period asked for the best structure available,
       not for "whatever the default did".
    3. A target given but **nothing met it** -> the fastest candidate, with a
       ``reason`` naming the target and the best delay achieved. This is the
       acceptance criterion's "or the JSON says why none did": the run still
       returns a netlist and the caller can see exactly how far short every
       architecture fell.
    4. No candidate produced a delay number at all (no ``sta`` extension and
       no ABC ``stime`` line) -> the smallest area, with a ``reason`` saying
       the selection was made without timing data.

    Returns ``(None, reason)`` only when every candidate was disqualified by
    the equivalence gate or failed to synthesize.
    """
    eligible = [
        row
        for row in rows
        if row["disqualified_reason"] is None and row["measured"] is not None
    ]
    if not eligible:
        return None, (
            "every arithmetic candidate was disqualified -- see each "
            "candidate's disqualified_reason"
        )

    def _area(row: dict[str, Any]) -> float:
        area = row["measured"]["area_um2"]
        return float("inf") if area is None else area

    def _delay(row: dict[str, Any]) -> float | None:
        return row["measured"]["delay_ns"]

    timed = [(row, delay) for row in eligible if (delay := _delay(row)) is not None]

    if not timed:
        winner = min(eligible, key=_area)
        return winner, (
            "no candidate produced a delay measurement (neither the native "
            "sta stage nor ABC's stime report was available) -- selected the "
            "smallest area instead of the fastest structure"
        )

    if target_period_ns is not None:
        meeting = [(row, delay) for row, delay in timed if delay <= target_period_ns]
        if meeting:
            winner, _ = min(meeting, key=lambda item: (_area(item[0]), item[1]))
            return winner, None
        best, best_delay = min(timed, key=lambda item: (item[1], _area(item[0])))
        return best, (
            f"no candidate met constraints.clock_period_ns="
            f"{target_period_ns} ns; the fastest was "
            f"'{best['architecture']}' at {best_delay} ns -- selected it "
            "anyway as the closest available structure"
        )

    winner, _ = min(timed, key=lambda item: (item[1], _area(item[0])))
    return winner, None
