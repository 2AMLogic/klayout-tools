- **`klt sta` reports load, capacitance, slew and every violating pin of the
  nets a request selects** (#11998). A timing path gives these only for the
  pins it goes through and `electrical_checks` names one worst pin, so the
  branch of a buffered net with the largest load or transition could be in
  neither. The new `verilog`-mode request field `constraints.report_nets` takes
  a list of `{"pin": <driver pin>}` / `{"net": <net>}` selections; each corner
  then carries `net_electrical`, one result per selection in request order:
  driver pin and net, load count, capacitance in pF, worst rise and fall slew
  with their pins, and every `max_capacitance` / `max_transition` violator with
  its value and limit. A name that matches nothing, a pin with no limit, an
  ideal-clock or constant pin and an unreadable answer each have their own
  outcome and are never reported as `0` or as an empty violator list alone.
  Requests without the field generate the previous Tcl byte for byte.
