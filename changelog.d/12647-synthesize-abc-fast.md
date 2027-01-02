- **`klt synthesize` removes dangling gates before buffering in constrained
  `abc_fast` runs** (#12647). This fixes ABC's `node N has no fanout` failure
  on gf180 arithmetic designs while keeping fast mapping, sizing and timing
  reporting on Yosys builds with and without `-fast`.
