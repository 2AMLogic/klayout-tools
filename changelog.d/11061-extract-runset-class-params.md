- **`klt extract --engine klayout-runset` reports every parameter a runset's
  device class defines** (#11061; **no** `schema_version` bump).
  `devices[].params` named only the parameters its built-in tables know, so a
  class parameter of the runset's own -- a FinFET deck's finger count `NF`,
  beside the `NFIN` the tables have a key for -- was in the `.lvsdb` but not
  in the report. Such a parameter is now added under its lowercased KLayout
  name (`NF` -> `nf`), with the value exactly as KLayout holds it: no unit is
  inferred, so none is rescaled and none is rounded, and an added name never
  overwrites an existing key. A junction parameter on a class that defines
  `NFIN` is kept when measured and omitted at zero, where the curated decks
  omit all four. Curated-deck reports are unchanged. `netlist_normalized_sha256`
  covers `devices[].params`, so a runset report that gains keys has a new
  digest.
