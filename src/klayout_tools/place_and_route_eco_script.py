"""Tcl generation for ``klt place-and-route --eco`` (issue #11364).

Two OpenROAD sessions, both generated here as plain ``*_lines`` emitters:

* the **repair** session loads the routed database, measures the unedited
  design (against the caller's SPEF, then against the global-routing
  estimate), opens ``global_route -start_incremental``, applies the edits,
  runs ``detailed_placement``/``check_placement``, closes the session with
  ``global_route -end_incremental``, runs ``detailed_route``, refills the
  rows and writes the repaired ODB/DEF/Verilog;
* the **after** session reads that ODB back in a fresh process and measures
  the repaired design against the global-routing estimate -- fresh because
  the router's own route state after an incremental session under-reports
  the pins its routes reach (``EST-0026``, which the route stage's own log
  carries too), and a separate ``read_db`` never does.

Each session ends its measurements with ``check_antennas`` (issue #11829):
the repair session on the unedited design, the after session on the repaired
one.

Every measurement the Python side parses sits between ``===KLT_ECO_...===``
markers; a check that ran prints an explicit ``KLT_ECO_CHECK_OK`` sentinel so
a block that never ran is never read as zero.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

from ._openroad_io import script_stem
from ._tcl import tcl_literal
from .place_and_route_antenna import antenna_check_lines
from .place_and_route_clock import ClockConstraints
from .place_and_route_completeness import routing_completeness_lines
from .place_and_route_detailed_route import DetailedRouteSettings, detailed_route_lines
from .place_and_route_eco_edits import BufferEdit, EcoRequest, ResizeEdit
from .place_and_route_layers import RouteLayerSettings
from .place_and_route_pin_access import PinAccessSettings

#: Suffix of every artifact the repair writes, after ``<hdl_toplevel>``,
#: so nothing it writes can be a stage artifact of the original run.
ECO_STEM = "_eco"

_CHECK_OK = "KLT_ECO_CHECK_OK"
_CHECK_UNSUPPORTED = "KLT_ECO_CHECK_UNSUPPORTED"
_COMPLETE = "KLT_ECO_COMPLETE"

#: ``parasitic_basis`` of each measurement, as the response reports it.
SPEF_BASIS = "input_spef"
ESTIMATE_BASIS = "global_routing_estimate"

_CHECKS = (("MAX_TRANSITION", "-max_slew"), ("MAX_CAPACITANCE", "-max_capacitance"))

MOVES_BEGIN = "===KLT_ECO_MOVES_BEGIN==="
MOVES_END = "===KLT_ECO_MOVES_END==="
ROUTED_BEGIN = "===KLT_ECO_ROUTED_BEGIN==="
ROUTED_END = "===KLT_ECO_ROUTED_END==="
GRID_BEGIN = "===KLT_ECO_GRID_BEGIN==="
GRID_END = "===KLT_ECO_GRID_END==="


def check_markers(where: str, check: str) -> tuple[str, str]:
    """The marker pair of one ``report_check_types`` block."""
    stem = f"===KLT_ECO_CHECKS_{where}_{check}"
    return f"{stem}_BEGIN===", f"{stem}_END==="


def _check_lines(where: str) -> list[str]:
    lines = []
    for label, flag in _CHECKS:
        begin, end = check_markers(where, label)
        lines += [
            f'puts "{begin}"',
            "if {[catch {",
            f"  report_check_types {flag} -violators",
            "} klt_eco_msg]} {",
            f'  puts "{_CHECK_UNSUPPORTED} $klt_eco_msg"',
            "} else {",
            f'  puts "{_CHECK_OK}"',
            "}",
            f'puts "{end}"',
        ]
    return lines


#: Tcl helpers the repair script declares before it edits anything. Every
#: name an edit lists is looked up exactly (never by pattern) and reported
#: in an error that names the ``edits[i]`` entry, before any edit applies.
_ECO_PROCS = r"""
proc klt_eco_require_instance {where name} {
  set inst [[ord::get_db_block] findInst $name]
  if {$inst eq "NULL"} {
    error [format {eco %s: instance '%s' is not in the design} $where $name]
  }
  return $inst
}
proc klt_eco_require_net {where name} {
  set net [[ord::get_db_block] findNet $name]
  if {$net eq "NULL"} {
    error [format {eco %s: net '%s' is not in the design} $where $name]
  }
  return $net
}
proc klt_eco_require_cell {where name} {
  if {[sta::find_liberty_cell $name] eq "NULL"} {
    error [format {eco %s: library cell '%s' is not in the loaded liberty} $where $name]
  }
}
proc klt_eco_validate {index op inst_name cell_name net_name load_pins} {
  set where "edits\[$index\]"
  if {$op eq "resize"} {
    klt_eco_require_instance $where $inst_name
  } else {
    klt_eco_require_net $where $net_name
    foreach pin $load_pins {
      if {[llength [sta::get_pin $pin]] != 1} {
        error [format {eco %s: load pin '%s' is not in the design} $where $pin]
      }
    }
  }
  klt_eco_require_cell $where $cell_name
}
proc klt_eco_resize {index inst_name cell_name} {
  set where "edits\[$index\]"
  set inst [klt_eco_require_instance $where $inst_name]
  set current [[$inst getMaster] getName]
  set from [sta::find_liberty_cell $current]
  if {$from eq "NULL"} {
    error [format {eco %s: instance '%s' (master '%s') has no liberty cell to swap} \
               $where $inst_name $current]
  }
  set to [sta::find_liberty_cell $cell_name]
  if {![sta::equiv_cell_ports $from $to]} {
    error [format {eco %s: library cell '%s' is not port-equivalent to the cell of \
             instance '%s' ('%s')} $where $cell_name $inst_name $current]
  }
  if {![replace_cell $inst_name $cell_name]} {
    error [format {eco %s: the engine refused to resize instance '%s' to '%s'} \
               $where $inst_name $cell_name]
  }
  puts "KLT_ECO_RESIZED $index $inst_name $current $cell_name"
  foreach iterm [$inst getITerms] {
    set net [$iterm getNet]
    if {$net ne "NULL" && ![$net isSpecial]} {
      puts "KLT_ECO_RESIZED_NET $index [$net getName]"
    }
  }
}
proc klt_eco_buffer {index cell_name net_name load_pins has_loc x y inst_base \
                      net_base} {
  set where "edits\[$index\]"
  set net [klt_eco_require_net $where $net_name]
  set args [list -buffer_cell $cell_name -buffer_name $inst_base -net_name $net_base]
  if {[llength $load_pins]} {
    set pins {}
    foreach pin $load_pins {
      set obj [sta::get_pin $pin]
      if {[llength $obj] != 1} {
        error [format {eco %s: load pin '%s' is not in the design} $where $pin]
      }
      if {[[sta::sta_to_db_pin $obj] getNet] ne $net} {
        error [format {eco %s: load pin '%s' is not on net '%s'} $where $pin $net_name]
      }
      lappend pins $obj
    }
    lappend args -load_pins $pins
  } else {
    lappend args -net $net_name
  }
  if {$has_loc} { lappend args -location [list $x $y] }
  set buffer [sta::sta_to_db_inst [insert_buffer {*}$args]]
  set in_net ""
  set out_net ""
  foreach iterm [$buffer getITerms] {
    set io [[$iterm getMTerm] getIoType]
    if {$io eq "OUTPUT"} { set out_net $iterm }
    if {$io eq "INPUT"} { set in_net $iterm }
  }
  lappend ::klt_eco_inserted [$buffer getName]
  set report "KLT_ECO_BUFFERED $index [$buffer getName] [[$in_net getNet] getName]"
  puts "$report [[$out_net getNet] getName]"
}
proc klt_eco_filler_masters {} {
  set masters [dict create]
  foreach inst [[ord::get_db_block] getInsts] {
    set master [$inst getMaster]
    if {[$master isFiller]} { dict set masters [$master getName] 1 }
  }
  return [lsort [dict keys $masters]]
}
proc klt_eco_locations {} {
  set locations [dict create]
  foreach inst [[ord::get_db_block] getInsts] {
    if {[[$inst getMaster] isFiller]} continue
    lassign [$inst getLocation] x y
    dict set locations [$inst getName] [list $x $y]
  }
  return $locations
}
proc klt_eco_report_moves {before} {
  foreach inst [[ord::get_db_block] getInsts] {
    if {[[$inst getMaster] isFiller]} continue
    set name [$inst getName]
    if {![dict exists $before $name]} continue
    lassign [dict get $before $name] x0 y0
    lassign [$inst getLocation] x1 y1
    if {$x0 != $x1 || $y0 != $y1} { puts "KLT_ECO_MOVED $name $x0 $y0 $x1 $y1" }
  }
}
proc klt_eco_filler_count {} {
  set count 0
  foreach inst [[ord::get_db_block] getInsts] {
    if {[[$inst getMaster] isFiller]} { incr count }
  }
  return $count
}
proc klt_eco_final {kind name} {
  set inst [[ord::get_db_block] findInst $name]
  if {$inst eq "NULL"} { return }
  lassign [$inst getLocation] x y
  puts "KLT_ECO_FINAL $kind $name $x $y [[$inst getMaster] getName]"
}
"""


def _braced(name: str) -> str:
    """One identifier as a Tcl brace word (no substitution inside)."""
    return "{" + name + "}"


def _tcl_list(words: tuple[str, ...]) -> str:
    """A Tcl list of brace-quoted words; ``{}`` (empty) when there are none."""
    if not words:
        return "{}"
    return "[list " + " ".join(_braced(word) for word in words) + "]"


@dataclass(frozen=True)
class EcoSession:
    """Everything the two scripts need, already resolved and validated."""

    eco: EcoRequest
    hdl_toplevel: str
    output_dir: str
    load_lines: tuple[str, ...]
    liberty_lines: tuple[str, ...]
    dont_use_lines: tuple[str, ...]
    clocks: ClockConstraints
    max_transition_ns: float | None
    max_capacitance_pf: float | None
    max_fanout: float | None
    input_delay_ns: float | None
    output_delay_ns: float | None
    multicycle: list[dict[str, Any]] | None
    routing_range: str
    route_layers: RouteLayerSettings
    route_pin_access: PinAccessSettings
    route_detailed: DetailedRouteSettings
    wire_rc_lines: tuple[str, ...]
    filler_lines: tuple[str, ...]
    remove_cells_masters: tuple[str, ...]
    seed: int

    @property
    def stem(self) -> str:
        return f"{script_stem(self.hdl_toplevel)}{ECO_STEM}"

    def path(self, suffix: str) -> str:
        return os.path.join(self.output_dir, f"{self.stem}{suffix}")

    @property
    def antenna_stems(self) -> tuple[str, str]:
        """The ``(before, after)`` names the antenna reports are filed under
        (:func:`~klayout_tools.place_and_route_antenna.antenna_report_path`)."""
        return f"{self.stem}_before", self.stem

    @property
    def odb_path(self) -> str:
        return self.path(".odb")

    @property
    def def_path(self) -> str:
        return self.path(".def")

    @property
    def verilog_path(self) -> str:
        return self.path(".v")

    @property
    def guides_before_path(self) -> str:
        return self.path("_before.guide")

    @property
    def guides_after_path(self) -> str:
        return self.path(".guide")

    @property
    def drc_report_path(self) -> str:
        """Same convention :func:`detailed_route_lines` builds for pass 0."""
        return self.path("_route_drc.rpt")


def _constraint_lines(session: EcoSession) -> list[str]:
    from ._sta_multicycle import multicycle_lines
    from .place_and_route_script import _design_rule_constraint_lines

    return [
        *session.clocks.declaration_lines(),
        *_design_rule_constraint_lines(
            session.max_transition_ns,
            session.max_capacitance_pf,
            session.max_fanout,
        ),
        *session.clocks.delay_lines(session.input_delay_ns, session.output_delay_ns),
        *multicycle_lines(session.multicycle, mode="apply"),
    ]


def _validate_line(edit: ResizeEdit | BufferEdit) -> str:
    """Look every name the edit lists up, exactly, before any edit applies."""
    if isinstance(edit, ResizeEdit):
        instance, net, pins = _braced(edit.instance), "{}", "{}"
    else:
        instance, net, pins = "{}", _braced(edit.net), _tcl_list(edit.load_pins)
    return (
        f"klt_eco_validate {edit.index} {edit.op} {instance} {_braced(edit.cell)} "
        f"{net} {pins}"
    )


def _apply_line(edit: ResizeEdit | BufferEdit) -> str:
    if isinstance(edit, ResizeEdit):
        return (
            f"klt_eco_resize {edit.index} {_braced(edit.instance)} {_braced(edit.cell)}"
        )
    x, y = edit.location if edit.location is not None else (0.0, 0.0)
    base = edit.name if edit.name is not None else f"klt_eco_buf_{edit.index}"
    return (
        f"klt_eco_buffer {edit.index} {_braced(edit.cell)} {_braced(edit.net)} "
        f"{_tcl_list(edit.load_pins)} {int(edit.location is not None)} {x!r} {y!r} "
        f"{_braced(base)} {_braced(base + '_net')}"
    )


def _top_check_lines(session: EcoSession) -> list[str]:
    top = _braced(session.hdl_toplevel)
    return [
        "set klt_eco_block [ord::get_db_block]",
        f"if {{[$klt_eco_block getName] ne {top}}} {{",
        "  error [format {eco input defines design '%s', not hdl_toplevel '%s'} "
        f"[$klt_eco_block getName] {top}]",
        "}",
    ]


def repair_script_lines(session: EcoSession) -> list[str]:
    """The repair session: measure, edit inside the incremental bracket,
    legalize, reroute, write."""
    eco = session.eco
    # `clocks.declaration_lines()` opens with `set_cmd_units -time ns
    # -capacitance pF`, so every number below is in the units the
    # response states whatever the liberty's own.
    lines: list[str] = [*session.load_lines, *session.liberty_lines]
    lines += session.dont_use_lines
    lines += _constraint_lines(session)
    lines += _top_check_lines(session)
    if eco.spef_path is not None:
        lines += [
            f"read_spef {tcl_literal(eco.spef_path)}",
            *_check_lines("BEFORE_SPEF"),
        ]
    lines += [
        *session.route_layers.script_lines(session.routing_range),
        *session.wire_rc_lines,
        "estimate_parasitics -global_routing",
        *_check_lines("BEFORE_EST"),
        *antenna_check_lines(
            session.output_dir, session.antenna_stems[0], guarded=True
        ),
        f"write_guides {tcl_literal(session.guides_before_path)}",
        *_ECO_PROCS.strip("\n").splitlines(),
        "set klt_eco_fillers [klt_eco_filler_masters]",
        "set klt_eco_inserted {}",
        "set klt_eco_before [klt_eco_locations]",
    ]
    if eco.inserts_buffer:
        # `insert_buffer` legalizes the new cell through the placer, which
        # this fresh session has not initialized; a legal input moves nothing.
        lines += ["detailed_placement"]
    lines += ["global_route -start_incremental"]
    lines += [_validate_line(edit) for edit in eco.edits]
    lines += [_apply_line(edit) for edit in eco.apply_order]
    lines += [
        "remove_fillers",
        "detailed_placement",
        "check_placement",
        "global_route -end_incremental",
        f"write_guides {tcl_literal(session.guides_after_path)}",
        *_grid_lines(),
        *detailed_route_lines(
            session.output_dir,
            session.stem,
            session.seed,
            0,
            0,
            pin_access=session.route_pin_access,
            detailed=session.route_detailed,
        ),
        f'puts "{ROUTED_BEGIN}"',
        'puts "KLT_ECO_DESIGN_IS_ROUTED [design_is_routed]"',
        f'puts "{ROUTED_END}"',
        *routing_completeness_lines(),
    ]
    if session.filler_lines:
        lines += ["if {[llength $klt_eco_fillers]} {"]
        lines += [f"  {line}" for line in session.filler_lines]
        lines += ["}"]
    lines += [
        'puts "KLT_ECO_FILLER_COUNT [klt_eco_filler_count]"',
        f'puts "{MOVES_BEGIN}"',
        "klt_eco_report_moves $klt_eco_before",
        f'puts "{MOVES_END}"',
        "foreach klt_eco_name $klt_eco_inserted {",
        "  klt_eco_final inserted $klt_eco_name",
        "}",
    ]
    lines += [
        f"klt_eco_final resized {_braced(edit.instance)}"
        for edit in eco.edits
        if isinstance(edit, ResizeEdit)
    ]
    verilog = f"write_verilog {tcl_literal(session.verilog_path)}"
    if session.remove_cells_masters:
        verilog += f" -remove_cells {{{' '.join(session.remove_cells_masters)}}}"
    lines += [
        f"write_def {tcl_literal(session.def_path)}",
        verilog,
        f"write_db {tcl_literal(session.odb_path)}",
        f'puts "{_COMPLETE}"',
    ]
    return lines


def _grid_lines() -> list[str]:
    return [
        f'puts "{GRID_BEGIN}"',
        "set klt_eco_grid [$klt_eco_block getGCellGrid]",
        'puts "KLT_ECO_GRID_X [$klt_eco_grid getGridX]"',
        'puts "KLT_ECO_GRID_Y [$klt_eco_grid getGridY]"',
        'puts "KLT_ECO_DBU [$klt_eco_block getDbUnitsPerMicron]"',
        f'puts "{GRID_END}"',
    ]


def after_script_lines(session: EcoSession) -> list[str]:
    """The after session: a fresh ``read_db`` of the repaired ODB, the same
    constraints, the global-routing estimate the repair is judged on, and the
    repaired design's antenna check."""
    return [
        f"read_db {tcl_literal(session.odb_path)}",
        *session.liberty_lines,
        *session.dont_use_lines,
        *_constraint_lines(session),
        *session.wire_rc_lines,
        "estimate_parasitics -global_routing",
        *_check_lines("AFTER_EST"),
        *antenna_check_lines(
            session.output_dir, session.antenna_stems[1], guarded=True
        ),
        f'puts "{_COMPLETE}"',
    ]
