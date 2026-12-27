"""The Tcl procs of the inserted-repeater audit (issue #11303):
``klt_fence_bind`` and ``klt_fence_dump``. They classify a repeater as
:mod:`klayout_tools.place_and_route_fence_audit` does when it reads the
dumped model back."""

AUDIT_TCL = """\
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
    if {$count != 2 || $input eq "" || $output eq ""} { return "" }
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
        foreach term [$net getBTerms] {
            # An output port is an external load: "" is never a member.
            if {[$term getIoType] ne "INPUT"} { lappend fanout {} }
        }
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
    # The instances a repeater drives, traced through repeaters, with "" for
    # a top-level port.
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
    # as one Tcl list per line, then every top-level port and, to tell a whole
    # model from a truncated one, the number of lines before it.
    set block [ord::get_db_block]
    set records [list [list units [$block getDbUnitsPerMicron]]]
    foreach inst [$block getInsts] {
        set group [$inst getGroup]
        set name [$inst getName]
        lassign [$inst getLocation] x y
        lappend records [list inst $name [[$inst getMaster] getName] $x $y \
            [$inst getSourceType] \
            [expr {$group eq "NULL" ? "" : [$group getName]}] [$inst isPlaced]]
        foreach iterm [$inst getITerms] {
            set net [$iterm getNet]
            if {$net eq "NULL"} { continue }
            set sig [$iterm getSigType]
            if {$sig eq "POWER" || $sig eq "GROUND"} { continue }
            lappend records [list pin $name [[$iterm getMTerm] getName] \
                [$iterm getIoType] $sig [$net getName]]
        }
    }
    foreach term [$block getBTerms] {
        set net [$term getNet]
        if {$net eq "NULL"} { continue }
        lappend records [list port [$term getName] [$term getIoType] [$net getName]]
    }
    lappend records [list end [llength $records]]
    set handle [open $path w]
    puts $handle [join $records \\n]
    close $handle
}"""
