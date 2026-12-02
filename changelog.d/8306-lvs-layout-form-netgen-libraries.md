- **`klt lvs --engine netgen` compares `layout.form: "subckt-call"` against
  gate-level Verilog with cell SPICE libraries, and `--check` verifies library
  digests** (#8306). When `layout.form: "subckt-call"` and `reference.form:
  "gate-level-verilog"` run on `engine: "netgen"` without a requested
  KLayout-side transform (flattening, combining, stack normalisation), Netgen
  receives the original layout SPICE, the resolved cell SPICE/CDL libraries in
  declared order, and the reference Verilog directly, matching LibreLane's
  `netgen.lvs/001-success-top-level-pins` AES case (`match`, exit 0) and
  catching a grounded-buffer fault (`mismatch`, exit 3, 1 `net.unmatched`).
  `provenance.pin_order_sources` now records each read library's `sha256`, and,
  for a library that `.include`s other files (which Netgen follows), an
  `includes` closure of `{path, sha256}` records. `klt lvs --check` verifies
  both (`drifted` naming the changed library or included file, `unverifiable`
  when missing, `match` when restored); an include it could not pin is listed
  under `skipped`; older reports without these keys replay unchanged. On this
  route the report no longer discloses `topology.power_only_pruned` or
  `topology.reference_port_alias_joined`: Netgen compares the original files, so
  neither transform reached it, and a power-only filler present on the layout
  alone is reported by Netgen itself.
