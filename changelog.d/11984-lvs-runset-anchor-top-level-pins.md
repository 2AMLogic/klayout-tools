- **`klt lvs --engine klayout-runset` can hold top-level pins to their names**
  (#11984). The foundry runset's stock `compare` pairs nets by topology and
  never by pin name, so a circuit with two interchangeable halves -- two
  identical devices whose gate labels are exchanged -- read `match` with the
  two pins crossed in `net_correspondence`. `options.anchor_top_level_pins:
  true`, the `klayout` engine's own option, now runs the runset behind klt's
  include-and-extend comparison wrapper (no foundry file is copied or
  patched): immediately before the foundry compare it binds each top-level
  pin name declared on both sides with `same_nets!`, so the swapped layout
  reads `mismatch` and the intact one `match`, with `status` still the
  foundry compare's own answer. The report carries the `top_level_pin_anchoring`
  block (`enabled`, `anchored_pin_count`) on every `klayout-runset` report, a
  `topology.top_level_pins_anchored` warning listing the pins held, and a
  `topology.top_level_pin_unbound` warning for each pin name declared on both
  sides the wrapper could not bind (an ambiguous name, a repeated-label
  family, a pinless net) -- reported, never silently dropped. `false` is
  accepted; the option is echoed and replayed by `--check --rerun`. Without
  the option `status` is unchanged, but a top-level pin paired with a
  reference pin of another name although both names are declared on both
  sides is disclosed as a `topology.top_level_pins_crossed` warning; a rerun
  of a report committed before this change does not report that disclosure
  as drift.
