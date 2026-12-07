- **`klt lvs`: `"engine": "klayout-runset"` accepts `reference.source_cards` with `"open"`, so a source-card reference has a route on the PDK-runset path** (#9316).
  A reference that carries an independent source card (a bias `I`, a supply
  `V`) beside devices only the PDK's own LVS deck recognises used to leave
  `klt lvs --engine klayout-runset` no option but a hand-edited copy: the
  engine refused `reference.source_cards` (added for `"klayout"` in #9206)
  with `reference.source_cards is not supported by engine
  'klayout-runset'`, while the curated engine could drop the card but not
  recognise the devices. Both SPICE reference forms now take the opt-in with
  `"open"` only, e.g. `{"I": "open", "V": "open"}`. Each selected card,
  continuation lines included, is removed from the reference text before top
  handling and `subckt-call` conversion; the runset reads a prepared copy in
  the work dir that keeps every other card, the subcircuit ports, the device
  calls and the deck-`DEVICE_LIST` passthrough calls, with relative
  `.include` paths resolved against the original reference's directory. The
  file on disk is never written, so `environment.reference_sha256` still
  hashes what the schematic flow produced and `--check` catches a later
  change to a source value. Each removed card is one
  `reference.source_card_applied` warning with the original file's
  instance, element, nodes, circuit and line; the warnings count in
  `mismatch_count` / `category_counts` and never change `status`, the device
  census or `coverage`. The policy is echoed under
  `reference_conversion.source_cards` and replayed by `--check --rerun`. A
  policy containing `"short"` is an application error (exit 1) raised with
  the engine's other request refusals, before the runset is launched: the
  curated engine applies `"short"` by joining nets in the netlist it parsed
  itself, and here the PDK's own reader owns that parse. When the nodes must
  be joined, the schematic flow should export an LVS reference that
  represents that connectivity. Without the policy nothing changes; a letter
  the reference does not use filters nothing and is still echoed.
