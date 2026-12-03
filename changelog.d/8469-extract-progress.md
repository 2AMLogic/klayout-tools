- **`klt extract` / `klt lvs` `--progress` announce entry into the long
  GIL-holding `LayoutToNetlist.extract_netlist()` call** (issue #8469,
  2026-12-01, additive — `klt extract` `schema_version` unchanged): KLayout's
  C++ `extract_netlist()` holds the interpreter lock for its whole run, so
  the 30 s heartbeat thread cannot print during it. On the full-die
  gf180mcu layout of #8453 that silent stretch is about 11 minutes (384 s and
  408 s in the two `klt lvs --progress` logs read on PR #8460; not
  re-measured here), and the only line a caller saw beforehand was
  `device_extraction started`, emitted before ~129 s of layer preparation —
  so a slow run and a hang looked the same. The call is now its own nested
  stage, `l2n_extract_netlist`, shared by the planar and FinFET extractors
  and by `klt lvs`'s inline extraction: with `--progress` it writes
  `klt extract: l2n_extract_netlist started (129s total) -- no further output
  until it returns` on stderr immediately before the call and the ordinary
  `l2n_extract_netlist finished in Ns (…s total)` line after it, so the
  silence is distinguishable from a hang without a stack sample.
  `timing.stages` gains the `l2n_extract_netlist` key (exclusive seconds, so
  `device_extraction` shrinks by that amount on the same run and
  `sum(stages) + unattributed_seconds ≈ total_seconds` still holds); the
  default heartbeat-only mode and `--no-progress` emit no new line, and
  stdout is unchanged. Emitting a heartbeat *during* the call would need
  KLayout to release the lock and is out of scope.
