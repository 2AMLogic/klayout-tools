- **`klt gen cap_array` (sky130): the upper MiM level alone, and
  two-dimensional parallel banks** (#11775). `level: 2` draws `capm2` over met4
  with `via4`/`met5` and no `capm` (`sky130_fd_pr__model__cap_mim_m4` only), in
  both `connect` modes, with terminals on met4/met5; independent units are
  spaced to 1.2 um (`cap2m.2b_a`). `sites` now works for sky130
  `connect: "parallel"`, `stack: 1` banks at either level, over one shared
  bottom plate and one top-metal rectangle. Default output and other PDK
  families are geometrically unchanged. See `docs/cli/gen.md`.
