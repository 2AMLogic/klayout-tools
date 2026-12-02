- **`klt lvs --engine netgen` compares `layout.form: "subckt-call"` against
  gate-level Verilog with cell SPICE libraries, and `--check` verifies library
  digests** (#8306). When `layout.form: "subckt-call"` and `reference.form:
  "gate-level-verilog"` run on `engine: "netgen"` without KLayout-side
  flattening or combining, Netgen receives the original layout SPICE, the
  resolved cell SPICE/CDL libraries in declared order, and the reference
  Verilog directly, matching LibreLane's `netgen.lvs/001-success-top-level-pins`
  AES case (`match`, exit 0) and catching a grounded-buffer fault (`mismatch`,
  exit 3, 1 `net.unmatched`). `provenance.pin_order_sources` now records each
  read library's `sha256`, which `klt lvs --check` verifies (`drifted` naming a
  changed library, `unverifiable` when missing, `match` when restored; older
  reports without `sha256` replay unchanged).
