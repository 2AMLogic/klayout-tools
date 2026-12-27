- **`klt equiv` proves the logic around one named opaque macro** (issue
  #10869). A design that instantiates a declared blackbox (`blackbox_verilog`
  / `blackbox_liberty`, a hard macro) stopped at that instance and ended
  `"inconclusive"` with `opaque_cell_unprovable` (#9652). A request may now
  name one instance with `opaque_cut` (its flattened path, `u_sram` or
  `u_a.u_sram`) on the `"yosys-sequential"` engine: the instance is replaced
  by module ports, each macro output is fed from one shared unconstrained
  input on both sides, and every macro input bit is compared with the design's
  own outputs, so the logic before and after the macro gets a real verdict.
  The verdict is relative to the cut and rests on the assumption that both
  sides instantiate the same macro; the report echoes the match as
  `gold.opaque_cut` / `gate.opaque_cut` (`instance`, `module`, `ports`,
  `assumes_same_macro`), and `--format text` states the same next to the
  status. The selection is validated against both elaborated
  sides before any proof is built: a missing instance, a different module, a
  module whose `blackbox` attribute is false, a port one side lacks, a
  direction, signedness or elaborated width mismatch, a SystemVerilog
  two-state type (`bit`, `int`, a plain `enum`), a differing elaborated parameter
  value, an input open on one side only, an instance port wider than its
  declaration, differently numbered port bits, a net with conflicting
  drivers, logic that can feed a macro input or a design output `x` or `z`,
  a macro output reaching logic that can tell a released value from 0 or 1
  (`===`, a procedural `if`/`case`, a clock or reset), a `port_map`
  entry that is not a top-level port, an explicit
  `null`, an `inout` port, the `"yosys"` engine and a request that also gives
  `fsm_encoding` are each refused (exit `1`)
  naming `request.opaque_cut`.
  Every proof stage uses the same flattened design with the selected pins
  checked after optimization. A fresh or resumed cut requires a register-transition
  proof from corresponding initial states to report `"equivalent"`. The run pins its source and auxiliary hashes
  to the validated revision before starting the proof, and records included
  files in `provenance.input.opaque_cut_inputs`, preserving lookups through symlinks
  and `..` for cheap verification. With a cut, a relative
  `` `include `` or `$readmem` path resolves from the source's directory, never
  from the invocation directory, and a nested instance is named with the
  side's `flatten_separator`. An output-directory lock protects
  proof artifacts and resume records from overlapping runs. The CLI reports
  `outdir_locked` or `outdir_lock_unavailable` for lock failures. Verilog macro ports
  must use a scalar or a directly declared single packed range. Parameter validation uses the
  Verilog captured during planning, including transitive headers.
  A retained non-blackbox child or a parameter
  whose type or value cannot be established also prevents the proof.
  Other opaque instances keep the `"inconclusive"` result. Cheap `--check`
  reports a changed selection as `drifted`, and the `--resume` fingerprint
  includes it and the prepared designs the proof reads, so a cut request that
  uses `` `include `` or `$readmem` can still resume. For a `klt synthesize` netlist, run `klt equiv` on the request
  its `--verify-equivalence` gate wrote, with the selection added. **`schema_version`
  unchanged.** See `docs/cli/equiv.md`, "Proving around one macro".
