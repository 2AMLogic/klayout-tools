- `klt netlist --black-box NAME` keeps calls to an externally supplied child
  and omits its definition when generating or checking a local SPICE deck.
  Repeat the option for each child cell supplied by a separate netlist (#11918).
