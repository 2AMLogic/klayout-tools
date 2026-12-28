- **`klt place-and-route` accepts `request.utilization_search`** (#11291). An
  opt-in density-frontier search over the existing flow: inclusive requested-utilization
  bounds, a step, an optional cliff-refinement tolerance, optional aspect ratios, a trial
  budget and configurable route-DRC / global-route-overflow / setup / hold /
  max-transition / max-capacitance gate limits (defaults: zero violations and overflow,
  `0` ns slack). Each grid point runs the whole flow into its own `trials/<name>/`
  directory; the scan never stops at a soft failure, so a failed point followed by a
  nearby passing one is recovered, while a floorplan or placement hard failure cuts the
  scan short and a `max_trials` budget skips the rest, every unrun point reported with its
  reason. The report lists every trial (requested and realized utilization kept apart,
  missing measurements `null` and unable to pass a gate), each aspect ratio's highest
  observed passing utilization, and the winner — smallest measured core area, then die
  area, then a stable tie-break — whose routed DEF, GDS and as-built Verilog are published
  under `outputs.dir` beside `density_search.json`. No winner publishes no candidate
  artifact and exits `1`. Requests without the key follow the single-run contract
  unchanged.
