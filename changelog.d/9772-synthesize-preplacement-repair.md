- **`klt synthesize` can repair electrical violations before placement** (#9772).
  Set `"preplacement_repair": {"enabled": true}` to buffer and resize nets
  that exceed the mapping Liberty's max-capacitance or max-slew limits.
  A fresh OpenROAD session verifies the flat netlist before synthesis reports
  its path. Clean designs skip repair and keep their mapped netlist. Repair
  honors the request's `constraints.dont_use`, so it never inserts or sizes
  to an excluded cell.
