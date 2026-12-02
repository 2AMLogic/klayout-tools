- **`klt sim` removes the `energy`, `stress`, `cycle_mean`, `settled`, `eye`
  and `step_resolution` measurement rawfiles once they are reduced** (#8425,
  2026-11-30, `schema_version` unchanged, no field added or removed). Under
  `options.keep_artifacts: true` a kept corner used to carry one
  whole-waveform ASCII rawfile per such entry, although the report already
  holds the reduced value and nothing reads the file afterwards (1.06 to
  1.98 MB per file, measured with ngspice at a 10 ps step on a 200 ns
  transient). Each is now deleted right after
  a successful reduction; a rawfile whose extraction failed (unresolved signal,
  malformed or empty file, reduction error) stays as the evidence behind its
  `measurement` diagnostic, and a failed unlink is ignored. The requested
  waveform, `sim_passes` and `complex_vectors` rawfiles, and the
  `transfer`/`snm`/`slope_band`/`noise_mechanism`/`twoport` readers are
  unchanged.
