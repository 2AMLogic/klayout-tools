- **`klt functional-verification` names the PDK a gate-level run resolved**
  (#9591): a `pdk` block (or `--pdk`/`--pdk-root`) already resolved the
  install's behavioural cell models, but `provenance.pdk` stayed `null`, so a
  consumer checking reports against a pinned PDK revision had no field to read.
  It is now the shared `{name, source, version}` block `klt drc`/`klt sta` emit
  (additive fields such as `commit`, `compatibility`, `install` and
  `store_layout` included), built from the one `find_pdk` lookup the models were
  resolved from, on the cocotb, Verilog-bench and `options.from_synthesize`
  paths alike. A run with no pdk input still reports `null`. Additive
  population of an existing field; no `schema_version` bump.
