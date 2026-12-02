- The `klt verify` action gains `drc-engine`, `drc-deck-file`, `drc-pdk`,
  `drc-pdk-root`, `drc-deck-vars` and `drc-timeout-s` inputs for the `drc`
  verb: a caller can run a PDK-native deck through the standalone KLayout
  application under a subprocess timeout, as `docs/cli/drc.md` recommends
  for large layouts. Omitted, they keep the `klt` defaults (the curated
  deck). A native-only run that exceeds the timeout is recorded as a DRC error
  and the later verbs still run, so a rolling release still publishes, with
  `DRC: failed to run` in its notes (#8707).
