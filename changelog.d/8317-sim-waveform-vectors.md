- **`klt sim` gains `options.waveform_vectors`, exporting a subset as the
  waveform without shrinking what measurements read** (issue #8317,
  2026-11-30, additive — `klt sim` `schema_version` unchanged): under
  `save_mode: "netlist"` the `.meas` coverage and the waveform export were one
  saved set, so a deck with many measurement-only vectors wrote a rawfile over
  `options.waveform_max_bytes` and lost its whole waveform. The new list
  becomes the operands of the ngspice `write`, so `waveform.raw` /
  `waveform.raw.json` carry only those vectors plus the scale and the cap is
  judged on that subset, while `save all` / `save_vectors` / the netlist's
  `.save` cards still decide residency and every measurement (including the
  rawfile-reading forms, which write their own rawfiles) is unchanged. Needs
  `options.waveforms` and the ngspice engine. An unknown name yields a
  `waveform_vectors_missing` warning and no waveform; each corner echoes the
  applied `waveform_vectors`, and an off-host corner without that echo gets a
  `waveform_vectors_unsupported_worker` warning. The `waveform_too_large` hint
  now names `options.waveform_vectors` and offers `options.save_vectors` only
  where it is usable (not under `save_mode: "netlist"`). A stale
  `waveform.raw` left in a reused corner directory is now removed before the
  engine runs, so it can never be reported as the new run's waveform. See
  `docs/cli/sim.md`, "Exporting a subset: `options.waveform_vectors`".
