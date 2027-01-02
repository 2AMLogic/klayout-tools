- **`klt extract --def-pins` promotes a port whose DEF record is named
  differently from its net, and `klt lvs` reports how the DEF ports landed**
  (#12590; additive -- a new optional `def_pin_promotion.pin_names`, a new
  optional `def_pin_promotion` on the `klt lvs` report, no `schema_version`
  bump). A record `- out + NET u.out` declared only `u.out`, so the pad a
  DEF->GDS merge labels `out` was kept internal: the port vanished from the
  `.SUBCKT`, and inline `klt lvs` reported `match` with `OUT` unanchored and
  listed under `pin_set_difference.reference_only_pins`. Both names are now
  spellings of the one declaration, for `klt extract --def-pins`, `klt pex
  --def-pins` and `layout.def_pins` alike. The pad is promoted under the name
  it carries and the declaration counts once, whichever spellings a conductor
  has. The declared set, the `def_pins` echo, `def_pin_promotion.unmatched`
  and the post-route SPEF port list stay keyed by net name, and
  `--rename-declared-pins` still renames to net names only.
  `def_pin_promotion` gains `pin_names` (`{net name: [record names]}`) only
  when the DEF has such a record, so every other report is unchanged;
  `klt extract --check --rerun` reads it back. An inline-extraction `klt lvs`
  report with `layout.def_pins` now carries the extraction's
  `def_pin_promotion` block, so a declared port that reached neither circuit
  is named in structured JSON while `status` stays `match` (the compare reads
  only the two circuits). A run resumed with `options.resume_extract` reports
  the retained block; a checkpoint written with `layout.def_pins` by an
  earlier build is not resumed and the layout is extracted again. See
  `docs/cli/extract.md`, "DEF-derived declared pins", and `docs/cli/lvs.md`,
  "DEF ports the compare cannot see".
