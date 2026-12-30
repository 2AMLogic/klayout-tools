- The scalar-wire workaround for a non-zero SDF `INTERCONNECT` on an internal
  bus bit now covers a vector input fed by a concatenation: move all operands
  from that bus together, and do not `assign` the old bus back from those wires,
  which makes Icarus 13.0 drop the delay without a diagnostic (#12252, #12254).
