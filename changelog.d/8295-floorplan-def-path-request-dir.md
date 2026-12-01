- **`klt place-and-route` resolves a relative `floorplan.def_path` against the request file's own directory** (#8295, 2026-11-30).
  The `def` floorplan method handed the path to OpenROAD verbatim, so it
  resolved against the process working directory instead of the request's
  own directory, unlike `netlist`: a request failed with `ORD-0003` when
  invoked from any other directory, and a same-named DEF in that directory
  was read silently instead of the requested one. An absolute `def_path`
  and every other floorplan method are unchanged.
