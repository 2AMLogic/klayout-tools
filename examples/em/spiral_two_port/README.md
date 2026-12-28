# Two-port winding result: the benchmark spiral over a conductive wafer

The `klt mom` fixture of the two-port winding model (issue
[#10061](https://github.com/2AMLogic/klayout-tools/issues/10061), phase 4 of
the layered-substrate epic
[#10057](https://github.com/2AMLogic/klayout-tools/issues/10057)), recorded in
the [MoM validation guide](../../../docs/design/mom-validation.md#two-port-winding-result).

- The fixture is the two-turn square spiral of
  `tests/helpers/mom_winding_fixtures.py` (the PyPEEC cross-check's
  benchmark: 2 x 2 um legs, 660 um of path, 5.8e7 S/m), drawn as boxes at
  z = 3..5 um in a 5 um oxide over the `examples/em/substrate_eddy` wafer
  (750 um of `1e4 S/m` silicon with a ground plane at its back), with two
  terminal ports at 50 ohm. `klt mom` combines the spiral's series
  impedance (DC resistance, retarded self impedance and the substrate eddy
  correction) with its layered shunt admittance into a pi network at the
  terminals and reports S-parameters, the driving-point impedance with port 2
  grounded, its port Q, the Q peak and the self-resonant frequency
  (`docs/cli/mom.md`'s "Two-port winding result").
- `driver.py` runs the whole `klt mom` pipeline (`run_mom`) at each preset's
  mesh and writes the per-frequency quantities, the sweep summary and the run
  parameters to `results.json`. Both presets are coarse on purpose: the lossy
  stack's kernels are integrated per cell or panel pair and per frequency.
  `coarse` is the mesh the tests use; `fine` halves the cells, for the
  sensitivity record.
- `results.json` is the recorded evidence of both presets. **Neither is
  mesh-converged**: halving the cell size lowers the 1 GHz series inductance
  by 47% (3.44 to 1.81 nH) and moves the Q peak from 23.6 at 5.3 GHz to 14.4
  at 6.3 GHz and the SRF from 17 to 35 GHz. The sweep's thin-wire self term
  needs cells about the wire radius, and the eddy kernel is integrated per
  cell pair, so a converged mesh is out of reach here
  ([#11726](https://github.com/2AMLogic/klayout-tools/issues/11726)). The
  tests assert the shape of the result at a stated mesh; these values are
  not the spiral's.

```bash
uv sync --extra dev --group mom      # klt_mom_native
uv run python examples/em/spiral_two_port/driver.py --out results.json
```

Pass `--only coarse` to replay one preset. The comparison with an
independent solver (geode-fem) that #10061's acceptance asks for is the
follow-up PR: the current `examples/em/spiral_inductor/` numbers cannot
serve as they are (a loss-tangent substrate with no conductivity, a PEC box,
an underpass and a copper surface-impedance loss model), so a fixture both
solvers can represent, a driver and its recorded FEM runs, following
`examples/em/substrate_eddy/`, are still to come. Until then the recorded
values are the model's own output, cross-checked against the closed-form
limits of `native/mom/src/two_port/tests.rs`.
