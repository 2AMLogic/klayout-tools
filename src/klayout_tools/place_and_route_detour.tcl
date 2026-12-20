# The primary run and its optional retry start from the same CTS checkpoint.
proc klt_has_blocked_edge {} {
  set category [[ord::get_db_block] findMarkerCategory "Global route"]
  if {$category eq "NULL"} { return 0 }
  foreach sub [$category getMarkerCategories] {
    if {[$sub getName] ni {"Horizontal congestion" "Vertical congestion"}} continue
    foreach marker [$sub getMarkers] {
      if {[$marker getTechLayer] eq "NULL"
          && [string match "capacity:0 usage:*" [$marker getComment]]} {
        return 1
      }
    }
  }
  return 0
}

proc klt_primary_route {command} {
  set failed [catch {uplevel 1 $command} message options]
  if {!$failed || $message eq "GRT-0116"} {
    # Older engines without marker queries retain the file-based diagnostic.
    if {![catch klt_has_blocked_edge blocked] && $blocked} {
      puts "KLT_RETRY_BLOCKED_GCELL"
      if {!$failed} { error "Global route uses a fully blocked GCell edge" }
    }
  }
  return -options $options $message
}

proc klt_detour {directory args} {
  # An empty incremental bracket builds FastRoute's adjusted capacity grid
  # on the original CTS database without assigning any wires. OpenDB stores
  # lost tracks as usage. Keep this grid while CUGR replaces the active one.
  global_route -start_incremental
  global_route -end_incremental
  write_db [file join $directory capacity.odb]
  klt_route_detour $directory {*}$args
  puts "KLT_CHECKED_GCELL_DETOUR"
}

proc klt_route_detour {directory args} {
  if {[catch {
    set category [[ord::get_db_block] findMarkerCategory "Global route"]
    if {$category ne "NULL"} { odb::dbMarkerCategory_destroy $category }
    utl::teeStringBegin
    try {
      global_route -use_cugr -verbose {*}$args
    } finally {
      set log [utl::teeStringEnd]
    }
    # CUGR prints the overflow columns for any positive overflow, even
    # when the values round to zero and the integer marker report is empty.
    if {![regexp {GRT-0130\] CUGR congestion report:\n([^\n]+)} $log -> header]
        || ![string match "*Usage (%)*" $header]
        || [string match "*Ovf*" $header]} {
      error "CUGR did not report zero fractional overflow"
    }
    klt_check_detour $directory
  } message options]} {
    puts "KLT_REJECTED_GCELL_DETOUR"
    return -options $options $message
  }
}

proc klt_check_detour {directory} {
  # CUGR can exit zero even with unroutable wires. A fresh, empty marker
  # report is necessary. Verify its actual wires against FastRoute as well.
  set category [[ord::get_db_block] findMarkerCategory "Global route"]
  if {$category eq "NULL" || [$category getMarkerCount] != 0} {
    error "CUGR did not produce a congestion-free detour"
  }
  $category writeTR [file join $directory congestion.rpt]
  set path [file join $directory segments]
  write_global_route_segments $path
  set fd [open $path r]
  set reference [odb::dbDatabase_create]
  try {
    odb::read_db $reference [file join $directory capacity.odb]
    set block [[$reference getChip] getBlock]
    set grid [$block getGCellGrid]
    set active_block [ord::get_db_block]
    set active [$active_block getGCellGrid]
    if {[$grid getGridX] ne [$active getGridX] || [$grid getGridY] ne [$active getGridY]} {
      error "The detour uses a different GCell grid"
    }
    klt_check_wires $fd $grid [$block getTech] $active_block
  } finally {
    odb::dbDatabase_destroy $reference
    close $fd
  }
}

proc klt_check_wires {fd grid tech block} {
  set wires 0
  set signal_range [list [$block getMinRoutingLayer] [$block getMaxRoutingLayer]]
  set clock_range [list [$block getMinLayerForClock] [$block getMaxLayerForClock]]
  # GlobalRouter uses the signal range for leaf clocks.
  set leaf_clock_nets [dict create]
  if {[lindex $clock_range 0] > 0} {
    foreach pin [all_registers -clock_pins] {
      set term [sta::sta_to_db_pin $pin]
      if {$term ne "NULL" && [$term getNet] ne "NULL"} {
        dict set leaf_clock_nets [[$term getNet] getName] 1
      }
    }
  }
  while {[gets $fd net] >= 0} {
    if {$net eq ""} continue
    if {[gets $fd line] < 0 || $line ne "("} { error "Missing segments for $net" }
    set db_net [$block findNet $net]
    if {$db_net eq "NULL"} { error "Missing detour net $net" }
    set range $signal_range
    if {[lindex $clock_range 0] > 0 && [lindex $clock_range 1] > 0
        && [$db_net getSigType] eq "CLOCK" && ![dict exists $leaf_clock_nets $net]} {
      set range $clock_range
      foreach term [$db_net getITerms] {
        if {[[[$term getInst] getMaster] isPad]} {
          set range $signal_range
          break
        }
      }
    }
    while {[gets $fd line] >= 0 && $line ne ")"} {
      incr wires [klt_check_segment $line $net $grid $tech $range]
    }
    if {$line ne ")"} { error "Incomplete segments for $net" }
  }
  if {!$wires} { error "Missing planar detour segments" }
}

proc klt_check_segment {line net grid tech range} {
  set fields [regexp -all -inline {\S+} $line]
  if {[llength $fields] != 6} { error "Malformed detour segment for $net" }
  lassign $fields x0 y0 name x1 y1 end_layer
  if {$x0 == $x1 && $y0 == $y1} { return 0 }
  if {$name ne $end_layer || ($x0 != $x1 && $y0 != $y1)} {
    error "Non-Manhattan detour segment for $net"
  }
  set layer [$tech findLayer $name]
  lassign $range low high
  if {$layer eq "NULL" || [$layer getRoutingLevel] < $low
      || [$layer getRoutingLevel] > $high} {
    error "Detour for $net uses $name outside its routing layer range"
  }
  set x [$grid getXIdx [expr {min($x0, $x1)}]]
  set y [$grid getYIdx [expr {min($y0, $y1)}]]
  set end_x [$grid getXIdx [expr {max($x0, $x1)}]]
  set end_y [$grid getYIdx [expr {max($y0, $y1)}]]
  set horizontal [expr {$x0 != $x1}]
  set direction [expr {$horizontal ? "HORIZONTAL" : "VERTICAL"}]
  if {[$layer getDirection] ne $direction} {
    error "No directional capacity for detour segment on $name"
  }
  while {$x < $end_x || $y < $end_y} {
    if {[$grid getCapacity $layer $x $y] <= [$grid getUsage $layer $x $y]} {
      error "Detour for $net crosses a blocked $name edge at ($x,$y)"
    }
    if {$horizontal} { incr x } else { incr y }
  }
  return 1
}

proc klt_finish_detour {directory recheck} {
  if {[catch {
    if {$recheck} { klt_check_detour $directory }
    if {![design_is_routed -verbose]} { error "Detour left an unrouted net" }
  } message options]} {
    puts "KLT_REJECTED_GCELL_DETOUR"
    return -options $options $message
  }
  puts "KLT_VERIFIED_GCELL_DETOUR"
}
