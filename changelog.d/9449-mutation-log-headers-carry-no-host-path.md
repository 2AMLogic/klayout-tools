- **`klt functional-verification --mutations`: `mutants/mutant_<i>.log` header
  lines no longer embed the run host's absolute path** (#9449): the two
  `klt`-written labels now name each transcript by file name alone (`--- build
  log (build_icarus.log) ---`), matching the repo-relative `log_path`
  envelope that already names the file, so committing a report with its
  artifacts no longer leaks the host path through `klt`'s own text. The
  "Artifacts" section of `docs/cli/functional-verification.md` now also
  states that every artifact `sha256` covers the file's raw bytes at run
  time, that simulator and cocotb transcripts may contain host paths, and
  that any post-run edit to an artifact voids its digest.
