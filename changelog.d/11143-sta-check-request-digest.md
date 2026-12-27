- **`klt sta --check` detects an edited request** (#11143; additive — **no**
  `schema_version` bump). Cheap mode re-hashed only the geometry, liberty and
  SPEF files, so changing `input_delays`, `output_delays`, `output_load_pf`,
  the clock period or any other request field after a report was written still
  read `match`. Every `klt sta` report now records
  `provenance.request_sha256` (before, only one whose request had
  `multicycle_paths`; the digest of such a request is unchanged), and `--check`
  compares it, appended as the last `checks[]` entry. **Regenerate committed
  reports once:** a report without the field now reads `drifted` (exit `3`) on
  `provenance.request_sha256`, and `--check --rerun` lists it under `drift`.
  See [`docs/cli/sta.md`](docs/cli/sta.md) "`--check` / `--rerun`".
