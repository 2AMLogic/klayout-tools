- **`klt place-and-route` writes one Liberty timing model per swept corner of
  a routed block** (#11290). With `"macro_views": true`, every corner
  `pdk.sweep_corners` covers now gets
  `<hdl_toplevel>.timing_models/<hdl_toplevel>__<corner>.lib`, written
  from the one routed checkpoint and the one `post_route_spef` SPEF with that
  corner's Liberty, so a parent can stamp a single hardened layout into a
  multi-corner sign-off. The report lists them as `macro_views.timing_models[]`
  with a `klt liberty check --lef` verdict each, `--check` re-hashes every
  one, and `--resume` regenerates them. Every Liberty file the command writes
  is finished first (the `area` attribute's missing `;`, `pg_pin` groups for
  the LEF's power pins) and checked, `macro_views.lib` included; that file now
  declares `library (<hdl_toplevel>.timing)` to match its stem. When a parent
  merges a macro's GDS, a same-named cell is reused only if it is defined the
  same way; a different definition is kept as `<name>$<n>`, and two
  definitions of one declared macro master are an error. A view's own cell never
  fills another declared master, LEF-only ones included. Each design keeps its
  per-corner models in its own directory, so it cannot overwrite or remove
  another design's files.
