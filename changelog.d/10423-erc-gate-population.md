- **`klt erc` reports say what `gate_count` counts** (#10423). The count is
  of extracted gate nets, not placed transistors, so geometry that joins two
  gate nets lowers it while every gate stays put: two ASAP7 inverters report
  6 gates and 4 `erc.floating_gate` findings, and the same two inverters with
  a filler between them report 4 and 3. A new always-present top-level
  `gate_population` object beside `gate_count` names the unit
  (`"extracted_net"`), the `membership` rule a net qualified under
  (`"positive_gate_layer_area"`, or `"positive_gate_active_overlap_area"`
  when `stackup[0].active_layer` is supplied) and the `gate_layer` /
  `active_layer` that rule read. It is derived from the spec alone: every
  count, finding, status and exit code is unchanged. `--check --rerun` of a
  report written before the field existed still matches; a build that
  predates the field replaying a newer report reads it as drifted, as with
  any cross-build replay. Additive: no `schema_version` bump.
