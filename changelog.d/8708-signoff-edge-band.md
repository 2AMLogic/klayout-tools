- **`klt signoff` rejects a `power_ports.edge_band_um` that is not a finite,
  non-negative number** (#8708, 2026-12-02, no JSON shape change — no field
  added and no `schema_version` bump): the manifest reader guarded this one
  numeric policy field with `is_number` rather than `is_finite_number`, so an
  in-memory manifest carrying `Infinity` or `NaN` was graded under a
  non-finite band and echoed it into the report as the non-standard
  `Infinity`/`NaN` tokens, and an integer too large for a float (`10**400`)
  escaped `klt signoff --manifest M --format json` as a raw `OverflowError`
  traceback -- empty stdout and no JSON error envelope. The field now uses
  the same finite-number guard as the socket-descriptor loaders (#8657), so
  all four inputs raise the existing field-level `SignoffError` (`block
  manifest 'power_ports.edge_band_um' must be a non-negative number`) before
  grading: exit 1, empty stdout, the JSON error envelope on stderr. An
  omitted or `null` field keeps its `0.0` default; `0`, finite positive
  bands, the exact band boundary, negative bands and booleans are unchanged
  (`-Infinity` already raised the same error by another route). Literal
  `Infinity`/`NaN` and overflowing `1e400` tokens in a manifest *file* were
  already refused earlier by the strict JSON reader and are unchanged.
