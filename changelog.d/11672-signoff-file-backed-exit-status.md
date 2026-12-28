- **A file-backed `klt signoff` citation's `exit_status` quotes the producing
  verb's own exit code instead of an inferred `0`** (#11672). `klt erc`
  writes a success envelope and exits `3` on `violations` and `4` on
  `not_checked` — every `--pdk`-less and every `--findings-only` run — as do
  `klt drc` and `klt lvs` on their own non-passing verdicts. T1 item 11
  grades its `erc` part on the supply rules it names rather than on that
  verdict, so a routine `met` citation stated `exit_status: 0` in the record
  of record beside its own `check_status: "not_checked"`. For an `erc`, `drc`
  or `lvs` report the citation (and item 11's `parts[]`, an unmet item's
  `detail.cited_evidence`, and the `cite:` text line) now carries the code
  the verb's documented exit-code contract assigns to the envelope's
  `status`: `0` for every passing status, `3` for `violations`/`mismatch`,
  `4` for `not_checked`/`coverage_unknown`/`inconclusive`. A command-backed
  citation still quotes the observed return code, and every other kind is
  unchanged. `signoff --check` leaves a file-backed citation's `exit_status`
  out of its comparison — it is derived from `kind` and `check_status`,
  which stay compared — so a report committed before this change verifies as
  `match` on unchanged evidence; an observed command-backed code that moves
  still reads `drifted`. No item `status`, `reason`, tier or exit code
  changes; no `schema_version` bump. First ships in `klt 0.10.15`.
