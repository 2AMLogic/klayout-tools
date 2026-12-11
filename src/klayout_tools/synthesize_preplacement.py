"""Opt-in Liberty max-capacitance and max-slew repair on the mapped netlist."""

from __future__ import annotations

from functools import partial
from pathlib import Path
from typing import Any

from . import _openroad_engine
from ._jsonnum import is_int
from ._openroad_io import format_engine_error, write_script
from ._paths import reject_unknown_keys
from ._tcl import tcl_literal
from .env_provenance import repo_relative_path
from .place_and_route_base import PlaceAndRouteError
from .place_and_route_clock import ClockConstraints
from .place_and_route_request import _resolve_lef
from .synthesize_abc_stages import SynthesizeError


def validate_request(request: dict[str, Any], request_path: str) -> None:
    if "preplacement_repair" not in request:
        return
    config = request["preplacement_repair"]
    if not isinstance(config, dict):
        raise SynthesizeError("request.preplacement_repair must be an object")
    reject_unknown_keys(
        config,
        {"enabled", "max_fanout"},
        request_path,
        "preplacement_repair",
        SynthesizeError,
    )
    if not isinstance(config.get("enabled"), bool):
        raise SynthesizeError("request.preplacement_repair.enabled must be a boolean")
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
    set pin [sta::find_pin $name]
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
) -> str | None:
    """Run one fresh process and return its first violating row, if any."""
    directory = netlist.parent
    script = directory / f"preplacement_{stage}.tcl"
    report = script.with_suffix(".rpt")
    lines = [
        *(f"read_liberty {tcl_literal(path)}" for path in libraries),
        *(f"read_lef {tcl_literal(path)}" for path in lefs),
        f"read_verilog {tcl_literal(str(netlist))}",
        f"link_design {tcl_literal(top)}",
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
        str(script.with_suffix(".json")),
        error_cls=SynthesizeError,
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
) -> dict[str, Any]:
    """Repair violating nets and publish the repaired netlist when needed.

    ``dont_use`` is the request's resolved ``cell_exclusions.effective`` list.
    The resizer picks its own buffers and drivers, so it must not choose a cell
    the request excludes from mapping. The argument is required so a caller
    cannot forget it.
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
    commands = [f"set candidate {tcl_literal(str(candidate))}"]
    # After the liberty load, before any resizer step. The pattern regex bars
    # braces, so brace-quoting passes each glob through Tcl unchanged.
    commands.extend(f"set_dont_use {{{glob}}}" for glob in dont_use)
    if "max_fanout" in config:
        commands.append(f"set_max_fanout {config['max_fanout']} [current_design]")
    commands.append(_SCOPE_REPAIR)
    run_session = partial(
        _session,
        libraries=libraries,
        lefs=design_lefs,
        top=hdl_toplevel,
        clocks=clocks,
        repo_root=repo_root,
    )
    first = run_session("repair", mapped, repair_commands=commands)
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
        remaining = run_session("reload", candidate, repair_commands=[])
        if remaining is not None:
            raise SynthesizeError(
                "preplacement reload still has a max-capacitance or max-slew "
                f"violator: {remaining}"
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
        )
    return {"preplacement_repair": stage}
