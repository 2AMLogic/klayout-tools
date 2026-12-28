"""OpenDB placement regions for opt-in instance groups.

A group with ``enforce_region`` gets one OpenDB region plus the group of
instances bound to it. A ``fence`` is ``EXCLUSIVE`` (DEF ``FENCE``): the
placers keep its cells inside and the run fails when the final DEF does not.
A ``guide`` is ``SUGGESTED`` (DEF ``GUIDE``): the same membership, but an
outside cell is reported, never fatal (issue #11289).
"""

from __future__ import annotations

import os
from typing import Any

from ._tcl import tcl_literal
from .place_and_route_fence_audit import members_file_name, read_fence_members
from .place_and_route_groups import FENCE, GUIDE, has_glob, region_kind
from .place_and_route_pins import read_def_instance_groups

# Install after linking, floorplan initialization and fixed-cell placement.
# OpenDB's EXCLUSIVE region writes a DEF FENCE. Both placers use the dbGroup
# attached to the region, and both objects survive write_db/read_db.
#
# `_FENCE_LOOKUP` and `_INSTALL_FENCE` are frozen (issue #11289): a request
# whose enforced groups name exact cells and ask for fences only emits the
# lines it emitted before globs and guides existed. `_INSTALL_REGION` is the
# glob- and guide-aware superset of `_INSTALL_FENCE`, emitted instead of it
# whenever a group has a glob pattern or is a guide.
_FENCE_LOOKUP = """\
proc klt_fence_instance {b member} {
    set inst [$b findInst $member]
    if {$inst != "NULL"} { return $inst }
    # The linked database escapes bus brackets and hierarchy separators.
    # Index these DEF spellings once, only when an exact db name was absent.
    variable klt_fence_escaped
    if {![info exists klt_fence_escaped]} {
        set klt_fence_escaped [dict create]
        foreach candidate [$b getInsts] {
            set raw [$candidate getName]
            set plain [string map [list [format %c 92] ""] $raw]
            if {$plain ne $raw} { dict lappend klt_fence_escaped $plain $candidate }
        }
    }
    if {![dict exists $klt_fence_escaped $member]} { return NULL }
    set hits [dict get $klt_fence_escaped $member]
    if {[llength $hits] != 1} { error "ambiguous instance '$member'" }
    return [lindex $hits 0]
}
"""

_INSTALL_FENCE = """\
proc klt_install_fence {name members x0 y0 x1 y1} {
    set b [ord::get_db_block]
    set core [$b getCoreArea]
    set scale [$b getDbUnitsPerMicron]
    set x0 [expr {max([$core xMin], wide(ceil($x0 * $scale)))}]
    set y0 [expr {max([$core yMin], wide(ceil($y0 * $scale)))}]
    set x1 [expr {min([$core xMax], wide(floor($x1 * $scale)))}]
    set y1 [expr {min([$core yMax], wide(floor($y1 * $scale)))}]
    if {$x1 <= $x0 || $y1 <= $y0} {
        error "placement fence '$name' has no area inside the core"
    }
    set id 0
    while {[$b findRegion klt_fence_$id] != "NULL" ||
           [$b findGroup klt_fence_$id] != "NULL"} {
        incr id
    }
    set region [odb::dbRegion_create $b klt_fence_$id]
    $region setRegionType EXCLUSIVE
    odb::dbBox_create $region $x0 $y0 $x1 $y1
    set group [odb::dbGroup_create $b klt_fence_$id]
    $region addGroup $group
    set area 0
    foreach member $members {
        set inst [klt_fence_instance $b $member]
        if {$inst == "NULL"} {
            error "placement fence '$name' has unknown instance '$member'"
        }
        set master [$inst getMaster]
        if {![$master isCoreAutoPlaceable]} {
            error "placement fence '$name' requires a standard cell for '$member'"
        }
        if {[$inst getGroup] != "NULL" || [$inst getRegion] != "NULL"} {
            error "placement fence '$name' conflicts with a constraint on '$member'"
        }
        if {[$inst isFixed]} {
            set bounds [$inst getBBox]
            if {[$bounds xMin] < $x0 || [$bounds yMin] < $y0 ||
                [$bounds xMax] > $x1 || [$bounds yMax] > $y1} {
                error "placement fence '$name' conflicts with fixed instance '$member'"
            }
        }
        set width [$master getWidth]
        set height [$master getHeight]
        incr area [expr {$width * $height}]
        if {$width > $x1 - $x0 || $height > $y1 - $y0 || $area > ($x1-$x0)*($y1-$y0)} {
            error "placement fence '$name' is too small for its requested cells"
        }
        $group addInst $inst
    }
}"""

# A glob matches the linked instances the way `match_pins` matches DEF names:
# against the names with the backslashes stripped, `[`/`]` literal and a
# backslash matching itself, so both are escaped for Tcl's `string match`.
_INSTALL_REGION = """\
proc klt_fence_members {b kind name pattern} {
    if {[string first "*" $pattern] < 0 && [string first "?" $pattern] < 0} {
        set inst [klt_fence_instance $b $pattern]
        if {$inst == "NULL"} {
            error "placement $kind '$name' has unknown instance '$pattern'"
        }
        return [list $inst]
    }
    set bs [format %c 92]
    set glob [string map [list $bs "$bs$bs" "\\[" "$bs\\["] $pattern]
    set hits {}
    foreach inst [$b getInsts] {
        if {[string match $glob [string map [list $bs ""] [$inst getName]]]} {
            lappend hits $inst
        }
    }
    if {![llength $hits]} {
        error "placement $kind '$name' pattern '$pattern' matches no instance"
    }
    return $hits
}
proc klt_region_cell {inst kind name x0 y0 x1 y1} {
    # Refuse what the region cannot hold; return the cell's width and height.
    set member [$inst getName]
    set master [$inst getMaster]
    if {![$master isCoreAutoPlaceable]} {
        error "placement $kind '$name' requires a standard cell for '$member'"
    }
    if {[$inst isFixed]} {
        set bounds [$inst getBBox]
        if {[$bounds xMin] < $x0 || [$bounds yMin] < $y0 ||
            [$bounds xMax] > $x1 || [$bounds yMax] > $y1} {
            error "placement $kind '$name' conflicts with fixed instance '$member'"
        }
    }
    return [list [$master getWidth] [$master getHeight]]
}
proc klt_install_fence {name members x0 y0 x1 y1 {type EXCLUSIVE}} {
    set b [ord::get_db_block]
    set core [$b getCoreArea]
    set scale [$b getDbUnitsPerMicron]
    set x0 [expr {max([$core xMin], wide(ceil($x0 * $scale)))}]
    set y0 [expr {max([$core yMin], wide(ceil($y0 * $scale)))}]
    set x1 [expr {min([$core xMax], wide(floor($x1 * $scale)))}]
    set y1 [expr {min([$core yMax], wide(floor($y1 * $scale)))}]
    set kind fence
    if {$type ne "EXCLUSIVE"} { set kind guide }
    if {$x1 <= $x0 || $y1 <= $y0} {
        error "placement $kind '$name' has no area inside the core"
    }
    set id 0
    while {[$b findRegion klt_fence_$id] != "NULL" ||
           [$b findGroup klt_fence_$id] != "NULL"} {
        incr id
    }
    set region [odb::dbRegion_create $b klt_fence_$id]
    $region setRegionType $type
    odb::dbBox_create $region $x0 $y0 $x1 $y1
    set group [odb::dbGroup_create $b klt_fence_$id]
    $region addGroup $group
    # An instance belongs to one OpenDB group. Fences are installed before
    # guides, so a fence claims its cells first and a guide leaves such a
    # cell out; two fences naming one cell is an error, as is a foreign
    # constraint. A cell this region already named is simply not repeated.
    variable klt_region_owner
    if {![info exists klt_region_owner]} { set klt_region_owner [dict create] }
    set area 0
    foreach pattern $members {
        foreach inst [klt_fence_members $b $kind $name $pattern] {
            set member [$inst getName]
            if {[dict exists $klt_region_owner $member]} {
                lassign [dict get $klt_region_owner $member] owner_kind owner
                # This region already has the cell, or a fence does and this
                # is a guide: either way it is not added a second time.
                if {$owner eq $name || $kind eq "guide"} { continue }
                set where "in $owner_kind '$owner'"
                error "placement fence '$name': instance '$member' is already $where"
            }
            if {[$inst getGroup] != "NULL" || [$inst getRegion] != "NULL"} {
                error "placement $kind '$name' conflicts with a constraint on '$member'"
            }
            lassign [klt_region_cell $inst $kind $name $x0 $y0 $x1 $y1] width height
            incr area [expr {$width * $height}]
            set fits [expr {$width <= $x1 - $x0 && $height <= $y1 - $y0
                            && $area <= ($x1-$x0)*($y1-$y0)}]
            if {!$fits} {
                error "placement $kind '$name' is too small for its requested cells"
            }
            dict set klt_region_owner $member [list $kind $name]
            $group addInst $inst
        }
    }
}"""


def placement_fence_lines(groups: list[dict[str, Any]] | None) -> list[str]:
    enforced = [group for group in groups or [] if region_kind(group)]
    if not enforced:
        return []
    # Fences first, so a hard region claims a cell before a guide asks for it.
    enforced.sort(key=lambda group: region_kind(group) != FENCE)
    install = _INSTALL_FENCE
    if any(has_glob(group) or region_kind(group) == GUIDE for group in enforced):
        install = _INSTALL_REGION
    lines = [*_FENCE_LOOKUP.splitlines(), *install.splitlines()]
    for group in enforced:
        members = " ".join(
            tcl_literal(name) for name in dict.fromkeys(group["instances"])
        )
        bounds = " ".join(str(value) for value in group["region_um"])
        name = tcl_literal(group["name"])
        command = f"klt_install_fence {name} [list {members}] {bounds}"
        if region_kind(group) == GUIDE:
            command += " SUGGESTED"
        lines.extend(
            [
                f"if {{[catch {{{command}}} reason]}} {{",
                '    puts stderr "Error: $reason"',
                "    exit 1",
                "}",
            ]
        )
    return lines


def fence_failure_context(stage: str, groups: list[dict[str, Any]]) -> str:
    """Identify the requested constraints if an engine placement step fails.

    Guides are left out: they cannot be the reason a placement failed."""
    names = [repr(group["name"]) for group in groups if region_kind(group) == FENCE]
    return (
        f" (placement fences: {', '.join(names)})"
        if names and stage != "floorplan"
        else ""
    )


def checked_fence_reports(
    reports: list[dict[str, Any]] | None,
    groups: list[dict[str, Any]],
    error: type[Exception],
) -> list[dict[str, Any]] | None:
    """Require final DEF evidence for every requested fence member.

    ``matched`` is the DEF-side member count: for exact names it must equal
    the number requested; for a glob it is the expansion itself, so there
    ``within_region`` alone carries the requirement that every pattern
    matched and every matched cell is inside."""
    by_name = {report["name"]: report for report in reports or []}
    for group in groups:
        if region_kind(group) != FENCE:
            continue
        report = by_name.get(group["name"], {})
        exact = not has_glob(group) and report.get("matched") != len(
            set(group["instances"])
        )
        if exact or report.get("within_region") is not True:
            raise error(f"final DEF does not satisfy placement fence {group['name']!r}")
    return reports


def final_group_reports(
    def_path: str | None,
    groups: list[dict[str, Any]],
    error: type[Exception],
    output_dir: str,
    hdl_toplevel: str,
) -> list[dict[str, Any]] | None:
    """The response's ``instance_groups``: every group's DEF-read report, once
    each hard fence is verified against it over the members recorded when it
    was installed; ``None`` without a DEF."""
    if not def_path:
        return None
    members = None
    if any(region_kind(group) == FENCE for group in groups):
        record = os.path.join(output_dir, members_file_name(hdl_toplevel))
        members = read_fence_members(record)
        if members is None:
            raise error("no complete record of the placement fence members")
    reports = read_def_instance_groups(def_path, groups, members)
    return checked_fence_reports(reports, groups, error)
