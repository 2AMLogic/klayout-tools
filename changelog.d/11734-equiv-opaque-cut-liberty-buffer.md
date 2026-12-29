- **`klt equiv` says when an `opaque_cut` read a Liberty buffer as a wire**
  (issue #11734). A Liberty cell whose `function` passes its input through
  (`"A"`), on a macro's own feedback or on a macro-to-macro wire, was treated
  as an `assign`: the report said `"equivalent"` with empty `diagnostics`,
  although a physical buffer does not pass a released (`z`) macro output
  through as `z`. The wiring is still accepted and `status` does not change,
  so post-layout cuts keep working. The report now carries a warning-severity
  `opaque_cut_liberty_buffer_assumed_wire` diagnostic for each side, instance
  and input port wired that way, naming the affected bits, on fresh and
  `--resume` runs alike. A plain `assign`, and a Liberty buffer anywhere else,
  add nothing. A consumer that expects `diagnostics` to be empty on a clean
  run will see the new entry, and `--check --rerun` of an affected report
  saved by an earlier release reports it as drift. No request field, report
  field or `schema_version` changes. See `docs/cli/equiv.md`, "What a macro
  output may be".
