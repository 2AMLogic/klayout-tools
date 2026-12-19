- **`klt equiv --check` now re-hashes the request's liberty and declaration files**
  (#9665, 2026-12-10): cheap mode compared only `provenance.input.content_hash`, which is
  defined over the gold/gate `sources` alone. A committed `equivalent` report for a
  gate-level netlist therefore still read `status: "match"` after its liberty was edited
  — measured on `main`: turning the instantiated cell from an inverter into a buffer,
  which makes a fresh proof return `counterexample`, left `--check` at exit 0. The report
  now records an additive `provenance.input.aux_content_hash` whenever a side declares a
  `liberty`, a `liberty_fallback`, or `blackbox_verilog` / `blackbox_liberty` entries
  (one file: its own content hash; several: the combined order-independent digest), and
  `--check` compares it: an edited file gives `status: "drifted"` (exit 3) naming
  that field in `checks[]` while `content_hash` still matches. A request that has since
  dropped a file the report was proved with drifts too. A report written before the
  field existed records nothing to compare, which is not drift: the sources still verify
  as `match` (exit 0) and the payload's `skipped[]` names the field — read that as a
  partial verification, and regenerate the report to pin those files. `content_hash` is
  unchanged for every request and a request declaring none of them gains no field, so such
  reports are byte-identical. Additive — **no** `schema_version` bump. Documented in
  [`docs/cli/equiv.md`](docs/cli/equiv.md)'s "`--check` / `--rerun`" section and in
  `docs/json-contract.md`.
