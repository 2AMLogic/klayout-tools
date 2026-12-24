- **`klt equiv`'s `"yosys-sequential"` engine proves a clock gate built from
  a mapped latch** (#10870; documentation and tests, no engine change). A
  latch that `klt synthesize`'s `latch_map` mapped onto a library cell, the
  gated clock it drives and the register behind it reach `"equivalent"`
  against the RTL with the unmodified register-correspondence engine and the
  request's `pdk` selector, so `latches: 0` can be checked for meaning
  "mapped correctly" and not only "mapped". `docs/cli/equiv.md` gains the
  recipe (a standalone `klt equiv` request and the one-command `klt
  synthesize --verify-equivalence --equiv-engine yosys-sequential` form), a
  worked example with five gate-side edits and the statuses they produce, and
  the restrictions the proof relies on: the register-transition check does
  not model latches, so stage 1 alone must decide the pair; register nets
  must keep their RTL names; and a broken netlist can end `"inconclusive"`
  rather than `"counterexample"`, so a negative check asserts "not
  `equivalent`".
