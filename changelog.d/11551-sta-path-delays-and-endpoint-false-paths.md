- **`klt sta` bounds a path between two named ends and cuts a port's paths
  to selected endpoints only** (#11551). The new `constraints.path_delays`
  list applies an absolute `set_max_delay` / `set_min_delay` bound (ns) to a
  register-to-register or port-to-register selection, with
  `ignore_clock_latency` for the data-path-only bound a clock-domain
  crossing needs; each corner reports the selected paths' worst setup and
  hold slack under the bound. The new `constraints.false_paths` list cuts
  only the paths between two named ends -- a reset timed in one domain and
  argued in another -- where `false_path_from` cut every path the port
  launches. Both take the `multicycle_paths` selector keys, resolve a
  register through its instance alone, reject a selector that matches
  nothing or a selection no timed path runs through with an error naming
  the entry, and are echoed only when given; a request using neither
  generates the previous Tcl byte for byte. `klt place-and-route`'s
  multicycle validation now words its "no timed path" rejection the same,
  longer way.
