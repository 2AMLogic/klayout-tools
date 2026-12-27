# Same-layer stubs into boundary macro P/G pins (issue #11122), run after
# pdngen. Coordinates are database units; a rectangle is {x1 y1 x2 y2}.

proc klt_pg_box {box} {
  list [$box xMin] [$box yMin] [$box xMax] [$box yMax]
}

proc klt_pg_shift {rect dx dy} {
  lassign $rect x1 y1 x2 y2
  list [expr {$x1 + $dx}] [expr {$y1 + $dy}] [expr {$x2 + $dx}] [expr {$y2 + $dy}]
}

# A master-local rectangle where `inst` places it.
proc klt_pg_place {inst rect} {
  set w [[$inst getMaster] getWidth]
  set h [[$inst getMaster] getHeight]
  lassign $rect a b c d
  switch -- [$inst getOrient] {
    R0 { set p [list $a $b $c $d] }
    R90 { set p [list [expr {$h - $d}] $a [expr {$h - $b}] $c] }
    R180 { set p [list [expr {$w - $c}] [expr {$h - $d}] [expr {$w - $a}] [expr {$h - $b}]] }
    R270 { set p [list $b [expr {$w - $c}] $d [expr {$w - $a}]] }
    MX { set p [list $a [expr {$h - $d}] $c [expr {$h - $b}]] }
    MY { set p [list [expr {$w - $c}] $b [expr {$w - $a}] $d] }
    MXR90 { set p [list $b $a $d $c] }
    MYR90 { set p [list [expr {$h - $d}] [expr {$w - $c}] [expr {$h - $b}] [expr {$w - $a}]] }
  }
  set origin [$inst getBBox]
  klt_pg_shift $p [$origin xMin] [$origin yMin]
}

# Every shape on `layer`, as {net owner description rect}: `net` is "" for a
# shape on no net, `owner` the instance that carries it. Only special-net
# wiring has owner "": a stub may start at it, or count as already connected.
proc klt_pg_shapes {block layer} {
  set name [$layer getName]
  set shapes {}
  foreach net [$block getNets] {
    set net_name [$net getName]
    set label "net $net_name"
    foreach swire [$net getSWires] {
      foreach box [$swire getWires] {
        if {[$box isVia]} {
          # A via stack passes through this layer as a pad.
          lassign [$box getViaXY] x y
          set via [$box getBlockVia]
          if {$via eq "NULL"} { set via [$box getTechVia] }
          foreach pad [$via getBoxes] {
            if {[[$pad getTechLayer] getName] ne $name} continue
            set rect [klt_pg_shift [klt_pg_box $pad] $x $y]
            lappend shapes [list $net_name "" $label $rect]
          }
        } elseif {[[$box getTechLayer] getName] eq $name} {
          lappend shapes [list $net_name "" $label [klt_pg_box $box]]
        }
      }
    }
  }
  foreach inst [$block getInsts] {
    if {![$inst isPlaced]} continue
    set owner [$inst getName]
    foreach obs [[$inst getMaster] getObstructions] {
      if {[[$obs getTechLayer] getName] ne $name} continue
      set rect [klt_pg_place $inst [klt_pg_box $obs]]
      lappend shapes [list "" $owner "an obstruction of instance $owner" $rect]
    }
    foreach iterm [$inst getITerms] {
      set net [$iterm getNet]
      set net_name [expr {$net eq "NULL" ? "" : [$net getName]}]
      foreach shape [$iterm getGeometries] {
        lassign $shape pin_layer rect
        if {[$pin_layer getName] ne $name} continue
        lappend shapes [list $net_name $owner "a pin of instance $owner" [klt_pg_box $rect]]
      }
    }
  }
  foreach obs [$block getObstructions] {
    set box [$obs getBBox]
    if {[[$box getTechLayer] getName] ne $name} continue
    lappend shapes [list "" "" "a routing obstruction" [klt_pg_box $box]]
  }
  foreach bterm [$block getBTerms] {
    set net_name [[$bterm getNet] getName]
    foreach bpin [$bterm getBPins] {
      foreach box [$bpin getBoxes] {
        if {[[$box getTechLayer] getName] ne $name} continue
        # A top-level pin may stand alone, so it is not grid wiring. The
        # owner has spaces, which no netlist instance name has.
        set label "top-level pin [$bterm getName]"
        lappend shapes [list $net_name "a top-level pin" $label [klt_pg_box $box]]
      }
    }
  }
  return $shapes
}

# Maps a rectangle into the frame where `side` faces -x; `klt_pg_unframe`
# maps it back.
proc klt_pg_frame {side rect} {
  lassign $rect x1 y1 x2 y2
  switch -- $side {
    west { return $rect }
    east { return [list [expr {-$x2}] $y1 [expr {-$x1}] $y2] }
    south { return [list $y1 $x1 $y2 $x2] }
    north { return [list [expr {-$y2}] $x1 [expr {-$y1}] $x2] }
  }
}

proc klt_pg_unframe {side rect} {
  if {$side ne "north"} { return [klt_pg_frame $side $rect] }
  lassign $rect x1 y1 x2 y2
  list $y1 [expr {-$x2}] $y2 [expr {-$x1}]
}

# Overlap or a shared edge; a corner touch is no connection.
proc klt_pg_touches {a b} {
  set w [expr {min([lindex $a 2], [lindex $b 2]) - max([lindex $a 0], [lindex $b 0])}]
  set h [expr {min([lindex $a 3], [lindex $b 3]) - max([lindex $a 1], [lindex $b 1])}]
  expr {$w >= 0 && $h >= 0 && ($w > 0 || $h > 0)}
}

proc klt_pg_spacing {layer width length} {
  set spacing [$layer getSpacing]
  if {[$layer hasV55SpacingRules]} {
    set spacing [expr {max($spacing, [$layer findV55Spacing $width $length])}]
  }
  if {[$layer hasTwoWidthsSpacingRules]} {
    set spacing [expr {max($spacing, [$layer findTwSpacing $width $width $length])}]
  }
  return $spacing
}

# What stands within spacing of `stub`, or "" when it is clear. The pin's own
# macro is exempt: the stub only leaves its footprint.
proc klt_pg_blocker {layer shapes stub net own} {
  lassign $stub x1 y1 x2 y2
  set length [expr {max($x2 - $x1, $y2 - $y1)}]
  set width [expr {min($x2 - $x1, $y2 - $y1)}]
  foreach shape $shapes {
    lassign $shape other owner label rect
    if {$other eq $net || $owner eq $own} continue
    lassign $rect a b c d
    set gap [klt_pg_spacing $layer [expr {max($width, min($c - $a, $d - $b))}] $length]
    if {$a - $gap < $x2 && $c + $gap > $x1 && $b - $gap < $y2 && $d + $gap > $y1} {
      return $label
    }
  }
  return ""
}

# Straight stubs from each boundary edge of `pin_rect` to a same-net wiring
# shape in front of it, as {length stub}.
proc klt_pg_candidates {pin_rect footprint shapes net min_width} {
  set found {}
  foreach side {west east south north} {
    lassign [klt_pg_frame $side $pin_rect] px1 py1 px2 py2
    if {$px1 != [lindex [klt_pg_frame $side $footprint] 0]} continue
    foreach shape $shapes {
      lassign $shape other owner label rect
      if {$other ne $net || $owner ne ""} continue
      lassign [klt_pg_frame $side $rect] tx1 ty1 tx2 ty2
      if {$tx1 >= $px1 || min($py2, $ty2) - max($py1, $ty1) < $min_width} continue
      set near [expr {min($tx2, $px1)}]
      set depth [expr {max($py2 - $py1, $min_width)}]
      set stub [list [expr {max($tx1, $near - $depth)}] $py1 $px1 $py2]
      lappend found [list [expr {$px1 - $near}] [klt_pg_unframe $side $stub]]
    }
  }
  return $found
}

# Whether a standard cell draws on `layer`, so that a cell placed under a stub
# could short to it.
proc klt_pg_cells_draw_on {layer} {
  set name [$layer getName]
  foreach lib [[ord::get_db] getLibs] {
    foreach master [$lib getMasters] {
      if {![string match CORE* [$master getType]]} continue
      foreach obs [$master getObstructions] {
        if {[[$obs getTechLayer] getName] eq $name} { return 1 }
      }
      foreach mterm [$master getMTerms] {
        foreach mpin [$mterm getMPins] {
          foreach box [$mpin getGeometry] {
            if {[[$box getTechLayer] getName] eq $name} { return 1 }
          }
        }
      }
    }
  }
  return 0
}

proc klt_pg_result {instance pin outcome net {layer ""} {rect {}} {reason ""}} {
  set coords [list "" "" "" ""]
  if {[llength $rect]} {
    set dbu [[ord::get_db_block] getDbUnitsPerMicron]
    set coords [lmap value $rect {expr {double($value) / $dbu}}]
  }
  puts "KLT_PG_STUB\t$instance\t$pin\t$outcome\t$net\t$layer\t[join $coords \t]\t$reason"
}

# Connect one macro supply pin, drawing at most one stub. `cache` holds each
# layer's shapes until a stub changes them.
proc klt_pg_connect {block cache_name instance pin} {
  upvar 1 $cache_name cache
  set inst [$block findInst $instance]
  set iterm [expr {$inst eq "NULL" ? "NULL" : [$inst findITerm $pin]}]
  if {$iterm eq "NULL"} {
    klt_pg_result $instance $pin failed "" "" {} "the design has no such instance pin"
    return
  }
  set net [$iterm getNet]
  if {$net eq "NULL"} {
    klt_pg_result $instance $pin failed "" "" {} "the pin is on no net"
    return
  }
  set net_name [$net getName]
  set box [$inst getBBox]
  set footprint [klt_pg_box $box]
  set candidates {}
  set layers {}
  foreach shape [$iterm getGeometries] {
    lassign $shape layer rect
    set pin_rect [klt_pg_box $rect]
    set key [$layer getName]
    if {![dict exists $cache $key]} { dict set cache $key [klt_pg_shapes $block $layer] }
    set shapes [dict get $cache $key]
    foreach other $shapes {
      lassign $other other_net owner label other_rect
      if {$other_net eq $net_name && $owner eq "" && [klt_pg_touches $pin_rect $other_rect]} {
        klt_pg_result $instance $pin already_connected $net_name [$layer getName]
        return
      }
    }
    set min_width [$layer getMinWidth]
    if {$min_width == 0} { set min_width [$layer getWidth] }
    lassign $pin_rect x1 y1 x2 y2
    lappend layers [$layer getName]
    if {min($x2 - $x1, $y2 - $y1) < $min_width} continue
    foreach found [klt_pg_candidates $pin_rect $footprint $shapes $net_name $min_width] {
      lappend candidates [list {*}$found $layer $shapes]
    }
  }
  set layers [join [lsort -unique $layers] ,]
  if {![llength $candidates]} {
    klt_pg_result $instance $pin failed $net_name $layers {} \
      "no wiring of the pin's net on $layers lies straight out from a boundary edge of the pin"
    return
  }
  set reason ""
  foreach candidate [lsort -integer -index 0 $candidates] {
    lassign $candidate length stub layer shapes
    set blocker [klt_pg_blocker $layer $shapes $stub $net_name $instance]
    if {$blocker ne ""} {
      if {$reason eq ""} {
        set reason "the path on [$layer getName] is blocked by $blocker"
      }
      continue
    }
    set swire [lindex [$net getSWires] 0]
    if {$swire eq ""} { set swire [odb::dbSWire_create $net ROUTED] }
    lassign $stub x1 y1 x2 y2
    odb::dbSBox_create $swire $layer $x1 $y1 $x2 $y2 BLOCKWIRE
    set cache [dict create]
    if {[klt_pg_cells_draw_on $layer]} {
      odb::dbBlockage_create $block $x1 $y1 $x2 $y2
    }
    klt_pg_result $instance $pin drawn $net_name [$layer getName] $stub
    return
  }
  klt_pg_result $instance $pin failed $net_name $layers {} $reason
}

proc klt_pg_stubs {requests} {
  set block [ord::get_db_block]
  set cache [dict create]
  foreach {instance pin} $requests {
    klt_pg_connect $block cache $instance $pin
  }
}
