- **`klt lvs` pairs ports joined only by a wire by their pin names** (#12104).
  Under top-level pin anchoring, a reference net with no device on it (`assign
  out = in;`) is compared by its set of pin names. A layout that leaves such a
  wire open or swaps two of them now reports `mismatch` with a `pin.grouping`
  error (it could report `match`), and one carrying both labels of a wire on one
  net now matches (it reported `mismatch`). Names too few to decide are
  disclosed as `pin.grouping_unchecked`. New `klt extract` SPICE exports carry
  the selected port-label evidence for the same check. `engine: "klayout"` only.
