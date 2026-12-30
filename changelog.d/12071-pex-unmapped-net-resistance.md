- **`klt pex --engine klayout-runset` can leave an unmapped net's series R
  out instead of letting it screen the net's capacitance** (#12071, additive
  — `schema_version` unchanged). On the merged route (`--deck` or
  `--parasitics-file`), a matched net no device terminal of which the
  terminal join could map has kept one lumped `R<net>_plr <net> <net>__kltph`
  between the net's node and the hub holding its ground and coupling
  capacitors (`topology` `shielding`). No signal crosses that R at DC, but in
  AC and transient analysis the capacitors' current does: for a capacitance
  to AC ground, above 1 / (2 π R C) it screens it and the net loads its
  driver as R rather than C (coupled loading also depends on the other end),
  which can be optimistic for stability and delay. The new
  `--unmapped-net-resistance {shielding,unwritten}` picks the form. The
  default is `shielding`, so every existing card form and simulated result is
  unchanged. `unwritten` writes no R and no hub for such a net: the ground
  capacitor and every coupling capacitor that involves it hang on the net's
  own node, each exactly once, and the `series_resistance[]` row reports the
  R as not written (`topology` `"unwritten"`, `written_resistance_ohm` `0`,
  `unwritten_resistance_ohm` the whole R, `hub` the net itself). Nets with
  mapped terminals stay a star either way; port names and order do not
  change. Whenever the screening form has a capacitor behind the R, the new
  `extraction.net_correspondence.shielding_resistance_nets` names those nets
  and a `warnings[]` entry states the AC effect; both are empty or absent
  when there is no such net. A bare `--attach` refuses a form other than the
  submitted one (`resume_fingerprint_mismatch`), and a manifest recording an
  unsupported form is refused (`pex_manifest_invalid`). The flag is refused
  by name on every other route (the curated engine, a plain runset leg,
  `--dry-run`, `--check`); `run_pex` refuses it there, and refuses any other
  value than the two forms, before reading an input. The merged leg also no
  longer counts in `attached_card_count` a coupling capacitor whose curated
  value rounds to zero, so a leg holding only such cards reports
  `parasitics_carried: false`. Its card is still written, so the netlist of
  an already submitted batch run is unchanged and the run can be collected.
  The merged `digital_in_place.boundary_paths.shared_supply_ground.scope`
  text now describes both forms; `klt signoff` still accepts the previous
  text on a merged report saved before this change.
