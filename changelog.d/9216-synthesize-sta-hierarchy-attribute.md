- **`klt synthesize` flattens a hierarchical netlist whose second module
  carries a same-line attribute** (#9216; the JSON shape is unchanged). The
  issue #4224 check that decides whether the STA step needs a flattened copy
  read module declarations with a line-anchored regex, so `(* keep *) module
  bb(...)` on one line went unseen: the netlist was classed as flat, the
  flatten was skipped, and the native engine failed with "not found in
  liberty" -- the symptom #4224 had fixed. The check now reads declarations
  with the shared `verilog_declared_modules` tokenizer, which also skips a
  `module` inside a string or block comment. Reading the declarations costs
  more than the regex did (about 20x on a large netlist, well under a
  second per MB) and still spawns no engine.
