"""Inserted repeaters next to a hard placement fence (issue #11303).

``repair_design``, ``repair_timing`` and ``clock_tree_synthesis`` insert
buffers after the fences are installed, and on OpenROAD
``26Q3-1510-g6cb3f2b704`` none of them joins the ``dbGroup`` of a fence the
new buffer's own net runs into (measured: the ``place`` and ``cts`` DEF
``GROUPS`` sections held only the linked cells). The legalizer therefore
puts such a buffer wherever it finds a site, typically in the space beside a
full fence. For a request with a hard fence, every stage from ``place`` on
gets :func:`fence_audit_lines`, and nothing else changes:

* ``klt_fence_bind`` runs before ``detailed_placement`` and adds every
  inserted repeater a fence qualifies for to the fence's group, so the
  legalizer keeps it inside the region (measured on the same build: bound
  repeaters that sat outside the fence move in).
* ``klt_fence_dump`` writes the stage's connectivity model to
  ``<top>_<stage>_fence_audit.txt``, which :func:`response_fields` reads into
  the response's ``fence_audit``: per fence and per completed stage, the
  qualifying inserted repeaters whose placed origin ended up outside
  ``region_um``. A repeater qualifies for a fence when its upstream driver,
  traced through inserted repeaters, is a member resolved when the fence was
  installed, or when its downstream loads, traced the same way, are nonempty
  and all such members. A top-level port is an external endpoint. A cell
  inserted later whose name happens to match a fence glob is not a member.
  Should the legalizer be unable to fit a fence's repeaters, the stage runs
  again without the binder (:mod:`klayout_tools.place_and_route_fence_release`)
  and the repeaters are reported instead.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

from ._tcl import tcl_literal
from .place_and_route_base import STAGE_ORDER
from .place_and_route_fence_release import BIND_LINE
from .place_and_route_groups import FENCE, region_kind
from .place_and_route_pins import _inside_region, match_pins

#: The stages that write a connectivity model; ``floorplan`` inserts nothing.
AUDIT_STAGES = ("place", "cts", "route")

#: The source types OpenROAD gives a cell the netlist linked. Anything else
#: (``TIMING`` for a resizer or CTS buffer, ``DIST`` for a filler) was
#: inserted after the fences were installed.
_ORIGINAL_SOURCES = frozenset({"NONE", "NETLIST"})

_AUDIT_TCL = """\
proc klt_inserted {inst} {
    set source [$inst getSourceType]
    return [expr {$source ne "NONE" && $source ne "NETLIST"}]
}
proc klt_repeater_nets {inst} {
    # An inserted repeater has exactly one connected signal input and one
    # connected signal output. A diode, a dummy load or a signal INOUT pin
    # leaves this empty.
    set input ""
    set output ""
    set count 0
    foreach iterm [$inst getITerms] {
        set net [$iterm getNet]
        if {$net eq "NULL"} { continue }
        set sig [$iterm getSigType]
        if {$sig eq "POWER" || $sig eq "GROUND"} { continue }
        incr count
        switch [$iterm getIoType] {
            INPUT { set input [$net getName] }
            OUTPUT { set output [$net getName] }
            default { return "" }
        }
    }
    if {$count != 2 || $input eq ""} { return "" }
    return [list $input $output]
}
proc klt_fence_graph {block} {
    # The inserted repeaters, and every signal net's driver and loads.
    variable klt_insts
    variable klt_repeaters
    variable klt_drivers
    variable klt_loads
    set klt_insts [dict create]
    set klt_repeaters [dict create]
    set klt_drivers [dict create]
    set klt_loads [dict create]
    foreach inst [$block getInsts] {
        set name [$inst getName]
        dict set klt_insts $name $inst
        if {![klt_inserted $inst]} { continue }
        set nets [klt_repeater_nets $inst]
        if {$nets ne ""} { dict set klt_repeaters $name $nets }
    }
    foreach net [$block getNets] {
        set fanout {}
        foreach iterm [$net getITerms] {
            set sig [$iterm getSigType]
            if {$sig eq "POWER" || $sig eq "GROUND"} { continue }
            set name [[$iterm getInst] getName]
            switch [$iterm getIoType] {
                OUTPUT { dict set klt_drivers [$net getName] $name }
                INPUT { lappend fanout $name }
            }
        }
        dict set klt_loads [$net getName] $fanout
    }
}
proc klt_fence_driver {name} {
    # The instance driving a repeater's input, traced through repeaters.
    # Empty when a top-level port drives the net.
    variable klt_repeaters
    variable klt_drivers
    set seen [dict create]
    while {1} {
        dict set seen $name 1
        set net [lindex [dict get $klt_repeaters $name] 0]
        set driver ""
        if {[dict exists $klt_drivers $net]} { set driver [dict get $klt_drivers $net] }
        if {![dict exists $klt_repeaters $driver] || [dict exists $seen $driver]} {
            return $driver
        }
        set name $driver
    }
}
proc klt_fence_loads {name} {
    # The instances a repeater drives, traced through repeaters. A top-level
    # port is an external endpoint and is left out.
    variable klt_repeaters
    variable klt_loads
    set loads {}
    set seen [dict create]
    set stack [list $name]
    while {[llength $stack] > 0} {
        set current [lindex $stack end]
        set stack [lrange $stack 0 end-1]
        dict set seen $current 1
        set net [lindex [dict get $klt_repeaters $current] 1]
        foreach load [dict get $klt_loads $net] {
            if {[dict exists $klt_repeaters $load]} {
                if {![dict exists $seen $load]} { lappend stack $load }
            } else {
                lappend loads $load
            }
        }
    }
    return [lsort -unique $loads]
}
proc klt_fence_qualifies {name members} {
    set driver [klt_fence_driver $name]
    if {[dict exists $members $driver]} { return 1 }
    set loads [klt_fence_loads $name]
    if {[llength $loads] == 0} { return 0 }
    foreach load $loads {
        if {![dict exists $members $load]} { return 0 }
    }
    return 1
}
proc klt_fence_bind {} {
    # Add every unbound inserted repeater a hard fence qualifies for to that
    # fence's group before legalization, so the legalizer keeps it inside.
    set block [ord::get_db_block]
    klt_fence_graph $block
    variable klt_insts
    variable klt_repeaters
    foreach region [$block getRegions] {
        if {[$region getRegionType] ne "EXCLUSIVE"} { continue }
        foreach group [$region getGroups] {
            set members [dict create]
            foreach inst [$group getInsts] {
                if {![klt_inserted $inst]} { dict set members [$inst getName] 1 }
            }
            foreach name [lsort [dict keys $klt_repeaters]] {
                set inst [dict get $klt_insts $name]
                if {[$inst getGroup] ne "NULL"} { continue }
                if {[klt_fence_qualifies $name $members]} { $group addInst $inst }
            }
        }
    }
}
proc klt_fence_dump {path} {
    # Every instance with its master, origin, source, group and signal pins,
    # as one Tcl list per line, then every top-level port.
    set block [ord::get_db_block]
    set handle [open $path w]
    puts $handle [list units [$block getDbUnitsPerMicron]]
    foreach inst [$block getInsts] {
        set group [$inst getGroup]
        set name [$inst getName]
        lassign [$inst getLocation] x y
        puts $handle [list inst $name [[$inst getMaster] getName] $x $y \
            [$inst getSourceType] \
            [expr {$group eq "NULL" ? "" : [$group getName]}] [$inst isPlaced]]
        foreach iterm [$inst getITerms] {
            set net [$iterm getNet]
            if {$net eq "NULL"} { continue }
            set sig [$iterm getSigType]
            if {$sig eq "POWER" || $sig eq "GROUND"} { continue }
            puts $handle [list pin $name [[$iterm getMTerm] getName] \
                [$iterm getIoType] $sig [$net getName]]
        }
    }
    foreach term [$block getBTerms] {
        set net [$term getNet]
        if {$net eq "NULL"} { continue }
        puts $handle [list port [$term getName] [$term getIoType] [$net getName]]
    }
    close $handle
}"""


def hard_fences(groups: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """The validated groups that are enforced ``fence`` regions."""
    return [group for group in groups or [] if region_kind(group) == FENCE]


def audit_file_name(hdl_toplevel: str, stage: str) -> str:
    """The connectivity model a stage's Tcl writes for :func:`response_fields`."""
    return f"{hdl_toplevel}_{stage}_fence_audit.txt"


@dataclass(frozen=True)
class FenceAuditTcl:
    """Where a stage's script splices the audit: the proc declarations, the
    bind call before ``detailed_placement`` and the dump before ``write_def``.
    All three empty is "emit nothing"."""

    declarations: list[str] = field(default_factory=list)
    before_legalization: list[str] = field(default_factory=list)
    before_def: list[str] = field(default_factory=list)


_NOTHING = FenceAuditTcl()


def fence_audit_lines(
    stage: str,
    groups: list[dict[str, Any]] | None,
    output_dir: str,
    hdl_toplevel: str,
) -> FenceAuditTcl:
    """The audit Tcl for ``stage``: empty without a hard fence (so a request
    with none, guides included, emits the script it did before) and at
    ``floorplan``. ``route`` only dumps: nothing legalizes there."""
    if stage not in AUDIT_STAGES or not hard_fences(groups):
        return _NOTHING
    dump = os.path.join(output_dir, audit_file_name(hdl_toplevel, stage))
    return FenceAuditTcl(
        _AUDIT_TCL.splitlines(),
        [BIND_LINE] if stage != "route" else [],
        [f"klt_fence_dump {tcl_literal(dump)}"],
    )


def retained_artifacts(
    groups: list[dict[str, Any]] | None, hdl_toplevel: str, stage: str
) -> list[str]:
    """The model ``stage`` must keep on disk for a resumed run to audit it."""
    if stage not in AUDIT_STAGES or not hard_fences(groups):
        return []
    return [audit_file_name(hdl_toplevel, stage)]


@dataclass
class _Instance:
    master: str
    x: int
    y: int
    source: str
    group: str | None
    placed: bool
    pins: list[tuple[str, str]] = field(default_factory=list)  # (io type, net)

    @property
    def inserted(self) -> bool:
        return self.source not in _ORIGINAL_SOURCES

    def net(self, io_type: str) -> str | None:
        return next((net for io, net in self.pins if io == io_type), None)


@dataclass
class FenceModel:
    """One stage's ``klt_fence_dump``: database units per micron and cells."""

    scale: int
    instances: dict[str, _Instance]


def _tcl_words(line: str) -> list[str]:
    """The elements of one Tcl list ``line`` as ``[list ...]`` wrote it."""
    words: list[str] = []
    index, end = 0, len(line)
    while index < end:
        while index < end and line[index] == " ":
            index += 1
        if index == end:
            break
        if line[index] == "{":
            depth, close = 0, index
            while close < end:
                char = line[close]
                if char == "\\":
                    close += 2
                    continue
                depth += (char == "{") - (char == "}")
                if depth == 0:
                    break
                close += 1
            words.append(line[index + 1 : close])
            index = close + 1
            continue
        plain: list[str] = []
        while index < end and line[index] != " ":
            if line[index] == "\\":
                index += 1
            plain.append(line[index])
            index += 1
        words.append("".join(plain))
    return words


def read_fence_audit(path: str) -> FenceModel | None:
    """The model ``klt_fence_dump`` wrote to ``path``, or ``None`` when the
    file is unreadable, malformed or lacks its ``units`` header."""
    try:
        with open(path, encoding="utf-8") as handle:
            lines = handle.read().splitlines()
        scale: int | None = None
        instances: dict[str, _Instance] = {}
        for line in lines:
            words = _tcl_words(line)
            if not words:
                continue
            if words[0] == "units":
                scale = int(words[1])
            elif words[0] == "inst":
                name, master, x, y, source, group, placed = words[1:8]
                instances[name] = _Instance(
                    master, int(x), int(y), source, group or None, placed == "1"
                )
            elif words[0] == "pin":
                instances[words[1]].pins.append((words[3], words[5]))
    except (OSError, ValueError, IndexError, KeyError):
        return None
    return None if scale is None else FenceModel(scale, instances)


def _repeaters(model: FenceModel) -> dict[str, _Instance]:
    """The inserted cells with one signal input and one signal output."""
    return {
        name: cell
        for name, cell in model.instances.items()
        if cell.inserted
        and len(cell.pins) == 2
        and {io for io, _ in cell.pins} == {"INPUT", "OUTPUT"}
    }


def _members(model: FenceModel, group: dict[str, Any]) -> set[str]:
    """The linked cells the fence's patterns resolved to at install time."""
    linked = [name for name, cell in model.instances.items() if not cell.inserted]
    return {
        hit for pattern in group["instances"] for hit in match_pins(pattern, linked)
    }


def _endpoint_driver(
    name: str, repeaters: dict[str, _Instance], drivers: dict[str, str]
) -> str | None:
    """The non-repeater instance driving ``name`` (``None`` for a port)."""
    seen = {name}
    driver = None
    while True:
        driver = drivers.get(repeaters[name].net("INPUT") or "")
        if driver not in repeaters or driver in seen:
            return driver
        seen.add(driver)
        name = driver


def _endpoint_loads(
    name: str, repeaters: dict[str, _Instance], loads: dict[str, list[str]]
) -> set[str]:
    """The non-repeater instances ``name`` drives; ports stay external."""
    found: set[str] = set()
    seen = {name}
    stack = [name]
    while stack:
        for load in loads.get(repeaters[stack.pop()].net("OUTPUT") or "", ()):
            if load in repeaters:
                if load not in seen:
                    seen.add(load)
                    stack.append(load)
            else:
                found.add(load)
    return found


def escaped_repeaters(model: FenceModel, group: dict[str, Any]) -> list[dict[str, Any]]:
    """The fence's qualifying inserted repeaters whose placed origin lies
    outside the closed ``region_um``, by name. ``qualified_by`` says whether
    the member driver, the member loads or both qualified; ``driver`` is the
    traced driver (``None`` for a top-level port) and ``loads`` the traced
    loads."""
    repeaters = _repeaters(model)
    drivers = {
        net: name
        for name, cell in model.instances.items()
        if (net := cell.net("OUTPUT"))
    }
    loads: dict[str, list[str]] = {}
    for name, cell in model.instances.items():
        if net := cell.net("INPUT"):
            loads.setdefault(net, []).append(name)
    members = _members(model, group)
    region = group["region_um"]
    escaped: list[dict[str, Any]] = []
    for name in sorted(repeaters):
        cell = repeaters[name]
        by = []
        driver = _endpoint_driver(name, repeaters, drivers)
        if driver in members:
            by.append("driver")
        fanout = _endpoint_loads(name, repeaters, loads)
        if fanout and fanout <= members:
            by.append("loads")
        in_region = _inside_region(cell.x, cell.y, region, model.scale)
        if not by or not cell.placed or in_region:
            continue
        escaped.append(
            {
                "name": name,
                "master": cell.master,
                "x_um": round(cell.x / model.scale, 4),
                "y_um": round(cell.y / model.scale, 4),
                "group": cell.group,
                "qualified_by": by,
                "driver": driver,
                "loads": sorted(fanout),
            }
        )
    return escaped


def response_fields(
    groups: list[dict[str, Any]] | None,
    output_dir: str,
    hdl_toplevel: str,
    target_stage: str,
    error: type[Exception],
) -> dict[str, Any]:
    """The response's ``fence_audit``: per hard fence, one entry per
    completed audited stage with its escapes (``[]`` once checked and found
    clean). ``{}`` without a hard fence. A stage that ran always wrote its
    model before its checkpoint, so a missing one is refused rather than
    reported as clean."""
    fences = hard_fences(groups)
    if not fences:
        return {}
    reached = STAGE_ORDER.index(target_stage)
    audit: list[dict[str, Any]] = []
    for group in fences:
        stages: list[dict[str, Any]] = []
        for stage in AUDIT_STAGES:
            if STAGE_ORDER.index(stage) > reached:
                break
            model = read_fence_audit(
                os.path.join(output_dir, audit_file_name(hdl_toplevel, stage))
            )
            if model is None:
                raise error(
                    f"no inserted-repeater evidence for placement fence "
                    f"{group['name']!r} after the '{stage}' stage"
                )
            stages.append({"stage": stage, "escaped": escaped_repeaters(model, group)})
        audit.append({"name": group["name"], "stages": stages})
    return {"fence_audit": audit}
