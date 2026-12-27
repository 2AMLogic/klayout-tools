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
  sits between the pins' node and the capacitance. The writer uses each
  lumped island's primary node for its pins and capacitance when it has
  device terminals, even when rendering a finished report with a different
  `hub_net` spelling. The CLI writes SPEF before the deck resolves those
  spellings. Same-labelled lumped islands now get distinct internal nodes,
  fixing coupling cards that the CLI used to write with the same endpoint
  on both sides. The distributed ladder, JSON `parasitics` block and SPICE
  netlist keep their existing models. The lumped SPEF continues to model
  wire load for `klt sta` without pin-to-pin wire delay. See
  [`docs/cli/extract.md`](docs/cli/extract.md) for SPEF export details.
