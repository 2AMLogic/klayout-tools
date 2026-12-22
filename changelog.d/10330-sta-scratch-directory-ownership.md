- **`klt sta` refuses concurrent runs that share a scratch directory**
  (#10330). This includes requests for different DEFs that previously ran
  safely in parallel in one directory. Give each parallel run a separate,
  non-overlapping `--work-dir DIR`, such as sibling directories.
  A run locks `.klt/sta/` (or its chosen `--work-dir`) before creating it and
  holds the lock for the whole run, so concurrent runs cannot overwrite each
  other's scripts, metrics or SDF. A second run on that directory or on an
  ancestor or descendant exits `1` with `error.code` set to `outdir_locked`,
  empty stdout and no scratch writes. This also applies to `--check --rerun`
  and `corners[]` requests. `klt synthesize` reports a lock failure as a
  synthesis error. Sequential runs retain their file names, report paths and
  response schema. See `docs/cli/sta.md`, "Output-directory ownership".
