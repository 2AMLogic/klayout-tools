- **`klt lvs`: `reference.source_cards` lets a reference netlist carry independent source cards** (#9183).
  A schematic-derived reference with a bias current source (`I`) or a supply
  voltage source (`V`) used to fail at the read: KLayout's `NetlistSpiceReader`
  rejects the card, so the run exited 1 with an error envelope on stderr and
  produced no report. `request.reference.source_cards`, e.g.
  `{"I": "open", "V": "short"}`, now opts in per element letter: each selected
  card is removed from the reference text before it is read (`"open"` leaves
  its two nets distinct, `"short"` joins them in the circuit that owns the
  card), the file on disk is never modified, and `environment.reference_sha256`
  still hashes the file the schematic flow produced. Each removed card is
  disclosed as a new warning category, `reference.source_card_applied`, naming
  the instance, element letter, nodes, circuit, source line and applied
  treatment; the policy is echoed under `reference_conversion.source_cards` and
  replayed by `klt lvs --check --rerun`. Without the opt-in the read still
  fails, now with a message that names it. `"engine": "klayout"` only, for the
  `plain-element` and `subckt-call` reference forms.
