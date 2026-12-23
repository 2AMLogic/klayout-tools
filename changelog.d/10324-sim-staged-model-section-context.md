- **`klt sim` stages a model closure the way ngspice expands it, section by
  section** (#10324). A deck's `.lib <file> <section>` card reads only that
  section, so a relative dependency inside it resolves against the
  directories that corner read before it. The opt-in stager
  (`options.stage_model_inputs`) read every library card of a model file in
  textual order instead, so a section no corner selected put its directory
  on the search list ahead of the selected one: for a `tt`-only request whose
  library also referenced another library from `ss`, the staged job shipped
  the `ss` branch's `inner.cir` and measured -1 mA where the raw deck measured
  -0.5 mA. Each corner's selection is now walked in the engine's order with
  its own search list -- separate corners and an ordered multi-section bundle
  alike -- and every dependency is rewritten the first time a corner reads it,
  so the staged job measures what the raw deck measures. Sections no corner
  selects still ship, read last. A dependency that two corners would resolve
  to different files cannot share one staged copy; that submit is refused by
  name (library, section, file, line and both files) instead of silently
  measuring the wrong circuit for one of them. The netlist's own `.lib`
  directories no longer precede the corner's model cards on that list, since
  the engine expands them after. Fresh and captured batch inputs agree.
