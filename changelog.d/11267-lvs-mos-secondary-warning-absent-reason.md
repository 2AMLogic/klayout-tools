- **`klt lvs`: a MOS class's unverified secondary parameters are now named
  in the report, not only listed** (#11267; additive JSON field, no
  `schema_version` bump). `device_parameter_coverage[]` already listed a
  MOS class's `AS`/`AD`/`PS`/`PD` under `not_compared` with
  `reason: "secondary"`, but unlike a resistor's or capacitor's secondary
  geometry they raise no `device.geometry_not_compared` warning (#2461,
  #5653), so `mismatches[]`, `mismatch_count` and `category_counts` said
  nothing about them and nothing in the report said why. A coverage entry
  that has `"secondary"` parameters and no warning now carries
  `warning_absent_reason`: the prose that warning would have carried. It
  names those parameters as NOT verified, states what this run compared
  (so a class `options.compare_parameters` narrowed is never said to have
  compared a parameter the option took out) and says why no `mismatches[]`
  entry is raised for them. It does not offer the warning's remedy, since
  under `reference.form: "subckt-call"` naming the four cannot verify them
  against the schematic's cards. The field is absent from
  resistor/capacitor entries and from a MOS entry with no `"secondary"`
  parameter; `status`, `mismatch_count`, `category_counts` and
  `category_error_counts` are unchanged. A gate that reads only
  `mismatches[]` or `category_counts` still does not see the MOS
  parameters: it must read `device_parameter_coverage[].not_compared`, as
  `docs/cli/lvs.md` now says. `examples/signoff/lvs.json` and
  `examples/design-pipeline/08-lvs.result.json` carry the new field.
