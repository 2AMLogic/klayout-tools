- **`klt sim --portable-paths` reduces a local report's engine path to its
  basename** (#10937, opt-in — the default report is unchanged and there is
  no `schema_version` bump). The flag was documented as omitting the
  submitter's binary path from `batch` reports; on `local` and
  `local-parallel` it was accepted but did nothing, so
  `environment.ngspice_binary` was still the absolute path the client had
  resolved, typically under the submitting user's home directory. A block
  harness handing the `--report-out` copy to its evidence tree could not
  commit a local report unmodified: `klt env-provenance scan` reported a
  `home-path` leak where the same request on `batch` scanned clean. With the
  flag, a report whose `environment.engine_host` is `"local"` — corner and
  deck-list requests alike, whether the binary came from `$PATH`,
  `$KLT_NGSPICE_BINARY` or `options.ngspice_binary` — now carries the
  binary's basename, as `klt drc --portable-paths` does
  `environment.klayout_binary`; `engine_version` and
  `engine_build.binary_sha256` still identify the engine. Stdout, the
  `--report-out` copy and the implicit `<outdir>/report.json` all carry the
  rewritten report. Without the flag nothing changes; a `null` (`xyce`)
  stays `null`; an off-host report keeps the worker's path; a command-list
  report names no engine. The flag covers the engine path only: a report
  that keeps artifacts (`options.keep_artifacts`, `--plot`) still carries
  absolute `corners[].artifacts.*` paths, and an unresolved `.include` still
  puts them in its error messages. The `--portable-paths` help text and
  `docs/cli/sim.md` now describe the local behaviour, not batch only.
