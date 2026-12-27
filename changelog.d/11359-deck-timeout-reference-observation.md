- **A `klt sim` deck-list unit killed at its own `decks[].timeout_s` reports
  the last ngspice progress record its stdout holds** (#11359, additive; no
  `schema_version` bump). The unit's `timeout` diagnostic said only that
  ngspice did not finish within the budget and that the partial streams
  were kept, so learning how far a timed-out deck had come meant opening
  the binary `stdout.bin`. ngspice 47 in `-b` mode prints complete
  carriage-return-delimited `Reference value :  <t>` records during a
  transient, and the worker already preserves those bytes, so the
  diagnostic now carries `observed_reference_s` -- the last complete valid
  record, in seconds -- and its message names it as a transcript
  observation: a buffered or silent engine may have advanced farther, and
  a deck can contain multiple analyses. A record cut off by the kill has no
  terminator and does not count (two complete records and a truncated third
  report the second); a banner-only stream, a truncated-only record or a
  malformed / non-finite value leaves the ordinary diagnostic with no such
  key. The verdict (`timeout`, `exit_code: null`), the exit code, the raw
  streams and the completion record are unchanged, and a passing unit or a
  whole-job failure keeps its existing diagnostics. The observation rides the
  worker's own report, so a `batch` collection carries it unchanged.
  Parsing lives in the new `sim_decks_timeout.py` to keep `sim_decks.py`
  within its size ratchet. See `docs/cli/sim.md` "A deck timeout's
  transcript observation".
