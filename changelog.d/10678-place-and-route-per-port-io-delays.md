- **`klt place-and-route` accepts `constraints.input_delays` and
  `constraints.output_delays`** (#10678). The per-port I/O delay maps take
  `klt sta`'s shape and go through its validator, including an entry's
  `clock` naming any `constraints.clocks` port or generated clock, so a
  design whose inputs arrive at different times gets the constraints it is
  signed off with. Every session carries the maps behind `klt sta`'s own
  port check, and a scalar given alongside a map applies only to the ports
  the map leaves out. The additive response fields `input_delays` and
  `output_delays` echo the applied maps, only when the request gave them.
