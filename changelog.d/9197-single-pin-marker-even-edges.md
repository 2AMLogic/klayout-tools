- **`klt place-and-route` stamps unrouted single-pin net-name markers on even
  dbu edges** (#9197, 2026-12-06). The marker `klt extract --def-net-names`
  reads for an unrouted single-pin DEF net was centred on the pin, so a pin
  centre on an even source-dbu coordinate gave it two odd edges -- the one
  thing `klt gen-compose` cannot convert exactly at twice the source dbu,
  which made a gf180mcu block placed-and-routed from a `0.0005` µm DEF
  uncomposable at the family's `0.001` µm stream dbu. The marker is now the
  2 dbu square with even edges nearest the pin centre, still only where
  drawn conductor covers it; where no even-edged box is covered, the box
  centred on the pin is used as before, so no net that resolved before
  becomes unresolved. Marker coordinates in a merged GDS move by at most
  1 dbu; the `def_net_names` response field is unchanged.
