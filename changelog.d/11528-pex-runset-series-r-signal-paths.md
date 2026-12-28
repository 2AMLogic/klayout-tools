- **`klt pex --engine klayout-runset` puts the merged leg's series R into
  signal paths** (#11528, additive — `schema_version` unchanged). On the
  merged route (`--deck` or `--parasitics-file`), a matched net's curated
  star is now carried onto the runset devices: a terminal-join pairs a
  curated `(device, terminal)` with a runset one only when both carry the
  same terminal name, the devices declare the same terminal set and agree on
  every terminal whose net the correspondence matched, and only a pairing
  unique on both sides is used. Each mapped terminal moves to
  `<net>__kltt<i>` with `R<net>_plt<i>` back to the net — the hub, where the
  port, the ground capacitor and the coupling capacitors stay — carrying the
  curated star's own per-terminal value, so extracted R now sits between a
  driver drain and a receiver gate. A terminal that cannot be mapped
  unambiguously is never guessed: it stays on the hub and is listed with its
  net, device and reason; a net with no mappable terminal keeps the former
  lumped form (`R<net>_plr <net> <net>__kltph`, shielding only). The new
  `extraction.net_correspondence.series_resistance[]` says per matched net
  which form was written (`topology`), the legs, the terminals left on the
  hub and the R left out; `extraction.model.resistance` is now the merged
  leg's own statement (contact and via resistance not included; it no longer
  points at `cut_landings[]`), and `digital_in_place.boundary_paths.shared_supply_ground.scope`
  describes the star. Simulated results on this route change accordingly;
  port names and order do not.
