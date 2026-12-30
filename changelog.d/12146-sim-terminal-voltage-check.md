- **`klt sim` can report every MOS device's peak terminal voltages against
  model ratings** (#12146). The opt-in `checks.terminal_voltage.limits`
  (volts, by model and terminal pair) adds a `terminal_voltage` block to each
  transient corner with the max `|V|` and its time for `vgs`, `vgd`, `vds`,
  `vgb`, `vdb` and `vsb` of each discovered device. An exceeded rating fails the
  corner; a missing rating, unresolved device or unavailable waveform leaves it
  `inconclusive`, never passing. `batch` needs a runner `klt` >= 0.10.17.
  `klt sim-merge` refuses shards that differ in this check or its limits.
