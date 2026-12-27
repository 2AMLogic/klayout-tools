- **`klt sim` diagnoses `options.save_vectors` entries ngspice did not
  resolve** (#11331). ngspice never checks a `save` card: a selector it
  cannot name is dropped from the saved set without a log line, or — for a
  device parameter, when another one resolved — kept as a zero-filled
  `dims=0` column. With `options.waveforms` the corner then passed with
  `engine_exit_code: 0` and no diagnostic, shipping an ordinary-looking zero
  column (`@x1.m1[id]` for a subcircuit device) or silently omitting the
  requested signal (`i(x1.vsense)` for a subcircuit source). Once the corner
  is graded, klt reads the rawfile's `Variables:` table and emits one
  `severity: "warning"`, `code: "save_vector_unresolved"` diagnostic per
  form, naming the entries and the native spellings to check against
  (`@m.x1.m1[id]`, `i(v.x1.vsense)` inside a subcircuit; `@m1[id]`,
  `i(vdrive)` at the top level). A device parameter nothing else resolved
  beside makes ngspice refuse the whole-plot `write` instead; the log's own
  `checkvalid` operand is named then. A genuinely zero-valued vector carries
  no `dims=0` and is never reported; only the caller's explicit entries are
  checked (not the class keywords `all`/`allv`/`alli`), and under
  `options.waveform_vectors` a missing column is reported only when the
  selection covers the entry. The `docs/cli/sim.md` guide now separates the
  operand `save` takes from the rawfile column label and the `write` operand. Measurements, `status` and the `waveform.raw.json` shape are
  unchanged, and the warning is attached with or without
  `options.keep_artifacts`. Naming the code in `options.fail_on_diagnostic`
  is an application error, like the other emitted-only records.
