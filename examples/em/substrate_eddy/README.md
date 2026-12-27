# Substrate eddy currents: `klt mom` against a geode-fem FEM oracle

The independent cross-check of `klt mom`'s substrate eddy-current correction
(issue [#10060](https://github.com/2AMLogic/klayout-tools/issues/10060)),
recorded in
[`docs/design/mom-validation.md`](../../docs/design/mom-validation.md#the-independent-solver-comparison).
Nothing here is imported by `klt`; it is the reproducibility seam for the
numbers in that document.

- `compare.py` runs both solvers on the fixture and prints the comparison:
  a 100 um square loop of four 2 x 2 um bars, 5 um above a 750 um
  `1e4 S/m` wafer with a perfect ground plane at its back, at 1 GHz and
  10 GHz. `klt mom` gives the signed loop sum of `substrate_impedance_*`;
  the FEM gives the reaction of a unit loop current with its own field. Both
  are compared as conductivity-on minus conductivity-off, so the
  ground-plane image (the `klt mom` sigma-off value) drops out the same way
  on each side.
- `geode_driver/` is a Rust crate for a [geode-fem](https://github.com/rjwalters/geode-fem)
  checkout: edge-element FEM on a structured, geometrically graded mesh,
  solved with COCG and the AMS preconditioner. It is copied into the
  checkout's `examples/` directory at run time and is never committed there
  (the seam `block_coupling/geode_driver/` established).
- `results.json` is the recorded evidence: the `klt mom` runs at two axial
  segment sizes, the FEM runs on three meshes/boxes with their parameters,
  mesh sizes, residuals and iteration counts, and the geode-fem revision.

```bash
uv sync --extra dev --group mom      # klt_mom_native
uv run python examples/em/substrate_eddy/compare.py
```

recomputes the `klt mom` side (about a minute) and re-prints the table
against the recorded FEM runs. To redo the FEM runs (about an hour on 8
cores, memory-light but iterative):

```bash
uv run python examples/em/substrate_eddy/compare.py --fem \
    --geode-fem-dir ~/GitHub/geode-fem
```

The driver alone, for one mesh:

```bash
cargo run --release -p substrate_eddy -- --iterative \
    --box-half-um 500 --box-top-um 400 --growth 1.9 \
    --max-step-um 70 --depth-max-step-um 80 --out fem.json
```
