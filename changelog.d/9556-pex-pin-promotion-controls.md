- **`klt pex` forwards `klt extract`'s three pin-promotion controls — `--top-cell-pins`, `--def-pins <routed.def>` and `--pin-source-cells <cell>[,<cell>...]` — to the DUT extraction** (#9556; additive — `schema_version` is unchanged, and a run giving none of the three is byte-identical to before).
  Before, only `--pins`, `--rename-declared-pins` and `--tie-declared-pins` reached the
  extraction, so a block composed with `klt gen-compose` whose port labels sit in a
  sub-cell — and whose placed macros carry a label that spells a port name on a net
  that is not that port — extracted correctly under
  `klt extract --pins <ports> --pin-source-cells <cell>` but only over-promoted under
  `klt pex`: every `delta[]` row failed with `pin_count_mismatch`, and the only
  workaround was to widen the schematic DUT's `.subckt` header to the over-promoted
  list. Each control now has the same syntax and semantics as on `klt extract`, also
  reaches the `--device-only-leg` extraction and every `--top` of a multi-top run,
  and is echoed under `extraction` — `top_cell_pins: true`, `def_pins` (the DEF
  `PINS` names, sorted) and `pin_source_cells` (sorted) — each present only when its
  flag was given. `klt pex --dry-run` accepts them, validates them with the same
  parsers and reports the same three optional keys. `--def-pins` alone now also
  satisfies the declared-pin-set requirement of `--rename-declared-pins` /
  `--tie-declared-pins`, and its path is recorded absolute in a `--submit-only`
  manifest. Under `--engine klayout-runset` all three are refused by name before
  anything is extracted (a merged leg's ports are fixed by the runset and `--pins`),
  never silently dropped.
