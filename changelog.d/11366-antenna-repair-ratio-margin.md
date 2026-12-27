- **`klt place-and-route` accepts `antenna_repair_ratio_margin`** (#11366),
  an integer `0..99` passed to every `repair_antennas` pass as
  `-ratio_margin <m>`. The router chose nets to protect against the tech
  LEF's antenna model, which credits a net's diffusion `ANTENNAGATEPLUSDIFF`
  times (15 on gf180mcu Metal2-Metal5) while the PDK's signoff deck weights it
  by 2, so a net the deck failed could sit under the LEF limit after the
  credit and the default pass inserted nothing; more
  `max_antenna_repair_iterations` did not help. The margin lowers every limit
  the pass judges against, so it acts on those nets. A margin of `87` or more
  covers a 15-vs-2 gap on every net (`100 * (1 - 2 / 15)` rounded up);
  measured live on gf180mcuD with OpenROAD `26Q3-1510-g6cb3f2b704`, a
  572 um net credited by a macro pin's `ANTENNADIFFAREA` (router ratio 237,
  deck ratio 474 against a limit of 400) gets 0 protection cells by default
  and 3 at margin 90; the least margin that inserts is 41. The margin is one
  global value, so nets without diffusion are tightened equally, and
  `check_antennas` has no margin: `antenna_violation_count` and
  `antenna_violations` stay judged at the unmargined LEF limit, and
  router-model clean is not deck clean. Setting it with
  `max_antenna_repair_iterations: 0` or `library.antenna_diode: null` is a
  request error. Omitted, the generated Tcl is unchanged; the value is echoed
  as `applied.antenna_repair_ratio_margin`. Additive: no `schema_version`
  bump.
