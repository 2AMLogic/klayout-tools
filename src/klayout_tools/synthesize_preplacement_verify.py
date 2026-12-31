"""Checks a pre-placement repair export must pass before it is published (#9773).

The repair stage (:mod:`synthesize_preplacement`) already proves the export
reloads without a max-capacitance or max-slew violator. These checks keep it
from passing while damaging the netlist: connectivity and scope (pure
comparison of the two flat netlists), functional equivalence (``klt equiv``),
deltas measured under identical STA inputs, and byte-identical repeat runs.
Any failure is a :class:`SynthesizeError`; nothing is published on one.

The one exception is opt-in (``structural_fallback``, #11118): a proof that
ends ``inconclusive`` -- a declared hard macro has no logic model -- may be
replaced by the connectivity and scope checks. A counterexample (confirmed by
simulation or not), a proof that could not run and a failed structural check
still fail.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from ._openroad_io import read_metrics
from ._tcl import tcl_literal
from ._verilog_params import yosys_filename
from ._yosys_script import yosys_path_token
from .equiv import EquivError, run_equiv
from .equiv_verdict import require_equivalence
from .openroad_verilog import restore_parameter_overrides
from .synthesize_abc_stages import SynthesizeError
from .synthesize_equiv_declarations import equiv_declarations
from .synthesize_preplacement_names import SEPARATOR, hierarchy_separator
from .synthesize_preplacement_netlist import (
    FlatNetlist,
    Library,
    check_repair,
    read_flat_netlist,
    violation_names,
)

#: ``run_session(stage, netlist, repair_commands=..., threads=...)``: one fresh
#: OpenROAD process on ``netlist`` with the request's Liberty, LEF and clocks.
RunSession = Callable[..., str | None]

_DETERMINISM_THREADS = (1, 2)

# Runs after the shared session prelude, so both netlists see the same
# Liberty, LEF and clocks. A slack or arrival OpenSTA reports as infinity is
# unconstrained: it is left out of the metrics, not recorded as a number.
_ANALYSIS = r"""
set_cmd_units -time ns -capacitance pF
utl::metric_float preplacement__area_um2 [expr {[rsz::design_area] * 1e12}]
foreach {key mode} {setup max hold min} {
    set slack [sta::worst_slack_cmd $mode]
    if {abs($slack) < 1e29} {
        utl::metric_float preplacement__${key}_slack_ns [expr {$slack * 1e9}]
    }
}
set worst ""
set sinks [open $sinks_path r]
while {[gets $sinks name] >= 0} {
    set pin [preplacement_find_pin $name]
    if {$pin eq "NULL"} { error "cannot resolve sink pin: $name" }
    foreach property {arrival_max_rise arrival_max_fall} {
        set arrival [get_property $pin $property]
        if {![string is double -strict $arrival] || abs($arrival) >= 1e29} continue
        if {$worst eq "" || $arrival > $worst} { set worst $arrival }
    }
}
close $sinks
if {$worst ne ""} { utl::metric_float preplacement__worst_arrival_ns $worst }
"""


def session_files(directory: Path, stage: str) -> tuple[Path, Path, Path]:
    """The Tcl script, violator report and metrics file of one session."""
    script = directory / f"preplacement_{stage}.tcl"
    return script, script.with_suffix(".rpt"), script.with_suffix(".json")


def _analyse(run_session: RunSession, stage: str, netlist: Path, sinks: Path) -> dict:
    commands = [f"set sinks_path {tcl_literal(str(sinks))}", _ANALYSIS]
    run_session(stage, netlist, repair_commands=commands)
    metrics = session_files(netlist.parent, stage)[2]
    return read_metrics(
        str(metrics), label=f"preplacement {stage}", error_cls=SynthesizeError
    )


def _pair(before: dict, after: dict, key: str, digits: int) -> dict[str, Any]:
    old, new = before.get(key), after.get(key)
    delta = None if old is None or new is None else round(new - old, digits)
    return {"before": old, "after": new, "delta": delta}


def _deltas(
    before: FlatNetlist,
    after: FlatNetlist,
    resizes: list[dict[str, str]],
    old: dict,
    new: dict,
) -> dict[str, Any]:
    was, now = Counter(before.cells.values()), Counter(after.cells.values())
    return {
        "instances": {
            "before": len(before.cells),
            "after": len(after.cells),
            "by_type": {
                cell: {"before": was[cell], "after": now[cell]}
                for cell in sorted(was.keys() | now.keys())
                if was[cell] != now[cell]
            },
        },
        "area_um2": _pair(old, new, "preplacement__area_um2", 3),
        "driver_resizes": resizes,
        "timing": {
            "worst_arrival_ns": _pair(old, new, "preplacement__worst_arrival_ns", 4),
            "setup_slack_ns": _pair(old, new, "preplacement__setup_slack_ns", 4),
            "hold_slack_ns": _pair(old, new, "preplacement__hold_slack_ns", 4),
        },
    }


def _prove_equivalent(
    original: Path,
    candidate: Path,
    *,
    top: str,
    liberty_path: str,
    macro_inputs: list[dict[str, str]],
    timeout_s: float | None,
    separator: str | None = None,
    structural_fallback: bool = False,
    opaque_resizes: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Prove the export equals the mapped netlist; both are gate-level.

    ``separator`` pairs the mapped netlist's hierarchy with the export's flat
    names (:mod:`synthesize_preplacement_names`).
    """
    # `klt equiv` keeps its artifacts under `<request dir>/.klt/equiv`, which
    # for the run directory would overwrite synthesis's own RTL equivalence.
    directory = candidate.parent / "preplacement_equiv"
    gold, gate = equiv_declarations(
        sources=(), liberty_path=liberty_path, macro_inputs=macro_inputs
    )
    request: dict[str, Any] = {"engine": "yosys-sequential"}
    for side, path, extra in (("gold", original, gold), ("gate", candidate, gate)):
        request[side] = {
            "sources": [str(path)],
            "top": top,
            "liberty": liberty_path,
            **extra,
        }
        if separator:
            request[side]["flatten_separator"] = separator
    request_path = directory / "request.json"
    try:
        directory.mkdir(exist_ok=True)
        request_path.write_text(json.dumps(request, indent=2), encoding="utf-8")
        report = run_equiv(str(request_path), timeout_s=timeout_s)
    except (OSError, EquivError) as exc:
        raise SynthesizeError(
            f"preplacement equivalence check could not be completed: {exc}"
        ) from exc
    if structural_fallback and report["status"] == "inconclusive":
        return _accepted_on_structure(report, opaque_resizes or [])
    return require_equivalence(
        report,
        error_cls=SynthesizeError,
        counterexample_prefix=(
            "the repaired netlist is NOT equivalent to the mapped netlist"
        ),
        no_verdict_prefix="equivalence check of the repaired netlist",
    )


def _accepted_on_structure(
    report: dict[str, Any], opaque_resizes: list[dict[str, str]]
) -> dict[str, Any]:
    """The ``equivalence`` record of an export published without a proof.

    ``status`` stays the proof's own ``inconclusive``; ``accepted_on`` names
    the checks the export rests on instead.
    """
    # `klt equiv` reports a difference its simulation replay did not reproduce
    # as `inconclusive` too. That is evidence against the export, not a proof
    # that ran out of reach.
    if report.get("counterexample"):
        artifacts = report["artifacts"]
        raise SynthesizeError(
            "equivalence check of the repaired netlist found a difference that "
            "simulation did not reproduce, which structural_fallback does not "
            "accept -- see "
            f"{artifacts.get('stage2_log_path') or artifacts.get('log_path')}"
        )
    # Only the proof could show that a different opaque master behaves alike.
    if opaque_resizes:
        swap = opaque_resizes[0]
        raise SynthesizeError(
            "structural_fallback cannot accept a changed master without a "
            f"Liberty output function: '{swap['instance']}' went from "
            f"{swap['from']} to {swap['to']}"
        )
    diagnostics = report.get("diagnostics") or []
    causes = [d for d in diagnostics if d.get("severity") != "info"]
    reason = "; ".join(d["message"] for d in causes or diagnostics)
    return {
        "status": report["status"],
        "accepted_on": ["connectivity", "scope"],
        "reason": reason or "no diagnostic detail",
        "engine": report["engine"],
        "engine_version": report["engine_version"],
        "timeout_s": report["timeout_s"],
        "elapsed_s": report["elapsed_s"],
        "artifacts": report["artifacts"],
    }


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _repeat_repairs(
    run_session: RunSession,
    repair_commands: Callable[[Path], list[str]],
    original: Path,
    candidate: Path,
    *,
    top: str,
    overrides: Mapping[str, tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Repeat the repair at fixed thread counts; every export must match.

    Each export gets the parameter ``overrides`` the candidate got, so the
    recorded digest is the published file's.
    """
    reference = _digest(candidate)
    for threads in _DETERMINISM_THREADS:
        export = candidate.parent / f"{top}_preplacement.threads{threads}.v"
        run_session(
            f"threads{threads}",
            original,
            repair_commands=repair_commands(export),
            threads=threads,
        )
        if export.is_file():
            restore_parameter_overrides(
                str(export), overrides or {}, error_cls=SynthesizeError
            )
        if not export.is_file() or _digest(export) != reference:
            raise SynthesizeError(
                f"preplacement repair is not deterministic: the export at "
                f"-threads {threads} ('{export}') differs from the published one"
            )
        export.unlink()
    return {
        "status": "identical",
        "threads": list(_DETERMINISM_THREADS),
        "sha256": reference,
    }


def _write_flat_netlist(source: Path, top: str, suffix: str, command: str) -> Path:
    from .synthesize import _run_yosys
    from .synthesize_script import _write_script_text

    target = source.with_name(f"{top}_preplacement.{suffix}.v")
    script = target.with_suffix(".ys")
    lines = [
        f"read_verilog {yosys_filename(source.name)}",
        f"hierarchy -top {top}",
        command,
        f"write_verilog -noattr -simple-lhs {yosys_path_token(target.name)}",
    ]
    _write_script_text(str(script), "\n".join(lines) + "\n")
    _run_yosys(str(script.resolve()), cwd=str(source.parent))
    return target


def _declared_directions(
    directory: Path, macro_inputs: list[dict[str, str]]
) -> dict[str, dict[str, str]]:
    """``{cell: {port: direction}}`` of the macros declared in Verilog, as
    Yosys reads them for synthesis (a caller's blackbox or the LEF stub)."""
    paths = [m["path"] for m in macro_inputs if m["source"] != "liberty"]
    if not paths:
        return {}
    from .synthesize import _run_yosys
    from .synthesize_script import _write_script_text

    script = directory / "preplacement_macros.ys"
    target = script.with_suffix(".json")
    lines = [
        *(f"read_verilog -lib {yosys_filename(Path(p).resolve())}" for p in paths),
        f"write_json {yosys_path_token(target.name)}",
    ]
    _write_script_text(str(script), "\n".join(lines) + "\n")
    _run_yosys(str(script.resolve()), cwd=str(directory))
    try:
        modules = json.loads(target.read_text(encoding="utf-8"))["modules"]
    except (OSError, ValueError) as exc:
        raise SynthesizeError(f"cannot read macro pin directions: {exc}") from exc
    return {
        cell: {port: data["direction"] for port, data in module["ports"].items()}
        for cell, module in modules.items()
    }


def prepare_repair_input(mapped: Path, top: str) -> Path:
    """Resolve hierarchy before OpenROAD can lose a feedthrough port binding."""
    from .synthesize import _netlist_is_hierarchical

    if not _netlist_is_hierarchical(str(mapped)):
        return mapped
    return _write_flat_netlist(
        mapped, top, "flat", f"flatten -noscopeinfo -separator {SEPARATOR}"
    )


def verify_repair(
    *,
    run_session: RunSession,
    repair_commands: Callable[[Path], list[str]],
    original: Path,
    repair_input: Path,
    candidate: Path,
    violators: Path,
    libraries: list[str],
    liberty_path: str,
    macro_inputs: list[dict[str, str]],
    top: str,
    equiv_timeout_s: float | None,
    structural_fallback: bool = False,
    overrides: Mapping[str, tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Check the unpublished ``candidate`` against the flat reference and prove
    equivalence against the original, potentially hierarchical mapped netlist.

    ``violators`` is the report of the session that found the violations;
    ``repair_commands(path)`` rebuilds that session's repair with a new export
    path, and ``overrides`` are the parameter overrides already restored on
    ``candidate``. Cheap comparisons come first so a damaged export fails fast.
    """
    # A name shared across the hierarchy makes both flat netlists ambiguous, so
    # it fails before anything compares them.
    separator = hierarchy_separator(original, top, strict=structural_fallback)
    directory = candidate.parent
    library = Library(libraries, _declared_directions(directory, macro_inputs))
    # Keep mixed concatenations of constants and bus slices bit-exact in
    # the structural reader, without splitting ports in the repair itself.
    flat = _write_flat_netlist(repair_input, top, "original", "splitnets -ports")
    before, after = (
        read_flat_netlist(flat, library),
        read_flat_netlist(candidate, library),
    )
    diff = check_repair(before, after, library, violation_names(violators))
    equivalence = _prove_equivalent(
        original,
        candidate,
        top=top,
        liberty_path=liberty_path,
        macro_inputs=macro_inputs,
        timeout_s=equiv_timeout_s,
        separator=separator,
        structural_fallback=structural_fallback,
        opaque_resizes=diff.opaque_resizes,
    )
    sinks = directory / "preplacement_sinks.txt"
    original_sinks = sinks
    try:
        sinks.write_text("".join(f"{name}\n" for name in diff.sinks), encoding="utf-8")
        if diff.original_sinks != diff.sinks:
            original_sinks = directory / "preplacement_original_sinks.txt"
            original_sinks.write_text(
                "".join(f"{name}\n" for name in diff.original_sinks), encoding="utf-8"
            )
    except OSError as exc:
        raise SynthesizeError(f"could not write the sink list: {exc}") from exc
    deltas = _deltas(
        before,
        after,
        diff.resizes,
        _analyse(run_session, "baseline", repair_input, original_sinks),
        _analyse(run_session, "candidate", candidate, sinks),
    )
    return {
        **diff.summary,
        "equivalence": equivalence,
        "deltas": deltas,
        "determinism": _repeat_repairs(
            run_session,
            repair_commands,
            repair_input,
            candidate,
            top=top,
            overrides=overrides,
        ),
    }
