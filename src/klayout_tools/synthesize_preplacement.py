"""Opt-in Liberty max-capacitance and max-slew repair on the mapped netlist."""

from __future__ import annotations

from functools import partial
from pathlib import Path
from typing import Any

from . import _openroad_engine
from ._jsonnum import is_int
from ._openroad_io import format_engine_error, write_script
from ._paths import reject_unknown_keys
from ._report_verify import get_path
from ._tcl import tcl_literal
from .env_provenance import repo_relative_path
from .openroad_verilog import engine_netlist, restore_parameter_overrides
from .place_and_route_base import PlaceAndRouteError
from .place_and_route_clock import ClockConstraints
from .place_and_route_request import _resolve_lef
from .synthesize_abc_stages import SynthesizeError
from .synthesize_preplacement_names import flat_parameter_overrides
from .synthesize_preplacement_verify import (
    prepare_repair_input,
    session_files,
    verify_repair,
)


def validate_request(request: dict[str, Any], request_path: str) -> None:
    if "preplacement_repair" not in request:
        return
    config = request["preplacement_repair"]
    if not isinstance(config, dict):
        raise SynthesizeError("request.preplacement_repair must be an object")
    reject_unknown_keys(
        config,
        {"enabled", "max_fanout", "structural_fallback"},
        request_path,
        "preplacement_repair",
        SynthesizeError,
    )
    if not isinstance(config.get("enabled"), bool):
        raise SynthesizeError("request.preplacement_repair.enabled must be a boolean")
    if not isinstance(config.get("structural_fallback", False), bool):
        raise SynthesizeError(
            "request.preplacement_repair.structural_fallback must be a boolean"
        )
    if "max_fanout" in config:
        limit = config["max_fanout"]
        if not is_int(limit) or limit <= 0:
            raise SynthesizeError(
                "request.preplacement_repair.max_fanout must be a positive integer"
            )


def repair_lefs(
    config: dict[str, Any], cell_library: str, pdk_info: dict[str, Any]
) -> tuple[str, ...]:
    if not config.get("enabled"):
        return ()
    try:
        return _resolve_lef(cell_library, pdk_info)
    except PlaceAndRouteError as exc:
        raise SynthesizeError(str(exc)) from exc


# Resolve the name as printed first. In a flat generate-block instance name,
# OpenSTA sometimes needs the literal brackets escaped for lookup.
_FIND_PIN = r"""
proc preplacement_find_pin {name} {
    set pin [sta::find_pin $name]
    set cut [string last / $name]
    if {$pin eq "NULL" && $cut > 0} {
        set instance [string map {[ \\[ ] \\]} [string range $name 0 $cut-1]]
        set pin [sta::find_pin $instance[string range $name $cut end]]
    }
    return $pin
}
"""

# OpenSTA reports both drivers and loads. Resolve exact pin names (including
# flattened instance paths and bus indices), then deduplicate by net. A top
# port's internal net is attached to its term, not to the external pin.
_SCOPE_REPAIR = r"""
set keep [dict create]
set checks [open $report_path r]
while {[gets $checks row] >= 0} {
    if {[string first "(VIOLATED)" $row] < 0} continue
    if {![regexp {^\s*(\S.*?)\s+\S+\s+\S+\s+\S+\s+\(VIOLATED\)\s*$} $row -> name]} {
        error "cannot read electrical violation: $row"
    }
    set pin [preplacement_find_pin $name]
    if {$pin eq "NULL"} { error "cannot resolve violating pin: $name" }
    if {[$pin is_top_level_port]} {
        set net [[$pin term] net]
    } else {
        set net [$pin net]
    }
    if {$net eq "NULL"} { error "no net for violating pin: $name" }
    dict set keep [get_full_name $net] 1
}
close $checks
if {[dict size $keep]} {
    foreach net [get_nets *] {
        if {![dict exists $keep [get_full_name $net]]} { set_dont_touch $net }
    }
    repair_design -pre_placement
    write_verilog $candidate
}
"""


def _session(
    stage: str,
    netlist: Path,
    *,
    libraries: list[str],
    lefs: list[str],
    top: str,
    clocks: list[dict[str, Any]],
    repair_commands: list[str],
    repo_root: str | None,
    threads: int | None = None,
) -> str | None:
    """Run one fresh process and return its first violating row, if any."""
    script, report, metrics = session_files(netlist.parent, stage)
    # OpenROAD cannot parse `#(...)` parameter overrides (issue #11877).
    readable = engine_netlist(
        str(netlist), str(netlist.parent), error_cls=SynthesizeError
    ).path
    lines = [
        *(f"read_liberty {tcl_literal(path)}" for path in libraries),
        *(f"read_lef {tcl_literal(path)}" for path in lefs),
        f"read_verilog {tcl_literal(readable)}",
        f"link_design {tcl_literal(top)}",
        _FIND_PIN,
    ]
    for clock in clocks:
        lines.extend(
            ClockConstraints(clock["port"], clock["period_ns"]).declaration_lines()
        )
    lines.extend(
        [
            f"set report_path {tcl_literal(str(report))}",
            "report_check_types -max_capacitance -max_slew -violators "
            "-no_line_splits > $report_path",
            *repair_commands,
        ]
    )
    label = f"preplacement {stage}"
    write_script(str(script), lines, label=label, error_cls=SynthesizeError)
    result = _openroad_engine.run_openroad(
        str(script),
        str(metrics),
        error_cls=SynthesizeError,
        threads=threads,
        repo_root=repo_root,
    )
    with result.diagnostics(SynthesizeError):
        if result.returncode:
            raise SynthesizeError(format_engine_error(result, context=label))
        try:
            with report.open(encoding="utf-8") as rows:
                return next((row.strip() for row in rows if "(VIOLATED)" in row), None)
        except (OSError, UnicodeError) as exc:
            raise SynthesizeError(
                f"could not read {label} violator report: {exc}"
            ) from exc


def without_run_evidence(view: dict[str, Any]) -> dict[str, Any]:
    """``view`` less the verification proof's duration and evidence files.

    The sequential engine mints its files, some of them (transition and
    blacklist paths) unknown to the shared bookkeeping keys, under every run, so
    they cannot take part in a ``--rerun`` comparison. ``view`` is edited in
    place, as the other proof durations are.
    """
    proof = get_path(view, ("preplacement_repair", "verification", "equivalence"))
    if isinstance(proof, dict):
        proof.pop("elapsed_s", None)
        proof.pop("artifacts", None)
        proof.pop("reason", None)  # free text of an unproven run (#11118)
    return view


def _repair_commands(
    config: dict[str, Any], dont_use: tuple[str, ...], export: Path
) -> list[str]:
    """The repair, writing its netlist to ``export``; repeat runs reuse it."""
    commands = [f"set candidate {tcl_literal(str(export))}"]
    # After the liberty load, before any resizer step. The pattern regex bars
    # braces, so brace-quoting passes each glob through Tcl unchanged.
    commands.extend(f"set_dont_use {{{glob}}}" for glob in dont_use)
    if "max_fanout" in config:
        commands.append(f"set_max_fanout {config['max_fanout']} [current_design]")
    commands.append(_SCOPE_REPAIR)
    return commands


def repair_fields(
    config: dict[str, Any],
    *,
    netlist_path: str,
    hdl_toplevel: str,
    liberty_path: str,
    lefs: tuple[str, ...],
    clocks: list[dict[str, Any]],
    macros: list[dict[str, Any]],
    macro_inputs: list[dict[str, str]],
    dont_use: tuple[str, ...],
    repo_root: str | None,
    equiv_timeout_s: float | None = None,
) -> dict[str, Any]:
    """Repair violating nets and publish the repaired netlist when needed.

    ``dont_use`` is the run's ``-dont_use`` list: ``cell_exclusions.effective``
    as it stood before the netlist check of issue #11930.
    The resizer picks its own buffers and drivers, so it must not choose a cell
    the request excludes from mapping. The argument is required so a caller
    cannot forget it.

    A repaired export is published only after :func:`verify_repair` passes;
    ``equiv_timeout_s`` bounds its ``klt equiv`` proof.
    """
    if not config.get("enabled"):
        return {}
    mapped = Path(netlist_path)
    repaired = mapped.with_name(f"{hdl_toplevel}_preplacement.v")
    candidate = repaired.with_suffix(".pending.v")
    libraries = [
        liberty_path,
        *(entry["path"] for entry in macro_inputs if entry["source"] == "liberty"),
    ]
    design_lefs = [*lefs, *(macro["lef"] for macro in macros if macro["lef"])]
    commands = _repair_commands(config, dont_use, candidate)
    run_session = partial(
        _session,
        libraries=libraries,
        lefs=design_lefs,
        top=hdl_toplevel,
        clocks=clocks,
        repo_root=repo_root,
    )
    repair_input = prepare_repair_input(mapped, hdl_toplevel)
    first = run_session("repair", repair_input, repair_commands=commands)
    stage: dict[str, Any] = {
        "status": "skipped",
        "repaired_netlist_path": None,
        "disclosure": (
            "The repaired netlist is flat and uses escaped hierarchical names. "
            "Loads are pin capacitances only. The place stage still runs "
            "placement-based repair."
        ),
    }
    if first is not None:
        # OpenROAD's export lacks the mapped netlist's parameter overrides.
        overrides = flat_parameter_overrides(mapped, hdl_toplevel)
        restore_parameter_overrides(
            str(candidate), overrides, error_cls=SynthesizeError
        )
        remaining = run_session("reload", candidate, repair_commands=[])
        if remaining is not None:
            raise SynthesizeError(
                "preplacement reload still has a max-capacitance or max-slew "
                f"violator: {remaining}"
            )
        verification = verify_repair(
            run_session=run_session,
            repair_commands=partial(_repair_commands, config, dont_use),
            original=mapped,
            repair_input=repair_input,
            candidate=candidate,
            violators=session_files(mapped.parent, "repair")[1],
            libraries=libraries,
            liberty_path=liberty_path,
            macro_inputs=macro_inputs,
            top=hdl_toplevel,
            equiv_timeout_s=equiv_timeout_s,
            structural_fallback=config.get("structural_fallback", False),
            overrides=overrides,
        )
        if "accepted_on" in verification.get("equivalence", {}):
            stage["disclosure"] += (
                " Equivalence was NOT proven: the export rests on the "
                "connectivity and scope checks, which compare it with "
                "the mapped netlist's pins and ports before OpenROAD repair."
            )
        try:
            candidate.replace(repaired)
        except OSError as exc:
            raise SynthesizeError(
                f"could not publish the verified preplacement netlist: {exc}"
            ) from exc
        stage.update(
            status="repaired",
            repaired_netlist_path=repo_relative_path(repaired, repo_root=repo_root),
            reload_violations=0,
            verification=verification,
        )
    return {"preplacement_repair": stage}
