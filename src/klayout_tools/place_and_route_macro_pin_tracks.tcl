# Routing tracks and checked terminals of each requested macro (issue #10922).
# Read-only, and called after `make_tracks` (the patterns exist) but before
# the macro pin gap probe, which empties the design.

proc klt_pin_track_grid {} {
  set block [ord::get_db_block]
  set tech [ord::get_db_tech]
  puts "KLT_PIN_TRACKS UNITS [$block getDbUnitsPerMicron] [$tech getManufacturingGrid]"
  foreach layer [$tech getLayers] {
    # The router imports neither the tracks nor the pin figures of a
    # LEF58_BACKSIDE layer (`setTracks`, `setMasters`, io.cpp). A build
    # without `isBackside` has no such notion.
    if {![catch {$layer isBackside} backside] && $backside} continue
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

# The router expands a tech via to the bounding box on each of its layers
# at the via's origin (io.cpp, readLib). All coordinates stay in master DBU.
proc klt_pin_track_via {box} {
  lassign [$box getViaXY] x y
  set bounds {}
  foreach part [[$box getTechVia] getBoxes] {
    set layer [[$part getTechLayer] getName]
    set rect [list [expr {$x + [$part xMin]}] [expr {$y + [$part yMin]}] \
                   [expr {$x + [$part xMax]}] [expr {$y + [$part yMax]}]]
    if {[dict exists $bounds $layer]} {
      lassign [dict get $bounds $layer] xl yl xh yh
      lassign $rect a b c d
      set rect [list [expr {min($xl,$a)}] [expr {min($yl,$b)}] \
                     [expr {max($xh,$c)}] [expr {max($yh,$d)}]]
    }
    dict set bounds $layer $rect
  }
  set figures {}
  dict for {layer rect} $bounds { lappend figures $layer {*}$rect }
  return $figures
}

proc klt_pin_track_figures {mterm} {
  set figures {}
  foreach mpin [$mterm getMPins] {
    # getGeometry includes OpenDB's decomposed polygons and imported paths.
    foreach box [$mpin getGeometry] {
      if {[$box isVia]} {
        lappend figures {*}[klt_pin_track_via $box]
      } else {
        lappend figures [[$box getTechLayer] getName] \
          [$box xMin] [$box yMin] [$box xMax] [$box yMax]
      }
    }
  }
  return $figures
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
    if {![$master isBlock]} continue
    foreach iterm [$inst getITerms] {
      set net [$iterm getNet]
      if {$net eq "NULL" || $net eq "" || [$net isSpecial]} continue
      set mterm [$iterm getMTerm]
      set name [$mterm getName]
      if {[catch {klt_pin_track_figures $mterm} figures]} {
        puts "KLT_PIN_TRACKS UNREAD $instance $name"
      } else {
        # Joined, not as a list: Tcl braces a list element holding `[`, `]`
        # or `$`, so layer `M[4]` would print as `{M[4]}` on this line and as
        # `M[4]` on LAYER, and read as a layer without tracks (issue #11350).
        puts "KLT_PIN_TRACKS PIN $instance $name [join $figures]"
      }
    }
  }
}
