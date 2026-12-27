- **`klt place-and-route` writes one Liberty timing model per swept corner of
  a routed block** (#11290). With `"macro_views": true`, every corner
  `pdk.sweep_corners` covers now gets `<hdl_toplevel>__<corner>.lib`, written
  from the one routed checkpoint and the one `post_route_spef` SPEF with that
  corner's Liberty, so a parent can stamp a single hardened layout into a
  multi-corner sign-off. The report lists them as `macro_views.timing_models[]`
  with a `klt liberty check --lef` verdict each, `--check` re-hashes every
  one, and `--resume` regenerates them. Every Liberty file the command writes
  is finished first (the `area` attribute's missing `;`, `pg_pin` groups for
  the LEF's power pins), and a parent merging a block's GDS twice no longer
  lays the block's copies of the library masters over the library's own.
