- **`klt sim --portable-paths` writes a corner report's kept-artifact paths
  relative to an `outdir` the report names** (#10968, opt-in — the default
  report is unchanged and there is no `schema_version` bump). The flag
  (#10937) reduced a `local` report's `environment.ngspice_binary` and
  nothing else, so a harness that kept the deck and log still could not
  commit the `--report-out` copy unmodified: `klt env-provenance scan` and
  `lint-envelope` exited 3 on every `options.keep_artifacts` or `--plot`
  report. Under the flag a corner report now carries the top-level
  `{path, scope}` `outdir` the deck- and command-list reports already have
  (the default `.klt/sim` beside the request, or `-o`), and every kept
  artifact path — `corners[].artifacts.*`, `corners[].passes[].raw`,
  `corners[].artifacts.plots[].path`, top-level `plots[].path`,
  `measurements[].plot` — is written relative to it as a POSIX path. With a
  repo-scoped `outdir`, a file outside the checkout has a `null` path. An
  artifacts directory outside the checkout is
  `{"path": null, "scope": "external"}` and the caller supplies it. A
  `batch` report and each `--batch-set` member report follow the same rule.
  The free text that quoted a host path is rewritten too: the include-error
  strings (`environment.netlist_closure_error` /
  `netlist_identity_error`), every `diagnostics[].message`
  (`netlist_title_line` names the netlist by path) and a `--dry-run`
  report's `netlist`, `models_lib`, staged `source_path` entries and
  `warnings[]` — checkout-relative inside the checkout, a basename outside.
  The `--regrade --dry-run` preview is rewritten the same way (the full
  `--regrade` companion record is not). `klt env-provenance lint-envelope` no
  longer reads a `/` part way along a relative path as a root in fields that
  hold exactly one path (`results (rev A)/plots/out.svg`).
  `klt evidence record` resolves a flagged report's `deck`/`log` from
  `outdir.path` under the checkout containing `--request`, and says why it
  cannot when the report withheld the directory. A `--regrade` record keeps
  that base beside each first observation (`units[].first.outdir`), and
  `--format text` prints plot links relative to the invocation directory.
  Also fixed, with or without the flag: a request in no checkout reports
  `outdir` as `external` instead of naming it under whatever repository
  holds the output, and a `batch` or `remote` report's `passes[].raw` names
  the client's copy of the rawfile rather than the worker's path.
