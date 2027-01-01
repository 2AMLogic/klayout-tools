- **`klt extract --omit-nets` drops the report's `nets[]` rows** (#12481).
  Under `--abstract-cells` on a routed block nearly every `nets[]` row is an
  anonymous `$N` net with no device, and once `--omit-dead-metal` has dropped
  `dead_metal[]` the rows are most of a report committed as a provenance
  record: on a chain of 1,022 abstracted buffers they were 192 kB of a
  196 kB report. The new flag (request field `omit_nets`) emits `nets` as
  `[]` with `nets_omitted: true`. `net_count` and `pin_count` keep the real
  counts, so `net_count` is no longer `len(nets)` on a flagged report; the
  written netlist, both netlist digests, `devices[]`, `warnings[]`,
  `metrics`, `parasitics.nets[]` and the exit code are unchanged.
  `nets_omitted` is now present on every report, `false` unless the flag
  was given. `--check --rerun` replays the flag from that echo, and reads
  the anonymous-net names it normalizes from `devices[]` when the rows are
  absent, so a compact report still compares equal across a renumbering. A
  full report that predates the key still reruns as `match`. The runset
  engine refuses the flag, and `--backend batch` takes it from a request
  document only, as with `--omit-dead-metal`. Additive: no `schema_version`
  bump.
