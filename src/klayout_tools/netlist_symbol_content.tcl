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
