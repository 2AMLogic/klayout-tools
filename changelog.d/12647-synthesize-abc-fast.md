- **`klt synthesize` removes dangling gates before buffering in its built-in
  constrained `abc_fast` script** (#12647). This fixes the ABC error
  `node N has no fanout` on GF180 arithmetic designs while keeping fast
  mapping, sizing and timing reports on Yosys builds with and without `-fast`.
