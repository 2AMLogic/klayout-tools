- **`klt pex` names the reference call-site parameters the extracted cards
  leave out** (#8196): a new additive top-level field
  `instance_params_not_carried` (`{model: [param, ...]}`, `null` without a
  reference netlist, `{}` when every parameter on a shared model is
  carried). A schematic symbol writes call-site parameters the PDK
  subcircuit declares with a default (sky130's `nrd`/`nrs`, computed from
  `W`), while the extractor measures only geometry and writes exactly
  `L`/`W`/`AS`/`AD`/`PS`/`PD` on a bound MOS `X` card — so the extracted
  leg simulated every such device at the subcircuit's own default while the
  reference leg used the symbol's override, with `model_mismatch: null`
  (the same models on both sides) and nothing in the report to say part of
  a `delta[]` was a parameter default rather than parasitics. The field is
  the parameter-*name* set difference over the leaf device models both
  netlists instantiate (matched case-insensitively, keyed by the
  reference's spelling, `.include`s read through, local `.subckt` calls
  followed as hierarchy and never reported as models); values are never
  compared and nothing is carried onto the extracted cards. Reported in
  testbench, `--measure-command`, `--flatten-schematic`, multi-top,
  `--attach` and `--extract-only --reference-netlist` modes under both
  engines; `--format text` prints one line when it is non-empty. Disclosure
  only: `status`, `delta[]`, `coverage`, `extraction` and the exit code are
  unchanged. Additive; no `schema_version` bump.
