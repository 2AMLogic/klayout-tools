- **A `klt drc` negative control can use its own top cell with a deck that
  reads it from a `-rd` global** (#11765). `--negative-control-top-var NAME`
  (request field `negative_control_top_var`, `--engine klayout`/`both`)
  runs the fixture with its own top cell in the deck var `NAME` and every
  other deck var unchanged; the report records the substituted value under
  `negative_control.deck_vars`. Without the flag nothing changes.
