# Observe file resolution during each sheet load. The same resolver is also
# called for display paths and deck comments, so require a matching new entry
# in xschem's symbol table before recording a file. Embedded definitions
# enter that table without a file resolution.
namespace eval klt_symbol_sources {
    variable active 0
    variable next_slot 0
    variable pending {}
    variable paths {}
}

proc klt_symbol_sources::start_sheet {args} {
    variable active
    variable next_slot
    variable pending
    variable paths
    catch {
        if {[dict exists [info frame -1] proc]} {return}
        if {!$active} {
            trace add execution ::abs_sym_path leave ::klt_symbol_sources::resolved
            set active 1
        }
        set next_slot [xschem get symbols]
        set pending {}
        set paths {}
    }
}

proc klt_symbol_sources::confirm_loads {count} {
    variable next_slot
    variable pending
    variable paths
    for {set slot $next_slot} {$slot < $count} {incr slot} {
        set name [lindex [xschem symbols $slot] 1]
        if {[dict exists $pending $slot $name]} {
            dict set paths [dict get $pending $slot $name] 1
        }
        dict unset pending $slot
    }
    set next_slot $count
}

proc klt_symbol_sources::resolved {command code path op} {
    variable pending
    catch {
        if {[dict exists [info frame -1] proc]} {return}
        set slot [xschem get symbols]
        confirm_loads $slot
        if {$code == 0 && [file isfile $path]} {
            # xschem has already evaluated the name and selected the path.
            dict set pending $slot [lindex $command 1] [file join [pwd] $path]
        }
    }
}

proc klt_symbol_sources::before_spice {report args} {
    variable active
    variable paths
    catch {
        # xschem reads lvs_netlist at startup after defining its Tcl commands,
        # then at the beginning of the top and each nested SPICE export.
        # A Tcl expression on the sheet can also read it via uplevel #0.
        if {[dict exists [info frame -1] proc] || [info commands ::is_xschem_file] eq {}} {return}
        set start ::klt_symbol_sources::start_sheet
        if {[list enter $start] ni [trace info execution ::is_xschem_file]} {
            trace add execution ::is_xschem_file enter $start
        }
        if {!$active} {return}
        trace remove execution ::abs_sym_path leave ::klt_symbol_sources::resolved
        set active 0
        confirm_loads [xschem get symbols]
        if {[dict size $paths] == 0} {return}
        file mkdir [file dirname $report]
        set channel [open $report ab]
        try {
            foreach path [dict keys $paths] {
                chan puts $channel [binary encode hex [encoding convertto utf-8 $path]]
            }
        } finally {
            close $channel
        }
    }
}

# xschem -n calls set_netlist_dir 0 after loading the top sheet, just before
# exporting it. After export it restores the sheet and reloads its generators.
# Inspect the first load: a generator need not emit the same symbol twice.
proc klt_check_loaded_symbols {report args} {
    if {[info level] < 2 || [info level -1] ne {set_netlist_dir 0}} {return}
    trace remove variable ::netlist_dir read [list klt_check_loaded_symbols $report]

    set count [xschem get instances]
    for {set i 0} {$i < $count} {incr i} {
        # Nearly every loaded symbol declares a type, including the placeholder
        # xschem uses for a missing file. A pinless logo is valid too.
        if {[xschem getprop instance_notcl $i cell::type] ne {}} {continue}
        set ignore [xschem getprop instance_notcl $i spice_ignore]
        if {$ignore in {open short} || [string tolower $ignore] in {true yes on} ||
                ([string is digit -strict $ignore] && [string trimleft $ignore 0] ne {})} {continue}
        if {[xschem instance_pins $i] ne {}} {continue}

        # The instance box includes text. The symbol box covers its geometry.
        lassign [xschem instance_bbox $i] _ x1 y1 x2 y2 _ sx1 sy1 sx2 sy2
        if {$x1 != $x2 || $y1 != $y2 || $sx1 != 0 || $sy1 != 0 ||
                $sx2 != 0 || $sy2 != 0} {continue}
        set ref [xschem getprop instance_notcl $i cell::name]
        if {[catch {xschem getprop symbol $ref} props]} {
            # instance_coord returns the evaluated symbol for tcleval references.
            set loaded [lindex [xschem instance_coord $i] 1]
            set props [xschem getprop symbol $loaded]
        }
        if {[string trim $props] ne {}} {continue}

        set name [xschem getprop instance_notcl $i name]
        file mkdir [file dirname $report]
        set f [open $report w]
        fconfigure $f -encoding utf-8 -translation lf
        puts -nonewline $f "$name\u0000$ref"
        close $f
        return
    }
}
