- **`klt extract --spef` no longer writes the lumped model's star legs as
  dangling `*RES` stubs** (#11265, 2026-12-27). The default (lumped) parasitic
  model gave every device terminal a `*RES` card from the net's node to an
  internal `<net>:<N>` node that no `*CAP` and no other `*RES` touched, and
  joined every DEF pin to the net through a 0 ohm leg -- so a `*D_NET` block
  read as a wire-resistance model (a large per-net total R, `*RES` cards to
  match) while, electrically, no resistor sat between any pin and any
  capacitor. The terminal-leg cards are omitted (the 0 ohm ones `drop-r`
  produces too); the zero-ohm pin legs, every `*CAP` value and every
  `*D_NET` total are unchanged. The no-device-terminal Gamma-shunt resistor is
  kept -- it is the one lumped-model `*RES` that carries resistance, and it
  sits between the pins' node and the capacitance. A lumped net with device
  terminals now puts its pins, ground capacitance and coupling capacitance
  on one node even when its `hub_net` spelling differs from `net` (a label
  drawn on several nets, renamed by the deck); that block used to hang the
  `*CAP` off a `<net>:2` node nothing else referenced. `--distributed-rc`
  ladders, the JSON `parasitics` block, the SPICE netlist and `klt sta`'s
  reading of the lumped SPEF (wire load, no pin-to-pin wire delay) are
  unchanged. Documented in [`docs/cli/extract.md`](docs/cli/extract.md)'s
  "SPEF export" section; regenerate a stored SPEF to drop the stubs.
