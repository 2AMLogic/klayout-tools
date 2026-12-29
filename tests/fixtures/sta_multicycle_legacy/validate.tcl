set klt_mcp_errors {}
proc klt_mcp_end_objs {klt_sel} {
    set klt_regs {}
    set klt_unclk {}
    foreach klt_c [get_cells -quiet $klt_sel] {
        set klt_seq 0
        set klt_clk 0
        foreach klt_p [get_pins -of_objects $klt_c] {
            if {[get_property $klt_p is_clock]} { set klt_seq 1 }
            if {[llength [get_property $klt_p clocks]] > 0} { set klt_clk 1 }
        }
        if {$klt_seq} {
            if {$klt_clk} { lappend klt_regs $klt_c } else { lappend klt_unclk $klt_c }
        }
    }
    return [list $klt_regs $klt_unclk [get_pins -quiet $klt_sel]]
}
catch {find_timing_paths -path_delay max -group_path_count 1 -endpoint_path_count 1}
foreach {klt_i klt_from klt_thr klt_to} [list 0 ff_fb {} ff_fb 1 ff_fb u_mux/X ff_fb] {
    if {[catch {
        lassign [klt_mcp_end_objs $klt_from] klt_regs klt_unclk klt_pins
        if {[llength $klt_unclk] > 0} {
            error "from unclocked_register [get_full_name [lindex $klt_unclk 0]]"
        }
        if {[llength $klt_regs] == 0 && [llength $klt_pins] == 0} {
            error "from matched_nothing"
        }
        set klt_mcp_from($klt_i) [concat $klt_regs $klt_pins]
        if {$klt_thr ne ""} {
            set klt_mcp_thr($klt_i) [get_pins -quiet $klt_thr]
            if {[llength $klt_mcp_thr($klt_i)] == 0} { error "through matched_nothing" }
        }
        lassign [klt_mcp_end_objs $klt_to] klt_regs klt_unclk klt_pins
        if {[llength $klt_unclk] > 0} {
            error "to unclocked_register [get_full_name [lindex $klt_unclk 0]]"
        }
        if {[llength $klt_regs] == 0 && [llength $klt_pins] == 0} {
            error "to matched_nothing"
        }
        set klt_mcp_to($klt_i) [concat $klt_regs $klt_pins]
        set klt_args [list -from $klt_mcp_from($klt_i) -to $klt_mcp_to($klt_i)]
        if {$klt_thr ne ""} { lappend klt_args -through $klt_mcp_thr($klt_i) }
        foreach klt_side {max min} {
            set klt_paths [find_timing_paths {*}$klt_args -path_delay $klt_side -group_path_count 1 -endpoint_path_count 1]
            if {[llength $klt_paths]} { break }
        }
        if {![llength $klt_paths]} {
            error "no timed path connects the selection"
        }
    } klt_mcp_msg]} {
        lappend klt_mcp_errors [list $klt_i $klt_mcp_msg]
    }
}
puts "===KLT_STA_MCPERR_BEGIN==="
foreach klt_e $klt_mcp_errors {
    puts "MCPERR\t[lindex $klt_e 0]\t[lindex $klt_e 1]"
}
puts "===KLT_STA_MCPERR_END==="
if {[llength $klt_mcp_errors] > 0} {
    exit 3
}
set_multicycle_path 4 -setup -from $klt_mcp_from(0) -to $klt_mcp_to(0) ;# klt mcp 0
set_multicycle_path 3 -hold -from $klt_mcp_from(0) -to $klt_mcp_to(0) ;# klt mcp 0
set_multicycle_path 4 -setup -from $klt_mcp_from(1) -through $klt_mcp_thr(1) -to $klt_mcp_to(1) ;# klt mcp 1
set_multicycle_path 3 -hold -from $klt_mcp_from(1) -through $klt_mcp_thr(1) -to $klt_mcp_to(1) ;# klt mcp 1
