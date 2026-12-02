- **`klt lvs --engine klayout-runset` gains an opt-in name-binding overlay
  for `layout.abstract_cells`: `options.abstract_cell_name_binding`**
  (#8560, 2026-12-02, additive — `klt lvs` `schema_version` unchanged):
  the boundary-only `abstract_cells` verdict of #8427 runs the foundry
  runset's own compare, which binds no net names, so a die-side swap of two
  labelled pad pins landing on otherwise-equivalent parent nets reported
  `match`. With `options.abstract_cell_name_binding: true`, klt generates a
  wrapper that overrides the engine's `compare`, binds every labelled parent
  net a selected instance's CDL port connects to with `same_nets!` (by parent
  circuit and net name, deduplicated across repeated and transformed
  instances; the substrate port and nets no selected instance reaches are
  never bound), and includes the foundry runset by absolute path — nothing
  is copied, patched or vendored, and the deck and its rule decks stay
  byte-identical. Measured on KLayout 0.30.12 with the pinned GF180 deck
  (`09a4f1f1a6fe1fc1`) and the `gf180mcu_fd_io__asig_5p0` IO pad: the
  equal-load VDD/VSS swap gives `mismatch` with the overlay and `match`
  without; the intact and open controls keep `match`/`mismatch` in both
  modes. `provenance.runset.comparison_mode` (`"foundry_runset"` /
  `"foundry_runset_plus_overlay"`) and
  `provenance.runset.abstract_cell_name_binding` (`bound_parent_nets`,
  `unbound_parent_nets`) record which mode produced the verdict and what it
  bound; `content_hash` keeps hashing the foundry deck itself.
  `abstract_cell_verification` adds `labelled_parent_net_swaps_detected` and
  `unlabelled_equivalent_net_swaps_detected` (always `false` because two unlabelled
  equivalent parent nets can still swap undetected). Because the runset
  silently ignores a `same_nets!` it cannot resolve, a layout label with no
  same-named reference net is a new `abstract_cell.parent_net_unbound` error
  instead (`mismatch`). The option must be `true` or `false` and requires
  `layout.abstract_cells`; a pattern matching no instance keeps the stock
  path. The default report is unchanged. `docs/cli/lvs.md` records the
  operator's exception to the unmodified-runset rule; `docs/json-contract.md`
  and `docs/schemas/lvs-response.schema.json` describe the new fields.
