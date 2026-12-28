- **Breaking (field retype): `klt sim` deck-list and command-list reports
  no longer record the submitting machine's absolute `outdir`** (#9226,
  following the #9187 operator ruling of 2026-12-06). The reports'
  top-level `outdir` changes from an absolute path string to the
  `{path, scope}` object the corner report's `netlist` and
  `environment.models_lib` already use: `{"path": "<repo-relative>",
  "scope": "repo"}` for an artifacts directory inside the checkout
  containing the request file (the default `.klt/sim` beside it included),
  and `{"path": null, "scope": "external"}` for one outside it — an
  explicit `--outdir` elsewhere, a symlink resolving elsewhere, or no
  checkout — so the path never leaks a tmp, home or worktree layout into a
  committed report. The field is normalised on the client on every backend
  after local execution or off-host collection, with or without
  `--portable-paths`; unit stream and output paths stay relative to the
  directory, and report statuses, exit codes, artifact bytes, deck digests
  and batch job identity are unchanged. Callers that open artifacts take
  the directory from the invocation instead of the JSON field: the
  `--outdir` they passed, else `.klt/sim` beside the request (the ASAP7
  parallel-line fidelity example's collector now takes its run directory
  explicitly), and `--format text` still prints it on the `outdir:` line.
  `schema_version` moves from `3` to `4`, shared by the corner report,
  whose own fields are unchanged; a client at `4` rewrites a report
  collected from an older worker that still carried the absolute string
  under `3`. A deck `--dry-run` plan and a `--submit-only` receipt carry no
  `outdir` and are unchanged. Reports committed before this change keep
  the absolute string as written.
