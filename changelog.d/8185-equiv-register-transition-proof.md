- **`klt equiv`'s `yosys-sequential` engine proves pairs whose registers the
  name-based pairing cannot match** (#8185, additive -- `klt equiv`
  `schema_version` unchanged): stage 1 pairs gold/gate wires by name
  (`equiv_make`), so a mapping step that renumbers instances leaves the
  registers under different auto-generated names, the cut-point refinement
  blacklists the true register pairs along with the false ones, and an
  equivalent pair ended `status: "inconclusive"`. A register-transition
  check now runs whenever stage 1 leaves cells unproven (live or resumed):
  it maps the flip-flops one-to-one through stable RTL names aliasing their
  Q nets, requires the same flip-flop type, ports and `init` values on each
  pair, removes the flip-flops and proves every primary output bit and
  flip-flop input bit equal for every state and input in one `sat` run. The
  envelope gains `transition_check` (`status` `proven`/`not_proven`/
  `unsupported`/`inconclusive`, register and compared-bit counts, the
  mapping, the differing bits) and `artifacts.transition_miter_path`/
  `transition_script_path`/`transition_log_path`, plus one diagnostic
  (`equiv_transition_proven`, `equiv_transition_not_proven`,
  `equiv_transition_unsupported`, `equiv_transition_inconclusive`). The
  check is a sufficient proof only: a found model, an unsupported map, a
  timeout or a Yosys error falls through to the bounded stage-2 search
  unchanged, so no pair that was `inconclusive` or `counterexample` becomes
  `equivalent` without this proof. Tiny Tapeout Phase 2's `tt_um_CKPope_top`
  row (169 -> 219 under `abc-area-map`) moves from `unestablished` to
  `equivalent`; the headline is now `mean -22.2097% across 4 designs, 0
  excluded`. A resumed `unproven_cells` run re-proves the pair and matches
  the uninterrupted envelope. See `docs/cli/equiv.md`,
  "Register-transition check".
