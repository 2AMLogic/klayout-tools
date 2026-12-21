- **`klt drc --engine klayout` records how the standalone KLayout application
  was selected** (issue #8133, additive — no `schema_version` change). A
  native verdict report's provenance gains `klayout_binary_source`:
  `flag` (`--klayout-binary` / request `klayout_binary`), `env` (a nonempty
  `$KLT_KLAYOUT_BINARY`) or `path` (the `klayout` on `PATH`), by the engine's
  existing flag → environment → PATH precedence. It names the input that
  won, not the file: selecting one executable through all three used to
  yield byte-identical reports — `environment.klayout_binary` and its
  `klayout_binary_sha256` identify the binary, but not which setting chose
  it — and the value now follows the input even then, or when the version
  probe yields no `klayout_version`. An empty `$KLT_KLAYOUT_BINARY` falls
  through to `path`, and an unrunnable explicit override still fails with
  its existing error naming the flag or variable. `--engine both` exposes
  it at `reports.native.provenance.klayout_binary_source` when a native
  verdict exists; `--engine curated` reports and the `--list-rule-categories`
  listing omit it. The property is optional in `drc-response.schema.json`
  (`flag`/`env`/`path`), so reports committed before the field still
  validate, and `klt drc --check --rerun` excludes it from the comparison
  like `environment.klayout_binary`: a report that predates the field, or a
  replay that selects the same executable through another input, still
  matches when the existing evidence matches. See `docs/cli/drc.md`,
  "Pinning the KLayout application".
