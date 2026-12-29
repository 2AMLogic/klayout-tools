# Two-port winding result: the benchmark spiral over a conductive wafer

The `klt mom` fixture of the two-port winding model (issue
[#10061](https://github.com/2AMLogic/klayout-tools/issues/10061), phase 4 of
the layered-substrate epic
[#10057](https://github.com/2AMLogic/klayout-tools/issues/10057)), recorded in
the [MoM validation guide](../../../docs/design/mom-validation.md#two-port-winding-result).

- The fixture is the two-turn square spiral of
  `tests/helpers/mom_winding_fixtures.py` (the PyPEEC cross-check's
  benchmark: 2 x 2 um legs, 660 um of path, 5.714e7 S/m), drawn as boxes at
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
  stack's shunt kernel is integrated per panel pair and per frequency.
  `coarse` uses the test mesh. `fine` halves the axial cell size from 60 to
  30 µm. Both use the same panel size and 12 frequencies to measure axial
  mesh sensitivity.
- `results.json` records both presets with the corrected same-run kernel
  ([#11726](https://github.com/2AMLogic/klayout-tools/issues/11726)). At
  1 GHz, the series inductance including the substrate correction rises
  from 0.588 to 0.602 nH with axial refinement. The sampled Q peak rises
  from 5.36 to 5.49 at 8.11 GHz, and the interpolated SRF moves from 35.79
  to 36.14 GHz. See the validation guide for the brackets and the remaining
  mesh and frequency sensitivity.

```bash
uv run --extra dev --group mom python examples/em/spiral_two_port/driver.py \
    --out examples/em/spiral_two_port/results.json
```

Pass `--only coarse` to replay one preset.

## Comparison with geode-fem

`compare.py` compares the Q peak, the self-resonant frequency (SRF) and the
1 GHz reactance with a full-wave edge-element FEM of the winding
([geode-fem](https://github.com/rjwalters/geode-fem)), on two stacks: the
winding over a ground plane, where both solvers represent the return path,
and over the wafer above. `comparison.json` records every frequency sample of
both solvers, the error estimates and the differences. The results, the
quantities that cannot be matched and the findings are in the validation
guide's "The independent solver comparison of the two-port result". Both solvers
drive port 1 at (-30, -30) µm and short port 2 at (0, 0) µm. Each FEM run
records the driven sheet's centre in `port1_um`.

```bash
# Replay the recorded samples (no solver needed).
uv run python examples/em/spiral_two_port/compare.py

# Re-run klt mom.
uv run --extra dev --group mom python \
    examples/em/spiral_two_port/compare.py --mom

# Re-run the FEM. Needs a geode-fem clone and a Rust toolchain.
uv run --extra dev --with gmsh==5.0.0 --with numpy --with scipy --with mkl \
    python examples/em/spiral_two_port/compare.py --fem \
    --geode-fem-dir ~/GitHub/geode-fem
```

`--only <run>` re-runs one run and `--out` writes another file. A record
holds `klt mom` runs of one solver build: saving a run from another build
drops the rest, which then need re-running. Every run also records the stackup
and winding footprint it was solved on, and one that differs from the
fixture's, return ground included, is refused or dropped. `--work <dir>` keeps the geode-fem
clone; the script refuses to stage inside `--geode-fem-dir`, or over a driver
directory it did not create. On one CPU
core a medium FEM mesh takes a few minutes and the finest about half an hour
and 4 GB (geode-fem's own direct check at the medium mesh, 7 GB); run the FEM
presets one at a time.

| file | role |
| --- | --- |
| `compare.py` | runs both solvers and writes the record |
| `spiral_runs.py` | the presets of every run |
| `spiral_mom.py` | the `klt mom` side, including the recomposed wafer model |
| `spiral_summary.py` | sampling, Q peak and SRF extraction, error estimates |
| `spiral_record.py` | which recorded runs may be combined |
| `spiral_unmatched.py` | estimates of the conductors and cross-section one side lacks |
| `fem_mesh.py`, `geode_driver/`, `fem_solve.py` | mesh, FEM assembly, sparse solve |
