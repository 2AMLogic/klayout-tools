# Substrate eddy currents: `klt mom` against a geode-fem FEM oracle

The independent cross-check of `klt mom`'s substrate eddy-current correction
(issue [#10060](https://github.com/2AMLogic/klayout-tools/issues/10060)),
recorded in the [MoM validation guide](../../../docs/design/mom-validation.md#the-independent-solver-comparison).

- `compare.py` runs both solvers on the fixture and prints the comparison:
  a 100 um square loop of four 2 x 2 um bars, 5 um above a 750 um
  `1e4 S/m` wafer with a perfect ground plane at its back, at 1 GHz and
  10 GHz. `klt mom` gives the signed loop sum of `substrate_impedance_*`;
  the FEM gives the reaction of a unit loop current with its own field. Both
  are compared as conductivity-on minus conductivity-off, so the
  ground-plane image (the `klt mom` sigma-off value) drops out the same way
  on each side. The `klt mom` boxes end at the corner-square centres so
  their centrelines close like the FEM current; they overlap there, so each
  pair of opposite sides is solved separately and the two sums added. The
  10 GHz resistance difference exceeds its estimate
  ([#11565](https://github.com/2AMLogic/klayout-tools/issues/11565)).
- `geode_driver/` is a Rust crate for a [geode-fem](https://github.com/rjwalters/geode-fem)
  checkout: edge-element FEM on a structured, geometrically graded mesh,
  solved with COCG and the AMS preconditioner. The replay stages the driver
  in a temporary clone at the supplied checkout's committed revision.
- `results.json` is the recorded evidence: the `klt mom` runs at two axial
  segment sizes and the FEM runs with their parameters, mesh sizes,
  residuals, iteration counts and solver revision. Three nested coarse boxes
  measure the wall sensitivity. The larger box is rerun with a finer mesh
  to estimate discretization error for each frequency and impedance part.
  The recorded solves ran before `driver_sha256` existed. It was added from
  the driver sources committed with them, after one solve (`box_304_coarse`,
  10 GHz, conductivity on) was re-run with those sources and reproduced the
  recorded impedance to the last digit.

```bash
uv sync --extra dev --group mom      # klt_mom_native
uv run python examples/em/substrate_eddy/compare.py
```

recomputes the `klt mom` side and prints the comparison against the
recorded FEM runs. Full replay rebuilds the driver and takes tens of minutes.
Use a geode-fem checkout at `5ef7b05cf5139813aefa822c802340ef565c4f6f`.

```bash
uv run python examples/em/substrate_eddy/compare.py --fem \
    --geode-fem-dir ~/GitHub/geode-fem --out replay.json
```

Pass `--only` with a preset listed by `--help` to replay it individually.
A partial replay retains runs from the same solver revision, preset
definitions and local driver (`driver_sha256` hashes its `Cargo.toml` and
Rust sources). No comparison is made between runs whose shared physical
parameters differ from the MoM fixture. Every replay, with or without `--fem`,
also refuses a stored run whose recorded arguments, mesh, box or spacing do
not match the preset it is stored under. After editing the driver, run
without `--only`. Replays that write the same output wait their turn, so each
reads the runs saved by the previous writer. Leave the hidden sibling lock
file (for example, `.replay.json.lock`) in place while replays are running.
Different outputs can run concurrently. The error estimate uses the two largest coarse boxes and
the larger box at fine resolution.

In a scratch checkout with the crate staged, run the driver tests with
`cargo test --release -p substrate_eddy`. To run just the fine mesh:

```bash
cargo run --release -p substrate_eddy -- --iterative \
    --box-half-um 496 --box-top-um 389 --growth 2 --max-step-um 64 \
    --depth-growth 1.9 --depth-max-step-um 80 --step-um 1.5 \
    --depth-step-um 1.5 --out fem.json
```
