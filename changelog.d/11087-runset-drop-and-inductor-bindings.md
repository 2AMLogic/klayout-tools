- **`klt lvs`: `reference.ideal_passives` can now drop a value-only passive
  card and bind an ideal `L` on the IHP runsets** (#11087). A schematic-derived
  reference could carry an ideal `R`, `C` or `L` with no layout counterpart --
  an inductor model's series loss resistor -- and an ideal `L` standing for a
  drawn inductor, and the only route to a verdict was a hand-derived native
  reference that the report then bound instead of the schematic file. On
  `klayout-runset` with `sg13g2.lvs` or `sg13cmos5l.lvs`, an entry
  `{"drop": "open"}` or `{"drop": "short"}` now removes the card from the
  staged reference: `"open"` leaves its two nets distinct, `"short"` joins
  them in the circuit that owns the card and nowhere else, keeping a port or
  global name and refusing to join two. Each dropped card is disclosed as one
  warning of a new category, `reference.ideal_passive_dropped`, naming
  circuit, instance, element, nodes, line and treatment; it never changes
  `status`. An entry `{"model": "inductor", "w", "s", "d", "nr_r",
  "substrate"}` (or `inductor3`, plus `tap`) binds an ideal `L` to the
  native card the pinned symbols emit, offered only where the deck and its
  include closure extract the model. The entries are echoed in
  `reference_conversion.ideal_passives` and replayed by `--check --rerun`;
  `environment.reference_sha256` still hashes the caller's file. A malformed
  entry, a drop of a modeled card, an unmatched entry, or an inductor model
  the runset does not extract is a request error (exit 1) before the runset
  launches. Requests without the new shapes are unchanged. Live-verified with
  klayout 0.30.12 on both pinned runsets' `ind_devices/{inductor,inductor3}`
  layouts: every native card rewritten as an ideal `L` behind a dropped
  series resistor compares with the native netlist's device tallies and
  findings.
