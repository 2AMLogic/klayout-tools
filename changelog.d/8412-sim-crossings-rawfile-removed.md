- **`klt sim` removes each `crossings_<k>.raw` once its edge list is
  extracted** (issue #8412, 2026-12-01, `klt sim` `schema_version`
  unchanged, no field added or removed): under `options.keep_artifacts:
  true` every corner kept one whole-waveform ASCII sidecar per
  `measurements[].crossings` entry (~15 MB each on a multi-corner batch
  run) although the report already carries the reduced `crossings` series
  and nothing reads the sidecar afterwards, so a record-keeping caller
  paid for the dumps or lost the provenance artifacts. The sidecar is now
  deleted right after a successful extraction, whatever `keep_artifacts`
  is, so a kept corner carries its deck, log and waveform but no
  measurement intermediate; a sidecar whose extraction failed (unresolved
  signal, malformed or empty file) is left in place as the evidence
  behind its `measurement` diagnostic, and a failed unlink (read-only
  directory) is ignored rather than failing the measurement. The other
  sidecar-backed measurement forms (`energy`, `stress`, `cycle_mean`, ...)
  are unchanged. See `docs/cli/sim.md`, "What `klt sim` generates, and why
  it works off-host".
