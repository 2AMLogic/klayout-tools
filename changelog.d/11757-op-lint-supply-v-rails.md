- **`klt sim --op-lint` now sees the rails `corners.supply_v` declares**
  (#11757). A key spelled as the source's full element name (`vsup` for
  `Vsup`) never matched, so only conventionally named nodes (`vdd`, `vpwr`,
  …) and `op_lint.rails` counted as supplies. Decks with other rail names can
  now report new wiring findings, or lose a false `bulk_not_tied`. This
  includes stimulus sources swept through `supply_v`. A key without the type
  letter (`sup` for `Vsup`) no longer matches.
