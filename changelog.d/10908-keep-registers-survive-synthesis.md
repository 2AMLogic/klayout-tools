- **`klt synthesize` keeps every `(* keep *)` register as its own flop**
  (#10908). Two registers with the same `d` used to map to one flop with an
  alias, because `(* keep *)` stayed on the register's wire while Yosys's
  `opt_merge` honours `keep` only on the flop cell. The generated script now
  runs `proc` and copies the attribute onto the flop driving each `keep`
  register before `synth`, so a pair marked on both copies maps to two flops,
  each driving its own loads, with clock enable, synchronous or asynchronous
  reset, and inferred latches. Mark every copy: an unmarked duplicate still
  folds into a marked one. A design with no `keep` attribute maps as before,
  and `(* keep_hierarchy *)` remains the route for combinational drivers.
