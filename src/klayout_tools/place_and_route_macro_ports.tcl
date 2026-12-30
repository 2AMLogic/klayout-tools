# Resolve both ends on the linked design, before placing the requested macros.
proc klt_macro_contact {port instance pin edge_ports} {
  set where "io.macro_pins port '$port' at '$instance/$pin'"
  set block [ord::get_db_block]
  set bterm [$block findBTerm $port]
  if {$bterm eq "NULL"} { error "$where: unknown top-level port" }
  # Edge patterns were resolved by the same PPL parser as set_io_pin_constraint.
  if {$bterm in $edge_ports} {
    error "$where: port also has an io.pin_constraints edge"
  }
  set inst [$block findInst $instance]
  if {$inst eq "NULL" || ![[$inst getMaster] isBlock]} {
    error "$where: expected a logical hard macro instance"
  }
  set iterm [$inst findITerm $pin]
  if {$iterm eq "NULL"} { error "$where: unknown macro pin" }
  set net [$bterm getNet]
  if {$net eq "NULL" || [$iterm getNet] ne $net} {
    error "$where: port and pin must be on the same logical net"
  }
  if {[$net getSigType] ne "SIGNAL" || [[$iterm getMTerm] getSigType] ne "SIGNAL"} {
    error "$where: expected a signal pin on a signal net"
  }
  if {[llength [$net getBTerms]] != 1 || [llength [$net getITerms]] != 1} {
    error "$where: net must contain exactly one top-level port and one instance pin"
  }
  return [list $bterm $iterm $where]
}

proc klt_fix_macro_port {bterm iterm where} {
  # getGeometries applies the placed instance transform in database units.
  foreach shape [$iterm getGeometries] {
    lassign $shape layer rect
    if {$layer eq "NULL" || [$layer getType] ne "ROUTING"} continue
    if {[$rect xMin] >= [$rect xMax] || [$rect yMin] >= [$rect yMax]} continue
    set bpin [odb::dbBPin_create $bterm]
    odb::dbBox_create $bpin $layer [$rect xMin] [$rect yMin] [$rect xMax] [$rect yMax]
    $bpin setPlacementStatus FIRM
    # Keep timing repair from buffering the direct port-to-macro connection.
    [$bterm getNet] setDoNotTouch 1
    return
  }
  error "$where: no positive-area routing-layer pin geometry"
}
