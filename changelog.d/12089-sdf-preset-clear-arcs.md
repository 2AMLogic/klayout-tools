- **`klt sta` `sdf_preset_clear_arcs` and `klt place-and-route`
  `post_route_sdf_preset_clear_arcs` write real set/reset delays to the SDF**
  (#12089). OpenSTA disables preset/clear arcs, so both exports write
  `IOPATH RN Q`, `IOPATH RESET_B Q` and the like as `0.000`, and a gate-level
  run annotated from the file applies no set/reset delay. The opt-in writes the
  characterised values. The arcs are enabled only around `write_sdf`, after
  every report, so timing results are unchanged. With the field omitted the
  generated Tcl is as before, and the default zero arcs are now documented.
