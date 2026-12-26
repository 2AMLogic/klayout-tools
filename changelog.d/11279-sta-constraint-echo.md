- **`klt sta` reports echo the I/O delays and output loads they were timed
  with** (#11279; additive -- one new always-present field, no
  `schema_version` change). A report showed its clock targets, uncertainty,
  transition and derate but not the port boundary conditions, so a reader
  needed the request beside it to know what constrained the numbers. Every
  report now carries a top-level `io_constraints` object, hoisted once on a
  `corners` response: `input_delay_ns`, `output_delay_ns`, `input_delays`,
  `output_delays`, `output_load_pf` and `output_loads`, under their request
  names. A per-port entry carries only the `min_ns`/`max_ns` bounds and the
  `clock` the request gave -- an omitted bound stays absent and is never
  filled from the scalar default, because the engine left that side
  unconstrained -- and a field the request omitted or gave as an empty map
  is `null`, while an explicit zero is `0.0`. Driving cells and input
  transitions are not part of the block, and `--format text` does not render
  it. `--check --rerun` compares the field like any other, so a report
  committed before it existed reads `drifted` until regenerated; the cheap
  `--check` is unchanged. `--rerun` now leaves out the run-log record only
  where it sits (`engine_log` at the report root and in each `corners[]`
  entry), so a port named `engine_log` is compared like any other. See
  `docs/cli/sta.md`, "Applied I/O constraints echo".
