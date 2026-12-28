- **`klt draw` refuses an OASIS-unresolvable `params.dbu_um` before writing** (#10325).
  For plain or gzip-compressed OASIS output, the computed resolution
  `1 / dbu_um` must be finite and at least `1e-6` database units per micron.
  KLayout rejects a lower resolution and reads an infinite resolution back
  as a zero database unit. In either case, `klt draw --format json` now
  exits 1 with one error envelope naming `params.dbu_um` on stderr, empty
  stdout and the output path untouched.
