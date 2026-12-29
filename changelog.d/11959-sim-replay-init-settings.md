- **`klt sim-replay` refuses reports that drew under different ngspice init
  settings** (#11959). `options.ngspice_init` compatibility modes such as `set
  ngbehavior=hsa` change seeded `monte_carlo` draws while the echoed seeds stay
  identical, so pairing now also compares `environment.ngspice_init` (its
  `observed` block on a batch report; klt's own leading `set num_threads=N`
  pin excepted when nothing after it could read the value). Settings known to
  differ exit `1` with `error.code:
  "init_settings_differ"`; settings a report does not record, or that depend
  on something it leaves out (a `source`d file, the environment), are reported
  as the additive `init_settings.status: "unknown"`, never as a match. The
  seed contract in `docs/cli/sim.md` names the effect.
