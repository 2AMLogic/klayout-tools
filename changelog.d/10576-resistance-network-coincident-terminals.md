- **`klt pex --resistance-network` writes nets with coincident card terminals
  or an isolated gate face instead of falling back to the star** (#10576).
  Two card terminals exactly 0 ohm apart, such as neighbouring fingers of a
  parallel GF180 MOS on one diffusion stripe, made the pair matrix degenerate
  and the net kept the legacy star with `singular_system`. They are now
  written on one shared node, and a net that is a single node throughout has
  `resistor_count` `0`. A gate face alone on its conductor (its pairs are all
  `null`) refused the whole net with `pair_resistance_unavailable`. It is now
  left out when the same card terminal has another face on the conductor
  holding the other ports. `pair_resistance_ohm` and the
  `terminals_disconnected` diagnostic still report it. Every other
  disconnected group, including a lone `via@` contact, keeps the star, and no
  JSON field changes name or type.
