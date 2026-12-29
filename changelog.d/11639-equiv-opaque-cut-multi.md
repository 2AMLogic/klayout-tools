- **`klt equiv` cuts several opaque instances in one proof** (issue
  #11639). `request.opaque_cut` took one instance name (issue #10869), so a
  design that instantiated a hard macro more than once could not be proven
  around all of them: every other instance stopped the proof
  (`"inconclusive"`, `opaque_cell_unprovable`). A request may now give a
  non-empty list of flattened instance names, of one declared blackbox or of
  several (`"opaque_cut": ["u_mem_a", "u_rom"]`), on the
  `"yosys-sequential"` engine. Each named instance gets the single cut's
  validation against both elaborated sides -- a missing instance, a
  different module, a differing parameter value and every other refusal
  name the instance and are an error (exit `1`) for the whole request -- and
  one prepared design exposes all of them, so the logic before and after
  every instance is compared under the same-macro assumption. The list is
  read in name order; an empty list, a repeated name or a non-string
  element is refused (exit `1`). A path between two cut macros is checked
  across the selection: an output of one cut macro that reaches another cut
  macro's input through logic or registers is refused as the same
  instance's own feedback is, and a direct macro-to-macro wire is accepted
  only when gold and gate connect the same source instance, port and bit.
  A string keeps its meaning and its report shape (`gold.opaque_cut` /
  `gate.opaque_cut` as `{instance, module, ports, assumes_same_macro}`); a
  list echoes `{instances: [{instance, module, ports}, ...],
  assumes_same_macro}` in name order, and `--format text` lists each
  instance. The whole selection is in the `--resume` fingerprint and in
  cheap `--check`, so a stage record made with another selection is not
  reused and an instance added to or removed from the list reports
  `drifted`. An instance left out of the list still leaves a run it stops
  `"inconclusive"`. New module `equiv_opaque_multi`, registered in
  `import-boundaries.json`. **`schema_version` unchanged.** See
  `docs/cli/equiv.md`, "Proving around one macro or several".
