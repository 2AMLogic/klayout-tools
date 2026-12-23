# Free routing tracks in each macro pin gap (issue #10486). Called after the
# floorplan checkpoint is written: klt_macro_gap_grid empties the design.

# How many of one macro edge's pins the netlist wires. Read before
# klt_macro_gap_grid deletes the nets.
proc klt_macro_gap_wired {index edge instance pins} {
  set inst [[ord::get_db_block] findInst $instance]
  if {$inst eq "NULL"} { error "macro instance $instance is not in the design" }
  set wired 0
  foreach pin $pins {
    set iterm [$inst findITerm $pin]
    if {$iterm eq "NULL"} continue
    set net [$iterm getNet]
    if {$net ne "NULL" && ![$net isSpecial]} { incr wired }
  }
  puts "KLT_MACRO_GAP_WIRED $index $edge $wired"
}

proc klt_macro_gap_grid {} {
  set block [ord::get_db_block]
  # FastRoute needs every pin of a routed net placed, and it charges an
  # unplaced instance's shapes to the GCell at the origin. Only the fixed
  # geometry (macros, power grid, tap cells) decides a gap's capacity.
  foreach net [$block getNets] {
    if {![$net isSpecial]} { odb::dbNet_destroy $net }
  }
  foreach inst [$block getInsts] {
    if {![$inst isPlaced]} { odb::dbInst_destroy $inst }
  }
  # An empty incremental bracket builds FastRoute's adjusted capacity grid
  # without assigning any wire. OpenDB stores the lost tracks as usage.
  global_route -start_incremental
  global_route -end_incremental
}

proc klt_macro_gap_index {lines coordinate} {
  set index 0
  set count [llength $lines]
  while {$index + 1 < $count && [lindex $lines [expr {$index + 1}]] <= $coordinate} {
    incr index
  }
  return $index
}

# One gap: the GCells lying wholly between `low` and `high` (um, or `die` for
# the die boundary on that side), and the free tracks they offer on the
# signal layers running along the gap, at the cross-section between
# `span_low` and `span_high` that offers the fewest.
proc klt_macro_gap_tracks {index horizontal low high span_low span_high} {
  set block [ord::get_db_block]
  set dbu [$block getDbUnitsPerMicron]
  set die [$block getDieArea]
  set grid [$block getGCellGrid]
  if {$horizontal} {
    set across [$grid getGridY]
    set along [$grid getGridX]
    set bounds [list [$die yMin] [$die yMax]]
    set direction HORIZONTAL
  } else {
    set across [$grid getGridX]
    set along [$grid getGridY]
    set bounds [list [$die xMin] [$die xMax]]
    set direction VERTICAL
  }
  set low [expr {$low eq "die" ? [lindex $bounds 0] : round($low * $dbu)}]
  set high [expr {$high eq "die" ? [lindex $bounds 1] : round($high * $dbu)}]
  set cells {}
  set count [llength $across]
  for {set cell 0} {$cell < $count} {incr cell} {
    set next [expr {$cell + 1 < $count ? [lindex $across [expr {$cell + 1}]] : [lindex $bounds 1]}]
    if {[lindex $across $cell] >= $low && $next <= $high} { lappend cells $cell }
  }
  set layers {}
  foreach layer [[ord::get_db_tech] getLayers] {
    set level [$layer getRoutingLevel]
    if {$level >= [$block getMinRoutingLayer] && $level <= [$block getMaxRoutingLayer]
        && $level > 0 && [$layer getDirection] eq $direction} {
      lappend layers $layer
    }
  }
  set first [klt_macro_gap_index $along [expr {round($span_low * $dbu)}]]
  set last [klt_macro_gap_index $along [expr {round($span_high * $dbu)}]]
  set fewest ""
  for {set step $first} {$step <= $last} {incr step} {
    set total 0
    set by_layer {}
    foreach layer $layers {
      set free 0
      foreach cell $cells {
        lassign [expr {$horizontal ? [list $step $cell] : [list $cell $step]}] x y
        set tracks [expr {int([$grid getCapacity $layer $x $y] - [$grid getUsage $layer $x $y])}]
        if {$tracks > 0} { incr free $tracks }
      }
      incr total $free
      lappend by_layer "[$layer getName]=$free"
    }
    if {$fewest eq "" || $total < $fewest} {
      set fewest $total
      set fewest_by_layer $by_layer
    }
  }
  set extent "[expr {double($low) / $dbu}] [expr {double($high) / $dbu}]"
  puts "KLT_MACRO_GAP $index $extent [llength $cells] $fewest $fewest_by_layer"
}
