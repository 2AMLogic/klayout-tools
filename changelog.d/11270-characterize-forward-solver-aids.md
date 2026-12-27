- **`klt characterize` forwards `options.nodeset`, `options.ngspice_options`
  and `options.ngspice_init` to every `klt sim` request it generates**
  (#11270): the timing/power/leakage deck, each `--split-grid` leg and every
  constraint probe deck. `klt sim` already took all three; a characterize
  request could reach only `options.osdi_preload`, so a cell whose testbench
  needed gmin stepping, a longer DC iteration limit or a `.spiceinit` line
  had nowhere to say so. Each value is validated up front by `klt sim`'s own
  validator (`_validate_nodeset_rules`, `_validate_ngspice_options`,
  `validate_ngspice_init`), so the same shape and the same refusals apply,
  named `request.options.<name>` and raised before any testbench is written
  or simulated (single-cell and batch requests alike). A request that sets
  none of them generates byte-identical `klt sim` requests; the values are
  part of `--resume`'s reuse key. `docs/cli/characterize.md` gains a "Solver
  aids" section, including two things measured on ngspice-47 for it: a
  `nodeset` names a node of the generated testbench (`xa0s0l0.m` is node `m`
  of timing instance `Xa0s0l0`), and since every deck gets the same rules and
  `klt sim` fails a deck whose hinted node is missing, a cell with constraint
  arcs can be hinted on `vdd` only (`{"vdd": 1.8}` passes every deck;
  `xa0s0l0.s` fails the first constraint deck). ngspice applies the last
  `.options` card that sets a name, so `options.ngspice_options.abstol`
  replaces a constraint probe deck's own `abstol=1e-10` and can change the
  setup/hold and recovery/removal measurements. `--resume` compares sim
  requests by JSON type, so changing an option from `false` to `0`
  re-simulates a completed leg. New module `characterize_sim_options.py`;
  `characterize.py` shrinks by two lines.
- **`klt sim --resume` no longer reuses corners run under other
  `options.ngspice_init` lines** (#11270). The ordered lines are now part of
  the checkpoint and batch shard map fingerprint. A request without them
  keeps its fingerprint. A checkpoint or shard map written earlier for a
  request that declares them no longer matches: a checkpoint's corners run
  again, and a retained batch shard map is refused with
  `resume_fingerprint_mismatch`. Any other earlier checkpoint, batch shard map
  or completion record is used only if it records the digest of this same
  request, since its corners may have run under lines that have since been
  removed: otherwise a checkpoint's corners run again, and a map or record is
  refused. **Before upgrading, finish outstanding blocking batch runs:** their
  shard maps record no digest, with or without init lines.
