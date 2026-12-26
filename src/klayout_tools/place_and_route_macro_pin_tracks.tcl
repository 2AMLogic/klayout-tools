# Routing tracks and checked terminals of each requested macro (issue #10922).
# Read-only, and called after `make_tracks` (the patterns exist) but before
# the macro pin gap probe, which empties the design.

proc klt_pin_track_grid {} {
  set block [ord::get_db_block]
  set tech [ord::get_db_tech]
  puts "KLT_PIN_TRACKS UNITS [$block getDbUnitsPerMicron] [$tech getManufacturingGrid]"
  foreach layer [$tech getLayers] {
    set grid [$block findTrackGrid $layer]
    if {$grid eq "NULL" || $grid eq ""} continue
    set unidirectional [expr {[$layer getNumMasks] > 1 || [$layer isRectOnly]}]
    puts "KLT_PIN_TRACKS LAYER [$layer getName] [$layer getDirection] $unidirectional"
    for {set i 0} {$i < [$grid getNumGridPatternsX]} {incr i} {
      lassign [$grid getGridPatternX $i] origin count step
      puts "KLT_PIN_TRACKS PATTERN [$layer getName] X $origin $count $step"
    }
    for {set i 0} {$i < [$grid getNumGridPatternsY]} {incr i} {
      lassign [$grid getGridPatternY $i] origin count step
      puts "KLT_PIN_TRACKS PATTERN [$layer getName] Y $origin $count $step"
    }
  }
}

# The detailed router checks a terminal only when its master is a BLOCK and
# its net is not special (`checkPins`, io_parser_helper.cpp). OpenDB is asked
# for both, so the report's population is the router's own.
proc klt_pin_track_terms {instances} {
  set block [ord::get_db_block]
  foreach instance $instances {
    set inst [$block findInst $instance]
    if {$inst eq "NULL" || $inst eq ""} {
      puts "KLT_PIN_TRACKS MISSING $instance"
      continue
    }
    set master [$inst getMaster]
    # getLocation is the placed footprint's lower left. getOrigin is the
    # translation of master-local geometry after orientation, including LEF ORIGIN.
    puts "KLT_PIN_TRACKS INSTANCE $instance [$master getName] [$master getType] [$master isBlock] [$inst getLocation] [$inst getOrient] [$inst getOrigin]"
    foreach iterm [$inst getITerms] {
      set net [$iterm getNet]
      set checked 0
      if {$net ne "NULL" && $net ne "" && ![$net isSpecial]} { set checked 1 }
      puts "KLT_PIN_TRACKS TERM $instance [[$iterm getMTerm] getName] $checked"
    }
  }
}
